from io import BytesIO
import json
from threading import Event, Thread
from urllib.error import HTTPError, URLError

from fastapi.testclient import TestClient
import pytest

from starforged import live_provider, web
from starforged.ai_settings import SettingsStore
from starforged.campaign_store import CampaignStore
from starforged.controller import GameplayController
from starforged.live_provider import ChatTransport, Prose, ProviderConfig, ProviderError, _NoRedirect
from starforged.openrouter import OPENROUTER_URL
from test_endure import Dice
from test_play import FakeResponder, fake_server, valid


ORIGIN = "http://127.0.0.1:8765"
HEADERS = {"Origin": ORIGIN, "X-Starforged-Settings": "1"}
KEY = "test-only-key-never-store"
MODEL = "author/first:free"


@pytest.fixture
def local(monkeypatch, tmp_path):
    for key in ("MODE", "BASE_URL", "MODEL", "TOKEN", "TIMEOUT", "OUTPUT_TOKENS", "CONTEXT_CHARS", "RESPONSE_FORMAT"):
        monkeypatch.delenv(f"STARFORGED_AI_{key}", raising=False)
    monkeypatch.setenv("STARFORGED_AI_SETTINGS_FILE", str(tmp_path / "settings" / "ai.json"))
    monkeypatch.setenv("STARFORGED_SAVE_DIR", str(tmp_path / "saves"))
    return TestClient(web.app, base_url=ORIGIN)


def save(local, settings, revision=0, **kwargs):
    return local.put("/api/ai/settings", json={"revision": revision, "settings": settings, **kwargs}, headers=HEADERS)


class MockHTTP:
    def __init__(self, responder):
        self.requests = []
        self.responder = responder

    def open(self, request, *, timeout):
        self.requests.append((request, timeout))
        status, data = self.responder(request)
        if status != 200:
            raise HTTPError(request.full_url, status, "fake error", {}, BytesIO(json.dumps(data).encode()))
        return BytesIO(json.dumps(data).encode())


def test_local_guards_and_private_validation_errors(local):
    assert local.get("/api/ai/settings", headers={"Host": "attacker.invalid"}).status_code == 403
    assert local.get("/api/ai/settings", headers={"Origin": "https://elsewhere.invalid"}).status_code == 403
    body = {"revision": 0, "settings": {"service": "openrouter"}, "key_action": "replace", "key": KEY}
    assert local.put("/api/ai/settings", json=body).status_code == 403
    assert local.put("/api/ai/settings", json=body, headers=HEADERS | {"Host": "127.0.0.1.example"}).status_code == 403
    invalid = local.put("/api/ai/settings", json=body | {"revision": KEY}, headers=HEADERS)
    assert invalid.status_code == 422 and KEY not in invalid.text
    assert invalid.headers["Cache-Control"] == "no-store"
    oversized = local.put("/api/ai/settings", json=body | {"key": "x" * 9000}, headers=HEADERS)
    assert oversized.status_code == 413
    assert local.get("/api/ai/settings").json()["revision"] == 0


def test_settings_survive_restart_and_keys_do_not(local, tmp_path):
    assert local.get("/api/ai/settings").json()["settings"]["service"] == "scripted"
    configured = save(local, {"service": "openrouter", "model": MODEL, "route": "acme/fp8"},
                      key_action="replace", key=KEY)
    assert configured.status_code == 200 and KEY not in configured.text
    data = configured.json()
    assert data["credential_status"] == "runtime" and data["ready"] and data["revision"] == 1
    assert local.get("/api/play/config").json()["route"] == "acme/fp8"
    path = tmp_path / "settings" / "ai.json"
    assert KEY not in path.read_text()
    assert not (tmp_path / "saves").exists()
    restarted = SettingsStore(path).active()
    assert restarted.settings.route == "acme/fp8" and restarted.revision == 1
    assert restarted.credential_status == "missing" and restarted.error
    assert save(local, {"service": "scripted"}).status_code == 409
    cleared = save(local, data["settings"], 1, key_action="clear").json()
    assert cleared["credential_status"] == "missing"
    reset = local.post("/api/ai/reset", json={"revision": 2}, headers=HEADERS).json()
    assert reset["revision"] == 3 and reset["settings"]["service"] == "scripted"
    before = local.post("/api/ai/test", json={"revision": 3}, headers=HEADERS)
    assert before.json()["status"] == "offline"


def test_env_scope_and_confirmation_on_custom_origin_or_pinned_model(local, monkeypatch):
    monkeypatch.setenv("STARFORGED_AI_BASE_URL", OPENROUTER_URL)
    monkeypatch.setenv("STARFORGED_AI_TOKEN", KEY)
    assert local.get("/api/play/config").json()["mode"] == "scripted"
    chosen = {"service": "openrouter", "model": MODEL, "route": "vendor/fp16"}
    result = save(local, chosen)
    assert result.json()["credential_status"] == "environment"
    switched = {"service": "openrouter", "model": "author/second"}
    denied = save(local, switched, 1)
    assert denied.status_code == 503 and "routing tag" in denied.text
    assert save(local, switched, 1, confirm_route_for_model=True).json()["revision"] == 2
    assert web.settings_store().active().config.credential == KEY
    custom = {"service": "custom", "base_url": "http://127.0.0.1:9876/v1", "model": "generic"}
    assert save(local, custom, 2).status_code == 503
    result = save(local, custom, 2, confirm_origin_change=True)
    assert result.json()["credential_status"] == "missing"
    assert not web.settings_store().active().config.credential
    result = save(local, custom, 3, key_action="replace", key="custom-scoped-key")
    assert result.json()["credential_status"] == "runtime"
    second = custom | {"base_url": "https://second.invalid/v1"}
    assert save(local, second, 4).status_code == 503
    assert save(local, second, 4, confirm_origin_change=True).json()["credential_status"] == "missing"
    assert not web.settings_store().active().config.credential


def test_catalogue_dynamic_models_and_exact_variant_tags(local, monkeypatch):
    def respond(request):
        if request.full_url.endswith("/models"):
            return 200, {"data": [
                {"id": MODEL, "name": "First", "context_length": 64000, "pricing": {"prompt": "0", "completion": "0.0000015"}},
                {"id": "author/second", "name": "Second"}, {"id": "../bogus"},
            ]}
        return 200, {"data": {"endpoints": [
            {"name": "Acme Safety", "provider_name": "Acme & Co", "tag": "acme/fp8",
             "max_completion_tokens": 4096, "pricing": {"prompt": "0.000002"}, "supported_parameters": ["response_format"]},
            {"name": "Acme regional", "provider_name": "Acme & Co", "tag": "acme/fp8"},
            {"name": "Acme full precision", "provider_name": "Acme & Co", "tag": "acme/fp16"},
            {"name": "Unknown slug", "provider_name": "Display name only"},
        ]}}
    mock = MockHTTP(respond)
    monkeypatch.setattr("urllib.request.build_opener", lambda *handlers: (
        mock if isinstance(handlers[0], _NoRedirect) else pytest.fail("Redirect handling is required")
    ))
    assert local.get("/api/ai/settings").status_code == 200 and not mock.requests
    assert save(local, {"service": "openrouter", "model": MODEL}, key_action="replace", key=KEY).status_code == 200
    assert not mock.requests
    models = local.post("/api/ai/catalogue", json={"model": None}, headers=HEADERS).json()
    assert models["items"][0]["input_per_million"] == "0"
    assert models["items"][0]["output_per_million"] == "1.5"
    assert models["items"][1]["input_per_million"] is None
    assert len(models["items"]) == 2 and models["fetched_at"]
    endpoints = local.post("/api/ai/catalogue", json={"model": MODEL}, headers=HEADERS).json()
    assert endpoints["model"] == MODEL
    assert [row["tag"] for row in endpoints["items"]] == ["acme/fp8", "acme/fp8", "acme/fp16", None]
    assert [row["shared_tag"] for row in endpoints["items"]] == [True, True, False, False]
    assert KEY not in json.dumps(endpoints)
    assert [request.full_url for request, _ in mock.requests] == [
        f"{OPENROUTER_URL}/models", f"{OPENROUTER_URL}/models/author/first%3Afree/endpoints",
    ]
    assert all(req.get_method() == "GET" and req.get_header("Authorization") == f"Bearer {KEY}"
               for req, _ in mock.requests)
    invalid = local.post("/api/ai/catalogue", json={"model": "someone/../arbitrary"}, headers=HEADERS)
    assert invalid.status_code == 503 and len(mock.requests) == 2


@pytest.mark.parametrize(("status", "payload", "message"), [
    (401, {"error": KEY}, "authentication"),
    (429, {"error": KEY}, "rate limit"),
    (200, {"data": "not-an-array"}, "malformed"),
    (302, {"redirect": "https://elsewhere.invalid/"}, "request failed"),
])
def test_catalogue_failures_are_sanitized(local, monkeypatch, status, payload, message):
    mock = MockHTTP(lambda _: (status, payload))
    monkeypatch.setattr("urllib.request.build_opener", lambda *_: mock)
    response = local.post("/api/ai/catalogue", json={"model": None}, headers=HEADERS)
    assert response.status_code == 503 and message in response.text and KEY not in response.text
    assert len(mock.requests) == 1


@pytest.mark.parametrize(("route", "fallback", "format_", "expected"), [
    ("", None, "none", None),
    ("", None, "json_object", {"require_parameters": True}),
    ("", False, "json_object", {"allow_fallbacks": False, "require_parameters": True}),
    ("acme/fast", None, "json_schema", {"order": ["acme/fast"], "only": ["acme/fast"],
                                      "allow_fallbacks": False, "require_parameters": True}),
    ("acme/fp8", True, "json_object", {"order": ["acme/fp8"], "allow_fallbacks": True, "require_parameters": True}),
])
def test_explicit_connection_probe_exact_openrouter_wire(local, monkeypatch, route, fallback, format_, expected):
    def respond(request):
        code, payload = valid({"ok": True})
        return code, payload | {"model": MODEL, "provider": "Serving vendor"}
    mock = MockHTTP(respond)
    monkeypatch.setattr(live_provider, "build_opener", lambda *_: mock)
    config = {"service": "openrouter", "model": MODEL, "route": route, "allow_fallbacks": fallback,
              "response_format": format_}
    assert save(local, config, key_action="replace", key=KEY).status_code == 200
    assert not mock.requests
    response = local.post("/api/ai/test", headers=HEADERS, json={"revision": 1})
    assert response.status_code == 200 and len(mock.requests) == 1
    assert response.json()["serving_provider"] == "Serving vendor"
    request, _ = mock.requests[0]
    assert request.full_url == f"{OPENROUTER_URL}/chat/completions"
    body = json.loads(request.data)
    assert body.get("provider") == expected and "models" not in body
    assert body["model"] == MODEL and "max_completion_tokens" not in body
    assert body.get("response_format", {}).get("type", "none") == format_
    assert body["messages"][1]["content"] == "{}" and KEY not in response.text
    assert local.post("/api/ai/test", headers=HEADERS, json={"revision": 0}).status_code == 409
    assert len(mock.requests) == 1


def test_generic_probe_and_credentials_never_follow_redirect(local, monkeypatch):
    from test_play import fake_server

    class Redirect:
        def __init__(self):
            self.headers = []
        def answer(self, _, headers):
            self.headers.append(headers)
            return 302, {}
    # Mock an actual HTTP redirect with a Location header and verify that the
    # second server never receives a request or bearer token.
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.server.seen.append(self.headers.get("Authorization"))
            self.send_response(302)
            self.send_header("Location", self.server.target)
            self.send_header("Content-Length", "0")
            self.end_headers()
        def log_message(self, *_):
            pass
    trap = Redirect()
    with fake_server(trap) as target:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.target, server.seen = target + "/chat/completions", []
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            assert save(local, {"service": "custom", "base_url": f"http://127.0.0.1:{server.server_port}/v1", "model": "generic"},
                        key_action="replace", key=KEY).status_code == 200
            assert local.post("/api/ai/test", headers=HEADERS, json={"revision": 1}).status_code == 503
            assert server.seen == [f"Bearer {KEY}"] and not trap.headers
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
    mock = MockHTTP(lambda _: valid({"ok": True}))
    monkeypatch.setattr(live_provider, "build_opener", lambda *_: mock)
    assert local.post("/api/ai/test", headers=HEADERS, json={"revision": 1}).status_code == 200
    assert "provider" not in json.loads(mock.requests[0][0].data)


def test_model_switch_preserves_pending_tech_oracle_and_receipts(local, monkeypatch, tmp_path):
    original = FakeResponder()
    second = FakeResponder()

    class ModelAware:
        def __init__(self):
            self.models = []
        def answer(self, body, headers):
            model = body["model"]
            self.models.append(model)
            responder = original if model == "fake/game-master" else second
            forwarded = body | {"model": "fake/game-master"}
            return responder.answer(forwarded, headers)

    fake = ModelAware()
    dice = Dice(1, 2, 9, 10, 1)
    monkeypatch.setattr(web, "GameplayController", lambda store, **kwargs: GameplayController(store, dice_source=dice, **kwargs))
    with fake_server(fake) as url:
        custom = {"service": "custom", "base_url": url, "model": "fake/game-master"}
        assert save(local, custom, key_action="replace", key=KEY).status_code == 200
        root = "/api/play/preserve"
        local.post(root + "/start", json={})
        action = {"input_id": "roll", "expected_revision": 0, "text": "Reconfigure the berth console"}
        first = local.post(root + "/input", json=action)
        assert first.status_code == 200 and first.json()["view"]["stage"] == "awaiting_tech"
        rev = first.json()["view"]["revision"]
        store = CampaignStore(tmp_path / "saves" / "preserve.sqlite3")
        old = store.history()
        assert save(local, custom | {"model": "fake/other"}, 1).status_code == 200
        assert store.history() == old
        expected = len(fake.models)
        assert local.post(root + "/input", json=action).json()["committed"] == first.json()["committed"]
        assert len(fake.models) == expected
        kept = local.post(root + "/input", json={"input_id": "keep", "expected_revision": rev, "text": "Keep"})
        assert kept.status_code == 200 and kept.json()["view"]["stage"] == "awaiting_adventure"
        assert store.history()[:len(old)] == old and dice.calls == [6, 10, 10]
        assert fake.models[-1] == "fake/other"
        current = kept.json()["view"]["revision"]
        completed = local.post(root + "/input", json={"input_id": "reward", "expected_revision": current, "text": "Momentum"})
        assert completed.status_code == 200
        current = completed.json()["view"]["revision"]
        from starforged.turn import StartAction
        from starforged.world import AskWorld, Question
        # Dynamic core question about the already visible current location.
        from starforged.rules.oracle import Odds
        controller = GameplayController(store, dice_source=dice)
        question = Question(question_id="switch_question", target_id="dock", property_key="detail_had_label",
                            prompt="Was the label visible?", odds=Odds.LIKELY)
        controller.submit(StartAction(operation_id="direct-oracle", action_id="direct-oracle", expected_revision=current,
            proposal=AskWorld(question_id=question.question_id, question=question, reason="The relevant detail is undefined.")))
        oracle_before = store.history()
        assert save(local, custom, 2).status_code == 200 and store.history() == oracle_before
        current = store.load().revision
        resolved = local.post(root + "/input", json={"input_id": "resume-oracle", "expected_revision": current, "text": "Resume"})
        assert resolved.status_code == 200 and resolved.json()["view"]["world"]["oracle"] is None
        assert dice.calls == [6, 10, 10, 10, 10]
        assert store.history()[:len(oracle_before)] == oracle_before
        backup = tmp_path / "backup.db"
        store.backup(backup)
        assert KEY.encode() not in store.path.read_bytes() and KEY.encode() not in backup.read_bytes()


def test_in_flight_config_is_immutable(local, monkeypatch):
    entered, release = Event(), Event()
    seen = []

    class Paused(FakeResponder):
        def answer(self, body, headers):
            seen.append(body["model"])
            if len(seen) == 1:
                entered.set()
                assert release.wait(10)
            return super().answer(body | {"model": "fake/game-master"}, headers)

    with fake_server(Paused()) as url:
        custom = {"service": "custom", "base_url": url, "model": "before"}
        save(local, custom)
        root = "/api/play/snapshot"
        local.post(root + "/start", json={})
        outcome = []
        thread = Thread(target=lambda: outcome.append(local.post(root + "/input", json={
            "input_id": "look", "expected_revision": 0, "text": "Look around",
        })))
        thread.start()
        try:
            assert entered.wait(10)
            progress = local.get(root + "/progress")
            assert progress.headers["Cache-Control"] == "no-store"
            details = progress.json()["processing"]
            assert details["input_id"] == "look" and details["phase"] == "generate" and details["elapsed_ms"] >= 0
            assert local.get(root + "/progress", headers={"Host": "other.invalid"}).status_code == 403
            assert local.post(root + "/retry/look", json={}).status_code == 409
            assert local.post(root + "/set-aside/look", json={}).status_code == 409
            assert local.post(root + "/input", json={
                "input_id": "look", "expected_revision": 0, "text": "Look around",
            }).status_code == 409
            assert save(local, custom | {"model": "after"}, 1).status_code == 200
        finally:
            release.set()
            thread.join(15)
        assert outcome[0].status_code == 200 and len(seen) >= 3 and set(seen) == {"before"}
        view = outcome[0].json()["view"]
        later = local.post(root + "/input", json={"input_id": "look2", "expected_revision": view["revision"], "text": "Look"})
        assert later.status_code == 200 and seen[-1] == "after"


def test_unreachable_catalogue_and_escaped_credentials(local, monkeypatch):
    from pydantic import TypeAdapter

    def unreachable(_):
        raise URLError("secret upstream diagnostic")
    mock = MockHTTP(unreachable)
    monkeypatch.setattr("urllib.request.build_opener", lambda *_: mock)
    error = local.post("/api/ai/catalogue", json={"model": None}, headers=HEADERS)
    assert error.status_code == 503 and "unreachable" in error.text and "secret upstream" not in error.text
    completion = MockHTTP(lambda _: (200, {"choices": [{"finish_reason": "stop", "message": {
        "content": '{"text":"\\u0074' + KEY[1:] + '"}',
    }}]}))
    monkeypatch.setattr(live_provider, "build_opener", lambda *_: completion)
    transport = ChatTransport(ProviderConfig("http://127.0.0.1:8765/v1", "fake", credential=KEY))
    with pytest.raises(ProviderError, match="credential text") as rejected:
        transport.ask("test", "instructions", {}, TypeAdapter(Prose))
    assert KEY not in str(rejected.value)


def test_switch_after_failed_oracle_interpretation_retries_only_pending_phase(local, monkeypatch, tmp_path):
    from starforged.turn import StartAction
    from starforged.world import AskWorld, Question

    calls = []
    class Changeable(FakeResponder):
        def answer(self, body, headers):
            prompt = body["messages"][0]["content"]
            model = body["model"]
            calls.append((model, prompt))
            if "single bounded factual detail" in prompt and model == "before":
                return 429, {}
            return super().answer(body | {"model": "fake/game-master"}, headers)

    dice = Dice(10, 1)
    monkeypatch.setattr(web, "GameplayController", lambda store, **kwargs: GameplayController(store, dice_source=dice, **kwargs))
    with fake_server(Changeable()) as url:
        custom = {"service": "custom", "base_url": url, "model": "before"}
        assert save(local, custom).status_code == 200
        root = "/api/play/saved-oracle"
        local.post(root + "/start", json={})
        opened = local.post(root + "/input", json={"input_id": "look", "expected_revision": 0, "text": "Look"})
        store = CampaignStore(tmp_path / "saves" / "saved-oracle.sqlite3")
        question = Question(question_id="trace", target_id="dock", property_key="detail_trace",
                            prompt="What mark did the evacuation leave?", table_id="starforged/oracles/core/descriptor")
        controller = GameplayController(store, dice_source=dice)
        q = controller.submit(StartAction(operation_id="oracle", action_id="oracle",
            expected_revision=opened.json()["view"]["revision"],
            proposal=AskWorld(question_id="trace", question=question, reason="The visible area leaves this detail undefined.")))
        failed = local.post(root + "/input", json={"input_id": "oracle-resume", "expected_revision": q.revision, "text": "Resume"})
        assert failed.status_code == 503 and local.get(root).json()["active_input"] == "oracle-resume"
        checkpoint = store.history()
        assert checkpoint[-1].view.world.oracle.roll.value == 1
        assert save(local, custom | {"model": "after"}, 1).status_code == 200
        assert store.history() == checkpoint
        retried = local.post(root + "/retry/oracle-resume", json={})
        assert retried.status_code == 200 and retried.json()["view"]["world"]["oracle"] is None
        assert dice.calls == [10, 10] and store.history()[:len(checkpoint)] == checkpoint
        assert [model for model, phase in calls if "single bounded factual detail" in phase] == ["before", "after"]


@pytest.mark.parametrize(("payload", "category"), [
    ({}, "malformed_envelope"),
    ({"choices": [{"message": {"reasoning": "private partial"}, "finish_reason": "stop"}]}, "missing_content"),
    ({"choices": [{"message": {}, "finish_reason": "content_filter"}]}, "content_filtered"),
    ({"choices": [{"message": {}, "finish_reason": "tool_calls"}]}, "non_stop"),
    ({"choices": [{"message": {"content": "internal reasoning"}, "finish_reason": "stop"}]}, "invalid_json"),
    ({"choices": [{"message": {"content": '{"ok":false}'}, "finish_reason": "stop"}]}, "schema_mismatch"),
    ({"choices": [{"message": {"content": "private partial"}, "finish_reason": "length"}]}, "output_limit"),
])
def test_probe_reports_sanitized_failure(local, monkeypatch, payload, category):
    envelope = payload | {"usage": {"completion_tokens": 3500,
                                    "completion_tokens_details": {"reasoning_tokens": 3450}},
                          "untrusted": KEY}
    mock = MockHTTP(lambda _: (200, envelope))
    monkeypatch.setattr(live_provider, "build_opener", lambda *_: mock)
    assert save(local, {"service": "openrouter", "model": MODEL, "output_tokens": 3500},
                key_action="replace", key=KEY).status_code == 200
    response = local.post("/api/ai/test", headers=HEADERS, json={"revision": 1})
    assert response.status_code == 503
    detail = response.json()["detail"]
    assert detail["failure_category"] == category and detail["reachable"]
    assert KEY not in response.text and "private partial" not in response.text
    assert len(mock.requests) == 1
    assert json.loads(mock.requests[0][0].data)["max_completion_tokens"] == 3500
    if category == "output_limit":
        assert detail["finish_reason"] == "length"
        assert detail["completion_tokens"] == 3500 and detail["reasoning_tokens"] == 3450


def test_clear_limits_preserves_saved_routing_and_session_credential(local, monkeypatch):
    settings = {"service": "openrouter", "model": MODEL, "route": "acme/fast", "response_format": "json_schema",
                "output_tokens": 12000, "timeout": 120.5, "context_chars": 240000}
    assert save(local, settings, key_action="replace", key=KEY).status_code == 200
    assert local.get("/api/ai/settings").json()["settings"]["timeout"] == 120.5
    route = "/api/ai/provider-defaults"
    assert local.post(route, headers=HEADERS, json={"revision": 0}).status_code == 409
    cleared = local.post(route, headers=HEADERS, json={"revision": 1})
    assert cleared.status_code == 200
    assert cleared.json()["settings"] == {
        **settings, "timeout": None, "output_tokens": None, "context_chars": None,
        "base_url": "", "allow_fallbacks": None,
    }
    assert cleared.json()["credential_status"] == "runtime" and KEY not in cleared.text
    config = SettingsStore(web.settings_store().path).active()
    assert config.settings.output_tokens is None and config.settings.route == "acme/fast"
    mock = MockHTTP(lambda _: valid({"ok": True}))
    monkeypatch.setattr(live_provider, "build_opener", lambda *_: mock)
    assert local.post("/api/ai/test", headers=HEADERS, json={"revision": 2}).status_code == 200
    assert mock.requests[0][0].get_header("Authorization") == f"Bearer {KEY}"
    assert "max_completion_tokens" not in json.loads(mock.requests[0][0].data)


def test_startup_environment_and_saved_null_override(local, monkeypatch):
    monkeypatch.setenv("STARFORGED_AI_MODE", "live")
    monkeypatch.setenv("STARFORGED_AI_BASE_URL", "https://example.org/v1")
    monkeypatch.setenv("STARFORGED_AI_MODEL", "startup")
    monkeypatch.setenv("STARFORGED_AI_OUTPUT_TOKENS", "16000")
    monkeypatch.setenv("STARFORGED_AI_TIMEOUT", "105")
    monkeypatch.setenv("STARFORGED_AI_CONTEXT_CHARS", "")
    settings = local.get("/api/ai/settings").json()["settings"]
    assert (settings["output_tokens"], settings["timeout"], settings["context_chars"]) == (16000, 105, None)
    assert save(local, settings | {"output_tokens": None, "timeout": None}).status_code == 200
    assert local.get("/api/ai/settings").json()["settings"]["output_tokens"] is None
    reset = local.post("/api/ai/reset", headers=HEADERS, json={"revision": 1})
    assert reset.json()["settings"]["output_tokens"] == 16000


def test_gameplay_and_repair_send_explicit_output_limit(local):
    fake = FakeResponder()
    fake.output_tokens = 12001
    fake.next_failures = [(200, {"choices": [{"finish_reason": "stop", "message": {"content": "bad JSON"}}]})]
    with fake_server(fake) as url:
        assert save(local, {"service": "custom", "base_url": url, "model": "fake/game-master",
                            "output_tokens": 12001}).status_code == 200
        root = "/api/play/limited"
        assert local.post(root + "/start", json={}).status_code == 200
        response = local.post(root + "/input", json={"input_id": "look", "expected_revision": 0, "text": "Look"})
        assert response.status_code == 200
        bodies = [body for body, _ in fake.requests]
        assert len(bodies) == 4
        assert len(bodies[1]["messages"]) == 3
        assert all(body["max_completion_tokens"] == 12001 for body in bodies)
