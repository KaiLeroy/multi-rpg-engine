"""Typed state and operations for the bounded research and access fixture."""

from dataclasses import replace
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, computed_field, model_validator

from .rules.action_roll import resolve_action_roll
from .rules.conditions import Conditions, Impact, Meter
from .rules.momentum import (
    FinalizedMomentumRoll,
    Momentum,
    MomentumRoll,
    NextRollAdd,
    evaluate_momentum,
    finalize_momentum_roll,
)
from .rules.progress import ProgressChange, ProgressRollResult, ProgressTrack, Rank
from .rules.tech import TECH_START
from .alpha_state import AlphaState, AlphaCheckpoint
from .world import (
    AlphaAction, SeedScene,
    AskWorld, Deal, GenerateScene, Interact, Travel, WorldPlan, WorldDelta, WorldMove, WorldObserve,
    WorldQuest, WorldResolution, WorldState, WorldView, eligible_tech,
)
from .rules.suffer_table import ENDURE_HARM, ENDURE_STRESS, SufferTableResult

HEAL = "starforged/moves/recover/heal"
HEARTEN = "starforged/moves/recover/hearten"
RESUPPLY = "starforged/moves/recover/resupply"
RECOVERY_ITEM = "oxygen_regulator"

SECURE_ADVANTAGE = "starforged/moves/adventure/secure_an_advantage"
COMPEL = "starforged/moves/adventure/compel"
CHECK_GEAR = "starforged/moves/adventure/check_your_gear"
GEAR_ITEM = "diagnostic_cable"
_ADVENTURE_MOVES = {SECURE_ADVANTAGE, COMPEL, CHECK_GEAR}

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
FACE_DEATH = "starforged/moves/threshold/face_death"
FACE_DESOLATION = "starforged/moves/threshold/face_desolation"
FORSAKE_VOW = "starforged/moves/quest/forsake_your_vow"
ENDURE_THRESHOLD_MOVES = {
    (ENDURE_HARM, "face_death"): (FACE_DEATH, 1, 10),
    (ENDURE_STRESS, "face_desolation"): (FACE_DESOLATION, 1, 10),
    (ENDURE_STRESS, "forsake_your_vow"): (FORSAKE_VOW, 11, 25),
}
type ThresholdMove = Literal[
    "starforged/moves/threshold/face_death", "starforged/moves/threshold/face_desolation",
    "starforged/moves/quest/forsake_your_vow",
]
type ThresholdContext = Literal["fatal_collapse", "survivable_collapse", "desolation_crisis"]
type ThresholdChoice = Literal["roll", "sacrifice", "swear", "select_vow"]
type ThresholdStage = Literal["threshold_ready", "threshold_burn", "threshold_choice",
                              "threshold_quest", "threshold_blocked", "threshold_completed", "terminal"]
type Stat = Annotated[int, Field(ge=0, le=5)]
type Revision = Annotated[int, Field(ge=0)]
type Obligation = Literal[
    "clue", "clue_and_complication", "threat_and_price",
    "access", "access_and_suffer", "access_setback_and_price",
    "adventure_hit", "adventure_price",
    "heal_recovery", "hearten_recovery", "resupply_recovery", "recovery_price",
]
type Approach = Literal["edge", "heart", "iron", "shadow", "wits"]
type Amount = Annotated[int, Field(ge=1)]
type Stage = Literal["awaiting_tech", "awaiting_burn", "awaiting_consequence", "awaiting_cost", "awaiting_suffer", "awaiting_recovery", "awaiting_adventure", "unsupported", "completed"]
type FactRole = Literal["scene", "clue", "complication", "threat", "access", "access_setback", "recovery_miss", "hearten_complication", "supply_obstacle", "adventure_setback"]


class TurnRecord(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", revalidate_instances="always")


class CharacterEnding(TurnRecord):
    status: Literal["dead", "lost"]
    action_id: Identifier
    move_id: ThresholdMove
    reason: Literal["unavoidable", "miss", "sacrifice"]
    context: str

    @model_validator(mode="after")
    def check_ending(self) -> "CharacterEnding":
        expected = FACE_DEATH if self.status == "dead" else FACE_DESOLATION
        if self.move_id != expected or (self.reason == "unavoidable" and self.status != "dead"):
            raise ValueError("Ending must match the originating threshold")
        return self


class AssetOwnership(TurnRecord):
    asset_id: Identifier
    enabled_abilities: tuple[Identifier, ...]

    @model_validator(mode="after")
    def check_abilities(self):
        if (not self.enabled_abilities or len(set(self.enabled_abilities)) != len(self.enabled_abilities)
            or any(not ability.startswith(self.asset_id + "/abilities/") for ability in self.enabled_abilities)):
            raise ValueError("Enabled abilities must uniquely belong to the owned asset")
        if self.asset_id == TECH_START.rsplit("/abilities/", 1)[0] and self.enabled_abilities != (TECH_START,):
            raise ValueError("Only Tech's starting ability is executable")
        return self


class Character(TurnRecord):
    character_id: Identifier
    edge: Stat
    heart: Stat
    iron: Stat
    shadow: Stat
    wits: Stat
    conditions: Conditions
    momentum: Momentum
    ending: CharacterEnding | None = None
    assets: tuple[AssetOwnership, ...] = ()

    @property
    def status(self) -> Literal["active", "dead", "lost"]:
        return self.ending.status if self.ending else "active"

    @property
    def has_tech(self) -> bool:
        return any(TECH_START in asset.enabled_abilities for asset in self.assets)

    @model_validator(mode="after")
    def check_momentum_limits(self) -> "Character":
        if len({asset.asset_id for asset in self.assets}) != len(self.assets):
            raise ValueError("Owned assets must be unique")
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


type RecoveryMove = Literal[
    "starforged/moves/recover/heal", "starforged/moves/recover/hearten",
    "starforged/moves/recover/resupply",
]
type RecoveryChoice = Literal["lose_momentum", "sacrifice_resources", "readiness", "item"]


class Recover(TurnRecord):
    kind: Literal["recover"] = "recover"
    move_id: RecoveryMove
    target_fact_id: Identifier
    approach: Literal[
        "self_treat", "receive_treatment", "comfort", "barter", "threaten", "steal", "scavenge",
    ]
    needed_item_id: Identifier | None = None
    required_modifier: Identifier | None = None
    progress_track_id: Identifier | None = None

    def stat_value(self, character: Character) -> int:
        if self.approach == "self_treat":
            return min(character.iron, character.wits)
        return {
            "receive_treatment": character.iron, "comfort": character.heart,
            "barter": character.heart, "threaten": character.iron,
            "steal": character.shadow, "scavenge": character.wits,
        }[self.approach]


class RecoveryEffect(TurnRecord):
    meter: Meter | None = None
    gained: Annotated[int, Field(ge=0)] = 0
    cleared: Impact | None = None
    item_id: Identifier | None = None
    momentum_gained: Annotated[int, Field(ge=0)] = 0


class Recovery(TurnRecord):
    proposal: Recover
    legal_choices: tuple[RecoveryChoice, ...] = ()
    selected: RecoveryChoice | None = None
    benefit: RecoveryEffect | None = None
    momentum: Momentum | None = None


class RecoverySite(TurnRecord):
    spent_opportunities: tuple[Identifier, ...] = ()
    item_available: bool = True
    owned_items: tuple[Identifier, ...] = ()
    service_lights: bool = True

    @model_validator(mode="after")
    def check_transfers(self) -> "RecoverySite":
        if len(set(self.spent_opportunities)) != len(self.spent_opportunities):
            raise ValueError("Recovery opportunities can only be spent once")
        if self.owned_items not in ((), (RECOVERY_ITEM,)) or (self.owned_items and self.item_available):
            raise ValueError("Recovery item ownership is inconsistent with availability")
        return self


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
    player_text: Annotated[str, StringConstraints(min_length=1, max_length=500)] | None = None


class SwearVow(TurnRecord):
    kind: Literal["swear_vow"] = "swear_vow"
    vow_id: Identifier
    rank: Rank
    required_modifier: Identifier | None = None


class QuestInteraction(TurnRecord):
    kind: Literal["quest_interaction"] = "quest_interaction"
    vow_id: Identifier
    interaction: Literal["restore_reader", "secure_data", "verify_backup", "recover_backup", "reconcile_checksum", "clear_threshold_entry",
                         "locate_relay", "isolate_fault", "restore_relay", "locate_warning",
                         "verify_warning", "establish_channel", "broadcast_warning", "obtain_relay_fuse",
                         "resolve_threshold_setback"]


class ReachMilestone(TurnRecord):
    kind: Literal["reach_milestone"] = "reach_milestone"
    vow_id: Identifier
    achievement_id: Identifier


class FulfillVow(TurnRecord):
    kind: Literal["fulfill_vow"] = "fulfill_vow"
    vow_id: Identifier


class ForsakeVow(TurnRecord):
    kind: Literal["forsake_vow"] = "forsake_vow"
    vow_id: Identifier


type QuestProposal = SwearVow | QuestInteraction | ReachMilestone | FulfillVow | ForsakeVow
type QuestChoice = Literal["decline_follow_up", "swear_follow_up", "recommit", "forsake",
                           "reputation_suffers", "test_relationship", "defer_new_oath"]


class ChooseQuest(Operation):
    kind: Literal["choose_quest"] = "choose_quest"
    choice: QuestChoice


class FaceThreshold(TurnRecord):
    kind: Literal["face_threshold"] = "face_threshold"
    context: ThresholdContext


class ChooseThreshold(Operation):
    kind: Literal["choose_threshold"] = "choose_threshold"
    choice: ThresholdChoice
    vow_id: Identifier | None = None
    required_modifier: Identifier | None = None

    @model_validator(mode="after")
    def check_choice(self) -> "ChooseThreshold":
        if (self.vow_id is not None) != (self.choice == "select_vow"):
            raise ValueError("Only target selection requires a vow ID")
        if self.required_modifier is not None and self.choice != "swear":
            raise ValueError("Only the proposed oath can specify an applicable modifier")
        return self


class SecureAdvantage(TurnRecord):
    kind: Literal["secure_advantage"] = "secure_advantage"
    target_fact_id: Identifier
    approach: Approach
    required_modifier: Identifier | None = None
    electronic_method: Identifier | None = None

    @property
    def is_tech_context(self) -> bool:
        return (self.target_fact_id, self.approach, self.electronic_method) == (
            "maintenance_console", "wits", "configure",
        )


class Compel(TurnRecord):
    kind: Literal["compel"] = "compel"
    target_fact_id: Identifier
    request_id: Identifier
    leverage_fact_id: Identifier
    approach: Literal["charm", "pacify", "encourage", "barter", "threaten", "incite", "lie", "swindle"]
    required_modifier: Identifier | None = None

    @property
    def stat(self) -> str:
        if self.approach in {"threaten", "incite"}:
            return "iron"
        if self.approach in {"lie", "swindle"}:
            return "shadow"
        return "heart"


class CheckGear(TurnRecord):
    kind: Literal["check_gear"] = "check_gear"
    target_fact_id: Identifier
    item_id: Identifier
    required_modifier: Identifier | None = None
    progress_track_id: Identifier | None = None


type AdventureProposal = SecureAdvantage | Compel | CheckGear
type AdventureChoice = Literal["momentum", "next_roll_add", "accept", "decline", "sacrifice_resources", "lose_momentum"]


type TechChoice = Literal["keep", "press_luck"]


class ChooseTech(Operation):
    kind: Literal["choose_tech"] = "choose_tech"
    choice: TechChoice


class ChooseAdventure(Operation):
    kind: Literal["choose_adventure"] = "choose_adventure"
    choice: AdventureChoice


class Counteroffer(TurnRecord):
    condition: Literal["acknowledge_crew", "transfer_cable", "inspect_conduit"]
    benefit: str
    terms: str


class Adventure(TurnRecord):
    proposal: Annotated[AdventureProposal, Field(discriminator="kind")]
    roll_time_supply: Stat | None = None
    counteroffer: Counteroffer | None = None
    choices: tuple[AdventureChoice, ...] = ()
    selected: AdventureChoice | None = None
    effect: str | None = None
    momentum: Momentum | None = None
    earned_add: NextRollAdd | None = None


class AdventureSite(TurnRecord):
    preparation: Literal["untried", "secured", "failed"] = "untried"
    relay_preparation: Literal["untried", "secured", "failed"] = "untried"
    keeper: Literal["unasked", "authorized", "declined", "refused", "condition_pending"] = "unasked"
    item: Literal["unknown", "owned", "absent", "with_keeper"] = "unknown"


class DrawWorldOracle(Operation):
    kind: Literal["draw_world_oracle"] = "draw_world_oracle"


class InterpretWorldOracle(Operation):
    kind: Literal["interpret_world_oracle"] = "interpret_world_oracle"
    interpretation: Annotated[str, StringConstraints(min_length=1, max_length=500)] | None = None


type WorldEffect = Literal["prepare", "discover", "agree", "counteroffer", "stabilize", "setback", "contextual"]


class ResolveWorldMove(Operation):
    kind: Literal["resolve_world_move"] = "resolve_world_move"
    target_id: Identifier
    effect: WorldEffect
    cost: SufferCost | None = None
    plan: WorldPlan | None = None
    deal: Deal | None = None


class StartAction(Operation):
    kind: Literal["start"] = "start"
    proposal: Annotated[Observe | Investigate | FaceDanger | Recover | SwearVow | QuestInteraction
                        | ReachMilestone | FulfillVow | ForsakeVow | FaceThreshold | SecureAdvantage | Compel | CheckGear | GenerateScene | Interact | Travel
                        | WorldMove | WorldObserve | AskWorld | WorldQuest | WorldPlan | AlphaAction | SeedScene, Field(discriminator="kind")]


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


class ChooseRecovery(Operation):
    kind: Literal["choose_recovery"] = "choose_recovery"
    choice: RecoveryChoice


class ContinueCost(Operation):
    kind: Literal["continue_cost"] = "continue_cost"
    step_id: Identifier
    option: CostOption


type TurnOperation = Annotated[
    StartAction | ChooseBurn | ResolveConsequence | ContinueCost | ChooseSuffer | ChooseRecovery | ChooseQuest | ChooseThreshold | ChooseAdventure | ChooseTech | DrawWorldOracle | InterpretWorldOracle | ResolveWorldMove, Field(discriminator="kind")
]


def obligation_for(result: FinalizedMomentumRoll, move_id: str = GATHER_INFORMATION) -> Obligation:
    if move_id in _ADVENTURE_MOVES:
        return "adventure_price" if result.outcome == "miss" else "adventure_hit"
    if move_id in {HEAL, HEARTEN, RESUPPLY}:
        if result.outcome == "miss":
            return "recovery_price"
        return {HEAL: "heal_recovery", HEARTEN: "hearten_recovery", RESUPPLY: "resupply_recovery"}[move_id]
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


def validate_ordinary_roll(roll: MomentumRoll, *, allow_tech: bool = False) -> None:
    if roll.tech_add is not None and not allow_tech:
        raise ValueError("Tech does not apply to this roll")
    original = roll.original
    first, second = original.challenge_dice
    basic = resolve_action_roll(action_die=original.action_die, challenge_die_1=first,
                                challenge_die_2=second, base_value=original.base_value,
                                adds=int(roll.add_source is not None) + (roll.tech_add.amount if roll.tech_add else 0))
    if (roll.add_source is None) != (roll.add_used_revision is None) or (
        roll.add_source is not None and roll.add_used_revision <= roll.add_source.earned_revision
    ):
        raise ValueError("Invalid next-action add consumption")
    if roll != replace(evaluate_momentum(basic, roll.momentum), add_source=roll.add_source,
                       add_used_revision=roll.add_used_revision, tech_add=roll.tech_add):
        raise ValueError("Stored roll does not match original dice and authorized adds")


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
    roll_time_meter: Stat | None = None
    final: FinalizedMomentumRoll | None = None
    impact: Impact | None = None
    table: SufferTableResult | None = None
    continuations: tuple[CostOption, ...] = ()
    progress_payments: tuple[ProgressChange, ...] = ()

    @model_validator(mode="after")
    def check_roll(self) -> "SufferResolution":
        if self.roll:
            validate_ordinary_roll(self.roll)
        if self.final and (not self.roll or self.final != finalize_momentum_roll(self.roll, burn=self.final.burned)):
            raise ValueError("Invalid resistance outcome")
        return self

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


def endure_threshold_move(child: SufferResolution) -> ThresholdMove | None:
    table = child.table
    if table is None:
        return None
    entry = ENDURE_THRESHOLD_MOVES.get((child.move_id, table.follow_up))
    if entry is None:
        return None
    move, low, high = entry
    expected_id = f"starforged/oracles/moves/{child.move_id.rsplit('/', 1)[1]}"
    if table.table_id != expected_id or (low, high) != (table.minimum, table.maximum) or not low <= table.roll.value <= high:
        raise ValueError("Invalid recorded Endure threshold row")
    return move


class TechResolution(TurnRecord):
    initial: MomentumRoll
    initial_revision: Annotated[int, Field(ge=1)]
    choice: TechChoice | None = None
    choice_revision: Annotated[int, Field(ge=1)] | None = None
    replacement: MomentumRoll | None = None

    @computed_field
    @property
    def legal_choices(self) -> tuple[TechChoice, ...]:
        return ("keep", "press_luck") if self.choice is None else ()

    @model_validator(mode="after")
    def check_throws(self) -> "TechResolution":
        first = self.initial
        validate_ordinary_roll(first, allow_tech=True)
        if (first.tech_add is None or first.tech_add.amount != 1 or first.outcome != "weak_hit"
            or (first.add_source and first.add_used_revision != self.initial_revision)):
            raise ValueError("Tech reroll requires an initial weak hit with the starting add")
        if ((self.choice is None) != (self.choice_revision is None)
            or (self.choice_revision is not None and self.choice_revision != self.initial_revision + 1)
            or (self.choice == "press_luck") != (self.replacement is not None)):
            raise ValueError("Invalid Tech choice chronology")
        second = self.replacement
        if second is not None:
            validate_ordinary_roll(second, allow_tech=True)
            if (second.tech_add != replace(first.tech_add, amount=2)
                or second.original.base_value != first.original.base_value or second.momentum != first.momentum
                or second.add_source != first.add_source or second.add_used_revision != first.add_used_revision):
                raise ValueError("Tech replacement must preserve roll-time inputs and replace only the Tech add")
        return self


class Investigation(TurnRecord):
    action_id: Identifier
    move_id: Literal[
        "starforged/moves/adventure/secure_an_advantage", "starforged/moves/adventure/compel",
        "starforged/moves/adventure/check_your_gear",
        "starforged/moves/adventure/gather_information", "starforged/moves/adventure/face_danger",
        "starforged/moves/recover/heal", "starforged/moves/recover/hearten", "starforged/moves/recover/resupply",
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
    recovery: Recovery | None = None
    adventure: Adventure | None = None
    tech: TechResolution | None = None
    world_move: WorldResolution | None = None
    world_reward: Momentum | None = None

    @model_validator(mode="after")
    def check_checkpoint(self) -> "Investigation":
        validate_ordinary_roll(self.roll, allow_tech=True)
        if self.roll.tech_add is not None:
            if self.world_move:
                proposal = self.world_move.proposal
                eligible = (proposal.move_id == SECURE_ADVANTAGE
                            and (proposal.method or proposal.intent) == self.roll.tech_add.method
                            and proposal.target_id == self.roll.tech_add.target_id)
            else:
                proposal = self.adventure.proposal if self.adventure else None
                eligible = (isinstance(proposal, SecureAdvantage) and proposal.is_tech_context
                            and proposal.target_fact_id == self.roll.tech_add.target_id
                            and proposal.electronic_method == self.roll.tech_add.method)
            if (not eligible or (self.tech is None and (
                self.roll.tech_add.amount != 1 or self.roll.outcome == "weak_hit"
            ))):
                raise ValueError("Tech add requires its recorded eligible action and choice")
        if self.tech is not None and self.roll != (self.tech.replacement or self.tech.initial):
            raise ValueError("Active throw must match the committed Tech choice")
        if (self.stage == "awaiting_tech") != bool(self.tech and self.tech.choice is None):
            raise ValueError("Tech choice must match the pending stage")
        if self.stage in {"awaiting_burn", "awaiting_tech"} and self.roll.tech_add and (
            self.costs or self.world_reward or (self.world_move and (self.world_move.choices or self.world_move.consequence))
            or (self.adventure and (self.adventure.effect or self.adventure.earned_add or self.adventure.choices
                                   or self.adventure.momentum or self.adventure.selected or self.adventure.counteroffer))
        ):
            raise ValueError("A pending Tech throw cannot have outcome effects")
        if self.adventure:
            proposal = self.adventure.proposal
            move = {"secure_advantage": SECURE_ADVANTAGE, "compel": COMPEL, "check_gear": CHECK_GEAR}[proposal.kind]
            if self.move_id != move or isinstance(proposal, CheckGear) != (self.adventure.roll_time_supply is not None):
                raise ValueError("Adventure checkpoint requires its original proposal and roll-time supply")
        elif self.move_id in _ADVENTURE_MOVES and self.world_move is None:
            raise ValueError("Adventure move requires its checkpoint")
        if self.world_move and (self.world_move.proposal.move_id != self.move_id or self.adventure or self.approach
                                or self.roll.original.base_value != self.world_move.base):
            raise ValueError("World roll requires its original authorized move and base")
        if (self.stage == "awaiting_adventure") != bool(
            (self.adventure and self.adventure.choices) or (self.world_move and self.world_move.choices)
        ):
            raise ValueError("Adventure choices must match the active stage")
        if (self.move_id == FACE_DANGER and self.world_move is None) != (self.approach is not None):
            raise ValueError("Face Danger requires its recorded approach")
        if self.move_id in {HEAL, HEARTEN, RESUPPLY}:
            if self.recovery is None or self.recovery.proposal.move_id != self.move_id:
                raise ValueError("Recovery checkpoint requires its original proposal")
        elif self.recovery is not None:
            raise ValueError("Unexpected recovery checkpoint")
        if (self.stage == "awaiting_recovery") != bool(self.recovery and self.recovery.legal_choices):
            raise ValueError("Recovery choices must match the active stage")
        if self.recovery:
            benefit = self.recovery.benefit
            if (benefit is None) != (self.recovery.momentum is None):
                raise ValueError("A recovery benefit requires a momentum checkpoint")
            if benefit is not None and (self.final is None or self.final.outcome == "miss"):
                raise ValueError("A recovery benefit requires a hit")
            if self.stage == "completed" and self.final and self.final.outcome != "miss" and benefit is None:
                raise ValueError("A completed recovery hit requires its committed benefit")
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
        if self.stage in {"awaiting_burn", "awaiting_tech"}:
            if ((self.stage == "awaiting_burn" and not eligible)
                or any(item is not None for item in (self.burn_choice, self.final, self.obligation))):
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
        if (self.stage in {"awaiting_cost", "unsupported"} and self.costs
            and self.costs[-1].remainder and not (self.suffer and self.suffer.table)):
            return self.costs[-1]
        return None

    @property
    def legal_burn_choices(self) -> tuple[bool, ...]:
        return (True, False) if self.stage == "awaiting_burn" else ()

    @property
    def required_fate_move(self) -> str | None:
        if self.obligation in {"threat_and_price", "access_setback_and_price", "recovery_price", "adventure_price"}:
            return PAY_THE_PRICE
        return None


class ActiveTrack(TurnRecord):
    track_id: Identifier
    track: ProgressTrack


class Vow(TurnRecord):
    vow_id: Identifier
    promise: str
    parent_vow_id: Identifier | None = None
    threshold_source_id: Identifier | None = None
    burden: Literal[Impact.DOOMED, Impact.TORMENTED] | None = None
    status: Literal["awaiting_oath", "entry_obstacle", "active", "fulfilled", "forsaken"]
    track: ProgressTrack
    milestones: tuple[Identifier, ...] = ()
    achievements: tuple[Identifier, ...] = ()
    retries: Revision = 0
    retry_ready: bool = True
    recommit_evidence: tuple[Identifier, ...] = ()
    reward_id: Identifier | None = None
    forsake_consequence: Identifier | None = None


class QuestsLegacy(TurnRecord):
    total_ticks: Revision = 0

    @computed_field
    @property
    def cycle_ticks(self) -> int:
        return self.total_ticks % 40

    @computed_field
    @property
    def experience(self) -> int:
        boxes = self.total_ticks // 4
        return boxes + min(boxes, 10)

    @computed_field
    @property
    def progress_score(self) -> int:
        return min(10, self.total_ticks // 4)


class QuestReward(TurnRecord):
    vow_id: Identifier
    source_id: Identifier
    rank: Rank
    ticks: Revision
    before: QuestsLegacy
    after: QuestsLegacy


class Recommitment(TurnRecord):
    dice: tuple[Annotated[int, Field(ge=1, le=10)], Annotated[int, Field(ge=1, le=10)]]
    before: ProgressTrack
    after: ProgressTrack
    boxes_removed: Revision


class QuestCheckpoint(TurnRecord):
    action_id: Identifier
    vow_id: Identifier
    stage: Literal["oath_burn", "weak_choice", "miss_choice", "forsake_choice", "quest_blocked", "quest_completed"]
    oath: MomentumRoll | None = None
    oath_result: FinalizedMomentumRoll | None = None
    follow_up_oath: MomentumRoll | None = None
    follow_up_vow_id: Identifier | None = None
    follow_up_result: FinalizedMomentumRoll | None = None
    progress_roll: ProgressRollResult | None = None
    milestone: ProgressChange | None = None
    achievement_id: Identifier | None = None
    reward: QuestReward | None = None
    recommitment: Recommitment | None = None
    recommit_dice: tuple[Annotated[int, Field(ge=1, le=10)], Annotated[int, Field(ge=1, le=10)]] | None = None
    context: str | None = None
    consequence: str | None = None
    required_move: Identifier | None = None
    cleared_burden: Impact | None = None
    choices: tuple[QuestChoice, ...] = ()

    @model_validator(mode="after")
    def check_oaths(self) -> "QuestCheckpoint":
        for roll, final in ((self.oath, self.oath_result), (self.follow_up_oath, self.follow_up_result)):
            if roll:
                validate_ordinary_roll(roll)
            if final and (not roll or final != finalize_momentum_roll(roll, burn=final.burned)):
                raise ValueError("Invalid oath outcome")
        return self

    @property
    def legal_burn_choices(self) -> tuple[bool, ...]:
        return (True, False) if self.stage == "oath_burn" else ()


class ThresholdCheckpoint(TurnRecord):
    action_id: Identifier
    move_id: ThresholdMove
    direct_context: ThresholdContext | None = None
    suffer_id: Identifier | None = None
    stage: ThresholdStage
    context: str
    vision: str | None = None
    outcome_context: str | None = None
    choices: tuple[ThresholdChoice, ...] = ()
    eligible_vows: tuple[Identifier, ...] = ()
    roll: MomentumRoll | None = None
    final: FinalizedMomentumRoll | None = None
    decision: ThresholdChoice | None = None
    quest: QuestCheckpoint | None = None
    linked_vow_id: Identifier | None = None
    marked_burden: Impact | None = None
    unresolved: str | None = None

    @property
    def legal_burn_choices(self) -> tuple[bool, ...]:
        if self.stage == "threshold_burn":
            return (True, False)
        return self.quest.legal_burn_choices if self.quest else ()

    @model_validator(mode="after")
    def check_threshold(self) -> "ThresholdCheckpoint":
        if (self.direct_context is None) == (self.suffer_id is None):
            raise ValueError("Threshold must have exactly one source")
        if self.direct_context is not None:
            expected = FACE_DESOLATION if self.direct_context == "desolation_crisis" else FACE_DEATH
            if self.move_id != expected:
                raise ValueError("Direct context must match the threshold move")
        if self.final is not None and self.roll is None:
            raise ValueError("A threshold outcome requires its original roll")
        if self.move_id == FORSAKE_VOW and self.roll is not None:
            raise ValueError("Forsaking does not roll dice")
        if self.roll is not None:
            validate_ordinary_roll(self.roll)
            if self.final is not None and self.final != finalize_momentum_roll(self.roll, burn=self.final.burned):
                raise ValueError("Invalid threshold outcome")
        if self.stage == "threshold_burn" and (
            self.roll is None or self.roll.burn_preview is None or self.final is not None
        ):
            raise ValueError("Threshold burn requires an eligible unfinalized roll")
        if self.stage == "threshold_choice" and (
            self.final is None or self.final.outcome != "weak_hit" or not self.vision
            or self.choices != ("sacrifice", "swear")
        ):
            raise ValueError("Only a threshold weak hit offers the sacrifice or oath choice")
        if self.stage == "threshold_quest" and (
            self.quest is None or self.quest.action_id != self.action_id
            or self.quest.stage != ("forsake_choice" if self.move_id == FORSAKE_VOW else "oath_burn")
        ):
            raise ValueError("Nested quest must belong to the threshold root")
        if self.quest is not None and self.quest.vow_id != self.linked_vow_id:
            raise ValueError("Nested quest must match its selected vow")
        if self.stage == "threshold_blocked" and not self.unresolved:
            raise ValueError("Blocked threshold requires an explicit obligation")
        return self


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
    recovery_site: RecoverySite | None = None
    vows: tuple[Vow, ...] = ()
    quests_legacy: QuestsLegacy = QuestsLegacy()
    quest_pending: QuestCheckpoint | None = None
    threshold_context: ThresholdContext | None = None
    threshold_pending: ThresholdCheckpoint | None = None
    next_roll_add: NextRollAdd | None = None
    adventure_site: AdventureSite | None = None
    world: WorldState | None = None
    alpha: AlphaState | None = Field(default=None, exclude_if=lambda value: value is None)

    def payment_track(self, track_id: str) -> ActiveTrack | None:
        if self.vows:
            for vow in self.vows:
                if vow.vow_id == track_id and vow.status == "active":
                    return ActiveTrack(track_id=track_id, track=vow.track)
        return self.active_track if self.active_track and self.active_track.track_id == track_id else None

    @model_validator(mode="after")
    def check_state(self) -> "CampaignState":
        if self.alpha and (self.world is None or self.world.objective):
            raise ValueError("An open campaign needs its own world")
        if self.world and (self.world.character_id != self.character.character_id
                           or self.adventure_site is not None or self.recovery_site is not None
                           or (self.world.oracle and (self.pending or self.quest_pending or self.threshold_pending))):
            raise ValueError("World character and pending action must be authoritative")
        if self.next_roll_add is not None and self.next_roll_add.earned_revision > self.revision:
            raise ValueError("Next-roll add cannot come from a future revision")
        fact_ids = {fact.fact_id for fact in self.facts}
        known = set(self.known_fact_ids)
        if len(fact_ids) != len(self.facts) or len(known) != len(self.known_fact_ids) or not known <= fact_ids:
            raise ValueError("Campaign fact and knowledge IDs must be unique and consistent")
        if self.recovery_site and not set(self.recovery_site.spent_opportunities) <= known:
            raise ValueError("Spent recovery opportunities must be known fixture facts")
        if self.pending is not None:
            if self.pending.stage == "completed":
                raise ValueError("A completed investigation cannot be pending")
            stat = self.pending.approach.approach if self.pending.approach else "wits"
            recovery = self.pending.recovery
            base = recovery.proposal.stat_value(self.character) if recovery else getattr(self.character, stat)
            adventure = self.pending.adventure
            if adventure:
                proposal = adventure.proposal
                base = (adventure.roll_time_supply if isinstance(proposal, CheckGear)
                        else getattr(self.character, proposal.approach if isinstance(proposal, SecureAdvantage) else proposal.stat))
                if self.adventure_site is None:
                    raise ValueError("Adventure checkpoint needs an enabled fixture")
            if self.pending.world_move:
                move = self.pending.world_move
                proposal = move.proposal
                if self.world is None:
                    raise ValueError("World roll requires a persistent world")
                if (self.character.has_tech and eligible_tech(self.world, proposal)) != (
                    self.pending.roll.tech_add is not None
                ):
                    raise ValueError("World Tech roll disagrees with owned ability or context")
                base = move.base if proposal.move_id == CHECK_GEAR else getattr(
                    self.character, proposal.approach or "wits",
                )
            child = self.pending.suffer
            if child and child.roll_time_meter is not None and (
                child.roll is None or child.roll.original.base_value != max(
                    child.roll_time_meter, getattr(self.character, child.stat),
                )
            ):
                raise ValueError("Resistance must use its recorded meter or stored stat")
            if adventure and isinstance(adventure.proposal, SecureAdvantage):
                proposal = adventure.proposal
                expected_tech = self.character.has_tech and proposal.is_tech_context
                if expected_tech and self.pending.stage in {"awaiting_burn", "awaiting_tech"} and (
                    self.adventure_site.preparation != "untried"
                ):
                    raise ValueError("Preparation cannot commit before the Tech outcome")
                if (expected_tech != (self.pending.roll.tech_add is not None)
                    or (expected_tech and proposal.target_fact_id not in known)):
                    raise ValueError("Tech roll must match owned ability and the established context")
            if self.pending.tech and (
                (self.pending.tech.choice_revision or self.pending.tech.initial_revision) > self.revision
            ):
                raise ValueError("Tech history cannot reference a future revision")
            if self.pending.roll.original.base_value != base:
                raise ValueError("Pending roll must use the character's stored stat")
            expected = self.pending.cost_momentum or self.pending.world_reward or (adventure and adventure.momentum) or (recovery and recovery.momentum) or (
                self.pending.final.momentum if self.pending.final else self.pending.roll.momentum
            )
            if self.character.momentum != expected:
                raise ValueError("Character momentum does not match its pending investigation")
        vows = {vow.vow_id: vow for vow in self.vows}
        if len(vows) != len(self.vows) or (self.active_track is not None and self.active_track.track_id in vows):
            raise ValueError("Vows must own their distinct authoritative tracks")
        if self.character.ending is not None and (self.pending or self.quest_pending or self.threshold_pending):
            raise ValueError("A terminal character cannot have an active continuation")
        threshold = self.threshold_pending
        if threshold is not None:
            if self.quest_pending or threshold.stage in {"terminal", "threshold_completed"}:
                raise ValueError("Invalid outstanding threshold")
            if threshold.suffer_id:
                child = self.pending.suffer if self.pending else None
                if (child is None or child.child_id != threshold.suffer_id or child.table is None
                    or endure_threshold_move(child) != threshold.move_id
                    or self.pending.action_id != threshold.action_id or child.stage != "blocked"):
                    raise ValueError("Threshold must match its recorded Endure source")
            elif self.pending is not None or self.threshold_context is not None:
                raise ValueError("A direct threshold requires a consumed context and no other action")
            if threshold.eligible_vows and threshold.stage == "threshold_ready" and (
                threshold.move_id != FORSAKE_VOW or threshold.choices != ("select_vow",)
                or set(threshold.eligible_vows) != {
                    vow.vow_id for vow in self.vows if vow.status in {"active", "entry_obstacle"}
                }
            ):
                raise ValueError("Compulsory Forsake targets must match the open vows")
            if threshold.roll is not None and threshold.roll.original.base_value != self.character.heart:
                raise ValueError("Threshold must use stored heart")
            if threshold.stage == "threshold_burn" and threshold.roll.momentum != self.character.momentum:
                raise ValueError("Character momentum must match the pending threshold roll")
        for vow in self.vows:
            parent = vows.get(vow.parent_vow_id)
            if vow.parent_vow_id is not None and (parent is None or parent is vow or parent.status != "fulfilled"):
                raise ValueError("A follow-up vow requires a fulfilled parent")
            if (vow.burden is None) != (vow.threshold_source_id is None):
                raise ValueError("A threshold vow requires a burden and source")
            if vow.burden:
                linked = any(mark.impact == vow.burden and mark.quest_id == vow.vow_id
                             for mark in self.character.conditions.impacts)
                if linked != (vow.status not in {"fulfilled", "awaiting_oath"}):
                    raise ValueError("Threshold burden must match its vow")
                if vow.track.rank not in {Rank.EXTREME, Rank.EPIC}:
                    raise ValueError("Threshold vow must begin at extreme rank")
        if self.quests_legacy.total_ticks and not any(vow.reward_id for vow in self.vows):
            raise ValueError("Quests legacy requires a fulfilled and rewarded vow")
        for vow in self.vows:
            if ((vow.status == "forsaken" and vow.track.ticks)
                or (vow.forsake_consequence is not None and vow.status != "forsaken")
                or len(set(vow.milestones)) != len(vow.milestones)
                or len(set(vow.achievements)) != len(vow.achievements)
                or (vow.reward_id is not None and vow.status != "fulfilled")
                or (vow.vow_id == "research_vow" and vow.parent_vow_id is not None)):
                raise ValueError("Vow history is inconsistent")
        quest = self.quest_pending or (threshold.quest if threshold else None)
        awaiting = {vow.vow_id for vow in self.vows if vow.status == "awaiting_oath"}
        if quest is not None:
            if ((self.pending is not None and threshold is None) or quest.vow_id not in vows
                or quest.stage == "quest_completed"):
                raise ValueError("Invalid outstanding quest action")
            if quest.stage == "oath_burn":
                roll = quest.follow_up_oath or quest.oath
                target = (quest.follow_up_vow_id or "backup_vow") if quest.follow_up_oath else quest.vow_id
                if (awaiting != {target} or roll is None or roll.burn_preview is None
                    or roll.original.base_value != self.character.heart
                    or roll.momentum != self.character.momentum):
                    raise ValueError("Invalid pending oath roll")
                awaiting.clear()
            elif quest.stage in {"weak_choice", "miss_choice"}:
                expected = "weak_hit" if quest.stage == "weak_choice" else "miss"
                status = "fulfilled" if quest.stage == "weak_choice" else "active"
                if (quest.progress_roll is None or quest.progress_roll.outcome != expected
                    or vows[quest.vow_id].status != status or not quest.choices):
                    raise ValueError("Outstanding quest choice must match the progress roll")
        if awaiting:
            raise ValueError("An unfinished oath requires its pending checkpoint")
        return self


class TurnView(TurnRecord):
    revision: Revision
    action_id: Identifier
    stage: Stage | ThresholdStage | Literal["world", "oracle_question", "oracle_drawn", "observed", "oath_burn", "weak_choice", "miss_choice",
                           "forsake_choice", "quest_blocked", "quest_completed"]
    momentum: int
    research_access: Literal["terminal", "sealed_section"] | None
    facts: tuple[VisibleFact, ...] = ()
    investigation: Investigation | None = None
    hatch_access: Literal["jammed", "open", "obstructed"] | None = None
    supply: int | None = None
    health: int | None = None
    spirit: int | None = None
    impacts: tuple[Impact, ...] = ()
    active_track: ActiveTrack | None = None
    owned_items: tuple[Identifier, ...] = ()
    service_lights: bool | None = None
    vows: tuple[Vow, ...] = ()
    quests_legacy: QuestsLegacy = QuestsLegacy()
    quest: QuestCheckpoint | None = None
    threshold: ThresholdCheckpoint | None = None
    character_status: Literal["active", "dead", "lost"] = "active"
    assets: tuple[AssetOwnership, ...] = ()
    world: WorldView | None = None
    alpha_checkpoint: AlphaCheckpoint | None = Field(default=None, exclude_if=lambda value: value is None)
    next_roll_add: NextRollAdd | None = None
    adventure_site: AdventureSite | None = None
    ending: CharacterEnding | None = None


    @model_validator(mode="after")
    def check_tech_view(self) -> "TurnView":
        move = self.investigation
        if move and move.roll.tech_add is not None:
            if not any(TECH_START in asset.enabled_abilities for asset in self.assets):
                raise ValueError("Tech receipt requires the owned starting ability")
            if move.tech and (move.tech.choice_revision or move.tech.initial_revision) > self.revision:
                raise ValueError("Tech receipt cannot reference a future decision")
        return self

class TurnEvent(TurnRecord):
    operation: TurnOperation
    previous_momentum: int
    view: TurnView
    world_delta: WorldDelta | None = None

    @model_validator(mode="after")
    def check_tech_operation(self) -> "TurnEvent":
        tech = self.view.investigation.tech if self.view.investigation else None
        if tech:
            if self.view.revision == tech.initial_revision and (
                not isinstance(self.operation, StartAction) or self.operation.action_id != self.view.action_id
                or self.operation.proposal != (
                    self.view.investigation.world_move.proposal if self.view.investigation.world_move
                    else self.view.investigation.adventure.proposal
                )
            ):
                raise ValueError("Tech history must preserve its original action")
            if self.view.revision == tech.choice_revision and (
                not isinstance(self.operation, ChooseTech) or self.operation.action_id != self.view.action_id
                or self.operation.choice != tech.choice
            ):
                raise ValueError("Tech history must preserve its committed choice")
        return self


def research_fixture(
    campaign_id: str, character_id: str, *, with_access: bool = False, with_recovery: bool = False,
    threshold_context: ThresholdContext | None = None, with_adventure: bool = False,
    with_tech: bool = False,
) -> CampaignState:
    """Test-only scene and character, independent of the final scenario canon."""
    with_adventure = with_adventure or with_tech
    access_facts = (
        Fact(fact_id="service_hatch", role="scene", text="The service hatch is partially jammed."),
        Fact(fact_id="hatch_risk", role="scene", text="The guide rail can bind, wasting time or repair supplies. Forcing it could strain your arm or rattle your resolve."),
        Fact(fact_id="safety_tether", role="scene", text="The anchored safety tether keeps you clear of the drop beside the hatch."),
        Fact(fact_id="hatch_open", role="access", text="The hatch opens a route into the sealed section."),
        Fact(fact_id="hatch_obstructed", role="access_setback", text="The guide rail binds and the hatch seals shut. This route is blocked."),
    ) if with_access else ()
    recovery_facts = (
        Fact(fact_id="aid_station", role="scene", text="A medical station has clean dressings and a visiting medic offers treatment."),
        Fact(fact_id="quiet_refuge", role="scene", text="A shielded refuge offers a rare moment of respite."),
        Fact(fact_id="supply_locker", role="scene", text="A communal emergency locker contains field supplies and one spare oxygen regulator."),
        Fact(fact_id="aid_setback", role="recovery_miss", text="The station loses its sterile seal before treatment can finish. This source of aid is lost."),
        Fact(fact_id="refuge_setback", role="recovery_miss", text="The refuge's shielding fails and the noise drives you out without comfort."),
        Fact(fact_id="locker_setback", role="recovery_miss", text="The locker access freezes. Its supplies remain out of reach."),
        Fact(fact_id="refuge_alarm", role="hearten_complication", text="An alarm interrupts your rest and costs precious time."),
        Fact(fact_id="locker_interlock", role="supply_obstacle", text="The locker interlock must be bypassed by diverting power from the service lights or paying a fitting cost to keep them running."),
    ) if with_recovery else ()
    adventure_facts = (
        Fact(fact_id="maintenance_console", role="scene", text="You can prepare a route using the maintenance console before entering the lab."),
        Fact(fact_id="relay_panel", role="scene", text="The relay panel offers a separate chance to protect the lab connection."),
        Fact(fact_id="relay_setback", role="adventure_setback", text="The panel shorts. The secondary lab connection is cut."),
        Fact(fact_id="station_keeper", role="scene", text="The keeper controls terminal access and wants to protect the crew's work."),
        Fact(fact_id="crew_credit", role="scene", text="Evidence of the crew's contribution gives you leverage with the keeper."),
        Fact(fact_id="gear_pouch", role="scene", text="Your old diagnostic pouch may still contain a compatible cable."),
        Fact(fact_id="console_setback", role="adventure_setback", text="The preparation trips a relay. You lose the maintenance shortcut."),
        Fact(fact_id="keeper_refusal", role="adventure_setback", text="The keeper refuses and locks the staff entrance."),
        Fact(fact_id="cable_absence", role="adventure_setback", text="The cable is missing and the opened pouch spills across the passage."),
    ) if with_adventure else ()
    return CampaignState(
        campaign_id=campaign_id, threshold_context=threshold_context,
        character=Character(
            character_id=character_id, edge=2, heart=2, iron=1, shadow=1, wits=3,
            conditions=Conditions(), momentum=Momentum(2),
            assets=(AssetOwnership(asset_id="starforged/assets/path/tech",
                                   enabled_abilities=(TECH_START,)),) if with_tech else (),
        ),
        facts=(
            Fact(fact_id="terminal", role="scene", text="A powered research terminal stands at the lab entrance."),
            Fact(fact_id="archive_index", role="clue", text="The archive index identifies cabinet R4 as the point of access."),
            Fact(fact_id="purge_warning", role="complication", text="The archive is scheduled to purge before the next shift."),
            Fact(fact_id="sealed_transfer", role="threat", text="The terminal records a transfer of the required data to a sealed section. The terminal route can no longer recover it."),
            *access_facts,
            *recovery_facts,
            *adventure_facts,
        ),
        known_fact_ids=("terminal", *(fact.fact_id for fact in (*access_facts, *recovery_facts, *adventure_facts) if fact.role == "scene")),
        hatch_access="jammed" if with_access else None,
        active_track=ActiveTrack(track_id="research_vow", track=ProgressTrack(Rank.FORMIDABLE, 8))
        if with_access else None,
        recovery_site=RecoverySite() if with_recovery else None,
        adventure_site=AdventureSite() if with_adventure else None,
    )
