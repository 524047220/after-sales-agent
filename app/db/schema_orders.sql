CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL,
    amount_cents INTEGER NOT NULL
        CHECK (amount_cents >= 0 AND typeof(amount_cents) = 'integer'),
    status TEXT NOT NULL
        CHECK (status IN ('paid_unshipped', 'shipped', 'delivered', 'refunded')),
    address TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_orders_customer_id ON orders(customer_id);
