from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.db.connections import connect_ops, connect_orders_readonly
from app.domain.idempotency import (
    IdempotencyOutcome,
    validate_request_id,
)
from app.domain.models import Order, OrderStatus, PolicyDecision, RefundStatus

ACTIVE_REFUND_STATUSES = (
    RefundStatus.PENDING.value,
    RefundStatus.APPROVED.value,
    RefundStatus.EXECUTED.value,
)


@dataclass(frozen=True, slots=True)
class PolicyRecord:
    policy_id: str
    policy_key: str
    enabled: bool
    refund_approval_threshold_cents: int
    version: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class RefundRecord:
    refund_id: str
    request_id: str
    order_id: str
    amount_cents: int
    status: RefundStatus
    reason: str
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class RefundRequestResult:
    record: RefundRecord
    outcome: IdempotencyOutcome


@dataclass(frozen=True, slots=True)
class AddressChangeRecord:
    address_request_id: str
    request_id: str
    ticket_id: str
    order_id: str
    old_address: str
    new_address: str
    status: str
    created_at: str
    updated_at: str
    outcome: IdempotencyOutcome = IdempotencyOutcome.CREATED


class OrderRepository:
    """Read authoritative order data exclusively through a read-only connection."""

    def __init__(self, orders_db_path: str | Path) -> None:
        self.orders_db_path = Path(orders_db_path)

    def get_order(self, order_id: str) -> Order | None:
        with connect_orders_readonly(self.orders_db_path) as connection:
            row = connection.execute(
                """
                SELECT order_id, customer_id, amount_cents, status, address
                FROM orders
                WHERE order_id = ?
                """,
                (order_id,),
            ).fetchone()

        if row is None:
            return None
        return _order_from_row(row)


class PolicyRepository:
    """Read policy metadata from ops.db using parameterized keyword search."""

    def __init__(self, ops_db_path: str | Path) -> None:
        self.ops_db_path = Path(ops_db_path)

    def search(self, query: str, *, limit: int = 3) -> list[PolicyRecord]:
        if type(limit) is not int or not 1 <= limit <= 3:
            raise ValueError("limit must be an integer between 1 and 3")

        search_text = query.strip()
        sql = """
            SELECT
                policy_key,
                enabled,
                refund_approval_threshold_cents,
                version,
                updated_at
            FROM policies
            WHERE enabled = 1
        """
        parameters: list[object]
        if search_text:
            sql += """
                AND instr(lower(policy_key), lower(?)) > 0
                ORDER BY
                    CASE
                        WHEN lower(policy_key) = lower(?) THEN 0
                        WHEN instr(lower(policy_key), lower(?)) = 1 THEN 1
                        ELSE 2
                    END,
                    policy_key
            """
            parameters = [search_text, search_text, search_text, limit]
        else:
            sql += " ORDER BY policy_key"
            parameters = [limit]
        sql += " LIMIT ?"

        with connect_ops(self.ops_db_path) as connection:
            rows = connection.execute(sql, parameters).fetchall()
        return [_policy_from_row(row) for row in rows]


class PolicyGateRepository:
    """Persist policy decisions and their approval-task side effects atomically."""

    def __init__(self, ops_db_path: str | Path) -> None:
        self.ops_db_path = Path(ops_db_path)

    def record_decision(
        self,
        *,
        request_id: str,
        thread_id: str,
        tool_call_id: str,
        ticket_id: str,
        tool_name: str,
        tool_args: Mapping[str, object],
        actor_id: str,
        decision: PolicyDecision,
        approval_status: str | None,
        approval_decided_by: str | None,
        approval_reason: str | None,
    ) -> None:
        validate_request_id(request_id, thread_id, tool_call_id)
        if not ticket_id:
            raise ValueError("ticket_id must not be empty")

        connection = connect_ops(self.ops_db_path)
        try:
            connection.execute("BEGIN IMMEDIATE")
            now = _timestamp()
            _insert_audit(
                connection,
                event_type="policy.decision",
                request_id=request_id,
                thread_id=thread_id,
                tool_call_id=tool_call_id,
                ticket_id=ticket_id,
                actor="policy_gate",
                payload={
                    "tool_name": tool_name,
                    "tool_args": dict(tool_args),
                    "actor_id": actor_id,
                    "allowed": decision.allowed,
                    "requires_approval": decision.requires_approval,
                    "risk_level": decision.risk_level.value,
                    "reason": decision.reason,
                    "policy_version": decision.policy_version,
                    "approval_status": approval_status,
                },
                created_at=now,
            )

            if (
                decision.allowed
                and decision.requires_approval
                and approval_status in {None, "pending"}
            ):
                cursor = connection.execute(
                    """
                    INSERT INTO approval_tasks (
                        approval_id, ticket_id, request_id, status, requested_at
                    ) VALUES (?, ?, ?, 'pending', ?)
                    ON CONFLICT(request_id) DO NOTHING
                    """,
                    (f"APR-{uuid4().hex}", ticket_id, request_id, now),
                )
                if cursor.rowcount == 1:
                    _insert_audit(
                        connection,
                        event_type="approval.requested",
                        request_id=request_id,
                        thread_id=thread_id,
                        tool_call_id=tool_call_id,
                        ticket_id=ticket_id,
                        actor="policy_gate",
                        payload={
                            "tool_name": tool_name,
                            "approval_status": "pending",
                        },
                        created_at=now,
                    )

            if approval_status in {"approved", "rejected"}:
                cursor = connection.execute(
                    """
                    UPDATE approval_tasks
                    SET
                        status = ?,
                        decided_at = ?,
                        decided_by = ?,
                        decision_reason = ?
                    WHERE request_id = ? AND status = 'pending'
                    """,
                    (
                        approval_status,
                        now,
                        approval_decided_by,
                        approval_reason,
                        request_id,
                    ),
                )
                if cursor.rowcount == 1:
                    _insert_audit(
                        connection,
                        event_type="approval.decision",
                        request_id=request_id,
                        thread_id=thread_id,
                        tool_call_id=tool_call_id,
                        ticket_id=ticket_id,
                        actor=approval_decided_by or "unknown",
                        payload={
                            "status": approval_status,
                            "reason": approval_reason,
                        },
                        created_at=now,
                    )

            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()


class RefundRepository:
    """Persist refund requests with request-level and order-level idempotency."""

    def __init__(self, ops_db_path: str | Path) -> None:
        self.ops_db_path = Path(ops_db_path)

    def get_by_request_id(self, request_id: str) -> RefundRecord | None:
        with connect_ops(self.ops_db_path) as connection:
            row = connection.execute(
                "SELECT * FROM refund_requests WHERE request_id = ?",
                (request_id,),
            ).fetchone()
        return None if row is None else _refund_from_row(row)

    def get_active_by_order_id(self, order_id: str) -> RefundRecord | None:
        with connect_ops(self.ops_db_path) as connection:
            row = connection.execute(
                """
                SELECT *
                FROM refund_requests
                WHERE order_id = ? AND status IN (?, ?, ?)
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (order_id, *ACTIVE_REFUND_STATUSES),
            ).fetchone()
        return None if row is None else _refund_from_row(row)

    def request_refund(
        self,
        *,
        request_id: str,
        thread_id: str,
        tool_call_id: str,
        order_id: str,
        amount_cents: int,
        reason: str,
        initial_status: RefundStatus = RefundStatus.PENDING,
        actor: str = "policy_gate",
    ) -> RefundRequestResult:
        validate_request_id(request_id, thread_id, tool_call_id)
        _validate_refund_input(order_id, amount_cents, reason, initial_status)

        connection = connect_ops(self.ops_db_path)
        try:
            connection.execute("BEGIN IMMEDIATE")
            now = _timestamp()
            refund_id = f"RF-{uuid4().hex}"
            try:
                cursor = connection.execute(
                    """
                    INSERT INTO refund_requests (
                        refund_id,
                        request_id,
                        order_id,
                        amount_cents,
                        status,
                        reason,
                        created_at,
                        updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(request_id) DO NOTHING
                    """,
                    (
                        refund_id,
                        request_id,
                        order_id,
                        amount_cents,
                        initial_status.value,
                        reason,
                        now,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as error:
                connection.rollback()
                active = self._find_active_in_transaction(connection, order_id)
                if active is None:
                    raise error
                _insert_audit(
                    connection,
                    event_type="tool.request_refund",
                    request_id=request_id,
                    thread_id=thread_id,
                    tool_call_id=tool_call_id,
                    actor=actor,
                    payload={
                        "order_id": order_id,
                        "amount_cents": amount_cents,
                        "outcome": IdempotencyOutcome.ACTIVE_CONFLICT.value,
                        "existing_request_id": active.request_id,
                        "existing_status": active.status.value,
                    },
                    created_at=now,
                )
                connection.commit()
                return RefundRequestResult(
                    record=active,
                    outcome=IdempotencyOutcome.ACTIVE_CONFLICT,
                )

            outcome = (
                IdempotencyOutcome.CREATED
                if cursor.rowcount == 1
                else IdempotencyOutcome.REPLAYED
            )
            row = connection.execute(
                "SELECT * FROM refund_requests WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if row is None:
                raise RuntimeError("refund request was not persisted")
            record = _refund_from_row(row)
            _insert_audit(
                connection,
                event_type="tool.request_refund",
                request_id=request_id,
                thread_id=thread_id,
                tool_call_id=tool_call_id,
                actor=actor,
                payload={
                    "order_id": order_id,
                    "amount_cents": amount_cents,
                    "outcome": outcome.value,
                    "refund_id": record.refund_id,
                    "status": record.status.value,
                },
                created_at=now,
            )
            connection.commit()
            return RefundRequestResult(record=record, outcome=outcome)
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _find_active_in_transaction(
        connection: sqlite3.Connection,
        order_id: str,
    ) -> RefundRecord | None:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """
            SELECT *
            FROM refund_requests
            WHERE order_id = ? AND status IN (?, ?, ?)
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (order_id, *ACTIVE_REFUND_STATUSES),
        ).fetchone()
        return None if row is None else _refund_from_row(row)


class AddressChangeRepository:
    """Persist address changes without ever updating the orders database."""

    def __init__(self, ops_db_path: str | Path) -> None:
        self.ops_db_path = Path(ops_db_path)

    def get_by_request_id(self, request_id: str) -> AddressChangeRecord | None:
        with connect_ops(self.ops_db_path) as connection:
            row = connection.execute(
                "SELECT * FROM address_change_requests WHERE request_id = ?",
                (request_id,),
            ).fetchone()
        return None if row is None else _address_from_row(row)

    def request_change(
        self,
        *,
        request_id: str,
        thread_id: str,
        tool_call_id: str,
        ticket_id: str,
        order_id: str,
        old_address: str,
        new_address: str,
        actor: str = "policy_gate",
    ) -> AddressChangeRecord:
        validate_request_id(request_id, thread_id, tool_call_id)
        if not ticket_id or not order_id:
            raise ValueError("ticket_id and order_id must not be empty")
        if not old_address or not new_address or old_address == new_address:
            raise ValueError("new_address must be valid and different from old_address")

        connection = connect_ops(self.ops_db_path)
        try:
            connection.execute("BEGIN IMMEDIATE")
            now = _timestamp()
            cursor = connection.execute(
                """
                INSERT INTO address_change_requests (
                    address_request_id,
                    request_id,
                    ticket_id,
                    order_id,
                    old_address,
                    new_address,
                    status,
                    created_at,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                ON CONFLICT(request_id) DO NOTHING
                """,
                (
                    f"ADR-{uuid4().hex}",
                    request_id,
                    ticket_id,
                    order_id,
                    old_address,
                    new_address,
                    now,
                    now,
                ),
            )
            row = connection.execute(
                "SELECT * FROM address_change_requests WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if row is None:
                raise RuntimeError("address change request was not persisted")
            outcome = (
                IdempotencyOutcome.CREATED
                if cursor.rowcount == 1
                else IdempotencyOutcome.REPLAYED
            )
            record = replace(_address_from_row(row), outcome=outcome)
            _insert_audit(
                connection,
                event_type="tool.update_address",
                request_id=request_id,
                thread_id=thread_id,
                tool_call_id=tool_call_id,
                actor=actor,
                payload={
                    "ticket_id": ticket_id,
                    "order_id": order_id,
                    "address_request_id": record.address_request_id,
                    "outcome": outcome.value,
                    "status": record.status,
                },
                created_at=now,
                ticket_id=ticket_id,
            )
            connection.commit()
            return record
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()


def _validate_refund_input(
    order_id: str,
    amount_cents: int,
    reason: str,
    initial_status: RefundStatus,
) -> None:
    if not order_id:
        raise ValueError("order_id must not be empty")
    if type(amount_cents) is not int or amount_cents <= 0:
        raise ValueError("amount_cents must be a positive integer")
    if not reason or not reason.strip():
        raise ValueError("reason must not be empty")
    if not isinstance(initial_status, RefundStatus) or initial_status not in {
        RefundStatus.PENDING,
        RefundStatus.APPROVED,
        RefundStatus.EXECUTED,
    }:
        raise ValueError("initial_status must be pending, approved, or executed")


def _insert_audit(
    connection: sqlite3.Connection,
    *,
    event_type: str,
    request_id: str,
    thread_id: str,
    tool_call_id: str,
    actor: str,
    payload: dict[str, Any],
    created_at: str,
    ticket_id: str | None = None,
) -> None:
    connection.execute(
        """
        INSERT INTO audit_logs (
            event_type,
            request_id,
            thread_id,
            tool_call_id,
            ticket_id,
            actor,
            payload_json,
            created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event_type,
            request_id,
            thread_id,
            tool_call_id,
            ticket_id,
            actor,
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            created_at,
        ),
    )


def _order_from_row(row: sqlite3.Row) -> Order:
    return Order(
        order_id=row["order_id"],
        customer_id=row["customer_id"],
        amount_cents=row["amount_cents"],
        status=OrderStatus(row["status"]),
        address=row["address"],
    )


def _policy_from_row(row: sqlite3.Row) -> PolicyRecord:
    return PolicyRecord(
        policy_id=row["policy_key"],
        policy_key=row["policy_key"],
        enabled=bool(row["enabled"]),
        refund_approval_threshold_cents=row["refund_approval_threshold_cents"],
        version=row["version"],
        updated_at=row["updated_at"],
    )


def _refund_from_row(row: sqlite3.Row) -> RefundRecord:
    return RefundRecord(
        refund_id=row["refund_id"],
        request_id=row["request_id"],
        order_id=row["order_id"],
        amount_cents=row["amount_cents"],
        status=RefundStatus(row["status"]),
        reason=row["reason"] or "",
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _address_from_row(row: sqlite3.Row) -> AddressChangeRecord:
    return AddressChangeRecord(
        address_request_id=row["address_request_id"],
        request_id=row["request_id"],
        ticket_id=row["ticket_id"],
        order_id=row["order_id"],
        old_address=row["old_address"],
        new_address=row["new_address"],
        status=row["status"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _timestamp() -> str:
    return datetime.now(UTC).isoformat()
