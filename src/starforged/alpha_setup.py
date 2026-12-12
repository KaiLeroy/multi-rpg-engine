"""Open campaign setup and pinned oracle draws independent of player actions."""

from collections.abc import Callable
from random import SystemRandom
import re
from typing import Literal
from uuid import uuid4

from .alpha_state import AlphaState, OracleSeed
from .rules.action_roll import _roll_die
from .rules.conditions import Conditions
from .rules.momentum import Momentum
from .rules.oracle import roll_percentile
from .rules.progress import ProgressTrack, Rank
from .rules.reference import ReferenceRepository
from .turn import AssetOwnership, CampaignState, Character, Vow
from .world import Approach, Entity, EntityId, Property, Text, WorldRecord, WorldState


STARSHIP = "starforged/assets/command_vehicle/starship"
TECH = "starforged/assets/path/tech"
EXPLORER = "starforged/assets/path/explorer"
WEAPON_MASTER = "starforged/assets/path/weapon_master"
SCAVENGER = "starforged/assets/path/scavenger"
PLAYABLE_ASSETS = (TECH, EXPLORER, WEAPON_MASTER, SCAVENGER)
STATS = ("edge", "heart", "iron", "shadow", "wits")

# Scene prompts are selected by the engine, independently of the player request.
_CONTEXTS = {
    "opening": ("campaign_launch/sector_trouble", "campaign_launch/inciting_incident",
                "space/stellar_object", "settlements/first_look", "characters/role"),
    "settlement": ("settlements/first_look", "settlements/trouble", "characters/role", "factions/type"),
    "planet": ("planets/class", "core/descriptor", "core/focus", "creatures/first_look"),
    "derelict": ("derelicts/condition", "derelicts/outer_first_look", "core/theme"),
    "vault": ("vaults/form", "vaults/material", "core/descriptor"),
    "space": ("space/stellar_object", "space/opportunity", "space/peril"),
}
type SceneKind = Literal["settlement", "planet", "derelict", "vault", "space"]


class TruthSelection(WorldRecord):
    truth_id: EntityId
    option: int | None = None
    custom: Text | None = None


class CampaignSetup(WorldRecord):
    name: Text
    background: Text
    stats: dict[Approach, int]
    truths: tuple[TruthSelection, ...]
    assets: tuple[EntityId, ...]
    background_vow: Text
    starting_vow: Text


def draw_scene(reference: ReferenceRepository, kind: str, dice: Callable[[int], int] = _roll_die):
    seeds = []
    for source in _CONTEXTS[kind]:
        table_id = "starforged/oracles/" + source
        roll = roll_percentile(dice_source=dice)
        row = reference.percentile_row(table_id, roll.value)
        links = tuple(item["oracle"] for item in row.get("oracle_rolls", ()) if item.get("oracle"))
        related = tuple(dict.fromkeys((*links, *re.findall(r"\(id:([^)]+)\)", row["text"]))))
        seeds.append(OracleSeed(table_id=table_id, roll=roll, text=row["text"], second=row.get("text2"),
                                related=related))
    return tuple(seeds)


def owned(reference: ReferenceRepository, asset_id: str) -> AssetOwnership:
    asset = reference.get(asset_id, expected_type="asset")
    return AssetOwnership(asset_id=asset_id, enabled_abilities=tuple(
        ability["_id"] for ability in asset["abilities"] if ability["enabled"]
    ))


def setup_options(reference: ReferenceRepository) -> dict:
    random = SystemRandom()
    stats = [3, 2, 2, 1, 1]
    random.shuffle(stats)
    return {"stats": dict(zip(STATS, stats, strict=True)),
            "truths": [{"id": record["_id"], "name": record["name"],
                        "options": [option["summary"] for option in record["options"]],
                        "suggested": random.randrange(len(record["options"]))} for record in reference.truths()],
            "assets": [{"id": asset_id, "name": reference.get(asset_id)["name"],
                        "abilities": [ability["text"] for ability in reference.get(asset_id)["abilities"]]}
                       for asset_id in PLAYABLE_ASSETS]}


def new_campaign(campaign_id: str, setup: CampaignSetup, reference: ReferenceRepository) -> CampaignState:
    if set(setup.stats) != set(STATS) or sorted(setup.stats.values()) != [1, 1, 2, 2, 3]:
        raise ValueError("Assign the starting scores 3, 2, 2, 1, 1 to the five stats.")
    if (len(setup.assets) != 3 or len(set(setup.assets)) != 3
        or not set(setup.assets) <= set(PLAYABLE_ASSETS)):
        raise ValueError("Choose three distinct available starting paths.")
    records = {record["_id"]: record for record in reference.truths()}
    if len(setup.truths) != len(records) or {choice.truth_id for choice in setup.truths} != records.keys():
        raise ValueError("Choose one truth for each Forge category.")
    truths = []
    for choice in setup.truths:
        options = records[choice.truth_id]["options"]
        if choice.custom and choice.option is None:
            text = choice.custom
        elif choice.custom is None and choice.option is not None and 0 <= choice.option < len(options):
            text = options[choice.option]["summary"]
        else:
            raise ValueError("Each truth needs one official selection or one custom premise.")
        truths.append((choice.truth_id, text))
    origin = f"place/{uuid4().hex}"
    draws = draw_scene(reference, "opening")
    # These public prompts anchor the launch. The location's first visit can elaborate them via AI.
    name = "Survey point " + origin[-6:].upper()
    location = Entity(entity_id=origin, kind="location", name=name,
                      description=f"{draws[2].text}. First look: {draws[3].text}."[:500],
                      properties=(Property(key="region_kind", value="settlement"),))
    ship = Entity(entity_id="command_ship", kind="vehicle", name="Command starship",
                  description="Your armed, multipurpose interstellar ship.", holder="traveler")
    return CampaignState(
        campaign_id=campaign_id, facts=(), known_fact_ids=(),
        character=Character(character_id="traveler", **setup.stats, conditions=Conditions(), momentum=Momentum(2),
                            assets=tuple(owned(reference, asset_id) for asset_id in (STARSHIP, *setup.assets))),
        world=WorldState(character_id="traveler", location_id=origin, entities=(location, ship)),
        alpha=AlphaState(name=setup.name, background=setup.background, truths=tuple(truths),
                         sector=f"Sector {origin[-6:].upper()}", situation=draws[1].text[:500],
                         seeds=((origin, draws),)),
        vows=(Vow(vow_id="background_vow", promise=setup.background_vow, status="active",
                  track=ProgressTrack(Rank.EPIC)),
              Vow(vow_id="starting_vow", promise=setup.starting_vow, status="active",
                  track=ProgressTrack(Rank.DANGEROUS))),
    )
