"""Resolve the scripted research and access moves and publish committed views."""

from collections.abc import Callable

from pydantic import TypeAdapter

from .campaign_store import CampaignStore
from .ordinary import ordinary_roll, press_tech_luck
from .rules.tech import TECH_START
from .quests import TurnRejected, continue_quest, start_quest, start_world_quest
from .thresholds import continue_threshold, from_endure, start_direct
from .rules.action_roll import _roll_die
from .rules.conditions import Impact, Meter
from .rules.reference import ReferenceRepository
from .rules.oracle import resolve_yes_no, roll_core_oracle, roll_percentile
from .world import (
    AlphaAction, SeedScene, AskWorld, GenerateScene, Interact, OracleCheckpoint, Travel, WorldMove, WorldObserve,
    WorldPlan, WorldQuest, WorldResolution,
)
from .world_engine import (
    accessible, apply_plan, authorize_move, gear_result, generate, interact, observe, outcome_effect,
    evidence, project, property_change, travel,
)
from .rules.suffer_table import ENDURE_HARM, ENDURE_STRESS, draw_suffer_table
from .rules.momentum import MomentumRoll, NextRollAdd, finalize_momentum_roll
from .turn import (
    CHECK_GEAR,
    COMPEL,
    FACE_DANGER,
    GEAR_ITEM,
    SECURE_ADVANTAGE,
    Adventure,
    AdventureProposal,
    CheckGear,
    ChooseAdventure,
    ChooseTech,
    DrawWorldOracle,
    InterpretWorldOracle,
    ResolveWorldMove,
    TechResolution,
    Compel,
    Counteroffer,
    SecureAdvantage,
    HEAL,
    HEARTEN,
    RESUPPLY,
    RECOVERY_ITEM,
    GATHER_INFORMATION,
    LOSE_MOMENTUM,
    SACRIFICE_RESOURCES,
    CampaignState,
    Character,
    ChooseBurn,
    ChooseRecovery,
    ChooseQuest,
    FulfillVow,
    ForsakeVow,
    QuestCheckpoint,
    QuestInteraction,
    ReachMilestone,
    SwearVow,
    ChooseSuffer,
    ChooseThreshold,
    FaceThreshold,
    ThresholdCheckpoint,
    ContinueCost,
    CostOption,
    CostStep,
    FaceDanger,
    Investigation,
    Observe,
    ResolveConsequence,
    Recover,
    Recovery,
    RecoveryEffect,
    StartAction,
    SufferCost,
    SufferResolution,
    TurnOperation,
    TurnView,
    VisibleFact,
    obligation_for,
)

_OPERATION = TypeAdapter(TurnOperation)
_RECOVERY_TARGETS = {HEAL: "aid_station", HEARTEN: "quiet_refuge", RESUPPLY: "supply_locker"}
_RECOVERY_APPROACHES = {
    HEAL: {"self_treat", "receive_treatment"},
    HEARTEN: {"comfort"},
    RESUPPLY: {"barter", "threaten", "steal", "scavenge"},
}
_RECOVERY_MISS_FACTS = {HEAL: "aid_setback", HEARTEN: "refuge_setback", RESUPPLY: "locker_setback"}

_ADVENTURE_TARGETS = {
    "compel": ("station_keeper", COMPEL),
    "check_gear": ("gear_pouch", CHECK_GEAR),
}
_PREPARATIONS = {
    "maintenance_console": ("preparation", "console_setback", "You chart a protected route through the maintenance access."),
    "relay_panel": ("relay_preparation", "relay_setback", "You insulate the secondary connection so it will hold under load."),
}
_ADVENTURE_SETBACKS = {COMPEL: "keeper_refusal", CHECK_GEAR: "cable_absence"}
_KEEPER_BENEFIT = "The keeper grants a usable key to the staff entrance."
_COUNTEROFFERS = {
    "heart": Counteroffer(condition="acknowledge_crew", benefit=_KEEPER_BENEFIT,
                          terms="Publicly credit the maintenance crew for preserving the research."),
    "iron": Counteroffer(condition="inspect_conduit", benefit=_KEEPER_BENEFIT,
                         terms="Inspect the energized conduit before the keeper lets anyone through."),
    "shadow": Counteroffer(condition="acknowledge_crew", benefit=_KEEPER_BENEFIT,
                           terms="Put the crew's names on the retrieval record."),
}
_BARTER_OFFER = Counteroffer(condition="transfer_cable", benefit=_KEEPER_BENEFIT,
                            terms="Hand over the diagnostic cable for the crew's repair.")


class GameplayController:
    def __init__(
        self, store: CampaignStore, *, dice_source: Callable[[int], int] = _roll_die,
        reference: ReferenceRepository | None = None,
    ):
        self._store = store
        self._dice_source = dice_source
        self._reference = reference

    def view(self) -> TurnView | None:
        """Read the most recent committed player-facing checkpoint."""
        return self._store.last_view()

    def submit(self, operation: TurnOperation) -> TurnView:
        operation = _OPERATION.validate_python(operation, strict=True)
        return self._store._checkpoint(operation, lambda state: self._apply(state, operation))

    def _apply(self, state: CampaignState, operation: TurnOperation) -> tuple[CampaignState, TurnView]:
        if state.character.ending is not None:
            raise TurnRejected("The character's story has ended. Inspect the saved view or history.")
        state = state.model_copy(update={"revision": state.revision + 1})
        if isinstance(operation, StartAction):
            return self._start(state, operation)

        if state.world and state.world.oracle:
            if not isinstance(operation, (DrawWorldOracle, InterpretWorldOracle)):
                raise TurnRejected("Resolve the outstanding oracle first")
            return _continue_oracle(state, operation, self)
        if isinstance(operation, (DrawWorldOracle, InterpretWorldOracle)):
            raise TurnRejected("No pending oracle for this action")
        threshold = state.threshold_pending
        if threshold is None and isinstance(operation, ChooseThreshold) and state.pending:
            # An older save may already have committed a blocked Endure roll.
            threshold = from_endure(state, state.pending)
        if threshold is not None:
            if not isinstance(operation, (ChooseThreshold, ChooseQuest, ChooseBurn)):
                raise TurnRejected("Resolve the outstanding threshold consequence first")
            return _threshold_view(*continue_threshold(state, threshold, operation, self._dice_source))
        if isinstance(operation, ChooseThreshold):
            raise TurnRejected("No pending threshold for this action")
        quest = state.quest_pending
        if quest is not None and isinstance(operation, (ChooseBurn, ChooseQuest)):
            if quest.action_id != operation.action_id:
                raise TurnRejected("No pending quest checkpoint for this action")
            return _quest_view(*continue_quest(state, quest, operation, self._dice_source))
        if isinstance(operation, ChooseQuest):
            raise TurnRejected("No pending quest choice for this action")
        pending = state.pending
        if pending is None or pending.action_id != operation.action_id:
            raise TurnRejected("No pending checkpoint for this action")
        if isinstance(operation, ChooseTech):
            return _choose_tech(state, pending, operation, self._dice_source)
        if isinstance(operation, ChooseBurn):
            if pending.stage != "awaiting_burn":
                raise TurnRejected("This action has no outstanding burn choice")
            return _finalize(state, pending, burn_choice=operation.burn)
        if isinstance(operation, ContinueCost):
            return _continue_cost(state, pending, operation, self)
        if isinstance(operation, ResolveWorldMove):
            return _resolve_world_move(state, pending, operation, self)
        if isinstance(operation, ChooseAdventure):
            if pending.world_move:
                return _choose_world(state, pending, operation, self)
            return _choose_adventure(state, pending, operation, self)
        if isinstance(operation, ChooseRecovery):
            return _choose_recovery(state, pending, operation, self)
        if isinstance(operation, ChooseSuffer):
            return _choose_suffer(state, pending, operation, self)
        if pending.world_move:
            raise TurnRejected("Submit a typed world consequence for this move")
        return _resolve_consequence(state, pending, operation, self)

    def _start(self, state: CampaignState, operation: StartAction) -> tuple[CampaignState, TurnView]:
        if state.pending is not None or state.quest_pending is not None or state.threshold_pending is not None:
            raise TurnRejected("Resolve the pending action before starting another")
        proposal = operation.proposal
        if state.alpha and state.alpha.latest and (state.alpha.latest.choices or state.alpha.latest.unresolved):
            if not isinstance(proposal, AlphaAction):
                raise TurnRejected("The open-campaign move still has an outstanding choice or consequence")
        if isinstance(proposal, AlphaAction):
            from .alpha_rules import resolve_alpha

            return _world_view(resolve_alpha(state, operation.action_id, proposal, self), operation.action_id)
        if isinstance(proposal, SeedScene):
            if state.alpha is None or self._reference is None:
                raise TurnRejected("Only an open campaign uses source-linked scene seeds")
            from .alpha_setup import draw_scene

            location = state.world.get(state.world.location_id)
            if location.entity_id in dict(state.alpha.seeds):
                raise TurnRejected("This scene already has committed oracle results")
            draws = draw_scene(self._reference, location.value("region_kind"), self._dice_source)
            alpha = state.alpha.model_copy(update={"seeds": (*state.alpha.seeds, (location.entity_id, draws))})
            return _world_view(state.model_copy(update={"alpha": alpha}), operation.action_id)
        if state.world:
            if state.world.oracle:
                raise TurnRejected("Resolve the outstanding oracle before starting another action")
            if state.alpha and isinstance(proposal, AskWorld) and proposal.question and proposal.question.table_id:
                if self._reference is None:
                    raise TurnRejected("Load the pinned rules before selecting an oracle table")
                try:
                    self._reference.percentile_table(proposal.question.table_id)
                except (KeyError, TypeError, ValueError):
                    raise TurnRejected("The proposed oracle needs an unsupported official table procedure") from None
            if isinstance(proposal, WorldQuest):
                return _quest_view(*start_world_quest(state, operation.action_id, proposal, self._dice_source))
            if isinstance(proposal, WorldMove):
                return _start_world_move(state, operation.action_id, proposal, self)
            return _start_world_interaction(state, operation)
        if isinstance(proposal, (WorldQuest, WorldMove, WorldObserve, Travel, Interact, AskWorld, GenerateScene, WorldPlan)):
            raise TurnRejected("This save uses the legacy fixture interface")
        if isinstance(proposal, FaceThreshold):
            return _threshold_view(*start_direct(state, operation.action_id, proposal, self._dice_source))
        if isinstance(proposal, (SwearVow, QuestInteraction, ReachMilestone, FulfillVow, ForsakeVow)):
            return _quest_view(*start_quest(state, operation.action_id, proposal, self._dice_source))
        facts = {fact.fact_id: fact for fact in state.facts}
        known = set(state.known_fact_ids)
        if isinstance(proposal, Observe):
            ids = set(proposal.fact_ids)
            if not ids or len(ids) != len(proposal.fact_ids) or not ids <= known:
                raise TurnRejected("Observation requires distinct known fixture facts")
            return state, _view(state, operation.action_id, fact_ids=proposal.fact_ids)

        if isinstance(proposal, (SecureAdvantage, Compel, CheckGear)):
            return _start_adventure(state, operation.action_id, proposal, self)
        if proposal.required_modifier is not None:
            raise TurnRejected("Unsupported applicable roll modification")
        recovery = None
        if isinstance(proposal, Recover):
            site = state.recovery_site
            if (site is None or proposal.target_fact_id != _RECOVERY_TARGETS[proposal.move_id]
                or proposal.target_fact_id not in known):
                raise TurnRejected("Recovery requires the known fixture opportunity")
            if proposal.target_fact_id in site.spent_opportunities:
                raise TurnRejected("This recovery opportunity has already resolved")
            if proposal.approach not in _RECOVERY_APPROACHES[proposal.move_id]:
                raise TurnRejected("Unsupported recovery approach for this move")
            if proposal.needed_item_id is not None and (
                proposal.move_id != RESUPPLY or proposal.needed_item_id != RECOVERY_ITEM
                or not site.item_available or RECOVERY_ITEM in site.owned_items
            ):
                raise TurnRejected("The specific item is unavailable for this recovery")
            if proposal.progress_track_id is not None and (
                proposal.move_id != HEAL or state.payment_track(proposal.progress_track_id) is None
            ):
                raise TurnRejected("Recovery cannot use the proposed progress track")
            approach = None
            recovery = Recovery(proposal=proposal)
        elif isinstance(proposal, FaceDanger):
            if proposal.target_fact_id != "service_hatch" or not {
                proposal.target_fact_id, proposal.risk_fact_id, *proposal.precaution_fact_ids,
            } <= known:
                raise TurnRejected("Face Danger requires the known service hatch and known references")
            if proposal.risk_fact_id != "hatch_risk" or proposal.precaution_fact_ids not in (
                (), ("safety_tether",)
            ):
                raise TurnRejected("Risk and precautions must fit the fixture")
            if state.hatch_access != "jammed":
                raise TurnRejected("The access obstacle has already resolved or is unavailable")
            approach = proposal
        else:
            if proposal.move_id != GATHER_INFORMATION:
                raise TurnRejected("Unsupported move")
            if proposal.target_fact_id != "terminal" or proposal.target_fact_id not in known:
                raise TurnRejected("Investigation requires the known fixture target")
            if any(fact.role in {"clue", "complication", "threat"} and fact.fact_id in known
                   for fact in state.facts):
                raise TurnRejected("The scripted investigation has already resolved at this site")
            approach = None

        character = state.character
        stat = approach.approach if approach else "wits"
        base = recovery.proposal.stat_value(character) if recovery else getattr(character, stat)
        state, roll = ordinary_roll(state, base, self._dice_source)
        move_id = recovery.proposal.move_id if recovery else FACE_DANGER if approach else GATHER_INFORMATION
        if roll.burn_preview is None:
            investigation = _finalized_investigation(operation.action_id, roll, None, move_id, approach, recovery)
            if recovery:
                return _advance_recovery(state, investigation)
        else:
            investigation = Investigation(
                action_id=operation.action_id, stage="awaiting_burn", roll=roll,
                move_id=move_id, approach=approach, recovery=recovery,
            )
        return _pending_view(state, investigation)


def _view(
    state: CampaignState,
    action_id: str,
    *,
    investigation: Investigation | None = None,
    quest: QuestCheckpoint | None = None,
    threshold: ThresholdCheckpoint | None = None,
    fact_ids: tuple[str, ...] = (),
) -> TurnView:
    visible = {
        fact.fact_id: fact.text for fact in state.facts if fact.fact_id in state.known_fact_ids
    }
    return TurnView(
        revision=state.revision, action_id=action_id,
        stage=(threshold.stage if threshold and (investigation is None or threshold.stage != "threshold_blocked")
               else quest.stage if quest else investigation.stage if investigation else "observed"),
        threshold=threshold, character_status=state.character.status, ending=state.character.ending,
        quest=quest, vows=state.vows, quests_legacy=state.quests_legacy,
        momentum=state.character.momentum.current, research_access=None if state.world else state.research_access,
        investigation=investigation, hatch_access=state.hatch_access,
        supply=state.character.conditions.supply, active_track=state.active_track,
        health=state.character.conditions.health, spirit=state.character.conditions.spirit,
        impacts=tuple(sorted(mark.impact for mark in state.character.conditions.impacts)),
        owned_items=(
            *(state.recovery_site.owned_items if state.recovery_site else ()),
            *((GEAR_ITEM,) if state.adventure_site and state.adventure_site.item == "owned" else ()),
        ),
        adventure_site=state.adventure_site, next_roll_add=state.next_roll_add,
        assets=state.character.assets, world=project(state.world) if state.world else None,
        alpha_checkpoint=state.alpha.latest if state.alpha else None,
        service_lights=state.recovery_site.service_lights if state.recovery_site else None,
        facts=tuple(VisibleFact(fact_id=fact_id, text=visible[fact_id]) for fact_id in fact_ids),
    )


def _threshold_view(
    state: CampaignState, threshold: ThresholdCheckpoint, fact_ids: tuple[str, ...] = (),
) -> tuple[CampaignState, TurnView]:
    parent = state.pending
    if parent is not None:
        parent = parent.model_copy(update={"cost_momentum": state.character.momentum})
    done = threshold.stage in {"threshold_completed", "terminal"}
    state = state.model_copy(update={"threshold_pending": None if done else threshold, "pending": parent})
    if parent is not None and threshold.stage == "threshold_completed":
        parent = parent.model_copy(update={"unsupported_reason": None})
        state, view = _finish_suffer(state, parent, fact_ids)
        return state, view.model_copy(update={"threshold": threshold})
    if threshold.stage == "terminal":
        state = state.model_copy(update={"pending": None})
    return state, _view(state, threshold.action_id, investigation=parent, threshold=threshold, fact_ids=fact_ids)


def _quest_view(state: CampaignState, quest: QuestCheckpoint) -> tuple[CampaignState, TurnView]:
    state = state.model_copy(update={"quest_pending": None if quest.stage == "quest_completed" else quest})
    return state, _view(state, quest.action_id, quest=quest)


def _pending_view(
    state: CampaignState, investigation: Investigation, fact_ids: tuple[str, ...] = ()
) -> tuple[CampaignState, TurnView]:
    state = state.model_copy(update={"pending": investigation})
    return state, _view(state, investigation.action_id, investigation=investigation, fact_ids=fact_ids)


def _finalized_investigation(
    action_id: str, roll: MomentumRoll, burn_choice: bool | None,
    move_id: str, approach: FaceDanger | None, recovery: Recovery | None = None,
    adventure: Adventure | None = None, tech: TechResolution | None = None,
    world_move: WorldResolution | None = None,
) -> Investigation:
    final = finalize_momentum_roll(roll, burn=burn_choice is True)
    return Investigation(
        action_id=action_id, stage="awaiting_consequence", roll=roll,
        burn_choice=burn_choice, final=final, obligation=obligation_for(final, move_id),
        move_id=move_id, approach=approach, recovery=recovery, adventure=adventure, tech=tech, world_move=world_move,
    )


def _finalize(
    state: CampaignState, pending: Investigation, *, burn_choice: bool | None
) -> tuple[CampaignState, TurnView]:
    investigation = _finalized_investigation(
        pending.action_id, pending.roll, burn_choice, pending.move_id, pending.approach, pending.recovery, pending.adventure, pending.tech, pending.world_move,
    )
    character = state.character.model_copy(update={"momentum": investigation.final.momentum})
    state = state.model_copy(update={"character": character})
    if investigation.world_move:
        return _advance_world_roll(state, investigation)
    if investigation.recovery:
        return _advance_recovery(state, investigation)
    if investigation.adventure:
        return _advance_adventure(state, investigation)
    return _pending_view(state, investigation)


def _resolve_consequence(
    state: CampaignState, pending: Investigation, operation: ResolveConsequence, engine: GameplayController
) -> tuple[CampaignState, TurnView]:
    if pending.stage != "awaiting_consequence" or pending.final is None:
        raise TurnRejected("This action does not accept a consequence proposal at its current stage")

    facts = {fact.fact_id: fact for fact in state.facts}
    ids = set(operation.fact_ids)
    if len(ids) != len(operation.fact_ids) or not ids <= facts.keys() or ids.intersection(state.known_fact_ids):
        raise TurnRejected("Consequence requires distinct unrevealed fixture facts")

    # These roles bind the adjudicator's proposal to the established fixture.
    required_roles, allowed_prices = {
        "adventure_price": ({"adventure_setback"}, {"narrative", "suffer"}),
        "clue": ({"clue"}, {"none"}),
        "clue_and_complication": ({"clue", "complication"}, {"none", "suffer"}),
        "threat_and_price": ({"threat"}, {"narrative", "suffer"}),
        "access": ({"access"}, {"none"}),
        "access_and_suffer": ({"access"}, {"suffer"}),
        "access_setback_and_price": ({"access_setback"}, {"narrative", "suffer"}),
        "recovery_price": ({"recovery_miss"}, {"narrative", "suffer"}),
        "hearten_recovery": ({"hearten_complication"}, {"suffer"}),
        "resupply_recovery": ({"supply_obstacle"}, {"narrative", "suffer"}),
    }.get(pending.obligation, (set(), set()))
    if len(ids) != len(required_roles) or {facts[fact_id].role for fact_id in ids} != required_roles:
        raise TurnRejected("Proposed facts do not satisfy the pending outcome")
    if operation.price not in allowed_prices:
        raise TurnRejected("Proposed price does not satisfy the pending outcome")
    if operation.obligation is not None and operation.obligation != pending.obligation:
        raise TurnRejected("Proposed obligation does not match the stored outcome")

    cost = operation.cost
    if pending.adventure:
        target = pending.adventure.proposal.target_fact_id
        setback = (_PREPARATIONS[target][1] if pending.move_id == SECURE_ADVANTAGE
                   else _ADVENTURE_SETBACKS[pending.move_id])
        if (pending.obligation != "adventure_price" or operation.effect is not None
            or operation.target_fact_id != target or ids != {setback}):
            raise TurnRejected("Propose the recorded setback and a fitting contextual price")
    elif pending.recovery:
        proposal = pending.recovery.proposal
        expected_fact = {
            "recovery_price": _RECOVERY_MISS_FACTS[proposal.move_id],
            "hearten_recovery": "refuge_alarm",
            "resupply_recovery": "locker_interlock",
        }[pending.obligation]
        if (operation.obligation != pending.obligation or operation.target_fact_id != proposal.target_fact_id
            or operation.effect is not None or ids != {expected_fact}):
            raise TurnRejected("Proposed consequence must match the recovery opportunity and obligation")
        if pending.obligation == "hearten_recovery" and (
            cost is None or cost.move_id != LOSE_MOMENTUM or cost.amount != 1
        ):
            raise TurnRejected("Hearten requires its complication and Lose Momentum (1)")
        if pending.obligation == "resupply_recovery" and pending.recovery.selected is None:
            raise TurnRejected("Choose the intended resupply benefit first")
    elif pending.approach:
        expected_effect = "obstruct_access" if pending.required_fate_move else "open_access"
        if (operation.obligation != pending.obligation
            or operation.target_fact_id != pending.approach.target_fact_id
            or operation.effect != expected_effect):
            raise TurnRejected("Proposed obligation, target and effect must match Face Danger")
        if operation.price == "suffer" and cost is None:
            raise TurnRejected("Face Danger requires a typed suffer cost and amount")
        if pending.obligation == "access_and_suffer" and (cost is None or cost.amount != 1):
            raise TurnRejected("A Face Danger weak hit requires exactly one point of suffer cost")
    elif operation.effect is not None or operation.target_fact_id not in (None, "terminal"):
        raise TurnRejected("Gather Information must address the research terminal")

    if operation.required_suffer_move:
        # SF-008 proposals preserve an unresolved legacy obligation when no
        # enforceable amount was provided.
        return _pending_view(state, pending.model_copy(update={
            "stage": "unsupported", "required_suffer_move": operation.required_suffer_move,
        }))

    if cost is not None and cost.amount > 3:
        raise TurnRejected("This fixture supports contextual costs from one to three points")
    if cost is not None and cost.progress_track_id is not None and (
        state.payment_track(cost.progress_track_id) is None
    ):
        raise TurnRejected("Proposed track is not the relevant fixture track")

    state = state.model_copy(update={
        "known_fact_ids": (*state.known_fact_ids, *operation.fact_ids),
        "research_access": "sealed_section" if pending.obligation == "threat_and_price" else state.research_access,
        "hatch_access": {"open_access": "open", "obstruct_access": "obstructed"}.get(
            operation.effect, state.hatch_access
        ),
    })
    if pending.obligation == "resupply_recovery" and operation.price == "narrative":
        state = state.model_copy(update={"recovery_site": state.recovery_site.model_copy(
            update={"service_lights": False}
        )})
    if cost is None:
        return _complete(state, pending, operation.fact_ids)
    source = pending.required_fate_move or pending.move_id
    if cost.move_id in {ENDURE_HARM, ENDURE_STRESS}:
        return _begin_suffer(state, pending, cost, source, engine, operation.fact_ids)
    return _start_cost(
        state, pending, cost, operation.fact_ids, engine,
        step_id=f"{pending.action_id}/cost", source_id=source,
    )


def _complete(
    state: CampaignState, pending: Investigation, fact_ids: tuple[str, ...] = ()
) -> tuple[CampaignState, TurnView]:
    recovery = pending.recovery
    if (recovery and pending.move_id == RESUPPLY and pending.final.outcome != "miss"
        and recovery.benefit is None):
        state, pending = _award_recovery(state, pending)
    reward = {
        "adventure_hit": 0, "adventure_price": 0,
        "clue": 2, "clue_and_complication": 1, "access": 1,
        "access_and_suffer": 0, "threat_and_price": 0, "access_setback_and_price": 0,
        "heal_recovery": 0, "hearten_recovery": 0, "resupply_recovery": 0, "recovery_price": 0,
    }[pending.obligation]
    character = state.character.model_copy(update={
        "momentum": state.character.momentum.gain(reward).momentum,
    })
    state = state.model_copy(update={"character": character, "pending": None})
    completed = pending.model_copy(update={"stage": "completed", "obligation": None})
    return state, _view(state, pending.action_id, investigation=completed, fact_ids=fact_ids)


def _pay(
    character: Character, *, step_id: str, source_id: str, move_id: str, amount: int
) -> tuple[Character, CostStep, str | None]:
    before = character.conditions
    marked = False
    reason = None
    if move_id == LOSE_MOMENTUM:
        loss = character.momentum.lose(amount)
        character = character.model_copy(update={"momentum": loss.momentum})
        applied = -loss.actual_change
    elif move_id == SACRIFICE_RESOURCES:
        loss = before.sacrifice_resources(amount, authorized=True)
        marked = loss.marked_impact == Impact.UNPREPARED
        character = character.model_copy(update={
            "conditions": loss.state,
            "momentum": character.momentum.with_applicable_impacts(len(loss.state.impacts)),
        })
        applied = -loss.actual_change
        if loss.unapplied_loss:
            reason = "unprepared_requires_other_suffer" if loss.alternate_suffer_cost else "initial_supply_overflow"
    else:
        applied = 0
        reason = "unsupported_suffer_move"
    return character, CostStep(
        step_id=step_id, source_id=source_id, move_id=move_id,
        requested=amount, applied=applied, marked_unprepared=marked,
    ), reason


def _start_cost(
    state: CampaignState, pending: Investigation, cost: SufferCost, fact_ids: tuple[str, ...],
    engine: GameplayController, *, step_id: str, source_id: str,
) -> tuple[CampaignState, TurnView]:
    character, step, reason = _pay(
        state.character, step_id=step_id, source_id=source_id,
        move_id=cost.move_id, amount=cost.amount,
    )
    state = state.model_copy(update={"character": character})
    pending = pending.model_copy(update={"costs": (*pending.costs, step), "cost_momentum": character.momentum})
    if not step.remainder:
        return _after_cost(state, pending, engine, fact_ids)

    options = []
    if cost.move_id == LOSE_MOMENTUM:
        if cost.alternate_move_id is not None:
            options.append(CostOption(kind="alternate", target_id=cost.alternate_move_id))
        track = state.payment_track(cost.progress_track_id) if cost.progress_track_id else None
        if (track
            and track.track.ticks >= track.track.ticks_per_mark):
            options.append(CostOption(kind="progress", target_id=track.track_id))

    pending = pending.model_copy(update={
        "stage": "awaiting_cost" if options else "unsupported",
        "legal_cost_options": tuple(options),
        "unsupported_reason": None if options else reason or "no_supported_momentum_remainder_route",
        "required_suffer_move": step.move_id if reason == "unsupported_suffer_move" else None,
    })
    if pending.suffer and not options:
        pending = pending.model_copy(update={"suffer": pending.suffer.model_copy(update={"stage": "blocked"})})
    return _pending_view(state, pending, fact_ids)


def _continue_cost(
    state: CampaignState, pending: Investigation, operation: ContinueCost, engine: GameplayController
) -> tuple[CampaignState, TurnView]:
    if pending.stage != "awaiting_cost":
        raise TurnRejected("This action is not awaiting a cost continuation")
    step = pending.costs[-1]
    if operation.step_id != step.step_id or operation.option not in pending.legal_cost_options:
        raise TurnRejected("Choose a recorded continuation for the outstanding cost")
    option = operation.option
    if pending.suffer:
        child = pending.suffer
        pending = pending.model_copy(update={
            "legal_cost_options": (),
            "suffer": child.model_copy(update={"continuations": (*child.continuations, option)}),
        })
    else:
        pending = pending.model_copy(update={
            "legal_cost_options": (), "selected_cost_option": option,
        })
    if option.kind == "progress":
        track = state.payment_track(option.target_id)
        if track is None or track.track.ticks < track.track.ticks_per_mark:
            raise TurnRejected("The selected track cannot pay one full rank unit")
        payment = track.track.clear()
        if state.vows:
            state = state.model_copy(update={"vows": tuple(
                vow.model_copy(update={"track": payment.track}) if vow.vow_id == option.target_id else vow
                for vow in state.vows
            )})
        else:
            state = state.model_copy(update={"active_track": track.model_copy(update={"track": payment.track})})
        if pending.suffer:
            child = pending.suffer
            pending = pending.model_copy(update={"suffer": child.model_copy(update={
                "progress_payments": (*child.progress_payments, payment),
            })})
        else:
            pending = pending.model_copy(update={"progress_payment": payment})
        return _after_cost(state, pending, engine)

    if pending.suffer is None and option.target_id in {ENDURE_HARM, ENDURE_STRESS}:
        return _begin_suffer(
            state, pending, SufferCost(move_id=option.target_id, amount=step.remainder),
            step.step_id, engine,
        )

    character, alternate, reason = _pay(
        state.character, step_id=f"{step.step_id}/alternate", source_id=step.step_id,
        move_id=option.target_id, amount=step.remainder,
    )
    state = state.model_copy(update={"character": character})
    pending = pending.model_copy(update={
        "costs": (*pending.costs, alternate), "cost_momentum": character.momentum,
    })
    if not alternate.remainder:
        return _after_cost(state, pending, engine)
    if pending.suffer:
        pending = pending.model_copy(update={"suffer": pending.suffer.model_copy(update={"stage": "blocked"})})
    return _pending_view(state, pending.model_copy(update={
        "stage": "unsupported", "unsupported_reason": reason,
        "required_suffer_move": alternate.move_id if reason == "unsupported_suffer_move" else None,
    }))


def _begin_suffer(
    state: CampaignState, pending: Investigation, cost: SufferCost,
    source_id: str, engine: GameplayController, fact_ids: tuple[str, ...] = (),
) -> tuple[CampaignState, TurnView]:
    child_id = f"{pending.action_id}/endure"
    child = SufferResolution(
        child_id=child_id, parent_action_id=pending.action_id,
        initial_step_id=f"{child_id}/initial", move_id=cost.move_id, stage="cost",
        continuation="resistance", routing=cost,
    )
    loss = state.character.conditions.lose(child.meter, cost.amount)
    character = state.character.model_copy(update={"conditions": loss.state})
    state = state.model_copy(update={"character": character})
    step = CostStep(
        step_id=child.initial_step_id, source_id=source_id, move_id=child.move_id,
        requested=cost.amount, applied=-loss.actual_change,
    )
    pending = pending.model_copy(update={
        "suffer": child, "costs": (*pending.costs, step), "cost_momentum": character.momentum,
    })
    if loss.unapplied_loss:
        return _suffer_momentum_cost(
            state, pending, loss.unapplied_loss, engine, fact_ids, source_id=step.step_id,
        )
    return _after_cost(state, pending, engine, fact_ids)


def _suffer_momentum_cost(
    state: CampaignState, pending: Investigation, amount: int, engine: GameplayController,
    fact_ids: tuple[str, ...] = (), *, source_id: str,
) -> tuple[CampaignState, TurnView]:
    child = pending.suffer
    cost = SufferCost(
        move_id=LOSE_MOMENTUM, amount=amount,
        progress_track_id=child.routing.progress_track_id,
        alternate_move_id=child.routing.alternate_move_id,
    )
    return _start_cost(
        state, pending, cost, fact_ids, engine,
        step_id=f"{child.child_id}/momentum/{len(pending.costs)}", source_id=source_id,
    )


def _after_cost(
    state: CampaignState, pending: Investigation, engine: GameplayController,
    fact_ids: tuple[str, ...] = (),
) -> tuple[CampaignState, TurnView]:
    child = pending.suffer
    if child is None:
        return _complete(state, pending, fact_ids)
    next_stage = child.continuation
    pending = pending.model_copy(update={"suffer": child.model_copy(update={"continuation": None})})
    if next_stage == "resistance":
        if state.character.conditions.value(child.meter) == 0:
            return _roll_suffer(state, pending, engine, fact_ids)
        return _offer_suffer(state, pending, "resistance", ("resist", "accept_loss"), fact_ids)
    if next_stage == "recovery":
        return _recover_suffer(state, pending)
    if next_stage == "miss":
        return _after_suffer_miss_cost(state, pending, engine)
    raise TurnRejected("Suffer cost has no recorded continuation")


def _offer_suffer(
    state: CampaignState, pending: Investigation, stage: str, choices: tuple[str, ...],
    fact_ids: tuple[str, ...] = (),
) -> tuple[CampaignState, TurnView]:
    child = pending.suffer.model_copy(update={"stage": stage, "legal_choices": choices})
    return _pending_view(state, pending.model_copy(update={
        "stage": "awaiting_suffer", "suffer": child,
    }), fact_ids)


def _roll_suffer(
    state: CampaignState, pending: Investigation, engine: GameplayController,
    fact_ids: tuple[str, ...] = (),
) -> tuple[CampaignState, TurnView]:
    child = pending.suffer
    character = state.character
    meter = character.conditions.value(child.meter)
    base = max(meter, getattr(character, child.stat))
    state, roll = ordinary_roll(state, base, engine._dice_source)
    pending = pending.model_copy(update={"suffer": child.model_copy(update={"roll": roll, "roll_time_meter": meter})})
    if roll.burn_preview is not None:
        return _offer_suffer(state, pending, "burn", ("burn", "decline_burn"), fact_ids)
    return _resolve_suffer_roll(state, pending, False, fact_ids)


def _resolve_suffer_roll(
    state: CampaignState, pending: Investigation, burn: bool, fact_ids: tuple[str, ...] = (),
) -> tuple[CampaignState, TurnView]:
    child = pending.suffer
    final = finalize_momentum_roll(child.roll, burn=burn)
    character = state.character.model_copy(update={"momentum": final.momentum})
    state = state.model_copy(update={"character": character})
    pending = pending.model_copy(update={
        "suffer": child.model_copy(update={"final": final}), "cost_momentum": final.momentum,
    })
    blocked = character.conditions.has_impact(child.temporary)
    if final.outcome == "strong_hit":
        if blocked:
            return _gain_suffer_momentum(state, pending, fact_ids)
        return _offer_suffer(state, pending, "hit", ("recover", "gain_momentum"), fact_ids)
    if final.outcome == "weak_hit":
        if blocked:
            return _finish_suffer(state, pending, fact_ids)
        return _offer_suffer(state, pending, "hit", ("trade_momentum", "press_on"), fact_ids)
    return _offer_suffer(state, pending, "miss_cost", ("lose_meter", "lose_momentum"), fact_ids)


def _finish_suffer(
    state: CampaignState, pending: Investigation, fact_ids: tuple[str, ...] = (),
) -> tuple[CampaignState, TurnView]:
    child = pending.suffer.model_copy(update={"stage": "completed", "legal_choices": ()})
    return _complete(state, pending.model_copy(update={"suffer": child}), fact_ids)


def _gain_suffer_momentum(
    state: CampaignState, pending: Investigation, fact_ids: tuple[str, ...] = (),
) -> tuple[CampaignState, TurnView]:
    character = state.character.model_copy(update={
        "momentum": state.character.momentum.gain(1).momentum,
    })
    return _finish_suffer(state.model_copy(update={"character": character}), pending, fact_ids)


def _recover_suffer(
    state: CampaignState, pending: Investigation,
) -> tuple[CampaignState, TurnView]:
    gain = state.character.conditions.gain(pending.suffer.meter, 1)
    if gain.blocked_by is not None:
        raise TurnRejected("An impact blocks recovery")
    character = state.character.model_copy(update={"conditions": gain.state})
    return _finish_suffer(state.model_copy(update={"character": character}), pending)


def _after_suffer_miss_cost(
    state: CampaignState, pending: Investigation, engine: GameplayController,
) -> tuple[CampaignState, TurnView]:
    child = pending.suffer
    conditions = state.character.conditions
    if conditions.value(child.meter) > 0:
        return _finish_suffer(state, pending)
    choices = []
    if not conditions.has_impact(child.temporary):
        choices.append("mark_temporary")
    if not conditions.has_impact(child.permanent):
        choices.append("mark_permanent")
    if not choices:
        return _suffer_table(state, pending, engine)
    return _offer_suffer(state, pending, "impact", (*choices, "roll_table"))


def _suffer_table(
    state: CampaignState, pending: Investigation, engine: GameplayController,
) -> tuple[CampaignState, TurnView]:
    if engine._reference is None:
        raise TurnRejected("Load the pinned reference data to resolve the required Endure table")
    child = pending.suffer
    table = draw_suffer_table(engine._reference, child.move_id, dice_source=engine._dice_source)
    child = child.model_copy(update={"table": table, "legal_choices": ()})
    pending = pending.model_copy(update={"suffer": child})
    if table.follow_up is None:
        return _finish_suffer(state, pending)
    pending = pending.model_copy(update={
        "stage": "unsupported", "unsupported_reason": table.instruction,
        "suffer": child.model_copy(update={"stage": "blocked"}),
    })
    threshold = from_endure(state, pending)
    if threshold is not None:
        return _threshold_view(state.model_copy(update={"pending": pending}), threshold)
    return _pending_view(state, pending)


def _choose_suffer(
    state: CampaignState, pending: Investigation, operation: ChooseSuffer, engine: GameplayController,
) -> tuple[CampaignState, TurnView]:
    child = pending.suffer
    choice = operation.choice
    if (pending.stage != "awaiting_suffer" or child is None or operation.child_id != child.child_id
        or choice not in child.legal_choices):
        raise TurnRejected("Choose a recorded legal option for the pending Endure move")
    child = child.model_copy(update={"decisions": (*child.decisions, choice), "legal_choices": ()})
    pending = pending.model_copy(update={"suffer": child})

    match choice:
        case "resist":
            return _roll_suffer(state, pending, engine)
        case "accept_loss" | "press_on":
            return _finish_suffer(state, pending)
        case "burn" | "decline_burn":
            return _resolve_suffer_roll(state, pending, choice == "burn")
        case "recover":
            return _recover_suffer(state, pending)
        case "gain_momentum":
            return _gain_suffer_momentum(state, pending)
        case "trade_momentum" | "lose_momentum":
            pending = pending.model_copy(update={"suffer": child.model_copy(update={
                "stage": "cost", "continuation": "recovery" if choice == "trade_momentum" else "miss",
            })})
            return _suffer_momentum_cost(
                state, pending, 1 if choice == "trade_momentum" else 2, engine,
                source_id=child.child_id,
            )
        case "lose_meter":
            loss = state.character.conditions.lose(child.meter, 1)
            character = state.character.model_copy(update={"conditions": loss.state})
            state = state.model_copy(update={"character": character})
            step = CostStep(
                step_id=f"{child.child_id}/miss", source_id=child.child_id,
                move_id=child.move_id, requested=1, applied=-loss.actual_change,
            )
            pending = pending.model_copy(update={"costs": (*pending.costs, step)})
            if loss.unapplied_loss:
                return _pending_view(state, pending.model_copy(update={
                    "stage": "unsupported", "unsupported_reason": "extra_meter_loss_at_zero",
                    "suffer": child.model_copy(update={"stage": "blocked"}),
                }))
            return _after_suffer_miss_cost(state, pending, engine)
        case "mark_temporary" | "mark_permanent":
            impact = child.temporary if choice == "mark_temporary" else child.permanent
            conditions = state.character.conditions.mark(impact, authorized=True)
            character = state.character.model_copy(update={
                "conditions": conditions,
                "momentum": state.character.momentum.with_applicable_impacts(len(conditions.impacts)),
            })
            state = state.model_copy(update={"character": character})
            return _finish_suffer(
                state, pending.model_copy(update={"suffer": child.model_copy(update={"impact": impact})}),
            )
        case "roll_table":
            return _suffer_table(state, pending, engine)
    raise TurnRejected("Unsupported Endure choice")


def _choose_tech(
    state: CampaignState, pending: Investigation, operation: ChooseTech, dice: Callable[[int], int],
) -> tuple[CampaignState, TurnView]:
    tech = pending.tech
    if pending.stage != "awaiting_tech" or tech is None or operation.choice not in tech.legal_choices:
        raise TurnRejected("This action has no outstanding Tech choice")
    replacement = press_tech_luck(tech.initial, dice) if operation.choice == "press_luck" else None
    tech = tech.model_copy(update={
        "choice": operation.choice, "choice_revision": state.revision, "replacement": replacement,
    })
    roll = replacement or tech.initial
    pending = pending.model_copy(update={"tech": tech, "roll": roll})
    if roll.burn_preview is not None:
        return _pending_view(state, pending.model_copy(update={"stage": "awaiting_burn"}))
    return _finalize(state, pending, burn_choice=None)


def _world_view(state: CampaignState, action_id: str) -> tuple[CampaignState, TurnView]:
    oracle = state.world.oracle
    stage = ("oracle_drawn" if oracle.roll else "oracle_question") if oracle else "world"
    return state, _view(state, action_id).model_copy(update={"stage": stage})


def _start_world_interaction(state: CampaignState, operation: StartAction) -> tuple[CampaignState, TurnView]:
    world, action_id, proposal = state.world, operation.action_id, operation.proposal
    match proposal:
        case WorldObserve():
            world = observe(world, action_id, proposal.target_id)
        case GenerateScene():
            world = generate(world, proposal, action_id)
        case Travel():
            first_visit = proposal.destination_id not in world.generated
            world = travel(world, proposal, action_id)
            if state.alpha and first_visit:
                world = evidence(world, action_id)
        case Interact():
            world = interact(world, proposal, action_id)
        case WorldPlan():
            before = world
            world = apply_plan(world, proposal, action_id)
            if state.alpha and (world.entities != before.entities or world.testimony != before.testimony):
                world = evidence(world, action_id)
        case AskWorld():
            if proposal.question is not None:
                candidate = proposal.question
                target = world.get(candidate.target_id)
                if (target is None or target.hidden or not accessible(world, target)
                    or not candidate.property_key.startswith("detail_")
                    or target.value(candidate.property_key) is not None
                    or not any(item.entity_id == target.entity_id for item in world.observations)
                    or any(other.question_id == candidate.question_id or (
                        other.target_id == candidate.target_id and (
                            other.property_key == candidate.property_key
                            or "".join(ch for ch in other.prompt.casefold() if ch.isalnum())
                            == "".join(ch for ch in candidate.prompt.casefold() if ch.isalnum())
                        )
                    ) for other in world.questions)):
                    raise TurnRejected("The requested detail is unavailable or already established")
                world = world.model_copy(update={"questions": (*world.questions, candidate)})
            question = next((question for question in world.questions if question.question_id == proposal.question_id), None)
            if question is None or question.question_id in world.resolved_questions:
                raise TurnRejected("The oracle requires an unresolved question")
            target = world.get(question.target_id)
            if target is None or target.hidden or not accessible(world, target):
                raise TurnRejected("This question is unavailable here")
            oracle_id = question.table_id or f"starforged/oracles/moves/ask_the_oracle/{question.odds.value}"
            world = world.model_copy(update={"oracle": OracleCheckpoint(
                question=question, action_id=action_id, oracle_id=oracle_id,
            )})
        case _:
            raise TurnRejected("Only world proposals can act on this campaign")
    return _world_view(state.model_copy(update={"world": world}), action_id)


def _continue_oracle(
    state: CampaignState, operation: DrawWorldOracle | InterpretWorldOracle, engine: GameplayController,
) -> tuple[CampaignState, TurnView]:
    world = state.world
    oracle = world.oracle
    question = oracle.question
    if oracle.action_id != operation.action_id:
        raise TurnRejected("Use the outstanding oracle action ID")
    if isinstance(operation, DrawWorldOracle):
        if oracle.roll is not None:
            raise TurnRejected("The oracle has already answered")
        if question.odds is not None:
            roll = roll_percentile(dice_source=engine._dice_source)
            answer = resolve_yes_no(question.odds, roll).answer
        else:
            if engine._reference is None:
                raise TurnRejected("Load the pinned data before drawing this core table")
            if state.alpha:
                try:
                    rows = engine._reference.percentile_table(question.table_id)
                    roll = roll_percentile(dice_source=engine._dice_source)
                    answer = next(row["text"] for row in rows if row["min"] <= roll.value <= row["max"])
                except (KeyError, TypeError, ValueError):
                    raise TurnRejected("This draw requires an unsupported oracle table or result") from None
            else:
                result = roll_core_oracle(engine._reference, question.table_id, dice_source=engine._dice_source)
                roll, answer = result.roll, result.row["text"]
        world = world.model_copy(update={"oracle": oracle.model_copy(update={"roll": roll, "answer": answer})})
    else:
        if oracle.roll is None:
            raise TurnRejected("Draw the oracle before interpreting it")
        if (question.odds is None) != (operation.interpretation is not None):
            raise TurnRejected("Only open core prompts require a factual interpretation")
        value = operation.interpretation if question.odds is None else oracle.answer == "yes"
        target = world.get(question.target_id)
        if target.value(question.property_key) is not None:
            raise TurnRejected("An established fact cannot be changed by an oracle")
        world = property_change(world, target, question.property_key, value, operation.action_id).model_copy(update={
            "oracle": None, "resolved_questions": (*world.resolved_questions, question.question_id),
        })
    return _world_view(state.model_copy(update={"world": world}), operation.action_id)


def _start_world_move(
    state: CampaignState, action_id: str, proposal: WorldMove, engine: GameplayController,
) -> tuple[CampaignState, TurnView]:
    world, stat = authorize_move(state.world, proposal)
    base = state.character.conditions.supply if stat == "supply" else getattr(state.character, stat)
    state, roll = ordinary_roll(state.model_copy(update={"world": world}), base, engine._dice_source, preparation=proposal)
    move = WorldResolution(proposal=proposal, base=base)
    if roll.tech_add and roll.outcome == "weak_hit":
        return _pending_view(state, Investigation(
            action_id=action_id, move_id=proposal.move_id, stage="awaiting_tech", roll=roll, world_move=move,
            tech=TechResolution(initial=roll, initial_revision=state.revision),
        ))
    if roll.burn_preview:
        return _pending_view(state, Investigation(
            action_id=action_id, move_id=proposal.move_id, stage="awaiting_burn", roll=roll, world_move=move,
        ))
    return _advance_world_roll(state, _finalized_investigation(
        action_id, roll, None, proposal.move_id, None, world_move=move,
    ))


def _world_reward(
    state: CampaignState, pending: Investigation, *, momentum: int = 0, earn_add: bool = False,
) -> tuple[CampaignState, Investigation]:
    state, _ = _grant(state, pending, momentum=momentum, earn_add=earn_add)
    return state, pending.model_copy(update={"world_reward": state.character.momentum})


def _world_choice(
    state: CampaignState, pending: Investigation, choices: tuple[str, ...],
) -> tuple[CampaignState, TurnView]:
    return _pending_view(state, pending.model_copy(update={
        "stage": "awaiting_adventure", "world_move": pending.world_move.model_copy(update={"choices": choices}),
    }))


def _advance_world_roll(state: CampaignState, pending: Investigation) -> tuple[CampaignState, TurnView]:
    if pending.move_id != CHECK_GEAR:
        return _pending_view(state, pending)
    outcome = pending.final.outcome
    world = gear_result(state.world, pending.world_move.proposal.target_id,
                        hit=outcome != "miss", source=pending.action_id)
    state = state.model_copy(update={"world": world})
    if outcome == "miss":
        return _pending_view(state, pending)
    if outcome == "strong_hit":
        return _complete(*_world_reward(state, pending, momentum=1))
    return _world_choice(state, pending, ("sacrifice_resources", "lose_momentum"))


def _world_scope(world, move: WorldResolution) -> set[str]:
    proposal = move.proposal
    scope = {proposal.target_id, *(ground.entity_id for ground in proposal.grounds)}
    if proposal.means_id:
        scope.add(proposal.means_id)
    target = world.get(proposal.target_id)
    if target and target.linked_to and not world.get(target.linked_to).hidden:
        scope.add(target.linked_to)
    return scope


def _resolve_world_move(
    state: CampaignState, pending: Investigation, operation: ResolveWorldMove, engine: GameplayController,
) -> tuple[CampaignState, TurnView]:
    move = pending.world_move
    if move is None or pending.stage != "awaiting_consequence" or operation.target_id != move.proposal.target_id:
        raise TurnRejected("Consequence must address the recorded world move and target")
    outcome = pending.final.outcome
    miss = outcome == "miss"
    expected = "setback" if miss else {
        SECURE_ADVANTAGE: "prepare", COMPEL: "agree" if outcome == "strong_hit" else "counteroffer",
        GATHER_INFORMATION: "discover", FACE_DANGER: "stabilize",
    }[pending.move_id]
    contextual = operation.effect == "contextual"
    if (not contextual and (operation.effect != expected or operation.plan or operation.deal)
        or (contextual and (move.proposal.method is None or pending.move_id == CHECK_GEAR))):
        raise TurnRejected("Proposed effect does not match the stored outcome")
    if contextual:
        wants_deal = pending.move_id == COMPEL and outcome == "weak_hit"
        if (wants_deal != (operation.deal is not None)
            or wants_deal == (operation.plan is not None)):
            raise TurnRejected("The context requires exactly its authorized plan or counteroffer")
    cost = operation.cost
    required_cost = outcome == "weak_hit" and pending.move_id == FACE_DANGER
    if (required_cost and (cost is None or cost.amount != 1)
        or (cost and (cost.amount > 3 or not (miss or required_cost or (
            outcome == "weak_hit" and pending.move_id == GATHER_INFORMATION
        )) or (cost.progress_track_id and state.payment_track(cost.progress_track_id) is None)))):
        raise TurnRejected("Cost is not authorized by this outcome")
    world = state.world
    if contextual:
        scope = _world_scope(world, move)
        if operation.plan:
            if not miss:
                permitted = {
                    SECURE_ADVANTAGE: {"attach", "change_property"},
                    FACE_DANGER: {"change_property", "transfer", "attach"},
                    COMPEL: {"transfer", "change_property", "commit_access"},
                    GATHER_INFORMATION: {"reveal"},
                }[pending.move_id]
                if not all(step.kind in permitted for step in operation.plan.steps):
                    raise TurnRejected("That effect is not supported by the accepted move")
            world = apply_plan(world, operation.plan, pending.action_id, scope=scope,
                               outcome="miss" if miss else "hit", allow_commitment=pending.move_id == COMPEL)
            if not miss:
                world = evidence(world, move.proposal.target_id)
        else:
            deal = operation.deal
            if deal.demand is None or deal.benefit is None:
                raise TurnRejected("A contextual counteroffer needs a feasible demand and benefit")
            candidate = apply_plan(world, deal.demand, pending.action_id, scope=scope)
            apply_plan(candidate, deal.benefit, pending.action_id, scope=scope, outcome="hit", allow_commitment=True)
    elif pending.move_id != CHECK_GEAR:
        world = outcome_effect(world, move.proposal, operation.effect, pending.action_id)
    complication = None
    if pending.move_id == CHECK_GEAR:
        complication = "Searching the pouch delays you and confirms the equipment is absent."
    elif expected == "discover" and outcome == "weak_hit" and not cost:
        complication = "You locate the record, but the incomplete index leaves its wider context uncertain."
    move = move.model_copy(update={"consequence": complication})
    state = state.model_copy(update={"world": world})
    pending = pending.model_copy(update={"world_move": move})
    if not miss and pending.move_id == SECURE_ADVANTAGE:
        if outcome == "strong_hit":
            return _complete(*_world_reward(state, pending, momentum=2, earn_add=True))
        return _world_choice(state, pending, ("momentum", "next_roll_add"))
    if not miss and pending.move_id == COMPEL:
        state, pending = _world_reward(state, pending, momentum=1)
        if outcome == "weak_hit":
            move = move.model_copy(update={
                "counteroffer": operation.deal.terms if operation.deal else "Acknowledge the station crew before access is granted.",
                "deal": operation.deal,
            })
            return _world_choice(state, pending.model_copy(update={"world_move": move}), ("accept", "decline"))
    if cost is None:
        return _complete(state, pending)
    source = pending.required_fate_move or pending.move_id
    if cost.move_id in {ENDURE_HARM, ENDURE_STRESS}:
        return _begin_suffer(state, pending, cost, source, engine)
    return _start_cost(state, pending, cost, (), engine,
                       step_id=f"{pending.action_id}/cost", source_id=source)


def _choose_world(
    state: CampaignState, pending: Investigation, operation: ChooseAdventure, engine: GameplayController,
) -> tuple[CampaignState, TurnView]:
    move = pending.world_move
    choice = operation.choice
    if pending.stage != "awaiting_adventure" or choice not in move.choices:
        raise TurnRejected("Choose an offered world move option")
    pending = pending.model_copy(update={"stage": "awaiting_consequence", "world_move": move.model_copy(
        update={"choices": (), "selected": choice},
    )})
    if pending.move_id == SECURE_ADVANTAGE:
        return _complete(*_world_reward(state, pending, momentum=2 if choice == "momentum" else 0,
                                        earn_add=choice == "next_roll_add"))
    if pending.move_id == COMPEL:
        if choice == "accept":
            if move.deal:
                scope = _world_scope(state.world, move)
                world = apply_plan(state.world, move.deal.demand, pending.action_id, scope=scope)
                world = apply_plan(world, move.deal.benefit, pending.action_id, scope=scope, outcome="hit", allow_commitment=True)
                world = evidence(world, move.proposal.target_id)
            else:
                world = property_change(state.world, state.world.get(move.proposal.target_id),
                                        "crew_acknowledged", True, pending.action_id)
                world = outcome_effect(world, move.proposal, "agree", pending.action_id)
            state = state.model_copy(update={"world": world})
        return _complete(state, pending)
    cost = SufferCost(move_id=LOSE_MOMENTUM if choice == "lose_momentum" else SACRIFICE_RESOURCES,
                      amount=2 if choice == "lose_momentum" else 1)
    if choice == "lose_momentum":
        pending = pending.model_copy(update={"world_move": pending.world_move.model_copy(
            update={"consequence": "Freeing the item from its packing takes extra time."},
        )})
    return _start_cost(state, pending, cost, (), engine,
                       step_id=f"{pending.action_id}/cost", source_id=CHECK_GEAR)


def _start_adventure(
    state: CampaignState, action_id: str, proposal: AdventureProposal, engine: GameplayController,
) -> tuple[CampaignState, TurnView]:
    site = state.adventure_site
    if isinstance(proposal, SecureAdvantage):
        target, move = proposal.target_fact_id, SECURE_ADVANTAGE
        if target not in _PREPARATIONS:
            raise TurnRejected("Preparation requires a supported proactive opportunity")
    else:
        target, move = _ADVENTURE_TARGETS[proposal.kind]
    if site is None or proposal.target_fact_id != target or target not in state.known_fact_ids:
        raise TurnRejected("The adventure move requires its known fixture target")
    supply = None
    preparation = proposal if isinstance(proposal, SecureAdvantage) else None
    if preparation and preparation.electronic_method is not None and not preparation.is_tech_context:
        raise TurnRejected("Unsupported electronic context for this opportunity")
    if proposal.required_modifier is not None and not (
        preparation and preparation.is_tech_context and state.character.has_tech
        and proposal.required_modifier == TECH_START
    ):
        raise TurnRejected("Unsupported applicable roll modification")
    if isinstance(proposal, SecureAdvantage):
        if getattr(site, _PREPARATIONS[target][0]) != "untried":
            raise TurnRejected("The preparation opportunity has already resolved")
        base = getattr(state.character, proposal.approach)
    elif isinstance(proposal, Compel):
        if (site.keeper != "unasked" or proposal.request_id != "staff_entrance"
            or proposal.leverage_fact_id != "crew_credit" or "crew_credit" not in state.known_fact_ids):
            raise TurnRejected("Compel requires an uncertain request and credible leverage with the keeper")
        if (proposal.approach == "barter" and site.item != "owned") or proposal.approach == "incite":
            raise TurnRejected("The keeper has no reason to accept that approach in this situation")
        base = getattr(state.character, proposal.stat)
    else:
        if proposal.item_id != GEAR_ITEM or site.item != "unknown":
            raise TurnRejected("Check Your Gear requires a plausible item of uncertain ownership")
        if proposal.progress_track_id is not None and state.payment_track(proposal.progress_track_id) is None:
            raise TurnRejected("Gear cost route requires a relevant progress track")
        supply = base = state.character.conditions.supply

    adventure = Adventure(proposal=proposal, roll_time_supply=supply)
    state, roll = ordinary_roll(state, base, engine._dice_source, preparation=preparation)
    if roll.tech_add is not None and roll.outcome == "weak_hit":
        return _pending_view(state, Investigation(
            action_id=action_id, move_id=move, stage="awaiting_tech", roll=roll, adventure=adventure,
            tech=TechResolution(initial=roll, initial_revision=state.revision),
        ))
    if roll.burn_preview:
        return _pending_view(state, Investigation(
            action_id=action_id, move_id=move, stage="awaiting_burn", roll=roll, adventure=adventure,
        ))
    return _advance_adventure(state, _finalized_investigation(
        action_id, roll, None, move, None, adventure=adventure,
    ))


def _grant(
    state: CampaignState, pending: Investigation, *, momentum: int, earn_add: bool,
) -> tuple[CampaignState, NextRollAdd | None]:
    source = NextRollAdd(pending.action_id, state.revision) if earn_add else None
    character = state.character.model_copy(update={"momentum": state.character.momentum.gain(momentum).momentum})
    return state.model_copy(update={"character": character, "next_roll_add": source or state.next_roll_add}), source


def _adventure_effect(
    state: CampaignState, pending: Investigation, *, momentum: int = 0, earn_add: bool = False,
    **changes: object,
) -> tuple[CampaignState, Investigation]:
    state, source = _grant(state, pending, momentum=momentum, earn_add=earn_add)
    adventure = pending.adventure.model_copy(update={
        **changes, "momentum": state.character.momentum, "earned_add": source,
    })
    return state, pending.model_copy(update={"adventure": adventure})


def _advance_adventure(
    state: CampaignState, pending: Investigation,
) -> tuple[CampaignState, TurnView]:
    site = state.adventure_site
    outcome = pending.final.outcome
    hit = outcome != "miss"
    strong = outcome == "strong_hit"
    proposal = pending.adventure.proposal
    if isinstance(proposal, SecureAdvantage):
        field, _, effect = _PREPARATIONS[proposal.target_fact_id]
        site = site.model_copy(update={field: "secured" if hit else "failed"})
        state = state.model_copy(update={"adventure_site": site})
        if not hit:
            return _pending_view(state, pending)
        state, pending = _adventure_effect(
            state, pending, momentum=2 if strong else 0, earn_add=strong,
            effect=effect,
            choices=() if strong else ("momentum", "next_roll_add"),
        )
    elif isinstance(proposal, Compel):
        if not hit:
            state = state.model_copy(update={"adventure_site": site.model_copy(update={"keeper": "refused"})})
            return _pending_view(state, pending)
        offer = None if strong else _BARTER_OFFER if proposal.approach == "barter" else _COUNTEROFFERS[proposal.stat]
        if strong:
            if proposal.approach == "barter":
                site = site.model_copy(update={"item": "with_keeper"})
            state = state.model_copy(update={"adventure_site": site.model_copy(update={"keeper": "authorized"})})
        state, pending = _adventure_effect(
            state, pending, momentum=1, effect=_KEEPER_BENEFIT if strong else None,
            counteroffer=offer, choices=() if strong else ("accept", "decline"),
        )
    else:
        site = site.model_copy(update={"item": "owned" if hit else "absent"})
        state = state.model_copy(update={"adventure_site": site})
        if not hit:
            return _pending_view(state, pending)
        state, pending = _adventure_effect(
            state, pending, momentum=1 if strong else 0, effect="You find the diagnostic cable in your pouch.",
            choices=() if strong else ("sacrifice_resources", "lose_momentum"),
        )
    if strong:
        return _complete(state, pending)
    return _pending_view(state, pending.model_copy(update={"stage": "awaiting_adventure"}))


def _choose_adventure(
    state: CampaignState, pending: Investigation, operation: ChooseAdventure, engine: GameplayController,
) -> tuple[CampaignState, TurnView]:
    adventure = pending.adventure
    choice = operation.choice
    if pending.stage != "awaiting_adventure" or adventure is None or choice not in adventure.choices:
        raise TurnRejected("Choose a recorded adventure option")
    adventure = adventure.model_copy(update={"choices": (), "selected": choice})
    pending = pending.model_copy(update={"adventure": adventure, "stage": "awaiting_consequence"})
    if pending.move_id == SECURE_ADVANTAGE:
        return _complete(*_adventure_effect(
            state, pending, momentum=2 if choice == "momentum" else 0, earn_add=choice == "next_roll_add",
        ))
    if pending.move_id == COMPEL:
        site = state.adventure_site
        offer = adventure.counteroffer
        if choice == "decline":
            site = site.model_copy(update={"keeper": "declined"})
            effect = "You decline the keeper's condition. The entrance remains closed."
        elif offer.condition == "inspect_conduit":
            site = site.model_copy(update={"keeper": "condition_pending"})
            state = state.model_copy(update={"adventure_site": site})
            return _pending_view(state, pending.model_copy(update={
                "stage": "unsupported", "unsupported_reason": offer.terms,
            }))
        else:
            update = {"keeper": "authorized"}
            if offer.condition == "transfer_cable":
                if site.item != "owned":
                    raise TurnRejected("The agreed item is not available for transfer")
                update["item"] = "with_keeper"
            site = site.model_copy(update=update)
            effect = (f"You hand over the diagnostic cable. {offer.benefit}" if offer.condition == "transfer_cable"
                      else f"You add the crew's names to the retrieval record. {offer.benefit}")
        state = state.model_copy(update={"adventure_site": site})
        return _complete(state, pending.model_copy(update={"adventure": adventure.model_copy(update={"effect": effect})}))

    proposal = adventure.proposal
    move = LOSE_MOMENTUM if choice == "lose_momentum" else SACRIFICE_RESOURCES
    if move == LOSE_MOMENTUM:
        adventure = adventure.model_copy(update={
            "effect": "The cable is tangled in the pouch straps. Freeing it delays you.",
        })
        pending = pending.model_copy(update={"adventure": adventure})
    cost = SufferCost(
        move_id=move, amount=2 if move == LOSE_MOMENTUM else 1,
        progress_track_id=proposal.progress_track_id if move == LOSE_MOMENTUM else None,
    )
    return _start_cost(
        state, pending, cost, (), engine, step_id=f"{pending.action_id}/cost", source_id=CHECK_GEAR,
    )


def _advance_recovery(
    state: CampaignState, pending: Investigation,
) -> tuple[CampaignState, TurnView]:
    recovery = pending.recovery
    site = state.recovery_site
    target = recovery.proposal.target_fact_id
    state = state.model_copy(update={"recovery_site": site.model_copy(update={
        "spent_opportunities": (*site.spent_opportunities, target),
    })})
    outcome = pending.final.outcome
    if outcome == "miss":
        return _pending_view(state, pending)

    if pending.move_id == RESUPPLY:
        choices = ("readiness", "item") if recovery.proposal.needed_item_id else ("readiness",)
        return _offer_recovery(state, pending, choices)

    state, pending = _award_recovery(state, pending)
    if outcome == "strong_hit":
        return _complete(state, pending)
    if pending.move_id == HEAL:
        return _offer_recovery(state, pending, ("lose_momentum", "sacrifice_resources"))
    return _pending_view(state, pending)


def _offer_recovery(
    state: CampaignState, pending: Investigation, choices: tuple[str, ...],
) -> tuple[CampaignState, TurnView]:
    return _pending_view(state, pending.model_copy(update={
        "stage": "awaiting_recovery",
        "recovery": pending.recovery.model_copy(update={"legal_choices": choices}),
    }))


def _choose_recovery(
    state: CampaignState, pending: Investigation, operation: ChooseRecovery, engine: GameplayController,
) -> tuple[CampaignState, TurnView]:
    recovery = pending.recovery
    if (pending.stage != "awaiting_recovery" or recovery is None
        or operation.choice not in recovery.legal_choices):
        raise TurnRejected("Choose a recorded recovery option")
    recovery = recovery.model_copy(update={"selected": operation.choice, "legal_choices": ()})
    pending = pending.model_copy(update={"recovery": recovery, "stage": "awaiting_consequence"})
    if pending.move_id == RESUPPLY:
        if pending.final.outcome == "weak_hit":
            return _pending_view(state, pending)
        return _complete(state, pending)

    move = LOSE_MOMENTUM if operation.choice == "lose_momentum" else SACRIFICE_RESOURCES
    cost = SufferCost(
        move_id=move, amount=2,
        progress_track_id=recovery.proposal.progress_track_id if move == LOSE_MOMENTUM else None,
    )
    return _start_cost(
        state, pending, cost, (), engine, step_id=f"{pending.action_id}/cost", source_id=HEAL,
    )


def _award_recovery(
    state: CampaignState, pending: Investigation,
) -> tuple[CampaignState, Investigation]:
    recovery = pending.recovery
    if recovery.benefit is not None:
        raise TurnRejected("Recovery benefit is already committed")
    character = state.character
    conditions, momentum = character.conditions, character.momentum
    if recovery.selected == "item":
        site = state.recovery_site
        if not site.item_available or recovery.proposal.needed_item_id != RECOVERY_ITEM or RECOVERY_ITEM in site.owned_items:
            raise TurnRejected("The specific item is unavailable")
        state = state.model_copy(update={"recovery_site": site.model_copy(update={
            "item_available": False, "owned_items": (*site.owned_items, RECOVERY_ITEM),
        })})
        updated = momentum.gain(1)
        momentum = updated.momentum
        effect = RecoveryEffect(item_id=RECOVERY_ITEM, momentum_gained=updated.actual_change)
    else:
        if pending.move_id == RESUPPLY and recovery.selected != "readiness":
            raise TurnRejected("Resupply benefit requires the player's recorded choice")
        meter, impact, full = {
            HEAL: (Meter.HEALTH, Impact.WOUNDED, 3),
            HEARTEN: (Meter.SPIRIT, Impact.SHAKEN, 2),
            RESUPPLY: (Meter.SUPPLY, Impact.UNPREPARED, 2),
        }[pending.move_id]
        cleared = impact if conditions.has_impact(impact) else None
        if cleared:
            conditions = conditions.clear(cleared, authorized=True)
            momentum = momentum.with_applicable_impacts(len(conditions.impacts))
        gain = conditions.gain(meter, full - int(cleared is not None))
        conditions = gain.state
        effect = RecoveryEffect(meter=meter, gained=gain.actual_change, cleared=cleared)

    character = character.model_copy(update={"conditions": conditions, "momentum": momentum})
    return state.model_copy(update={"character": character}), pending.model_copy(update={
        "recovery": recovery.model_copy(update={"benefit": effect, "momentum": momentum}),
    })
