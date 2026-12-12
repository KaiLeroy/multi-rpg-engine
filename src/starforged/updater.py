"""Commit-pinned side-by-side updater for the stable Windows ZIP launcher."""

import argparse
import json
import os
from pathlib import Path
from re import fullmatch
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory, mkdtemp
from time import monotonic
import unicodedata
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile, BadZipFile

from .legacy_import import has_legacy_data, import_legacy
from .user_data import atomic_write, data_lock, data_root, saves_path

REPO = "KaiLeroy/multi-rpg-engine"
API = f"https://api.github.com/repos/{REPO}"
WORKFLOW = "tests.yml"
MAX_ARCHIVE = 48 * 1024 * 1024
MAX_EXPANSION = 160 * 1024 * 1024
REQUIRED = {"Launch.bat", "scripts/launch.ps1", "pyproject.toml", "uv.lock",
            "scripts/fetch_reference_schema.py", "src/starforged/web.py"}


class UpdateError(ValueError):
    pass


def _sha(value) -> bool:
    return isinstance(value, str) and bool(fullmatch(r"[0-9a-f]{40}", value))


def _json(path: Path, default):
    try:
        with path.open("rb") as file:
            raw = file.read(65537)
        if len(raw) > 65536:
            raise ValueError
        return json.loads(raw)
    except FileNotFoundError:
        return default
    except (OSError, ValueError):
        raise UpdateError(f"Invalid {path.name}; the existing installation is retained.") from None


def _write(path: Path, data) -> None:
    atomic_write(path, json.dumps(data, sort_keys=True).encode())


class _ArchiveRedirect(HTTPRedirectHandler):
    def __init__(self, sha: str | None):
        self.sha = sha

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urlsplit(newurl)
        expected = {f"/{REPO}/legacy.zip/{self.sha}", f"/{REPO}/zip/{self.sha}"}
        if (not self.sha or parts.scheme != "https" or parts.netloc != "codeload.github.com"
            or parts.path not in expected or parts.query or parts.fragment):
            raise UpdateError("GitHub redirected outside the expected commit archive.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch(url: str, *, limit: int, sha: str | None = None) -> bytes:
    if not url.startswith(API + "/"):
        raise UpdateError("Unexpected update source.")
    request = Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "Starforged-Updater"})
    try:
        with build_opener(_ArchiveRedirect(sha)).open(request, timeout=8) as response:
            expected = response.headers.get("Content-Length")
            if expected is not None:
                if not expected.isascii() or not expected.isdecimal() or len(expected) > 12:
                    raise UpdateError("GitHub returned invalid download metadata.")
                expected = int(expected)
                if expected > limit:
                    raise UpdateError("GitHub response exceeded its size limit.")
            data = bytearray()
            deadline = monotonic() + (60 if sha else 10)
            while len(data) <= limit:
                if monotonic() > deadline:
                    raise TimeoutError
                chunk = response.read1(min(65536, limit + 1 - len(data)))
                if not chunk:
                    if expected is not None and len(data) != expected:
                        raise UpdateError("GitHub returned an incomplete download. Existing code was retained.")
                    return bytes(data)
                data.extend(chunk)
            raise UpdateError("GitHub response exceeded its size limit.")
    except HTTPError as exc:
        code = exc.code
        exc.close()
        raise UpdateError(f"GitHub update request failed ({code}). Existing code was retained.") from None
    except (OSError, HTTPException):
        raise UpdateError("GitHub is unavailable or the update timed out. Existing code was retained.") from None


def candidate() -> str:
    try:
        sha = json.loads(_fetch(f"{API}/commits/main", limit=1_000_000))["sha"]
        if not _sha(sha):
            raise TypeError
        return sha
    except (KeyError, ValueError, TypeError) as exc:
        if isinstance(exc, UpdateError):
            raise
        raise UpdateError("GitHub did not provide a valid main commit.") from None


def require_ci(sha: str) -> None:
    if not _sha(sha):
        raise UpdateError("Invalid update commit.")
    query = urlencode({"head_sha": sha, "branch": "main", "event": "push", "per_page": 10})
    try:
        runs = json.loads(_fetch(f"{API}/actions/workflows/{WORKFLOW}/runs?{query}", limit=1_000_000))["workflow_runs"]
        matching = [run for run in runs if run["head_sha"] == sha and run["head_branch"] == "main"
                    and run["event"] == "push" and run["path"] == f".github/workflows/{WORKFLOW}"]
        # The API returns newest first. A newer rerun must also have passed.
        if matching and matching[0]["status"] == "completed" and matching[0]["conclusion"] == "success":
            return
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, UpdateError):
            raise
        raise UpdateError("GitHub did not provide a verifiable test result.") from None
    raise UpdateError("The exact main commit has no successful Tests workflow yet.")


def _safe_parts(name: str) -> tuple[str, ...]:
    trimmed = name.removesuffix("/")
    parts = tuple(trimmed.split("/"))
    if any(not part or part in {".", ".."} or len(part) > 255 or part.endswith((".", " "))
           or any(ord(char) < 32 or char in '<>:"\\|?*' for char in part)
           or fullmatch(r"(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])", part.split(".")[0].casefold())
           for part in parts) or len(trimmed) > 1024:
        raise UpdateError("The archive contains an unsafe path.")
    return parts


def extract(archive: Path, destination: Path, sha: str) -> None:
    if not _sha(sha) or archive.stat().st_size > MAX_ARCHIVE:
        raise UpdateError("The archive or expected commit is invalid.")
    try:
        with ZipFile(archive) as zipped:
            entries = zipped.infolist()
            if len(entries) > 6000 or sum(entry.file_size for entry in entries) > MAX_EXPANSION:
                raise UpdateError("The archive exceeds the expansion limit.")
            roots, seen, prefixes, planned = set(), set(), {}, []
            for entry in entries:
                parts = _safe_parts(entry.orig_filename)
                roots.add(parts[0])
                kind = stat.S_IFMT(entry.external_attr >> 16)
                if kind not in {0, stat.S_IFREG, stat.S_IFDIR} or entry.external_attr & 0x400:
                    raise UpdateError("Archive links, reparse points and special files are forbidden.")
                if len(parts) == 1 and not entry.is_dir():
                    raise UpdateError("Unexpected archive layout.")
                relative = parts[1:]
                key = unicodedata.normalize("NFC", "/".join(relative)).casefold()
                if key in seen:
                    raise UpdateError("The archive contains duplicate paths.")
                seen.add(key)
                for depth in range(1, len(relative) + 1):
                    spelling = relative[:depth]
                    normalized = tuple(unicodedata.normalize("NFC", part).casefold() for part in spelling)
                    if prefixes.setdefault(normalized, spelling) != spelling:
                        raise UpdateError("The archive contains conflicting path spellings.")
                if relative:
                    root = relative[0].casefold()
                    if root in {".git", ".venv", "saves", "settings", "credentials", "logs"} or (
                        root.startswith(".env") and root != ".env.example"
                    ):
                        raise UpdateError("The application archive contains a user-data path.")
                    planned.append((entry, relative))
            if len(roots) != 1:
                raise UpdateError("The archive must contain one project root.")
            root = next(iter(roots)).casefold()
            prefix = root.removeprefix("kaileroy-")
            version = prefix.removeprefix("multi-rpg-engine-")
            if version == prefix or not 7 <= len(version) <= 40 or not sha.startswith(version):
                raise UpdateError("Archive metadata does not match the selected commit.")
            present = {"/".join(parts) for entry, parts in planned if not entry.is_dir()}
            if not REQUIRED <= present:
                raise UpdateError("The candidate archive is missing required application files.")
            destination.mkdir()
            for entry, parts in planned:
                target = destination.joinpath(*parts)
                if entry.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zipped.open(entry) as source, target.open("xb") as sink:
                        shutil.copyfileobj(source, sink)
    except (OSError, BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise UpdateError("The candidate archive could not be safely extracted.") from exc


def _preflight(app: Path, work: Path) -> None:
    environment = {key: value for key, value in os.environ.items() if not key.startswith("STARFORGED_")}
    with TemporaryDirectory(dir=work) as isolated:
        environment["STARFORGED_DATA_ROOT"] = isolated
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        with (work / "preflight.log").open("wb") as log:
            process = subprocess.Popen([str(powershell), "-NoProfile", "-ExecutionPolicy", "Bypass",
                                        "-File", str(app / "scripts/launch.ps1"), "-Check", "-Port", str(port)],
                                       cwd=app, env=environment, stdout=log, stderr=subprocess.STDOUT)
            try:
                if process.wait(timeout=420):
                    raise UpdateError("Candidate launcher failed its isolated check. See preflight.log.")
            except subprocess.TimeoutExpired:
                taskkill = Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"
                subprocess.run([str(taskkill), "/PID", str(process.pid), "/T", "/F"], capture_output=True, timeout=15)
                process.wait(timeout=15)
                raise UpdateError("Candidate launcher timed out. See preflight.log.") from None


class Versions:
    def __init__(self, root: Path):
        self.root = root
        self.pointer = root / "active-version.json"
        self.releases = root / "versions"

    def state(self) -> dict:
        value = _json(self.pointer, {"active": None, "previous": None})
        if not isinstance(value, dict) or set(value) != {"active", "previous"}:
            raise UpdateError("Invalid active version pointer.")
        for item in value.values():
            if item is not None:
                self.verify(item)
        return value

    def verify(self, item: dict) -> Path:
        if (not isinstance(item, dict) or not _sha(item.get("sha"))
            or not isinstance(item.get("directory"), str)
            or not fullmatch(item["sha"] + r"-[a-z0-9_]+", item["directory"])):
            raise UpdateError("Invalid installed version record.")
        work = self.releases / item["directory"]
        app = work / "app"
        if (_json(work / "verified.json", None) != item or not app.is_dir()
            or work.resolve().parent != self.releases.resolve() or app.resolve().parent != work.resolve()
            or not all((app / key).is_file() for key in REQUIRED)):
            raise UpdateError("The installed version could not be verified.")
        return app

    def install(self, sha: str, *, verify_candidate=_preflight) -> Path:
        if not _sha(sha):
            raise UpdateError("Invalid update commit.")
        state = self.state()
        if state["active"] and state["active"]["sha"] == sha:
            return self.verify(state["active"])
        require_ci(sha)
        self.releases.mkdir(mode=0o700, parents=True, exist_ok=True)
        work = Path(mkdtemp(prefix=f"{sha}-", dir=self.releases))
        archive = work / "candidate.zip"
        try:
            archive.write_bytes(_fetch(f"{API}/zipball/{sha}", limit=MAX_ARCHIVE, sha=sha))
            app = work / "app"
            extract(archive, app, sha)
            verify_candidate(app, work)
            record = {"sha": sha, "directory": work.name}
            _write(work / "verified.json", record)
            self.verify(record)
            # No schema migration takes place here. Preserve user data before a
            # future version is allowed to start against the real campaign files.
            backup = work / "before-activation"
            backup.mkdir(mode=0o700)
            from .campaign_store import CampaignStore
            from .user_data import settings_path
            saves = saves_path()
            for source in (*saves.glob("*.sqlite3"), *(saves / "open-campaigns").glob("*.sqlite3")):
                try:
                    destination = backup / source.relative_to(saves)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    CampaignStore(source).backup(destination)
                except (ValueError, OSError, sqlite3.Error):
                    raise UpdateError("A campaign could not be backed up. Previous code remains active.") from None
            settings = settings_path()
            if settings.is_file():
                with settings.open("rb") as file:
                    from .ai_settings import SavedSettings
                    data = file.read(16385)
                if len(data) > 16384:
                    raise UpdateError("Settings backup exceeds the expected limit.")
                SavedSettings.model_validate_json(data)
                atomic_write(backup / "ai.json", data)
            _write(self.pointer, {"active": record, "previous": state["active"]})
            return app
        finally:
            archive.unlink(missing_ok=True)

    def rollback(self) -> None:
        state = self.state()
        if state["active"] is not None:
            _write(self.pointer, {"active": state["previous"], "previous": state["active"]})


def _preferences(path: Path) -> dict:
    prefs = _json(path, {"check": True, "auto": False, "skip": None})
    if (not isinstance(prefs, dict) or type(prefs.get("check")) is not bool
        or type(prefs.get("auto")) is not bool or (prefs.get("skip") is not None and not _sha(prefs.get("skip")))):
        raise UpdateError("Update preferences are invalid.")
    return prefs


def _offer_update(versions: Versions, prefs: dict, path: Path, *, manual: bool = False) -> None:
    if os.environ.get("UV_OFFLINE", "").lower() in {"1", "true", "yes", "on"} or (
        not manual and not prefs["check"]
    ):
        print("Update check skipped (offline or disabled).")
        return
    active = versions.state()["active"]
    print(f"Installed version: {active['sha'] if active else 'unknown (initial ZIP)'}")
    sha = candidate()
    print(f"Available main commit: {sha}")
    if active and active["sha"] == sha:
        print("The verified version is already installed.")
        return
    if not manual and prefs.get("skip") == sha:
        print("This candidate was deferred or failed. Use Update.bat to retry.")
        return
    require_ci(sha)
    if not (prefs["auto"] and active and not manual):
        if input("Install this CI-verified commit side by side? [y/N] ").strip().lower() != "y":
            prefs["skip"] = sha
            _write(path, prefs)
            return
    try:
        app = versions.install(sha)
    except (ValueError, OSError):
        prefs["skip"] = sha
        _write(path, prefs)
        raise
    prefs["skip"] = None
    _write(path, prefs)
    print(f"Activated {sha}. Previous code and all user files were retained.")
    print(f"Verification log: {app.parent / 'preflight.log'}")


def _import_dialog(source: Path | None = None) -> None:
    if source is None:
        source = Path(input("Previous installation folder (with its server closed): ").strip().strip('"'))
    renames = {}
    while True:
        value = input("Optional campaign rename old-name=new-name, or Enter to import: ").strip()
        if not value:
            break
        key, separator, name = value.partition("=")
        if not separator:
            print("Use old-name=new-name.")
            continue
        renames[key] = name
    for outcome in import_legacy(source, renames=renames):
        print(outcome)


def _report_failure(root: Path, issue: Exception, fallback: str) -> None:
    message = str(issue) if isinstance(issue, UpdateError) else fallback
    print(message)
    try:
        with (root / "update-errors.log").open("a", encoding="utf-8") as log:
            log.write(message + "\n")
    except OSError:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path.cwd())
    parser.add_argument("--selection", type=Path)
    parser.add_argument("--menu", action="store_true")
    parser.add_argument("--import-from", type=Path)
    args = parser.parse_args()
    root = data_root()
    versions = Versions(root)
    path = root / "update-preferences.json"
    try:
        with data_lock(root):
            if args.import_from is not None:
                for outcome in import_legacy(args.import_from):
                    print(outcome)
                return 0
            try:
                prefs = _preferences(path)
            except UpdateError as exc:
                if args.menu:
                    raise
                _report_failure(root, exc, "Update preferences could not be read.")
                prefs = {"check": False, "auto": False, "skip": None}
            if args.menu:
                active = versions.state()["active"]
                print(f"Installed version: {active['sha'] if active else 'unknown (initial ZIP)'}")
                print("1. Check for updates")
                print(f"2. Check on launch ({'on' if prefs['check'] else 'off'})")
                print(f"3. Automatically install verified updates on next launch ({'on' if prefs['auto'] else 'off'})")
                print("4. Roll back code (campaigns are preserved)")
                print("5. Import from a previous ZIP folder")
                choice = input("Choose an option, or Enter to exit: ").strip()
                if choice == "1":
                    _offer_update(versions, prefs, path, manual=True)
                elif choice in {"2", "3"}:
                    key = "check" if choice == "2" else "auto"
                    prefs[key] = not prefs[key]
                    _write(path, prefs)
                    print(f"Preference updated: {'on' if prefs[key] else 'off'}.")
                elif choice == "4" and input("Switch back to the previous code version? [y/N] ").strip().lower() == "y":
                    current = versions.state()["active"]
                    versions.rollback()
                    prefs["skip"] = current["sha"] if current else None
                    _write(path, prefs)
                    print("Code pointer changed. No campaign database was downgraded or restored.")
                elif choice == "5":
                    _import_dialog()
            else:
                # Import is prompted once per source folder. Declining leaves
                # the existing files available to the explicit import command.
                from hashlib import sha256
                legacy_mark = root / f"import-offered-{sha256(str(args.source.resolve()).encode()).hexdigest()}.json"
                try:
                    if not legacy_mark.exists() and has_legacy_data(args.source):
                        if input("Import data from this older ZIP folder without replacing existing saves? [y/N] ").strip().lower() == "y":
                            _import_dialog(args.source)
                        _write(legacy_mark, True)
                except (ValueError, OSError, EOFError) as exc:
                    _report_failure(root, exc, "The import could not be completed. Existing data was retained.")
                try:
                    _offer_update(versions, prefs, path)
                except (ValueError, OSError, EOFError) as exc:
                    _report_failure(root, exc, "The update could not be completed. Existing code was retained.")
            if args.selection:
                active = versions.state()["active"]
                # PowerShell consumes this path, separately from user-facing output.
                atomic_write(args.selection, str(versions.verify(active) if active else args.source.resolve()).encode("utf-8"))
    except (ValueError, OSError, RuntimeError, EOFError) as exc:
        print(str(exc) if isinstance(exc, (UpdateError, RuntimeError)) else
              "The update or import could not be completed. Existing data was retained.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
