from __future__ import annotations

from app.domain.state import AgentState
from app.llm.base import Intent

READ_TOOLS = frozenset({"lookup_order"})
WRITE_TOOLS = frozenset({"request_refund", "update_address"})


def route_intent(state: AgentState) -> str:
    intent = state.get("intent")
    if intent in {Intent.POLICY.value, Intent.POLICY_INQUIRY.value}:
        return "policy_qa"
    if intent in {
        Intent.ORDER_LOOKUP.value,
        Intent.ORDER_QUERY.value,
        Intent.LOGISTICS.value,
    }:
        return "order_query"
    if intent == Intent.REFUND.value:
        return "refund"
    if intent == Intent.ADDRESS_CHANGE.value:
        return "address_change"
    return "clarify"


def route_after_planning(state: AgentState) -> str:
    if state.get("pending_tool") is None:
        return "clarify"
    return "policy_gate"


def route_after_policy(state: AgentState) -> str:
    decision = state.get("policy_decision")
    if decision is None or not decision.allowed:
        return "denied"

    pending_tool = state.get("pending_tool")
    if pending_tool in READ_TOOLS:
        return "execute_read"
    if pending_tool not in WRITE_TOOLS:
        return "denied"

    if not decision.requires_approval:
        return "execute_write"

    approval_status = state.get("approval_status")
    if approval_status == "approved":
        return "execute_write"
    if approval_status == "rejected":
        return "denied"
    return "needs_approval"


def route_after_recheck(state: AgentState) -> str:
    result = state.get("result") or {}
    if result.get("status") == "handoff":
        return "handoff"
    if state.get("approval_status") == "rejected":
        return "end"
    return route_after_policy(state)
