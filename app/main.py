from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.approvals import router as approvals_router
from app.api.tickets import router as tickets_router
from app.config import Settings
from app.db.connections import initialize_ops_db
from app.graph.checkpoint import open_checkpointer

WEB_DIR = Path(__file__).resolve().parent / "web"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = Settings()
    initialize_ops_db(settings.ops_db_path)
    async with open_checkpointer(settings.checkpoint_db_path) as checkpointer:
        app.state.checkpointer = checkpointer
        yield


app = FastAPI(title="After-Sales Agent", lifespan=lifespan)
app.include_router(tickets_router)
app.include_router(approvals_router)
app.mount("/ui", StaticFiles(directory=WEB_DIR), name="ui")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
async def frontend() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")
