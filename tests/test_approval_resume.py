from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage

from app.db.connections import connect_ops, initialize_ops_db, initialize_orders_db
from app.domain.approval import ApprovalSnapshot
from app.domain.models import OrderStatus, PolicyDecision, RiskLevel
from app.graph.checkpoint import (
    build_checkpoint_serde,
    open_persistent_graph,
    resume_approval,
)
from app.llm.base import Intent, ToolCall
from app.llm.scripted_planner import ScriptedPlanner


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def database_paths(tmp_path: Path) -> Iterator[tuple[Path, Path]]:
    orders_path = tmp_path / "orders.db"
    ops_path = tmp_path / "ops.db"
    initialize_orders_db(orders_path, seed=True)
    initialize_ops_db(ops_path)
    yield orders_path, ops_path


def graph_kwargs(
    *,
    orders_path: Path,
    ops_path: Path,
    checkpoint_path: Path,
    planner: ScriptedPlanner | None = None,
) -> dict[str, object]:
    return {
        "checkpoint_db_path": checkpoint_path,
        "planner": planner
        or ScriptedPlanner(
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
        "orders_db_path": orders_path,
        "ops_db_path": ops_path,
        "actor_id": "CUST-001",
        "threshold_cents": 1_000,
    }


async def pause_refund(
    *,
    orders_path: Path,
    ops_path: Path,
    checkpoint_path: Path,
    thread_id: str,
    ticket_id: str,
) -> dict[str, object]:
    async with open_persistent_graph(
        **graph_kwargs(
            orders_path=orders_path,
            ops_path=ops_path,
            checkpoint_path=checkpoint_path,
        )
    ) as graph:
        return await graph.ainvoke(
            {
                "messages": [HumanMessage(content="订单 ORD-0001 退款 15 元")],
                "ticket_id": ticket_id,
            },
            {"configurable": {"thread_id": thread_id}},
        )


def refund_rows(ops_path: Path) -> list[sqlite3.Row]:
    with connect_ops(ops_path) as connection:
        return connection.execute(
            "SELECT request_id, status FROM refund_requests ORDER BY created_at"
        ).fetchall()


def approval_row(ops_path: Path, ticket_id: str) -> sqlite3.Row | None:
    with connect_ops(ops_path) as connection:
        return connection.execute(
            """
            SELECT status, decided_by, decision_reason
            FROM approval_tasks
            WHERE ticket_id = ?
            """,
            (ticket_id,),
        ).fetchone()


def test_checkpoint_serde_round_trips_explicit_domain_types() -> None:
    serializer = build_checkpoint_serde()
    values = [
        OrderStatus.PAID_UNSHIPPED,
        RiskLevel.HIGH,
        PolicyDecision(
            allowed=True,
            requires_approval=True,
            risk_level=RiskLevel.HIGH,
            reason="approval_required",
            policy_version="1.0.0",
        ),
        ApprovalSnapshot(
            order_id="ORD-0001",
            order_status=OrderStatus.PAID_UNSHIPPED,
            order_amount_cents=2_030,
            requested_amount_cents=1_500,
        ),
    ]

    for value in values:
        assert serializer.loads_typed(serializer.dumps_typed(value)) == value


@pytest.mark.anyio
async def test_high_value_refund_waits_without_executing(
    database_paths: tuple[Path, Path],
    tmp_path: Path,
) -> None:
    orders_path, ops_path = database_paths

    paused = await pause_refund(
        orders_path=orders_path,
        ops_path=ops_path,
        checkpoint_path=tmp_path / "checkpoints.db",
        thread_id="thread-high",
        ticket_id="TKT-HIGH",
    )

    assert "__interrupt__" in paused
    assert paused["approval_status"] == "pending"
    assert refund_rows(ops_path) == []
    approval = approval_row(ops_path, "TKT-HIGH")
    assert approval is not None
    assert approval["status"] == "pending"


@pytest.mark.anyio
async def test_checkpoint_survives_graph_and_checkpointer_rebuild(
    database_paths: tuple[Path, Path],
    tmp_path: Path,
) -> None:
    orders_path, ops_path = database_paths
    checkpoint_path = tmp_path / "checkpoints.db"
    await pause_refund(
        orders_path=orders_path,
        ops_path=ops_path,
        checkpoint_path=checkpoint_path,
        thread_id="thread-rebuild",
        ticket_id="TKT-REBUILD",
    )

    async with open_persistent_graph(
        **graph_kwargs(
            orders_path=orders_path,
            ops_path=ops_path,
            checkpoint_path=checkpoint_path,
            planner=ScriptedPlanner(),
        )
    ) as rebuilt_graph:
        resumed = await resume_approval(
            rebuilt_graph,
            thread_id="thread-rebuild",
            decision="approved",
            decided_by="supervisor-1",
            reason="订单核实无误",
        )

    assert resumed["approval_status"] == "approved"
    assert resumed["result"]["status"] == "executed"
    assert [row["status"] for row in refund_rows(ops_path)] == ["executed"]


@pytest.mark.anyio
async def test_approve_executes_refund_once(
    database_paths: tuple[Path, Path],
    tmp_path: Path,
) -> None:
    orders_path, ops_path = database_paths
    checkpoint_path = tmp_path / "checkpoints.db"
    await pause_refund(
        orders_path=orders_path,
        ops_path=ops_path,
        checkpoint_path=checkpoint_path,
        thread_id="thread-approve",
        ticket_id="TKT-APPROVE",
    )

    async with open_persistent_graph(
        **graph_kwargs(
            orders_path=orders_path,
            ops_path=ops_path,
            checkpoint_path=checkpoint_path,
            planner=ScriptedPlanner(),
        )
    ) as graph:
        resumed = await resume_approval(
            graph,
            thread_id="thread-approve",
            decision="approved",
            decided_by="supervisor-1",
            reason="订单核实无误",
        )

    rows = refund_rows(ops_path)
    assert resumed["result"]["status"] == "executed"
    assert len(rows) == 1
    assert rows[0]["request_id"].startswith("thread-approve:")


@pytest.mark.anyio
async def test_reject_has_no_refund_side_effect(
    database_paths: tuple[Path, Path],
    tmp_path: Path,
) -> None:
    orders_path, ops_path = database_paths
    checkpoint_path = tmp_path / "checkpoints.db"
    await pause_refund(
        orders_path=orders_path,
        ops_path=ops_path,
        checkpoint_path=checkpoint_path,
        thread_id="thread-reject",
        ticket_id="TKT-REJECT",
    )

    async with open_persistent_graph(
        **graph_kwargs(
            orders_path=orders_path,
            ops_path=ops_path,
            checkpoint_path=checkpoint_path,
            planner=ScriptedPlanner(),
        )
    ) as graph:
        resumed = await resume_approval(
            graph,
            thread_id="thread-reject",
            decision="rejected",
            decided_by="supervisor-1",
            reason="凭证不足",
        )

    assert resumed["approval_status"] == "rejected"
    assert resumed["result"]["status"] == "rejected"
    assert refund_rows(ops_path) == []
    approval = approval_row(ops_path, "TKT-REJECT")
    assert approval is not None
    assert approval["status"] == "rejected"


@pytest.mark.anyio
async def test_approval_is_handed_off_when_order_shipped_during_wait(
    database_paths: tuple[Path, Path],
    tmp_path: Path,
) -> None:
    orders_path, ops_path = database_paths
    checkpoint_path = tmp_path / "checkpoints.db"
    await pause_refund(
        orders_path=orders_path,
        ops_path=ops_path,
        checkpoint_path=checkpoint_path,
        thread_id="thread-shipped",
        ticket_id="TKT-SHIPPED",
    )
    with sqlite3.connect(orders_path) as connection:
        connection.execute(
            "UPDATE orders SET status = 'shipped' WHERE order_id = 'ORD-0001'"
        )

    async with open_persistent_graph(
        **graph_kwargs(
            orders_path=orders_path,
            ops_path=ops_path,
            checkpoint_path=checkpoint_path,
            planner=ScriptedPlanner(),
        )
    ) as graph:
        resumed = await resume_approval(
            graph,
            thread_id="thread-shipped",
            decision="approved",
            decided_by="supervisor-1",
            reason="订单核实无误",
        )

    assert resumed["result"]["status"] == "handoff"
    assert resumed["result"]["reason"] == "order_status_changed"
    assert refund_rows(ops_path) == []


@pytest.mark.anyio
async def test_approval_is_handed_off_when_order_amount_changes(
    database_paths: tuple[Path, Path],
    tmp_path: Path,
) -> None:
    orders_path, ops_path = database_paths
    checkpoint_path = tmp_path / "checkpoints.db"
    await pause_refund(
        orders_path=orders_path,
        ops_path=ops_path,
        checkpoint_path=checkpoint_path,
        thread_id="thread-amount",
        ticket_id="TKT-AMOUNT",
    )
    with sqlite3.connect(orders_path) as connection:
        connection.execute(
            "UPDATE orders SET amount_cents = 2_500 WHERE order_id = 'ORD-0001'"
        )

    async with open_persistent_graph(
        **graph_kwargs(
            orders_path=orders_path,
            ops_path=ops_path,
            checkpoint_path=checkpoint_path,
            planner=ScriptedPlanner(),
        )
    ) as graph:
        resumed = await resume_approval(
            graph,
            thread_id="thread-amount",
            decision="approved",
            decided_by="supervisor-1",
            reason="订单核实无误",
        )

    assert resumed["result"]["status"] == "handoff"
    assert resumed["result"]["reason"] == "order_amount_changed"
    assert refund_rows(ops_path) == []


@pytest.mark.anyio
async def test_repeated_resume_returns_current_state_without_second_refund(
    database_paths: tuple[Path, Path],
    tmp_path: Path,
) -> None:
    orders_path, ops_path = database_paths
    checkpoint_path = tmp_path / "checkpoints.db"
    await pause_refund(
        orders_path=orders_path,
        ops_path=ops_path,
        checkpoint_path=checkpoint_path,
        thread_id="thread-repeat",
        ticket_id="TKT-REPEAT",
    )

    async with open_persistent_graph(
        **graph_kwargs(
            orders_path=orders_path,
            ops_path=ops_path,
            checkpoint_path=checkpoint_path,
            planner=ScriptedPlanner(),
        )
    ) as graph:
        first = await resume_approval(
            graph,
            thread_id="thread-repeat",
            decision="approved",
            decided_by="supervisor-1",
            reason="订单核实无误",
        )
        repeated = await resume_approval(
            graph,
            thread_id="thread-repeat",
            decision="approved",
            decided_by="supervisor-1",
            reason="订单核实无误",
        )

    assert first["result"]["status"] == "executed"
    assert repeated["result"]["status"] == "executed"
    assert len(refund_rows(ops_path)) == 1
