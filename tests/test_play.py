import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from fastapi.testclient import TestClient
from pydantic import TypeAdapter

import starforged.web as web
from starforged.adjudication import ScriptedStation
from starforged.controller import GameplayController
from starforged.live_provider import ChatTransport, ProviderConfig, ProviderError, Prose
from starforged.rules.oracle import Odds
from starforged.silent_station import propose_station
from starforged.turn import COMPEL
from starforged.world import (
    AskWorld, Attach, ChangeProperty, CommitAccess, Deal, Ground, Question, RecordClaim, Transfer,
    WorldMove, WorldPlan,
)
from test_endure import Dice


class FakeResponder:
    def __init__(self):
        self.requests = []
        self.next_failures = []
        self.invalid_consequence = False
        self.fail_narration = False
        self.output_tokens = None

    def answer(self, body, headers):
        assert body["model"] == "fake/game-master"
        if self.output_tokens is None:
            assert "max_completion_tokens" not in body
        else:
            assert body["max_completion_tokens"] == self.output_tokens
        self.requests.append((body, dict(headers)))
        prompt = body["messages"][0]["content"]
        data = json.loads(body["messages"][1]["content"])
        if self.next_failures:
            return self.next_failures.pop(0)
        if "Return GenerateScene" in prompt:
            assert "text" not in data and "intent" not in data["context"]
            result = {"kind": "generate_scene", "location_id": data["context"]["place"]["entity_id"]}
        elif "Preserve the player's intent" in prompt:
            aliases = {"I'd like to see what's here": "Look around", "Let me enter the lab": "Walk into the laboratory"}
            from starforged.world import WorldView
            view = WorldView.model_validate_json(json.dumps(data["player_world"]))
            proposal = special_proposal(data["text"], view)
            if proposal is None:
                proposal = propose_station(aliases.get(data["text"], data["text"]), view)
            result = {"proposal": proposal.model_dump(mode="json") if proposal else None}
        elif "Respect the accepted outcome" in prompt:
            move = data["move"]
            if self.invalid_consequence and not data["scene"].get("repair"):
                return valid({"effect": "agree"})
            if move["move_id"] == COMPEL and move["world_move"]["proposal"]["method"] == "bargain":
                deal = Deal(
                    terms="Leave the wire for the crew and the keeper will release the shutter.",
                    demand=WorldPlan(intent="Place the held spool on the service deck",
                        grounds=(Ground(entity_id="service_spool", property_key="portable", expected=True),),
                        steps=(Transfer(target_id="service_spool", from_holder="prospector", to_holder="service"),)),
                    benefit=WorldPlan(intent="Grant actual access",
                        grounds=(Ground(entity_id="keeper", property_key="needs_material", expected="conductive"),),
                        steps=(CommitAccess(speaker_id="keeper", access_id="staff_hatch"),)),
                )
                # The test's custom move uses an already-given spool as leverage,
                # so the demand applies to the independent held backup lamp.
                deal = deal.model_copy(update={"demand": WorldPlan(
                    intent="Place the lamp on the repair deck",
                    grounds=(Ground(entity_id="bench_lamp", property_key="portable", expected=True),),
                    steps=(Transfer(target_id="bench_lamp", from_holder="prospector", to_holder="service"),),
                ), "terms": "Leave the lamp on the repair deck and the keeper will release the shutter."})
                result = {"effect": "contextual", "deal": deal.model_dump(mode="json")}
            else:
                from starforged.turn import Investigation
                outcome = ScriptedStation().consequence(Investigation.model_validate_json(json.dumps(move), strict=False))
                result = outcome.model_dump(mode="json")
        elif "Describe only events" in prompt:
            assert "restricted_contents" not in json.dumps(data)
            assert "Original survey credentials" not in json.dumps(data)
            assert "private_context" not in data and "local_reality" not in data
            if self.fail_narration:
                return 429, {}
            result = {"text": "The checkpoint is on record."}
        else:
            result = {"text": "A faint maintenance mark remains visible."}
        return valid(result)


def valid(value, finish_reason="stop"):
    return 200, {"choices": [{"finish_reason": finish_reason, "message": {"content": json.dumps(value)}}],
                 "usage": {"total_tokens": 20}}


@contextmanager
def fake_server(responder):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.path == "/v1/chat/completions"
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            status, payload = responder.answer(body, self.headers)
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def special_proposal(text, view):
    if text == "Is the arrival deck lettering still visible?":
        question = Question(question_id="lettering", target_id="dock", property_key="detail_lettering_visible",
                            prompt=text, odds=Odds.LIKELY)
        return AskWorld(question_id="lettering", question=question, reason="The deck history leaves this undefined.")
    if text == "Connect the service jumper to energize the berth electronics":
        return WorldPlan(
            intent=text, grounds=(
                Ground(entity_id="dock_jumper", property_key="conductive", expected=True),
                Ground(entity_id="berth_console", property_key="socket", expected="service_jack"),
            ), steps=(
                Transfer(target_id="dock_jumper", from_holder="dock", to_holder="prospector"),
                Attach(target_id="dock_jumper", host_id="berth_console"),
                ChangeProperty(target_id="berth_console", property_key="powered", expected=False, value=True),
            ),
        )
    if text == "Hide the lab display under the blackout hood":
        return WorldPlan(
            intent=text, grounds=(
                Ground(entity_id="blackout_hood", property_key="opaque", expected=True),
                Ground(entity_id="lab_console", property_key="shieldable", expected=True),
            ), steps=(
                Transfer(target_id="blackout_hood", from_holder="lab", to_holder="prospector"),
                Attach(target_id="blackout_hood", host_id="lab_console"),
                ChangeProperty(target_id="lab_console", property_key="shielded", expected=False, value=True),
            ),
        )
    if text == "Offer the crew a trade for archive access":
        return WorldMove(move_id=COMPEL, target_id="keeper", intent=text, method="bargain", approach="heart",
            means_id="service_spool", stakes="The keeper could refuse to open the staff route.",
            grounds=(Ground(entity_id="keeper", property_key="needs_material", expected="conductive"),
                     Ground(entity_id="bench_lamp", property_key="portable", expected=True),
                     Ground(entity_id="service", property_key="purpose", expected="maintenance")))
    if text == "Ask the keeper about the marking":
        return WorldPlan(intent=text, grounds=(
            Ground(entity_id="keeper", property_key="needs_material", expected="conductive"),
        ), steps=(RecordClaim(speaker_id="keeper", statement="I recall that the marking pointed to the lift."),))
    return None


def web_client(monkeypatch, tmp_path, url=None, faces=()):
    monkeypatch.setenv("STARFORGED_SAVE_DIR", str(tmp_path))
    monkeypatch.setenv("STARFORGED_DATASWORN", str(Path(__file__).resolve().parents[1] / "data/datasworn"))
    monkeypatch.setenv("STARFORGED_AI_MODE", "live" if url else "scripted")
    if url:
        monkeypatch.setenv("STARFORGED_AI_BASE_URL", url)
        monkeypatch.setenv("STARFORGED_AI_MODEL", "fake/game-master")
    dice = Dice(*faces)
    monkeypatch.setattr(web, "GameplayController", lambda store, **kwargs:
                        GameplayController(store, dice_source=dice, **kwargs))
    return TestClient(web.app), dice


def campaign(client):
    root = "/api/play/test"
    result = client.post(root + "/start", json={}).json()
    def send(text):
        nonlocal result
        response = client.post(root + "/input", json={
            "input_id": f"r{result['view']['revision']}", "expected_revision": result["view"]["revision"], "text": text,
        })
        assert response.status_code == 200, response.text
        result = response.json()
        return result["view"]
    return send


def test_fake_http_browser_api_technical_path_and_dynamic_oracle(monkeypatch, tmp_path):
    fake = FakeResponder()
    fake.invalid_consequence = True
    with fake_server(fake) as url:
        client, dice = web_client(monkeypatch, tmp_path, url, (
            10, 1, 6, 1, 2, 1, 2, 9, 6, 1, 2, 6, 1, 2, 1, 2,
        ))
        assert client.get("/play").status_code == 200
        config = client.get("/api/play/config").json()
        assert config["mode"] == "live" and config["ready"] and not fake.requests
        send = campaign(client)
        assert send("Is the arrival deck lettering still visible?")["world"]["oracle"] is None
        assert any(prop["key"] == "detail_lettering_visible" and prop["value"] is True
                   for entity in client.get("/api/play/test").json()["view"]["world"]["observations"]
                   for prop in entity["properties"])
        send("I swear to recover the research")
        send("Connect the service jumper to energize the berth electronics")
        send("Let me enter the lab")
        send("Hide the lab display under the blackout hood")
        move = send("Reconfigure the lab console")
        assert move["choices"] == ["keep", "press_luck"] and move["move"]["roll"]["tech_add"]["amount"] == 1
        done = send("Press luck")
        assert done["move"]["tech"]["replacement"]["tech_add"]["amount"] == 2
        assert done["stage"] == "completed"
        send("Mark the console breakthrough")
        send("Open the archive hatch")
        send("Enter the archive through the lab hatch")
        send("Search the archival index")
        send("Mark finding the archive copy")
        send("Secure the research cartridge")
        fulfilled = send("Fulfill my vow")
        assert fulfilled["vows"][0]["status"] == "fulfilled"
        assert dice.calls == [10, 10] + [6, 10, 10] * 4 + [10, 10]
        assert len([request for request, _ in fake.requests if "Repair the prior" in json.dumps(request)]) == 0
        assert any("world or outcome validation" in json.dumps(request) for request, _ in fake.requests)


def test_fake_http_contextual_compel_and_npc_claim(monkeypatch, tmp_path):
    fake = FakeResponder()
    with fake_server(fake) as url:
        client, dice = web_client(monkeypatch, tmp_path, url, (6, 1, 2, 4, 1, 9, 6, 1, 2, 1, 2))
        send = campaign(client)
        send("I swear to recover the research")
        send("Let me enter the lab")
        send("Visit the service bay")
        assert send("Ask the keeper about the marking")["world"]["testimony"]
        send("Take the bench lamp")
        send("Take the wire spool")
        send("Offer the wire to the keeper")
        deal = send("Offer the crew a trade for archive access")
        assert deal["choices"] == ["accept", "decline"] and "bench_lamp" in deal["world"]["owned"]
        agreed = send("Accept")
        assert "bench_lamp" not in agreed["world"]["owned"]
        send("Mark the keeper's help")
        send("Open the staff shutter")
        send("Enter the archive through the staff shutter")
        send("Search the archival index")
        send("Mark finding the archive copy")
        send("Secure the research cartridge")
        assert send("Fulfill my vow")["vows"][0]["status"] == "fulfilled"
        assert dice.calls == [6, 10, 10] * 3 + [10, 10]


def test_transport_repairs_truncation_and_refusal_is_sanitized():
    fake = FakeResponder()
    fake.next_failures = [valid({"text": "raw text"}, "length"), valid({"text": "clean"}),
                          (200, {"choices": [{"message": {"refusal": "untrusted private detail"}}]})]
    with fake_server(fake) as url:
        transport = ChatTransport(ProviderConfig(url, "fake/game-master", credential="fake-token"))
        assert transport.ask("test", "instructions", {}, TypeAdapter(Prose)).text == "clean"
        assert len(fake.requests) == 2
        assert fake.requests[0][1]["Authorization"] == "Bearer fake-token"
        assert "fake-token" not in repr(transport.config)
        with pytest.raises(ProviderError, match="declined"):
            transport.ask("test", "instructions", {}, TypeAdapter(Prose))


def test_resume_failed_narration_without_redrawing(monkeypatch, tmp_path):
    fake = FakeResponder()
    fake.fail_narration = True
    with fake_server(fake) as url:
        client, dice = web_client(monkeypatch, tmp_path, url, (6, 1, 2))
        send = campaign(client)
        view = send("I swear to recover the research")
        rows = client.get("/api/play/test").json()["journal"]
        assert rows[-1]["narration"] is None and dice.calls == [6, 10, 10]
        fake.fail_narration = False
        narrated = client.post(f"/api/play/test/narrate/{rows[-1]['input_id']}", json={}).json()
        assert narrated["journal"][-1]["narration"] and narrated["view"]["revision"] == view["revision"]
        assert dice.calls == [6, 10, 10]


def test_async_failure_before_generation_and_exact_retry(monkeypatch, tmp_path):
    fake = FakeResponder()
    fake.next_failures = [(429, {})]
    with fake_server(fake) as url:
        client, dice = web_client(monkeypatch, tmp_path, url)
        client.post("/api/play/test/start", json={})
        request = {"input_id": "retryable", "expected_revision": 0, "text": "I'd like to see what's here"}
        failed = client.post("/api/play/test/input", json=request)
        assert failed.status_code == 503 and "rate limit" in failed.text
        assert client.get("/api/play/test").json()["active_input"] == "retryable"
        assert client.post("/api/play/test/input", json=request | {"text": "changed"}).status_code == 409
        saved = client.post("/api/play/test/retry/retryable", json={}).json()
        assert saved["active_input"] is None and saved["view"]["revision"] == 2
        count = len(fake.requests)
        assert client.post("/api/play/test/input", json=request).json() == saved
        assert len(fake.requests) == count and dice.calls == []


def test_new_gear_candidate_uses_real_kit_and_one_official_check(tmp_path):
    from starforged.campaign_store import CampaignStore
    from starforged.silent_station import item, silent_station
    from starforged.turn import CHECK_GEAR, StartAction
    from starforged.world import Interact
    from starforged.world_engine import generation_context
    from starforged.controller import TurnRejected
    store = CampaignStore(tmp_path / "kit.db")
    store.initialize(silent_station("kit"))
    dice = Dice(6, 1, 2)
    controller = GameplayController(store, dice_source=dice)

    def run(proposal):
        revision = store.load().revision
        return controller.submit(StartAction(operation_id=f"step{revision}", action_id=f"step{revision}",
                                            expected_revision=revision, proposal=proposal))

    run(ScriptedStation().generate(generation_context(store.load().world)))
    candidate = item("repair_pouch/repair", "prospector", "Repair tape",
                     "A strip of adhesive from the repair pouch.", portable=True, material="adhesive")
    check = WorldMove(move_id=CHECK_GEAR, target_id=candidate.entity_id, intent="See if spare tape is inside",
                      method="check_personal_gear", stakes="I might have to find another material.",
                      means_id="repair_pouch", gear_candidate=candidate,
                      grounds=(Ground(entity_id="repair_pouch", property_key="gear_class", expected="repair"),))
    with pytest.raises(TurnRejected, match="carried kit"):
        run(check)
    run(Interact(intent="take", target_id="repair_pouch"))
    assert candidate.entity_id in run(check).world.owned
    with pytest.raises(TurnRejected, match="uncertain ownership"):
        run(check)
    assert dice.calls == [6, 10, 10]


def test_browser_replay_preserves_original_result_and_rejects_cross_origin(monkeypatch, tmp_path):
    client, dice = web_client(monkeypatch, tmp_path)
    client.post("/api/play/replay/start", json={})
    first = {"input_id": "first", "expected_revision": 0, "text": "Look around"}
    denied = client.post("/api/play/replay/input", json=first, headers={"Origin": "https://other.example"})
    assert denied.status_code == 403
    saved = client.post("/api/play/replay/input", json=first).json()
    newer = client.post("/api/play/replay/input", json={
        "input_id": "second", "expected_revision": saved["view"]["revision"], "text": "Head to the lab",
    }).json()
    replay = client.post("/api/play/replay/input", json=first).json()
    assert replay["view"] == newer["view"] and replay["committed"] == saved["committed"]
    assert dice.calls == []


def test_preexisting_hidden_property_cannot_be_rewritten_with_an_oracle(monkeypatch, tmp_path):
    from starforged.campaign_store import CampaignStore
    from starforged.controller import TurnRejected
    from starforged.silent_station import silent_station
    from starforged.turn import StartAction
    from starforged.world import Property
    from starforged.world_engine import generation_context

    store = CampaignStore(tmp_path / "hidden.db")
    state = silent_station("hidden")
    dock = state.world.get("dock")
    concealed = dock.model_copy(update={"properties": (*dock.properties,
                                                        Property(key="detail_lettering_visible", value=False, public=False))})
    world = state.world.model_copy(update={"entities": tuple(
        concealed if entity == dock else entity for entity in state.world.entities
    )})
    store.initialize(state.model_copy(update={"world": world}))
    dice = Dice()
    engine = GameplayController(store, dice_source=dice)
    generation = ScriptedStation().generate(generation_context(world))
    engine.submit(StartAction(operation_id="initial", action_id="initial", expected_revision=0, proposal=generation))
    question = special_proposal("Is the arrival deck lettering still visible?", engine.view().world)
    with pytest.raises(TurnRejected, match="unavailable or already established"):
        engine.submit(StartAction(operation_id="trap", action_id="trap", expected_revision=1, proposal=question))
    assert "detail_lettering_visible" not in engine.view().model_dump_json() and dice.calls == []


def test_incompatible_fitting_plan_rolls_back_all_transitions(monkeypatch, tmp_path):
    from starforged.campaign_store import CampaignStore
    from starforged.controller import TurnRejected
    from starforged.silent_station import silent_station
    from starforged.turn import StartAction
    from starforged.world_engine import generation_context

    store = CampaignStore(tmp_path / "fitting.db")
    store.initialize(silent_station("fitting"))
    dice = Dice()
    engine = GameplayController(store, dice_source=dice)

    def run(proposal):
        revision = store.load().revision
        return engine.submit(StartAction(operation_id=f"step{revision}", action_id=f"step{revision}",
                                         expected_revision=revision, proposal=proposal))
    run(ScriptedStation().generate(generation_context(store.load().world)))
    run(propose_station("Walk into the laboratory", engine.view().world))
    run(ScriptedStation().generate(generation_context(store.load().world)))
    before = store.load()
    original = special_proposal("Hide the lab display under the blackout hood", engine.view().world)
    unsupported = original.model_copy(update={
        "grounds": (original.grounds[0], Ground(entity_id="isolated_console", property_key="socket", expected="test_fixture")),
        "steps": (original.steps[0], Attach(target_id="blackout_hood", host_id="isolated_console")),
    })
    with pytest.raises(TurnRejected, match="compatible fitting"):
        run(unsupported)
    assert store.load() == before and dice.calls == []
    run(original)
    assert store.load().world.get("lab_console").value("shielded") is True
