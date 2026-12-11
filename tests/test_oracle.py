from dataclasses import FrozenInstanceError
from itertools import product
from pathlib import Path
import subprocess
import sys

import pytest

from starforged.rules import action_roll
from starforged.rules.oracle import (
    Odds,
    resolve_core_oracle,
    resolve_percentile,
    resolve_pick_two,
    resolve_yes_no,
    roll_core_oracle,
    roll_percentile,
)
from starforged.rules.reference import ReferenceRepository

_DATA_DIR = Path(__file__).resolve().parents[1] / "data/datasworn"
_CORE = "starforged/oracles/core/"
_PAY_THE_PRICE = "starforged/oracles/moves/pay_the_price"


@pytest.fixture(scope="module")
def reference():
    return ReferenceRepository(_DATA_DIR)


@pytest.fixture
def no_randomness(monkeypatch):
    def unexpected_roll(_):
        pytest.fail("Unexpected random draw")

    monkeypatch.setattr(action_roll, "randbelow", unexpected_roll)


def for_value(value):
    """Construct test digits using decimal text, independently of the resolver."""
    tens, units = map(int, f"{value % 100:02d}")
    return resolve_percentile(tens, units)


def test_all_ordered_percentile_pairs(no_randomness):
    expected_values = [100, *range(1, 100)]
    actual = []
    for expected, (tens, units) in zip(expected_values, product(range(10), repeat=2), strict=True):
        roll = resolve_percentile(tens, units)
        assert (roll.tens, roll.units) == (tens, units)
        assert roll.value == expected
        assert roll.match is (expected in {11, 22, 33, 44, 55, 66, 77, 88, 99, 100})
        actual.append(roll.value)
    assert sorted(actual) == list(range(1, 101))


@pytest.mark.parametrize(
    ("digits", "expected"), [((0, 0), 100), ((0, 1), 1), ((0, 9), 9), ((1, 0), 10), ((9, 9), 99)]
)
def test_percentile_notation(digits, expected):
    assert resolve_percentile(*digits).value == expected


@pytest.mark.parametrize("value", [True, False, "3", 3.0, None])
def test_percentile_rejects_non_integer_digits(value):
    with pytest.raises(TypeError, match="tens"):
        resolve_percentile(value, 0)
    with pytest.raises(TypeError, match="units"):
        resolve_percentile(0, value)


@pytest.mark.parametrize("value", [-1, 10])
def test_percentile_rejects_out_of_range_digits(value):
    with pytest.raises(ValueError, match="tens"):
        resolve_percentile(value, 9)
    with pytest.raises(ValueError, match="units"):
        resolve_percentile(9, value)


def test_default_percentile_source_uses_two_unbiased_ranges(monkeypatch):
    calls = []
    faces = iter((9, 0))

    def randbelow(bound):
        calls.append(bound)
        return next(faces)

    monkeypatch.setattr(action_roll, "randbelow", randbelow)
    roll = roll_percentile()
    assert calls == [10, 10]
    assert (roll.tens, roll.units, roll.value, roll.match) == (0, 1, 1, False)


@pytest.mark.parametrize(
    ("faces", "error", "field"),
    [
        ((0, 10), ValueError, "tens"),
        ((10, 11), ValueError, "units"),
        ((True, 1), TypeError, "tens"),
        ((7, 7.0), TypeError, "units"),
    ],
)
def test_invalid_rng_faces_are_rejected_before_conversion(faces, error, field):
    calls = []
    values = iter(faces)

    def dice_source(sides):
        calls.append(sides)
        return next(values)

    with pytest.raises(error, match=field):
        roll_percentile(dice_source=dice_source)
    assert calls == [10, 10]


@pytest.mark.parametrize(
    ("odds", "slug", "threshold"),
    [
        (Odds.SMALL_CHANCE, "small_chance", 10),
        (Odds.UNLIKELY, "unlikely", 25),
        (Odds.FIFTY_FIFTY, "fifty_fifty", 50),
        (Odds.LIKELY, "likely", 75),
        (Odds.ALMOST_CERTAIN, "almost_certain", 90),
    ],
)
def test_all_yes_no_values_match_imported_cutoffs(reference, no_randomness, odds, slug, threshold):
    table_id = f"starforged/oracles/moves/ask_the_oracle/{slug}"
    yes, no = reference.get(table_id, expected_type="oracle_rollable")["rows"]
    assert (yes["min"], yes["max"], yes["text"]) == (1, threshold, "Yes")
    assert (no["min"], no["max"], no["text"]) == (threshold + 1, 100, "No")

    for value in range(1, 101):
        roll = for_value(value)
        result = resolve_yes_no(odds, roll)
        expected_match = value in {11, 22, 33, 44, 55, 66, 77, 88, 99, 100}
        assert (result.odds, result.table_id, result.threshold) == (odds, table_id, threshold)
        assert result.roll is roll
        assert result.answer == ("yes" if value in range(1, threshold + 1) else "no")
        assert result.twist_eligible is expected_match
        assert result.follow_up == ("consider_twist" if expected_match else None)
    assert result.answer == "no"
    assert result.follow_up == "consider_twist"


@pytest.mark.parametrize(("value", "selected"), [(75, "likely"), (76, "otherwise"), (77, "otherwise")])
def test_pick_two_uses_the_likely_slot(value, selected, no_randomness):
    roll = for_value(value)
    result = resolve_pick_two(roll)
    assert result.selected == selected
    assert result.yes_no.odds is Odds.LIKELY
    assert result.yes_no.threshold == 75
    assert result.yes_no.roll is roll
    assert result.yes_no.twist_eligible is (value == 77)


def test_invalid_odds_and_unvalidated_rolls(reference):
    with pytest.raises(ValueError):
        resolve_yes_no("certain", for_value(10))
    with pytest.raises(TypeError, match="PercentileRoll"):
        resolve_yes_no(Odds.LIKELY, 10)
    with pytest.raises(TypeError, match="PercentileRoll"):
        resolve_core_oracle(reference, _CORE + "action", 10)


@pytest.mark.parametrize("name", ["action", "theme", "descriptor", "focus"])
def test_all_core_values_retain_exact_rows(reference, no_randomness, name):
    table_id = _CORE + name
    rows = reference.get(table_id, expected_type="oracle_rollable")["rows"]
    for value in range(1, 101):
        roll = for_value(value)
        expected_row = next(row for row in rows if row["min"] <= value <= row["max"])
        result = resolve_core_oracle(reference, table_id, roll)
        assert result.table_id == table_id
        assert result.roll is roll
        assert result.row is expected_row
        assert result.roll.match is (value in {11, 22, 33, 44, 55, 66, 77, 88, 99, 100})
        assert not hasattr(result, "follow_up")
        assert not hasattr(result, "twist_eligible")


@pytest.mark.parametrize(("first", "second"), [("action", "theme"), ("descriptor", "focus")])
def test_core_pair_draws_are_independent(reference, first, second):
    calls = []
    faces = iter((1, 1, 10, 10))

    def dice_source(sides):
        calls.append(sides)
        return next(faces)

    first_result = roll_core_oracle(reference, _CORE + first, dice_source=dice_source)
    second_result = roll_core_oracle(reference, _CORE + second, dice_source=dice_source)
    assert calls == [10, 10, 10, 10]
    assert first_result.roll == resolve_percentile(1, 1)
    assert second_result.roll == resolve_percentile(0, 0)
    assert first_result.row is reference.oracle_row(_CORE + first, 11)
    assert second_result.row is reference.oracle_row(_CORE + second, 100)


def test_pay_the_price_is_raw_reference_only(reference, no_randomness):
    record = reference.get(_PAY_THE_PRICE, expected_type="oracle_rollable")
    assert record["_id"] == _PAY_THE_PRICE
    assert record["rows"][-1]["text"] == "Roll twice"
    assert record["rows"][-1]["oracle_rolls"][0]["number_of_rolls"] == 2
    for call in (
        lambda: reference.oracle_row(_PAY_THE_PRICE, 100),
        lambda: resolve_core_oracle(reference, _PAY_THE_PRICE, for_value(100)),
        lambda: roll_core_oracle(reference, _PAY_THE_PRICE),
    ):
        with pytest.raises(ValueError, match="unsupported"):
            call()


def test_malformed_core_table_is_rejected_before_rng(reference, monkeypatch, no_randomness):
    table_id = _CORE + "action"
    bad_table = {**reference.get(table_id), "dice": "2d6"}
    monkeypatch.setattr(reference, "_index", {table_id: bad_table})
    with pytest.raises(ValueError, match="simple 1d100"):
        roll_core_oracle(reference, table_id)


def test_oracle_results_are_immutable(reference):
    roll = for_value(11)
    core = resolve_core_oracle(reference, _CORE + "action", roll)
    yes_no = resolve_yes_no(Odds.LIKELY, roll)
    pick = resolve_pick_two(roll)
    for value, field in ((roll, "tens"), (core, "row"), (yes_no, "answer"), (pick, "selected")):
        with pytest.raises(FrozenInstanceError):
            setattr(value, field, None)
    with pytest.raises(TypeError):
        core.row["text"] = "changed"


def test_installed_offline_oracle_api(tmp_path):
    subprocess.run(
        [
            sys.executable, "-I", "-c",
            "from pathlib import Path; import sys; "
            "from starforged.rules.oracle import resolve_percentile, resolve_core_oracle; "
            "from starforged.rules.reference import ReferenceRepository; "
            "reference = ReferenceRepository(Path(sys.argv[1])); "
            "result = resolve_core_oracle(reference, 'starforged/oracles/core/action', "
            "resolve_percentile(0, 0)); assert result.row['text'] == 'Withdraw'",
            str(_DATA_DIR),
        ],
        cwd=tmp_path,
        check=True,
    )
