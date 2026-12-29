from pathlib import Path

from app.db.repositories import (
    AddressChangeRecord,
    AddressChangeRepository,
    OrderRepository,
)
from app.domain.models import PolicyDecision


def update_address(
    orders_db_path: str | Path,
    ops_db_path: str | Path,
    *,
    request_id: str,
    thread_id: str,
    tool_call_id: str,
    ticket_id: str,
    order_id: str,
    new_address: str,
    policy_decision: PolicyDecision,
) -> AddressChangeRecord:
    """Record a pending address change without mutating the order database."""
    _require_authorized(policy_decision)
    order = OrderRepository(orders_db_path).get_order(order_id)
    if order is None:
        raise LookupError(f"order not found: {order_id}")

    return AddressChangeRepository(ops_db_path).request_change(
        request_id=request_id,
        thread_id=thread_id,
        tool_call_id=tool_call_id,
        ticket_id=ticket_id,
        order_id=order_id,
        old_address=order.address,
        new_address=new_address,
    )


def _require_authorized(decision: PolicyDecision) -> None:
    if not decision.allowed:
        raise PermissionError(f"policy gate denied tool execution: {decision.reason}")
