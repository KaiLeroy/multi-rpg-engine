"""Canonical world records, separate player knowledge, and typed proposals."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .rules.oracle import Odds, PercentileRoll, resolve_yes_no

type EntityId = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_/-]+$")]
type Text = Annotated[str, StringConstraints(min_length=1, max_length=500)]
type Value = bool | Text
type Approach = Literal["edge", "heart", "iron", "shadow", "wits"]
type WorldMoveId = Literal[
    "starforged/moves/adventure/face_danger", "starforged/moves/adventure/gather_information",
    "starforged/moves/adventure/secure_an_advantage", "starforged/moves/adventure/compel",
    "starforged/moves/adventure/check_your_gear",
]
type CoreTable = Literal["starforged/oracles/core/action", "starforged/oracles/core/theme",
                         "starforged/oracles/core/descriptor", "starforged/oracles/core/focus"]


class WorldRecord(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", revalidate_instances="always")


class Property(WorldRecord):
    key: EntityId
    value: Value
    public: bool = True


class Entity(WorldRecord):
    entity_id: EntityId
    kind: Literal["location", "npc", "object", "organization", "vehicle"]
    name: Text
    description: Text
    holder: EntityId | None = None
    # An access object connects two locations. A control or document may refer
    # to a second entity without owning or containing it.
    connects: tuple[EntityId, EntityId] | None = None
    linked_to: EntityId | None = None
    properties: tuple[Property, ...] = ()
    hidden: bool = False

    @model_validator(mode="after")
    def check_shape(self) -> "Entity":
        if (self.kind in {"npc", "object", "vehicle"}) != (self.holder is not None):
            raise ValueError("Movable entities require exactly one holder")
        if self.connects and (self.kind != "object" or self.connects[0] == self.connects[1]):
            raise ValueError("An access object must connect distinct places")
        if len({prop.key for prop in self.properties}) != len(self.properties):
            raise ValueError("Entity properties must have unique meanings")
        return self

    def value(self, key: str) -> Value | None:
        return next((prop.value for prop in self.properties if prop.key == key), None)


class Observation(WorldRecord):
    entity_id: EntityId
    kind: Literal["location", "npc", "object", "organization", "vehicle"]
    name: Text
    description: Text
    holder: EntityId | None = None
    properties: tuple[Property, ...] = ()
    source: EntityId


class Testimony(WorldRecord):
    speaker: EntityId
    statement: Text
    source: EntityId


class Incidental(WorldRecord):
    """An established description and baseline, awaiting a consequential use."""
    entity: Entity


class Question(WorldRecord):
    question_id: EntityId
    target_id: EntityId
    property_key: EntityId
    prompt: Text
    odds: Odds | None = None
    table_id: EntityId | None = None

    @model_validator(mode="after")
    def check_oracle(self) -> "Question":
        if (self.odds is None) == (self.table_id is None):
            raise ValueError("Choose official odds or a supported core table")
        return self


class OracleCheckpoint(WorldRecord):
    question: Question
    action_id: EntityId
    oracle_id: EntityId
    roll: PercentileRoll | None = None
    answer: Text | None = None

    @model_validator(mode="after")
    def check_result(self) -> "OracleCheckpoint":
        expected_id = self.question.table_id or f"starforged/oracles/moves/ask_the_oracle/{self.question.odds.value}"
        if self.oracle_id != expected_id:
            raise ValueError("Oracle checkpoint must preserve the selected table")
        if (self.roll is None) != (self.answer is None):
            raise ValueError("Oracle draw and result must commit together")
        if self.roll and self.question.odds and resolve_yes_no(self.question.odds, self.roll).answer != self.answer:
            raise ValueError("Oracle answer must match its recorded dice")
        return self


class Objective(WorldRecord):
    vow_id: EntityId
    item_id: EntityId
    promise: Text
    milestones: tuple[EntityId, ...] = ()


class WorldState(WorldRecord):
    character_id: EntityId
    location_id: EntityId
    entities: tuple[Entity, ...]
    observations: tuple[Observation, ...] = ()
    testimony: tuple[Testimony, ...] = ()
    generated: tuple[EntityId, ...] = ()
    incidental: tuple[Incidental, ...] = ()
    absent: tuple[EntityId, ...] = ()
    gear_slots: tuple[Entity, ...] = ()
    questions: tuple[Question, ...] = ()
    resolved_questions: tuple[EntityId, ...] = ()
    oracle: OracleCheckpoint | None = None
    objective: Objective | None = None
    evidence: tuple[EntityId, ...] = ()
    attempts: tuple["Attempt", ...] = ()

    @model_validator(mode="after")
    def check_links(self) -> "WorldState":
        records = (*self.entities, *(detail.entity for detail in self.incidental), *self.gear_slots)
        entities = {entity.entity_id: entity for entity in records}
        live = {entity.entity_id for entity in self.entities}
        incidental_ids = {detail.entity.entity_id for detail in self.incidental}
        if len(entities) != len(records) or self.character_id in entities or live.intersection(self.absent):
            raise ValueError("Duplicate or contradictory world identity")
        places = {entity.entity_id for entity in self.entities if entity.kind == "location"}
        if self.location_id not in places or not set(self.generated) <= places:
            raise ValueError("World location must reference an established place")
        if len({item.entity_id for item in self.observations}) != len(self.observations):
            raise ValueError("World observations must have unique IDs")
        if any(item.entity_id not in live | incidental_ids for item in self.observations):
            raise ValueError("World observation must reference an established entity or detail")
        if any(item.speaker not in live or entities[item.speaker].kind != "npc" for item in self.testimony):
            raise ValueError("Testimony must identify an established NPC")
        if not all(entity.kind == "object" and entity.holder == self.character_id for entity in self.gear_slots):
            raise ValueError("Uncertain gear must describe plausible character equipment")
        for entity in records:
            if entity.connects and (not set(entity.connects) <= places or entity.holder not in entity.connects):
                raise ValueError("Access must link established locations")
            if entity.linked_to and (entity.linked_to not in live or entity.linked_to == entity.entity_id):
                raise ValueError("Entity link must resolve to a different established entity")
            holder = entity.holder
            seen = {entity.entity_id}
            while holder is not None and holder != self.character_id:
                if holder in seen or holder not in live:
                    raise ValueError("Invalid or cyclic containment")
                container = entities[holder]
                if container.kind not in {"location", "npc", "object", "vehicle"}:
                    raise ValueError("Entity holder cannot contain objects or people")
                if entity.kind == "npc" and container.kind != "location":
                    raise ValueError("An NPC must occupy a location")
                seen.add(holder)
                holder = container.holder
        questions = {question.question_id: question for question in self.questions}
        slots = {(question.target_id, question.property_key) for question in self.questions}
        if len(questions) != len(self.questions) or len(slots) != len(questions) or any(
            question.target_id not in live for question in self.questions
        ):
            raise ValueError("Oracle questions must identify unique established targets and slots")
        if not set(self.resolved_questions) <= questions.keys() or (
            self.oracle and (questions.get(self.oracle.question.question_id) != self.oracle.question
                             or self.oracle.question.question_id in self.resolved_questions)
        ):
            raise ValueError("Invalid oracle continuation")
        for question in self.questions:
            established = entities[question.target_id].value(question.property_key) is not None
            if established != (question.question_id in self.resolved_questions):
                raise ValueError("Oracle findings must agree with canonical state")
        if self.objective and (self.objective.item_id not in live or entities[self.objective.item_id].kind != "object"):
            raise ValueError("Quest objective must identify an established object")
        for values in (self.generated, self.absent, self.resolved_questions, self.evidence):
            if len(set(values)) != len(values):
                raise ValueError("Duplicate world evidence or identity")
        return self

    def get(self, entity_id: str) -> Entity | None:
        return next((entity for entity in self.entities if entity.entity_id == entity_id), None)


class WorldView(WorldRecord):
    location_id: EntityId
    observations: tuple[Observation, ...]
    testimony: tuple[Testimony, ...]
    owned: tuple[EntityId, ...]
    absent: tuple[EntityId, ...]
    oracle: OracleCheckpoint | None = None


class GenerationContext(WorldRecord):
    place: Entity
    occupants: tuple[Entity, ...]
    established: tuple[Entity, ...]
    recent: tuple[Observation, ...]
    oracle_prompts: tuple[Text, ...] = ()


class GenerateScene(WorldRecord):
    kind: Literal["generate_scene"] = "generate_scene"
    location_id: EntityId
    entities: tuple[Entity, ...] = ()
    incidental: tuple[Incidental, ...] = ()
    destinations: tuple[Entity, ...] = Field(default=(), exclude_if=lambda value: not value)


class WorldObserve(WorldRecord):
    kind: Literal["world_observe"] = "world_observe"
    target_id: EntityId | None = None


class Travel(WorldRecord):
    kind: Literal["travel"] = "travel"
    access_id: EntityId
    destination_id: EntityId


class Interact(WorldRecord):
    kind: Literal["interact"] = "interact"
    intent: Literal["open", "take", "offer", "brace", "read", "talk", "repair"]
    target_id: EntityId
    with_id: EntityId | None = None

    @model_validator(mode="after")
    def check_intent(self) -> "Interact":
        if (self.with_id is not None) != (self.intent in {"offer", "brace", "repair"}):
            raise ValueError("This interaction requires exactly its contextual counterpart")
        return self


class Ground(WorldRecord):
    entity_id: EntityId
    property_key: EntityId
    expected: Value


class Transfer(WorldRecord):
    kind: Literal["transfer"] = "transfer"
    target_id: EntityId
    from_holder: EntityId
    to_holder: EntityId


class Attach(WorldRecord):
    kind: Literal["attach"] = "attach"
    target_id: EntityId
    host_id: EntityId


class ChangeProperty(WorldRecord):
    kind: Literal["change_property"] = "change_property"
    target_id: EntityId
    property_key: Literal["open", "powered", "damaged", "shielded", "stabilized"]
    expected: bool
    value: bool


class Reveal(WorldRecord):
    kind: Literal["reveal"] = "reveal"
    source_id: EntityId


class RecordClaim(WorldRecord):
    kind: Literal["record_claim"] = "record_claim"
    speaker_id: EntityId
    statement: Text


class CommitAccess(WorldRecord):
    kind: Literal["commit_access"] = "commit_access"
    speaker_id: EntityId
    access_id: EntityId


type Transition = Annotated[
    Transfer | Attach | ChangeProperty | Reveal | RecordClaim | CommitAccess, Field(discriminator="kind"),
]


class WorldPlan(WorldRecord):
    kind: Literal["world_plan"] = "world_plan"
    intent: Text
    grounds: Annotated[tuple[Ground, ...], Field(min_length=1, max_length=6)]
    steps: Annotated[tuple[Transition, ...], Field(min_length=1, max_length=64)]


class Deal(WorldRecord):
    terms: Text
    demand: WorldPlan | None = None
    benefit: WorldPlan | None = None


class WorldMove(WorldRecord):
    kind: Literal["world_move"] = "world_move"
    move_id: WorldMoveId
    target_id: EntityId
    approach: Approach | None = None
    intent: Text
    method: Literal["configure", "optimize", "hack", "disrupt", "investigate", "bargain",
                    "face_risk", "check_personal_gear"] | None = None
    grounds: Annotated[tuple[Ground, ...], Field(max_length=6)] = ()
    stakes: Text | None = None
    means_id: EntityId | None = None
    gear_candidate: Entity | None = None


class AskWorld(WorldRecord):
    kind: Literal["ask_world"] = "ask_world"
    question_id: EntityId
    question: Question | None = None
    reason: Text | None = None

    @model_validator(mode="after")
    def check_dynamic(self) -> "AskWorld":
        if (self.question is None) != (self.reason is None) or (
            self.question is not None and self.question.question_id != self.question_id
        ):
            raise ValueError("A new oracle question requires matching identity and grounds")
        return self


class WorldQuest(WorldRecord):
    kind: Literal["world_quest"] = "world_quest"
    intent: Literal["swear", "milestone", "fulfill", "clear_entry", "forsake"]
    evidence_id: EntityId | None = None
    vow_id: EntityId | None = Field(default=None, exclude_if=lambda value: value is None)
    promise: Text | None = Field(default=None, exclude_if=lambda value: value is None)
    rank: Literal["troublesome", "dangerous", "formidable", "extreme", "epic"] | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def check_entry(self) -> "WorldQuest":
        if ((self.intent in {"milestone", "clear_entry"} and not self.evidence_id)
            or (self.evidence_id and self.intent not in {"milestone", "clear_entry", "fulfill"})):
            raise ValueError("This quest action requires exactly its evidence")
        if (self.promise is None) != (self.rank is None) or (self.promise and self.intent != "swear"):
            raise ValueError("An open oath supplies a promise and rank together")
        return self


class SeedScene(WorldRecord):
    kind: Literal["seed_scene"] = "seed_scene"


class AlphaAction(WorldRecord):
    kind: Literal["alpha_action"] = "alpha_action"
    move_id: EntityId
    reason: Text
    target_id: EntityId | None = None
    approach: Approach | None = None
    rank: Literal["troublesome", "dangerous", "formidable", "extreme", "epic"] | None = None
    objective: Text | None = None
    ability_id: EntityId | None = None
    choice: EntityId | None = None
    grounds: tuple[Ground, ...] = ()
    setback: WorldPlan | None = None


class Attempt(WorldRecord):
    proposal: WorldMove
    context: tuple[Entity, ...]


type WorldProposal = GenerateScene | WorldObserve | Travel | Interact | WorldMove | AskWorld | WorldQuest | WorldPlan


def eligible_tech(world: WorldState, proposal: WorldMove) -> bool:
    target = world.get(proposal.target_id)
    return bool(
        proposal.move_id == "starforged/moves/adventure/secure_an_advantage"
        and ((proposal.method is None and proposal.intent == "configure")
             or proposal.method in {"configure", "optimize", "hack", "disrupt"})
        and target and target.value("electronic") is True
    )


class WorldResolution(WorldRecord):
    proposal: WorldMove
    base: Annotated[int, Field(ge=0, le=5)]
    choices: tuple[Literal["momentum", "next_roll_add", "accept", "decline",
                           "sacrifice_resources", "lose_momentum"], ...] = ()
    selected: Literal["momentum", "next_roll_add", "accept", "decline",
                      "sacrifice_resources", "lose_momentum"] | None = None
    counteroffer: Text | None = None
    deal: Deal | None = None
    consequence: Text | None = None


class EntityChange(WorldRecord):
    before: Entity | None = None
    after: Entity | None = None


class WorldDelta(WorldRecord):
    location_before: EntityId
    location_after: EntityId
    entities: tuple[EntityChange, ...]
    promoted: tuple[EntityId, ...]
    generated: tuple[EntityId, ...]
    absent: tuple[EntityId, ...]
    cleared_absences: tuple[EntityId, ...] = ()
    evidence: tuple[EntityId, ...]
    oracle_before: OracleCheckpoint | None = None
    oracle_after: OracleCheckpoint | None = None
