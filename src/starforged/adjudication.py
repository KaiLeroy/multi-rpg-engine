"""Provider-neutral scripted gameplay boundary. The store never calls a provider."""

from typing import Protocol

from pydantic import TypeAdapter

from .campaign_store import CampaignStore, OperationConflict, StaleRevision
from .controller import GameplayController, TurnRejected
from .silent_station import generate_station, propose_station
from .turn import (
    COMPEL, FACE_DANGER, GATHER_INFORMATION, LOSE_MOMENTUM, SECURE_ADVANTAGE,
    ChooseAdventure, ChooseBurn, ChooseQuest, ChooseSuffer, ChooseTech, DrawWorldOracle,
    Identifier, InterpretWorldOracle, Investigation, ResolveWorldMove, Revision, StartAction,
    SufferCost, TurnView, WorldEffect,
)
from .world import Deal, WorldPlan, GenerateScene, GenerationContext, Text, WorldProposal, WorldRecord, WorldView
from .world_engine import generation_context, project


_PROPOSAL = TypeAdapter(WorldProposal)


class PlayerInput(WorldRecord):
    input_id: Identifier
    expected_revision: Revision
    text: Text


class AdjudicationRequest(WorldRecord):
    text: Text
    revision: Revision
    player_world: WorldView
    private_context: dict | None = None


class ContextualOutcome(WorldRecord):
    effect: WorldEffect
    cost: SufferCost | None = None
    plan: WorldPlan | None = None
    deal: Deal | None = None


class Adjudicator(Protocol):
    def generate(self, context: GenerationContext) -> GenerateScene: ...
    def propose(self, request: AdjudicationRequest) -> WorldProposal | None: ...
    def consequence(self, investigation: Investigation) -> ContextualOutcome: ...
    def interpret_core(self, player_world: WorldView) -> str: ...
    def narrate(self, committed: TurnView) -> str: ...


class ScriptedStation:
    def generate(self, context: GenerationContext) -> GenerateScene:
        return generate_station(context)

    def propose(self, request: AdjudicationRequest) -> WorldProposal | None:
        return propose_station(request.text, request.player_world)

    def consequence(self, investigation: Investigation) -> ContextualOutcome:
        outcome = investigation.final.outcome
        if outcome == "miss":
            return ContextualOutcome(effect="setback")
        move = investigation.move_id
        if move == FACE_DANGER:
            cost = SufferCost(move_id=LOSE_MOMENTUM, amount=1) if outcome == "weak_hit" else None
            return ContextualOutcome(effect="stabilize", cost=cost)
        return ContextualOutcome(effect={
            SECURE_ADVANTAGE: "prepare", GATHER_INFORMATION: "discover",
            COMPEL: "agree" if outcome == "strong_hit" else "counteroffer",
        }[move])

    def interpret_core(self, player_world: WorldView) -> str:
        # A bounded mock interpretation that preserves the raw prompt in the
        # earlier receipt. Live semantic assessment is a separate milestone.
        return f"The field note describes signs as {player_world.oracle.answer.lower()}."

    def narrate(self, committed: TurnView) -> str:
        if committed.ending:
            return committed.ending.context
        if committed.quest and committed.quest.context:
            return committed.quest.context
        if committed.investigation and committed.investigation.world_move:
            move = committed.investigation.world_move
            return move.consequence or move.counteroffer or f"The action is at {committed.stage}."
        return "The station record is updated."


class ScriptedSession:
    def __init__(self, store: CampaignStore, controller: GameplayController, adjudicator: Adjudicator):
        self.store, self.controller, self.adjudicator = store, controller, adjudicator

    def submit(self, user: PlayerInput) -> TurnView:
        user = PlayerInput.model_validate(user)
        receipt = self.store.receipt(user.input_id)
        if receipt is not None:
            if receipt.operation.player_text != user.text or receipt.operation.expected_revision != user.expected_revision:
                raise OperationConflict("Input ID conflicts with an existing request")
            return receipt.view
        state = self.store.load()
        if state.revision != user.expected_revision:
            raise StaleRevision("Text targets a stale campaign revision")
        if state.world is None:
            raise TurnRejected("This campaign uses the legacy fixture interface")

        last = self.controller.view()
        text = user.text.strip().casefold().rstrip(".!?")
        fields = {"operation_id": user.input_id, "action_id": user.input_id,
                  "expected_revision": user.expected_revision, "player_text": user.text}
        if state.pending or state.quest_pending or state.threshold_pending or state.world.oracle:
            fields["action_id"] = last.action_id
            return self.controller.submit(self._continue(last, text, fields))
        if text in {"look", "look around", "survey the room"} and state.world.location_id not in state.world.generated:
            proposal = GenerateScene.model_validate(self.adjudicator.generate(generation_context(state.world)))
        else:
            proposal = self.adjudicator.propose(AdjudicationRequest(
                text=user.text, revision=state.revision, player_world=project(state.world),
            ))
        if proposal is None:
            raise TurnRejected("The scripted adjudicator has no supported interpretation for that input")
        return self.controller.submit(StartAction(**fields, proposal=_PROPOSAL.validate_python(proposal)))

    def _continue(self, view: TurnView, text: str, fields: dict):
        if view.stage == "awaiting_tech" and text in {"keep", "press luck"}:
            return ChooseTech(**fields, choice="keep" if text == "keep" else "press_luck")
        if text in {"burn", "do not burn"}:
            return ChooseBurn(**fields, burn=text == "burn")
        move = view.investigation
        normalized = text.replace(" ", "_")
        if move and move.world_move and normalized in move.world_move.choices:
            return ChooseAdventure(**fields, choice=normalized)
        if move and move.suffer and normalized in move.suffer.legal_choices:
            return ChooseSuffer(**fields, child_id=move.suffer.child_id, choice=normalized)
        if view.quest and normalized in view.quest.choices:
            return ChooseQuest(**fields, choice=normalized)
        if text == "continue":
            if view.stage == "oracle_question":
                return DrawWorldOracle(**fields)
            if view.stage == "oracle_drawn":
                oracle = view.world.oracle
                interpretation = self.adjudicator.interpret_core(view.world) if oracle.question.table_id else None
                return InterpretWorldOracle(**fields, interpretation=interpretation)
            if move and move.world_move and move.stage == "awaiting_consequence":
                outcome = ContextualOutcome.model_validate(self.adjudicator.consequence(move))
                return ResolveWorldMove(**fields, target_id=move.world_move.proposal.target_id,
                                        effect=outcome.effect, cost=outcome.cost, plan=outcome.plan, deal=outcome.deal)
        raise TurnRejected("Resolve the current checkpoint using its recorded options")

    def narrate(self, input_id: str) -> str:
        receipt = self.store.receipt(input_id)
        if receipt is None:
            raise TurnRejected("There is no committed result to narrate")
        return self.adjudicator.narrate(receipt.view)
