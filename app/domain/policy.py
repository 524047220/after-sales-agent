from collections.abc import Mapping
from typing import Final

from app.domain.models import (
    Order,
    OrderStatus,
    PolicyDecision,
    PolicyReason,
    RefundStatus,
    RiskLevel,
)

POLICY_VERSION: Final = "1.0.0"

TOOL_WHITELIST: Final = frozenset(
    {
        "lookup_order",
        "lookup_policy",
        "request_refund",
        "update_address",
    }
)

ACTIVE_REFUND_STATUSES: Final = frozenset(
    {
        RefundStatus.PENDING,
        RefundStatus.APPROVED,
        RefundStatus.EXECUTED,
    }
)


def _decision(
    *,
    allowed: bool,
    requires_approval: bool,
    risk_level: RiskLevel,
    reason: PolicyReason,
) -> PolicyDecision:
    return PolicyDecision(
        allowed=allowed,
        requires_approval=requires_approval,
        risk_level=risk_level,
        reason=reason,
        policy_version=POLICY_VERSION,
    )


def _reject(reason: PolicyReason) -> PolicyDecision:
    return _decision(
        allowed=False,
        requires_approval=False,
        risk_level=RiskLevel.HIGH,
        reason=reason,
    )


def _allow(*, requires_approval: bool = False) -> PolicyDecision:
    return _decision(
        allowed=True,
        requires_approval=requires_approval,
        risk_level=RiskLevel.HIGH if requires_approval else RiskLevel.LOW,
        reason=PolicyReason.APPROVAL_REQUIRED if requires_approval else PolicyReason.ALLOWED,
    )


def _is_valid_amount(amount_cents: object) -> bool:
    return type(amount_cents) is int and amount_cents > 0


def evaluate(
    tool: str,
    args: Mapping[str, object],
    order: Order | None,
    actor_id: str,
    threshold_cents: int,
) -> PolicyDecision:
    """Evaluate a proposed tool call without side effects or external dependencies."""
    if tool not in TOOL_WHITELIST:
        return _reject(PolicyReason.UNKNOWN_TOOL)

    if order is None:
        return _reject(PolicyReason.ORDER_NOT_FOUND)

    if order.customer_id != actor_id:
        return _reject(PolicyReason.ORDER_NOT_OWNED)

    if tool in {"lookup_order", "lookup_policy"}:
        return _allow()

    if tool == "request_refund":
        return _evaluate_refund(args, order, threshold_cents)

    if tool == "update_address":
        new_address = args.get("new_address")
        if not isinstance(new_address, str) or not new_address.strip():
            return _reject(PolicyReason.INVALID_ADDRESS)
        if order.status is not OrderStatus.PAID_UNSHIPPED:
            return _reject(PolicyReason.ADDRESS_CHANGE_NOT_ALLOWED)
        return _allow()

    return _reject(PolicyReason.UNKNOWN_TOOL)


def _evaluate_refund(
    args: Mapping[str, object],
    order: Order,
    threshold_cents: int,
) -> PolicyDecision:
    amount_cents = args.get("amount_cents")
    if not _is_valid_amount(amount_cents):
        return _reject(PolicyReason.INVALID_AMOUNT)

    if order.status is OrderStatus.REFUNDED:
        return _reject(PolicyReason.ORDER_REFUNDED)

    if order.active_refund_status in ACTIVE_REFUND_STATUSES:
        return _reject(PolicyReason.ACTIVE_REFUND_EXISTS)

    if amount_cents > order.amount_cents:
        return _reject(PolicyReason.AMOUNT_EXCEEDS_ORDER)

    if type(threshold_cents) is not int or threshold_cents < 0:
        return _reject(PolicyReason.INVALID_THRESHOLD)

    return _allow(requires_approval=amount_cents > threshold_cents)
