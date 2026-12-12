"""World transition checks shared by scripted and future provider proposals."""

from .quests import TurnRejected
from .turn import CHECK_GEAR, COMPEL, FACE_DANGER, GATHER_INFORMATION, SECURE_ADVANTAGE
from .world import (
    Attempt, Entity, GenerateScene, GenerationContext, Interact, Observation, Property, Testimony,
    Travel, WorldMove, WorldState, WorldView,
)


def project(world: WorldState) -> WorldView:
    return WorldView(
        location_id=world.location_id, observations=world.observations, testimony=world.testimony,
        owned=tuple(item.entity_id for item in world.observations if item.holder == world.character_id),
        absent=world.absent, oracle=world.oracle,
    )


def _require(world: WorldState, target: str) -> Entity:
    entity = world.get(target)
    if entity is None:
        raise TurnRejected("That entity is not established here")
    return entity


def accessible(world: WorldState, entity: Entity) -> bool:
    if entity.connects:
        return world.location_id in entity.connects
    if entity.kind == "location":
        return entity.entity_id == world.location_id
    holder = entity.holder
    while holder not in {world.location_id, world.character_id, None}:
        container = world.get(holder)
        if (container is None or container.hidden or container.kind == "npc"
            or container.value("open") is not True):
            return False
        holder = container.holder
    return holder is not None


def _seen(world: WorldState, entity: Entity, source: str) -> WorldState:
    known = {record.entity_id for record in world.observations}
    visible_holder = entity.holder if entity.holder in known | {world.location_id, world.character_id} else None
    record = Observation(entity_id=entity.entity_id, kind=entity.kind, name=entity.name,
                         description=entity.description, holder=visible_holder, source=source,
                         properties=tuple(prop for prop in entity.properties if prop.public))
    previous = next((item for item in world.observations if item.entity_id == entity.entity_id), None)
    if previous and previous.model_copy(update={"source": source}) == record:
        return world
    return world.model_copy(update={"observations": (
        *(item for item in world.observations if item.entity_id != entity.entity_id), record,
    )})


def observe(world: WorldState, source: str, target_id: str | None = None) -> WorldState:
    details = tuple(detail.entity for detail in world.incidental)
    candidates = tuple(entity for entity in (*world.entities, *details)
                       if not entity.hidden and accessible(world, entity))
    if target_id is not None:
        candidates = tuple(entity for entity in candidates if entity.entity_id == target_id)
        if not candidates:
            raise TurnRejected("That target is not currently observable")
    for entity in candidates:
        world = _seen(world, entity, source)
    return world


def generation_context(world: WorldState) -> GenerationContext:
    place = _require(world, world.location_id)
    prompts = tuple(
        value for question in world.questions if question.table_id
        if (target := world.get(question.target_id)) is not None
        if isinstance(value := target.value(question.property_key), str)
    )
    return GenerationContext(
        place=place,
        occupants=tuple(entity for entity in world.entities if entity.kind == "npc" and entity.holder == place.entity_id),
        established=tuple(entity for entity in world.entities if accessible(world, entity) and entity.kind != "location"),
        recent=world.observations[-8:], oracle_prompts=prompts[-3:],
    )


def generate(world: WorldState, proposal: GenerateScene, source: str) -> WorldState:
    if proposal.location_id != world.location_id or proposal.location_id in world.generated:
        raise TurnRejected("Generate only the current, previously ungenerated scene")
    new_entities = (*proposal.entities, *(detail.entity for detail in proposal.incidental))
    if any(entity.kind != "object" or entity.holder != world.location_id or entity.connects
           or entity.entity_id in world.absent for entity in new_entities):
        raise TurnRejected("Scene generation requires local, previously undefined objects")
    world = WorldState.model_validate(world.model_copy(update={
        "entities": (*world.entities, *proposal.entities),
        "incidental": (*world.incidental, *proposal.incidental),
        "generated": (*world.generated, proposal.location_id),
    }))
    return observe(world, source)


def update(world: WorldState, entity: Entity, source: str) -> WorldState:
    world = world.model_copy(update={"entities": tuple(
        entity if other.entity_id == entity.entity_id else other for other in world.entities
    )})
    return _seen(world, entity, source) if not entity.hidden and accessible(world, entity) else world


def property_change(world: WorldState, entity: Entity, key: str, value: bool | str, source: str) -> WorldState:
    if entity.value(key) == value:
        raise TurnRejected("The proposed property change has already happened")
    previous = next((prop for prop in entity.properties if prop.key == key), None)
    changed = Property(key=key, value=value, public=previous.public if previous else True)
    return update(world, entity.model_copy(update={"properties": (
        *(prop for prop in entity.properties if prop.key != key), changed,
    )}), source)


def evidence(world: WorldState, entity_id: str) -> WorldState:
    if entity_id not in world.objective.milestones or entity_id in world.evidence:
        return world
    return world.model_copy(update={"evidence": (*world.evidence, entity_id)})


def travel(world: WorldState, proposal: Travel, source: str) -> WorldState:
    door = _require(world, proposal.access_id)
    if (door.hidden or door.connects is None or proposal.destination_id == world.location_id
        or set(door.connects) != {world.location_id, proposal.destination_id} or door.value("open") is not True
        or (door.value("hazardous") is True and not (door.value("braced") or door.value("stabilized")))):
        raise TurnRejected("There is no open connection to that destination")
    return observe(world.model_copy(update={"location_id": proposal.destination_id}), source)


def _can_release(world: WorldState, target: Entity) -> bool:
    if target.value("bolted") is True or target.value("obstructed") is True:
        return False
    if target.value("locked") is not True:
        return True
    linked = world.get(target.linked_to) if target.linked_to else None
    return bool((linked and linked.value("commitment") == "access") or any(
        candidate.linked_to == target.entity_id and candidate.value("powered") is True
        for candidate in world.entities
    ))


def interact(world: WorldState, proposal: Interact, source: str) -> WorldState:
    target = world.get(proposal.target_id)
    if target is None:
        detail = next((record for record in world.incidental
                       if record.entity.entity_id == proposal.target_id), None)
        if detail is None or proposal.intent != "take" or detail.entity.hidden or not accessible(world, detail.entity):
            raise TurnRejected("No established accessible object answers that request")
        target = detail.entity
        world = world.model_copy(update={
            "entities": (*world.entities, target),
            "incidental": tuple(record for record in world.incidental if record != detail),
        })
    if target.hidden or not accessible(world, target):
        raise TurnRejected("That target is not within reach")
    match proposal.intent:
        case "talk":
            statement = target.value("testimony")
            if target.kind != "npc" or not isinstance(statement, str):
                raise TurnRejected("There is no speaker for that request")
            if any(claim.speaker == target.entity_id and claim.statement == statement for claim in world.testimony):
                return world
            return world.model_copy(update={"testimony": (*world.testimony, Testimony(
                speaker=target.entity_id, statement=statement, source=source,
            ))})
        case "read":
            if target.value("readable") is not True:
                raise TurnRejected("There is no legible writing here")
            return evidence(_seen(world, target, source), target.entity_id) if target.value("reading_evidence") is True else _seen(world, target, source)
        case "open":
            if target.kind != "object" or target.value("open") is None or not _can_release(world, target):
                raise TurnRejected("This access is blocked or cannot be opened directly")
            return observe(property_change(world, target, "open", True, source), source)
        case "take":
            if target.kind != "object" or target.value("portable") is not True or target.holder == world.character_id:
                raise TurnRejected("The object cannot be newly taken")
            # A real object can fill a previously checked inventory slot. Its
            # physical identity remains the one already established in the world.
            slot_id = target.value("supplies_gear")
            if slot_id and any(slot.entity_id == slot_id for slot in world.gear_slots):
                world = world.model_copy(update={
                    "gear_slots": tuple(slot for slot in world.gear_slots if slot.entity_id != slot_id),
                    "absent": tuple(item for item in world.absent if item != slot_id),
                })
            return evidence(update(world, target.model_copy(update={"holder": world.character_id}), source), target.entity_id)
        case "offer":
            recipient = _require(world, proposal.with_id)
            if (target.kind != "object" or target.holder != world.character_id
                or recipient.kind != "npc" or recipient.hidden or not accessible(world, recipient)
                or target.value("material") != recipient.value("needs_material")
                or target.value("material") is None):
                raise TurnRejected("The recipient cannot accept that item here")
            return _seen(update(world, target.model_copy(update={"holder": recipient.entity_id}), source),
                         target.model_copy(update={"holder": recipient.entity_id}), source)
        case "repair":
            part = _require(world, proposal.with_id)
            if (part.holder != world.character_id or part.value("spare_fuse") is not True
                or target.value("serviceable") is not True or target.value("damaged") is not True):
                raise TurnRejected("A held compatible fuse and a serviceable damaged device are required")
            world = property_change(world, target, "damaged", False, source)
            return update(world, part.model_copy(update={"holder": target.entity_id}), source)
        case "brace":
            tool = _require(world, proposal.with_id)
            if (tool.holder != world.character_id or tool.value("rigid") is not True
                or target.value("braceable") is not True or target.value("open") is not True):
                raise TurnRejected("Bracing requires a held rigid object and appropriate open access")
            world = update(world, tool.model_copy(update={"holder": target.entity_id}), source)
            return property_change(world, target, "braced", True, source)
    raise TurnRejected("Unsupported interaction")


def _attempt_context(world: WorldState, target: Entity, means_id: str | None) -> tuple[Entity, ...]:
    ids = {target.entity_id, target.linked_to, means_id}
    # Items already given to an NPC are a changed circumstance even when the
    # person has the same beliefs. Unrelated room changes do not reset a move.
    return tuple(entity.model_copy(update={
        "properties": tuple(prop for prop in entity.properties if prop.key != "refused"),
    }) for entity in world.entities if entity.entity_id in ids or entity.holder == target.entity_id)


def authorize_move(world: WorldState, proposal: WorldMove) -> tuple[WorldState, str]:
    move, intent = proposal.move_id, proposal.intent
    if move == CHECK_GEAR:
        if (intent != "find_gear" or proposal.approach is not None or proposal.means_id is not None
            or proposal.target_id in world.absent or world.get(proposal.target_id)
            or not any(item.entity_id == proposal.target_id for item in world.gear_slots)):
            raise TurnRejected("Gear check requires plausible equipment of uncertain ownership")
        return world, "supply"

    target = _require(world, proposal.target_id)
    if target.hidden or not accessible(world, target) or world.location_id not in world.generated:
        raise TurnRejected("Establish the scene and an accessible target before rolling")
    means = _require(world, proposal.means_id) if proposal.means_id else None
    if means and (means.hidden or (
        not accessible(world, means) and not (move == COMPEL and means.holder == target.entity_id)
    )):
        raise TurnRejected("The proposed means are unavailable")
    if move == SECURE_ADVANTAGE:
        if (intent != "configure" or proposal.approach != "wits" or means or target.kind != "object"
            or target.value("electronic") is not True or target.value("energized") is not True
            or target.value("powered") is not False or target.value("damaged") is True):
            raise TurnRejected("This device cannot be configured under the established conditions")
        stat = "wits"
    elif move == GATHER_INFORMATION:
        linked = world.get(target.linked_to) if target.linked_to else None
        if (intent != "study" or proposal.approach is not None or means or target.kind != "object"
            or target.value("investigable") is not True or linked is None or not linked.hidden):
            raise TurnRejected("Investigation requires an accessible source with uncertain evidence")
        stat = "wits"
    elif move == COMPEL:
        if (intent != "request_access" or target.kind != "npc" or target.value("commitment") == "access"
            or proposal.approach not in {"heart", "iron", "shadow"} or means is None
            or means.holder != target.entity_id or means.value("material") != target.value("needs_material")):
            raise TurnRejected("This request requires a present NPC and established leverage")
        stat = proposal.approach
    else:
        if (intent != "cross" or not target.connects or target.value("open") is not True
            or target.value("hazardous") is not True or target.value("braced") is True
            or target.value("stabilized") is True or not proposal.approach or means):
            raise TurnRejected("This crossing requires an actual unresolved danger")
        stat = proposal.approach
    context = _attempt_context(world, target, proposal.means_id)
    attempt = Attempt(proposal=proposal, context=context)
    if any(earlier.proposal.move_id == move and earlier.proposal.target_id == target.entity_id
           and earlier.context == context for earlier in world.attempts):
        raise TurnRejected("Circumstances have not changed since the previous attempt")
    return world.model_copy(update={"attempts": (*world.attempts, attempt)}), stat


def gear_result(world: WorldState, target_id: str, *, hit: bool, source: str) -> WorldState:
    if hit:
        item = next(item for item in world.gear_slots if item.entity_id == target_id)
        return _seen(world.model_copy(update={
            "entities": (*world.entities, item),
            "gear_slots": tuple(slot for slot in world.gear_slots if slot != item),
        }), item, source)
    return world.model_copy(update={"absent": (*world.absent, target_id)})


def outcome_effect(world: WorldState, proposal: WorldMove, effect: str, source: str) -> WorldState:
    target = _require(world, proposal.target_id)
    if not accessible(world, target) or target.hidden:
        raise TurnRejected("Outcome target changed or is unavailable")
    if effect == "prepare":
        return evidence(property_change(world, target, "powered", True, source), target.entity_id)
    if effect == "discover":
        linked = _require(world, target.linked_to)
        if not linked.hidden or not accessible(world, linked):
            raise TurnRejected("The investigation cannot reveal that target here")
        return evidence(update(world, linked.model_copy(update={"hidden": False}), source), target.entity_id)
    if effect == "agree":
        return evidence(property_change(world, target, "commitment", "access", source), target.entity_id)
    if effect == "stabilize":
        return evidence(property_change(world, target, "stabilized", True, source), target.entity_id)
    if effect == "counteroffer":
        if target.kind != "npc" or target.value("requires_acknowledgment") is not True:
            raise TurnRejected("There is no established counteroffer for this request")
        return world
    if effect == "setback":
        key = {
            SECURE_ADVANTAGE: "damaged", COMPEL: "refused",
            FACE_DANGER: "obstructed", GATHER_INFORMATION: "jammed",
        }[proposal.move_id]
        if key == "obstructed":
            world = property_change(world, target, "open", False, source)
            target = _require(world, target.entity_id)
        if key == "jammed" and target.value("investigable") is True:
            world = property_change(world, target, "investigable", False, source)
            target = _require(world, target.entity_id)
        return property_change(world, target, key, True, source)
    raise TurnRejected("Unsupported world outcome")
