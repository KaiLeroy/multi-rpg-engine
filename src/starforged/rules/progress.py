"""Standard ranked progress tracks and ordinary progress rolls."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum

from .action_roll import ActionOutcome, _compare_challenges, _roll_die, _validate_integer

_TICKS_PER_BOX = 4
_MAX_TICKS = 10 * _TICKS_PER_BOX


class Rank(StrEnum):
    TROUBLESOME = "troublesome"
    DANGEROUS = "dangerous"
    FORMIDABLE = "formidable"
    EXTREME = "extreme"
    EPIC = "epic"


_TICKS_PER_MARK = {
    Rank.TROUBLESOME: 12,
    Rank.DANGEROUS: 8,
    Rank.FORMIDABLE: 4,
    Rank.EXTREME: 2,
    Rank.EPIC: 1,
}


@dataclass(frozen=True, slots=True)
class ProgressTrack:
    rank: Rank
    ticks: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "rank", Rank(self.rank))
        _validate_integer("ticks", self.ticks, 0, _MAX_TICKS)

    @property
    def complete_boxes(self) -> int:
        return self.ticks // _TICKS_PER_BOX

    @property
    def partial_ticks(self) -> int:
        return self.ticks % _TICKS_PER_BOX

    @property
    def progress_score(self) -> int:
        return self.complete_boxes

    @property
    def ticks_per_mark(self) -> int:
        return _TICKS_PER_MARK[self.rank]

    def mark(self, marks: int = 1) -> "ProgressChange":
        """Apply already-authorized marks, bounded by the track capacity."""
        return self._change(marks, clearing=False)

    def clear(self, marks: int = 1) -> "ProgressChange":
        """Clear already-authorized rank units, bounded by the available ticks."""
        return self._change(marks, clearing=True)

    def _change(self, marks: int, *, clearing: bool) -> "ProgressChange":
        _validate_integer("marks", marks, 0)
        requested = marks * self.ticks_per_mark
        after = max(0, self.ticks - requested) if clearing else min(
            _MAX_TICKS, self.ticks + requested
        )
        actual = after - self.ticks
        return ProgressChange(
            track=replace(self, ticks=after),
            requested_marks=marks,
            requested_ticks=requested,
            actual_ticks_changed=actual,
            unapplied_ticks=requested - abs(actual),
        )


@dataclass(frozen=True, slots=True)
class ProgressChange:
    track: ProgressTrack
    requested_marks: int
    requested_ticks: int
    actual_ticks_changed: int
    unapplied_ticks: int


@dataclass(frozen=True, slots=True)
class ProgressRollResult:
    track: ProgressTrack
    progress_score: int
    challenge_dice: tuple[int, int]
    challenges_beaten: tuple[bool, bool]
    outcome: ActionOutcome
    match: bool


def resolve_progress_roll(
    track: ProgressTrack, *, challenge_die_1: int, challenge_die_2: int
) -> ProgressRollResult:
    """Compare fully filled boxes against the two supplied challenge dice."""
    if not isinstance(track, ProgressTrack):
        raise TypeError("track must be a ProgressTrack")
    _validate_integer("challenge_die_1", challenge_die_1, 1, 10)
    _validate_integer("challenge_die_2", challenge_die_2, 1, 10)
    challenge_dice = (challenge_die_1, challenge_die_2)
    score = track.progress_score
    beaten, outcome = _compare_challenges(score, challenge_dice)
    return ProgressRollResult(
        track=track,
        progress_score=score,
        challenge_dice=challenge_dice,
        challenges_beaten=beaten,
        outcome=outcome,
        match=challenge_die_1 == challenge_die_2,
    )


def roll_progress(
    track: ProgressTrack, *, dice_source: Callable[[int], int] = _roll_die
) -> ProgressRollResult:
    """Draw exactly two d10s for an engine-authorized progress roll."""
    return resolve_progress_roll(
        track, challenge_die_1=dice_source(10), challenge_die_2=dice_source(10)
    )
