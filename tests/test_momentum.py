from dataclasses import FrozenInstanceError
from itertools import product

import pytest

from starforged.rules import action_roll
from starforged.rules.action_roll import resolve_action_roll
from starforged.rules.momentum import Momentum, evaluate_momentum, finalize_momentum_roll


def ordinary_roll(d6=4, first=5, second=8, base=2, adds=0):
    return resolve_action_roll(
        action_die=d6,
        challenge_die_1=first,
        challenge_die_2=second,
        base_value=base,
        adds=adds,
    )


@pytest.mark.parametrize("count", range(11))
def test_impact_limits_and_reset(count):
    momentum = Momentum(0, count)
    assert momentum.maximum == (10 - count)
    assert momentum.reset == (2, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0)[count]
    assert Momentum(momentum.maximum, count).gain(1).actual_change == 0


def test_impact_count_recalculates_limits_without_free_gain():
    before = Momentum(9)
    reduced = before.with_applicable_impacts(3)
    assert reduced == Momentum(7, 3)
    assert (reduced.maximum, reduced.reset) == (7, 0)
    assert reduced.with_applicable_impacts(0) == Momentum(7)
    assert before == Momentum(9)


@pytest.mark.parametrize(
    ("before", "method", "amount", "after", "actual", "unfulfilled"),
    [
        (Momentum(7, 2), "gain", 5, 8, 1, 0),
        (Momentum(-6), "gain", 4, -2, 4, 0),
        (Momentum(-3), "lose", 3, -6, -3, 0),
        (Momentum(-4), "lose", 5, -6, -2, 3),
        (Momentum(-6), "lose", 3, -6, 0, 3),
        (Momentum(-6), "lose", 0, -6, 0, 0),
        (Momentum(4), "gain", 0, 4, 0, 0),
    ],
)
def test_meter_change(before, method, amount, after, actual, unfulfilled):
    result = getattr(before, method)(amount)
    assert result.momentum == Momentum(after, before.applicable_impacts)
    assert (result.actual_change, result.unfulfilled_loss) == (actual, unfulfilled)


@pytest.mark.parametrize("value", [True, False, 2.0, "2", None])
def test_momentum_inputs_reject_non_integer_types(value):
    for call in (
        lambda: Momentum(value),
        lambda: Momentum(0, value),
        lambda: Momentum(0).with_applicable_impacts(value),
        lambda: Momentum(0).gain(value),
        lambda: Momentum(0).lose(value),
    ):
        with pytest.raises(TypeError):
            call()


@pytest.mark.parametrize(
    "call",
    [
        lambda: Momentum(-7),
        lambda: Momentum(11),
        lambda: Momentum(9, 2),
        lambda: Momentum(0, -1),
        lambda: Momentum(0, 11),
        lambda: Momentum(0).with_applicable_impacts(11),
        lambda: Momentum(0).gain(-1),
        lambda: Momentum(0).lose(-1),
    ],
)
def test_momentum_inputs_reject_out_of_range_values(call):
    with pytest.raises(ValueError):
        call()


@pytest.mark.parametrize(("face", "negative"), tuple(product(range(1, 7), range(-6, 0))))
def test_negative_momentum_cancels_exactly_matching_action_die(face, negative):
    original = ordinary_roll(d6=face, first=2, second=2, base=1, adds=1)
    result = evaluate_momentum(original, Momentum(negative))
    expected_die = 0 if -negative == face else face
    assert result.original is original
    assert result.original.action_die == face
    assert result.effective_action_die == expected_die
    assert result.action_die_cancelled is (expected_die == 0)
    assert result.uncapped_total == result.action_score == 2 + expected_die
    assert result.challenges_beaten == (expected_die > 0,) * 2
    assert result.outcome == ("strong_hit" if expected_die else "miss")
    assert result.match is True
    assert result.burn_preview is None


@pytest.mark.parametrize(("base", "adds", "total", "score"), [(0, 0, 0, 0), (5, 9, 14, 10)])
def test_cancellation_preserves_uncapped_total_and_allows_zero(base, adds, total, score):
    original = ordinary_roll(d6=6, first=9, second=10, base=base, adds=adds)
    result = evaluate_momentum(original, Momentum(-6))
    assert (result.uncapped_total, result.action_score) == (total, score)
    assert result.challenges_beaten == (score == 10, False)
    assert result.outcome == ("weak_hit" if score else "miss")
    assert result.match is False
    assert result.original.uncapped_total == total + 6


@pytest.mark.parametrize(
    ("challenges", "momentum", "original_outcome", "burn_outcome", "beaten"),
    [
        ((6, 8), 8, "miss", "weak_hit", (True, False)),
        ((6, 8), 9, "miss", "strong_hit", (True, True)),
        ((5, 8), 9, "weak_hit", "strong_hit", (True, True)),
        ((6, 6), 7, "miss", "strong_hit", (True, True)),
        ((8, 6), 8, "miss", "weak_hit", (False, True)),
    ],
)
def test_burn_preview_and_explicit_choice(
    challenges, momentum, original_outcome, burn_outcome, beaten, monkeypatch
):
    original = ordinary_roll(first=challenges[0], second=challenges[1])
    state = Momentum(momentum)

    def unexpected_rng(_):
        pytest.fail("Momentum evaluation and finalization must not request RNG")

    monkeypatch.setattr(action_roll, "randbelow", unexpected_rng)
    pending = evaluate_momentum(original, state)
    assert pending.original is original
    assert original.challenge_dice == challenges
    assert original.action_die == 4
    assert original.action_score == pending.action_score == 6
    assert original.outcome == pending.outcome == original_outcome
    assert pending.match is (challenges[0] == challenges[1])
    preview = pending.burn_preview
    assert preview is not None
    assert (preview.action_score, preview.outcome, preview.challenges_beaten) == (
        momentum, burn_outcome, beaten
    )

    declined = finalize_momentum_roll(pending, burn=False)
    assert declined.momentum is state
    assert (declined.burned, declined.action_score, declined.outcome) == (
        False, 6, original_outcome
    )
    assert declined.challenges_beaten == original.challenges_beaten

    burned = finalize_momentum_roll(pending, burn=True)
    assert burned.roll is pending
    assert burned.burned is True
    assert (burned.action_score, burned.outcome, burned.challenges_beaten) == (
        momentum, burn_outcome, beaten
    )
    assert burned.momentum == Momentum(2)
    assert state.current == momentum
    with pytest.raises(TypeError, match="pending momentum roll"):
        finalize_momentum_roll(burned, burn=True)


@pytest.mark.parametrize(
    ("challengers", "momentum"),
    [((3, 4), 10), ((5, 10), 10), ((10, 10), 10), ((6, 8), 6), ((6, 8), 0), ((6, 8), -4)],
)
def test_burn_unavailable_without_an_improved_outcome(challengers, momentum):
    roll = ordinary_roll(first=challengers[0], second=challengers[1])
    pending = evaluate_momentum(roll, Momentum(momentum))
    assert pending.burn_preview is None
    with pytest.raises(ValueError, match="cannot improve"):
        finalize_momentum_roll(pending, burn=True)


@pytest.mark.parametrize(("count", "reset"), [(0, 2), (1, 1), (2, 0), (3, 0)])
def test_burn_reset_precedes_subsequent_gain(count, reset):
    roll = ordinary_roll(first=6, second=6)
    pending = evaluate_momentum(roll, Momentum(7, count))
    burned = finalize_momentum_roll(pending, burn=True)
    assert burned.momentum == Momentum(reset, count)
    assert burned.momentum.gain(3).momentum == Momentum(reset + 3, count)


def test_momentum_values_are_immutable_and_choice_must_be_explicit():
    state = Momentum(9)
    pending = evaluate_momentum(ordinary_roll(), state)
    burned = finalize_momentum_roll(pending, burn=True)
    for value, attribute in (
        (state, "current"),
        (state.gain(1), "actual_change"),
        (pending, "action_score"),
        (pending.burn_preview, "action_score"),
        (burned, "outcome"),
    ):
        with pytest.raises(FrozenInstanceError):
            setattr(value, attribute, None)
    with pytest.raises(TypeError, match="boolean choice"):
        finalize_momentum_roll(pending, burn=1)
