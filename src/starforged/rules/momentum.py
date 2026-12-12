"""Pure momentum meter and ordinary action-roll adjustments."""

from dataclasses import dataclass

from .action_roll import (
    ActionOutcome,
    ActionRollResult,
    _compare_challenges,
    _validate_integer,
)


from .tech import TechAdd


@dataclass(frozen=True, slots=True)
class Momentum:
    current: int
    applicable_impacts: int = 0

    def __post_init__(self) -> None:
        _validate_integer("applicable_impacts", self.applicable_impacts, 0, 10)
        _validate_integer("current", self.current, -6, self.maximum)

    @property
    def maximum(self) -> int:
        return 10 - self.applicable_impacts

    @property
    def reset(self) -> int:
        return max(0, 2 - self.applicable_impacts)

    def with_applicable_impacts(self, count: int) -> "Momentum":
        """Recompute limits and clamp current to the new maximum as an invariant."""
        _validate_integer("applicable_impacts", count, 0, 10)
        return Momentum(min(self.current, 10 - count), count)

    def gain(self, amount: int) -> "MomentumChange":
        _validate_integer("amount", amount, 0)
        current = min(self.maximum, self.current + amount)
        return MomentumChange(Momentum(current, self.applicable_impacts), current - self.current)

    def lose(self, amount: int) -> "MomentumChange":
        _validate_integer("amount", amount, 0)
        current = max(-6, self.current - amount)
        change = current - self.current
        return MomentumChange(Momentum(current, self.applicable_impacts), change, amount + change)


@dataclass(frozen=True, slots=True)
class MomentumChange:
    momentum: Momentum
    actual_change: int
    unfulfilled_loss: int = 0


@dataclass(frozen=True, slots=True)
class BurnPreview:
    action_score: int
    challenges_beaten: tuple[bool, bool]
    outcome: ActionOutcome


@dataclass(frozen=True, slots=True)
class NextRollAdd:
    action_id: str
    earned_revision: int

    def __post_init__(self) -> None:
        if not isinstance(self.action_id, str) or not self.action_id:
            raise ValueError("A next-roll add must identify its earning action")
        _validate_integer("earning revision", self.earned_revision, 1)


@dataclass(frozen=True, slots=True)
class MomentumRoll:
    original: ActionRollResult
    momentum: Momentum
    effective_action_die: int
    uncapped_total: int
    action_score: int
    challenges_beaten: tuple[bool, bool]
    outcome: ActionOutcome
    burn_preview: BurnPreview | None
    add_source: NextRollAdd | None = None
    add_used_revision: int | None = None
    tech_add: TechAdd | None = None

    @property
    def action_die_cancelled(self) -> bool:
        return self.effective_action_die == 0

    @property
    def match(self) -> bool:
        return self.original.match


@dataclass(frozen=True, slots=True)
class FinalizedMomentumRoll:
    roll: MomentumRoll
    momentum: Momentum
    burned: bool
    action_score: int
    challenges_beaten: tuple[bool, bool]
    outcome: ActionOutcome


def evaluate_momentum(roll: ActionRollResult, momentum: Momentum) -> MomentumRoll:
    """Apply negative momentum and evaluate any eligible burn with the same dice."""
    effective_die = 0 if momentum.current == -roll.action_die else roll.action_die
    total = effective_die + roll.base_value + roll.adds
    score = min(total, 10)
    beaten, outcome = _compare_challenges(score, roll.challenge_dice)
    preview = None
    if momentum.current > score:
        burn_beaten, burn_outcome = _compare_challenges(momentum.current, roll.challenge_dice)
        if sum(burn_beaten) > sum(beaten):
            preview = BurnPreview(momentum.current, burn_beaten, burn_outcome)
    return MomentumRoll(roll, momentum, effective_die, total, score, beaten, outcome, preview)


def finalize_momentum_roll(roll: MomentumRoll, *, burn: bool) -> FinalizedMomentumRoll:
    """Finalize an explicit choice and return the state before any future rewards."""
    if not isinstance(roll, MomentumRoll):
        raise TypeError("Expected a pending momentum roll")
    if type(burn) is not bool:
        raise TypeError("burn must be a boolean choice")

    if burn:
        preview = roll.burn_preview
        if preview is None:
            raise ValueError("Burning momentum cannot improve this roll")
        reset = Momentum(roll.momentum.reset, roll.momentum.applicable_impacts)
        return FinalizedMomentumRoll(
            roll, reset, True, preview.action_score, preview.challenges_beaten, preview.outcome
        )
    return FinalizedMomentumRoll(
        roll, roll.momentum, False, roll.action_score, roll.challenges_beaten, roll.outcome
    )
