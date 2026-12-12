"""Bounded threshold and compulsory vow consequences for the research fixture."""

from collections.abc import Callable

from .quests import TurnRejected, continue_quest, start_quest, start_threshold_oath, update_burden
from .ordinary import ordinary_roll
from .rules.conditions import Impact
from .rules.momentum import finalize_momentum_roll
from .turn import (
    FACE_DEATH, FACE_DESOLATION, FORSAKE_VOW, CampaignState, CharacterEnding,
    ChooseBurn, ChooseQuest, ChooseThreshold, FaceThreshold, ForsakeVow, Investigation,
    QuestCheckpoint, ThresholdCheckpoint, endure_threshold_move,
)

_Dice = Callable[[int], int]
_DIRECT = {
    "fatal_collapse": (FACE_DEATH, "The isolation bay collapses with no possible escape."),
    "survivable_collapse": (FACE_DEATH, "The bay collapse leaves you at death's brink. The crew can still reach you."),
    "desolation_crisis": (FACE_DESOLATION, "The failed evacuation brings you to the brink of desolation."),
}
_VISIONS = {
    FACE_DEATH: (Impact.DOOMED, "Restore the station's distress relay and call rescue for the trapped crew."),
    FACE_DESOLATION: (Impact.TORMENTED, "Warn the survey crew before they enter the doomed evacuation route."),
}


def from_endure(state: CampaignState, parent: Investigation) -> ThresholdCheckpoint | None:
    child = parent.suffer
    if child is None or child.table is None or child.stage != "blocked":
        return None
    move = endure_threshold_move(child)
    if move is None:
        return None
    checkpoint = ThresholdCheckpoint(
        action_id=parent.action_id, suffer_id=child.child_id, move_id=move,
        context=child.table.instruction, stage="threshold_ready", choices=("roll",),
    )
    if move != FORSAKE_VOW:
        return checkpoint
    # The station crisis threatens the research, crew rescue, and evacuation
    # promises. Any actual open vow in this bounded fixture is relevant.
    targets = tuple(vow.vow_id for vow in state.vows if vow.status in {"active", "entry_obstacle"})
    if targets:
        return checkpoint.model_copy(update={"eligible_vows": targets, "choices": ("select_vow",)})
    return checkpoint.model_copy(update={
        "stage": "threshold_blocked", "choices": (),
        "unresolved": "Forsake Your Vow requires a relevant open vow. None is available.",
    })


def start_direct(
    state: CampaignState, action_id: str, proposal: FaceThreshold, dice: _Dice,
) -> tuple[CampaignState, ThresholdCheckpoint]:
    if state.threshold_context != proposal.context:
        raise TurnRejected("This threshold requires the established fixture situation")
    move, context = _DIRECT[proposal.context]
    checkpoint = ThresholdCheckpoint(
        action_id=action_id, move_id=move, direct_context=proposal.context,
        context=context, stage="threshold_ready",
    )
    state = state.model_copy(update={"threshold_context": None})
    if proposal.context == "fatal_collapse":
        return _end(state, checkpoint, "unavoidable")
    return _roll(state, checkpoint, dice)


def _end(
    state: CampaignState, checkpoint: ThresholdCheckpoint, reason: str,
) -> tuple[CampaignState, ThresholdCheckpoint]:
    death = checkpoint.move_id == FACE_DEATH
    if reason == "sacrifice":
        context = ("You hold the rescue hatch open for the crew and die as the bay collapses." if death
                   else "You send the crew's last rescue beacon, then leave the station and your former life behind.")
    else:
        context = (checkpoint.context if reason == "unavoidable" else
                   "Your injuries are fatal." if death else "The desolation overwhelms you. Your former life ends here.")
    ending = CharacterEnding(
        status="dead" if death else "lost", action_id=checkpoint.action_id,
        move_id=checkpoint.move_id, reason=reason, context=context,
    )
    character = state.character.model_copy(update={"ending": ending})
    return state.model_copy(update={"character": character}), checkpoint.model_copy(update={
        "stage": "terminal", "choices": (), "outcome_context": context,
    })


def _roll(
    state: CampaignState, checkpoint: ThresholdCheckpoint, dice: _Dice,
) -> tuple[CampaignState, ThresholdCheckpoint]:
    state, roll = ordinary_roll(state, state.character.heart, dice)
    checkpoint = checkpoint.model_copy(update={"roll": roll, "choices": ()})
    if roll.burn_preview is not None:
        return state, checkpoint.model_copy(update={"stage": "threshold_burn"})
    return _finalize(state, checkpoint, burn=False)


def _finalize(
    state: CampaignState, checkpoint: ThresholdCheckpoint, *, burn: bool,
) -> tuple[CampaignState, ThresholdCheckpoint]:
    assert checkpoint.roll is not None
    final = finalize_momentum_roll(checkpoint.roll, burn=burn)
    character = state.character.model_copy(update={"momentum": final.momentum})
    state = state.model_copy(update={"character": character})
    checkpoint = checkpoint.model_copy(update={"final": final})
    if final.outcome == "miss":
        return _end(state, checkpoint, "miss")
    if final.outcome == "strong_hit":
        context = ("The crew brings you back from death's brink." if checkpoint.move_id == FACE_DEATH
                   else "You resist the desolation and press on.")
        return state, checkpoint.model_copy(update={"stage": "threshold_completed", "outcome_context": context})
    return state, checkpoint.model_copy(update={
        "stage": "threshold_choice", "choices": ("sacrifice", "swear"),
        "vision": _VISIONS[checkpoint.move_id][1],
    })


def continue_threshold(
    state: CampaignState, checkpoint: ThresholdCheckpoint,
    operation: ChooseThreshold | ChooseQuest | ChooseBurn, dice: _Dice,
) -> tuple[CampaignState, ThresholdCheckpoint]:
    if checkpoint.action_id != operation.action_id:
        raise TurnRejected("Select the outstanding threshold action")
    if checkpoint.stage == "threshold_quest" and isinstance(operation, (ChooseQuest, ChooseBurn)):
        assert checkpoint.quest is not None
        return _resume_quest(checkpoint, *continue_quest(state, checkpoint.quest, operation, dice))
    if isinstance(operation, ChooseBurn) and checkpoint.stage == "threshold_burn":
        return _finalize(state, checkpoint, burn=operation.burn)
    if not isinstance(operation, ChooseThreshold) or operation.choice not in checkpoint.choices:
        raise TurnRejected("Choose a recorded legal option for this threshold")
    choice = operation.choice
    checkpoint = checkpoint.model_copy(update={"decision": choice, "choices": ()})
    if choice == "roll":
        return _roll(state, checkpoint, dice)
    if choice == "sacrifice":
        return _end(state, checkpoint, "sacrifice")
    if choice == "select_vow":
        if operation.vow_id not in checkpoint.eligible_vows:
            raise TurnRejected("Choose a relevant open vow from the recorded targets")
        state, quest = start_quest(
            state, checkpoint.action_id, ForsakeVow(vow_id=operation.vow_id), dice,
        )
    else:
        if state.world is not None:
            return state, checkpoint.model_copy(update={
                "stage": "threshold_blocked",
                "unresolved": "A fitting world objective for the required extreme vow has not been established.",
            })
        burden, promise = _VISIONS[checkpoint.move_id]
        if state.character.conditions.has_impact(burden) or operation.required_modifier:
            reason = ("The existing burden cannot be stacked or rebound to a different vow."
                      if state.character.conditions.has_impact(burden)
                      else f"The required oath modifier {operation.required_modifier} is unsupported.")
            return state, checkpoint.model_copy(update={"stage": "threshold_blocked", "unresolved": reason})
        vow_id = f"{checkpoint.action_id}/{burden.value}_vow"
        if any(vow.vow_id == vow_id for vow in state.vows):
            raise TurnRejected("The threshold vow ID already exists")
        state, quest = start_threshold_oath(state, checkpoint.action_id, vow_id, burden, promise, dice)
    return _resume_quest(checkpoint, state, quest)


def _resume_quest(
    checkpoint: ThresholdCheckpoint, state: CampaignState, quest: QuestCheckpoint,
) -> tuple[CampaignState, ThresholdCheckpoint]:
    checkpoint = checkpoint.model_copy(update={"quest": quest, "linked_vow_id": quest.vow_id})
    if quest.stage == "quest_blocked":
        return state, checkpoint.model_copy(update={
            "stage": "threshold_blocked", "unresolved": f"Required follow-up: {quest.required_move}",
        })
    if quest.stage != "quest_completed":
        return state, checkpoint.model_copy(update={"stage": "threshold_quest"})
    if checkpoint.move_id != FORSAKE_VOW:
        vow = next(vow for vow in state.vows if vow.vow_id == quest.vow_id)
        state = update_burden(state, vow, clear=False)
        context = ("You return to life under the vow." if checkpoint.move_id == FACE_DEATH
                   else "You return to your senses under the vow.")
        checkpoint = checkpoint.model_copy(update={"marked_burden": vow.burden, "outcome_context": context})
    return state, checkpoint.model_copy(update={"stage": "threshold_completed"})
