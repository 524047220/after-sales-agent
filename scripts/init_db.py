from __future__ import annotations

import argparse
import os
from collections.abc import Sequence
from pathlib import Path

from app.db.connections import initialize_ops_db, initialize_orders_db


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Initialize orders.db and ops.db")
    parser.add_argument(
        "--orders-db",
        type=Path,
        default=Path(os.environ.get("ORDERS_DB_PATH", "data/orders.db")),
    )
    parser.add_argument(
        "--ops-db",
        type=Path,
        default=Path(os.environ.get("OPS_DB_PATH", "data/ops.db")),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    initialize_orders_db(args.orders_db, seed=True)
    initialize_ops_db(args.ops_db)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
