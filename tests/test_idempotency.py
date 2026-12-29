import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.db.connections import connect_ops, initialize_ops_db, initialize_orders_db
from app.domain.models import PolicyDecision, RefundStatus, RiskLevel
from app.tools.request_refund import request_refund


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


def call_request_refund(
    ops_path: Path,
    decision: PolicyDecision,
    *,
    request_id: str,
    tool_call_id: str,
    status: RefundStatus = RefundStatus.PENDING,
):
    return request_refund(
        ops_path,
        request_id=request_id,
        thread_id="thread-001",
        tool_call_id=tool_call_id,
        order_id="ORD-0001",
        amount_cents=1_000,
        reason="商品破损",
        policy_decision=decision,
        initial_status=status,
    )


def count_refunds(ops_path: Path) -> int:
    with connect_ops(ops_path) as connection:
        return connection.execute("SELECT COUNT(*) FROM refund_requests").fetchone()[0]


def test_same_request_id_called_three_times_creates_one_refund(
    database_paths: tuple[Path, Path],
    allowed_decision: PolicyDecision,
) -> None:
    _, ops_path = database_paths
    request_id = "thread-001:call-001"

    results = [
        call_request_refund(
            ops_path,
            allowed_decision,
            request_id=request_id,
            tool_call_id="call-001",
        )
        for _ in range(3)
    ]

    assert [result.outcome for result in results] == ["created", "replayed", "replayed"]
    assert count_refunds(ops_path) == 1


def test_same_order_with_two_request_ids_has_at_most_one_active_refund(
    database_paths: tuple[Path, Path],
    allowed_decision: PolicyDecision,
) -> None:
    _, ops_path = database_paths
    first = call_request_refund(
        ops_path,
        allowed_decision,
        request_id="thread-001:call-001",
        tool_call_id="call-001",
    )
    second = call_request_refund(
        ops_path,
        allowed_decision,
        request_id="thread-001:call-002",
        tool_call_id="call-002",
    )

    assert first.outcome == "created"
    assert second.outcome == "active_conflict"
    assert second.record.request_id == first.record.request_id
    assert count_refunds(ops_path) == 1


def test_executed_request_is_returned_without_inserting_again(
    database_paths: tuple[Path, Path],
    allowed_decision: PolicyDecision,
) -> None:
    _, ops_path = database_paths
    request_id = "thread-001:call-001"
    first = call_request_refund(
        ops_path,
        allowed_decision,
        request_id=request_id,
        tool_call_id="call-001",
        status=RefundStatus.EXECUTED,
    )
    replay = call_request_refund(
        ops_path,
        allowed_decision,
        request_id=request_id,
        tool_call_id="call-001",
        status=RefundStatus.EXECUTED,
    )

    assert first.outcome == "created"
    assert replay.outcome == "replayed"
    assert replay.record.status is RefundStatus.EXECUTED
    assert count_refunds(ops_path) == 1


def test_concurrent_distinct_request_ids_create_one_active_refund(
    database_paths: tuple[Path, Path],
    allowed_decision: PolicyDecision,
) -> None:
    _, ops_path = database_paths
    barrier = threading.Barrier(2)
    results = []
    errors: list[BaseException] = []

    def worker(tool_call_id: str) -> None:
        try:
            barrier.wait(timeout=5)
            results.append(
                call_request_refund(
                    ops_path,
                    allowed_decision,
                    request_id=f"thread-001:{tool_call_id}",
                    tool_call_id=tool_call_id,
                )
            )
        except BaseException as error:
            errors.append(error)

    threads = [
        threading.Thread(target=worker, args=(f"call-{index}",))
        for index in (1, 2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert sorted(result.outcome.value for result in results) == [
        "active_conflict",
        "created",
    ]
    assert count_refunds(ops_path) == 1


def test_audit_failure_rolls_back_refund_without_partial_rows(
    database_paths: tuple[Path, Path],
    allowed_decision: PolicyDecision,
) -> None:
    _, ops_path = database_paths
    with connect_ops(ops_path) as connection:
        connection.execute(
            """
            CREATE TRIGGER fail_audit_insert
            BEFORE INSERT ON audit_logs
            BEGIN
                SELECT RAISE(ABORT, 'forced audit failure');
            END
            """
        )

    with pytest.raises(sqlite3.IntegrityError, match="forced audit failure"):
        call_request_refund(
            ops_path,
            allowed_decision,
            request_id="thread-001:call-001",
            tool_call_id="call-001",
        )

    with connect_ops(ops_path) as connection:
        refund_count = connection.execute("SELECT COUNT(*) FROM refund_requests").fetchone()[0]
        audit_count = connection.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]
    assert refund_count == 0
    assert audit_count == 0
