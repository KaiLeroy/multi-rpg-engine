"""Resolve the scripted Gather Information slice and publish committed views."""

from collections.abc import Callable

from pydantic import TypeAdapter

from .campaign_store import CampaignStore
from .rules.action_roll import _roll_die, roll_action
from .rules.momentum import MomentumRoll, evaluate_momentum, finalize_momentum_roll
from .turn import (
    GATHER_INFORMATION,
    CampaignState,
    ChooseBurn,
    Investigation,
    Observe,
    ResolveConsequence,
    StartAction,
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

        if proposal.move_id != GATHER_INFORMATION:
            raise TurnRejected("Unsupported move")
        if proposal.required_modifier is not None:
            raise TurnRejected("Unsupported applicable roll modification")
        target = facts.get(proposal.target_fact_id)
        if target is None or target.fact_id not in known or target.role != "scene":
            raise TurnRejected("Investigation requires the known fixture target")
        if any(fact.role != "scene" and fact.fact_id in known for fact in state.facts):
            raise TurnRejected("The scripted investigation has already resolved at this site")

        character = state.character
        roll = evaluate_momentum(
            roll_action(base_value=character.wits, adds=0, dice_source=self._dice_source),
            character.momentum,
        )
        if roll.burn_preview is None:
            investigation = _finalized_investigation(operation.action_id, roll, None)
            return _pending_view(state, investigation)

        investigation = Investigation(action_id=operation.action_id, stage="awaiting_burn", roll=roll)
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
        investigation=investigation,
        facts=tuple(VisibleFact(fact_id=fact_id, text=visible[fact_id]) for fact_id in fact_ids),
    )


def _pending_view(state: CampaignState, investigation: Investigation) -> tuple[CampaignState, TurnView]:
    state = state.model_copy(update={"pending": investigation})
    return state, _view(state, investigation.action_id, investigation=investigation)


def _finalized_investigation(action_id: str, roll: MomentumRoll, burn_choice: bool | None) -> Investigation:
    final = finalize_momentum_roll(roll, burn=burn_choice is True)
    return Investigation(
        action_id=action_id, stage="awaiting_consequence", roll=roll,
        burn_choice=burn_choice, final=final, obligation=obligation_for(final),
    )


def _finalize(
    state: CampaignState, pending: Investigation, *, burn_choice: bool
) -> tuple[CampaignState, TurnView]:
    investigation = _finalized_investigation(pending.action_id, pending.roll, burn_choice)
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

    # The fixture fixes which roles satisfy each obligation. A future adjudicator
    # will assess contextual adequacy separately from these mechanical checks.
    required_roles, reward, price = {
        "clue": ({"clue"}, 2, "none"),
        "clue_and_complication": ({"clue", "complication"}, 1, "none"),
        "threat_and_price": ({"threat"}, 0, "narrative"),
    }[pending.obligation]
    if len(ids) != len(required_roles) or {facts[fact_id].role for fact_id in ids} != required_roles:
        raise TurnRejected("Proposed facts do not satisfy the pending outcome")
    if operation.price == "suffer" and pending.obligation != "clue":
        unsupported = pending.model_copy(update={
            "stage": "unsupported", "required_suffer_move": operation.required_suffer_move,
        })
        return _pending_view(state, unsupported)
    if operation.price != price:
        raise TurnRejected("Proposed price does not satisfy the pending outcome")

    character = state.character.model_copy(update={
        "momentum": state.character.momentum.gain(reward).momentum,
    })
    state = state.model_copy(update={
        "character": character,
        "known_fact_ids": (*state.known_fact_ids, *operation.fact_ids),
        "research_access": "sealed_section" if price == "narrative" else state.research_access,
        "pending": None,
    })
    completed = pending.model_copy(update={"stage": "completed", "obligation": None})
    return state, _view(state, pending.action_id, investigation=completed, fact_ids=operation.fact_ids)
