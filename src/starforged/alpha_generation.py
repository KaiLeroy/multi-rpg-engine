"""Interpret committed oracle prompts into local facts with engine-owned identity."""

from typing import Literal

from pydantic import TypeAdapter, ValidationError

from .alpha_setup import SceneKind
from .world import Entity, GenerateScene, Property, Text, WorldRecord


class LocalDraft(WorldRecord):
    kind: Literal["object", "npc", "vehicle"]
    name: Text
    description: Text
    properties: tuple[Property, ...] = ()
    hidden: bool = False


class DestinationDraft(WorldRecord):
    name: Text
    description: Text
    region: SceneKind


class SceneDraft(WorldRecord):
    local: tuple[LocalDraft, ...] = ()
    destinations: tuple[DestinationDraft, ...] = ()


def generate_open(transport, state, context):
    place = context.place.entity_id
    known = {item.name.strip().casefold() for item in state.world.entities}
    known.add(context.place.name.casefold())
    seed = dict(state.alpha.seeds)[place]
    first_scene = not state.world.generated
    for repair in (False, True):
        output = transport.ask("generate", (
            "Interpret committed oracle results into a local situation with actionable, reusable physical facts, "
            "people and plausible nearby destinations. Use only the draft schema. Do not send IDs, links, "
            "a copy of the current place, or repeat established entries. Mark secret properties private. "
            "Open scenes can vary in size. Only propose useful new details. Do not solve a player task."
            + (" The launch needs at least one actionable destination." if first_scene else "")
            + (" The previous draft repeated a name or had conflicting properties. Submit distinct names and unique property keys." if repair else "")
        ), {"place": context.place.model_dump(mode="json"), "established": sorted(known),
            "truths": state.alpha.truths, "sector": state.alpha.sector,
            "situation": state.alpha.situation, "oracle_draws": [item.model_dump(mode="json") for item in seed]},
            TypeAdapter(SceneDraft))
        names = [item.name.strip().casefold() for item in (*output.local, *output.destinations)]
        if (not all(names) or len(names) != len(set(names)) or known.intersection(names)
            or (first_scene and not output.destinations)):
            continue
        try:
            return GenerateScene(
                location_id=place,
                entities=tuple(Entity(entity_id=f"{place}/entity/{index}", holder=place,
                                      **item.model_dump()) for index, item in enumerate(output.local)),
                destinations=tuple(Entity(entity_id=f"{place}/place/{index}", kind="location",
                                          name=item.name, description=item.description,
                                          properties=(Property(key="region_kind", value=item.region),
                                                      Property(key="abandoned", value=item.region == "derelict")))
                                   for index, item in enumerate(output.destinations)),
            )
        except ValidationError:
            continue
    from .live_provider import ProviderError
    raise ProviderError("Scene generation could not establish distinct, consistent local facts. Retry the saved input.")
