from dataclasses import FrozenInstanceError
from itertools import product

import pytest

from starforged.rules import action_roll
from starforged.rules.progress import ProgressTrack, Rank, resolve_progress_roll, roll_progress


@pytest.mark.parametrize(
    ("rank", "ticks_per_mark"),
    [
        (Rank.TROUBLESOME, 12), (Rank.DANGEROUS, 8), (Rank.FORMIDABLE, 4),
        (Rank.EXTREME, 2), (Rank.EPIC, 1),
    ],
)
def test_rank_mark_and_clear_arithmetic(rank, ticks_per_mark):
    track = ProgressTrack(rank.value)
    assert track.rank is rank
    assert (track.ticks, track.progress_score, track.partial_ticks) == (0, 0, 0)
    assert track.ticks_per_mark == ticks_per_mark

    one = track.mark()
    stacked = track.mark(2)
    assert (one.requested_marks, one.requested_ticks, one.actual_ticks_changed) == (
        1, ticks_per_mark, ticks_per_mark
    )
    assert (stacked.requested_marks, stacked.requested_ticks, stacked.actual_ticks_changed) == (
        2, 2 * ticks_per_mark, 2 * ticks_per_mark
    )
    assert stacked.unapplied_ticks == 0
    assert stacked.track == one.track.mark().track
    assert stacked.track.ticks == 2 * ticks_per_mark

    cleared = stacked.track.clear()
    assert cleared.track == one.track
    assert (cleared.requested_marks, cleared.requested_ticks, cleared.actual_ticks_changed) == (
        1, ticks_per_mark, -ticks_per_mark
    )
    assert cleared.unapplied_ticks == 0
    assert stacked.track.clear(2).track == track

    almost_full = ProgressTrack(rank, 39)
    capped = almost_full.mark(2)
    assert capped.track.ticks == 40
    assert capped.actual_ticks_changed == 1
    assert capped.unapplied_ticks == 2 * ticks_per_mark - 1
    assert capped.track.mark().unapplied_ticks == ticks_per_mark

    bounded = ProgressTrack(rank, 1).clear(2)
    assert bounded.track == track
    assert bounded.actual_ticks_changed == -1
    assert bounded.unapplied_ticks == 2 * ticks_per_mark - 1
    assert track.clear().unapplied_ticks == ticks_per_mark
    assert almost_full.mark(0).track == almost_full.clear(0).track == almost_full
    assert almost_full.ticks == 39


@pytest.mark.parametrize("rank", list(Rank))
@pytest.mark.parametrize("ticks", range(41))
def test_every_ordered_challenge_pair(rank, ticks):
    track = ProgressTrack(rank, ticks)
    score = sum(ticks >= boundary for boundary in range(4, 41, 4))
    assert track.complete_boxes == track.progress_score == score
    assert track.partial_ticks == ticks - 4 * score

    for first, second in product(range(1, 11), repeat=2):
        result = resolve_progress_roll(track, challenge_die_1=first, challenge_die_2=second)
        low, high = sorted((first, second))
        if score <= low:
            expected = "miss"
        elif score <= high:
            expected = "weak_hit"
        else:
            expected = "strong_hit"
        case = (rank, ticks, first, second)
        assert result.track is track
        assert result.progress_score == score, case
        assert result.challenge_dice == (first, second), case
        assert result.challenges_beaten == (first < score, second < score), case
        assert result.outcome == expected, case
        assert result.match is (first == second), case


@pytest.mark.parametrize(
    ("ticks", "dice", "score", "outcome", "match"),
    [
        (0, (1, 1), 0, "miss", True),
        (3, (1, 2), 0, "miss", False),
        (7, (1, 1), 1, "miss", True),
        (8, (1, 2), 2, "weak_hit", False),
        (8, (1, 1), 2, "strong_hit", True),
        (39, (8, 9), 9, "weak_hit", False),
        (40, (10, 10), 10, "miss", True),
    ],
)
def test_progress_roll_boundaries(ticks, dice, score, outcome, match):
    track = ProgressTrack(Rank.EXTREME, ticks)
    forward = resolve_progress_roll(track, challenge_die_1=dice[0], challenge_die_2=dice[1])
    reverse = resolve_progress_roll(track, challenge_die_1=dice[1], challenge_die_2=dice[0])
    assert (forward.progress_score, forward.outcome, forward.match) == (score, outcome, match)
    assert (reverse.progress_score, reverse.outcome, reverse.match) == (score, outcome, match)
    assert reverse.challenges_beaten == forward.challenges_beaten[::-1]


@pytest.mark.parametrize("value", [True, False, "1", 1.0, None])
def test_integer_types(value):
    track = ProgressTrack(Rank.EPIC)
    with pytest.raises(TypeError, match="ticks"):
        ProgressTrack(Rank.EPIC, value)
    for operation in (track.mark, track.clear):
        with pytest.raises(TypeError, match="marks"):
            operation(value)
    with pytest.raises(TypeError, match="challenge_die_1"):
        resolve_progress_roll(track, challenge_die_1=value, challenge_die_2=1)
    with pytest.raises(TypeError, match="challenge_die_2"):
        resolve_progress_roll(track, challenge_die_1=1, challenge_die_2=value)


def test_invalid_ranges_and_rank():
    for rank in (True, 1, None, "legendary"):
        with pytest.raises(ValueError):
            ProgressTrack(rank)
    for ticks in (-1, 41):
        with pytest.raises(ValueError, match="ticks"):
            ProgressTrack(Rank.EPIC, ticks)
    track = ProgressTrack(Rank.EPIC)
    for operation in (track.mark, track.clear):
        with pytest.raises(ValueError, match="marks"):
            operation(-1)
    for die in (0, 11):
        with pytest.raises(ValueError, match="challenge_die_1"):
            resolve_progress_roll(track, challenge_die_1=die, challenge_die_2=1)
        with pytest.raises(ValueError, match="challenge_die_2"):
            resolve_progress_roll(track, challenge_die_1=1, challenge_die_2=die)
    with pytest.raises(TypeError, match="ProgressTrack"):
        resolve_progress_roll(4, challenge_die_1=1, challenge_die_2=1)


def test_results_are_immutable():
    track = ProgressTrack(Rank.EPIC, 7)
    change = track.mark()
    result = resolve_progress_roll(change.track, challenge_die_1=1, challenge_die_2=3)
    for value, attribute in ((track, "ticks"), (change, "track"), (result, "outcome")):
        with pytest.raises(FrozenInstanceError):
            setattr(value, attribute, None)
    with pytest.raises(TypeError):
        result.challenge_dice[0] = 10


def test_injected_source_draws_only_two_d10s():
    calls = []
    dice = iter((6, 7))

    def source(sides):
        calls.append(sides)
        return next(dice)

    track = ProgressTrack(Rank.FORMIDABLE, 28)
    result = roll_progress(track, dice_source=source)
    assert calls == [10, 10]
    assert result.challenge_dice == (6, 7)
    assert result.outcome == "weak_hit"
    assert result.track == track


@pytest.mark.parametrize(("dice", "error"), [((11, 1), ValueError), ((1, True), TypeError)])
def test_invalid_source_dice_are_rejected_without_reroll(dice, error):
    calls = []
    values = iter(dice)

    def source(sides):
        calls.append(sides)
        return next(values)

    with pytest.raises(error, match="challenge_die"):
        roll_progress(ProgressTrack(Rank.EPIC), dice_source=source)
    assert calls == [10, 10]


def test_default_source_uses_unbiased_range(monkeypatch):
    bounds = []
    samples = iter((0, 9))

    def randbelow(bound):
        bounds.append(bound)
        return next(samples)

    monkeypatch.setattr(action_roll, "randbelow", randbelow)
    result = roll_progress(ProgressTrack(Rank.FORMIDABLE, 32))
    assert bounds == [10, 10]
    assert result.challenge_dice == (1, 10)


@pytest.mark.parametrize("field", ["action_die", "base_value", "adds", "momentum"])
def test_progress_roll_does_not_accept_action_roll_modifiers(field):
    track = ProgressTrack(Rank.EXTREME, 20)
    with pytest.raises(TypeError, match=field):
        resolve_progress_roll(track, challenge_die_1=1, challenge_die_2=2, **{field: 10})
    with pytest.raises(TypeError, match=field):
        roll_progress(track, **{field: 10})
