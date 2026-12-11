"""Resolve the scripted research and access moves and publish committed views."""

from collections.abc import Callable

from pydantic import TypeAdapter

from .campaign_store import CampaignStore
from .rules.action_roll import _roll_die, roll_action
from .rules.conditions import Impact
from .rules.reference import ReferenceRepository
from .rules.suffer_table import ENDURE_HARM, ENDURE_STRESS, draw_suffer_table
from .rules.momentum import MomentumRoll, evaluate_momentum, finalize_momentum_roll
from .turn import (
    FACE_DANGER,
    GATHER_INFORMATION,
    LOSE_MOMENTUM,
    SACRIFICE_RESOURCES,
    CampaignState,
    Character,
    ChooseBurn,
    ChooseSuffer,
    ContinueCost,
    CostOption,
    CostStep,
    FaceDanger,
    Investigation,
    Observe,
    ResolveConsequence,
    StartAction,
    SufferCost,
    SufferResolution,
    TurnOperation,
    TurnView,
    VisibleFact,
    obligation_for,
)

_OPERATION = TypeAdapter(TurnOperation)


class TurnRejected(ValueError):
    """The proposed operation is outside the current legal fixture path."""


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
        state = state.model_copy(update={"revision": state.revision + 1})
        if isinstance(operation, StartAction):
            return self._start(state, operation)

        pending = state.pending
        if pending is None or pending.action_id != operation.action_id:
            raise TurnRejected("No pending checkpoint for this action")
        if isinstance(operation, ChooseBurn):
            if pending.stage != "awaiting_burn":
                raise TurnRejected("This action has no outstanding burn choice")
            return _finalize(state, pending, burn_choice=operation.burn)
        if isinstance(operation, ContinueCost):
            return _continue_cost(state, pending, operation, self)
        if isinstance(operation, ChooseSuffer):
            return _choose_suffer(state, pending, operation, self)
        return _resolve_consequence(state, pending, operation, self)

    def _start(self, state: CampaignState, operation: StartAction) -> tuple[CampaignState, TurnView]:
        if state.pending is not None:
            raise TurnRejected("Resolve the pending action before starting another")
        proposal = operation.proposal
        facts = {fact.fact_id: fact for fact in state.facts}
        known = set(state.known_fact_ids)
        if isinstance(proposal, Observe):
            ids = set(proposal.fact_ids)
            if not ids or len(ids) != len(proposal.fact_ids) or not ids <= known:
                raise TurnRejected("Observation requires distinct known fixture facts")
            return state, _view(state, operation.action_id, fact_ids=proposal.fact_ids)

        if proposal.required_modifier is not None:
            raise TurnRejected("Unsupported applicable roll modification")
        if isinstance(proposal, FaceDanger):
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
        roll = evaluate_momentum(
            roll_action(base_value=getattr(character, stat), adds=0, dice_source=self._dice_source),
            character.momentum,
        )
        move_id = FACE_DANGER if approach else GATHER_INFORMATION
        if roll.burn_preview is None:
            investigation = _finalized_investigation(operation.action_id, roll, None, move_id, approach)
        else:
            investigation = Investigation(
                action_id=operation.action_id, stage="awaiting_burn", roll=roll,
                move_id=move_id, approach=approach,
            )
        return _pending_view(state, investigation)


def _view(
    state: CampaignState,
    action_id: str,
    *,
    investigation: Investigation | None = None,
    fact_ids: tuple[str, ...] = (),
) -> TurnView:
    visible = {
        fact.fact_id: fact.text for fact in state.facts if fact.fact_id in state.known_fact_ids
    }
    return TurnView(
        revision=state.revision, action_id=action_id,
        stage=investigation.stage if investigation else "observed",
        momentum=state.character.momentum.current, research_access=state.research_access,
        investigation=investigation, hatch_access=state.hatch_access,
        supply=state.character.conditions.supply, active_track=state.active_track,
        health=state.character.conditions.health, spirit=state.character.conditions.spirit,
        impacts=tuple(sorted(mark.impact for mark in state.character.conditions.impacts)),
        facts=tuple(VisibleFact(fact_id=fact_id, text=visible[fact_id]) for fact_id in fact_ids),
    )


def _pending_view(
    state: CampaignState, investigation: Investigation, fact_ids: tuple[str, ...] = ()
) -> tuple[CampaignState, TurnView]:
    state = state.model_copy(update={"pending": investigation})
    return state, _view(state, investigation.action_id, investigation=investigation, fact_ids=fact_ids)


def _finalized_investigation(
    action_id: str, roll: MomentumRoll, burn_choice: bool | None,
    move_id: str, approach: FaceDanger | None,
) -> Investigation:
    final = finalize_momentum_roll(roll, burn=burn_choice is True)
    return Investigation(
        action_id=action_id, stage="awaiting_consequence", roll=roll,
        burn_choice=burn_choice, final=final, obligation=obligation_for(final, move_id),
        move_id=move_id, approach=approach,
    )


def _finalize(
    state: CampaignState, pending: Investigation, *, burn_choice: bool
) -> tuple[CampaignState, TurnView]:
    investigation = _finalized_investigation(
        pending.action_id, pending.roll, burn_choice, pending.move_id, pending.approach
    )
    character = state.character.model_copy(update={"momentum": investigation.final.momentum})
    return _pending_view(state.model_copy(update={"character": character}), investigation)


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
        "clue": ({"clue"}, {"none"}),
        "clue_and_complication": ({"clue", "complication"}, {"none", "suffer"}),
        "threat_and_price": ({"threat"}, {"narrative", "suffer"}),
        "access": ({"access"}, {"none"}),
        "access_and_suffer": ({"access"}, {"suffer"}),
        "access_setback_and_price": ({"access_setback"}, {"narrative", "suffer"}),
    }[pending.obligation]
    if len(ids) != len(required_roles) or {facts[fact_id].role for fact_id in ids} != required_roles:
        raise TurnRejected("Proposed facts do not satisfy the pending outcome")
    if operation.price not in allowed_prices:
        raise TurnRejected("Proposed price does not satisfy the pending outcome")
    if operation.obligation is not None and operation.obligation != pending.obligation:
        raise TurnRejected("Proposed obligation does not match the stored outcome")

    cost = operation.cost
    if pending.approach:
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
        state.active_track is None or cost.progress_track_id != state.active_track.track_id
    ):
        raise TurnRejected("Proposed track is not the relevant fixture track")

    state = state.model_copy(update={
        "known_fact_ids": (*state.known_fact_ids, *operation.fact_ids),
        "research_access": "sealed_section" if pending.obligation == "threat_and_price" else state.research_access,
        "hatch_access": {"open_access": "open", "obstruct_access": "obstructed"}.get(
            operation.effect, state.hatch_access
        ),
    })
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
    reward = {
        "clue": 2, "clue_and_complication": 1, "access": 1,
        "access_and_suffer": 0, "threat_and_price": 0, "access_setback_and_price": 0,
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
        track = state.active_track
        if (track and cost.progress_track_id == track.track_id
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
        track = state.active_track
        if (track is None or track.track_id != option.target_id
            or track.track.ticks < track.track.ticks_per_mark):
            raise TurnRejected("The selected track cannot pay one full rank unit")
        payment = track.track.clear()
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
    base = max(character.conditions.value(child.meter), getattr(character, child.stat))
    roll = evaluate_momentum(
        roll_action(base_value=base, dice_source=engine._dice_source), character.momentum
    )
    pending = pending.model_copy(update={"suffer": child.model_copy(update={"roll": roll})})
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
    return _pending_view(state, pending.model_copy(update={
        "stage": "unsupported", "unsupported_reason": table.instruction,
        "suffer": child.model_copy(update={"stage": "blocked"}),
    }))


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
