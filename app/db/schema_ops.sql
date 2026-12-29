CREATE TABLE IF NOT EXISTS tickets (
    ticket_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    intent TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'pending_approval', 'approved', 'rejected', 'executed', 'needs_human')),
    pending_tool_call_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_tickets_thread_id ON tickets(thread_id);
CREATE INDEX IF NOT EXISTS ix_tickets_order_id ON tickets(order_id);

CREATE TABLE IF NOT EXISTS refund_requests (
    refund_id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL UNIQUE,
    order_id TEXT NOT NULL,
    amount_cents INTEGER NOT NULL
        CHECK (amount_cents >= 0 AND typeof(amount_cents) = 'integer'),
    status TEXT NOT NULL
        CHECK (status IN ('pending', 'approved', 'executed', 'rejected', 'failed', 'retry', 'handoff')),
    reason TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_refund_active ON refund_requests(order_id)
WHERE status IN ('pending', 'approved', 'executed');

CREATE INDEX IF NOT EXISTS ix_refund_requests_status ON refund_requests(status);

CREATE TABLE IF NOT EXISTS approval_tasks (
    approval_id TEXT PRIMARY KEY,
    ticket_id TEXT NOT NULL,
    request_id TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected')),
    requested_at TEXT NOT NULL,
    decided_at TEXT,
    decided_by TEXT,
    decision_reason TEXT
);

CREATE INDEX IF NOT EXISTS ix_approval_tasks_status ON approval_tasks(status);

CREATE TABLE IF NOT EXISTS audit_logs (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    request_id TEXT,
    thread_id TEXT,
    tool_call_id TEXT,
    ticket_id TEXT,
    actor TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_audit_logs_request_id ON audit_logs(request_id);
CREATE INDEX IF NOT EXISTS ix_audit_logs_ticket_id ON audit_logs(ticket_id);

CREATE TABLE IF NOT EXISTS address_change_requests (
    address_request_id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL UNIQUE,
    ticket_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    old_address TEXT NOT NULL,
    new_address TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected', 'executed', 'failed')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_address_change_requests_order_id
ON address_change_requests(order_id);

CREATE TABLE IF NOT EXISTS policies (
    policy_key TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    refund_approval_threshold_cents INTEGER NOT NULL
        CHECK (
            refund_approval_threshold_cents >= 0
            AND typeof(refund_approval_threshold_cents) = 'integer'
        ),
    version TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
