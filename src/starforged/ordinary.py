"""Engine-owned ordinary roll inputs and atomic consumption of earned adds."""

from collections.abc import Callable
from dataclasses import replace

from .rules.action_roll import roll_action
from .rules.momentum import MomentumRoll, evaluate_momentum
from .rules.tech import TECH_START, TechAdd
from .turn import CampaignState, SecureAdvantage
from .world import WorldMove, eligible_tech


def ordinary_roll(
    state: CampaignState, base: int, dice: Callable[[int], int], *, preparation: SecureAdvantage | WorldMove | None = None, ability_add: int = 0,
) -> tuple[CampaignState, MomentumRoll]:
    source = state.next_roll_add
    if isinstance(preparation, WorldMove):
        eligible = state.world is not None and eligible_tech(state.world, preparation)
    else:
        eligible = preparation is not None and preparation.is_tech_context
    tech = (
        TechAdd(TECH_START, preparation.target_id if isinstance(preparation, WorldMove)
                else preparation.target_fact_id, preparation.method or "configure"
                if isinstance(preparation, WorldMove) else "configure", 1)
        if eligible and state.character.has_tech else None
    )
    roll = evaluate_momentum(
        roll_action(base_value=base, adds=int(source is not None) + int(tech is not None) + ability_add, dice_source=dice),
        state.character.momentum,
    )
    if source is not None:
        state = state.model_copy(update={"next_roll_add": None})
    return state, replace(
        roll, add_source=source, add_used_revision=state.revision if source else None, tech_add=tech,
    )


def press_tech_luck(first: MomentumRoll, dice: Callable[[int], int]) -> MomentumRoll:
    """Replace the weak throw using its recorded inputs and Tech +2."""
    assert first.tech_add is not None and first.tech_add.amount == 1 and first.outcome == "weak_hit"
    replacement = evaluate_momentum(
        roll_action(base_value=first.original.base_value, adds=int(first.add_source is not None) + 2,
                    dice_source=dice),
        first.momentum,
    )
    return replace(replacement, add_source=first.add_source, add_used_revision=first.add_used_revision,
                   tech_add=replace(first.tech_add, amount=2))
