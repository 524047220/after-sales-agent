from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_DIR = Path(__file__).resolve().parent


def connect_orders_readonly(db_path: str | Path) -> sqlite3.Connection:
    """Open the external order database through a read-only SQLite URI."""
    resolved_path = Path(db_path).expanduser().resolve()
    uri = f"file:{resolved_path.as_posix()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def connect_ops(db_path: str | Path) -> sqlite3.Connection:
    """Open the application-owned operations database for read/write use."""
    path = Path(db_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_orders_db(db_path: str | Path, *, seed: bool = False) -> None:
    """Create the external order schema and optionally load demo orders."""
    path = Path(db_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    schema = (SCHEMA_DIR / "schema_orders.sql").read_text(encoding="utf-8")

    with sqlite3.connect(path) as connection:
        connection.executescript(schema)
        if seed:
            _seed_orders(connection)


def initialize_ops_db(db_path: str | Path) -> None:
    """Create all application-owned operations tables and indexes."""
    path = Path(db_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    schema = (SCHEMA_DIR / "schema_ops.sql").read_text(encoding="utf-8")

    with sqlite3.connect(path) as connection:
        connection.executescript(schema)


def _seed_orders(connection: sqlite3.Connection) -> None:
    statuses = (
        ["paid_unshipped"] * 13
        + ["shipped"] * 13
        + ["delivered"] * 12
        + ["refunded"] * 12
    )
    provinces = ("上海", "北京", "广东", "浙江", "江苏")
    orders = [
        (
            f"ORD-{index:04d}",
            f"CUST-{(index - 1) % 20 + 1:03d}",
            1_299 + index * 731,
            status,
            f"{provinces[(index - 1) % len(provinces)]}市测试路{index}号",
            f"2026-{(index - 1) % 12 + 1:02d}-{(index - 1) % 28 + 1:02d}T09:30:00+08:00",
        )
        for index, status in enumerate(statuses, start=1)
    ]

    connection.executemany(
        """
        INSERT OR IGNORE INTO orders (
            order_id, customer_id, amount_cents, status, address, created_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        orders,
    )


# Compatibility aliases for callers that use the shorter connection names.
get_orders_connection = connect_orders_readonly
get_ops_connection = connect_ops
