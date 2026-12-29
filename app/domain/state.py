from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

from app.domain.approval import ApprovalSnapshot
from app.domain.models import PolicyDecision

ApprovalStatus = Literal["not_required", "pending", "approved", "rejected"]


class AgentState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    ticket_id: str
    intent: str | None
    pending_tool: str | None
    tool_args: dict[str, object]
    tool_call_id: str | None
    policy_decision: PolicyDecision | None
    approval_status: ApprovalStatus | None
    approval_decided_by: str | None
    approval_reason: str | None
    approval_snapshot: ApprovalSnapshot | None
    result: dict[str, object] | None
    error: str | None
