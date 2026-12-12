"""Bounded Silent Station fiction and scripted generation/adjudication."""

from .rules.oracle import Odds
from .turn import (
    CHECK_GEAR, COMPEL, FACE_DANGER, GATHER_INFORMATION, SECURE_ADVANTAGE, CampaignState, research_fixture,
)
from .world import (
    AskWorld, Entity, GenerateScene, GenerationContext, Incidental, Interact, Objective, Property,
    Question, Travel, WorldMove, WorldObserve, WorldProposal, WorldQuest, WorldState, WorldView,
)


def properties(**values: str | bool) -> tuple[Property, ...]:
    return tuple(Property(key=key, value=value) for key, value in values.items())


def place(entity_id: str, name: str, description: str, **values: str | bool) -> Entity:
    return Entity(entity_id=entity_id, kind="location", name=name, description=description,
                  properties=properties(**values))


def item(entity_id: str, holder: str, name: str, description: str, **values: str | bool) -> Entity:
    return Entity(entity_id=entity_id, holder=holder, kind="object", name=name, description=description,
                  properties=properties(**values))


def passage(entity_id: str, start: str, end: str, name: str, description: str,
            *, linked_to: str | None = None, **values: str | bool) -> Entity:
    return item(entity_id, start, name, description, **values).model_copy(update={
        "connects": (start, end), "linked_to": linked_to,
    })


def silent_station(campaign_id: str, character_id: str = "prospector") -> CampaignState:
    pcs = research_fixture(campaign_id, character_id, with_tech=True)
    keeper = Entity(
        entity_id="keeper", kind="npc", holder="service", name="Station keeper",
        description="The keeper is repairing an evacuation beacon in the service bay.",
        properties=(*properties(needs_material="conductive", requires_acknowledgment=True),
                    Property(key="testimony", value="I think the archive was completely erased.", public=False),
                    Property(key="motive", value="Keep the outgoing evacuation beacon transmitting.", public=False)),
    )
    cartridge = item("cartridge", "archive", "Research cartridge", "An intact removable research copy.",
                     portable=True).model_copy(update={"hidden": True,
                         "properties": (*properties(portable=True), Property(
                             key="restricted_contents", value="Original survey credentials", public=False))})
    world = WorldState(
        character_id=character_id, location_id="dock",
        entities=(
            place("dock", "Dock", "A shuttered arrival deck joins the station's central corridor.",
                  purpose="arrival", technology="standard power", history="evacuation", condition="standby"),
            place("lab", "Laboratory", "Diagnostic benches overlook the archive access.",
                  purpose="research", technology="isolated electronics", history="abrupt shutdown", condition="partial power"),
            place("service", "Service bay", "An open maintenance bay connects to the archive's staff entrance.",
                  purpose="maintenance", technology="manual and electronic", history="crew repairs", condition="occupied"),
            place("archive", "Archive", "Cold racks surround the archival reader.",
                  purpose="records", technology="removable media", history="interrupted backup", condition="cold"),
            passage("dock_walk", "dock", "lab", "Dock passage", "An open connecting passage.", open=True),
            passage("service_catwalk", "dock", "service", "Service catwalk",
                    "An exposed, unsteady catwalk reaches the repair bay.", open=True, hazardous=True, braceable=True),
            passage("service_walk", "lab", "service", "Service passage", "The route to the service bay.", open=True),
            passage("archive_hatch", "lab", "archive", "Archive hatch", "A closed electronic hatch.",
                    open=False, locked=True),
            passage("staff_hatch", "service", "archive", "Staff shutter", "A locked staff entrance.",
                    linked_to="keeper", open=False, locked=True),
            keeper, cartridge,
        ),
        objective=Objective(vow_id="station_research", item_id="cartridge",
                            promise="Recover the station's research data.",
                            milestones=("lab_console", "keeper", "reader", "cartridge")),
        gear_slots=(
            item("field_lamp", character_id, "Field lamp", "A compact lamp for dark workspaces.", portable=True),
        ),
        questions=(Question(
            question_id="keeper_log", target_id="keeper", property_key="beacon_log_intact",
            prompt="Did the keeper keep a usable beacon log during the evacuation?", odds=Odds.LIKELY,
        ), Question(
            question_id="archive_traces", target_id="archive", property_key="residual_trace",
            prompt="What trace did the interrupted backup leave?", table_id="starforged/oracles/core/descriptor",
        )),
    )
    return pcs.model_copy(update={"world": world, "facts": (), "known_fact_ids": (), "adventure_site": None})


def generate_station(context: GenerationContext) -> GenerateScene:
    """Derive the bounded mock scene from place context, with no player intent."""
    location = context.place.entity_id
    purpose = context.place.value("purpose")
    entities, incidental = (), ()
    if purpose == "arrival" and context.place.value("condition") == "standby":
        entities = (item("berth_console", location, "Berth console",
                         "A live diagnostic panel controls the dock's service connection.",
                         electronic=True, energized=True, powered=False, readable=True,
                         socket="service_jack"),
                    item("repair_pouch", location, "Repair pouch", "A portable station pouch for small repair supplies.",
                         portable=True, gear_class="repair"),)
        incidental = (Incidental(entity=item(
            "dock_brace", location, "Packing brace", "A rigid shipping brace lies beside an empty rack.",
            portable=True, rigid=True, material="composite",
        )), Incidental(entity=item(
            "dock_jumper", location, "Service jumper", "A conductive jumper fits standard service jacks.",
            portable=True, conductive=True, fitting="service_jack",
        )))
    elif purpose == "research" and context.place.value("technology") == "isolated electronics":
        entities = (
            item("lab_console", location, "Lab console", "The live console links to the archive hatch.",
                 electronic=True, energized=True, powered=False, readable=True, serviceable=True,
                 damaged=False, shielded=False, shieldable=True, socket="lab_hood").model_copy(update={"linked_to": "archive_hatch"}),
            item("isolated_console", location, "Isolated console", "A similar console is disconnected at its feed.",
                 electronic=True, energized=False, powered=False, readable=True, socket="test_fixture"),
        )
        incidental = (Incidental(entity=item(
            "spare_fuse", location, "Spare fuse", "A labeled replacement fuse rests beside the diagnostic bench.",
            portable=True, spare_fuse=True, material="conductive",
        )), Incidental(entity=item(
            "blackout_hood", location, "Blackout hood", "An opaque hood is shaped to fit the live console.",
            portable=True, opaque=True, fitting="lab_hood",
        )))
    elif purpose == "maintenance" and any(npc.value("needs_material") == "conductive" for npc in context.occupants):
        entities = (item("diagnostics", location, "Beacon tester", "A fixed tester displays the outgoing signal.",
                         readable=True, electronic=True, energized=True, powered=True),
                    item("bench_lamp", location, "Bench lamp", "A charged portable lamp rests on its docking bracket.",
                         portable=True, supplies_gear="field_lamp"),)
        incidental = (Incidental(entity=item(
            "service_spool", location, "Wire spool", "A partial spool of conductive wire sits by the repair bench.",
            material="conductive", portable=True,
        )),)
    elif purpose == "records" and context.place.value("history") == "interrupted backup":
        entities = (item("reader", location, "Archival reader", "The reader holds an incomplete backup index.",
                         investigable=True, readable=True).model_copy(update={"linked_to": "cartridge"}),)
    return GenerateScene(location_id=location, entities=entities, incidental=incidental)


def propose_station(text: str, view: WorldView) -> WorldProposal | None:
    """A deliberately small mock phrase map, separate from world and move rules."""
    text = text.strip().casefold().rstrip(".!?")
    if text in {"look", "look around", "survey the room", "what can i see", "inspect my surroundings"}:
        return WorldObserve()
    quests = {
        "i swear to recover the research": WorldQuest(intent="swear"),
        "mark the console breakthrough": WorldQuest(intent="milestone", evidence_id="lab_console"),
        "mark the keeper's help": WorldQuest(intent="milestone", evidence_id="keeper"),
        "mark finding the archive copy": WorldQuest(intent="milestone", evidence_id="reader"),
        "mark securing the research": WorldQuest(intent="milestone", evidence_id="cartridge"),
        "clear the oath obstacle": WorldQuest(intent="clear_entry", evidence_id="reader"),
        "fulfill my vow": WorldQuest(intent="fulfill"),
        "forsake my vow": WorldQuest(intent="forsake"),
    }
    if text in quests:
        return quests[text]
    actions = {
        "head to the lab": Travel(access_id="dock_walk", destination_id="lab"),
        "walk into the laboratory": Travel(access_id="dock_walk", destination_id="lab"),
        "return to the dock": Travel(access_id="dock_walk", destination_id="dock"),
        "take the catwalk to the service bay": Travel(access_id="service_catwalk", destination_id="service"),
        "visit the service bay": Travel(access_id="service_walk", destination_id="service"),
        "return to the lab": Travel(access_id="service_walk", destination_id="lab"),
        "enter the archive through the lab hatch": Travel(access_id="archive_hatch", destination_id="archive"),
        "enter the archive through the staff shutter": Travel(access_id="staff_hatch", destination_id="archive"),
        "open the archive hatch": Interact(intent="open", target_id="archive_hatch"),
        "open the staff shutter": Interact(intent="open", target_id="staff_hatch"),
        "read the lab console": Interact(intent="read", target_id="lab_console"),
        "take the packing brace": Interact(intent="take", target_id="dock_brace"),
        "take the spare fuse": Interact(intent="take", target_id="spare_fuse"),
        "replace the damaged fuse": Interact(intent="repair", target_id="lab_console", with_id="spare_fuse"),
        "take the bench lamp": Interact(intent="take", target_id="bench_lamp"),
        "take the wire spool": Interact(intent="take", target_id="service_spool"),
        "offer the fuse to the keeper": Interact(intent="offer", target_id="spare_fuse", with_id="keeper"),
        "offer the wire to the keeper": Interact(intent="offer", target_id="service_spool", with_id="keeper"),
        "ask the keeper about the archive": Interact(intent="talk", target_id="keeper"),
        "secure the research cartridge": Interact(intent="take", target_id="cartridge"),
        "is there a usable beacon log": AskWorld(question_id="keeper_log"),
        "what trace did the backup leave": AskWorld(question_id="archive_traces"),
        "reconfigure the berth console": WorldMove(move_id=SECURE_ADVANTAGE, target_id="berth_console",
                                                    intent="configure", approach="wits"),
        "reconfigure the lab console": WorldMove(move_id=SECURE_ADVANTAGE, target_id="lab_console",
                                                   intent="configure", approach="wits"),
        "reconfigure the isolated console": WorldMove(move_id=SECURE_ADVANTAGE, target_id="isolated_console",
                                                        intent="configure", approach="wits"),
        "persuade the keeper to grant access": WorldMove(move_id=COMPEL, target_id="keeper",
                         intent="request_access", approach="heart", means_id="service_spool"),
        "search the archival index": WorldMove(move_id=GATHER_INFORMATION, target_id="reader", intent="study"),
        "check my gear for a lamp": WorldMove(move_id=CHECK_GEAR, target_id="field_lamp", intent="find_gear"),
        "cross the exposed passage": WorldMove(move_id=FACE_DANGER, target_id="service_catwalk",
                                                intent="cross", approach="edge"),
        "brace the passage": Interact(intent="brace", target_id="service_catwalk", with_id="dock_brace"),
    }
    return actions.get(text)
