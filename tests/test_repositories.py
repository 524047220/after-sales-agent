import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.db.connections import connect_ops, initialize_ops_db, initialize_orders_db
from app.db.repositories import OrderRepository, PolicyRepository
from app.domain.models import PolicyDecision, RefundStatus, RiskLevel
from app.tools.lookup_order import lookup_order
from app.tools.lookup_policy import lookup_policy
from app.tools.request_refund import request_refund
from app.tools.update_address import update_address


@pytest.fixture
def database_paths(tmp_path: Path) -> Iterator[tuple[Path, Path]]:
    orders_path = tmp_path / "orders.db"
    ops_path = tmp_path / "ops.db"
    initialize_orders_db(orders_path, seed=True)
    initialize_ops_db(ops_path)
    yield orders_path, ops_path


@pytest.fixture
def allowed_decision() -> PolicyDecision:
    return PolicyDecision(
        allowed=True,
        requires_approval=False,
        risk_level=RiskLevel.LOW,
        reason="allowed",
        policy_version="1.0.0",
    )


def insert_policy(
    ops_path: Path,
    policy_key: str,
    *,
    enabled: int = 1,
    threshold_cents: int = 50_000,
) -> None:
    with connect_ops(ops_path) as connection:
        connection.execute(
            """
            INSERT INTO policies (
                policy_key, enabled, refund_approval_threshold_cents, version, updated_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                policy_key,
                enabled,
                threshold_cents,
                "2026.11",
                "2026-11-21T00:00:00+08:00",
            ),
        )


def test_order_repository_reads_orders_without_writing(
    database_paths: tuple[Path, Path],
) -> None:
    orders_path, _ = database_paths
    repository = OrderRepository(orders_path)

    order = repository.get_order("ORD-0001")

    assert order is not None
    assert order.order_id == "ORD-0001"
    assert order.customer_id == "CUST-001"
    assert order.amount_cents == 2_030


def test_policy_lookup_returns_keyword_matches_with_policy_id(
    database_paths: tuple[Path, Path],
    allowed_decision: PolicyDecision,
) -> None:
    _, ops_path = database_paths
    for policy_key in (
        "退款政策-高额审批",
        "退款政策-到账时间",
        "退款政策-拒绝条件",
        "地址修改政策",
    ):
        insert_policy(ops_path, policy_key)

    matches = lookup_policy(
        ops_path,
        "退款",
        policy_decision=allowed_decision,
    )

    assert len(matches) == 3
    assert all("退款" in match.policy_id for match in matches)
    assert {match.policy_id for match in matches} == {
        "退款政策-到账时间",
        "退款政策-拒绝条件",
        "退款政策-高额审批",
    }


def test_policy_repository_uses_parameterized_keyword_search(
    database_paths: tuple[Path, Path],
) -> None:
    _, ops_path = database_paths
    insert_policy(ops_path, "100%退款政策")
    insert_policy(ops_path, "普通退款政策")
    repository = PolicyRepository(ops_path)

    matches = repository.search("100%")

    assert [match.policy_id for match in matches] == ["100%退款政策"]


def test_request_refund_writes_business_record_and_audit(
    database_paths: tuple[Path, Path],
    allowed_decision: PolicyDecision,
) -> None:
    _, ops_path = database_paths

    result = request_refund(
        ops_path,
        request_id="thread-001:call-001",
        thread_id="thread-001",
        tool_call_id="call-001",
        order_id="ORD-0001",
        amount_cents=1_000,
        reason="商品破损",
        policy_decision=allowed_decision,
    )

    assert result.record.status is RefundStatus.PENDING
    assert result.outcome == "created"
    with connect_ops(ops_path) as connection:
        refund_count = connection.execute("SELECT COUNT(*) FROM refund_requests").fetchone()[0]
        audit = connection.execute(
            "SELECT event_type, request_id, thread_id, tool_call_id FROM audit_logs"
        ).fetchone()

    assert refund_count == 1
    assert audit is not None
    assert tuple(audit) == (
        "tool.request_refund",
        "thread-001:call-001",
        "thread-001",
        "call-001",
    )


def test_lookup_order_includes_active_refund_without_mutating_orders(
    database_paths: tuple[Path, Path],
    allowed_decision: PolicyDecision,
) -> None:
    orders_path, ops_path = database_paths
    request_refund(
        ops_path,
        request_id="thread-001:call-001",
        thread_id="thread-001",
        tool_call_id="call-001",
        order_id="ORD-0001",
        amount_cents=1_000,
        reason="商品破损",
        policy_decision=allowed_decision,
    )

    order = lookup_order(
        orders_path,
        ops_path,
        "ORD-0001",
        policy_decision=allowed_decision,
    )

    assert order is not None
    assert order.active_refund_status is RefundStatus.PENDING
    with sqlite3.connect(f"file:{orders_path.resolve().as_posix()}?mode=ro", uri=True) as conn:
        stored_address = conn.execute(
            "SELECT address FROM orders WHERE order_id = ?",
            ("ORD-0001",),
        ).fetchone()[0]
    assert stored_address == order.address


def test_update_address_only_writes_address_request(
    database_paths: tuple[Path, Path],
    allowed_decision: PolicyDecision,
) -> None:
    orders_path, ops_path = database_paths

    result = update_address(
        orders_path,
        ops_path,
        request_id="thread-address:call-001",
        thread_id="thread-address",
        tool_call_id="call-001",
        ticket_id="TKT-001",
        order_id="ORD-0001",
        new_address="上海市徐汇区测试路88号",
        policy_decision=allowed_decision,
    )

    assert result.new_address == "上海市徐汇区测试路88号"
    assert result.status == "pending"
    with connect_ops(ops_path) as connection:
        request_count = connection.execute(
            "SELECT COUNT(*) FROM address_change_requests"
        ).fetchone()[0]
        audit_count = connection.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE event_type = 'tool.update_address'"
        ).fetchone()[0]
    with sqlite3.connect(f"file:{orders_path.resolve().as_posix()}?mode=ro", uri=True) as conn:
        stored_address = conn.execute(
            "SELECT address FROM orders WHERE order_id = ?",
            ("ORD-0001",),
        ).fetchone()[0]

    assert request_count == 1
    assert audit_count == 1
    assert stored_address != "上海市徐汇区测试路88号"


def test_update_address_is_idempotent_by_request_id(
    database_paths: tuple[Path, Path],
    allowed_decision: PolicyDecision,
) -> None:
    orders_path, ops_path = database_paths
    request = {
        "request_id": "thread-address:call-001",
        "thread_id": "thread-address",
        "tool_call_id": "call-001",
        "ticket_id": "TKT-001",
        "order_id": "ORD-0001",
        "new_address": "上海市徐汇区测试路88号",
        "policy_decision": allowed_decision,
    }

    first = update_address(orders_path, ops_path, **request)
    second = update_address(orders_path, ops_path, **request)

    assert first.outcome == "created"
    assert second.outcome == "replayed"
    assert first.address_request_id == second.address_request_id
    with connect_ops(ops_path) as connection:
        request_count = connection.execute(
            "SELECT COUNT(*) FROM address_change_requests"
        ).fetchone()[0]
        audit_count = connection.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE event_type = 'tool.update_address'"
        ).fetchone()[0]
    assert request_count == 1
    assert audit_count == 2


def test_denied_tool_decision_has_no_side_effect(
    database_paths: tuple[Path, Path],
) -> None:
    _, ops_path = database_paths
    denied = PolicyDecision(
        allowed=False,
        requires_approval=False,
        risk_level=RiskLevel.HIGH,
        reason="order_not_owned",
        policy_version="1.0.0",
    )

    with pytest.raises(PermissionError, match="policy gate"):
        request_refund(
            ops_path,
            request_id="thread-001:call-001",
            thread_id="thread-001",
            tool_call_id="call-001",
            order_id="ORD-0001",
            amount_cents=1_000,
            reason="商品破损",
            policy_decision=denied,
        )

    with connect_ops(ops_path) as connection:
        refund_count = connection.execute("SELECT COUNT(*) FROM refund_requests").fetchone()[0]
        audit_count = connection.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]
    assert refund_count == 0
    assert audit_count == 0
