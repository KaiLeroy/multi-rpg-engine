"""Ordinary Starforged action-roll calculation and engine-owned dice."""

from collections.abc import Callable
from dataclasses import dataclass
from secrets import randbelow
from typing import Literal

type ActionOutcome = Literal["strong_hit", "weak_hit", "miss"]


@dataclass(frozen=True, slots=True)
class ActionRollResult:
    action_die: int
    challenge_dice: tuple[int, int]
    base_value: int
    adds: int
    uncapped_total: int
    action_score: int
    challenges_beaten: tuple[bool, bool]
    outcome: ActionOutcome
    match: bool


def _validate_integer(
    name: str, value: int, minimum: int, maximum: int | None = None
) -> None:
    if type(value) is not int:
        raise TypeError(f"{name} must be an integer")
    if maximum is not None and not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")


def _compare_challenges(
    score: int, challenge_dice: tuple[int, int]
) -> tuple[tuple[bool, bool], ActionOutcome]:
    first, second = challenge_dice
    beaten = (score > first, score > second)
    outcomes: tuple[ActionOutcome, ...] = ("miss", "weak_hit", "strong_hit")
    return beaten, outcomes[sum(beaten)]


def resolve_action_roll(
    *,
    action_die: int,
    challenge_die_1: int,
    challenge_die_2: int,
    base_value: int,
    adds: int = 0,
) -> ActionRollResult:
    """Resolve supplied dice and already-authorized inputs without side effects."""
    _validate_integer("base_value", base_value, 0, 5)
    _validate_integer("adds", adds, 0)
    _validate_integer("action_die", action_die, 1, 6)
    _validate_integer("challenge_die_1", challenge_die_1, 1, 10)
    _validate_integer("challenge_die_2", challenge_die_2, 1, 10)

    uncapped_total = action_die + base_value + adds
    action_score = min(uncapped_total, 10)
    challenge_dice = (challenge_die_1, challenge_die_2)
    beaten, outcome = _compare_challenges(action_score, challenge_dice)

    return ActionRollResult(
        action_die=action_die,
        challenge_dice=challenge_dice,
        base_value=base_value,
        adds=adds,
        uncapped_total=uncapped_total,
        action_score=action_score,
        challenges_beaten=beaten,
        outcome=outcome,
        match=challenge_die_1 == challenge_die_2,
    )


def _roll_die(sides: int) -> int:
    return 1 + randbelow(sides)


def roll_action(
    *,
    base_value: int,
    adds: int = 0,
    dice_source: Callable[[int], int] = _roll_die,
) -> ActionRollResult:
    """Draw one d6 and two d10s through an engine-supplied dice source."""
    return resolve_action_roll(
        action_die=dice_source(6),
        challenge_die_1=dice_source(10),
        challenge_die_2=dice_source(10),
        base_value=base_value,
        adds=adds,
    )
