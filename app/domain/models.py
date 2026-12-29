from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class OrderStatus(StrEnum):
    PAID_UNSHIPPED = "paid_unshipped"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    REFUNDED = "refunded"


class RefundStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    EXECUTED = "executed"
    REJECTED = "rejected"
    FAILED = "failed"
    RETRY = "retry"
    HANDOFF = "handoff"


class RiskLevel(StrEnum):
    LOW = "low"
    HIGH = "high"


class PolicyReason(StrEnum):
    ALLOWED = "allowed"
    APPROVAL_REQUIRED = "approval_required"
    UNKNOWN_TOOL = "unknown_tool"
    ORDER_NOT_FOUND = "order_not_found"
    ORDER_NOT_OWNED = "order_not_owned"
    INVALID_AMOUNT = "invalid_amount"
    AMOUNT_EXCEEDS_ORDER = "amount_exceeds_order"
    ORDER_REFUNDED = "order_refunded"
    ACTIVE_REFUND_EXISTS = "active_refund_exists"
    INVALID_ADDRESS = "invalid_address"
    ADDRESS_CHANGE_NOT_ALLOWED = "address_change_not_allowed"
    INVALID_THRESHOLD = "invalid_threshold"


class Order(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    order_id: str
    customer_id: str
    amount_cents: int = Field(strict=True, ge=0)
    status: OrderStatus
    address: str
    active_refund_status: RefundStatus | None = None


class PolicyDecision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    allowed: bool
    requires_approval: bool
    risk_level: RiskLevel
    reason: str
    policy_version: str
