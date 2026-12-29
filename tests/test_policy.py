import pytest
from pydantic import ValidationError

from app.domain.models import Order, OrderStatus, RefundStatus
from app.domain.policy import POLICY_VERSION, evaluate


@pytest.fixture
def order() -> Order:
    return Order(
        order_id="ORD-0001",
        customer_id="CUST-0001",
        amount_cents=10_000,
        status=OrderStatus.PAID_UNSHIPPED,
        address="上海市浦东新区",
    )


def evaluate_refund(
    order: Order | None,
    amount_cents: object,
    *,
    actor_id: str = "CUST-0001",
    threshold_cents: int = 5_000,
):
    return evaluate(
        "request_refund",
        {"order_id": "ORD-0001", "amount_cents": amount_cents},
        order,
        actor_id,
        threshold_cents,
    )


def test_lookup_order_allows_owner(order: Order) -> None:
    decision = evaluate(
        "lookup_order",
        {"order_id": order.order_id},
        order,
        "CUST-0001",
        5_000,
    )

    assert decision.allowed is True
    assert decision.requires_approval is False
    assert decision.risk_level == "low"
    assert decision.reason == "allowed"
    assert decision.policy_version == POLICY_VERSION


def test_lookup_policy_allows_owner(order: Order) -> None:
    decision = evaluate(
        "lookup_policy",
        {"order_id": order.order_id, "policy_key": "refund"},
        order,
        "CUST-0001",
        5_000,
    )

    assert decision.allowed is True
    assert decision.requires_approval is False
    assert decision.reason == "allowed"


def test_lookup_order_rejects_missing_order(order: Order) -> None:
    decision = evaluate(
        "lookup_order",
        {"order_id": order.order_id},
        None,
        "CUST-0001",
        5_000,
    )

    assert decision.allowed is False
    assert decision.requires_approval is False
    assert decision.reason == "order_not_found"


def test_lookup_order_rejects_other_customer(order: Order) -> None:
    decision = evaluate(
        "lookup_order",
        {"order_id": order.order_id},
        order,
        "CUST-OTHER",
        5_000,
    )

    assert decision.allowed is False
    assert decision.requires_approval is False
    assert decision.reason == "order_not_owned"


def test_unknown_tool_is_rejected(order: Order) -> None:
    decision = evaluate(
        "delete_order",
        {"order_id": order.order_id},
        order,
        "CUST-0001",
        5_000,
    )

    assert decision.allowed is False
    assert decision.requires_approval is False
    assert decision.risk_level == "high"
    assert decision.reason == "unknown_tool"


def test_refund_rejects_missing_order(order: Order) -> None:
    decision = evaluate_refund(None, 1_000)

    assert decision.allowed is False
    assert decision.reason == "order_not_found"


def test_refund_rejects_other_customer(order: Order) -> None:
    decision = evaluate_refund(order, 1_000, actor_id="CUST-OTHER")

    assert decision.allowed is False
    assert decision.reason == "order_not_owned"


def test_refund_rejects_zero_amount(order: Order) -> None:
    decision = evaluate_refund(order, 0)

    assert decision.allowed is False
    assert decision.reason == "invalid_amount"


@pytest.mark.parametrize("amount_cents", [-1, 1.5, "1000", True])
def test_refund_rejects_non_positive_or_non_integer_amount(
    order: Order, amount_cents: object
) -> None:
    decision = evaluate_refund(order, amount_cents)

    assert decision.allowed is False
    assert decision.reason == "invalid_amount"


def test_refund_rejects_amount_above_order_total(order: Order) -> None:
    decision = evaluate_refund(order, 10_001)

    assert decision.allowed is False
    assert decision.reason == "amount_exceeds_order"


def test_refund_rejects_refunded_order(order: Order) -> None:
    refunded_order = order.model_copy(update={"status": OrderStatus.REFUNDED})

    decision = evaluate_refund(refunded_order, 1_000)

    assert decision.allowed is False
    assert decision.reason == "order_refunded"


def test_refund_rejects_active_refund(order: Order) -> None:
    order_with_active_refund = order.model_copy(
        update={"active_refund_status": RefundStatus.PENDING}
    )

    decision = evaluate_refund(order_with_active_refund, 1_000)

    assert decision.allowed is False
    assert decision.reason == "active_refund_exists"


def test_refund_at_or_below_threshold_is_low_risk(order: Order) -> None:
    decision = evaluate_refund(order, 5_000)

    assert decision.allowed is True
    assert decision.requires_approval is False
    assert decision.risk_level == "low"
    assert decision.reason == "allowed"


def test_refund_above_threshold_requires_high_risk_approval(order: Order) -> None:
    decision = evaluate_refund(order, 5_001)

    assert decision.allowed is True
    assert decision.requires_approval is True
    assert decision.risk_level == "high"
    assert decision.reason == "approval_required"


def test_update_address_allows_paid_unshipped_order(order: Order) -> None:
    decision = evaluate(
        "update_address",
        {"order_id": order.order_id, "new_address": "上海市徐汇区"},
        order,
        "CUST-0001",
        5_000,
    )

    assert decision.allowed is True
    assert decision.requires_approval is False
    assert decision.reason == "allowed"


@pytest.mark.parametrize("new_address", [None, "", "   "])
def test_update_address_rejects_missing_or_blank_address(
    order: Order, new_address: object
) -> None:
    decision = evaluate(
        "update_address",
        {"order_id": order.order_id, "new_address": new_address},
        order,
        "CUST-0001",
        5_000,
    )

    assert decision.allowed is False
    assert decision.reason == "invalid_address"


@pytest.mark.parametrize(
    "status",
    [OrderStatus.SHIPPED, OrderStatus.DELIVERED, OrderStatus.REFUNDED],
)
def test_update_address_rejects_non_paid_unshipped_order(
    order: Order, status: OrderStatus
) -> None:
    changed_order = order.model_copy(update={"status": status})

    decision = evaluate(
        "update_address",
        {"order_id": order.order_id, "new_address": "上海市徐汇区"},
        changed_order,
        "CUST-0001",
        5_000,
    )

    assert decision.allowed is False
    assert decision.reason == "address_change_not_allowed"


def test_policy_decisions_are_immutable(order: Order) -> None:
    decision = evaluate_refund(order, 1_000)

    with pytest.raises(ValidationError, match="frozen"):
        decision.allowed = False
