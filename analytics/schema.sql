-- Arivien Foods Analytics Warehouse Schema (PostgreSQL 16)
-- Owned by analytics_etl; queried read-only by metabase_ro.
-- Strictly excludes raw customer email, full phone numbers, and street addresses.

CREATE SCHEMA IF NOT EXISTS analytics;

CREATE TABLE IF NOT EXISTS analytics.menu_items (
    item_name       TEXT PRIMARY KEY,
    unit_price      NUMERIC(12,2) NOT NULL,
    category        TEXT,  -- NULL: operational menu.json does not currently define categories
    recipe_json     JSONB NOT NULL,
    synced_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS analytics.customers (
    customer_key        TEXT PRIMARY KEY,  -- deterministic SHA-256 prefix of normalized email + name
    contact_key         TEXT,              -- deterministic SHA-256 prefix of normalized email/phone (matches Chatwoot/Twenty contact)
    display_name        TEXT NOT NULL,
    phone_last4         TEXT,
    twenty_person_id    TEXT,
    invoice_client_id   TEXT,
    is_synthetic        BOOLEAN NOT NULL DEFAULT TRUE,
    first_order_at      TIMESTAMPTZ,
    last_order_at       TIMESTAMPTZ,
    crm_created_at      TIMESTAMPTZ,
    total_orders        INTEGER NOT NULL DEFAULT 0,
    delivered_orders    INTEGER NOT NULL DEFAULT 0,
    cancelled_orders    INTEGER NOT NULL DEFAULT 0,
    unavailable_orders  INTEGER NOT NULL DEFAULT 0,
    total_spent         NUMERIC(14,2) NOT NULL DEFAULT 0,
    avg_rating          NUMERIC(4,2),
    synced_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE analytics.customers ADD COLUMN IF NOT EXISTS contact_key TEXT;

CREATE TABLE IF NOT EXISTS analytics.orders (
    order_id                  TEXT PRIMARY KEY,
    customer_key              TEXT NOT NULL REFERENCES analytics.customers(customer_key),
    state                     TEXT NOT NULL,
    is_completed              BOOLEAN NOT NULL DEFAULT FALSE,
    is_cancelled              BOOLEAN NOT NULL DEFAULT FALSE,
    cancellation_stage        TEXT,   -- 'Before confirmation' / 'After confirmation' / NULL
    cancellation_reason       TEXT,   -- NULL: operational service does not record cancellation reasons
    is_unavailable            BOOLEAN NOT NULL DEFAULT FALSE,
    is_pending                BOOLEAN NOT NULL DEFAULT FALSE,
    order_total               NUMERIC(12,2) NOT NULL,
    subtotal                  NUMERIC(12,2) NOT NULL,
    delivery_fee              NUMERIC(12,2) NOT NULL DEFAULT 30,
    item_count                INTEGER NOT NULL DEFAULT 0,
    held_stock                BOOLEAN NOT NULL DEFAULT FALSE,
    consumed_stock            BOOLEAN NOT NULL DEFAULT FALSE,
    driver_name               TEXT,
    rating                    SMALLINT CHECK (rating IS NULL OR (rating BETWEEN 1 AND 5)),
    invoice_id                TEXT,
    invoice_number            TEXT,
    invoice_amount            NUMERIC(12,2),
    invoice_voided            BOOLEAN NOT NULL DEFAULT FALSE,
    payment_id                TEXT,
    payment_mode              TEXT NOT NULL DEFAULT 'Cash on Delivery (Simulated)',
    twenty_person_id          TEXT,
    twenty_opportunity_id     TEXT,
    crm_sync_state            TEXT,
    chatwoot_conversation_id  INTEGER,
    last_error                TEXT,
    last_action               TEXT,
    is_synthetic              BOOLEAN NOT NULL DEFAULT TRUE,
    created_at                TIMESTAMPTZ NOT NULL,
    order_date                DATE NOT NULL,
    order_hour                SMALLINT NOT NULL,
    queued_at                 TIMESTAMPTZ,
    confirmed_at              TIMESTAMPTZ,
    preparing_at              TIMESTAMPTZ,
    ready_at                  TIMESTAMPTZ,
    dispatched_at             TIMESTAMPTZ,
    paid_at                   TIMESTAMPTZ,
    delivered_at              TIMESTAMPTZ,
    cancelled_at              TIMESTAMPTZ,
    unavailable_at            TIMESTAMPTZ,
    prep_duration_sec         NUMERIC(12,2),
    delivery_duration_sec     NUMERIC(12,2),
    total_fulfillment_sec     NUMERIC(12,2),
    synced_at                 TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_orders_date ON analytics.orders(order_date);
CREATE INDEX IF NOT EXISTS idx_orders_state ON analytics.orders(state);
CREATE INDEX IF NOT EXISTS idx_orders_customer ON analytics.orders(customer_key);
CREATE INDEX IF NOT EXISTS idx_orders_created_at ON analytics.orders(created_at);

CREATE TABLE IF NOT EXISTS analytics.order_items (
    order_id     TEXT NOT NULL REFERENCES analytics.orders(order_id) ON DELETE CASCADE,
    item_name    TEXT NOT NULL,
    quantity     INTEGER NOT NULL,
    unit_price   NUMERIC(12,2) NOT NULL,
    line_total   NUMERIC(12,2) NOT NULL,
    category     TEXT,  -- NULL: menu.json has no native category
    order_date   DATE NOT NULL,
    order_state  TEXT NOT NULL,
    PRIMARY KEY (order_id, item_name)
);

CREATE INDEX IF NOT EXISTS idx_order_items_name ON analytics.order_items(item_name);
CREATE INDEX IF NOT EXISTS idx_order_items_date ON analytics.order_items(order_date);

CREATE TABLE IF NOT EXISTS analytics.order_ingredient_needs (
    order_id        TEXT NOT NULL REFERENCES analytics.orders(order_id) ON DELETE CASCADE,
    ingredient_key  TEXT NOT NULL,
    quantity        NUMERIC(14,3) NOT NULL,
    consumed        BOOLEAN NOT NULL DEFAULT FALSE,
    held            BOOLEAN NOT NULL DEFAULT FALSE,
    order_date      DATE NOT NULL,
    PRIMARY KEY (order_id, ingredient_key)
);

CREATE INDEX IF NOT EXISTS idx_oin_ingredient ON analytics.order_ingredient_needs(ingredient_key);

CREATE TABLE IF NOT EXISTS analytics.order_status_history (
    event_key      TEXT PRIMARY KEY,
    order_id       TEXT NOT NULL,
    source_system  TEXT NOT NULL,
    event_type     TEXT NOT NULL,
    from_state     TEXT,
    to_state       TEXT,
    action         TEXT,
    detail         TEXT,
    occurred_at    TIMESTAMPTZ NOT NULL,
    synced_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_osh_order ON analytics.order_status_history(order_id);
CREATE INDEX IF NOT EXISTS idx_osh_occurred ON analytics.order_status_history(occurred_at);

CREATE TABLE IF NOT EXISTS analytics.invoices (
    invoice_id      TEXT PRIMARY KEY,
    invoice_number  TEXT,
    order_id        TEXT,
    client_id       TEXT,
    status_id       TEXT,
    status_label    TEXT NOT NULL,
    amount          NUMERIC(12,2) NOT NULL,
    paid_to_date    NUMERIC(12,2) NOT NULL DEFAULT 0,
    balance         NUMERIC(12,2) NOT NULL DEFAULT 0,
    is_deleted      BOOLEAN NOT NULL DEFAULT FALSE,
    is_synthetic    BOOLEAN NOT NULL DEFAULT TRUE,
    invoice_date    DATE,
    created_at      TIMESTAMPTZ,
    updated_at      TIMESTAMPTZ,
    synced_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_invoices_order ON analytics.invoices(order_id);

CREATE TABLE IF NOT EXISTS analytics.payments (
    payment_id      TEXT PRIMARY KEY,
    payment_number  TEXT,
    order_id        TEXT,
    client_id       TEXT,
    invoice_id      TEXT,
    amount          NUMERIC(12,2) NOT NULL,
    status_id       TEXT,
    payment_mode    TEXT NOT NULL DEFAULT 'Cash on Delivery (Simulated)',
    is_deleted      BOOLEAN NOT NULL DEFAULT FALSE,
    is_synthetic    BOOLEAN NOT NULL DEFAULT TRUE,
    payment_date    DATE,
    created_at      TIMESTAMPTZ,
    updated_at      TIMESTAMPTZ,
    synced_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_payments_order ON analytics.payments(order_id);

CREATE TABLE IF NOT EXISTS analytics.inventory_items (
    ingredient_key              TEXT PRIMARY KEY,
    part_id                     INTEGER NOT NULL,
    stock_item_id               INTEGER NOT NULL,
    part_name                   TEXT NOT NULL,
    unit                        TEXT,
    quantity_on_hand            NUMERIC(14,3) NOT NULL,
    reserved_quantity           NUMERIC(14,3) NOT NULL DEFAULT 0,
    available_quantity          NUMERIC(14,3) NOT NULL,
    inventree_minimum_stock     NUMERIC(14,3) NOT NULL DEFAULT 0,
    analytics_reorder_threshold NUMERIC(14,3) NOT NULL DEFAULT 0,
    is_low_stock                BOOLEAN NOT NULL DEFAULT FALSE,
    in_stock                    BOOLEAN NOT NULL DEFAULT TRUE,
    status_code                 INTEGER,
    supplier_name               TEXT,
    supplier_sku                TEXT,
    synced_at                   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS analytics.stock_movements (
    tracking_id     INTEGER PRIMARY KEY,
    stock_item_id   INTEGER NOT NULL,
    ingredient_key  TEXT,
    part_id         INTEGER,
    tracking_type   INTEGER,
    movement_label  TEXT,
    quantity_delta  NUMERIC(14,3),
    quantity_after  NUMERIC(14,3),
    notes           TEXT,
    order_id        TEXT,
    occurred_at     TIMESTAMPTZ NOT NULL,
    synced_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_stock_movements_item ON analytics.stock_movements(ingredient_key);
CREATE INDEX IF NOT EXISTS idx_stock_movements_order ON analytics.stock_movements(order_id);

CREATE TABLE IF NOT EXISTS analytics.inventory_snapshots (
    snapshot_hour       TIMESTAMPTZ NOT NULL,
    snapshot_date       DATE NOT NULL,
    ingredient_key      TEXT NOT NULL,
    quantity_on_hand    NUMERIC(14,3) NOT NULL,
    reserved_quantity   NUMERIC(14,3) NOT NULL DEFAULT 0,
    available_quantity  NUMERIC(14,3) NOT NULL,
    is_low_stock        BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (snapshot_hour, ingredient_key)
);

CREATE TABLE IF NOT EXISTS analytics.crm_opportunities (
    opportunity_id       TEXT PRIMARY KEY,
    order_id             TEXT,
    name                 TEXT,
    stage                TEXT,
    amount_inr           NUMERIC(12,2),
    currency_code        TEXT,
    point_of_contact_id  TEXT,
    created_at           TIMESTAMPTZ,
    updated_at           TIMESTAMPTZ,
    synced_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_crm_opps_order ON analytics.crm_opportunities(order_id);

CREATE TABLE IF NOT EXISTS analytics.customer_ratings (
    order_id                 TEXT PRIMARY KEY REFERENCES analytics.orders(order_id) ON DELETE CASCADE,
    customer_key             TEXT NOT NULL,
    score                    SMALLINT NOT NULL CHECK (score BETWEEN 1 AND 5),
    requires_manager_review  BOOLEAN NOT NULL DEFAULT FALSE,
    manager_note_recorded    BOOLEAN NOT NULL DEFAULT FALSE,
    rated_at                 TIMESTAMPTZ,
    is_synthetic             BOOLEAN NOT NULL DEFAULT TRUE,
    synced_at                TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS analytics.integration_events (
    event_key      TEXT PRIMARY KEY,
    source_system  TEXT NOT NULL,
    flow_id        TEXT,
    flow_name      TEXT,
    order_id       TEXT,
    status         TEXT NOT NULL,
    is_failure     BOOLEAN NOT NULL DEFAULT FALSE,
    duration_ms    NUMERIC(12,2),
    detail         TEXT,
    started_at     TIMESTAMPTZ NOT NULL,
    finished_at    TIMESTAMPTZ,
    synced_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_int_events_source ON analytics.integration_events(source_system);
CREATE INDEX IF NOT EXISTS idx_int_events_started ON analytics.integration_events(started_at);

CREATE TABLE IF NOT EXISTS analytics.sync_state (
    source_name           TEXT PRIMARY KEY,
    last_started_at       TIMESTAMPTZ,
    last_success_at       TIMESTAMPTZ,
    last_status           TEXT,
    last_watermark        TEXT,
    records_synced        INTEGER NOT NULL DEFAULT 0,
    consecutive_failures  INTEGER NOT NULL DEFAULT 0,
    last_error            TEXT,
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS analytics.sync_runs (
    run_id            BIGSERIAL PRIMARY KEY,
    mode              TEXT NOT NULL,
    status            TEXT NOT NULL,
    started_at        TIMESTAMPTZ NOT NULL,
    finished_at       TIMESTAMPTZ,
    duration_ms       NUMERIC(12,2),
    records_upserted  INTEGER NOT NULL DEFAULT 0,
    source_results    JSONB,
    error_summary     TEXT
);

CREATE TABLE IF NOT EXISTS analytics.reconciliation_runs (
    run_id                        BIGSERIAL PRIMARY KEY,
    sync_run_id                   BIGINT,
    checked_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    snapshot_started_at           TIMESTAMPTZ,
    snapshot_finished_at          TIMESTAMPTZ,
    status                        TEXT NOT NULL,
    orders_sqlite_count           INTEGER,
    orders_analytics_count        INTEGER,
    invoice_ninja_invoiced_total  NUMERIC(14,2),
    invoice_ninja_paid_total      NUMERIC(14,2),
    analytics_payments_total      NUMERIC(14,2),
    inventory_mismatches          INTEGER,
    pending_count                 INTEGER NOT NULL DEFAULT 0,
    issues_count                  INTEGER NOT NULL DEFAULT 0,
    unavailable_sources           JSONB,
    mismatch_details              JSONB,
    details                       JSONB
);

-- Additive migrations for existing volumes created before reconciliation coordination
ALTER TABLE analytics.reconciliation_runs ADD COLUMN IF NOT EXISTS sync_run_id BIGINT;
ALTER TABLE analytics.reconciliation_runs ADD COLUMN IF NOT EXISTS snapshot_started_at TIMESTAMPTZ;
ALTER TABLE analytics.reconciliation_runs ADD COLUMN IF NOT EXISTS snapshot_finished_at TIMESTAMPTZ;
ALTER TABLE analytics.reconciliation_runs ADD COLUMN IF NOT EXISTS pending_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE analytics.reconciliation_runs ADD COLUMN IF NOT EXISTS unavailable_sources JSONB;
ALTER TABLE analytics.reconciliation_runs ADD COLUMN IF NOT EXISTS mismatch_details JSONB;

-- Demo reporting views for Metabase dashboards & signed embedding.

CREATE OR REPLACE VIEW analytics.v_orders_overview AS
SELECT
    o.order_id,
    o.customer_key,
    CASE WHEN c.total_orders > 1 THEN 'Repeat' ELSE 'New' END AS customer_segment,
    o.state,
    o.is_completed,
    o.is_cancelled,
    o.cancellation_stage,
    o.is_unavailable,
    o.is_pending,
    o.order_total,
    o.subtotal,
    o.delivery_fee,
    o.item_count,
    o.held_stock,
    o.consumed_stock,
    o.driver_name,
    o.rating,
    o.invoice_number,
    o.invoice_amount,
    o.invoice_voided,
    COALESCE(inv.paid_to_date, CASE WHEN o.payment_id IS NOT NULL THEN o.order_total ELSE 0 END) AS collected_amount,
    CASE
        WHEN o.is_cancelled OR o.is_unavailable OR o.invoice_voided THEN 0
        WHEN inv.invoice_id IS NOT NULL THEN inv.balance
        WHEN o.payment_id IS NOT NULL THEN 0
        WHEN o.invoice_id IS NOT NULL THEN o.order_total
        ELSE 0
    END AS outstanding_amount,
    o.payment_mode,
    o.crm_sync_state,
    o.last_error,
    o.is_synthetic,
    o.created_at,
    o.order_date,
    DATE_TRUNC('week', o.order_date)::DATE AS order_week,
    DATE_TRUNC('month', o.order_date)::DATE AS order_month,
    o.order_hour,
    o.prep_duration_sec,
    o.delivery_duration_sec,
    o.total_fulfillment_sec
FROM analytics.orders o
JOIN analytics.customers c ON c.customer_key = o.customer_key
LEFT JOIN analytics.invoices inv ON inv.invoice_id = o.invoice_id AND NOT inv.is_deleted;

CREATE OR REPLACE VIEW analytics.v_daily_sales AS
SELECT
    order_date,
    COUNT(*) AS total_orders,
    COUNT(*) FILTER (WHERE is_completed) AS completed_orders,
    COUNT(*) FILTER (WHERE is_cancelled) AS cancelled_orders,
    COUNT(*) FILTER (WHERE is_unavailable) AS unavailable_orders,
    COALESCE(SUM(order_total), 0) AS gross_order_value,
    COALESCE(SUM(order_total) FILTER (WHERE is_completed), 0) AS completed_order_value,
    COALESCE(SUM(collected_amount), 0) AS collected_payments,
    COALESCE(SUM(outstanding_amount), 0) AS outstanding_payments,
    ROUND(AVG(order_total)::NUMERIC, 2) AS avg_order_value
FROM analytics.v_orders_overview
GROUP BY order_date
ORDER BY order_date;

CREATE OR REPLACE VIEW analytics.v_item_sales AS
SELECT
    oi.item_name,
    oi.order_date,
    oi.order_state,
    SUM(oi.quantity) AS units_ordered,
    SUM(oi.line_total) AS gross_revenue,
    SUM(oi.quantity) FILTER (WHERE oi.order_state = 'Delivered') AS delivered_units,
    SUM(oi.line_total) FILTER (WHERE oi.order_state = 'Delivered') AS delivered_revenue
FROM analytics.order_items oi
GROUP BY oi.item_name, oi.order_date, oi.order_state;

CREATE OR REPLACE VIEW analytics.v_inventory_health AS
SELECT
    i.ingredient_key,
    i.part_name,
    i.unit,
    i.quantity_on_hand,
    i.reserved_quantity,
    i.available_quantity,
    i.inventree_minimum_stock,
    i.analytics_reorder_threshold,
    i.is_low_stock,
    i.in_stock,
    i.supplier_name,
    i.supplier_sku,
    COALESCE(c.total_consumed, 0) AS total_consumed,
    COALESCE(s.shortage_orders, 0) AS shortage_order_count,
    i.synced_at
FROM analytics.inventory_items i
LEFT JOIN (
    SELECT ingredient_key, SUM(quantity) AS total_consumed
    FROM analytics.order_ingredient_needs
    WHERE consumed = TRUE
    GROUP BY ingredient_key
) c ON c.ingredient_key = i.ingredient_key
LEFT JOIN (
    SELECT n.ingredient_key, COUNT(DISTINCT n.order_id) AS shortage_orders
    FROM analytics.order_ingredient_needs n
    JOIN analytics.orders o ON o.order_id = n.order_id
    WHERE o.is_unavailable = TRUE
    GROUP BY n.ingredient_key
) s ON s.ingredient_key = i.ingredient_key;

CREATE OR REPLACE VIEW analytics.v_shortage_trends AS
SELECT
    o.order_date,
    n.ingredient_key,
    COUNT(DISTINCT o.order_id) AS unavailable_orders,
    SUM(n.quantity) AS requested_qty
FROM analytics.orders o
JOIN analytics.order_ingredient_needs n ON n.order_id = o.order_id
WHERE o.is_unavailable = TRUE
GROUP BY o.order_date, n.ingredient_key
ORDER BY o.order_date, n.ingredient_key;

CREATE OR REPLACE VIEW analytics.v_customer_summary AS
SELECT
    customer_key,
    display_name,
    CASE WHEN total_orders > 1 THEN 'Repeat' ELSE 'New' END AS customer_segment,
    total_orders,
    delivered_orders,
    cancelled_orders,
    unavailable_orders,
    total_spent,
    avg_rating,
    first_order_at,
    last_order_at,
    is_synthetic,
    contact_key,
    (contact_key IS NOT NULL AND COUNT(*) OVER (PARTITION BY contact_key) > 1) AS shared_contact
FROM analytics.customers;

CREATE OR REPLACE VIEW analytics.v_integration_health AS
SELECT
    DATE_TRUNC('hour', started_at) AS event_hour,
    source_system,
    status,
    is_failure,
    COUNT(*) AS event_count,
    ROUND(AVG(duration_ms)::NUMERIC, 1) AS avg_duration_ms
FROM analytics.integration_events
GROUP BY DATE_TRUNC('hour', started_at), source_system, status, is_failure
ORDER BY event_hour DESC;

-- Ensure read-only role can read all created objects.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metabase_ro') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA analytics TO metabase_ro';
        EXECUTE 'GRANT SELECT ON ALL TABLES IN SCHEMA analytics TO metabase_ro';
        EXECUTE 'GRANT SELECT ON ALL SEQUENCES IN SCHEMA analytics TO metabase_ro';
    END IF;
END $$;
