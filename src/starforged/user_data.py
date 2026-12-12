"""Per-user paths, atomic writes and process-lifetime data locks."""

from contextlib import contextmanager
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def data_root() -> Path:
    override = os.environ.get("STARFORGED_DATA_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "Starforged"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "starforged"


def settings_path() -> Path:
    return Path(os.environ.get("STARFORGED_AI_SETTINGS_FILE") or data_root() / "settings/ai.json").resolve()


def saves_path() -> Path:
    return Path(os.environ.get("STARFORGED_SAVE_DIR") or data_root() / "saves").resolve()


def atomic_write(path: Path, data: bytes) -> None:
    temporary = None
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@contextmanager
def data_lock(root: Path, name: str = "server"):
    """An OS-held byte/file lock, released automatically on process exit."""
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / f"{name}.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError("Another Starforged process is using this user-data folder. Close it first.") from None
        yield
