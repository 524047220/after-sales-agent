from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Sequence
from typing import Any

import httpx


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Create an after-sales ticket")
    parser.add_argument(
        "--message",
        default="订单 ORD-0001 退款 15 元",
        help="Customer message",
    )
    parser.add_argument(
        "--actor-id",
        default=os.environ.get("DEMO_ACTOR_ID", "CUST-001"),
        help="Customer ID used for policy authorization",
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get("API_BASE_URL", "http://127.0.0.1:8000"),
        help="FastAPI base URL",
    )
    return parser


async def create_ticket(args: argparse.Namespace) -> dict[str, Any]:
    async with httpx.AsyncClient(base_url=args.base_url, timeout=30.0) as client:
        response = await client.post(
            "/api/tickets",
            json={"message": args.message, "actor_id": args.actor_id},
        )
    if response.status_code != 201:
        raise RuntimeError(f"ticket creation failed with HTTP {response.status_code}")
    payload = response.json()
    if not isinstance(payload, dict):
        raise RuntimeError("ticket API returned an invalid response")
    return payload


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        payload = asyncio.run(create_ticket(args))
    except (httpx.HTTPError, RuntimeError) as error:
        sys.stderr.write(f"{error}\n")
        return 1

    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
