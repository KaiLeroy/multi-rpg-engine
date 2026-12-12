from contextlib import asynccontextmanager
from functools import lru_cache
from os import environ
from pathlib import Path
from re import IGNORECASE, fullmatch
import sqlite3
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, TypeAdapter, ValidationError

from .ai_settings import SettingsRevision, UpdateSettings, settings_store
from .adjudication import PlayerInput, ScriptedSession, ScriptedStation
from .campaign_store import CampaignStore, OperationConflict, StaleRevision
from .controller import GameplayController, TurnRejected
from .live_provider import ChatTransport, LiveAdjudicator, ProviderError
from .openrouter import catalogue
from .user_data import data_lock, data_root, saves_path
from .world import WorldRecord
from .play_session import PlaySession, input_progress
from .rules.reference import ReferenceRepository
from .silent_station import silent_station
from .world_engine import project


@asynccontextmanager
async def _local_lifespan(app):
    with data_lock(data_root()):
        yield


app = FastAPI(title="Starforged Development Skeleton", lifespan=_local_lifespan)


class HealthStatus(BaseModel):
    status: Literal["ok"] = "ok"


@app.get("/health")
def health() -> HealthStatus:
    return HealthStatus()


@app.get("/", response_class=FileResponse)
def index() -> FileResponse:
    return FileResponse(
        Path(__file__).with_name("static") / "index.html",
        media_type="text/html",
    )


@lru_cache(maxsize=2)
def _scripted_reference(path: Path) -> ReferenceRepository:
    return ReferenceRepository(path)


def _scripted_session() -> ScriptedSession:
    """An opt-in local developer endpoint, separate from the health UI."""
    path = environ.get("STARFORGED_SCRIPTED_CAMPAIGN")
    if not path:
        raise HTTPException(404, "Scripted developer endpoints are disabled")
    store = CampaignStore(Path(path))
    if not store.path.exists():
        try:
            store.initialize(silent_station("silent_station"))
        except ValueError:
            # A concurrent first request may have initialized the same file.
            store.load()
    reference_path = Path(environ.get("STARFORGED_DATASWORN", "data/datasworn"))
    controller = GameplayController(store, reference=_scripted_reference(reference_path.resolve()))
    return ScriptedSession(store, controller, ScriptedStation())


@app.get("/dev/scripted")
def inspect_scripted() -> dict:
    session = _scripted_session()
    state = session.store.load()
    view = session.controller.view()
    if state.world is None:
        raise HTTPException(409, "This campaign uses the legacy fixture interface")
    if view is not None:
        return {"revision": view.revision, "world": view.world, "checkpoint": view}
    return {"revision": state.revision, "world": project(state.world), "checkpoint": None}


@app.post("/dev/scripted")
def act_scripted(user: PlayerInput):
    try:
        return _scripted_session().submit(user)
    except (OperationConflict, StaleRevision) as exc:
        raise HTTPException(409, str(exc)) from exc
    except TurnRejected as exc:
        raise HTTPException(422, str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(422, "The proposed world state or action is invalid") from exc


@app.get("/play", response_class=FileResponse)
def play_page() -> FileResponse:
    return FileResponse(Path(__file__).with_name("static") / "play.html", media_type="text/html")


@app.get("/api/play/config")
def play_configuration() -> dict:
    active = settings_store().active()
    settings = active.settings
    return {
        "mode": "scripted" if settings.service == "scripted" else "live",
        "service": settings.service, "ready": not active.error, "error": active.error,
        "provider": ("Offline scripted" if settings.service == "scripted" else
                     "OpenRouter" if settings.service == "openrouter" else active.config.label if active.config else "Custom"),
        "model": settings.model or None, "route": settings.route or None,
        "revision": active.revision, "allow_fallbacks": settings.allow_fallbacks,
    }


def _campaign_store(campaign: str, *, new_alpha: bool = False) -> CampaignStore:
    if not fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", campaign):
        raise HTTPException(422, "Use a campaign name with lowercase letters, numbers and hyphens.")
    root = saves_path()
    alpha_root = root / "open-campaigns"
    open_path = alpha_root / f"{campaign}.sqlite3"
    parent = alpha_root if new_alpha or open_path.exists() else root
    store = CampaignStore(parent / f"{campaign}.sqlite3")
    if store.path.parent != parent:
        raise HTTPException(422, "The campaign file is outside the save directory.")
    return store


def _play_session(campaign: str, *, create: bool = False, use_provider: bool = True) -> PlaySession:
    store = _campaign_store(campaign)
    provider = None
    if use_provider:
        active = settings_store().active()
        if active.error:
            raise ProviderError(active.error)
        provider = LiveAdjudicator(ChatTransport(active.config)) if active.config else ScriptedStation()
    path = store.path
    if not path.exists():
        if not create:
            raise HTTPException(404, "That campaign has not been started.")
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            store.initialize(silent_station(campaign))
        except ValueError:
            store.load()
    if store.load().world is None:
        raise HTTPException(409, "This save uses the legacy fixture interface.")
    path = Path(environ.get("STARFORGED_DATASWORN", "data/datasworn")).resolve()
    reference = _scripted_reference(path)
    return PlaySession(store, GameplayController(store, reference=reference), provider, reference)


def _play_call(action):
    try:
        return action()
    except (OperationConflict, StaleRevision) as exc:
        raise HTTPException(409, str(exc)) from exc
    except ProviderError as exc:
        diagnostics = getattr(exc, "diagnostics", None)
        raise HTTPException(503, {"message": str(exc), **diagnostics} if diagnostics else str(exc)) from None
    except TurnRejected as exc:
        raise HTTPException(422, str(exc)) from exc
    except (ValidationError, OSError, sqlite3.Error, ValueError) as exc:
        raise HTTPException(422, "The requested checkpoint could not be validated or read.") from exc


def _same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin and origin != str(request.base_url).rstrip("/"):
        raise HTTPException(403, "Open the game on this local server to submit actions.")


def _alpha_reference():
    return _scripted_reference(Path(environ.get("STARFORGED_DATASWORN", "data/datasworn")).resolve())


@app.get("/api/alpha/setup")
def alpha_setup_options(request: Request):
    _local_settings_request(request)
    from .alpha_setup import setup_options
    return _play_call(lambda: setup_options(_alpha_reference()))


@app.get("/api/alpha/rules")
def alpha_rules(request: Request, query: str = ""):
    _local_settings_request(request)
    from .alpha_reference import catalogue
    return _play_call(lambda: catalogue(_alpha_reference(), query[:160]))


@app.post("/api/alpha/{campaign}")
async def create_alpha(campaign: str, request: Request):
    _local_settings_request(request, write=True)
    from .alpha_setup import CampaignSetup, new_campaign

    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 32768:
            raise HTTPException(413, "Campaign setup is too large")
        raw.extend(chunk)
    try:
        setup = CampaignSetup.model_validate_json(raw)
    except ValidationError:
        raise HTTPException(422, "Check the campaign setup fields and try again") from None

    def create():
        store = _campaign_store(campaign, new_alpha=True)
        if _campaign_store(campaign).path.exists() or store.path.exists():
            raise OperationConflict("A save with that name already exists. Resume it or choose a new name.")
        state = new_campaign(campaign, setup, _alpha_reference())
        store.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            store.initialize(state)
        except ValueError as exc:
            if store.path.exists():
                raise OperationConflict("A save with that name already exists.") from exc
            raise
        return _play_session(campaign, use_provider=False).inspect()

    return await run_in_threadpool(_play_call, create)


@app.get("/api/play/{campaign}")
def read_play(campaign: str):
    return _play_call(lambda: _play_session(campaign, use_provider=False).inspect())


@app.get("/api/play/{campaign}/progress")
async def read_play_progress(campaign: str, request: Request):
    _local_settings_request(request)
    return JSONResponse({"processing": input_progress(_campaign_store(campaign).path)},
                        headers={"Cache-Control": "no-store"})


@app.post("/api/play/{campaign}/start")
def start_play(campaign: str, request: Request):
    _same_origin(request)
    return _play_call(lambda: _play_session(campaign, create=True, use_provider=False).inspect())


@app.post("/api/play/{campaign}/input")
def input_play(campaign: str, user: PlayerInput, request: Request):
    _same_origin(request)
    return _play_call(lambda: _play_session(campaign).submit(user))


@app.post("/api/play/{campaign}/{operation}/{input_id}")
def recover_play(campaign: str, operation: Literal["retry", "set-aside", "narrate"], input_id: str, request: Request):
    _same_origin(request)

    def recover():
        session = _play_session(campaign, use_provider=operation != "set-aside")
        return {"retry": session.retry, "set-aside": session.set_aside, "narrate": session.narrate}[operation](input_id)

    return _play_call(recover)


class CatalogueRequest(WorldRecord):
    model: str | None = None


class ConnectionProbe(WorldRecord):
    ok: Literal[True]


def _local_settings_request(request: Request, *, write: bool = False) -> None:
    host = request.headers.get("host", "")
    if not fullmatch(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?", host, flags=IGNORECASE):
        raise HTTPException(403, "AI settings are available only from the local game origin")
    origin = request.headers.get("origin")
    expected = f"{request.url.scheme}://{host}"
    if ((origin is not None and origin != expected)
        or (write and (origin != expected or request.headers.get("x-starforged-settings") != "1"))):
        raise HTTPException(403, "Open the local game to change or test AI settings")


@app.middleware("http")
async def _settings_cache_control(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith(("/api/ai/", "/api/alpha/")) or request.url.path == "/api/play/config":
        response.headers["Cache-Control"] = "no-store"
    return response


async def _settings_body(request: Request, schema):
    _local_settings_request(request, write=True)
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "AI settings requests require JSON")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 8192:
            raise HTTPException(413, "The AI settings request is too large")
        raw.extend(chunk)
    try:
        return schema.model_validate_json(raw)
    except (ValidationError, ValueError):
        # The default body-validation response includes the rejected input.
        raise HTTPException(422, "Invalid AI settings request") from None


@app.get("/api/ai/settings")
def get_ai_settings(request: Request):
    _local_settings_request(request)
    return settings_store().active().public()


@app.put("/api/ai/settings")
async def save_ai_settings(request: Request):
    update = await _settings_body(request, UpdateSettings)
    return _play_call(lambda: settings_store().update(update).public())


@app.post("/api/ai/provider-defaults")
async def clear_ai_limits(request: Request):
    update = await _settings_body(request, SettingsRevision)
    return _play_call(lambda: settings_store().clear_limits(update.revision).public())


@app.post("/api/ai/reset")
async def reset_ai_settings(request: Request):
    update = await _settings_body(request, SettingsRevision)
    return _play_call(lambda: settings_store().reset(update.revision).public())


@app.post("/api/ai/catalogue")
async def refresh_ai_catalogue(request: Request):
    query = await _settings_body(request, CatalogueRequest)
    return await run_in_threadpool(_play_call, lambda: catalogue(query.model, credential=settings_store().catalogue_key()))


@app.post("/api/ai/test")
async def test_ai_connection(request: Request):
    requested = await _settings_body(request, SettingsRevision)

    def probe():
        active = settings_store().active()
        if active.revision != requested.revision:
            raise StaleRevision("AI settings changed. Reload them before testing")
        if active.error:
            raise ProviderError(active.error)
        if not active.config:
            return {"status": "offline", "revision": active.revision}
        transport = ChatTransport(active.config)
        try:
            transport.ask("connection_test", 'Reply with {"ok":true} only.', {}, TypeAdapter(ConnectionProbe), attempts=1)
        except ProviderError as exc:
            raise HTTPException(
                503, {"message": str(exc), "structured_probe": False, **transport.diagnostics},
            ) from None
        return {"status": "passed", "structured_probe": True, "revision": active.revision, **transport.diagnostics}

    return await run_in_threadpool(_play_call, probe)
