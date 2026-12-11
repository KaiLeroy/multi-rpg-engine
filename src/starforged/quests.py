"""Scripted quest decisions committed through the existing controller and journal."""

from collections.abc import Callable

from .rules.action_roll import _validate_integer, roll_action
from .rules.momentum import evaluate_momentum, finalize_momentum_roll
from .rules.progress import ProgressTrack, Rank, roll_progress
from .turn import (
    CampaignState, ChooseBurn, ChooseQuest, ForsakeVow, FulfillVow, QuestCheckpoint,
    QuestChoice, QuestInteraction, QuestProposal, QuestReward, QuestsLegacy, ReachMilestone,
    Recommitment, SwearVow, Vow,
)


class TurnRejected(ValueError):
    """The proposed operation is outside the current legal fixture path."""


_RESEARCH = "research_vow"
_BACKUP = "backup_vow"
_PROMISES = {
    _RESEARCH: "Recover and secure the lab's research data.",
    _BACKUP: "Recover the independent backup needed to verify the recovered research.",
}
_REWARDS = dict(zip(Rank, (1, 2, 4, 8, 12), strict=True))
_Dice = Callable[[int], int]


def _put(state: CampaignState, vow: Vow) -> CampaignState:
    vows = tuple(current for current in state.vows if current.vow_id != vow.vow_id)
    return state.model_copy(update={"vows": tuple(sorted((*vows, vow), key=lambda v: v.parent_vow_id is not None))})


def _edit(state: CampaignState, vow: Vow, **changes: object) -> CampaignState:
    return _put(state, vow.model_copy(update=changes))


def _vow(state: CampaignState, vow_id: str) -> Vow:
    for vow in state.vows:
        if vow.vow_id == vow_id:
            return vow
    raise TurnRejected("Select an existing vow in this fixture")


def _checkpoint(action_id: str, vow_id: str, **changes: object) -> QuestCheckpoint:
    return QuestCheckpoint(action_id=action_id, vow_id=vow_id, stage="quest_completed").model_copy(update=changes)


def _finish(checkpoint: QuestCheckpoint, **changes: object) -> QuestCheckpoint:
    return checkpoint.model_copy(update={"stage": "quest_completed", "choices": (), **changes})


def _award(
    state: CampaignState, checkpoint: QuestCheckpoint, vow: Vow, *, reduced: bool = False,
) -> tuple[CampaignState, QuestCheckpoint]:
    if vow.status != "fulfilled" or vow.reward_id is not None:
        raise TurnRejected("This vow cannot receive another legacy award")
    rank_index = list(Rank).index(vow.track.rank)
    ticks = (_REWARDS[list(Rank)[rank_index - 1]] if rank_index else 0) if reduced else _REWARDS[vow.track.rank]
    before = state.quests_legacy
    after = QuestsLegacy(total_ticks=before.total_ticks + ticks)
    state = _edit(state, vow, reward_id=checkpoint.action_id).model_copy(update={"quests_legacy": after})
    return state, _finish(checkpoint, reward=QuestReward(
        vow_id=vow.vow_id, source_id=checkpoint.action_id, rank=vow.track.rank,
        ticks=ticks, before=before, after=after,
    ))


def _oath(
    state: CampaignState, vow: Vow, checkpoint: QuestCheckpoint, dice: _Dice, *, follow_up: bool = False,
) -> tuple[CampaignState, QuestCheckpoint]:
    roll = evaluate_momentum(
        roll_action(base_value=state.character.heart, adds=0, dice_source=dice),
        state.character.momentum,
    )
    state = _put(state, vow)
    checkpoint = checkpoint.model_copy(update={
        "stage": "oath_burn", "choices": (), "follow_up_oath" if follow_up else "oath": roll,
    })
    if roll.burn_preview is not None:
        return state, checkpoint
    return _finalize_oath(state, checkpoint, burn=False)


def _finalize_oath(
    state: CampaignState, checkpoint: QuestCheckpoint, *, burn: bool,
) -> tuple[CampaignState, QuestCheckpoint]:
    follow_up = checkpoint.follow_up_oath is not None
    vow = _vow(state, _BACKUP if follow_up else checkpoint.vow_id)
    roll = checkpoint.follow_up_oath or checkpoint.oath
    assert roll is not None
    result = finalize_momentum_roll(roll, burn=burn)
    status = "entry_obstacle" if result.outcome == "miss" else "active"
    context, gain = {
        "strong_hit": ("The lab terminal is a clear first lead."
                       if not follow_up else "The local backup reader is the clear next lead.", 2),
        "weak_hit": ("The location and condition of the research copy are uncertain."
                     if not follow_up else "The backup reader's condition is uncertain.", 1),
        "miss": ("The research reader has lost power. Restore it before pursuing the vow."
                 if not follow_up else "The backup reader has lost power. Restore it before pursuing the vow.", 0),
    }[result.outcome]
    character = state.character.model_copy(update={"momentum": result.momentum.gain(gain).momentum})
    state = _edit(state, vow, status=status).model_copy(update={"character": character})
    if follow_up:
        return _award(
            state, checkpoint.model_copy(update={"follow_up_result": result, "consequence": context}),
            _vow(state, checkpoint.vow_id),
        )
    return state, _finish(checkpoint, oath_result=result, context=context)


def _interact(
    state: CampaignState, vow: Vow, proposal: QuestInteraction, checkpoint: QuestCheckpoint,
) -> tuple[CampaignState, QuestCheckpoint]:
    interaction = proposal.interaction
    if interaction == "restore_reader" and vow.status == "entry_obstacle":
        return _edit(state, vow, status="active"), _finish(checkpoint, context="The reader is powered again.")
    if vow.status != "active":
        raise TurnRejected("The vow is not ready for this interaction")
    if interaction == "secure_data" and vow.vow_id == _RESEARCH:
        accessible = (
            state.research_access == "terminal" and "archive_index" in state.known_fact_ids
            or state.research_access == "sealed_section" and state.hatch_access == "open"
        )
        if not accessible:
            raise TurnRejected("Establish access to the research copy first")
        context = "You copy the research data to secure storage."
    elif interaction == "verify_backup" and vow.vow_id == _BACKUP:
        context = "You verify the independent backup against the recovered data."
    elif interaction == "recover_backup" and vow.vow_id == _BACKUP and "verify_backup" in vow.achievements:
        context = "You secure the independent backup and its verification record."
    elif interaction == "reconcile_checksum" and not vow.retry_ready:
        context = "You reconcile the discrepancy using the lab's signed verification record."
    else:
        raise TurnRejected("This interaction does not address the vow's current circumstances")
    if interaction in vow.achievements:
        raise TurnRejected("This accomplishment is already recorded")
    state = _edit(state, vow, achievements=(*vow.achievements, interaction), retry_ready=True)
    return state, _finish(checkpoint, achievement_id=interaction, context=context)


def start_quest(
    state: CampaignState, action_id: str, proposal: QuestProposal, dice: _Dice,
) -> tuple[CampaignState, QuestCheckpoint]:
    checkpoint = _checkpoint(action_id, proposal.vow_id)
    if isinstance(proposal, SwearVow):
        if proposal.vow_id != _RESEARCH or state.vows or "terminal" not in state.known_fact_ids:
            raise TurnRejected("Only the original fixture vow can be sworn independently")
        if proposal.required_modifier is not None:
            raise TurnRejected("Connection, bond and asset oath modifiers are unsupported")
        # Old standalone progress-cost fixtures retain their track until play
        # explicitly begins the zero-progress quest.
        state = state.model_copy(update={"active_track": None})
        return _oath(state, Vow(
            vow_id=_RESEARCH, promise=_PROMISES[_RESEARCH], status="awaiting_oath",
            track=ProgressTrack(proposal.rank),
        ), checkpoint, dice)

    vow = _vow(state, proposal.vow_id)
    if isinstance(proposal, QuestInteraction):
        return _interact(state, vow, proposal, checkpoint)
    if isinstance(proposal, ForsakeVow):
        return _offer_forsake(state, checkpoint, vow)

    if vow.status != "active":
        raise TurnRejected("Clear the entry obstacle and select an active vow")
    if isinstance(proposal, ReachMilestone):
        achievement = proposal.achievement_id
        relevant = (
            {"archive_index", "hatch_open", "secure_data"} if vow.vow_id == _RESEARCH
            else {"verify_backup", "recover_backup"}
        )
        committed = (*state.known_fact_ids, *vow.achievements)
        if achievement not in relevant or achievement not in committed or achievement in vow.milestones:
            raise TurnRejected("Select a distinct, committed, meaningful accomplishment for this vow")
        if achievement == "hatch_open" and state.research_access != "sealed_section":
            raise TurnRejected("This route is only crucial after the research transfer")
        mark = vow.track.mark()
        state = _edit(state, vow, track=mark.track, milestones=(*vow.milestones, achievement))
        return state, _finish(checkpoint, achievement_id=achievement, milestone=mark)

    assert isinstance(proposal, FulfillVow)
    goal = "secure_data" if vow.vow_id == _RESEARCH else "recover_backup"
    if goal not in vow.achievements or not vow.retry_ready:
        raise TurnRejected("Completion requires the recovered copy and a changed situation after recommitting")
    result = roll_progress(vow.track, dice_source=dice)
    checkpoint = checkpoint.model_copy(update={"progress_roll": result})
    if result.outcome == "strong_hit":
        return _award(state, checkpoint, vow.model_copy(update={"status": "fulfilled"}))
    if result.outcome == "weak_hit":
        context = ("The data is secure, but a missing calibration record can only be checked against an independent backup."
                   if vow.vow_id == _RESEARCH else "The backup is secure, but its former custodian disputes the verification.")
        follow_up: QuestChoice = "swear_follow_up" if vow.vow_id == _RESEARCH else "defer_new_oath"
        choices = (follow_up, "decline_follow_up")
        return _edit(state, vow, status="fulfilled"), checkpoint.model_copy(update={
            "stage": "weak_choice", "context": context, "choices": choices,
        })
    return state, checkpoint.model_copy(update={
        "stage": "miss_choice",
        "context": "A checksum discrepancy undermines the recovered copy's reliability.",
        "choices": ("recommit", "forsake"),
    })


def _offer_forsake(
    state: CampaignState, checkpoint: QuestCheckpoint, vow: Vow,
) -> tuple[CampaignState, QuestCheckpoint]:
    if vow.status not in {"active", "entry_obstacle"}:
        raise TurnRejected("Only an open vow may be renounced")
    return _edit(state, vow, status="forsaken", track=ProgressTrack(vow.track.rank)), checkpoint.model_copy(update={
        "stage": "forsake_choice", "choices": ("reputation_suffers", "test_relationship"),
    })


def continue_quest(
    state: CampaignState, checkpoint: QuestCheckpoint, operation: ChooseBurn | ChooseQuest, dice: _Dice,
) -> tuple[CampaignState, QuestCheckpoint]:
    if isinstance(operation, ChooseBurn):
        if checkpoint.stage != "oath_burn":
            raise TurnRejected("Only an eligible oath can burn momentum")
        return _finalize_oath(state, checkpoint, burn=operation.burn)
    choice = operation.choice
    if choice not in checkpoint.choices:
        raise TurnRejected("Choose a recorded option for the outstanding quest decision")
    vow = _vow(state, checkpoint.vow_id)
    if choice == "decline_follow_up":
        return _award(state, checkpoint, vow, reduced=True)
    if choice == "defer_new_oath":
        return state, checkpoint.model_copy(update={
            "stage": "quest_blocked", "choices": (),
            "required_move": "starforged/moves/quest/swear_an_iron_vow",
        })
    if choice == "swear_follow_up":
        return _oath(state, Vow(
            vow_id=_BACKUP, promise=_PROMISES[_BACKUP], parent_vow_id=_RESEARCH,
            status="awaiting_oath", track=ProgressTrack(Rank.TROUBLESOME),
        ), checkpoint, dice, follow_up=True)
    if choice == "forsake":
        return _offer_forsake(state, checkpoint, vow)
    if choice == "reputation_suffers":
        state = _edit(state, vow, forsake_consequence="reputation_suffers")
        return state, _finish(
            checkpoint, consequence="Word of the abandoned promise damages your reputation with the lab crew.",
        )
    if choice == "test_relationship":
        state = _edit(state, vow, forsake_consequence="test_relationship_pending")
        return state, checkpoint.model_copy(update={
            "stage": "quest_blocked", "choices": (),
            "required_move": "starforged/moves/connection/test_your_relationship",
        })

    first, second = dice(10), dice(10)
    _validate_integer("first recommit die", first, 1, 10)
    _validate_integer("second recommit die", second, 1, 10)
    boxes = min(first, second)
    before = vow.track
    if before.partial_ticks and boxes > before.complete_boxes:
        return state, checkpoint.model_copy(update={
            "stage": "quest_blocked", "choices": (), "recommit_dice": (first, second),
            "consequence": "The roll reaches a partial box. Its removal is unresolved.",
        })
    rank = list(Rank)[min(list(Rank).index(before.rank) + 1, len(Rank) - 1)]
    removed = min(boxes, before.complete_boxes)
    after = ProgressTrack(rank, before.ticks - 4 * removed)
    state = _edit(state, vow, track=after, retries=vow.retries + 1, retry_ready=False)
    return state, _finish(checkpoint, recommitment=Recommitment(
        dice=(first, second), before=before, after=after, boxes_removed=removed,
    ))
