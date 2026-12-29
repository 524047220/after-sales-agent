from pathlib import Path

from app.db.repositories import RefundRepository, RefundRequestResult
from app.domain.models import PolicyDecision, RefundStatus


def request_refund(
    ops_db_path: str | Path,
    *,
    request_id: str,
    thread_id: str,
    tool_call_id: str,
    order_id: str,
    amount_cents: int,
    reason: str,
    policy_decision: PolicyDecision,
    initial_status: RefundStatus = RefundStatus.PENDING,
    approval_granted: bool = False,
) -> RefundRequestResult:
    """Persist a refund request only after authorization by the policy gate."""
    _require_authorized(policy_decision)
    if (
        policy_decision.requires_approval
        and initial_status is RefundStatus.EXECUTED
        and not approval_granted
    ):
        raise PermissionError("approved human decision is required before refund execution")

    return RefundRepository(ops_db_path).request_refund(
        request_id=request_id,
        thread_id=thread_id,
        tool_call_id=tool_call_id,
        order_id=order_id,
        amount_cents=amount_cents,
        reason=reason,
        initial_status=initial_status,
    )


def _require_authorized(decision: PolicyDecision) -> None:
    if not decision.allowed:
        raise PermissionError(f"policy gate denied tool execution: {decision.reason}")
