"""Read-only access to the pinned Starforged reference data."""

from collections.abc import Mapping
from hashlib import sha256
import json
from pathlib import Path
from types import MappingProxyType
from typing import Any

from jsonschema import Draft7Validator

DATASWORN_VERSION = "0.0.10"
STARFORGED_SHA256 = "b42678352dbe0f547fa8b89d8978690db0efd2985594332b8334dde2614b5ce5"
SCHEMA_SHA256 = "a62dff5c2bdc583d94166c716846c1f873db9f8243415539de723be00e8cbbd7"

_CORE_ORACLE_IDS = frozenset(
    f"starforged/oracles/core/{name}" for name in ("action", "theme", "descriptor", "focus")
)

type Record = Mapping[str, Any]


def _read_pinned_json(path: Path, expected_hash: str) -> dict:
    raw = path.read_bytes()
    actual_hash = sha256(raw).hexdigest()
    if actual_hash != expected_hash:
        raise ValueError(f"{path}: expected SHA-256 {expected_hash}, got {actual_hash}")
    return json.loads(raw)


def _freeze_and_index(value: Any, index: dict[str, Record]) -> Any:
    if isinstance(value, dict):
        record = MappingProxyType({
            key: _freeze_and_index(child, index) for key, child in value.items()
        })
        if "_id" in record:
            record_id = record["_id"]
            if record_id in index:
                raise ValueError(f"Duplicate Datasworn ID: {record_id}")
            index[record_id] = record
        return record
    if isinstance(value, list):
        return tuple(_freeze_and_index(child, index) for child in value)
    return value


def _simple_d100_row(table: Record, roll: int) -> Record:
    if type(roll) is not int:
        raise TypeError("Oracle roll must be an integer")
    if table.get("oracle_type") != "table_text" or table.get("dice") != "1d100":
        raise ValueError("Expected a simple 1d100 text table")
    if not 1 <= roll <= 100:
        raise ValueError(f"Oracle roll {roll} is outside 1–100")

    rows = table.get("rows")
    if not isinstance(rows, (list, tuple)):
        raise ValueError("Expected a sequence of simple oracle rows")
    next_min = 1
    match = None
    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError("Expected a simple oracle row")
        low, high = row.get("min"), row.get("max")
        if (
            type(low) is not int
            or type(high) is not int
            or low != next_min
            or not low <= high <= 100
            or not isinstance(row.get("text"), str)
            or row.keys() - {"min", "max", "text", "_i18n"}
        ):
            raise ValueError("Expected contiguous simple oracle rows covering 1–100")
        if low <= roll <= high:
            match = row
        next_min = high + 1
    if next_min != 101 or match is None:
        raise ValueError("Expected contiguous simple oracle rows covering 1–100")
    return match


class ReferenceRepository:
    """Validate local source files and expose immutable records by canonical ID."""

    def __init__(self, directory: Path) -> None:
        data = _read_pinned_json(directory / "starforged.json", STARFORGED_SHA256)
        schema = _read_pinned_json(directory / "datasworn.schema.json", SCHEMA_SHA256)
        if data.get("datasworn_version") != DATASWORN_VERSION:
            raise ValueError(f"Expected Datasworn {DATASWORN_VERSION}")
        Draft7Validator.check_schema(schema)
        # The pinned schema uses only internal references.
        Draft7Validator(schema).validate(data)

        index: dict[str, Record] = {}
        self._root: Record = _freeze_and_index(data, index)
        self._index = MappingProxyType(index)

    def ids(self) -> tuple[str, ...]:
        return tuple(self._index)

    def get(self, record_id: str, *, expected_type: str | None = None) -> Record:
        try:
            record = self._index[record_id]
        except KeyError:
            raise KeyError(f"Unknown Datasworn ID: {record_id}") from None

        actual_type = record.get("type")
        if expected_type is not None and actual_type != expected_type:
            raise TypeError(f"{record_id}: expected {expected_type!r}, got {actual_type!r}")
        return record

    def standard_moves(self) -> tuple[Record, ...]:
        return tuple(
            move
            for category in self._root["moves"].values()
            for move in category["contents"].values()
        )

    def assets(self) -> tuple[Record, ...]:
        return tuple(record for record in self._index.values() if record.get("type") == "asset")

    def oracle_tables(self) -> tuple[Record, ...]:
        return tuple(
            record for record in self._index.values() if record.get("type") == "oracle_rollable"
        )

    def truths(self) -> tuple[Record, ...]:
        return tuple(self._root["truths"].values())

    def percentile_table(self, table_id: str) -> tuple[Record, ...]:
        """Require a full table with one source row per possible percentile draw."""
        table = self.get(table_id, expected_type="oracle_rollable")
        if table.get("dice") != "1d100" or table_id.startswith("starforged/oracles/moves/pay_the_price"):
            raise ValueError("Expected a supported imported 1d100 table")
        rows = tuple(row for row in table.get("rows", ()) if row.get("min") is not None)
        next_min = 1
        for row in rows:
            low, high = row.get("min"), row.get("max")
            if (type(low) is not int or type(high) is not int or low != next_min
                or not low <= high <= 100 or not isinstance(row.get("text"), str)):
                raise ValueError("This table requires an unsupported interpretation")
            next_min = high + 1
        if next_min != 101:
            raise ValueError("The table must cover every percentile draw")
        return rows

    def percentile_row(self, table_id: str, roll: int) -> Record:
        """Read an imported row while retaining extra columns and references."""
        if type(roll) is not int or not 1 <= roll <= 100:
            raise ValueError("Expected a percentile result from 1 to 100")
        return next(row for row in self.percentile_table(table_id) if row["min"] <= roll <= row["max"])

    def oracle_row(self, table_id: str, roll: int) -> Record:
        table = self.get(table_id, expected_type="oracle_rollable")
        if table_id not in _CORE_ORACLE_IDS:
            raise ValueError(f"Oracle row lookup is unsupported for {table_id}")
        return _simple_d100_row(table, roll)
