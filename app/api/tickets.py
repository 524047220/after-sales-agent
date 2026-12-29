from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.config import Settings
from app.graph.build import build_graph
from app.llm.base import Planner
from app.llm.openai_planner import OpenAIPlanner
from app.llm.rule_planner import RulePlanner

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/tickets", tags=["tickets"])


class TicketCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=4_000)
    actor_id: str = Field(min_length=1, max_length=128)

    @field_validator("message", "actor_id")
    @classmethod
    def must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


class TicketResponse(BaseModel):
    ticket_id: str
    thread_id: str
    status: str
    approval_status: str | None
    intent: str | None
    result: dict[str, Any]
    approval: dict[str, Any] | None


def get_settings() -> Settings:
    return Settings()


def get_planner(
    settings: Annotated[Settings, Depends(get_settings)],
) -> Planner:
    if settings.planner_mode == "openai":
        if settings.openai_api_key is None:
            raise RuntimeError("OPENAI_API_KEY is required when PLANNER_MODE=openai")
        return OpenAIPlanner(
            api_key=settings.openai_api_key.get_secret_value(),
            base_url=settings.openai_base_url,
            model=settings.openai_model,
            timeout_seconds=settings.openai_timeout_seconds,
        )
    return RulePlanner()


def get_checkpointer(request: Request) -> BaseCheckpointSaver:
    checkpointer = getattr(request.app.state, "checkpointer", None)
    if not isinstance(checkpointer, BaseCheckpointSaver):
        raise RuntimeError("application checkpointer is not initialized")
    return checkpointer


def build_request_graph(
    *,
    settings: Settings,
    planner: Planner,
    checkpointer: BaseCheckpointSaver,
    actor_id: str,
):
    return build_graph(
        planner=planner,
        orders_db_path=settings.orders_db_path,
        ops_db_path=settings.ops_db_path,
        actor_id=actor_id,
        threshold_cents=settings.refund_approval_threshold_cents,
        checkpointer=checkpointer,
    )


@router.post("", response_model=TicketResponse, status_code=status.HTTP_201_CREATED)
async def create_ticket(
    payload: TicketCreateRequest,
    settings: Annotated[Settings, Depends(get_settings)],
    planner: Annotated[Planner, Depends(get_planner)],
    checkpointer: Annotated[BaseCheckpointSaver, Depends(get_checkpointer)],
) -> TicketResponse:
    ticket_id = f"TKT-{uuid4().hex}"
    graph = build_request_graph(
        settings=settings,
        planner=planner,
        checkpointer=checkpointer,
        actor_id=payload.actor_id,
    )
    config = {"configurable": {"thread_id": ticket_id}}

    try:
        values = await graph.ainvoke(
            {
                "messages": [HumanMessage(content=payload.message)],
                "ticket_id": ticket_id,
            },
            config,
        )
    except Exception as error:
        logger.error(
            "ticket processing failed ticket_id=%s error_type=%s",
            ticket_id,
            type(error).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="ticket processing failed",
        ) from error

    snapshot = await graph.aget_state(config)
    response = _ticket_response(
        ticket_id=ticket_id,
        values=values,
        interrupts=snapshot.interrupts,
    )
    logger.info(
        "ticket processed ticket_id=%s status=%s",
        ticket_id,
        response.status,
    )
    return response


@router.get("/{ticket_id}", response_model=TicketResponse)
async def get_ticket(
    ticket_id: str,
    settings: Annotated[Settings, Depends(get_settings)],
    planner: Annotated[Planner, Depends(get_planner)],
    checkpointer: Annotated[BaseCheckpointSaver, Depends(get_checkpointer)],
) -> TicketResponse:
    graph = build_request_graph(
        settings=settings,
        planner=planner,
        checkpointer=checkpointer,
        actor_id="ticket-reader",
    )
    snapshot = await graph.aget_state({"configurable": {"thread_id": ticket_id}})
    if not isinstance(snapshot.values, Mapping) or not snapshot.values:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ticket not found")

    return _ticket_response(
        ticket_id=ticket_id,
        values=snapshot.values,
        interrupts=snapshot.interrupts,
    )


def _ticket_response(
    *,
    ticket_id: str,
    values: Mapping[str, Any],
    interrupts: tuple[Any, ...],
) -> TicketResponse:
    approval_status = _optional_string(values.get("approval_status"))
    result_value = values.get("result")
    result = dict(result_value) if isinstance(result_value, Mapping) else {}
    ticket_status = _ticket_status(
        approval_status=approval_status,
        result=result,
        interrupts=interrupts,
        has_error=bool(values.get("error")),
    )
    return TicketResponse(
        ticket_id=ticket_id,
        thread_id=_optional_string(values.get("ticket_id")) or ticket_id,
        status=ticket_status,
        approval_status=approval_status,
        intent=_optional_string(values.get("intent")),
        result=result,
        approval=_approval_payload(interrupts),
    )


def _ticket_status(
    *,
    approval_status: str | None,
    result: Mapping[str, Any],
    interrupts: tuple[Any, ...],
    has_error: bool,
) -> str:
    result_status = _optional_string(result.get("status"))
    if interrupts or approval_status == "pending":
        return "pending_approval"
    if approval_status == "rejected" or result_status == "denied":
        return "rejected"
    if result_status == "executed":
        return "executed"
    if result_status == "handoff" or has_error:
        return "needs_human"
    if approval_status == "approved":
        return "approved"
    return "open"


def _approval_payload(interrupts: tuple[Any, ...]) -> dict[str, Any] | None:
    if not interrupts:
        return None
    value = getattr(interrupts[0], "value", None)
    if not isinstance(value, Mapping):
        return None

    tool_args = value.get("tool_args")
    safe_args = (
        {
            key: tool_args[key]
            for key in ("order_id", "amount_cents")
            if key in tool_args
        }
        if isinstance(tool_args, Mapping)
        else {}
    )
    return {
        "ticket_id": value.get("ticket_id"),
        "tool_call_id": value.get("tool_call_id"),
        "tool_name": value.get("tool_name"),
        "tool_args": safe_args,
        "policy_decision": value.get("policy_decision"),
    }


def _optional_string(value: object) -> str | None:
    return value if isinstance(value, str) and value else None
