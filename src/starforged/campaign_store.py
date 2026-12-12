"""SQLite checkpoints for the SF-008 fixture, separate from the smoke database."""

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from .turn import CampaignState, StartAction, TurnEvent, TurnOperation, TurnView

_SCHEMA_VERSION = 6
_ADDITIVE_SCHEMAS = {3, 4, 5}
_LEGACY_FORMAT = {
    version: f"{release} schema v{version} is preserved; use the {release} checkout "
    "to resume it, or create an SF-013 fixture at a new path."
    for version, release in ((1, "SF-008"), (2, "SF-009"))
}


class OperationConflict(ValueError):
    """An operation or action ID has already been used for different work."""


class StaleRevision(ValueError):
    """An operation targets a checkpoint that has already advanced."""


class CampaignStore:
    """Own one current snapshot and an append-only journal per supplied DB file."""

    def __init__(self, path: Path) -> None:
        self.path = path.resolve()

    def initialize(self, state: CampaignState) -> None:
        state = CampaignState.model_validate(state)
        if state.revision != 0 or state.pending is not None or state.quest_pending is not None or state.threshold_pending is not None:
            raise ValueError("A new campaign must have revision zero and no pending action")
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version in _LEGACY_FORMAT:
                raise ValueError(_LEGACY_FORMAT[version])
            if version or connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'"
            ).fetchone():
                raise ValueError("Campaign initialization requires an empty database")
            connection.execute(
                "CREATE TABLE campaign (singleton INTEGER PRIMARY KEY CHECK (singleton = 1), "
                "state TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE turn_log (revision INTEGER PRIMARY KEY, operation_id TEXT UNIQUE NOT NULL, "
                "action_id TEXT NOT NULL, started INTEGER NOT NULL CHECK (started IN (0, 1)), "
                "event TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE UNIQUE INDEX one_start_per_action ON turn_log (action_id) WHERE started = 1"
            )
            connection.execute("INSERT INTO campaign VALUES (1, ?)", (state.model_dump_json(round_trip=True),))
            connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

    def _connect(self, *, write: bool = False) -> sqlite3.Connection:
        mode = "rw" if write else "ro"
        return sqlite3.connect(f"{self.path.as_uri()}?mode={mode}", uri=True)

    @staticmethod
    def _check_schema(connection: sqlite3.Connection) -> int:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version in _LEGACY_FORMAT:
            raise ValueError(_LEGACY_FORMAT[version])
        if version not in _ADDITIVE_SCHEMAS | {_SCHEMA_VERSION}:
            raise ValueError("Unsupported campaign schema version")
        return version

    @classmethod
    def _load(cls, connection: sqlite3.Connection) -> CampaignState:
        cls._check_schema(connection)
        row = connection.execute("SELECT state FROM campaign WHERE singleton = 1").fetchone()
        if row is None:
            raise ValueError("Campaign snapshot is missing")
        return CampaignState.model_validate_json(row[0])

    def load(self) -> CampaignState:
        """Read internal authoritative state. Use the controller for player views."""
        with closing(self._connect()) as connection:
            return self._load(connection)

    def history(self) -> tuple[TurnEvent, ...]:
        """Read technical history, including internal proposals."""
        with closing(self._connect()) as connection:
            self._check_schema(connection)
            rows = connection.execute("SELECT event FROM turn_log ORDER BY revision")
            return tuple(TurnEvent.model_validate_json(row[0]) for row in rows)

    def last_view(self) -> TurnView | None:
        with closing(self._connect()) as connection:
            self._check_schema(connection)
            row = connection.execute("SELECT event FROM turn_log ORDER BY revision DESC LIMIT 1").fetchone()
            return TurnEvent.model_validate_json(row[0]).view if row else None

    def _checkpoint(
        self,
        operation: TurnOperation,
        apply: Callable[[CampaignState], tuple[CampaignState, TurnView]],
    ) -> TurnView:
        # Serialize writers before checking receipts or requesting dice. The
        # callback uses only engine logic and inputs already supplied by the caller.
        with closing(self._connect(write=True)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            state = self._load(connection)
            row = connection.execute(
                "SELECT event FROM turn_log WHERE operation_id = ?", (operation.operation_id,)
            ).fetchone()
            if row is not None:
                event = TurnEvent.model_validate_json(row[0])
                if event.operation != operation:
                    raise OperationConflict("Operation ID conflicts with an existing request")
                return event.view
            if state.revision != operation.expected_revision:
                raise StaleRevision("Operation targets a stale campaign revision")
            started = isinstance(operation, StartAction)
            if started and connection.execute(
                "SELECT 1 FROM turn_log WHERE action_id = ? AND started = 1",
                (operation.action_id,),
            ).fetchone():
                raise OperationConflict("Action ID has already been used")

            if self._check_schema(connection) in _ADDITIVE_SCHEMAS:
                # The supported older versions use additive JSON fields. Verify the existing
                # journal before versioning it in the same accepted transaction.
                for (record,) in connection.execute("SELECT event FROM turn_log ORDER BY revision"):
                    TurnEvent.model_validate_json(record)
                connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

            updated, view = apply(state)
            updated = CampaignState.model_validate(updated)
            revision = state.revision + 1
            if updated.revision != revision or view.revision != revision:
                raise ValueError("A checkpoint must advance the campaign revision exactly once")
            event = TurnEvent(
                operation=operation, previous_momentum=state.character.momentum.current, view=view
            )
            connection.execute(
                "UPDATE campaign SET state = ? WHERE singleton = 1", (updated.model_dump_json(round_trip=True),)
            )
            connection.execute(
                "INSERT INTO turn_log VALUES (?, ?, ?, ?, ?)",
                (revision, operation.operation_id, operation.action_id, int(started), event.model_dump_json(round_trip=True)),
            )
            return view
