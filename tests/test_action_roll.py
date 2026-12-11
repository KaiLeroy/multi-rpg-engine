from dataclasses import FrozenInstanceError
from itertools import product

import pytest

from starforged.rules import action_roll
from starforged.rules.action_roll import resolve_action_roll, roll_action


@pytest.mark.parametrize("base_value", range(6))
@pytest.mark.parametrize("adds", range(6))
def test_every_ordered_dice_combination(base_value, adds):
    for d6, first, second in product(range(1, 7), range(1, 11), range(1, 11)):
        result = resolve_action_roll(
            action_die=d6,
            challenge_die_1=first,
            challenge_die_2=second,
            base_value=base_value,
            adds=adds,
        )
        total = d6 + base_value + adds
        score = total if total < 10 else 10
        low, high = sorted((first, second))
        if score <= low:
            outcome = "miss"
        elif score <= high:
            outcome = "weak_hit"
        else:
            outcome = "strong_hit"
        case = (d6, first, second, base_value, adds)
        assert (result.action_die, *result.challenge_dice, result.base_value, result.adds) == case
        assert (result.uncapped_total, result.action_score) == (total, score), case
        assert result.challenges_beaten == (first < score, second < score), case
        assert result.outcome == outcome, case
        assert result.match is (low == high), case


@pytest.mark.parametrize(
    ("dice", "base", "adds", "total", "score", "comparisons", "outcome", "match"),
    [
        ((1, 1, 2), 0, 0, 1, 1, (False, False), "miss", False),
        ((5, 4, 5), 0, 0, 5, 5, (True, False), "weak_hit", False),
        ((5, 4, 4), 0, 0, 5, 5, (True, True), "strong_hit", True),
        ((5, 5, 5), 0, 0, 5, 5, (False, False), "miss", True),
        ((6, 10, 10), 5, 9, 20, 10, (False, False), "miss", True),
        ((6, 9, 10), 4, 0, 10, 10, (True, False), "weak_hit", False),
    ],
)
def test_named_boundaries(dice, base, adds, total, score, comparisons, outcome, match):
    d6, first, second = dice
    result = resolve_action_roll(
        action_die=d6,
        challenge_die_1=first,
        challenge_die_2=second,
        base_value=base,
        adds=adds,
    )
    assert (result.uncapped_total, result.action_score) == (total, score)
    assert result.challenges_beaten == comparisons
    assert (result.outcome, result.match) == (outcome, match)


def test_challenge_order_symmetry():
    forward = resolve_action_roll(
        action_die=5, challenge_die_1=4, challenge_die_2=6, base_value=0
    )
    reverse = resolve_action_roll(
        action_die=5, challenge_die_1=6, challenge_die_2=4, base_value=0
    )
    assert forward.adds == 0
    assert forward.action_score == reverse.action_score
    assert forward.outcome == reverse.outcome
    assert forward.match == reverse.match
    assert forward.challenge_dice == reverse.challenge_dice[::-1]
    assert forward.challenges_beaten == reverse.challenges_beaten[::-1]


_FIELDS = dict(action_die=4, challenge_die_1=5, challenge_die_2=6, base_value=2, adds=0)


@pytest.mark.parametrize("field", _FIELDS)
@pytest.mark.parametrize("value", [True, False, 2.0, "2", None])
def test_invalid_input_types(field, value):
    with pytest.raises(TypeError, match=field):
        resolve_action_roll(**(_FIELDS | {field: value}))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("action_die", 0), ("action_die", 7),
        ("challenge_die_1", 0), ("challenge_die_1", 11),
        ("challenge_die_2", 0), ("challenge_die_2", 11),
        ("base_value", -1), ("base_value", 6), ("adds", -1),
    ],
)
def test_input_ranges(field, value):
    with pytest.raises(ValueError, match=field):
        resolve_action_roll(**(_FIELDS | {field: value}))


def test_result_is_immutable():
    result = resolve_action_roll(**_FIELDS)
    with pytest.raises(FrozenInstanceError):
        result.action_score = 0
    with pytest.raises(TypeError):
        result.challenge_dice[0] = 10
    with pytest.raises(TypeError):
        result.challenges_beaten[0] = False


def test_engine_draws_exactly_one_d6_and_two_d10s():
    sides_seen = []
    values = iter((5, 6, 7))

    def dice_source(sides):
        sides_seen.append(sides)
        return next(values)

    result = roll_action(base_value=2, adds=1, dice_source=dice_source)

    assert sides_seen == [6, 10, 10]
    assert (result.action_die, result.challenge_dice) == (5, (6, 7))
    assert (result.action_score, result.outcome) == (8, "strong_hit")


@pytest.mark.parametrize(
    ("values", "error", "field"),
    [
        ((7, 1, 1), ValueError, "action_die"),
        ((1, True, 1), TypeError, "challenge_die_1"),
        ((1, 1, 0), ValueError, "challenge_die_2"),
    ],
)
def test_engine_rejects_invalid_dice_without_reroll(values, error, field):
    rolls = iter(values)
    with pytest.raises(error, match=field):
        roll_action(base_value=0, dice_source=lambda sides: next(rolls))


def test_default_source_requests_unbiased_die_ranges(monkeypatch):
    bounds = []
    samples = iter((0, 9, 0))

    def randbelow(bound):
        bounds.append(bound)
        return next(samples)

    monkeypatch.setattr(action_roll, "randbelow", randbelow)
    result = roll_action(base_value=0)

    assert bounds == [6, 10, 10]
    assert (result.action_die, result.challenge_dice) == (1, (10, 1))
