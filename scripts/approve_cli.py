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
    parser = argparse.ArgumentParser(description="Approve or reject an after-sales ticket")
    parser.add_argument("--ticket-id", required=True, help="Ticket ID to decide")
    parser.add_argument(
        "--decision",
        required=True,
        choices=("approved", "rejected"),
        help="Human decision",
    )
    parser.add_argument(
        "--approver-id",
        default=os.environ.get("APPROVER_ID", "supervisor-1"),
        help="Approver identity persisted in the audit trail",
    )
    parser.add_argument("--reason", default=None, help="Optional decision reason")
    parser.add_argument(
        "--base-url",
        default=os.environ.get("API_BASE_URL", "http://127.0.0.1:8000"),
        help="FastAPI base URL",
    )
    return parser


async def submit_approval(args: argparse.Namespace, token: str) -> dict[str, Any]:
    payload = {
        "decision": args.decision,
        "approver_id": args.approver_id,
        "reason": args.reason,
    }
    async with httpx.AsyncClient(base_url=args.base_url, timeout=30.0) as client:
        response = await client.post(
            f"/api/tickets/{args.ticket_id}/approval",
            headers={"X-Approver-Token": token},
            json=payload,
        )
    if response.status_code != 200:
        raise RuntimeError(f"approval failed with HTTP {response.status_code}")
    result = response.json()
    if not isinstance(result, dict):
        raise RuntimeError("approval API returned an invalid response")
    return result


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    token = os.environ.get("APPROVER_TOKEN")
    if not token:
        sys.stderr.write("APPROVER_TOKEN must not be empty\n")
        return 2

    try:
        payload = asyncio.run(submit_approval(args, token))
    except (httpx.HTTPError, RuntimeError) as error:
        sys.stderr.write(f"{error}\n")
        return 1

    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
