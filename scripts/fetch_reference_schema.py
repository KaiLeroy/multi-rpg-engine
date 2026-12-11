"""Fetch the pinned schema into the checkout's ignored local cache."""

from hashlib import sha256
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

from starforged.rules.reference import SCHEMA_SHA256

UPSTREAM = (
    "https://raw.githubusercontent.com/rsek/datasworn/"
    "e4dbbd92283ed9c7fc37513295bfec62fe33ab4a/datasworn/datasworn.schema.json"
)
DESTINATION = Path(__file__).resolve().parents[1] / "data/datasworn/datasworn.schema.json"


def verify(raw: bytes, source: str) -> None:
    actual = sha256(raw).hexdigest()
    if actual != SCHEMA_SHA256:
        raise SystemExit(
            f"Schema SHA-256 mismatch for {source}. Expected {SCHEMA_SHA256}, got {actual}. "
            f"If the cached copy is incorrect, move it out of {DESTINATION} and run setup again."
        )


def main() -> None:
    if DESTINATION.exists():
        try:
            raw = DESTINATION.read_bytes()
        except OSError as exc:
            raise SystemExit(f"Could not read cached schema {DESTINATION}: {exc}") from exc
        verify(raw, str(DESTINATION))
        return

    if os.environ.get("UV_OFFLINE", "").lower() in {"1", "true", "yes", "on"}:
        raise SystemExit(f"No cached schema at {DESTINATION}. Run setup once with internet access.")

    try:
        with urlopen(UPSTREAM, timeout=30) as response:
            raw = response.read()
    except OSError as exc:
        raise SystemExit(f"Could not download the pinned schema from {UPSTREAM}: {exc}") from exc
    verify(raw, UPSTREAM)

    temporary = None
    try:
        DESTINATION.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=DESTINATION.parent, delete=False) as output:
            temporary = Path(output.name)
            output.write(raw)
        temporary.replace(DESTINATION)
    except OSError as exc:
        raise SystemExit(f"Could not cache the verified schema at {DESTINATION}: {exc}") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
