import json
from pathlib import Path
import subprocess
import sys

import pytest
from jsonschema import Draft7Validator

from starforged.rules.reference import (
    ReferenceRepository,
    _freeze_and_index,
    _simple_d100_row,
)

DATA_DIR = Path(__file__).resolve().parents[1] / "data/datasworn"
FACE_DANGER = "starforged/moves/adventure/face_danger"
CORE = "starforged/oracles/core/"
NESTED_MOVE = "starforged/assets/path/empath/abilities/0/moves/read_heart"


@pytest.fixture(scope="module")
def reference():
    return ReferenceRepository(DATA_DIR)


def test_schema_and_version(reference):
    document = json.loads((DATA_DIR / "starforged.json").read_bytes())
    schema = json.loads((DATA_DIR / "datasworn.schema.json").read_bytes())
    assert schema["$schema"] == "http://json-schema.org/draft-07/schema#"
    Draft7Validator(schema).validate(document)
    assert reference.get("starforged")["datasworn_version"] == "0.0.10"


@pytest.mark.parametrize("name", ["starforged.json", "datasworn.schema.json"])
def test_rejects_hash_mismatch(tmp_path, name):
    for path in DATA_DIR.glob("*.json"):
        raw = path.read_bytes()
        (tmp_path / path.name).write_bytes(raw + b"\n" if path.name == name else raw)
    with pytest.raises(ValueError, match=rf"{name}: expected SHA-256"):
        ReferenceRepository(tmp_path)


def test_snapshot_counts_and_nested_move(reference):
    root = reference.get("starforged")
    ids = reference.ids()
    standard_moves = reference.standard_moves()
    assert len(ids) == len(set(ids)) == 833
    assert len(root["moves"]) == 12
    assert len(standard_moves) == 56
    assert len(root["assets"]) == 6
    assert len(reference.assets()) == 87
    assert len(root["oracles"]) == 14
    assert len(reference.oracle_tables()) == 262

    typed_moves = {record_id for record_id in ids if reference.get(record_id).get("type") == "move"}
    standard_ids = {move["_id"] for move in standard_moves}
    nested_ids = typed_moves - standard_ids
    assert len(typed_moves) == 68
    assert len(nested_ids) == 12
    nested_asset_ids = {
        move["_id"]
        for asset in reference.assets()
        for ability in asset["abilities"]
        for move in ability.get("moves", {}).values()
    }
    assert nested_ids == nested_asset_ids
    assert reference.get(NESTED_MOVE, expected_type="move")["name"] == "Read Heart"


def test_lookup_and_immutability(reference):
    move = reference.get(FACE_DANGER, expected_type="move")
    assert move["name"] == "Face Danger"
    tech = reference.get("starforged/assets/path/tech", expected_type="asset")
    assert tech["abilities"][0]["_id"] == "starforged/assets/path/tech/abilities/0"
    assert reference.get(tech["abilities"][0]["_id"]) is tech["abilities"][0]
    with pytest.raises(TypeError):
        move["_source"]["page"] = 0
    with pytest.raises(KeyError, match="Unknown Datasworn ID"):
        reference.get("starforged/moves/adventure/missing")
    with pytest.raises(TypeError, match="expected 'asset'"):
        reference.get(FACE_DANGER, expected_type="asset")


def test_duplicate_id_rejection():
    with pytest.raises(ValueError, match="Duplicate Datasworn ID: same"):
        _freeze_and_index({"_id": "same", "nested": [{"_id": "same"}]}, {})


@pytest.mark.parametrize(
    ("name", "first", "last"),
    [
        ("action", "Abandon", "Withdraw"),
        ("theme", "Ability", "World"),
        ("descriptor", "Abandoned", "Violent"),
        ("focus", "Alarm", "Wreckage"),
    ],
)
def test_core_oracle_boundaries_and_raw_metadata(reference, name, first, last):
    table_id = CORE + name
    table = reference.get(table_id)
    assert reference.oracle_row(table_id, 1)["text"] == first
    assert reference.oracle_row(table_id, 100)["text"] == last
    assert reference.oracle_row(table_id, 2) is table["rows"][1]
    assert "_i18n" in reference.oracle_row(table_id, 1)


@pytest.mark.parametrize("roll", [0, 101])
def test_out_of_range_oracle_roll(reference, roll):
    with pytest.raises(ValueError, match="outside"):
        reference.oracle_row(CORE + "action", roll)


@pytest.mark.parametrize("roll", [True, 1.0, "1"])
def test_non_integer_oracle_roll(reference, roll):
    with pytest.raises(TypeError, match="integer"):
        reference.oracle_row(CORE + "action", roll)


def test_unsupported_oracle(reference):
    with pytest.raises(ValueError, match="unsupported"):
        reference.oracle_row("starforged/oracles/moves/pay_the_price", 1)
    with pytest.raises(TypeError, match="oracle_rollable"):
        reference.oracle_row(FACE_DANGER, 1)


def test_inclusive_range_and_gapped_table():
    first = {"min": 1, "max": 50, "text": "First"}
    last = {"min": 51, "max": 100, "text": "Last"}
    table = {"oracle_type": "table_text", "dice": "1d100", "rows": [first, last]}
    assert _simple_d100_row(table, 50) is first
    assert _simple_d100_row(table, 51) is last
    last["min"] = 52
    with pytest.raises(ValueError, match="contiguous"):
        _simple_d100_row(table, 10)


def test_import_from_external_working_directory(tmp_path):
    subprocess.run(
        [
            sys.executable, "-I", "-c",
            "from pathlib import Path; import sys; "
            "from starforged.rules.reference import ReferenceRepository; "
            "assert len(ReferenceRepository(Path(sys.argv[1])).ids()) == 833",
            str(DATA_DIR),
        ],
        cwd=tmp_path,
        check=True,
    )


@pytest.mark.parametrize("cache_state", ["valid", "corrupt", "missing"])
def test_schema_setup_offline_cache(tmp_path, monkeypatch, cache_state):
    root = DATA_DIR.parents[1]
    script = tmp_path / "scripts/fetch_reference_schema.py"
    script.parent.mkdir()
    script.write_bytes((root / "scripts/fetch_reference_schema.py").read_bytes())
    cache = tmp_path / "data/datasworn/datasworn.schema.json"
    cache.parent.mkdir(parents=True)
    if cache_state != "missing":
        raw = (DATA_DIR / cache.name).read_bytes()
        cache.write_bytes(raw if cache_state == "valid" else raw + b"\n")

    monkeypatch.setenv("UV_OFFLINE", "1")
    result = subprocess.run(
        [sys.executable, "-I", str(script)], cwd=tmp_path, capture_output=True, text=True
    )
    if cache_state == "valid":
        assert result.returncode == 0, result.stderr
        assert cache.read_bytes() == raw
    else:
        assert result.returncode != 0
        if cache_state == "corrupt":
            assert "SHA-256 mismatch" in result.stderr
            assert cache.read_bytes() == raw + b"\n"
        else:
            assert "No cached schema" in result.stderr
            assert not cache.exists()
