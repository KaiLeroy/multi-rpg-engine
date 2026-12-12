from functools import lru_cache
from os import environ
from pathlib import Path
from re import fullmatch
import sqlite3
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ValidationError

from .adjudication import PlayerInput, ScriptedSession, ScriptedStation
from .campaign_store import CampaignStore, OperationConflict, StaleRevision
from .controller import GameplayController, TurnRejected
from .live_provider import ChatTransport, LiveAdjudicator, ProviderConfig, ProviderError
from .play_session import PlaySession
from .rules.reference import ReferenceRepository
from .silent_station import silent_station
from .world_engine import project

app = FastAPI(title="Starforged Development Skeleton")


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


def _mode() -> str:
    return environ.get("STARFORGED_AI_MODE", "scripted")


@app.get("/api/play/config")
def play_configuration() -> dict:
    mode = _mode()
    if mode == "scripted":
        return {"mode": mode, "ready": True, "provider": "Offline scripted", "model": None}
    if mode == "live":
        try:
            config = ProviderConfig.from_environment()
        except ProviderError as exc:
            return {"mode": mode, "ready": False, "error": str(exc)}
        return {"mode": mode, "ready": True, "provider": config.label, "model": config.model}
    return {"mode": mode, "ready": False, "error": "Set the server mode to scripted or live."}


def _play_session(campaign: str, *, create: bool = False) -> PlaySession:
    if not fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", campaign):
        raise HTTPException(422, "Use a campaign name with lowercase letters, numbers and hyphens.")
    if _mode() == "scripted":
        provider = ScriptedStation()
    elif _mode() == "live":
        provider = LiveAdjudicator(ChatTransport(ProviderConfig.from_environment()))
    else:
        raise ProviderError("Set the server mode to scripted or live.")
    root = Path(environ.get("STARFORGED_SAVE_DIR", "saves")).resolve()
    path = root / f"{campaign}.sqlite3"
    store = CampaignStore(path)
    if store.path.parent != root:
        raise HTTPException(422, "The campaign file is outside the save directory.")
    if not path.exists():
        if not create:
            raise HTTPException(404, "That campaign has not been started.")
        root.mkdir(parents=True, exist_ok=True)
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
        raise HTTPException(503, str(exc)) from exc
    except TurnRejected as exc:
        raise HTTPException(422, str(exc)) from exc
    except (ValidationError, OSError, sqlite3.Error, ValueError) as exc:
        raise HTTPException(422, "The requested checkpoint could not be validated or read.") from exc


def _same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin and origin != str(request.base_url).rstrip("/"):
        raise HTTPException(403, "Open the game on this local server to submit actions.")


@app.get("/api/play/{campaign}")
def read_play(campaign: str):
    return _play_call(lambda: _play_session(campaign).inspect())


@app.post("/api/play/{campaign}/start")
def start_play(campaign: str, request: Request):
    _same_origin(request)
    return _play_call(lambda: _play_session(campaign, create=True).inspect())


@app.post("/api/play/{campaign}/input")
def input_play(campaign: str, user: PlayerInput, request: Request):
    _same_origin(request)
    return _play_call(lambda: _play_session(campaign).submit(user))


@app.post("/api/play/{campaign}/{operation}/{input_id}")
def recover_play(campaign: str, operation: Literal["retry", "set-aside", "narrate"], input_id: str, request: Request):
    _same_origin(request)

    def recover():
        session = _play_session(campaign)
        return {"retry": session.retry, "set-aside": session.set_aside, "narrate": session.narrate}[operation](input_id)

    return _play_call(recover)
