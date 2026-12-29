from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.domain.models import Order, OrderStatus


class ApprovalDecision(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"


class ApprovalCommand(BaseModel):
    """Validated command returned by the human approval interface."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: Literal["approved", "rejected"]
    decided_by: str = Field(min_length=1)
    reason: str | None = None

    @field_validator("decided_by")
    @classmethod
    def decided_by_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("decided_by must not be blank")
        return value


class ApprovalSnapshot(BaseModel):
    """Order facts captured by policy_gate before the human decision."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    order_id: str = Field(min_length=1)
    order_status: OrderStatus
    order_amount_cents: int = Field(strict=True, ge=0)
    requested_amount_cents: int = Field(strict=True, gt=0)

    @classmethod
    def from_order(cls, order: Order, requested_amount_cents: int) -> ApprovalSnapshot:
        return cls(
            order_id=order.order_id,
            order_status=order.status,
            order_amount_cents=order.amount_cents,
            requested_amount_cents=requested_amount_cents,
        )


class RecheckResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    handoff: bool
    reason: str | None = None


def parse_approval_command(value: object) -> ApprovalCommand | None:
    """Normalize a resume payload without trusting arbitrary checkpoint input."""
    if isinstance(value, ApprovalCommand):
        return value
    if isinstance(value, ApprovalDecision):
        value = value.value
    if isinstance(value, str):
        value = {"decision": value, "decided_by": "unknown"}
    if not isinstance(value, Mapping):
        return None
    try:
        return ApprovalCommand.model_validate(dict(value))
    except ValidationError:
        return None


def recheck_approval(
    snapshot: ApprovalSnapshot | None,
    current_order: Order | None,
) -> RecheckResult:
    """Compare approval-time order facts with the current read-only snapshot."""
    if snapshot is None:
        return RecheckResult(handoff=True, reason="approval_context_missing")
    if current_order is None:
        return RecheckResult(handoff=True, reason="order_not_found")
    if current_order.order_id != snapshot.order_id:
        return RecheckResult(handoff=True, reason="order_changed")
    if current_order.status is OrderStatus.REFUNDED:
        return RecheckResult(handoff=True, reason="order_refunded")
    if current_order.status in {OrderStatus.SHIPPED, OrderStatus.DELIVERED}:
        return RecheckResult(handoff=True, reason="order_status_changed")
    if current_order.status is not snapshot.order_status:
        return RecheckResult(handoff=True, reason="order_status_changed")
    if current_order.amount_cents != snapshot.order_amount_cents:
        return RecheckResult(handoff=True, reason="order_amount_changed")
    return RecheckResult(handoff=False)
