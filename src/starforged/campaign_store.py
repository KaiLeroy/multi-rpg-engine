"""SQLite checkpoints for the SF-008 fixture, separate from the smoke database."""

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from .rules.momentum import MomentumRoll
from .world import EntityChange, WorldDelta, WorldState
from .turn import SECURE_ADVANTAGE, CampaignState, StartAction, TurnEvent, TurnOperation, TurnView

_SCHEMA_VERSION = 10
_ADDITIVE_SCHEMAS = {3, 4, 5, 6, 7, 8, 9}
_LEGACY_FORMAT = {
    version: f"{release} schema v{version} is preserved; use the {release} checkout "
    "to resume it, or create an SF-017 fixture at a new path."
    for version, release in ((1, "SF-008"), (2, "SF-009"))
}


def _recorded_rolls(view: TurnView) -> tuple[MomentumRoll | None, ...]:
    pending = view.investigation
    threshold = view.threshold
    quest = view.quest or (threshold.quest if threshold else None)
    return (
        (pending.tech.initial if pending.tech else pending.roll) if pending else None,
        pending.suffer.roll if pending and pending.suffer else None,
        threshold.roll if threshold else None,
        quest.oath if quest else None,
        quest.follow_up_oath if quest else None,
    )


def _world_delta(before: WorldState | None, after: WorldState | None) -> WorldDelta | None:
    if before is None or after is None or before == after:
        return None
    old = {entity.entity_id: entity for entity in before.entities}
    new = {entity.entity_id: entity for entity in after.entities}
    return WorldDelta(
        location_before=before.location_id, location_after=after.location_id,
        entities=tuple(EntityChange(before=old.get(key), after=new.get(key))
                       for key in dict.fromkeys((*old, *new)) if old.get(key) != new.get(key)),
        promoted=tuple(detail.entity.entity_id for detail in before.incidental if detail not in after.incidental),
        generated=tuple(item for item in after.generated if item not in before.generated),
        absent=tuple(item for item in after.absent if item not in before.absent),
        cleared_absences=tuple(item for item in before.absent if item not in after.absent),
        evidence=tuple(item for item in after.evidence if item not in before.evidence),
        oracle_before=before.oracle, oracle_after=after.oracle,
    )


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
        if (state.revision != 0 or state.pending is not None or state.quest_pending is not None
            or state.threshold_pending is not None or state.next_roll_add is not None
            or (state.world and state.world.oracle)):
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
        state = CampaignState.model_validate_json(row[0])
        pending = state.pending
        threshold = state.threshold_pending
        quest = state.quest_pending or (threshold.quest if threshold else None)
        rolls = (
            (pending.tech.initial if pending.tech else pending.roll) if pending else None,
            pending.suffer.roll if pending and pending.suffer else None,
            threshold.roll if threshold else None,
            quest.oath if quest else None,
            quest.follow_up_oath if quest else None,
        )
        spent = tuple(roll for roll in rolls if roll and roll.add_source)
        tech = pending.tech if pending else None
        if state.revision > 0 and (state.adventure_site is not None or state.character.assets):
            receipt = cls._view_at(connection, state.revision)
            if receipt.next_roll_add != state.next_roll_add:
                raise ValueError("Saved next-roll entitlement does not match the current receipt")
            if receipt.assets != state.character.assets:
                raise ValueError("Saved asset ownership does not match the current receipt")
            if tech and (not receipt.investigation or receipt.investigation.tech != tech):
                raise ValueError("Saved Tech history does not match the current receipt")
        if tech:
            initial = cls._view_at(connection, tech.initial_revision).investigation
            if initial is None or initial.stage != "awaiting_tech" or initial.roll != tech.initial:
                raise ValueError("Saved Tech throw does not match its initial receipt")
            if tech.choice_revision is not None:
                accepted = cls._view_at(connection, tech.choice_revision).investigation
                if accepted is None or accepted.tech != tech:
                    raise ValueError("Saved Tech choice does not match its receipt")
        if state.next_roll_add or spent:
            sources = {roll.add_source for roll in spent}
            if state.next_roll_add is not None:
                sources.add(state.next_roll_add)
            for source in sources:
                origin = cls._view_at(connection, source.earned_revision)
                result = origin.investigation
                if (origin.next_roll_add != source or origin.action_id != source.action_id
                    or result is None or result.move_id != SECURE_ADVANTAGE
                    or (result.world_move is None and result.adventure.earned_add != source)
                    or (result.world_move is not None and (
                        result.stage != "completed" or result.final.outcome == "miss"
                        or (result.final.outcome != "strong_hit" and result.world_move.selected != "next_roll_add")
                    ))):
                    raise ValueError("Next-roll add lacks an earning Secure an Advantage receipt")
            for roll in spent:
                consumed = cls._view_at(connection, roll.add_used_revision)
                if roll not in _recorded_rolls(consumed):
                    raise ValueError("Saved add use does not match its consumption receipt")
        return state

    @staticmethod
    def _view_at(connection: sqlite3.Connection, revision: int) -> TurnView:
        row = connection.execute("SELECT event FROM turn_log WHERE revision = ?", (revision,)).fetchone()
        if row is None:
            raise ValueError("Missing journal receipt for a next-roll add")
        return TurnEvent.model_validate_json(row[0]).view

    def load(self) -> CampaignState:
        """Read internal authoritative state. Use the controller for player views."""
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            return self._load(connection)

    def history(self) -> tuple[TurnEvent, ...]:
        """Read technical history, including internal proposals."""
        with closing(self._connect()) as connection:
            self._check_schema(connection)
            rows = connection.execute("SELECT event FROM turn_log ORDER BY revision")
            return tuple(TurnEvent.model_validate_json(row[0]) for row in rows)

    def receipt(self, operation_id: str) -> TurnEvent | None:
        with closing(self._connect()) as connection:
            self._check_schema(connection)
            row = connection.execute("SELECT event FROM turn_log WHERE operation_id = ?", (operation_id,)).fetchone()
            return TurnEvent.model_validate_json(row[0]) if row else None

    def last_view(self) -> TurnView | None:
        with closing(self._connect()) as connection:
            self._check_schema(connection)
            row = connection.execute("SELECT event FROM turn_log ORDER BY revision DESC LIMIT 1").fetchone()
            return TurnEvent.model_validate_json(row[0]).view if row else None

    def backup(self, destination: Path) -> None:
        """Export a consistent SQLite snapshot without overwriting an existing file."""
        destination = destination.resolve()
        with destination.open("xb"):
            pass
        try:
            with closing(self._connect()) as source, closing(sqlite3.connect(destination)) as target:
                self._check_schema(source)
                source.backup(target)
            copy = CampaignStore(destination)
            copy.load()
            copy.history()
        except BaseException:
            destination.unlink()
            raise

    @classmethod
    def restore(cls, source: Path, destination: Path) -> "CampaignStore":
        """Restore as a separate campaign file, preserving the source and its history."""
        cls(source).backup(destination)
        return cls(destination)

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
            if operation.operation_id.startswith("play/"):
                # The final suffix is one of the orchestration-owned step IDs.
                relative = operation.operation_id.removeprefix("play/")
                input_id = relative.split("/", 1)[0]
                active = connection.execute(
                    "SELECT 1 FROM player_input WHERE input_id=? AND result_revision IS NULL AND rejected IS NULL",
                    (input_id,),
                ).fetchone()
                if active is None:
                    raise OperationConflict("The browser input is no longer active")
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
                operation=operation, previous_momentum=state.character.momentum.current, view=view,
                world_delta=_world_delta(state.world, updated.world),
            )
            connection.execute(
                "UPDATE campaign SET state = ? WHERE singleton = 1", (updated.model_dump_json(round_trip=True),)
            )
            connection.execute(
                "INSERT INTO turn_log VALUES (?, ?, ?, ?, ?)",
                (revision, operation.operation_id, operation.action_id, int(started), event.model_dump_json(round_trip=True)),
            )
            return view
