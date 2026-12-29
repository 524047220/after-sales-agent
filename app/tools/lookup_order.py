from pathlib import Path

from app.db.repositories import OrderRepository, RefundRepository
from app.domain.models import Order, PolicyDecision


def lookup_order(
    orders_db_path: str | Path,
    ops_db_path: str | Path,
    order_id: str,
    *,
    policy_decision: PolicyDecision,
) -> Order | None:
    """Read an order and its active refund status after policy authorization."""
    _require_authorized(policy_decision)
    order = OrderRepository(orders_db_path).get_order(order_id)
    if order is None:
        return None

    active_refund = RefundRepository(ops_db_path).get_active_by_order_id(order_id)
    if active_refund is None:
        return order
    return order.model_copy(update={"active_refund_status": active_refund.status})


def _require_authorized(decision: PolicyDecision) -> None:
    if not decision.allowed:
        raise PermissionError(f"policy gate denied tool execution: {decision.reason}")
