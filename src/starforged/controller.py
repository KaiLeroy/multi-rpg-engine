"""Resolve the scripted research and access moves and publish committed views."""

from collections.abc import Callable

from pydantic import TypeAdapter

from .campaign_store import CampaignStore
from .rules.action_roll import _roll_die, roll_action
from .rules.conditions import Impact
from .rules.momentum import MomentumRoll, evaluate_momentum, finalize_momentum_roll
from .turn import (
    FACE_DANGER,
    GATHER_INFORMATION,
    LOSE_MOMENTUM,
    SACRIFICE_RESOURCES,
    CampaignState,
    Character,
    ChooseBurn,
    ContinueCost,
    CostOption,
    CostStep,
    FaceDanger,
    Investigation,
    Observe,
    ResolveConsequence,
    StartAction,
    SufferCost,
    TurnOperation,
    TurnView,
    VisibleFact,
    obligation_for,
)

_OPERATION = TypeAdapter(TurnOperation)


class TurnRejected(ValueError):
    """The proposed operation is outside the current legal fixture path."""


class GameplayController:
    def __init__(self, store: CampaignStore, *, dice_source: Callable[[int], int] = _roll_die):
        self._store = store
        self._dice_source = dice_source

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
            return _continue_cost(state, pending, operation)
        return _resolve_consequence(state, pending, operation)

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
        facts=tuple(VisibleFact(fact_id=fact_id, text=visible[fact_id]) for fact_id in fact_ids),
    )


def _pending_view(state: CampaignState, investigation: Investigation) -> tuple[CampaignState, TurnView]:
    state = state.model_copy(update={"pending": investigation})
    return state, _view(state, investigation.action_id, investigation=investigation)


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
    state: CampaignState, pending: Investigation, operation: ResolveConsequence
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
    return _start_cost(state, pending, cost, operation.fact_ids)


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
    state: CampaignState, pending: Investigation, cost: SufferCost, fact_ids: tuple[str, ...]
) -> tuple[CampaignState, TurnView]:
    character, step, reason = _pay(
        state.character, step_id=f"{pending.action_id}/cost",
        source_id=pending.required_fate_move or pending.move_id,
        move_id=cost.move_id, amount=cost.amount,
    )
    state = state.model_copy(update={"character": character})
    pending = pending.model_copy(update={"costs": (step,), "cost_momentum": character.momentum})
    if not step.remainder:
        return _complete(state, pending, fact_ids)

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
    state = state.model_copy(update={"pending": pending})
    return state, _view(state, pending.action_id, investigation=pending, fact_ids=fact_ids)


def _continue_cost(
    state: CampaignState, pending: Investigation, operation: ContinueCost
) -> tuple[CampaignState, TurnView]:
    if pending.stage != "awaiting_cost":
        raise TurnRejected("This action is not awaiting a cost continuation")
    step = pending.costs[-1]
    if operation.step_id != step.step_id or operation.option not in pending.legal_cost_options:
        raise TurnRejected("Choose a recorded continuation for the outstanding cost")
    option = operation.option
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
        return _complete(state, pending.model_copy(update={"progress_payment": payment}))

    character, alternate, reason = _pay(
        state.character, step_id=f"{pending.action_id}/alternate", source_id=step.step_id,
        move_id=option.target_id, amount=step.remainder,
    )
    state = state.model_copy(update={"character": character})
    pending = pending.model_copy(update={
        "costs": (*pending.costs, alternate), "cost_momentum": character.momentum,
    })
    if not alternate.remainder:
        return _complete(state, pending)
    return _pending_view(state, pending.model_copy(update={
        "stage": "unsupported", "unsupported_reason": reason,
        "required_suffer_move": alternate.move_id if reason == "unsupported_suffer_move" else None,
    }))
