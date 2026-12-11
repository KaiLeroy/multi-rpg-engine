"""Typed state and operations for the bounded research and access fixture."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .rules.action_roll import resolve_action_roll
from .rules.conditions import Conditions, Impact, Meter
from .rules.momentum import (
    FinalizedMomentumRoll,
    Momentum,
    MomentumRoll,
    evaluate_momentum,
    finalize_momentum_roll,
)
from .rules.progress import ProgressChange, ProgressTrack, Rank
from .rules.suffer_table import ENDURE_HARM, ENDURE_STRESS, SufferTableResult

FACE_DANGER = "starforged/moves/adventure/face_danger"
LOSE_MOMENTUM = "starforged/moves/suffer/lose_momentum"
SACRIFICE_RESOURCES = "starforged/moves/suffer/sacrifice_resources"
GATHER_INFORMATION = "starforged/moves/adventure/gather_information"
PAY_THE_PRICE = "starforged/moves/fate/pay_the_price"
_SUFFER_MOVES = frozenset(f"starforged/moves/suffer/{name}" for name in (
    "lose_momentum", "endure_harm", "endure_stress", "companion_takes_a_hit",
    "sacrifice_resources", "withstand_damage",
))

type Identifier = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_/-]+$")]
type Stat = Annotated[int, Field(ge=0, le=5)]
type Revision = Annotated[int, Field(ge=0)]
type Obligation = Literal[
    "clue", "clue_and_complication", "threat_and_price",
    "access", "access_and_suffer", "access_setback_and_price",
]
type Approach = Literal["edge", "heart", "iron", "shadow", "wits"]
type Amount = Annotated[int, Field(ge=1)]
type Stage = Literal["awaiting_burn", "awaiting_consequence", "awaiting_cost", "awaiting_suffer", "unsupported", "completed"]
type FactRole = Literal["scene", "clue", "complication", "threat", "access", "access_setback"]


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


class FaceDanger(TurnRecord):
    kind: Literal["face_danger"] = "face_danger"
    move_id: Literal["starforged/moves/adventure/face_danger"] = FACE_DANGER
    target_fact_id: Identifier
    approach: Approach
    effect: Literal["open_access"] = "open_access"
    risk_fact_id: Identifier
    precaution_fact_ids: tuple[Identifier, ...] = ()
    required_modifier: Identifier | None = None


def _suffer_id(value: str) -> bool:
    return value in _SUFFER_MOVES


class SufferCost(TurnRecord):
    move_id: Identifier
    amount: Amount
    alternate_move_id: Identifier | None = None
    progress_track_id: Identifier | None = None

    @model_validator(mode="after")
    def check_route(self) -> "SufferCost":
        if not _suffer_id(self.move_id):
            raise ValueError("A mechanical cost must identify a suffer move")
        if self.move_id not in {LOSE_MOMENTUM, ENDURE_HARM, ENDURE_STRESS} and (
            self.alternate_move_id is not None or self.progress_track_id is not None
        ):
            raise ValueError("This cost cannot accept Lose Momentum continuation proposals")
        if self.alternate_move_id is not None and (
            not _suffer_id(self.alternate_move_id)
            or self.alternate_move_id in {self.move_id, LOSE_MOMENTUM}
        ):
            raise ValueError("Alternate cost must use a different suffer move")
        return self


class CostStep(TurnRecord):
    step_id: Identifier
    source_id: Identifier
    move_id: Identifier
    requested: Amount
    applied: Annotated[int, Field(ge=0)]
    marked_unprepared: bool = False

    @model_validator(mode="after")
    def check_payment(self) -> "CostStep":
        if self.applied > self.requested:
            raise ValueError("Applied cost exceeds the requested cost")
        return self

    @property
    def remainder(self) -> int:
        return self.requested - self.applied


class CostOption(TurnRecord):
    kind: Literal["alternate", "progress"]
    target_id: Identifier


class Operation(TurnRecord):
    operation_id: Identifier
    expected_revision: Revision
    action_id: Identifier


class StartAction(Operation):
    kind: Literal["start"] = "start"
    proposal: Annotated[Observe | Investigate | FaceDanger, Field(discriminator="kind")]


class ChooseBurn(Operation):
    kind: Literal["burn"] = "burn"
    burn: bool


class ResolveConsequence(Operation):
    kind: Literal["consequence"] = "consequence"
    fact_ids: tuple[Identifier, ...]
    price: Literal["none", "narrative", "suffer"] = "none"
    required_suffer_move: Identifier | None = None
    obligation: Obligation | None = None
    target_fact_id: Identifier | None = None
    effect: Literal["open_access", "obstruct_access"] | None = None
    cost: SufferCost | None = None

    @model_validator(mode="after")
    def check_suffer_move(self) -> "ResolveConsequence":
        move = self.required_suffer_move
        if self.price == "suffer":
            if (move is None) == (self.cost is None) or (move is not None and not _suffer_id(move)):
                raise ValueError("A suffer price must identify its required suffer move")
        elif move is not None or self.cost is not None:
            raise ValueError("Only a suffer price can identify a required suffer move")
        return self


type SufferChoice = Literal[
    "resist", "accept_loss", "burn", "decline_burn", "recover", "gain_momentum",
    "trade_momentum", "press_on", "lose_meter", "lose_momentum", "mark_temporary",
    "mark_permanent", "roll_table",
]


class ChooseSuffer(Operation):
    kind: Literal["choose_suffer"] = "choose_suffer"
    child_id: Identifier
    choice: SufferChoice


class ContinueCost(Operation):
    kind: Literal["continue_cost"] = "continue_cost"
    step_id: Identifier
    option: CostOption


type TurnOperation = Annotated[
    StartAction | ChooseBurn | ResolveConsequence | ContinueCost | ChooseSuffer, Field(discriminator="kind")
]


def obligation_for(result: FinalizedMomentumRoll, move_id: str = GATHER_INFORMATION) -> Obligation:
    if move_id == FACE_DANGER:
        if result.outcome == "strong_hit":
            return "access"
        if result.outcome == "weak_hit":
            return "access_and_suffer"
        return "access_setback_and_price"
    if result.outcome == "strong_hit":
        return "clue"
    if result.outcome == "weak_hit":
        return "clue_and_complication"
    return "threat_and_price"


class SufferResolution(TurnRecord):
    child_id: Identifier
    parent_action_id: Identifier
    initial_step_id: Identifier
    move_id: Literal["starforged/moves/suffer/endure_harm", "starforged/moves/suffer/endure_stress"]
    stage: Literal["resistance", "burn", "hit", "miss_cost", "impact", "cost", "blocked", "completed"]
    legal_choices: tuple[SufferChoice, ...] = ()
    decisions: tuple[SufferChoice, ...] = ()
    continuation: Literal["resistance", "recovery", "miss"] | None = None
    routing: SufferCost
    roll: MomentumRoll | None = None
    final: FinalizedMomentumRoll | None = None
    impact: Impact | None = None
    table: SufferTableResult | None = None
    continuations: tuple[CostOption, ...] = ()
    progress_payments: tuple[ProgressChange, ...] = ()

    @property
    def meter(self) -> Meter:
        return Meter.HEALTH if self.move_id == ENDURE_HARM else Meter.SPIRIT

    @property
    def stat(self) -> str:
        return "iron" if self.move_id == ENDURE_HARM else "heart"

    @property
    def temporary(self) -> Impact:
        return Impact.WOUNDED if self.move_id == ENDURE_HARM else Impact.SHAKEN

    @property
    def permanent(self) -> Impact:
        return Impact.PERMANENTLY_HARMED if self.move_id == ENDURE_HARM else Impact.TRAUMATIZED


class Investigation(TurnRecord):
    action_id: Identifier
    move_id: Literal[
        "starforged/moves/adventure/gather_information", "starforged/moves/adventure/face_danger"
    ] = GATHER_INFORMATION
    approach: FaceDanger | None = None
    stage: Stage
    roll: MomentumRoll
    burn_choice: bool | None = None
    final: FinalizedMomentumRoll | None = None
    obligation: Obligation | None = None
    required_suffer_move: Identifier | None = None

    costs: tuple[CostStep, ...] = ()
    cost_momentum: Momentum | None = None
    legal_cost_options: tuple[CostOption, ...] = ()
    selected_cost_option: CostOption | None = None
    progress_payment: ProgressChange | None = None
    unsupported_reason: str | None = None
    suffer: SufferResolution | None = None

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
        if (self.move_id == FACE_DANGER) != (self.approach is not None):
            raise ValueError("Face Danger requires its recorded approach")
        if (self.stage == "unsupported") != bool(self.required_suffer_move or self.unsupported_reason):
            raise ValueError("Unsupported checkpoint requires a deferred cost or reason")
        if bool(self.costs) != (self.cost_momentum is not None):
            raise ValueError("Applied costs require a momentum checkpoint")
        if (self.stage == "awaiting_cost") != bool(self.legal_cost_options):
            raise ValueError("Pending cost choices must be recorded")
        if self.stage == "awaiting_cost" and (
            not self.costs or not self.costs[-1].remainder
        ):
            raise ValueError("Cost choices require one unpaid initial cost")
        if self.suffer:
            if (self.suffer.parent_action_id != self.action_id
                or self.suffer.initial_step_id not in {cost.step_id for cost in self.costs}):
                raise ValueError("Suffer checkpoint must reference its parent action and cost")
            expected_stage = {
                "cost": "awaiting_cost", "blocked": "unsupported", "completed": "completed",
            }.get(self.suffer.stage, "awaiting_suffer")
            if self.stage != expected_stage:
                raise ValueError("Suffer stage does not match its parent checkpoint")
        elif self.stage == "awaiting_suffer":
            raise ValueError("A suffer choice needs a child resolution")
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
            expected = None if self.stage == "completed" else obligation_for(final, self.move_id)
            if self.obligation != expected:
                raise ValueError("Invalid consequence obligation")
        return self

    @property
    def outstanding_cost(self) -> CostStep | None:
        if self.stage in {"awaiting_cost", "unsupported"} and self.costs:
            return self.costs[-1]
        return None

    @property
    def legal_burn_choices(self) -> tuple[bool, ...]:
        return (True, False) if self.stage == "awaiting_burn" else ()

    @property
    def required_fate_move(self) -> str | None:
        if self.obligation in {"threat_and_price", "access_setback_and_price"}:
            return PAY_THE_PRICE
        return None


class ActiveTrack(TurnRecord):
    track_id: Identifier
    track: ProgressTrack


class CampaignState(TurnRecord):
    campaign_id: Identifier
    revision: Revision = 0
    character: Character
    facts: tuple[Fact, ...]
    known_fact_ids: tuple[Identifier, ...]
    research_access: Literal["terminal", "sealed_section"] = "terminal"
    pending: Investigation | None = None
    hatch_access: Literal["jammed", "open", "obstructed"] | None = None
    active_track: ActiveTrack | None = None

    @model_validator(mode="after")
    def check_state(self) -> "CampaignState":
        fact_ids = {fact.fact_id for fact in self.facts}
        known = set(self.known_fact_ids)
        if len(fact_ids) != len(self.facts) or len(known) != len(self.known_fact_ids) or not known <= fact_ids:
            raise ValueError("Campaign fact and knowledge IDs must be unique and consistent")
        if self.pending is not None:
            if self.pending.stage == "completed":
                raise ValueError("A completed investigation cannot be pending")
            stat = self.pending.approach.approach if self.pending.approach else "wits"
            if self.pending.roll.original.base_value != getattr(self.character, stat):
                raise ValueError("Pending roll must use the character's stored stat")
            expected = self.pending.cost_momentum or (
                self.pending.final.momentum if self.pending.final else self.pending.roll.momentum
            )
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
    hatch_access: Literal["jammed", "open", "obstructed"] | None = None
    supply: int | None = None
    health: int | None = None
    spirit: int | None = None
    impacts: tuple[Impact, ...] = ()
    active_track: ActiveTrack | None = None


class TurnEvent(TurnRecord):
    operation: TurnOperation
    previous_momentum: int
    view: TurnView


def research_fixture(campaign_id: str, character_id: str, *, with_access: bool = False) -> CampaignState:
    """Test-only scene and character, independent of the final scenario canon."""
    access_facts = (
        Fact(fact_id="service_hatch", role="scene", text="The service hatch is partially jammed."),
        Fact(fact_id="hatch_risk", role="scene", text="The guide rail can bind, wasting time or repair supplies. Forcing it could strain your arm or rattle your resolve."),
        Fact(fact_id="safety_tether", role="scene", text="The anchored safety tether keeps you clear of the drop beside the hatch."),
        Fact(fact_id="hatch_open", role="access", text="The hatch opens a route into the sealed section."),
        Fact(fact_id="hatch_obstructed", role="access_setback", text="The guide rail binds and the hatch seals shut. This route is blocked."),
    ) if with_access else ()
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
            *access_facts,
        ),
        known_fact_ids=("terminal", *(fact.fact_id for fact in access_facts if fact.role == "scene")),
        hatch_access="jammed" if with_access else None,
        active_track=ActiveTrack(track_id="research_vow", track=ProgressTrack(Rank.FORMIDABLE, 8))
        if with_access else None,
    )
