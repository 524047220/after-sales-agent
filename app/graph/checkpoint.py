from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import aiosqlite
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from app.domain.approval import ApprovalCommand, ApprovalDecision
from app.graph.build import build_graph
from app.llm.base import Planner

DEFAULT_CHECKPOINT_DB_PATH = Path("data/checkpoints.db")
CHECKPOINT_ALLOWED_MODULES = (
    ("app.domain.models", "OrderStatus"),
    ("app.domain.models", "RefundStatus"),
    ("app.domain.models", "RiskLevel"),
    ("app.domain.models", "Order"),
    ("app.domain.models", "PolicyDecision"),
    ("app.domain.approval", "ApprovalSnapshot"),
)


def build_checkpoint_serde() -> JsonPlusSerializer:
    return JsonPlusSerializer(
        allowed_msgpack_modules=CHECKPOINT_ALLOWED_MODULES,
    )


@asynccontextmanager
async def open_checkpointer(
    checkpoint_db_path: str | Path = DEFAULT_CHECKPOINT_DB_PATH,
) -> AsyncIterator[AsyncSqliteSaver]:
    checkpoint_path = Path(checkpoint_db_path).expanduser()
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(str(checkpoint_path)) as connection:
        checkpointer = AsyncSqliteSaver(
            connection,
            serde=build_checkpoint_serde(),
        )
        await checkpointer.setup()
        yield checkpointer


@asynccontextmanager
async def open_persistent_graph(
    *,
    checkpoint_db_path: str | Path = DEFAULT_CHECKPOINT_DB_PATH,
    planner: Planner,
    orders_db_path: str | Path,
    ops_db_path: str | Path,
    actor_id: str,
    threshold_cents: int,
) -> AsyncIterator[Any]:
    async with open_checkpointer(checkpoint_db_path) as checkpointer:
        yield build_graph(
            planner=planner,
            orders_db_path=orders_db_path,
            ops_db_path=ops_db_path,
            actor_id=actor_id,
            threshold_cents=threshold_cents,
            checkpointer=checkpointer,
        )


@asynccontextmanager
async def checkpoint_lifespan(app: Any) -> AsyncIterator[None]:
    """Keep AsyncSqliteSaver open for the full FastAPI application lifespan."""
    async with open_checkpointer() as checkpointer:
        app.state.checkpointer = checkpointer
        yield


async def resume_approval(
    graph: Any,
    *,
    thread_id: str,
    decision: str,
    decided_by: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """Resume once, then return the checkpointed result for repeated decisions."""
    if not thread_id:
        raise ValueError("thread_id must not be empty")
    command = ApprovalCommand(
        decision=decision,
        decided_by=decided_by,
        reason=reason,
    )
    config = {"configurable": {"thread_id": thread_id}}
    snapshot = await graph.aget_state(config)
    values = snapshot.values
    if not isinstance(values, Mapping) or not values:
        raise ValueError(f"no checkpoint found for thread_id {thread_id}")

    approval_status = values.get("approval_status")
    processed = approval_status in {
        ApprovalDecision.APPROVED.value,
        ApprovalDecision.REJECTED.value,
    }
    if processed and not snapshot.interrupts and not snapshot.next:
        return dict(values)
    if not snapshot.interrupts:
        if processed:
            return await graph.ainvoke(None, config)
        raise ValueError(f"thread_id {thread_id} is not waiting for approval")

    return await graph.ainvoke(Command(resume=command.model_dump()), config)


def checkpointer_from_state(app: Any) -> BaseCheckpointSaver:
    checkpointer = getattr(app.state, "checkpointer", None)
    if not isinstance(checkpointer, BaseCheckpointSaver):
        raise RuntimeError("application checkpointer is not initialized")
    return checkpointer
