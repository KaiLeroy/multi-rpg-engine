import sqlite3
from functools import cache
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from starforged.adjudication import PlayerInput, ScriptedSession, ScriptedStation
from starforged.campaign_store import CampaignStore, OperationConflict, StaleRevision
from starforged.controller import GameplayController, TurnRejected
from starforged.rules.reference import ReferenceRepository
from starforged.silent_station import item, silent_station
from starforged.turn import (
    SECURE_ADVANTAGE, DrawWorldOracle, InterpretWorldOracle, ResolveWorldMove, StartAction,
)
from starforged.web import app
from starforged.world import GenerateScene, Interact, Travel, WorldMove, WorldState
from starforged.world_engine import generation_context, project, property_change
from test_endure import Dice


REFERENCE = Path(__file__).resolve().parents[1] / "data/datasworn"


@cache
def reference():
    return ReferenceRepository(REFERENCE)


class Station:
    def __init__(self, tmp_path, *faces, provider=None, saved=None):
        self.store = CampaignStore(saved or tmp_path / "station.db")
        if saved is None:
            self.store.initialize(silent_station("station"))
        self.dice = Dice(*faces)
        self.provider = provider or ScriptedStation()

    @property
    def engine(self):
        return GameplayController(CampaignStore(self.store.path), dice_source=self.dice,
                                  reference=reference())

    @property
    def session(self):
        return ScriptedSession(self.store, self.engine, self.provider)

    def send(self, text):
        revision = self.store.load().revision
        return self.session.submit(PlayerInput(input_id=f"input{revision}", expected_revision=revision, text=text))

    def proposal(self, proposal):
        revision = self.store.load().revision
        return self.engine.submit(StartAction(operation_id=f"input{revision}", action_id=f"input{revision}",
                                              expected_revision=revision, proposal=proposal))


class GenerationSpy(ScriptedStation):
    def __init__(self):
        self.contexts = []

    def generate(self, context):
        self.contexts.append(context)
        return super().generate(context)


def test_technical_transcript_tech_replacement_and_quest(tmp_path):
    q = Station(tmp_path, 6, 1, 2, 6, 1, 2, 1, 2, 9, 6, 1, 2, 6, 1, 2, 1, 2)
    first = q.send("Look around")
    assert "cartridge" not in first.model_dump_json() and "Original survey credentials" not in first.model_dump_json()
    assert q.send("I swear to recover the research").vows[0].status == "active"
    q.send("Reconfigure the berth console")
    source = q.send("Continue").next_roll_add
    q.send("Walk into the laboratory")
    q.send("Survey the room")
    pending = q.send("Reconfigure the lab console")
    assert pending.stage == "awaiting_tech" and pending.investigation.roll.add_source == source
    assert pending.investigation.roll.tech_add.target_id == "lab_console"
    assert pending.investigation.roll.original.adds == 2 and q.engine.view() == pending
    replacement = q.send("Press luck")
    assert replacement.investigation.tech.replacement.original.adds == 3
    assert replacement.investigation.tech.initial == pending.investigation.roll
    assert not q.store.load().world.get("lab_console").value("powered")
    done = q.send("Continue")
    assert q.store.load().world.get("lab_console").value("powered") is True
    assert done.next_roll_add != source
    q.send("Mark the console breakthrough")
    q.send("Open the archive hatch")
    q.send("Enter the archive through the lab hatch")
    q.send("Look")
    assert "cartridge" not in q.engine.view().world.model_dump_json()
    q.send("Search the archival index")
    q.send("Continue")
    q.send("Mark finding the archive copy")
    q.send("Secure the research cartridge")
    result = q.send("Fulfill my vow")
    assert result.vows[0].status == "fulfilled" and result.quests_legacy.total_ticks == 2
    assert result.world.owned == ("cartridge",) and q.engine.view() == result
    assert "Original survey credentials" not in result.model_dump_json()
    assert q.dice.calls == [6, 10, 10] * 5 + [10, 10]
    assert any(event.world_delta and any(
        part.after and part.after.entity_id == "lab_console" and part.after.value("powered") is True
        for part in event.world_delta.entities
    ) for event in q.store.history())


def test_negotiation_transcript_brace_counteroffer_and_oracle_resume(tmp_path):
    q = Station(tmp_path, 6, 1, 2, 10, 1, 4, 1, 9, 6, 1, 2, 1, 2)
    q.send("Look")
    q.send("I swear to recover the research")
    with pytest.raises(TurnRejected, match="open connection"):
        q.send("Take the catwalk to the service bay")
    q.send("Take the packing brace")
    assert "dock_brace" in q.engine.view().world.owned
    q.send("Brace the passage")
    q.send("Take the catwalk to the service bay")
    q.send("Look")
    claim = q.send("Ask the keeper about the archive")
    assert claim.world.testimony[0].statement.endswith("erased.")
    assert q.store.load().world.get("cartridge").hidden
    assert "motive" not in claim.world.model_dump_json()
    question = q.send("Is there a usable beacon log?")
    assert question.stage == "oracle_question" and question.world.oracle.roll is None
    draw = PlayerInput(input_id="oracle-draw", expected_revision=question.revision, text="continue")
    drawn = q.session.submit(draw)
    assert drawn.world.oracle.answer == "yes" and q.session.submit(draw) == drawn
    with pytest.raises(TurnRejected):
        q.send("Take the wire spool")
    interpreted = q.send("Continue")
    assert interpreted.world.oracle is None
    assert q.store.load().world.get("keeper").value("beacon_log_intact") is True
    with pytest.raises(TurnRejected, match="unresolved question"):
        q.send("Is there a usable beacon log?")
    q.send("Take the wire spool")
    assert q.send("Offer the wire to the keeper").world.owned == ()
    q.send("Persuade the keeper to grant access")
    offer = q.send("Continue")
    assert offer.stage == "awaiting_adventure" and offer.investigation.world_move.counteroffer
    assert q.store.load().world.get("keeper").value("commitment") is None
    q.send("Accept")
    q.send("Mark the keeper's help")
    q.send("Open the staff shutter")
    q.send("Enter the archive through the staff shutter")
    q.send("Look around")
    q.send("Search the archival index")
    q.send("Continue")
    q.send("Mark finding the archive copy")
    q.send("Secure the research cartridge")
    result = q.send("Fulfill my vow")
    assert result.vows[0].status == "fulfilled" and result.world.owned == ("cartridge",)
    assert q.store.load().world.get("lab_console") is None
    assert q.store.load().world.get("dock_brace").holder == "service_catwalk"
    assert q.dice.calls == [6, 10, 10, 10, 10, 6, 10, 10, 6, 10, 10, 10, 10]


def test_generation_context_variety_and_revisit(tmp_path):
    provider = GenerationSpy()
    q = Station(tmp_path, provider=provider)
    q.send("Look")
    q.send("Walk into the laboratory")
    q.send("Look")
    q.send("Visit the service bay")
    q.send("Look")
    q.send("Return to the lab")
    previous = q.store.load().world.entities
    q.send("Look")
    assert q.store.load().world.entities == previous
    assert [context.place.value("purpose") for context in provider.contexts] == ["arrival", "research", "maintenance"]
    arrival, lab, service = provider.contexts
    assert lab.recent and service.occupants[0].entity_id == "keeper"
    assert lab.place.value("technology") == "isolated electronics"
    assert service.place.value("history") == "crew repairs"
    assert not hasattr(arrival, "text")
    world = q.store.load().world
    assert world.get("diagnostics").value("powered") is True
    assert world.get("lab_console").value("serviceable") is True
    assert world.get("lab_console").value("energized") is True
    assert world.get("isolated_console").value("energized") is False
    assert {entry.entity.entity_id for entry in world.incidental} >= {"dock_brace", "spare_fuse", "service_spool"}
    assert q.dice.calls == []


def test_equivalent_saves_produce_different_affordances_from_established_properties(tmp_path):
    q = Station(tmp_path, 1, 8, 9)
    q.send("Look")
    q.send("Walk into the laboratory")
    q.send("Look")
    before = q.store.load().world
    copy = tmp_path / "equivalent.db"
    q.store.backup(copy)
    other = Station(tmp_path, 6, 1, 2, saved=copy)
    q.send("Read the lab console")
    assert q.store.load().world.entities == before.entities and q.dice.calls == []
    with pytest.raises(TurnRejected, match="cannot be configured"):
        q.send("Reconfigure the isolated console")
    assert q.dice.calls == []
    other.send("Reconfigure the lab console")
    other.send("Continue")
    assert other.store.load().world.get("lab_console").value("powered") is True
    assert other.store.load().world.get("isolated_console") == before.get("isolated_console")
    assert q.store.load().world.get("lab_console") == before.get("lab_console")


def test_incidental_fuse_legitimately_changes_retry_feasibility_and_can_be_transferred(tmp_path):
    q = Station(tmp_path, 1, 8, 9, 6, 1, 2)
    q.send("Look")
    q.send("Walk into the laboratory")
    q.send("Look")
    with pytest.raises(TurnRejected, match="blocked"):
        q.send("Open the archive hatch")
    q.send("Reconfigure the lab console")
    q.send("Continue")
    with pytest.raises(TurnRejected, match="cannot be configured"):
        q.send("Reconfigure the lab console")
    q.send("Take the spare fuse")
    other_path = tmp_path / "other.db"
    q.store.backup(other_path)
    other = Station(tmp_path, saved=other_path)
    other.send("Visit the service bay")
    other.send("Look")
    other.send("Offer the fuse to the keeper")
    assert other.store.load().world.get("spare_fuse").holder == "keeper"
    q.send("Replace the damaged fuse")
    assert q.store.load().world.get("spare_fuse").holder == "lab_console"
    q.send("Reconfigure the lab console")
    q.send("Continue")
    q.send("Open the archive hatch")
    assert q.store.load().world.get("archive_hatch").value("open") is True
    assert q.store.load().world.get("spare_fuse").holder == "lab_console"
    assert q.dice.calls == [6, 10, 10] * 2


@pytest.mark.parametrize("hit", [False, True])
def test_world_gear_unknown_and_resolved_ownership(tmp_path, hit):
    q = Station(tmp_path, *(6, 1, 2) if hit else (1, 9, 10))
    q.send("Look")
    assert "field_lamp" not in q.engine.view().world.owned and not q.engine.view().world.absent
    result = q.send("Check my gear for a lamp")
    if not hit:
        result = q.send("Continue")
    assert ("field_lamp" in result.world.owned) == hit
    assert ("field_lamp" in result.world.absent) != hit
    with pytest.raises(TurnRejected, match="uncertain ownership"):
        q.send("Check my gear for a lamp")
    assert q.dice.calls == [6, 10, 10]


def test_world_validation_and_atomic_rollback(tmp_path):
    q = Station(tmp_path)
    q.send("Look")
    before = q.store.load()
    world = before.world
    with pytest.raises(ValidationError, match="Duplicate"):
        WorldState.model_validate(world.model_copy(update={"entities": (*world.entities, world.entities[0])}))
    with pytest.raises(TurnRejected, match="open connection"):
        q.proposal(Travel(access_id="dock_walk", destination_id="archive"))
    with pytest.raises(TurnRejected, match="No established"):
        q.proposal(Interact(intent="take", target_id="not_established"))
    with pytest.raises(TurnRejected, match="previously ungenerated"):
        q.proposal(GenerateScene(location_id="dock", entities=(item("invented", "dock", "x", "y"),)))
    with pytest.raises(ValidationError):
        WorldMove(move_id=SECURE_ADVANTAGE, target_id="berth_console", intent="configure", approach="wits", adds=9)
    with sqlite3.connect(q.store.path) as db:
        db.execute("CREATE TRIGGER bad_event BEFORE INSERT ON turn_log BEGIN SELECT RAISE(ABORT, 'test'); END")
    with pytest.raises(sqlite3.IntegrityError):
        q.send("Take the packing brace")
    assert q.store.load() == before and q.dice.calls == []


def test_last_known_observation_does_not_track_remote_canonical_change(tmp_path):
    q = Station(tmp_path)
    q.send("Look")
    q.send("Walk into the laboratory")
    q.send("Look")
    q.send("Visit the service bay")
    old = q.store.load().world
    changed = property_change(old, old.get("lab_console"), "powered", True, "offscreen")
    before = next(item for item in project(old).observations if item.entity_id == "lab_console")
    after = next(item for item in project(changed).observations if item.entity_id == "lab_console")
    assert after == before and changed.get("lab_console").value("powered") is True


def test_core_oracle_records_prompt_before_draw_and_interprets_once(tmp_path):
    q = Station(tmp_path, 6, 1, 2, 10, 4)
    q.send("Look")
    q.send("Walk into the laboratory")
    q.send("Look")
    q.send("Reconfigure the lab console")
    q.send("Continue")
    q.send("Open the archive hatch")
    q.send("Enter the archive through the lab hatch")
    q.send("Look")
    before = q.send("What trace did the backup leave?")
    assert before.world.oracle.question.table_id.endswith("/descriptor") and before.world.oracle.roll is None
    drawn = q.send("Continue")
    assert drawn.world.oracle.roll.value == 4
    with pytest.raises(TurnRejected, match="already answered"):
        q.engine.submit(DrawWorldOracle(operation_id="again", action_id=drawn.action_id,
                                       expected_revision=drawn.revision))
    completed = q.send("Continue")
    assert completed.world.oracle is None
    assert q.store.load().world.get("archive").value("residual_trace")
    assert q.store.history()[-1].world_delta.oracle_before == drawn.world.oracle
    assert q.dice.calls == [6, 10, 10, 10, 10]


def test_backup_restores_pending_receipt_and_narration_retry_is_read_only(tmp_path):
    class FailedNarration(ScriptedStation):
        def narrate(self, committed):
            raise RuntimeError("offline")

    q = Station(tmp_path, 1, 2, 8, provider=FailedNarration())
    q.send("Look")
    roll = q.send("Reconfigure the berth console")
    assert roll.stage == "awaiting_tech"
    before = q.store.load()
    with pytest.raises(RuntimeError, match="offline"):
        q.session.narrate("input1")
    assert q.store.load() == before
    q.provider = ScriptedStation()
    assert q.session.narrate("input1")
    export = tmp_path / "export.db"
    restored = tmp_path / "restored.db"
    q.store.backup(export)
    with pytest.raises(FileExistsError):
        q.store.backup(export)
    copy = CampaignStore.restore(export, restored)
    assert copy.load() == before and copy.history() == q.store.history()
    resumed = Station(tmp_path, saved=restored)
    replay = resumed.session.submit(PlayerInput(input_id="input1", expected_revision=1,
                                               text="Reconfigure the berth console"))
    assert replay == roll and resumed.dice.calls == []
    final = resumed.send("Keep")
    assert final.investigation.tech.choice == "keep"
    assert q.store.load() == before


def test_text_boundary_rejects_unsupported_stale_and_conflicting_input(tmp_path):
    q = Station(tmp_path)
    result = q.send("Look")
    assert q.session.submit(PlayerInput(input_id="input0", expected_revision=0, text="Look")) == result
    with pytest.raises(OperationConflict):
        q.session.submit(PlayerInput(input_id="input0", expected_revision=0, text="Shut down"))
    with pytest.raises(StaleRevision):
        q.session.submit(PlayerInput(input_id="stale", expected_revision=0, text="Look"))
    with pytest.raises(TurnRejected, match="no supported interpretation"):
        q.send("Do something miraculous")
    assert q.store.load().revision == 1 and q.dice.calls == []


def test_dev_endpoint_opt_in_uses_safe_projection(tmp_path, monkeypatch):
    monkeypatch.delenv("STARFORGED_SCRIPTED_CAMPAIGN", raising=False)
    client = TestClient(app)
    assert client.get("/dev/scripted").status_code == 404
    monkeypatch.setenv("STARFORGED_SCRIPTED_CAMPAIGN", str(tmp_path / "web.db"))
    assert client.get("/dev/scripted").json()["revision"] == 0
    response = client.post("/dev/scripted", json={"input_id": "look", "expected_revision": 0, "text": "Look"})
    assert response.status_code == 200 and response.json()["world"]["location_id"] == "dock"
    assert "Original survey credentials" not in response.text and "cartridge" not in response.text
    assert client.get("/dev/scripted").json()["revision"] == 1
    assert client.get("/health").json() == {"status": "ok"}


@pytest.mark.parametrize(("choice", "meter", "amount"), [
    ("Sacrifice resources", "supply", 1), ("Lose momentum", "momentum", 2),
])
def test_world_gear_weak_cost_and_adverse_effects_are_authoritative(tmp_path, choice, meter, amount):
    q = Station(tmp_path, 1, 1, 10)
    q.send("Look")
    first = q.send("Check my gear for a lamp")
    assert first.stage == "awaiting_adventure" and first.world.owned == ("field_lamp",)
    with pytest.raises(TurnRejected):
        q.send("Walk into the laboratory")
    final = q.send(choice)
    assert final.stage == "completed" and final.world.owned == first.world.owned
    assert getattr(final, meter) == getattr(first, meter) - amount
    assert final.investigation.roll == first.investigation.roll


def test_false_outcome_proposal_cannot_change_world_or_roll(tmp_path):
    q = Station(tmp_path, 1, 9, 10)
    q.send("Look")
    rolled = q.send("Reconfigure the berth console")
    before = q.store.load()
    with pytest.raises(TurnRejected, match="does not match"):
        q.engine.submit(ResolveWorldMove(operation_id="false", action_id=rolled.action_id,
            expected_revision=rolled.revision, target_id="berth_console", effect="prepare"))
    assert q.store.load() == before
    result = q.send("Continue")
    assert result.investigation.roll == rolled.investigation.roll
    assert q.store.load().world.get("berth_console").value("damaged") is True


def test_oracle_interpretation_must_respect_yes_no_answer(tmp_path):
    q = Station(tmp_path, 9, 9)
    q.send("Look")
    q.send("Walk into the laboratory")
    q.send("Visit the service bay")
    q.send("Look")
    q.send("Is there a usable beacon log")
    raw = q.send("Continue")
    with pytest.raises(TurnRejected, match="Only open core"):
        q.engine.submit(InterpretWorldOracle(operation_id="contradiction", action_id=raw.action_id,
            expected_revision=raw.revision, interpretation="Yes"))
    assert q.store.load().world.oracle.answer == "no"
    q.send("Continue")
    assert q.store.load().world.get("keeper").value("beacon_log_intact") is False


def test_world_face_danger_uses_existing_required_suffer_cost(tmp_path):
    q = Station(tmp_path, 4, 1, 10)
    q.send("Look")
    original = q.send("Cross the exposed passage")
    assert original.investigation.final.outcome == "weak_hit"
    invalid = ResolveWorldMove(operation_id="ignore", action_id=original.action_id,
        expected_revision=original.revision, target_id="service_catwalk", effect="stabilize")
    with pytest.raises(TurnRejected, match="Cost is not authorized"):
        q.engine.submit(invalid)
    result = q.send("Continue")
    assert result.momentum == 1 and result.investigation.costs[0].requested == 1
    assert q.send("Take the catwalk to the service bay").world.location_id == "service"


def test_later_certain_acquisition_can_fill_a_known_absent_gear_slot(tmp_path):
    q = Station(tmp_path, 1, 9, 10)
    q.send("Look")
    q.send("Check my gear for a lamp")
    assert q.send("Continue").world.absent == ("field_lamp",)
    q.send("Walk into the laboratory")
    q.send("Visit the service bay")
    q.send("Look")
    acquired = q.send("Take the bench lamp")
    assert acquired.world.owned == ("bench_lamp",) and acquired.world.absent == ()
    assert q.store.load().world.get("field_lamp") is None
    assert q.store.history()[-1].world_delta.cleared_absences == ("field_lamp",)
    with pytest.raises(TurnRejected, match="uncertain ownership"):
        q.send("Check my gear for a lamp")
    assert q.dice.calls == [6, 10, 10]
