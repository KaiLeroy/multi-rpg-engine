"""The two Endure move tables, with current-book follow-up requirements."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from .oracle import PercentileRoll, roll_percentile
from .reference import ReferenceRepository, _simple_d100_row

ENDURE_HARM = "starforged/moves/suffer/endure_harm"
ENDURE_STRESS = "starforged/moves/suffer/endure_stress"

type FollowUp = Literal[
    "face_death", "heal_above_zero_or_face_death", "unconscious_or_face_death",
    "reroll_before_vigorous_activity", "face_desolation", "forsake_your_vow",
    "fear_or_compulsion",
]

_TABLES: dict[str, tuple[tuple[int, int, FollowUp | None, str], ...]] = {
    ENDURE_HARM: (
        (1, 10, "face_death", "Face Death."),
        (11, 20, "heal_above_zero_or_face_death", "Heal and raise health above zero within an hour or two, or Face Death."),
        (21, 35, "unconscious_or_face_death", "Recover in an hour or two if left alone. Face Death if vulnerable to ongoing harm."),
        (36, 50, "reroll_before_vigorous_activity", "Reeling. Roll again before vigorous activity if you have yet to take a breather."),
        (51, 100, None, "Still standing."),
    ),
    ENDURE_STRESS: (
        (1, 10, "face_desolation", "Face Desolation."),
        (11, 25, "forsake_your_vow", "Forsake Your Vow."),
        (26, 50, "fear_or_compulsion", "Resolve the action prompted by fear or compulsion against your better instincts."),
        (51, 100, None, "Persevere."),
    ),
}


@dataclass(frozen=True, slots=True)
class SufferTableResult:
    table_id: str
    roll: PercentileRoll
    minimum: int
    maximum: int
    raw_text: str
    follow_up: FollowUp | None
    instruction: str


def draw_suffer_table(
    reference: ReferenceRepository, move_id: str, *, dice_source: Callable[[int], int]
) -> SufferTableResult:
    """Validate an exact Endure table before an authorized engine draw."""
    if move_id not in _TABLES:
        raise ValueError("Unsupported Endure table")
    table_id = f"starforged/oracles/moves/{move_id.rsplit('/', 1)[1]}"
    table = reference.get(table_id, expected_type="oracle_rollable")
    _simple_d100_row(table, 1)
    entries = _TABLES[move_id]
    if tuple((row["min"], row["max"]) for row in table["rows"]) != tuple(
        (low, high) for low, high, _, _ in entries
    ):
        raise ValueError("Unexpected Endure table ranges")

    roll = roll_percentile(dice_source=dice_source)
    row = _simple_d100_row(table, roll.value)
    minimum, maximum, follow_up, instruction = next(
        entry for entry in entries if entry[0] <= roll.value <= entry[1]
    )
    return SufferTableResult(table_id, roll, minimum, maximum, row["text"], follow_up, instruction)
