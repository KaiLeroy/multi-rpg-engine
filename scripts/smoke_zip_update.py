"""Windows CI smoke for a downloaded ZIP candidate with real launcher preflight."""

import os
from pathlib import Path
import shutil
import subprocess
from unittest.mock import patch

from starforged import updater
from starforged.user_data import data_root


def main() -> None:
    checkout = Path.cwd()
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    root = data_root()
    raw = subprocess.check_output(["git", "archive", "--format=zip",
                                   f"--prefix=multi-rpg-engine-{sha}/", sha])
    schema = Path("data/datasworn/datasworn.schema.json")
    assert os.environ["UV_OFFLINE"] == "1"

    def preflight(app, work):
        # The previous launcher already fetched and verified this fixture.
        shutil.copyfile(checkout / schema, app / schema)
        try:
            updater._preflight(app, work)
        finally:
            print((work / "preflight.log").read_text(errors="replace"), flush=True)

    with patch.object(updater, "require_ci") as gate, patch.object(updater, "_fetch", return_value=raw):
        versions = updater.Versions(root)
        candidate = versions.install(sha, verify_candidate=preflight)
        gate.assert_called_once_with(sha)
        assert versions.verify(versions.state()["active"]) == candidate
        assert versions.install(sha, verify_candidate=preflight) == candidate
        gate.assert_called_once_with(sha)
        versions.rollback()
        assert versions.state()["active"] is None and candidate.is_dir()
        assert not (root / "settings").exists()
        assert not (root / "saves").exists()
    print("Extracted ZIP passed the isolated offline Windows launcher check and code rollback.")


if __name__ == "__main__":
    main()
