"""Typed state and operations for the bounded research fixture."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .rules.action_roll import resolve_action_roll
from .rules.conditions import Conditions
from .rules.momentum import (
    FinalizedMomentumRoll,
    Momentum,
    MomentumRoll,
    evaluate_momentum,
    finalize_momentum_roll,
)

GATHER_INFORMATION = "starforged/moves/adventure/gather_information"
PAY_THE_PRICE = "starforged/moves/fate/pay_the_price"

type Identifier = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_/-]+$")]
type Stat = Annotated[int, Field(ge=0, le=5)]
type Revision = Annotated[int, Field(ge=0)]
type Obligation = Literal["clue", "clue_and_complication", "threat_and_price"]
type Stage = Literal["awaiting_burn", "awaiting_consequence", "unsupported", "completed"]
type FactRole = Literal["scene", "clue", "complication", "threat"]


class TurnRecord(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", revalidate_instances="always")


class Character(TurnRecord):
    character_id: Identifier
    edge: Stat
    heart: Stat
    iron: Stat
    shadow: Stat
    wits: Stat
    conditions: Conditions
    momentum: Momentum

    @model_validator(mode="after")
    def check_momentum_limits(self) -> "Character":
        if self.momentum.applicable_impacts != len(self.conditions.impacts):
            raise ValueError("Momentum limits must match the character's personal impacts")
        return self


class Fact(TurnRecord):
    fact_id: Identifier
    role: FactRole
    text: Annotated[str, StringConstraints(min_length=1)]


class VisibleFact(TurnRecord):
    fact_id: Identifier
    text: str


class Observe(TurnRecord):
    kind: Literal["observe"] = "observe"
    fact_ids: tuple[Identifier, ...]


class Investigate(TurnRecord):
    kind: Literal["investigate"] = "investigate"
    move_id: Identifier
    target_fact_id: Identifier
    required_modifier: Identifier | None = None


class Operation(TurnRecord):
    operation_id: Identifier
    expected_revision: Revision
    action_id: Identifier


class StartAction(Operation):
    kind: Literal["start"] = "start"
    proposal: Annotated[Observe | Investigate, Field(discriminator="kind")]


class ChooseBurn(Operation):
    kind: Literal["burn"] = "burn"
    burn: bool


class ResolveConsequence(Operation):
    kind: Literal["consequence"] = "consequence"
    fact_ids: tuple[Identifier, ...]
    price: Literal["none", "narrative", "suffer"] = "none"
    required_suffer_move: Identifier | None = None

    @model_validator(mode="after")
    def check_suffer_move(self) -> "ResolveConsequence":
        move = self.required_suffer_move
        if self.price == "suffer":
            if not move or not move.startswith("starforged/moves/suffer/") or move.endswith("/"):
                raise ValueError("A suffer price must identify its required suffer move")
        elif move is not None:
            raise ValueError("Only a suffer price can identify a required suffer move")
        return self


type TurnOperation = Annotated[
    StartAction | ChooseBurn | ResolveConsequence, Field(discriminator="kind")
]


def obligation_for(result: FinalizedMomentumRoll) -> Obligation:
    if result.outcome == "strong_hit":
        return "clue"
    if result.outcome == "weak_hit":
        return "clue_and_complication"
    return "threat_and_price"


class Investigation(TurnRecord):
    action_id: Identifier
    move_id: Literal["starforged/moves/adventure/gather_information"] = GATHER_INFORMATION
    stage: Stage
    roll: MomentumRoll
    burn_choice: bool | None = None
    final: FinalizedMomentumRoll | None = None
    obligation: Obligation | None = None
    required_suffer_move: Identifier | None = None

    @model_validator(mode="after")
    def check_checkpoint(self) -> "Investigation":
        original = self.roll.original
        first, second = original.challenge_dice
        basic = resolve_action_roll(
            action_die=original.action_die,
            challenge_die_1=first,
            challenge_die_2=second,
            base_value=original.base_value,
            adds=original.adds,
        )
        if original.adds != 0 or self.roll != evaluate_momentum(basic, self.roll.momentum):
            raise ValueError("Stored roll does not match the original dice and inputs")
        if (self.stage == "unsupported") != (self.required_suffer_move is not None):
            raise ValueError("Unsupported checkpoint requires a deferred suffer move")
        eligible = self.roll.burn_preview is not None
        if self.stage == "awaiting_burn":
            if not eligible or any(item is not None for item in (self.burn_choice, self.final, self.obligation)):
                raise ValueError("Invalid pending burn checkpoint")
        else:
            if eligible != (self.burn_choice is not None):
                raise ValueError("Finalized rolls require an explicit choice exactly when offered")
            final = finalize_momentum_roll(self.roll, burn=self.burn_choice is True)
            if self.final != final:
                raise ValueError("Stored final outcome does not match the recorded choice")
            expected = None if self.stage == "completed" else obligation_for(final)
            if self.obligation != expected:
                raise ValueError("Invalid consequence obligation")
        return self

    @property
    def legal_burn_choices(self) -> tuple[bool, ...]:
        return (True, False) if self.stage == "awaiting_burn" else ()

    @property
    def required_fate_move(self) -> str | None:
        if self.obligation == "threat_and_price":
            return PAY_THE_PRICE
        return None


class CampaignState(TurnRecord):
    campaign_id: Identifier
    revision: Revision = 0
    character: Character
    facts: tuple[Fact, ...]
    known_fact_ids: tuple[Identifier, ...]
    research_access: Literal["terminal", "sealed_section"] = "terminal"
    pending: Investigation | None = None

    @model_validator(mode="after")
    def check_state(self) -> "CampaignState":
        fact_ids = {fact.fact_id for fact in self.facts}
        known = set(self.known_fact_ids)
        if len(fact_ids) != len(self.facts) or len(known) != len(self.known_fact_ids) or not known <= fact_ids:
            raise ValueError("Campaign fact and knowledge IDs must be unique and consistent")
        if self.pending is not None:
            if self.pending.stage == "completed":
                raise ValueError("A completed investigation cannot be pending")
            if self.pending.roll.original.base_value != self.character.wits:
                raise ValueError("Pending roll must use the character's wits")
            expected = self.pending.final.momentum if self.pending.final else self.pending.roll.momentum
            if self.character.momentum != expected:
                raise ValueError("Character momentum does not match its pending investigation")
        return self


class TurnView(TurnRecord):
    revision: Revision
    action_id: Identifier
    stage: Stage | Literal["observed"]
    momentum: int
    research_access: Literal["terminal", "sealed_section"]
    facts: tuple[VisibleFact, ...] = ()
    investigation: Investigation | None = None


class TurnEvent(TurnRecord):
    operation: TurnOperation
    previous_momentum: int
    view: TurnView


def research_fixture(campaign_id: str, character_id: str) -> CampaignState:
    """Test-only scene and character, independent of the final scenario canon."""
    return CampaignState(
        campaign_id=campaign_id,
        character=Character(
            character_id=character_id, edge=2, heart=2, iron=1, shadow=1, wits=3,
            conditions=Conditions(), momentum=Momentum(2),
        ),
        facts=(
            Fact(fact_id="terminal", role="scene", text="A powered research terminal stands at the lab entrance."),
            Fact(fact_id="archive_index", role="clue", text="The archive index identifies cabinet R4 as the point of access."),
            Fact(fact_id="purge_warning", role="complication", text="The archive is scheduled to purge before the next shift."),
            Fact(fact_id="sealed_transfer", role="threat", text="The terminal records a transfer of the required data to a sealed section. The terminal route can no longer recover it."),
        ),
        known_fact_ids=("terminal",),
    )
