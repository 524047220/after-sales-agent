from __future__ import annotations

import logging
import secrets
from collections.abc import Mapping
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, status
from langgraph.checkpoint.base import BaseCheckpointSaver
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.api.tickets import (
    TicketResponse,
    _ticket_response,
    build_request_graph,
    get_checkpointer,
    get_planner,
    get_settings,
)
from app.config import Settings
from app.db.repositories import OrderRepository
from app.graph.checkpoint import resume_approval
from app.llm.base import Planner

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/tickets", tags=["approvals"])


class ApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approved", "rejected"]
    approver_id: str = Field(min_length=1, max_length=128)
    reason: str | None = Field(default=None, max_length=1_000)

    @field_validator("approver_id")
    @classmethod
    def approver_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


def require_approver_token(
    settings: Annotated[Settings, Depends(get_settings)],
    x_approver_token: Annotated[
        str | None,
        Header(alias="X-Approver-Token"),
    ] = None,
) -> None:
    configured_token = settings.approver_token
    expected = (
        configured_token.get_secret_value()
        if configured_token is not None
        else None
    )
    if (
        not x_approver_token
        or not expected
        or not secrets.compare_digest(x_approver_token, expected)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid approver token",
            headers={"WWW-Authenticate": "ApproverToken"},
        )


@router.post("/{ticket_id}/approval", response_model=TicketResponse)
async def decide_approval(
    ticket_id: str,
    payload: ApprovalRequest,
    settings: Annotated[Settings, Depends(get_settings)],
    planner: Annotated[Planner, Depends(get_planner)],
    checkpointer: Annotated[BaseCheckpointSaver, Depends(get_checkpointer)],
    _: Annotated[None, Depends(require_approver_token)],
) -> TicketResponse:
    config = {"configurable": {"thread_id": ticket_id}}
    reader_graph = build_request_graph(
        settings=settings,
        planner=planner,
        checkpointer=checkpointer,
        actor_id="approval-reader",
    )
    snapshot = await reader_graph.aget_state(config)
    if not isinstance(snapshot.values, Mapping) or not snapshot.values:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ticket not found")

    actor_id = _actor_id_for_approval(settings, snapshot.values)
    graph = build_request_graph(
        settings=settings,
        planner=planner,
        checkpointer=checkpointer,
        actor_id=actor_id,
    )
    try:
        await resume_approval(
            graph,
            thread_id=ticket_id,
            decision=payload.decision,
            decided_by=payload.approver_id,
            reason=payload.reason,
        )
    except ValueError as error:
        logger.warning(
            "approval rejected ticket_id=%s error_type=%s",
            ticket_id,
            type(error).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="ticket is not waiting for approval",
        ) from error
    except Exception as error:
        logger.error(
            "approval processing failed ticket_id=%s error_type=%s",
            ticket_id,
            type(error).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="approval processing failed",
        ) from error

    updated = await graph.aget_state(config)
    response = _ticket_response(
        ticket_id=ticket_id,
        values=updated.values,
        interrupts=updated.interrupts,
    )
    logger.info(
        "approval processed ticket_id=%s status=%s",
        ticket_id,
        response.status,
    )
    return response


def _actor_id_for_approval(
    settings: Settings,
    values: Mapping[str, Any],
) -> str:
    tool_args = values.get("tool_args")
    if not isinstance(tool_args, Mapping):
        return ""
    order_id = tool_args.get("order_id")
    if not isinstance(order_id, str) or not order_id:
        return ""
    order = OrderRepository(settings.orders_db_path).get_order(order_id)
    return order.customer_id if order is not None else ""
