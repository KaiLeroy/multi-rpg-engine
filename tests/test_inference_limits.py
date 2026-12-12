from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from threading import Event, Thread
from urllib.error import URLError

from pydantic import TypeAdapter
import pytest

from starforged import inference_http, live_provider
from starforged.ai_settings import AISettings
from starforged.live_provider import ChatTransport, Prose, ProviderConfig, ProviderError
from test_play import valid


@contextmanager
def delayed_server():
    entered, release = Event(), Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            entered.set()
            if release.wait(5):
                raw = json.dumps(valid({"text": "Complete"})[1]).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except OSError:
                    pass

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", entered, release
        finally:
            release.set()
            server.shutdown()
            thread.join(5)


def ask(transport, context=None):
    return transport.ask("adjudicate", "Test", context or {}, TypeAdapter(Prose), attempts=1)


def test_connect_timeout_does_not_bound_response_headers(monkeypatch):
    monkeypatch.setattr(inference_http, "CONNECT_TIMEOUT", 0.25)
    with delayed_server() as (url, entered, release):
        transport = ChatTransport(ProviderConfig(url, "fake"))
        done, received = Event(), []

        def run():
            try:
                received.append(ask(transport).text)
            except ProviderError as exc:
                received.append(str(exc))
            finally:
                done.set()

        worker = Thread(target=run, daemon=True)
        worker.start()
        assert entered.wait(3)
        assert not done.wait(0.4)
        release.set()
        assert done.wait(3)
        worker.join(3)
        assert received == ["Complete"] and transport.diagnostics["timeout_seconds"] is None


def test_explicit_deadline_interrupts_stalled_response_headers():
    with delayed_server() as (url, entered, _):
        transport = ChatTransport(ProviderConfig(url, "fake", timeout=0.35))
        with pytest.raises(ProviderError, match="configured request duration") as failure:
            ask(transport)
        assert entered.is_set()
        assert failure.value.diagnostics["failure_category"] == "user_deadline"


@pytest.mark.parametrize(("source", "category"), [("connect", "connect_failure"), ("read_timeout", "read_timeout"),
                                                   ("read_failure", "read_failure")])
def test_transport_distinguishes_connection_and_read_failures(monkeypatch, source, category):
    class Response(BytesIO):
        def read1(self, *_):
            if source == "read_timeout":
                raise TimeoutError("sensitive upstream text")
            raise ConnectionResetError("sensitive upstream text")

    class Opener:
        def open(self, request, *, timeout):
            if source == "connect":
                raise URLError(TimeoutError("sensitive upstream text"))
            return Response()

    monkeypatch.setattr(live_provider, "build_opener", lambda *_: Opener())
    with pytest.raises(ProviderError) as error:
        ask(ChatTransport(ProviderConfig("https://example.org/v1", "fake")))
    assert error.value.diagnostics["failure_category"] == category
    assert "sensitive upstream text" not in str(error.value)


def test_large_envelope_and_distinct_size_guard(monkeypatch, caplog):
    def payload(finish):
        envelope = valid({"text": "Clean"}, finish)[1]
        envelope["model"], envelope["provider"] = "actual/model", "Serving endpoint"
        envelope["choices"][0]["message"]["reasoning"] = "private reasoning " * 20_000
        envelope["usage"] = {"completion_tokens": 9300, "completion_tokens_details": {"reasoning_tokens": 9000}}
        return json.dumps(envelope).encode()

    class Opener:
        def open(self, request, *, timeout):
            assert "max_completion_tokens" not in json.loads(request.data)
            return BytesIO(payload(finish))

    monkeypatch.setattr(live_provider, "build_opener", lambda *_: Opener())
    caplog.set_level("INFO", logger=live_provider.__name__)
    transport = ChatTransport(ProviderConfig("https://example.org/v1", "fake"))
    finish = "stop"
    assert ask(transport, {"text": "x" * 200_000}).text == "Clean"
    finish = "length"
    with pytest.raises(ProviderError, match="sent no output token limit") as limit:
        ask(transport)
    assert limit.value.diagnostics["response_model"] == "actual/model"
    assert limit.value.diagnostics["serving_provider"] == "Serving endpoint"
    assert limit.value.diagnostics["reasoning_tokens"] == 9000
    assert limit.value.diagnostics["elapsed_ms"] >= 0
    monkeypatch.setattr(live_provider, "_MAX_REPLY", 128_000)
    with pytest.raises(ProviderError, match="response exceeded the size") as oversized:
        ask(transport)
    assert oversized.value.diagnostics["failure_category"] == "response_too_large"
    assert "private reasoning" not in caplog.text


@pytest.mark.parametrize("value", [True, "", "10", 0, -1, 1.25, 2**53])
def test_integer_limit_rejects_invalid_or_unsafe_values(value):
    with pytest.raises(ValueError):
        AISettings(output_tokens=value)


@pytest.mark.parametrize("value", [float("inf"), float("nan"), True, 0, -1, "20", 1e100])
def test_duration_rejects_invalid_or_unsafe_values(value):
    with pytest.raises(ValueError):
        AISettings(timeout=value)


def test_environment_limits_are_optional(monkeypatch):
    monkeypatch.setenv("STARFORGED_AI_BASE_URL", "https://example.org/v1")
    monkeypatch.setenv("STARFORGED_AI_MODEL", "fake")
    for name in ("TIMEOUT", "OUTPUT_TOKENS", "CONTEXT_CHARS"):
        monkeypatch.setenv(f"STARFORGED_AI_{name}", "")
    config = ProviderConfig.from_environment()
    assert (config.timeout, config.output_tokens, config.context_chars) == (None, None, None)
    monkeypatch.setenv("STARFORGED_AI_TIMEOUT", "125.5")
    monkeypatch.setenv("STARFORGED_AI_OUTPUT_TOKENS", "12832")
    monkeypatch.setenv("STARFORGED_AI_CONTEXT_CHARS", "250000")
    config = ProviderConfig.from_environment()
    assert (config.timeout, config.output_tokens, config.context_chars) == (125.5, 12832, 250000)
