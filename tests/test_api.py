from __future__ import annotations

import logging
import secrets
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from app.api.approvals import require_approver_token
from app.config import Settings
from app.db.connections import (
    connect_ops,
    connect_orders_readonly,
    initialize_ops_db,
    initialize_orders_db,
)
from app.llm.base import Intent, ToolCall
from app.llm.scripted_planner import ScriptedPlanner
from app.main import app

TEST_APPROVER_TOKEN = secrets.token_urlsafe(32)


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


@pytest.fixture
async def api_client(
    database_paths: tuple[Path, Path],
    tmp_path: Path,
) -> AsyncIterator[httpx.AsyncClient]:
    from app.api.tickets import get_checkpointer, get_planner, get_settings

    orders_path, ops_path = database_paths
    settings = Settings(
        _env_file=None,
        orders_db_path=orders_path,
        ops_db_path=ops_path,
        checkpoint_db_path=tmp_path / "checkpoints.db",
        refund_approval_threshold_cents=1_000,
        approver_token=TEST_APPROVER_TOKEN,
    )
    planner = ScriptedPlanner(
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
    )

    async with AsyncSqliteSaver.from_conn_string(
        str(settings.checkpoint_db_path)
    ) as checkpointer:
        await checkpointer.setup()
        overrides = {
            get_settings: lambda: settings,
            get_planner: lambda: planner,
            get_checkpointer: lambda: checkpointer,
        }
        previous = {
            dependency: app.dependency_overrides.get(dependency)
            for dependency in overrides
        }
        app.dependency_overrides.update(overrides)
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://test",
            ) as client:
                yield client
        finally:
            for dependency, override in previous.items():
                if override is None:
                    app.dependency_overrides.pop(dependency, None)
                else:
                    app.dependency_overrides[dependency] = override


async def create_pending_ticket(client: httpx.AsyncClient) -> dict[str, object]:
    response = await client.post(
        "/api/tickets",
        json={
            "message": (
                "订单 ORD-0001 退款 15 元，"
                "地址上海市徐汇区测试路1号，联系手机 13800138000"
            ),
            "actor_id": "CUST-001",
        },
    )
    assert response.status_code == 201
    return response.json()


@pytest.mark.anyio
async def test_create_ticket_pauses_for_approval(
    api_client: httpx.AsyncClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="app.api.tickets")

    ticket = await create_pending_ticket(api_client)

    assert ticket["ticket_id"].startswith("TKT-")
    assert ticket["thread_id"] == ticket["ticket_id"]
    assert ticket["status"] == "pending_approval"
    assert ticket["approval_status"] == "pending"
    assert "ORD-0001" not in caplog.text
    assert "上海市徐汇区测试路1号" not in caplog.text
    assert "13800138000" not in caplog.text


@pytest.mark.anyio
async def test_get_ticket_returns_pending_state(
    api_client: httpx.AsyncClient,
) -> None:
    created = await create_pending_ticket(api_client)

    response = await api_client.get(f"/api/tickets/{created['ticket_id']}")

    assert response.status_code == 200
    ticket = response.json()
    assert ticket["ticket_id"] == created["ticket_id"]
    assert ticket["thread_id"] == created["ticket_id"]
    assert ticket["status"] == "pending_approval"
    assert ticket["approval"]["tool_name"] == "request_refund"


@pytest.mark.anyio
async def test_get_unknown_ticket_returns_404(api_client: httpx.AsyncClient) -> None:
    response = await api_client.get("/api/tickets/TKT-missing")

    assert response.status_code == 404


@pytest.mark.anyio
async def test_address_change_is_executed_without_mutating_orders(
    api_client: httpx.AsyncClient,
    database_paths: tuple[Path, Path],
) -> None:
    from app.api.tickets import get_planner

    orders_path, ops_path = database_paths
    with connect_orders_readonly(orders_path) as connection:
        original_address = connection.execute(
            "SELECT address FROM orders WHERE order_id = ?",
            ("ORD-0001",),
        ).fetchone()[0]

    planner = ScriptedPlanner(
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
    )
    previous = app.dependency_overrides.get(get_planner)
    app.dependency_overrides[get_planner] = lambda: planner
    try:
        response = await api_client.post(
            "/api/tickets",
            json={
                "message": "订单 ORD-0001 改地址到 上海市徐汇区测试路88号",
                "actor_id": "CUST-001",
            },
        )
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_planner, None)
        else:
            app.dependency_overrides[get_planner] = previous

    assert response.status_code == 201
    ticket = response.json()
    assert ticket["status"] == "executed"
    assert ticket["result"]["tool_name"] == "update_address"
    assert ticket["result"]["address_request_status"] == "pending"

    with connect_ops(ops_path) as connection:
        address_request = connection.execute(
            "SELECT request_id, new_address, status FROM address_change_requests"
        ).fetchone()
        tool_audit_count = connection.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE event_type = 'tool.update_address'"
        ).fetchone()[0]
    assert address_request is not None
    assert address_request["request_id"] == ticket["result"]["request_id"]
    assert address_request["new_address"] == "上海市徐汇区测试路88号"
    assert address_request["status"] == "pending"
    assert ticket["result"]["request_id"].startswith(f"{ticket['thread_id']}:")
    assert tool_audit_count == 1

    with connect_orders_readonly(orders_path) as connection:
        stored_address = connection.execute(
            "SELECT address FROM orders WHERE order_id = ?",
            ("ORD-0001",),
        ).fetchone()[0]
    assert stored_address == original_address


@pytest.mark.anyio
async def test_approval_rejects_missing_or_invalid_token(
    api_client: httpx.AsyncClient,
    database_paths: tuple[Path, Path],
) -> None:
    ticket = await create_pending_ticket(api_client)

    missing = await api_client.post(
        f"/api/tickets/{ticket['ticket_id']}/approval",
        json={"decision": "approved", "approver_id": "supervisor-1"},
    )
    invalid = await api_client.post(
        f"/api/tickets/{ticket['ticket_id']}/approval",
        headers={"X-Approver-Token": "wrong-token"},
        json={"decision": "approved", "approver_id": "supervisor-1"},
    )

    assert missing.status_code == 401
    assert invalid.status_code == 401
    _, ops_path = database_paths
    with connect_ops(ops_path) as connection:
        approval = connection.execute(
            "SELECT status, decided_by FROM approval_tasks WHERE ticket_id = ?",
            (ticket["ticket_id"],),
        ).fetchone()
    assert approval is not None
    assert tuple(approval) == ("pending", None)


def test_approval_requires_configured_server_token(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        orders_db_path=tmp_path / "orders.db",
        ops_db_path=tmp_path / "ops.db",
        checkpoint_db_path=tmp_path / "checkpoints.db",
        approver_token=None,
    )

    with pytest.raises(HTTPException) as error:
        require_approver_token(settings, "any-supplied-token")

    assert error.value.status_code == 401


@pytest.mark.anyio
async def test_approval_executes_refund_and_persists_approver(
    api_client: httpx.AsyncClient,
    database_paths: tuple[Path, Path],
) -> None:
    ticket = await create_pending_ticket(api_client)

    response = await api_client.post(
        f"/api/tickets/{ticket['ticket_id']}/approval",
        headers={"X-Approver-Token": TEST_APPROVER_TOKEN},
        json={
            "decision": "approved",
            "approver_id": "supervisor-1",
            "reason": "订单核实无误",
        },
    )

    assert response.status_code == 200
    approved = response.json()
    assert approved["status"] == "executed"
    assert approved["approval_status"] == "approved"
    assert approved["result"]["status"] == "executed"
    _, ops_path = database_paths
    with connect_ops(ops_path) as connection:
        approval = connection.execute(
            "SELECT status, decided_by FROM approval_tasks WHERE ticket_id = ?",
            (ticket["ticket_id"],),
        ).fetchone()
        refund_count = connection.execute(
            "SELECT COUNT(*) FROM refund_requests"
        ).fetchone()[0]
    assert approval is not None
    assert tuple(approval) == ("approved", "supervisor-1")
    assert refund_count == 1


@pytest.mark.anyio
async def test_repeated_approval_does_not_resume_or_refund_twice(
    api_client: httpx.AsyncClient,
    database_paths: tuple[Path, Path],
) -> None:
    ticket = await create_pending_ticket(api_client)
    request = {
        "decision": "approved",
        "approver_id": "supervisor-1",
        "reason": "订单核实无误",
    }
    headers = {"X-Approver-Token": TEST_APPROVER_TOKEN}

    first = await api_client.post(
        f"/api/tickets/{ticket['ticket_id']}/approval",
        headers=headers,
        json=request,
    )
    repeated = await api_client.post(
        f"/api/tickets/{ticket['ticket_id']}/approval",
        headers=headers,
        json=request,
    )

    assert first.status_code == 200
    assert repeated.status_code == 200
    assert repeated.json()["result"]["status"] == "executed"
    _, ops_path = database_paths
    with connect_ops(ops_path) as connection:
        refund_count = connection.execute(
            "SELECT COUNT(*) FROM refund_requests"
        ).fetchone()[0]
        approval_audit_count = connection.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE event_type = 'approval.decision'"
        ).fetchone()[0]
    assert refund_count == 1
    assert approval_audit_count == 1


@pytest.mark.anyio
async def test_policy_tool_and_approval_are_audited(
    api_client: httpx.AsyncClient,
    database_paths: tuple[Path, Path],
) -> None:
    ticket = await create_pending_ticket(api_client)
    await api_client.post(
        f"/api/tickets/{ticket['ticket_id']}/approval",
        headers={"X-Approver-Token": TEST_APPROVER_TOKEN},
        json={
            "decision": "approved",
            "approver_id": "supervisor-1",
            "reason": "订单核实无误",
        },
    )

    _, ops_path = database_paths
    with connect_ops(ops_path) as connection:
        rows = connection.execute(
            """
            SELECT event_type, request_id, tool_call_id, actor
            FROM audit_logs
            WHERE ticket_id = ? OR thread_id = ?
            ORDER BY audit_id
            """,
            (ticket["ticket_id"], ticket["ticket_id"]),
        ).fetchall()

    event_types = [row["event_type"] for row in rows]
    assert event_types.count("policy.decision") == 2
    assert "tool.request_refund" in event_types
    assert "approval.requested" in event_types
    assert "approval.decision" in event_types
    assert all(
        row["request_id"] == f"{ticket['thread_id']}:{row['tool_call_id']}"
        for row in rows
    )
    approval_audit = next(
        row for row in rows if row["event_type"] == "approval.decision"
    )
    assert approval_audit["actor"] == "supervisor-1"
