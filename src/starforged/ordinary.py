"""Engine-owned ordinary roll inputs and atomic consumption of earned adds."""

from collections.abc import Callable
from dataclasses import replace

from .rules.action_roll import roll_action
from .rules.momentum import MomentumRoll, evaluate_momentum
from .turn import CampaignState


def ordinary_roll(
    state: CampaignState, base: int, dice: Callable[[int], int],
) -> tuple[CampaignState, MomentumRoll]:
    source = state.next_roll_add
    roll = evaluate_momentum(
        roll_action(base_value=base, adds=int(source is not None), dice_source=dice),
        state.character.momentum,
    )
    if source is None:
        return state, roll
    return state.model_copy(update={"next_roll_add": None}), replace(
        roll, add_source=source, add_used_revision=state.revision,
    )
