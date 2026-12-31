# Arivien Foods — Analytics & Business Intelligence (Metabase)

This document describes the Business Intelligence and Analytics module added to Arivien Foods using **Metabase OSS `v0.64.15`** and a dedicated **PostgreSQL 16** analytics warehouse (`arivien_analytics`), retaining SQLite (`orders.db`) as the operational store and adding an order_events table.

> **Important:** All orders, customer identities, ratings, and cash-on-delivery payments in this demo are **synthetic test data and simulated payments**. No real customer data is used.

---

## 1. Updated Architecture

```mermaid
flowchart TD
  D["Kitchen Dashboard (:18040)\n& Analytics Page (/analytics)"] -->|Orders & Actions| O["Order Service (:8040)"]
  O <-->|Operational State & order_events| S[("SQLite\norders.db")]
  O -->|Order Events| A["Activepieces (:18096)"]
  A -->|Callback| O
  O <-->|Conversations & Ratings| C["Chatwoot (:13001)"]
  O -->|Contacts & Deals| T["Twenty CRM (:13000)"]
  O <-->|Stock & Audit| I["InvenTree (:13003)"]
  O <-->|Invoices & Payments| N["Invoice Ninja (:13002)"]

  subgraph BI ["Analytics Module (isolated 'bi' network)"]
    SYNC["analytics-sync (:8050 internal)\n30s incremental ETL + 300s reconcile"]
    PG[("bi-db (PostgreSQL 16)\n• arivien_analytics\n• metabase_app")]
    MB["Metabase OSS v0.64.15 (:13004)"]
  end

  O -.->|GET /internal/export\ntoken-protected export| SYNC
  C -.->|Transition & rating timestamps| SYNC
  T -.->|Opportunities & CRM timestamps| SYNC
  I -.->|Stock, parts, suppliers & /api/audit/| SYNC
  N -.->|Invoices & payments| SYNC
  A -.->|Workflow run logs| SYNC

  SYNC -->|analytics_etl writes| PG
  PG -->|metabase_ro reads| MB
  D -.->|Short-lived HS256 JWT\nStatic Embed for 10 min| MB
```

### Design Principles

- **Operational isolation:** The analytics stack runs on its own Docker network (`bi`), its own PostgreSQL volume (`bi-pgdata`), and its own Metabase metadata DB (`metabase_app`). Failures in Metabase, `bi-db`, or `analytics-sync` do not directly block order processing.
- **Least privilege:** Metabase connects exclusively via the PostgreSQL `metabase_ro` role (`default_transaction_read_only = on`, `SELECT` on `analytics.*` only, no access to `metabase_app`, no `INSERT`/`UPDATE`/`DELETE`/`DDL`).
- **Privacy by design:** Raw customer emails, full phone numbers, and street addresses are excluded from the structured customer fields in `arivien_analytics`. Customers are identified by a deterministic SHA-256 `customer_key` prefix, display label, and `phone_last4`.
- **No public links:** `enable-public-sharing` is disabled. Kitchen Dashboard embedding uses Metabase OSS **signed static embedding** (server-side HS256 JWT with 10-minute expiry). The "Powered by Metabase" attribution is preserved in compliance with Metabase OSS licensing (AGPLv3).

---

### Customer identity

The order service derives a demo email from the phone number. Chatwoot and Twenty CRM can therefore associate multiple historical names with one contact or person. Analytics leaves those records intact. It uses a truncated SHA-256 hash of normalized email and name for the customer key, and a separate email hash for the contact key. Missing email falls back to an order-specific key. The customer view marks multiple profiles on one contact as `shared_contact`.

Matching is approximate. Name changes can split a profile, and identical names on one phone can merge. These hashes are pseudonyms, not anonymization. Display names and the last four phone digits remain in the warehouse. Treat exports, logs and dashboard links as private. Use synthetic data only.

## 2. Services & Ports

| Service | Image | Host Port | Role |
|---|---|---:|---|
| `bi-db` | `postgres:16` | internal only | Stores `arivien_analytics` warehouse and `metabase_app` metadata |
| `analytics-sync` | `./analytics/Dockerfile` (`python:3.12-alpine`) | internal (`:8050`) | Incremental ETL, reconciliation, and status API |
| `metabase` | `metabase/metabase:v0.64.15` | `127.0.0.1:13004` | BI platform, SQL exploration, and dashboards |

Core stack size: **19 services** (or **22 services** with `--mail`). All published ports are bound strictly to `127.0.0.1`.

---

## 3. Analytics Database Schema (`arivien_analytics`, schema `analytics`)

Defined in [analytics/schema.sql](../analytics/schema.sql) and initialized by [analytics/init-db.sh](../analytics/init-db.sh).

### Core Tables (17)

| Table | Primary Key | Source | Purpose |
|---|---|---|---|
| `menu_items` | `item_name` | `app/menu.json` | Menu prices and recipe BOMs (`category` is `NULL` — not in source) |
| `customers` | `customer_key` | Orders + Twenty CRM | Pseudonymous customer profile and rollup metrics |
| `orders` | `order_id` | Order service + Chatwoot | Order lifecycle, totals, flags, timestamps, durations, cancellation stage |
| `order_items` | `(order_id, item_name)` | Order service | Line items per order |
| `order_ingredient_needs` | `(order_id, ingredient_key)` | Order service | Calculated ingredient demand per order (`held`, `consumed`) |
| `order_status_history` | `event_key` | `order_events` + Chatwoot | Audit trail of creations, transitions, alerts, ratings, and retries |
| `invoices` | `invoice_id` | Invoice Ninja | Invoices, balances, and cancellation status |
| `payments` | `payment_id` | Invoice Ninja | Simulated COD payments linked to orders and invoices |
| `inventory_items` | `ingredient_key` | InvenTree | On-hand stock, local reservations, thresholds, supplier info |
| `stock_movements` | `tracking_id` | InvenTree `/api/audit/` | Historical stock deltas linked to `FOOD-*` order references |
| `inventory_snapshots` | `(snapshot_hour, ingredient_key)` | Derived on sync | Hourly stock level snapshots for trend tracking |
| `crm_opportunities` | `opportunity_id` | Twenty CRM | Opportunities, stages, and INR amounts |
| `customer_ratings` | `order_id` | Order service + Chatwoot | 1–5 meal ratings and manager-review flags (`score <= 2`) |
| `integration_events` | `event_key` | Activepieces + `order_events` | Workflow run history, failures, retries, and durations |
| `sync_state` | `source_name` | `analytics-sync` | Per-source watermark, last success, failure counter, last error |
| `sync_runs` | `run_id` | `analytics-sync` | Audit log of every sync cycle (`ok`, `partial`, `failed`) |
| `reconciliation_runs` | `run_id` | `analytics-sync` | Cross-system reconciliation checks and issue counts |

### Reporting Views (7)

- `analytics.v_orders_overview` — Joined order KPI view (with `customer_segment`, `collected_amount`, `outstanding_amount`, `order_week`, `order_month`)
- `analytics.v_daily_sales` — Daily order volume, gross/completed values, collected/outstanding totals, AOV
- `analytics.v_item_sales` — Menu item units and revenue by date and status
- `analytics.v_inventory_health` — Stock on hand, reservations, thresholds, consumption, shortage counts
- `analytics.v_shortage_trends` — Unavailable orders grouped by date and ingredient
- `analytics.v_customer_summary` — Pseudonymous customer metrics and segments (no phone/email/address)
- `analytics.v_integration_health` — Hourly integration event counts and average durations by source/status

---

## 4. Data Synchronization & Reconciliation Workflow

Implemented in [analytics/sync_service.py](../analytics/sync_service.py).

- **Initial import:** Runs automatically on startup and loads all existing operational orders, Chatwoot transition timestamps, Invoice Ninja invoices/payments, InvenTree stock/suppliers/audit log movements, Twenty CRM opportunities, and Activepieces flow runs.
- **Incremental sync (every 30s):** Configurable via `SYNC_INTERVAL_SECONDS`. Uses `since_event_id` watermark for `order_events`, fetches only un-finalized/incomplete Chatwoot conversations, and performs idempotent `INSERT ... ON CONFLICT DO UPDATE` upserts everywhere so duplicate runs **never** inflate metrics.
- **Per-source failure isolation:** Each of the 6 sources runs in its own transaction. If one source is down (e.g., Twenty CRM stopped), the remaining 5 sources still commit cleanly, `sync_runs.status` is logged as `partial`, `consecutive_failures` increments, and the source recovers automatically on the next cycle.
- **Retries & recovery:** HTTP requests retry transient 5xx/429/network errors with backoff. Activepieces JWT tokens refresh automatically using `.local/analytics-secrets/ap_password` if expired.
- **Coordinated sync + reconciliation pipeline:** A single mutex serializes synchronization and reconciliation inside `analytics-sync` so they never overlap or compare mid-write state. Both **Sync now** and **Reconcile** (plus scheduled 300s reconciliation) execute a full incremental sync *before* verifying records against a consistent `sync_run_id` / `snapshot_started_at` watermark.
- **Explicit status taxonomy (never hides errors):**
  - `synchronizing` (`Synchronizing…`): Sync or reconciliation is actively running.
  - `match` (`Reconcile · Match`): All critical sources reachable, zero genuine mismatches, zero pending lags.
  - `pending_verification` (`Pending verification`): Transient in-flight orders/updates arrived after `snapshot_started_at`; triggers at most one bounded catch-up sync and never falsely claims `Match` if writes remain in flight.
  - `mismatch` (`Mismatch · N issue(s)`): Genuine discrepancy (missing/orphaned order, total/payment/balance/status diff, or inventory drift) — reported immediately and never suppressed.
  - `source_unavailable` (`Source unavailable`): One or more critical live sources (`orders_service`, `invoice_ninja`, `inventree`) could not be reached during verification.
- **Automated reconciliation (every 300s):** Configurable via `RECONCILE_INTERVAL_SECONDS`. Performs per-record ID/amount/balance/status checks against live SQLite orders (including `last_event_ts`), Invoice Ninja invoices/payments, and InvenTree stock balances, persisting `sync_run_id`, `snapshot_started_at`, `snapshot_finished_at`, `pending_count`, `unavailable_sources`, and `mismatch_details` in `analytics.reconciliation_runs`.
- **Internal control API** (container networks only, no published port): `GET /health`, `GET /status` (includes live `pipeline_phase`), `POST /sync` (sync + reconcile), `POST /reconcile` (sync + reconcile; supports internal `?skip_sync=1` only for QA lag/mismatch testing).

### InvenTree 1.8.0 Compatibility Note

InvenTree 1.8.0 replaced the legacy `/api/stock/track/` endpoint with the unified audit log endpoint `/api/audit/`. `analytics-sync` reads `model_type == "stock.stockitem"` entries with `changes.quantity` deltas and links them to `FOOD-*` order references found in `notes`.

---

## 5. Metabase Dashboards (5 Dashboards, 42 Cards)

Provisioned idempotently by [analytics/setup_metabase.py](../analytics/setup_metabase.py). Dashboard slug-to-ID mappings are written to `.local/runtime/metabase-dashboards.json`.

| Dashboard | Cards | Filters | Highlights |
|---|---:|---|---|
| **Executive Overview** | 10 | Start Date, End Date, Order Status | Total/completed orders, total order value, collected (COD sim.), outstanding, AOV, cancel rate, status donut, revenue breakdown, live reconciliation table |
| **Sales Analytics** | 6 | Start Date, End Date, Order Status | Daily/weekly/monthly sales, best-selling items, peak ordering hours (UTC), item details table |
| **Customer Analytics** | 8 | Start Date, End Date | Total/new/repeat customers, avg meal rating, segment pie, rating & order frequency distributions, customer summary with shared-contact flag |
| **Inventory Analytics** | 9 | Start Date, End Date | Tracked/low-stock/out-of-stock KPIs, stock by ingredient, consumption chart, shortage trends, supplier watchlist, InvenTree stock movement log |
| **Operational Analytics** | 9 | Start Date, End Date, Order Status | Pending orders, avg prep & delivery durations, integration failures, status distribution, cancellations by stage, per-order durations, sync runs table |

### Kitchen Dashboard Integration

- Added an **Analytics** navigation pill to [app/index.html](../app/index.html).
- Added [app/analytics.html](../app/analytics.html) matching the Arivien Foods theme (`#103c30` / `#f6f5ee`), displaying live KPI cards, Metabase/Sync/Reconciliation status badges, manual **Sync now** and **Reconcile** actions, per-source status chips, and tabbed signed-JWT Metabase embeds with automatic token refresh.
- Added safe backend endpoints in [app/app.py](../app/app.py): `GET /analytics`, `GET /analytics/status`, `GET /analytics/embed/<slug>`, `POST /analytics/sync`, `POST /analytics/reconcile`, and token-protected `GET /internal/export`.

---

## 6. Installation, Startup & Operations

Follow the [Linux quickstart](../README.md#start-on-linux). The component command assumes the operational apps have already been provisioned. On upgrade, keep the matching .local directory and Docker volumes together. The next normal startup reapplies reporting grants and refreshes dashboard definitions.

```bash
# Start full platform (including bi-db, analytics-sync, Metabase & automated dashboard setup)
./start.sh

# Provision or re-provision only the analytics module & Metabase dashboards
bash manage.sh component analytics

# Check status of all 19 core services (22 with --mail)
./status.sh

# Monitor CPU & RAM
./monitor.sh --no-stream

# Stop all services (preserves bi-pgdata and all operational volumes)
./stop.sh
```

Local sign-in for Metabase:
- **URL:** http://localhost:13004
- **Kitchen Analytics page:** http://localhost:18040/analytics
- **Email:** `operator@arivien.test`
- **Password file:** `.local/metabase-password` (never commit or share)

All generated analytics credentials reside under `.local/` (mode `0600`, ignored by Git).

---

## 7. Security Considerations

1. **No public anonymous dashboards:** `enable-public-sharing` is explicitly `false`; no dashboard has a `public_uuid`.
2. **Signed static embedding:** Short-lived HS256 JWT tokens (`exp=600s`) are generated server-side using `.local/metabase-embedding-key` (`MB_EMBEDDING_SECRET_KEY`). Tampered tokens return HTTP 400.
3. **Read-only DB role:** `metabase_ro` is enforced at the PostgreSQL role level (`default_transaction_read_only = on`, `statement_timeout = 30s`, no write/DDL privileges, no `CONNECT` on `metabase_app`).
4. **PII minimization:** `/internal/export` requires `X-Analytics-Token` (compared with `hmac.compare_digest`) and strips `email`, `phone`, `address`, `name`, `token`, `source`, and `event` before leaving `orders`.
5. **Loopback binding:** Port `13004` is bound to `127.0.0.1` only. `bi-db` and `analytics-sync` expose no host ports.

---

## 8. Troubleshooting

| Symptom | Cause / Fix |
|---|---|
| Kitchen Analytics shows `Metabase · Offline` | Check `docker ps` and `docker logs arivien-foods-metabase-1`. Wait ~60–120s on startup. Order processing stays unaffected. |
| `Sync · PARTIAL` badge | Hover/read the **Pipeline & Source Status** chips to identify the failing source. It retries automatically every 30s. |
| Dashboards not provisioned | Run `bash manage.sh component analytics` once Metabase is healthy. |
| `bi-db` password error | Restore the matching private .local configuration from backup. Generating fresh passwords does not reset existing database roles. Preserve bi-pgdata. |
| High RAM pressure | Metabase JVM is capped at `-Xmx512m` (`mem_limit: 1152m`). Use `./monitor.sh --no-stream` to inspect containers. |

---

## 9. Known Limitations & Unsupported Metrics

| Metric / Capability | Status | Reason |
|---|---|---|
| Sales by food category | **Not available** | `app/menu.json` has no `category` field. Column left `NULL` rather than fabricating categories. |
| Cancellation reasons | **Not recorded** | Order service does not collect a reason string. Dashboards distinguish *Before confirmation* vs *After confirmation*. |
| Real payment gateway fees / settlements | **Not applicable** | Cash-on-delivery payments are simulated in Invoice Ninja. |
| Real courier GPS / distance | **Not available** | Driver (`Anu`, `Dev`, `Meera`) is assigned deterministically by order ID hash. |
| Ingredient unit cost / COGS / margin | **Not available** | InvenTree stock items store quantities and units only; purchase costs are not seeded. |
| Customer acquisition channel / demographics | **Not available** | Not captured by the Kitchen Demo order form. |
| Interactive / SSO embedding | **Not included** | Metabase OSS (AGPLv3) includes Static Embedding only; Interactive/SSO embedding requires Pro/Enterprise. |
| Historical timestamps precision | **Partial** | Pre-existing orders derive timestamps from Chatwoot message `created_at` (second precision). New orders also log `order_events` in SQLite. |

---

## 10. Future Improvements

- Add native `category` field to `app/menu.json` and optional cancellation reason dropdown to the Kitchen Dashboard.
- Add ingredient unit costs in InvenTree to enable COGS and gross-margin analytics.
- Introduce event-driven change capture (e.g., Redis/webhook trigger) to drop sync latency from 30s to near-instant.
- Add scheduled Slack/Discord or email alerts on Metabase Pulses/Alerts for low stock and reconciliation mismatches.
- Add role-based authentication and TLS reverse proxy before any non-local deployment.
