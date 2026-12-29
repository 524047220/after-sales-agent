from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.db.connections import (
    connect_ops,
    connect_orders_readonly,
    initialize_ops_db,
    initialize_orders_db,
)
from app.domain.models import RefundStatus
from app.graph.build import build_graph
from app.llm.base import Intent, ToolCall
from app.llm.scripted_planner import ScriptedPlanner


@pytest.fixture
def database_paths(tmp_path: Path) -> Iterator[tuple[Path, Path]]:
    orders_path = tmp_path / "orders.db"
    ops_path = tmp_path / "ops.db"
    initialize_orders_db(orders_path, seed=True)
    initialize_ops_db(ops_path)
    with connect_ops(ops_path) as connection:
        connection.execute(
            """
            INSERT INTO policies (
                policy_key, enabled, refund_approval_threshold_cents, version, updated_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                "退款政策",
                1,
                1_000,
                "2026.11",
                "2026-11-21T00:00:00+08:00",
            ),
        )
    yield orders_path, ops_path


def invoke_graph(
    graph,
    message: str,
    *,
    ticket_id: str,
    thread_id: str,
):
    return graph.invoke(
        {
            "messages": [HumanMessage(content=message)],
            "ticket_id": ticket_id,
        },
        {"configurable": {"thread_id": thread_id}},
    )


def test_policy_question_retrieves_answer(database_paths: tuple[Path, Path]) -> None:
    orders_path, ops_path = database_paths
    graph = build_graph(
        planner=ScriptedPlanner(intents=[Intent.POLICY]),
        orders_db_path=orders_path,
        ops_db_path=ops_path,
        actor_id="CUST-001",
        threshold_cents=1_000,
        checkpointer=InMemorySaver(),
    )

    result = invoke_graph(
        graph,
        "退款政策是什么？",
        ticket_id="TKT-POLICY",
        thread_id="thread-policy",
    )

    assert result["intent"] == Intent.POLICY
    assert result["pending_tool"] is None
    assert result["result"]["references"] == ["退款政策"]
    assert "退款政策" in result["result"]["answer"]
    assert any(
        isinstance(message, AIMessage) and "退款政策" in str(message.content)
        for message in result["messages"]
    )


def test_order_query_is_authorized_and_read(database_paths: tuple[Path, Path]) -> None:
    orders_path, ops_path = database_paths
    graph = build_graph(
        planner=ScriptedPlanner(
            [ToolCall(tool_name="lookup_order", arguments={"order_id": "ORD-0001"})],
            intents=[Intent.ORDER_LOOKUP],
        ),
        orders_db_path=orders_path,
        ops_db_path=ops_path,
        actor_id="CUST-001",
        threshold_cents=1_000,
        checkpointer=InMemorySaver(),
    )

    result = invoke_graph(
        graph,
        "查询订单 ORD-0001",
        ticket_id="TKT-READ",
        thread_id="thread-read",
    )

    assert result["pending_tool"] is None
    assert result["tool_call_id"] is not None
    assert result["policy_decision"].allowed is True
    assert result["result"]["order_id"] == "ORD-0001"
    assert result["result"]["status"] == "paid_unshipped"
    with connect_ops(ops_path) as connection:
        policy_audit_count = connection.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE event_type = 'policy.decision'"
        ).fetchone()[0]
    assert policy_audit_count == 1


def test_low_risk_refund_executes_without_approval(
    database_paths: tuple[Path, Path],
) -> None:
    orders_path, ops_path = database_paths
    graph = build_graph(
        planner=ScriptedPlanner(
            [
                ToolCall(
                    tool_name="request_refund",
                    arguments={
                        "order_id": "ORD-0001",
                        "amount_cents": 500,
                        "reason": "商品破损",
                    },
                )
            ],
            intents=[Intent.REFUND],
        ),
        orders_db_path=orders_path,
        ops_db_path=ops_path,
        actor_id="CUST-001",
        threshold_cents=1_000,
        checkpointer=InMemorySaver(),
    )

    result = invoke_graph(
        graph,
        "订单 ORD-0001 退款 5 元",
        ticket_id="TKT-REFUND-LOW",
        thread_id="thread-refund-low",
    )

    assert result["approval_status"] == "not_required"
    assert result["result"]["status"] == RefundStatus.EXECUTED
    with connect_ops(ops_path) as connection:
        row = connection.execute(
            """
            SELECT request_id, status
            FROM refund_requests
            WHERE order_id = 'ORD-0001'
            """
        ).fetchone()
    assert row is not None
    assert row["request_id"] == f"thread-refund-low:{result['tool_call_id']}"
    assert row["status"] == "executed"


def test_address_change_records_request_without_mutating_orders(
    database_paths: tuple[Path, Path],
) -> None:
    orders_path, ops_path = database_paths
    with connect_orders_readonly(orders_path) as connection:
        original_address = connection.execute(
            "SELECT address FROM orders WHERE order_id = ?",
            ("ORD-0001",),
        ).fetchone()[0]

    graph = build_graph(
        planner=ScriptedPlanner(
            [
                ToolCall(
                    tool_name="update_address",
                    arguments={
                        "order_id": "ORD-0001",
                        "new_address": "上海市徐汇区测试路88号",
                    },
                )
            ],
            intents=[Intent.ADDRESS_CHANGE],
        ),
        orders_db_path=orders_path,
        ops_db_path=ops_path,
        actor_id="CUST-001",
        threshold_cents=1_000,
        checkpointer=InMemorySaver(),
    )

    result = invoke_graph(
        graph,
        "订单 ORD-0001 改地址到 上海市徐汇区测试路88号",
        ticket_id="TKT-ADDRESS",
        thread_id="thread-address",
    )

    assert result["approval_status"] == "not_required"
    assert result["result"]["tool_name"] == "update_address"
    assert result["result"]["status"] == "executed"
    assert result["result"]["address_request_status"] == "pending"
    assert result["result"]["verified"] is True
    with connect_ops(ops_path) as connection:
        address_request = connection.execute(
            """
            SELECT request_id, new_address, status
            FROM address_change_requests
            WHERE order_id = 'ORD-0001'
            """
        ).fetchone()
        event_types = [
            row[0]
            for row in connection.execute(
                "SELECT event_type FROM audit_logs ORDER BY audit_id"
            ).fetchall()
        ]
    assert address_request is not None
    assert tuple(address_request) == (
        f"thread-address:{result['tool_call_id']}",
        "上海市徐汇区测试路88号",
        "pending",
    )
    assert event_types == ["policy.decision", "tool.update_address"]

    with connect_orders_readonly(orders_path) as connection:
        stored_address = connection.execute(
            "SELECT address FROM orders WHERE order_id = ?",
            ("ORD-0001",),
        ).fetchone()[0]
    assert stored_address == original_address


def test_address_change_on_shipped_order_is_denied(
    database_paths: tuple[Path, Path],
) -> None:
    orders_path, ops_path = database_paths
    graph = build_graph(
        planner=ScriptedPlanner(
            [
                ToolCall(
                    tool_name="update_address",
                    arguments={
                        "order_id": "ORD-0014",
                        "new_address": "北京市朝阳区测试路1号",
                    },
                )
            ],
            intents=[Intent.ADDRESS_CHANGE],
        ),
        orders_db_path=orders_path,
        ops_db_path=ops_path,
        actor_id="CUST-014",
        threshold_cents=1_000,
        checkpointer=InMemorySaver(),
    )

    result = invoke_graph(
        graph,
        "订单 ORD-0014 改地址到 北京市朝阳区测试路1号",
        ticket_id="TKT-ADDRESS-DENIED",
        thread_id="thread-address-denied",
    )

    assert result["result"]["status"] == "denied"
    assert result["policy_decision"].reason == "address_change_not_allowed"
    with connect_ops(ops_path) as connection:
        address_request_count = connection.execute(
            "SELECT COUNT(*) FROM address_change_requests"
        ).fetchone()[0]
        tool_audit_count = connection.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE event_type = 'tool.update_address'"
        ).fetchone()[0]
    assert address_request_count == 0
    assert tool_audit_count == 0


def test_high_risk_refund_waits_for_approval_and_rechecks_policy(
    database_paths: tuple[Path, Path],
) -> None:
    orders_path, ops_path = database_paths
    graph = build_graph(
        planner=ScriptedPlanner(
            [
                ToolCall(
                    tool_name="request_refund",
                    arguments={
                        "order_id": "ORD-0001",
                        "amount_cents": 1_500,
                        "reason": "商品破损",
                    },
                )
            ],
            intents=[Intent.REFUND],
        ),
        orders_db_path=orders_path,
        ops_db_path=ops_path,
        actor_id="CUST-001",
        threshold_cents=1_000,
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "thread-refund-high"}}

    paused = graph.invoke(
        {
            "messages": [HumanMessage(content="订单 ORD-0001 退款 15 元")],
            "ticket_id": "TKT-REFUND-HIGH",
        },
        config,
    )

    assert "__interrupt__" in paused
    assert paused["approval_status"] == "pending"
    with connect_ops(ops_path) as connection:
        approval = connection.execute(
            "SELECT ticket_id, status FROM approval_tasks"
        ).fetchone()
        refund_count = connection.execute(
            "SELECT COUNT(*) FROM refund_requests"
        ).fetchone()[0]
    assert approval is not None
    assert tuple(approval) == ("TKT-REFUND-HIGH", "pending")
    assert refund_count == 0

    resumed = graph.invoke(
        Command(
            resume={
                "decision": "approved",
                "decided_by": "supervisor-1",
                "reason": "订单核实无误",
            }
        ),
        config,
    )

    assert resumed["approval_status"] == "approved"
    assert resumed["policy_decision"].requires_approval is True
    assert resumed["result"]["status"] == RefundStatus.EXECUTED
    with connect_ops(ops_path) as connection:
        refund = connection.execute(
            "SELECT status FROM refund_requests WHERE order_id = 'ORD-0001'"
        ).fetchone()
        approval = connection.execute(
            "SELECT status, decided_by FROM approval_tasks WHERE ticket_id = ?",
            ("TKT-REFUND-HIGH",),
        ).fetchone()
        policy_audits = connection.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE event_type = 'policy.decision'"
        ).fetchone()[0]
    assert refund is not None
    assert refund["status"] == "executed"
    assert approval is not None
    assert tuple(approval) == ("approved", "supervisor-1")
    assert policy_audits == 2


def test_missing_refund_parameters_requests_clarification(
    database_paths: tuple[Path, Path],
) -> None:
    orders_path, ops_path = database_paths
    graph = build_graph(
        planner=ScriptedPlanner([None], intents=[Intent.REFUND]),
        orders_db_path=orders_path,
        ops_db_path=ops_path,
        actor_id="CUST-001",
        threshold_cents=1_000,
        checkpointer=InMemorySaver(),
    )

    result = invoke_graph(
        graph,
        "我要退款",
        ticket_id="TKT-CLARIFY",
        thread_id="thread-clarify",
    )

    assert result["pending_tool"] is None
    assert result["error"] is not None
    assert "缺少" in result["result"]["message"]
    with connect_ops(ops_path) as connection:
        audit_count = connection.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]
    assert audit_count == 0
