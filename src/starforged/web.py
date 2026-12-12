from functools import lru_cache
from os import environ
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ValidationError

from .adjudication import PlayerInput, ScriptedSession, ScriptedStation
from .campaign_store import CampaignStore, OperationConflict, StaleRevision
from .controller import GameplayController, TurnRejected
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
