"""Non-destructive import from an older extracted installation."""

import json
from hashlib import sha256
import os
import sqlite3
from pathlib import Path
from re import fullmatch
from tempfile import TemporaryDirectory

from .ai_settings import SavedSettings
from .campaign_store import CampaignStore
from .user_data import atomic_write, data_root, saves_path, settings_path


def has_legacy_data(source: Path) -> bool:
    return (source / "settings/ai.json").is_file() or any((source / "saves").glob("*.sqlite3"))


def import_legacy(source: Path, *, renames: dict[str, str] | None = None) -> list[str]:
    """Caller holds the server lock and has stopped the old installation."""
    source = source.resolve(strict=True)
    if not source.is_dir():
        raise ValueError("Choose the previous installation folder.")
    renames = renames or {}
    root = data_root()
    route_settings, route_saves = settings_path(), saves_path()
    route_saves.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker = root / "imports.json"
    recorded = set(json.loads(marker.read_bytes())) if marker.exists() else set()
    options = [((source / "settings/ai.json"), route_settings, False)]
    for file in sorted((source / "saves").glob("*.sqlite3")):
        chosen = renames.get(file.stem, file.stem)
        if not fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", chosen):
            raise ValueError("Imported campaign names must be lowercase letters, numbers and hyphens.")
        options.append((file, route_saves / f"{chosen}.sqlite3", True))
    outcomes = []
    for original, target, campaign in options:
        if not original.is_file() or original.resolve() == target.resolve():
            continue
        identifier = sha256(os.path.normcase(str(original.resolve())).encode()).hexdigest()
        if identifier in recorded:
            outcomes.append(f"Already imported: {original.name}")
            continue
        if target.exists():
            outcomes.append(f"Conflict: kept existing {target.name}. Originals were preserved.")
            continue
        try:
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with TemporaryDirectory(dir=target.parent) as temporary:
                staged = Path(temporary) / "validated"
                if campaign:
                    CampaignStore(original).backup(staged)
                else:
                    with original.open("rb") as file:
                        data = file.read(16385)
                    if len(data) > 16384:
                        raise ValueError("settings exceed size limit")
                    SavedSettings.model_validate_json(data)
                    atomic_write(staged, data)
                os.link(staged, target)  # Publish on the same volume, without replacing collisions.
        except (OSError, ValueError, sqlite3.Error):
            outcomes.append(f"Could not import {original.name}. Original and existing data were preserved.")
            continue
        recorded.add(identifier)
        atomic_write(marker, json.dumps(sorted(recorded)).encode())
        outcomes.append(f"Imported {original.name} as {target.name}.")
    return outcomes
