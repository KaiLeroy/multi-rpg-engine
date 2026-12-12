"""Scripted quest decisions committed through the existing controller and journal."""

from collections.abc import Callable

from .ordinary import ordinary_roll
from .rules.action_roll import _validate_integer
from .rules.conditions import Impact
from .rules.momentum import finalize_momentum_roll
from .rules.progress import ProgressTrack, Rank, roll_progress
from .world import WorldQuest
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
_THRESHOLD_ACHIEVEMENTS = {
    Impact.DOOMED: {
        "locate_relay": "You trace the last working distress relay to the isolation bay.",
        "isolate_fault": "You isolate the short that could destroy the station's relay.",
        "obtain_relay_fuse": "You retrieve the only compatible fuse from the disabled emergency panel.",
        "restore_relay": "You restore the distress relay and confirm that the crew's rescue signal reaches its destination.",
    },
    Impact.TORMENTED: {
        "locate_warning": "You trace the evacuation warning to the stranded survey crew.",
        "verify_warning": "You verify the archived warning against the crew's evacuation route.",
        "establish_channel": "You establish contact with the crew on an isolated emergency frequency.",
        "broadcast_warning": "You send the verified warning and the crew confirms they have diverted from the unsafe route.",
    },
}


def _put(state: CampaignState, vow: Vow) -> CampaignState:
    if any(current.vow_id == vow.vow_id for current in state.vows):
        vows = tuple(vow if current.vow_id == vow.vow_id else current for current in state.vows)
    else:
        vows = (*state.vows, vow)
    return state.model_copy(update={"vows": vows})


def _edit(state: CampaignState, vow: Vow, **changes: object) -> CampaignState:
    return _put(state, vow.model_copy(update=changes))


def _vow(state: CampaignState, vow_id: str) -> Vow:
    for vow in state.vows:
        if vow.vow_id == vow_id:
            return vow
    raise TurnRejected("Select an existing vow in this fixture")


def _checkpoint(action_id: str, vow_id: str) -> QuestCheckpoint:
    return QuestCheckpoint(action_id=action_id, vow_id=vow_id, stage="quest_completed")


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
    state, roll = ordinary_roll(state, state.character.heart, dice)
    state = _put(state, vow)
    checkpoint = checkpoint.model_copy(update={
        "stage": "oath_burn", "choices": (), "follow_up_oath" if follow_up else "oath": roll,
        "follow_up_vow_id": vow.vow_id if follow_up else None,
    })
    if roll.burn_preview is not None:
        return state, checkpoint
    return _finalize_oath(state, checkpoint, burn=False)


def _finalize_oath(
    state: CampaignState, checkpoint: QuestCheckpoint, *, burn: bool,
) -> tuple[CampaignState, QuestCheckpoint]:
    follow_up = checkpoint.follow_up_oath is not None
    vow = _vow(state, (checkpoint.follow_up_vow_id or _BACKUP) if follow_up else checkpoint.vow_id)
    roll = checkpoint.follow_up_oath or checkpoint.oath
    assert roll is not None
    result = finalize_momentum_roll(roll, burn=burn)
    status = "entry_obstacle" if result.outcome == "miss" else "active"
    if state.alpha:
        context = {
            "strong_hit": "Your oath is sworn and the next lead is clear.",
            "weak_hit": "Your oath is sworn, but the path ahead is uncertain.",
            "miss": "An immediate obstacle stands between you and this oath. Establish a lead before pursuing it.",
        }[result.outcome]
    elif state.world is not None:
        context = {
            "strong_hit": "The station records offer a lead.",
            "weak_hit": "The research is somewhere aboard, but the route is uncertain.",
            "miss": "Establish a reliable lead in the station records before the quest can begin.",
        }[result.outcome]
    elif vow.burden:
        context = {
            "strong_hit": ("The isolation bay is your next lead." if vow.burden == Impact.DOOMED
                           else "The transmission archive is your next lead."),
            "weak_hit": "The vision's warning is clear, but its source is uncertain.",
            "miss": "The station's emergency lockout blocks the lead. Obtain an override before pursuing it.",
        }[result.outcome]
    else:
        context = {
            "strong_hit": "The local backup reader is the clear next lead." if follow_up else "The lab terminal is a clear first lead.",
            "weak_hit": "The backup reader's condition is uncertain." if follow_up else "The location and condition of the research copy are uncertain.",
            "miss": "The backup reader has lost power. Restore it before pursuing the vow." if follow_up
                    else "The research reader has lost power. Restore it before pursuing the vow.",
        }[result.outcome]
    gain = {"strong_hit": 2, "weak_hit": 1, "miss": 0}[result.outcome]
    character = state.character.model_copy(update={"momentum": result.momentum.gain(gain).momentum})
    state = _edit(state, vow, status=status).model_copy(update={"character": character})
    if follow_up:
        return _award(
            state, checkpoint.model_copy(update={"follow_up_result": result, "consequence": context}),
            _vow(state, checkpoint.vow_id),
        )
    return state, _finish(checkpoint, oath_result=result, context=context)


def start_threshold_oath(
    state: CampaignState, action_id: str, vow_id: str, burden: Impact, promise: str, dice: _Dice,
) -> tuple[CampaignState, QuestCheckpoint]:
    return _oath(state, Vow(
        vow_id=vow_id, promise=promise, burden=burden, threshold_source_id=action_id,
        status="awaiting_oath", track=ProgressTrack(Rank.EXTREME),
    ), _checkpoint(action_id, vow_id), dice)


def update_burden(state: CampaignState, vow: Vow, *, clear: bool) -> CampaignState:
    assert vow.burden is not None
    character = state.character
    conditions = (
        character.conditions.clear(vow.burden, authorized=True, resolved_quest_id=vow.vow_id)
        if clear else character.conditions.mark(vow.burden, authorized=True, quest_id=vow.vow_id)
    )
    return state.model_copy(update={"character": character.model_copy(update={
        "conditions": conditions,
        "momentum": character.momentum.with_applicable_impacts(len(conditions.impacts)),
    })})


def _interact(
    state: CampaignState, vow: Vow, proposal: QuestInteraction, checkpoint: QuestCheckpoint,
) -> tuple[CampaignState, QuestCheckpoint]:
    interaction = proposal.interaction
    if interaction == "clear_threshold_entry" and vow.burden and vow.status == "entry_obstacle":
        return _edit(state, vow, status="active"), _finish(
            checkpoint, context="The lab crew authenticates your emergency override and lifts the lockout.",
        )
    if interaction == "restore_reader" and not vow.burden and vow.status == "entry_obstacle":
        return _edit(state, vow, status="active"), _finish(checkpoint, context="The reader is powered again.")
    if vow.status != "active":
        raise TurnRejected("The vow is not ready for this interaction")
    threshold_steps = _THRESHOLD_ACHIEVEMENTS.get(vow.burden, {})
    if interaction in threshold_steps:
        required = tuple(threshold_steps)[:tuple(threshold_steps).index(interaction)]
        if not set(required) <= set(vow.achievements):
            raise TurnRejected("Establish the preceding accomplishments before this step")
        context = threshold_steps[interaction]
    elif interaction == "resolve_threshold_setback" and vow.burden and not vow.retry_ready:
        context = "The crew confirms the emergency backup restores the failed link."
    elif interaction == "secure_data" and vow.vow_id == _RESEARCH:
        accessible = (
            state.research_access == "terminal" and "archive_index" in state.known_fact_ids
            or state.research_access == "sealed_section" and (
                state.hatch_access == "open" or (state.adventure_site and state.adventure_site.keeper == "authorized")
            )
        )
        if not accessible:
            raise TurnRejected("Establish access to the research copy first")
        context = "You copy the research data to secure storage."
    elif interaction == "verify_backup" and vow.vow_id == _BACKUP:
        context = "You verify the independent backup against the recovered data."
    elif interaction == "recover_backup" and vow.vow_id == _BACKUP and "verify_backup" in vow.achievements:
        context = "You secure the independent backup and its verification record."
    elif interaction == "reconcile_checksum" and not vow.burden and not vow.retry_ready:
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
        if proposal.vow_id != _RESEARCH or any(vow.vow_id == _RESEARCH for vow in state.vows) or "terminal" not in state.known_fact_ids:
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
            {"archive_index", "hatch_open", "keeper_key", "secure_data"} if vow.vow_id == _RESEARCH
            else set(_THRESHOLD_ACHIEVEMENTS[vow.burden]) if vow.burden else {"verify_backup", "recover_backup"}
        )
        committed = (*state.known_fact_ids, *vow.achievements)
        if (state.research_access == "sealed_section" and state.adventure_site
            and state.adventure_site.keeper == "authorized"):
            committed = (*committed, "keeper_key")
        if achievement not in relevant or achievement not in committed or achievement in vow.milestones:
            raise TurnRejected("Select a distinct, committed, meaningful accomplishment for this vow")
        if achievement == "hatch_open" and state.research_access != "sealed_section":
            raise TurnRejected("This route is only crucial after the research transfer")
        mark = vow.track.mark()
        state = _edit(state, vow, track=mark.track, milestones=(*vow.milestones, achievement))
        return state, _finish(checkpoint, achievement_id=achievement, milestone=mark)

    assert isinstance(proposal, FulfillVow)
    goal = ("secure_data" if vow.vow_id == _RESEARCH else
            next(reversed(_THRESHOLD_ACHIEVEMENTS[vow.burden])) if vow.burden else "recover_backup")
    if goal not in vow.achievements or not vow.retry_ready:
        raise TurnRejected("Completion requires the recovered copy and a changed situation after recommitting")
    return _fulfill(state, vow, checkpoint, dice)


def start_world_quest(
    state: CampaignState, action_id: str, proposal: WorldQuest, dice: _Dice,
) -> tuple[CampaignState, QuestCheckpoint]:
    world = state.world
    objective = world.objective
    if state.alpha:
        if proposal.intent == "swear":
            if not proposal.promise or not proposal.rank or proposal.vow_id:
                raise TurnRejected("An independent oath needs the player's promise and a suggested official rank")
            vow_id = f"{action_id}/vow"
            if any(vow.promise.casefold() == proposal.promise.casefold() and vow.status in {"active", "entry_obstacle"}
                   for vow in state.vows):
                raise TurnRejected("That promise already has an open vow")
            return _oath(state, Vow(vow_id=vow_id, promise=proposal.promise, status="awaiting_oath",
                                    track=ProgressTrack(Rank(proposal.rank))), _checkpoint(action_id, vow_id), dice)
        if not proposal.vow_id:
            raise TurnRejected("Select the vow that this accomplishment advances")
        vow = _vow(state, proposal.vow_id)
        checkpoint = _checkpoint(action_id, vow.vow_id)
        if proposal.intent == "forsake":
            return _offer_forsake(state, checkpoint, vow)
        proof = proposal.evidence_id
        if not proof or proof not in world.evidence:
            raise TurnRejected("This vow needs a relevant, committed accomplishment")
        if proposal.intent == "clear_entry" and vow.status == "entry_obstacle" and proof not in vow.achievements:
            state = _edit(state, vow, status="active", achievements=(*vow.achievements, proof))
            return state, _finish(checkpoint, context="The established lead clears the oath obstacle.")
        if vow.status != "active":
            raise TurnRejected("The selected vow is not active")
        if proposal.intent == "milestone" and proof not in (*vow.milestones, *vow.achievements):
            mark = vow.track.mark()
            return _edit(state, vow, track=mark.track, milestones=(*vow.milestones, proof),
                         retry_ready=vow.retry_ready or proof not in vow.recommit_evidence), _finish(
                             checkpoint, achievement_id=proof, milestone=mark)
        if proposal.intent == "fulfill" and vow.retry_ready and proof in vow.milestones:
            return _fulfill(state, vow, checkpoint, dice)
        raise TurnRejected("Fulfillment needs a recorded milestone and renewed grounds after recommitting")
    checkpoint = _checkpoint(action_id, objective.vow_id)
    if proposal.intent == "swear":
        if any(vow.vow_id == objective.vow_id for vow in state.vows):
            raise TurnRejected("The station vow already has a record")
        return _oath(state, Vow(vow_id=objective.vow_id, promise=objective.promise,
                                status="awaiting_oath", track=ProgressTrack(Rank.DANGEROUS)), checkpoint, dice)
    vow = _vow(state, objective.vow_id)
    if proposal.intent == "clear_entry":
        if vow.status != "entry_obstacle" or proposal.evidence_id not in world.evidence:
            raise TurnRejected("Clear the oath obstacle with an established lead")
        state = _edit(state, vow, status="active", achievements=(*vow.achievements, proposal.evidence_id))
        return state, _finish(checkpoint, context="The established lead clears the initial obstacle.")
    if proposal.intent == "forsake":
        return _offer_forsake(state, checkpoint, vow)
    if vow.status != "active":
        raise TurnRejected("The world vow must be active")
    if proposal.intent == "milestone":
        achievement = proposal.evidence_id
        if achievement not in world.evidence or achievement in (*vow.milestones, *vow.achievements):
            raise TurnRejected("A milestone requires new, relevant and committed evidence")
        mark = vow.track.mark()
        state = _edit(
            state, vow, track=mark.track, milestones=(*vow.milestones, achievement),
            retry_ready=vow.retry_ready or achievement not in vow.recommit_evidence,
        )
        return state, _finish(checkpoint, achievement_id=achievement, milestone=mark)
    if world.get(objective.item_id).holder != world.character_id or not vow.retry_ready:
        raise TurnRejected("Completion requires the recovered objective and a justified attempt")
    return _fulfill(state, vow, checkpoint, dice)


def _fulfill(
    state: CampaignState, vow: Vow, checkpoint: QuestCheckpoint, dice: _Dice,
) -> tuple[CampaignState, QuestCheckpoint]:
    result = roll_progress(vow.track, dice_source=dice)
    checkpoint = checkpoint.model_copy(update={"progress_roll": result})
    if result.outcome != "miss" and vow.burden:
        state = update_burden(state, vow, clear=True)
        checkpoint = checkpoint.model_copy(update={"cleared_burden": vow.burden})
    if result.outcome == "strong_hit":
        return _award(state, checkpoint, vow.model_copy(update={"status": "fulfilled"}))
    if result.outcome == "weak_hit":
        context = ("The data is secure, but a missing calibration record can only be checked against an independent backup."
                   if vow.vow_id == _RESEARCH else "The backup is secure, but its former custodian disputes the verification.")
        if vow.burden:
            context = "The immediate danger is averted, but the evidence points to a second station at risk."
        if state.alpha:
            context = "The vow is fulfilled, but the outcome leaves a new obstacle or unforeseen obligation."
        elif state.world is not None:
            context = "The copy is recovered, but its final segment needs independent verification."
        follow_up: QuestChoice = (
            "swear_follow_up" if state.world is None and vow.vow_id == _RESEARCH else "defer_new_oath"
        )
        choices = (follow_up, "decline_follow_up")
        return _edit(state, vow, status="fulfilled"), checkpoint.model_copy(update={
            "stage": "weak_choice", "context": context, "choices": choices,
        })
    return state, checkpoint.model_copy(update={
        "stage": "miss_choice",
        "context": ("The emergency link fails before the confirmation is received."
                    if vow.burden else "The quest's success is called into question." if state.alpha
                    else "A checksum discrepancy undermines the recovered copy's reliability."),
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
            vow_id=_BACKUP, promise=_PROMISES[_BACKUP], parent_vow_id=vow.vow_id,
            status="awaiting_oath", track=ProgressTrack(Rank.TROUBLESOME),
        ), checkpoint, dice, follow_up=True)
    if choice == "forsake":
        return _offer_forsake(state, checkpoint, vow)
    if choice == "reputation_suffers":
        state = _edit(state, vow, forsake_consequence="reputation_suffers")
        return state, _finish(
            checkpoint, consequence=("The abandoned promise damages your reputation." if state.alpha
                                     else "Word of the abandoned promise damages your reputation with the lab crew."),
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
    state = _edit(state, vow, track=after, retries=vow.retries + 1, retry_ready=False,
                  recommit_evidence=state.world.evidence if state.world else ())
    return state, _finish(checkpoint, recommitment=Recommitment(
        dice=(first, second), before=before, after=after, boxes_removed=removed,
    ))
