import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.db.connections import (
    connect_ops,
    connect_orders_readonly,
    initialize_ops_db,
    initialize_orders_db,
)


@pytest.fixture
def initialized_databases(tmp_path: Path) -> Iterator[tuple[Path, Path]]:
    orders_path = tmp_path / "orders.db"
    ops_path = tmp_path / "ops.db"

    initialize_orders_db(orders_path, seed=True)
    initialize_ops_db(ops_path)

    yield orders_path, ops_path


def test_orders_connection_rejects_writes(initialized_databases: tuple[Path, Path]) -> None:
    orders_path, _ = initialized_databases

    with connect_orders_readonly(orders_path) as connection:
        with pytest.raises(sqlite3.OperationalError):
            connection.execute(
                """
                INSERT INTO orders (
                    order_id, customer_id, amount_cents, status, address, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("ORD-WRITE", "CUST-WRITE", 100, "paid_unshipped", "上海", "2026-11-21"),
            )


def test_ops_database_accepts_writes(initialized_databases: tuple[Path, Path]) -> None:
    _, ops_path = initialized_databases

    with connect_ops(ops_path) as connection:
        connection.execute(
            """
            INSERT INTO tickets (
                ticket_id, thread_id, order_id, customer_id, intent, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "TKT-001",
                "thread-001",
                "ORD-0001",
                "CUST-0001",
                "refund",
                "open",
                "2026-11-21T00:00:00+08:00",
                "2026-11-21T00:00:00+08:00",
            ),
        )
        connection.commit()

    with connect_ops(ops_path) as connection:
        ticket = connection.execute(
            "SELECT ticket_id, status FROM tickets WHERE ticket_id = ?",
            ("TKT-001",),
        ).fetchone()

    assert ticket is not None
    assert tuple(ticket) == ("TKT-001", "open")


def test_only_one_active_refund_is_allowed_per_order(
    initialized_databases: tuple[Path, Path],
) -> None:
    _, ops_path = initialized_databases
    insert_sql = """
        INSERT INTO refund_requests (
            refund_id, request_id, order_id, amount_cents, status, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
    """

    with connect_ops(ops_path) as connection:
        connection.execute(
            insert_sql,
            (
                "RF-001",
                "thread-001:call-001",
                "ORD-0001",
                1000,
                "pending",
                "2026-11-21T00:00:00+08:00",
                "2026-11-21T00:00:00+08:00",
            ),
        )

        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                insert_sql,
                (
                    "RF-002",
                    "thread-001:call-002",
                    "ORD-0001",
                    1000,
                    "approved",
                    "2026-11-21T00:01:00+08:00",
                    "2026-11-21T00:01:00+08:00",
                ),
            )

        connection.execute(
            "UPDATE refund_requests SET status = 'rejected' WHERE refund_id = ?",
            ("RF-001",),
        )
        connection.execute(
            insert_sql,
            (
                "RF-003",
                "thread-001:call-003",
                "ORD-0001",
                1000,
                "executed",
                "2026-11-21T00:02:00+08:00",
                "2026-11-21T00:02:00+08:00",
            ),
        )
        connection.commit()


def test_seed_creates_fifty_orders_with_required_statuses(
    initialized_databases: tuple[Path, Path],
) -> None:
    orders_path, _ = initialized_databases

    with connect_orders_readonly(orders_path) as connection:
        count = connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        statuses = {
            row[0]
            for row in connection.execute("SELECT DISTINCT status FROM orders").fetchall()
        }

    assert count == 50
    assert statuses == {"paid_unshipped", "shipped", "delivered", "refunded"}


def test_ops_schema_contains_required_tables(initialized_databases: tuple[Path, Path]) -> None:
    _, ops_path = initialized_databases

    with connect_ops(ops_path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }

    assert {
        "tickets",
        "refund_requests",
        "approval_tasks",
        "audit_logs",
        "address_change_requests",
        "policies",
    } <= tables


def test_all_amount_columns_use_integer_storage(initialized_databases: tuple[Path, Path]) -> None:
    _, ops_path = initialized_databases

    with connect_ops(ops_path) as connection:
        table_names = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        amount_columns = [
            (table_name, row[1], row[2])
            for table_name in table_names
            for row in connection.execute(f"PRAGMA table_info({table_name})").fetchall()
            if row[1].endswith("_cents")
        ]

    assert amount_columns
    assert all(storage_type == "INTEGER" for _, _, storage_type in amount_columns)
