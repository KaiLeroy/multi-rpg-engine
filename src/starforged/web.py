from pathlib import Path
from typing import Literal

from fastapi import FastAPI
from fastapi.responses import FileResponse
from pydantic import BaseModel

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
