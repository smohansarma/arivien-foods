# Arivien Foods — Metabase Analytics Implementation Report

**Date:** 31 December 2026
**Project:** Arivien Foods
**Scope:** Metabase OSS Business Intelligence & Analytics Integration

> **Data Notice:** All orders, customer profiles, meal ratings, and cash-on-delivery payments shown in this report are **synthetic test records and simulated payments**. No real customer data or public dashboard links are used.

---

## 1. Executive Summary

The Arivien Foods platform has been extended with a complete, isolated Business Intelligence & Analytics module powered by **Metabase OSS `v0.64.15`** and a dedicated **PostgreSQL 16** warehouse (`arivien_analytics`), preserving the existing operational SQLite database (`orders.db`) and all 16 existing core services.

### Key Deliverables

- **Dedicated Analytics Warehouse (`bi-db`, PostgreSQL 16):** 17 tables and 7 reporting views in schema `analytics`, plus isolated `metabase_app` metadata database.
- **Automated ETL & Reconciliation Service (`analytics-sync`):** Initial historical import, 30-second incremental sync across all 6 data sources, idempotent upserts, per-source failure isolation, automatic JWT token refresh, and 300-second cross-system reconciliation.
- **Metabase OSS (`metabase`, `v0.64.15`):** Automated first-run setup, read-only database connection (`metabase_ro`), **5 dashboards / 42 SQL cards** with date & status filters, public sharing disabled, and signed static embedding enabled.
- **Kitchen Dashboard Integration (`/analytics`):** Consistent Arivien Foods UI with live KPI ribbon, sync/reconciliation badges, manual **Sync now** / **Reconcile** actions, per-source health chips, and tabbed signed-JWT Metabase embeds.
- **Non-blocking Order Event Logging:** Added append-only `order_events` table in SQLite wrapped in `try/except` so analytics logging can never interrupt order processing.
- **Full Documentation & Tests:** Updated `README.md`, added `docs/ANALYTICS.md`, this report, and live verification screenshots under `docs/screenshots/`.

---

## 2. Live Service URLs

| Service | Local URL | Purpose |
|---|---|---|
| Kitchen Dashboard | http://localhost:18040 | Order entry, workflow actions, stock overview |
| **Kitchen Analytics** | **http://localhost:18040/analytics** | Integrated BI view, KPIs, sync status, signed embeds |
| **Metabase BI** | **http://localhost:13004** | Full BI exploration (`operator@arivien.test`, password in `.local/metabase-password`) |
| Twenty CRM | http://localhost:13000 | People & opportunities |
| Chatwoot | http://localhost:13001 | Customer conversations & ratings |
| Invoice Ninja | http://localhost:13002 | Invoices & simulated COD payments |
| InvenTree | http://127.0.0.1:13003 | Ingredients, stock balances & audit log |
| Activepieces | http://localhost:18096 | Event automation workflows |

---

## 3. Screenshots

### Kitchen Dashboard with Analytics Navigation
These screenshots capture different stages of synthetic testing. Counts vary. The current form starts with blank name and phone fields. The older customer summary label refers to pseudonymous data.

![Kitchen Dashboard](screenshots/kitchen-dashboard.png)

### Integrated Analytics View (`/analytics`)
![Integrated Analytics Page](screenshots/analytics-integrated.png)

### Metabase Dashboards (Signed Static Embeds)

#### Executive Overview (10 cards)
![Executive Overview](screenshots/metabase-executive.png)

#### Sales Analytics (6 cards)
![Sales Analytics](screenshots/metabase-sales.png)

#### Customer Analytics (8 cards)
![Customer Analytics](screenshots/metabase-customers.png)

#### Inventory Analytics (9 cards)
![Inventory Analytics](screenshots/metabase-inventory.png)

#### Operational Analytics (9 cards)
![Operational Analytics](screenshots/metabase-operations.png)

---

## 4. Actual Test & Validation Results

The earlier [500 live scenarios](VALIDATION.md) covered the 16-service release. The 500 cases below used simulated APIs. The remaining analytics evidence comes from separate targeted tests on the 19-service demo, except for configuration checks.

**Final release checks.** A clean staged checkout passed configuration regeneration, Compose checks and 500 offline cases. A disposable PostgreSQL 16 instance passed repeated initialization and schema application. All 42 unfiltered SQL queries ran as metabase_ro. Read-only checks on the existing stack found six successful sources, matching reconciliation, HTTP 403 on unauthorized export and five signed dashboard responses with 42 cards. The full application stack was not booted from scratch during this final pass.

**Identity limitation.** Chatwoot and Twenty can retain shared historical contacts. Analytics distinguishes normalized names within a contact and flags shared contacts. Hashed keys remain linkable and display names remain visible. See [customer identity](ANALYTICS.md#customer-identity).

| Test Case | Result | Evidence |
|---|---|---|
| Existing config & isolation check (`qa/verify.py`) | **PASS** | 19 core / 22 mail services, loopback-only ports, local secrets (`0600`), isolated volumes |
| Offline state-machine regression (`qa/offline.py`) | **PASS** | 500/500 scenarios (`Delivered: 345, Cancelled: 100, Unavailable: 40, Rejected: 15`) |
| Initial historical sync (6/6 sources) | **PASS** | Synced 3 starter orders, 10 menu items, 25 inventory items, 30 stock audit movements, 9 CRM opportunities, 12 Activepieces runs in `635.73 ms` (`errors: []`) |
| InvenTree 1.8.0 stock audit integration | **PASS** | Discovered `/api/stock/track/` was removed in 1.8.0; integrated `/api/audit/` (`model_type=stock.stockitem`) and linked deltas to `FOOD-*` order IDs |
| Security: `/internal/export` auth & field exclusions | **PASS** | HTTP `403` without `X-Analytics-Token`; `0` listed fields (`email`, `phone`, `address`, `name`, `token`, `source`, `event`) returned with token |
| Security: `metabase_ro` read-only enforcement | **PASS** | `SELECT` succeeded; `DELETE` and `CREATE TABLE` rejected (`read-only transaction`); `CONNECT` to `metabase_app` denied |
| Security: No public links & JWT tamper rejection | **PASS** | `enable-public-sharing: false`; no `public_uuid` on any dashboard; all 5 signed embeds returned HTTP `200`; tampered JWT rejected with HTTP `400` |
| Metabase card execution (all 42 cards) | **PASS** | **42/42** cards completed cleanly after fixing brace escaping on *Ops · Cancellations by Stage* |
| Metabase dashboard filters | **PASS** | Tested on Executive embed: unfiltered=`3`, `order_status=Delivered`=`1`, `order_status=Cancelled`=`1`, `2026-12-31`=`3`, `2025-01-01..02`=`0` |
| Duplicate sync idempotency | **PASS** | 3 consecutive manual `/sync` runs left all KPIs unchanged; reconciliation `ok`, `issues=0` |
| Live order lifecycle (`FOOD-000000B901`) | **PASS** | Delivered (₹130, Invoice `#0002` paid, Twenty CRM `Delivered`, rating `2/5` triggered `manager_review` note); rice deducted `9500 -> 9300 g` (`-200 g`) |
| Live cancellation after confirm (`FOOD-000000B902`) | **PASS** | Cancelled (₹80, Invoice `#0003` voided, Twenty CRM `Cancelled`), classified as `After confirmation` in analytics |
| Cross-system reconciliation | **PASS** | `orders=5/5`, `invoice_ninja_paid_total=680.0 / analytics_payments_total=680.0`, `stock_mismatches=0`, `issues=0` |
| Metabase downtime resilience | **PASS** | With `metabase` stopped: `/`, `/board`, `/stock`, `/analytics`, `/analytics/status` (`metabase_online: false`) returned HTTP `200`; embed returned clean HTTP `503` |
| Source outage & automatic recovery | **PASS** | With `tw-server` stopped: sync returned `partial` with `twenty_crm` error (`consecutive_failures=1`) while other 5 sources succeeded; after restart: `ok`, `errors=[]`, `consecutive_failures=0` |
| Container restart persistence | **PASS** | After restarting `bi-db`, `analytics-sync`, and `metabase`: `orders=5`, `collected=680.0`, Executive dashboard retained all 10 cards |

---

## 5. Final Snapshot Metrics (31 December 2026)

- **Total Orders:** 5 (3 starter + 2 live validation orders)
- **Completed / Delivered:** 2 (`FOOD-000000A101`, `FOOD-000000B901`)
- **Cancelled:** 2 (`FOOD-000000A103` before confirmation, `FOOD-000000B902` after confirmation)
- **Unavailable (shortage):** 1 (`FOOD-000000A102` — Cola shortage)
- **Total Order Value:** ₹1,855.00
- **Collected Payments (COD Simulated):** ₹680.00 (matches Invoice Ninja 100%)
- **Outstanding Payments:** ₹0.00
- **Average Order Value:** ₹371.00
- **Average Meal Rating:** 3.5 / 5 (ratings: `5/5` and `2/5`, 1 manager review alert recorded)
- **Tracked Ingredients:** 25 (0 low-stock, 0 stock mismatches vs InvenTree)

---

## 6. Resource Consumption (19 Running Containers)

Measured via `docker stats --no-stream` after all validation tests:

| Analytics Service | CPU % | Memory Used / Limit | Utilization |
|---|---:|---:|---:|
| `arivien-foods-metabase-1` | 20.53%* | 1,077 MiB / 1,152 MiB | 93.5% |
| `arivien-foods-bi-db-1` | 0.42% | 106.3 MiB / 384 MiB | 27.7% |
| `arivien-foods-analytics-sync-1` | 0.02% | 26.2 MiB / 160 MiB | 16.4% |

*\*Measured right after sync/query activity; idle Metabase CPU is ~1–2%.*

Host summary: `14 GiB` RAM total (`~1.8 GiB` available with all 19 containers + host apps active). Consider closing unused desktop apps or raising `metabase` `mem_limit` to `1280m` on hosts with >16 GiB RAM.

---

## 7. Known Issues & Limitations

- **Mem headroom:** Metabase OSS uses ~1.0–1.05 GiB RSS under `-Xmx512m`; stable during tests, though close to its `1152m` cap.
- **Unsupported metrics (honestly documented):** Food category sales (`menu.json` has no category field), free-text cancellation reasons, real payment gateway fees, real courier GPS distances, ingredient unit costs/COGS, and customer demographics.
- **Embedding scope:** Metabase OSS (AGPLv3) supports Static Embedding only; Interactive/SSO embedding requires Pro/Enterprise.
- **Same-site hostname for embed:** Open Kitchen Analytics via `http://localhost:18040/analytics` to use the same hostname as Metabase. The ports differ.

---

## 8. Reconciliation Race-Condition Fix & Validation (31 December 2026)

### Root Cause
Previously, `run_sync()` held a lock while `run_reconcile()` ran unlocked and compared live API records against an older PostgreSQL snapshot. Any order created between sync cycles (for example, `FOOD-F398C1BFC6` created at `07:04:00.834 UTC` just 0.54s before reconcile #12 at `07:04:01.373 UTC`) caused a transient false alarm (`order_count_mismatch: sqlite=7 pg=6`). Clicking **Sync now** also did not trigger reconciliation.

### Implementation
- Serialized sync and reconciliation under a single mutex (`run_pipeline`) with live `pipeline_phase` reporting (`idle`, `synchronizing`, `reconciling`).
- Always performs sync *before* reconciliation and compares individual order/invoice/payment/stock records against a linked `sync_run_id` + `snapshot_started_at` watermark (using per-order `last_event_ts` from `orders`).
- Added additive schema columns to `analytics.reconciliation_runs` (`sync_run_id`, `snapshot_started_at`, `snapshot_finished_at`, `pending_count`, `unavailable_sources`, `mismatch_details`) without altering existing data.
- Added bounded single catch-up sync strictly for transient in-flight lag (`pending_verification`); genuine discrepancies (`mismatch`) and outages (`source_unavailable`) are never suppressed or retried away.
- Updated **Sync now** and **Reconcile** to execute coordinated sync + reconciliation and render distinct UI statuses (`Synchronizing…`, `Pending verification`, `Reconcile · Match`, `Mismatch · N issue(s)`, `Source unavailable`) with a transparent reconciliation detail bar.

### Verification Results

| Scenario | Result | Evidence |
|---|---|---|
| Concurrent sync + reconcile serialization | **PASS** | 4 parallel `/sync` & `/reconcile` requests executed cleanly with sequential `sync_run_id`s (`132–135`), zero overlaps, zero false mismatches |
| Duplicate sync idempotency | **PASS** | 3x consecutive `/sync` kept KPIs identical (`orders=7`, `paid=₹1,740.00`) |
| Delayed sync detection (`pending_verification`) | **PASS** | New order `FOOD-000000C101` checked via `skip_sync=1` reported `pending_verification` (`issues=[]`); `Sync now` resolved immediately to `match` (`orders=8/8`) |
| Concurrent order creation & updates | **PASS** | `FOOD-000000C102` created/settled in `678.1 ms`; both test orders cancelled/settled in `1,118.6 ms` while sync & reconcile ran concurrently (`match`, `orders=9/9`, `paid=₹1,740.00`) |
| Genuine mismatch detection | **PASS** | Injected orphan order (`FOOD-000000DEAD`), order total drift (`65.0` vs `142.0`), and rice stock drift (`+500`) were immediately flagged as `mismatch` (`inventory_mismatches=1`); cleanup + sync restored `match` |
| Critical source outage (`source_unavailable`) | **PASS** | With `in-web` stopped: sync reported `partial`, reconcile reported `source_unavailable` (`invoice_ninja`), Kitchen `/board` & `/stock` stayed `200`; after restart: `match`, `issues=0` |
| Non-blocking order operations | **PASS** | With `analytics-sync` stopped: `/health`, `/board`, `/analytics/status` (`online=false`) returned OK; after restart: automatically caught up to `match` (`orders=9/9`, `paid=₹1,740.00`) |

### Remaining Limitations
- Concurrent write bursts exceeding one bounded catch-up cycle remain honestly labeled `Pending verification` until the next cycle settles.
- Live API snapshots across SQLite, Invoice Ninja, and InvenTree are fetched sequentially over HTTP (no distributed 2PC transaction across separate applications); the watermark + `last_event_ts` check safely isolates mid-window changes.
- Only critical reconciliation sources (`orders_service`, `invoice_ninja`, `inventree`) trigger `source_unavailable`; non-critical sources (`twenty_crm`, `chatwoot`, `activepieces`) appear transparently in `non_critical_warnings` and source status chips.

---

## 9. Mentor Demonstration Guide

1. **Show Kitchen Dashboard:** Open http://localhost:18040 — highlight the **Analytics** button in the header and current order count and live stock.
2. **Open Integrated Analytics:** Click **Analytics** (http://localhost:18040/analytics) — point out the KPI ribbon, `Metabase · Online`, `Sync · OK`, `Reconcile · Match`, source status chips, and security notice.
3. **Walk Through Dashboards:** Switch between **Executive Overview**, **Sales Analytics**, **Customer Analytics**, **Inventory Analytics**, and **Operational Analytics**. Demonstrate **Start Date**, **End Date**, and **Order Status** filters.
4. **Show Metabase Full UI:** Click **Open Metabase ↗** (http://localhost:13004), sign in with `operator@arivien.test` and `.local/metabase-password`, open **Arivien Analytics (Read-Only)** database to show read-only access to the `analytics` schema.
5. **Show Live End-to-End Update:** Place a new synthetic order on http://localhost:18040, advance it through `Confirm -> Prepare -> Ready -> Dispatch -> Collect cash -> Deliver`, click **Sync now** (or wait 30 seconds), and refresh **Executive Overview** to watch KPIs, stock movements, and reconciliation update live.
6. **Demonstrate Resilience:** Mention (or live-test) stopping `metabase` — Kitchen Dashboard continues processing orders uninterrupted.
