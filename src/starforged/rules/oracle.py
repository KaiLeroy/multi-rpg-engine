"""Engine-owned percentile dice and the bounded Starforged oracle primitives."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from .action_roll import _roll_die, _validate_integer
from .reference import Record, ReferenceRepository


@dataclass(frozen=True, slots=True)
class PercentileRoll:
    tens: int
    units: int

    def __post_init__(self) -> None:
        _validate_integer("tens", self.tens, 0, 9)
        _validate_integer("units", self.units, 0, 9)

    @property
    def value(self) -> int:
        return 10 * self.tens + self.units or 100

    @property
    def match(self) -> bool:
        return self.tens == self.units


def resolve_percentile(tens: int, units: int) -> PercentileRoll:
    """Resolve ordered decimal faces, with double zero representing 100."""
    return PercentileRoll(tens, units)


def roll_percentile(*, dice_source: Callable[[int], int] = _roll_die) -> PercentileRoll:
    """Draw two unbiased d10s and convert the 10 faces to decimal zeros."""
    tens, units = dice_source(10), dice_source(10)
    _validate_integer("tens d10", tens, 1, 10)
    _validate_integer("units d10", units, 1, 10)
    return resolve_percentile(tens % 10, units % 10)


class Odds(StrEnum):
    SMALL_CHANCE = "small_chance"
    UNLIKELY = "unlikely"
    FIFTY_FIFTY = "fifty_fifty"
    LIKELY = "likely"
    ALMOST_CERTAIN = "almost_certain"


_YES_THRESHOLDS = {
    Odds.SMALL_CHANCE: 10,
    Odds.UNLIKELY: 25,
    Odds.FIFTY_FIFTY: 50,
    Odds.LIKELY: 75,
    Odds.ALMOST_CERTAIN: 90,
}


@dataclass(frozen=True, slots=True)
class YesNoResult:
    odds: Odds
    table_id: str
    threshold: int
    roll: PercentileRoll
    answer: Literal["yes", "no"]

    @property
    def twist_eligible(self) -> bool:
        return self.roll.match

    @property
    def follow_up(self) -> Literal["consider_twist"] | None:
        """Expose the unresolved optional twist prompt without applying it."""
        return "consider_twist" if self.twist_eligible else None


def _require_percentile_roll(roll: PercentileRoll) -> None:
    if not isinstance(roll, PercentileRoll):
        raise TypeError("roll must be a PercentileRoll")


def resolve_yes_no(odds: Odds, roll: PercentileRoll) -> YesNoResult:
    """Resolve a question against odds already chosen by the caller."""
    _require_percentile_roll(roll)
    odds = Odds(odds)
    threshold = _YES_THRESHOLDS[odds]
    return YesNoResult(
        odds=odds,
        table_id=f"starforged/oracles/moves/ask_the_oracle/{odds.value}",
        threshold=threshold,
        roll=roll,
        answer="yes" if roll.value <= threshold else "no",
    )


@dataclass(frozen=True, slots=True)
class PickTwoResult:
    selected: Literal["likely", "otherwise"]
    yes_no: YesNoResult


def resolve_pick_two(roll: PercentileRoll) -> PickTwoResult:
    """Return the selected slot from two caller-supplied contextual alternatives."""
    answer = resolve_yes_no(Odds.LIKELY, roll)
    return PickTwoResult("likely" if answer.answer == "yes" else "otherwise", answer)


@dataclass(frozen=True, slots=True)
class CoreOracleResult:
    table_id: str
    roll: PercentileRoll
    row: Record


def resolve_core_oracle(
    reference: ReferenceRepository, table_id: str, roll: PercentileRoll
) -> CoreOracleResult:
    """Look up one raw core prompt with the original row metadata."""
    _require_percentile_roll(roll)
    return CoreOracleResult(table_id, roll, reference.oracle_row(table_id, roll.value))


def roll_core_oracle(
    reference: ReferenceRepository,
    table_id: str,
    *,
    dice_source: Callable[[int], int] = _roll_die,
) -> CoreOracleResult:
    """Check the pinned core table before drawing percentile dice."""
    reference.oracle_row(table_id, 1)
    return resolve_core_oracle(reference, table_id, roll_percentile(dice_source=dice_source))
