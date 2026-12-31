"""Automated Metabase OSS setup & dashboard provisioning for Arivien Foods.

Runs idempotently from the host after bi-db, analytics-sync, and metabase are healthy.
- Completes first-run setup using local generated password (.local/metabase-password).
- Connects Metabase to arivien_analytics using read-only role (metabase_ro).
- Creates collection "Arivien Foods Analytics".
- Creates SQL-backed questions and 5 dashboards with date/status filters:
  1. Executive Overview
  2. Sales Analytics
  3. Customer Analytics
  4. Inventory Analytics
  5. Operational Analytics
- Enables Metabase OSS signed static embedding on the 5 dashboards (no public links!).
- Writes dashboard slug -> ID mapping to .local/runtime/metabase-dashboards.json.
"""
import json
import os
import time
from pathlib import Path
import requests

ROOT = Path(__file__).resolve().parents[1]
PRIV = ROOT / ".local"
RUNTIME = PRIV / "runtime"
MB_URL = os.environ.get("METABASE_URL", "http://127.0.0.1:13004").rstrip("/")
ADMIN_EMAIL = "operator@arivien.test"
COLLECTION_NAME = "Arivien Foods Analytics"
DB_DISPLAY_NAME = "Arivien Analytics (Read-Only)"


def read_secret(name: str) -> str:
    return (PRIV / name).read_text().strip()


def wait_for_metabase(timeout_s=240):
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        try:
            r = requests.get(f"{MB_URL}/api/health", timeout=5)
            if r.ok and r.json().get("status") == "ok":
                return
        except Exception:
            pass
        time.sleep(3)
    raise RuntimeError("Metabase did not become healthy in time")


def get_session():
    pw = read_secret("metabase-password")
    props = requests.get(f"{MB_URL}/api/session/properties", timeout=15).json()
    has_user = props.get("has-user-setup", False)
    if not has_user:
        setup_token = props.get("setup-token")
        if not setup_token:
            raise RuntimeError("Metabase reports no users yet, but setup-token is missing")
        payload = {
            "token": setup_token,
            "user": {
                "email": ADMIN_EMAIL,
                "first_name": "Arivien",
                "last_name": "Operator",
                "password": pw,
                "password_confirm": pw,
            },
            "prefs": {
                "site_name": "Arivien Foods Analytics",
                "site_locale": "en",
                "allow_tracking": False,
            },
        }
        r = requests.post(f"{MB_URL}/api/setup", json=payload, timeout=30)
        if not r.ok:
            raise RuntimeError(f"Metabase initial setup failed: HTTP {r.status_code}")
        token = r.json()["id"]
        print("Metabase initial admin setup completed", flush=True)
    else:
        r = requests.post(
            f"{MB_URL}/api/session",
            json={"username": ADMIN_EMAIL, "password": pw},
            timeout=20,
        )
        if not r.ok:
            raise RuntimeError(f"Metabase sign-in failed: HTTP {r.status_code}")
        token = r.json()["id"]
        print("Signed in to existing Metabase instance", flush=True)

    s = requests.Session()
    s.headers.update({"X-Metabase-Session": token, "Content-Type": "application/json"})
    return s


def ensure_embedding_enabled(s: requests.Session):
    emb_key = read_secret("metabase-embedding-key")
    # Ensure static embedding is enabled and secret key matches compose env
    for key, val in [
        ("enable-embedding", True),
        ("enable-embedding-static", True),
        ("enable-public-sharing", False),
    ]:
        r = s.put(f"{MB_URL}/api/setting/{key}", json={"value": val}, timeout=15)
        # Ignore unknown setting names on newer/older minor versions
        if not r.ok and r.status_code not in (400, 404):
            print(f"Warning setting {key}: HTTP {r.status_code}", flush=True)
    # Check secret key status (never print secret)
    r = s.get(f"{MB_URL}/api/setting/embedding-secret-key", timeout=15)
    if r.ok and not r.text.strip():
        s.put(f"{MB_URL}/api/setting/embedding-secret-key", json={"value": emb_key}, timeout=15)


def ensure_database(s: requests.Session) -> int:
    dbs = s.get(f"{MB_URL}/api/database", timeout=20).json()
    data = dbs.get("data", dbs) if isinstance(dbs, dict) else dbs
    for db in data:
        if db.get("name") == DB_DISPLAY_NAME:
            db_id = db["id"]
            s.post(f"{MB_URL}/api/database/{db_id}/sync_schema", timeout=20)
            print(f"Using existing database id={db_id}", flush=True)
            return db_id

    ro_pw = read_secret("analytics-ro-password")
    payload = {
        "engine": "postgres",
        "name": DB_DISPLAY_NAME,
        "details": {
            "host": "bi-db",
            "port": 5432,
            "dbname": "arivien_analytics",
            "user": "metabase_ro",
            "password": ro_pw,
            "ssl": False,
            "schema-filters-type": "inclusion",
            "schema-filters-patterns": "analytics",
        },
        "auto_run_queries": True,
        "is_full_sync": True,
        "schedules": {
            "metadata_sync": {"schedule_type": "hourly", "schedule_minute": 5},
            "cache_field_values": {"schedule_type": "daily", "schedule_hour": 3},
        },
    }
    r = s.post(f"{MB_URL}/api/database", json=payload, timeout=30)
    if not r.ok:
        raise RuntimeError(f"Failed adding analytics DB: HTTP {r.status_code}")
    db_id = r.json()["id"]
    print(f"Added read-only analytics database id={db_id}", flush=True)
    # Wait briefly for schema sync
    for _ in range(15):
        meta = s.get(f"{MB_URL}/api/database/{db_id}/metadata", timeout=20).json()
        if meta.get("tables"):
            print(f"Schema synced: {len(meta['tables'])} tables/views visible to metabase_ro", flush=True)
            break
        time.sleep(2)
    return db_id


def ensure_collection(s: requests.Session) -> int:
    cols = s.get(f"{MB_URL}/api/collection", timeout=20).json()
    for c in cols:
        if c.get("name") == COLLECTION_NAME and not c.get("archived"):
            return c["id"]
    r = s.post(
        f"{MB_URL}/api/collection",
        json={"name": COLLECTION_NAME, "description": "Arivien Foods BI dashboards (synthetic demo data, simulated COD payments)"},
        timeout=20,
    )
    r.raise_for_status()
    return r.json()["id"]


def sql_card_payload(name, db_id, col_id, sql, display="table", viz=None, description=None, template_tags=None):
    payload = {
        "name": name,
        "collection_id": col_id,
        "display": display,
        "visualization_settings": viz or {},
        "dataset_query": {
            "type": "native",
            "database": db_id,
            "native": {
                "query": sql.strip(),
                "template-tags": template_tags or {},
            },
        },
    }
    if description:
        payload["description"] = description
    return payload


def date_status_tags(use_date=True, use_status=True):
    tags = {}
    if use_date:
        tags["start_date"] = {
            "id": "tag-start-date",
            "name": "start_date",
            "display-name": "Start Date",
            "type": "date",
            "required": False,
        }
        tags["end_date"] = {
            "id": "tag-end-date",
            "name": "end_date",
            "display-name": "End Date",
            "type": "date",
            "required": False,
        }
    if use_status:
        tags["order_status"] = {
            "id": "tag-order-status",
            "name": "order_status",
            "display-name": "Order Status",
            "type": "text",
            "required": False,
        }
    return tags


def ensure_card(s: requests.Session, existing_by_name: dict, payload: dict) -> int:
    name = payload["name"]
    if name in existing_by_name:
        cid = existing_by_name[name]
        r = s.put(f"{MB_URL}/api/card/{cid}", json=payload, timeout=20)
        if not r.ok:
            raise RuntimeError(f"Update card '{name}' failed: HTTP {r.status_code}")
        return cid
    r = s.post(f"{MB_URL}/api/card", json=payload, timeout=20)
    if not r.ok:
        raise RuntimeError(f"Create card '{name}' failed: HTTP {r.status_code}")
    cid = r.json()["id"]
    existing_by_name[name] = cid
    return cid


def build_dashboards_spec():
    # SQL fragments supporting optional start_date, end_date, order_status filters
    f_orders = """
      WHERE 1=1
        [[AND order_date >= {{start_date}}]]
        [[AND order_date <= {{end_date}}]]
        [[AND state = {{order_status}}]]
    """
    f_items = """
      WHERE 1=1
        [[AND order_date >= {{start_date}}]]
        [[AND order_date <= {{end_date}}]]
        [[AND order_state = {{order_status}}]]
    """
    f_date_only = """
      WHERE 1=1
        [[AND order_date >= {{start_date}}]]
        [[AND order_date <= {{end_date}}]]
    """

    return [
        {
            "slug": "executive",
            "title": "Executive Overview",
            "name": "Arivien Foods — Executive Overview",
            "description": "High-level KPIs from synchronized Arivien Foods orders and Invoice Ninja records (synthetic demo data, simulated COD).",
            "filters": [
                {"id": "p-start", "name": "Start Date", "slug": "start_date", "type": "date/single"},
                {"id": "p-end", "name": "End Date", "slug": "end_date", "type": "date/single"},
                {"id": "p-status", "name": "Order Status", "slug": "order_status", "type": "string/="},
            ],
            "cards": [
                ("Exec · Total Orders", f"SELECT COUNT(*) AS total_orders FROM analytics.v_orders_overview {f_orders}", "scalar", {}, 0, 0, 4, 3, date_status_tags(True, True)),
                ("Exec · Completed Orders", f"SELECT COUNT(*) FILTER (WHERE is_completed) AS completed_orders FROM analytics.v_orders_overview {f_orders}", "scalar", {}, 4, 0, 4, 3, date_status_tags(True, True)),
                ("Exec · Total Order Value (INR)", f"SELECT COALESCE(SUM(order_total), 0) AS total_order_value FROM analytics.v_orders_overview {f_orders}", "scalar", {"column_settings": {'["name","total_order_value"]': {"number_style": "currency", "currency": "INR"}}}, 8, 0, 5, 3, date_status_tags(True, True)),
                ("Exec · Collected Payments (COD Sim.)", f"SELECT COALESCE(SUM(collected_amount), 0) AS collected_payments FROM analytics.v_orders_overview {f_orders}", "scalar", {"column_settings": {'["name","collected_payments"]': {"number_style": "currency", "currency": "INR"}}}, 13, 0, 5, 3, date_status_tags(True, True)),
                ("Exec · Outstanding Payments (INR)", f"SELECT COALESCE(SUM(outstanding_amount), 0) AS outstanding_payments FROM analytics.v_orders_overview {f_orders}", "scalar", {"column_settings": {'["name","outstanding_payments"]': {"number_style": "currency", "currency": "INR"}}}, 18, 0, 6, 3, date_status_tags(True, True)),
                ("Exec · Average Order Value (INR)", f"SELECT ROUND(COALESCE(AVG(order_total), 0)::NUMERIC, 2) AS avg_order_value FROM analytics.v_orders_overview {f_orders}", "scalar", {"column_settings": {'["name","avg_order_value"]': {"number_style": "currency", "currency": "INR"}}}, 0, 3, 6, 3, date_status_tags(True, True)),
                ("Exec · Cancellation Rate (%)", f"SELECT ROUND(CASE WHEN COUNT(*)=0 THEN 0 ELSE (COUNT(*) FILTER (WHERE is_cancelled)::NUMERIC * 100.0 / COUNT(*)) END, 2) AS cancellation_rate_pct FROM analytics.v_orders_overview {f_orders}", "scalar", {"column_settings": {'["name","cancellation_rate_pct"]': {"suffix": "%"}}}, 6, 3, 6, 3, date_status_tags(True, True)),
                ("Exec · Invoice Reconciliation Check", "SELECT checked_at, status, orders_sqlite_count, orders_analytics_count, invoice_ninja_paid_total, analytics_payments_total, inventory_mismatches, issues_count FROM analytics.reconciliation_runs ORDER BY run_id DESC LIMIT 5", "table", {}, 12, 3, 12, 5, {}),
                ("Exec · Orders by Status", f"SELECT state, COUNT(*) AS orders, COALESCE(SUM(order_total), 0) AS order_value_inr FROM analytics.v_orders_overview {f_orders} GROUP BY state ORDER BY orders DESC", "pie", {}, 0, 6, 12, 6, date_status_tags(True, True)),
                ("Exec · Revenue Breakdown (Collected vs Outstanding)", f"SELECT 'Collected (COD Sim.)' AS metric, COALESCE(SUM(collected_amount), 0) AS amount_inr FROM analytics.v_orders_overview {f_orders} UNION ALL SELECT 'Outstanding', COALESCE(SUM(outstanding_amount), 0) FROM analytics.v_orders_overview {f_orders} UNION ALL SELECT 'Cancelled/Unavailable Value', COALESCE(SUM(order_total) FILTER (WHERE is_cancelled OR is_unavailable), 0) FROM analytics.v_orders_overview {f_orders}", "bar", {"graph.dimensions": ["metric"], "graph.metrics": ["amount_inr"]}, 12, 8, 12, 5, date_status_tags(True, True)),
            ],
        },
        {
            "slug": "sales",
            "title": "Sales Analytics",
            "name": "Arivien Foods — Sales Analytics",
            "description": "Daily, weekly, and monthly sales, best-selling menu items, and peak ordering hours. Note: menu.json has no native food category field.",
            "filters": [
                {"id": "p-start", "name": "Start Date", "slug": "start_date", "type": "date/single"},
                {"id": "p-end", "name": "End Date", "slug": "end_date", "type": "date/single"},
                {"id": "p-status", "name": "Order Status", "slug": "order_status", "type": "string/="},
            ],
            "cards": [
                ("Sales · Daily Orders & Value", f"SELECT order_date, COUNT(*) AS orders, COALESCE(SUM(order_total), 0) AS gross_value_inr, COALESCE(SUM(collected_amount), 0) AS collected_inr FROM analytics.v_orders_overview {f_orders} GROUP BY order_date ORDER BY order_date", "bar", {"graph.dimensions": ["order_date"], "graph.metrics": ["gross_value_inr", "collected_inr"]}, 0, 0, 12, 6, date_status_tags(True, True)),
                ("Sales · Weekly Sales Summary", f"SELECT order_week, COUNT(*) AS orders, COALESCE(SUM(order_total), 0) AS gross_value_inr, COALESCE(SUM(collected_amount), 0) AS collected_inr FROM analytics.v_orders_overview {f_orders} GROUP BY order_week ORDER BY order_week", "line", {"graph.dimensions": ["order_week"], "graph.metrics": ["gross_value_inr", "collected_inr"]}, 12, 0, 12, 6, date_status_tags(True, True)),
                ("Sales · Monthly Sales Trend", f"SELECT order_month, COUNT(*) AS orders, COALESCE(SUM(order_total), 0) AS gross_value_inr, COALESCE(SUM(collected_amount), 0) AS collected_inr FROM analytics.v_orders_overview {f_orders} GROUP BY order_month ORDER BY order_month", "table", {}, 0, 6, 12, 5, date_status_tags(True, True)),
                ("Sales · Best-Selling Food Items", f"SELECT item_name, SUM(units_ordered) AS units_ordered, SUM(delivered_units) AS delivered_units, SUM(gross_revenue) AS gross_revenue_inr, SUM(delivered_revenue) AS delivered_revenue_inr FROM analytics.v_item_sales {f_items} GROUP BY item_name ORDER BY units_ordered DESC, gross_revenue_inr DESC", "row", {"graph.dimensions": ["item_name"], "graph.metrics": ["units_ordered"]}, 12, 6, 12, 6, date_status_tags(True, True)),
                ("Sales · Peak Ordering Hours (UTC)", f"SELECT order_hour, COUNT(*) AS orders, COALESCE(SUM(order_total), 0) AS gross_value_inr FROM analytics.v_orders_overview {f_orders} GROUP BY order_hour ORDER BY order_hour", "bar", {"graph.dimensions": ["order_hour"], "graph.metrics": ["orders"]}, 0, 11, 12, 6, date_status_tags(True, True)),
                ("Sales · Menu Item Details", f"SELECT item_name, SUM(units_ordered) AS units_ordered, SUM(gross_revenue) AS gross_revenue_inr, SUM(delivered_units) AS delivered_units, SUM(delivered_revenue) AS delivered_revenue_inr FROM analytics.v_item_sales {f_items} GROUP BY item_name ORDER BY gross_revenue_inr DESC", "table", {}, 12, 12, 12, 5, date_status_tags(True, True)),
            ],
        },
        {
            "slug": "customers",
            "title": "Customer Analytics",
            "name": "Arivien Foods — Customer Analytics",
            "description": "Demo customer segmentation, order frequency, and meal ratings (no raw emails, phone numbers, or delivery addresses stored).",
            "filters": [
                {"id": "p-start", "name": "Start Date", "slug": "start_date", "type": "date/single"},
                {"id": "p-end", "name": "End Date", "slug": "end_date", "type": "date/single"},
            ],
            "cards": [
                ("Customers · Total Customers", "SELECT COUNT(*) AS total_customers FROM analytics.v_customer_summary", "scalar", {}, 0, 0, 6, 3, {}),
                ("Customers · New Customers", "SELECT COUNT(*) FILTER (WHERE customer_segment = 'New') AS new_customers FROM analytics.v_customer_summary", "scalar", {}, 6, 0, 6, 3, {}),
                ("Customers · Repeat Customers", "SELECT COUNT(*) FILTER (WHERE customer_segment = 'Repeat') AS repeat_customers FROM analytics.v_customer_summary", "scalar", {}, 12, 0, 6, 3, {}),
                ("Customers · Avg Meal Rating", "SELECT ROUND(COALESCE(AVG(score), 0)::NUMERIC, 2) AS avg_rating FROM analytics.customer_ratings", "scalar", {}, 18, 0, 6, 3, {}),
                ("Customers · New vs Repeat Breakdown", "SELECT customer_segment, COUNT(*) AS customers FROM analytics.v_customer_summary GROUP BY customer_segment", "pie", {}, 0, 3, 10, 6, {}),
                ("Customers · Rating Distribution", "SELECT score::TEXT || ' / 5' AS rating, COUNT(*) AS count, COUNT(*) FILTER (WHERE requires_manager_review) AS low_rating_alerts FROM analytics.customer_ratings GROUP BY score ORDER BY score", "bar", {"graph.dimensions": ["rating"], "graph.metrics": ["count"]}, 10, 3, 14, 6, {}),
                ("Customers · Order Frequency Distribution", "SELECT total_orders AS orders_per_customer, COUNT(*) AS customers FROM analytics.v_customer_summary GROUP BY total_orders ORDER BY total_orders", "bar", {"graph.dimensions": ["orders_per_customer"], "graph.metrics": ["customers"]}, 0, 9, 12, 5, {}),
                ("Customers · Customer Summary", "SELECT display_name, customer_segment, total_orders, delivered_orders, cancelled_orders, unavailable_orders, total_spent, avg_rating, shared_contact, is_synthetic FROM analytics.v_customer_summary ORDER BY total_spent DESC, total_orders DESC LIMIT 100", "table", {}, 12, 9, 12, 5, {}),
            ],
        },
        {
            "slug": "inventory",
            "title": "Inventory Analytics",
            "name": "Arivien Foods — Inventory Analytics",
            "description": "Live stock levels, ingredient consumption, low-stock alerts, and shortage trends synchronized from InvenTree.",
            "filters": [
                {"id": "p-start", "name": "Start Date", "slug": "start_date", "type": "date/single"},
                {"id": "p-end", "name": "End Date", "slug": "end_date", "type": "date/single"},
            ],
            "cards": [
                ("Inventory · Tracked Items", "SELECT COUNT(*) AS tracked_items FROM analytics.v_inventory_health", "scalar", {}, 0, 0, 6, 3, {}),
                ("Inventory · Low-Stock Items", "SELECT COUNT(*) FILTER (WHERE is_low_stock) AS low_stock_items FROM analytics.v_inventory_health", "scalar", {}, 6, 0, 6, 3, {}),
                ("Inventory · Out-of-Stock Items", "SELECT COUNT(*) FILTER (WHERE available_quantity <= 0) AS out_of_stock_items FROM analytics.v_inventory_health", "scalar", {}, 12, 0, 6, 3, {}),
                ("Inventory · Stock Movements Logged", "SELECT COUNT(*) AS stock_movements FROM analytics.stock_movements", "scalar", {}, 18, 0, 6, 3, {}),
                ("Inventory · Available Stock by Ingredient", "SELECT ingredient_key, available_quantity, analytics_reorder_threshold FROM analytics.v_inventory_health ORDER BY available_quantity ASC", "row", {"graph.dimensions": ["ingredient_key"], "graph.metrics": ["available_quantity"]}, 0, 3, 12, 7, {}),
                ("Inventory · Ingredient Consumption (Consumed Orders)", "SELECT ingredient_key, total_consumed FROM analytics.v_inventory_health WHERE total_consumed > 0 ORDER BY total_consumed DESC", "bar", {"graph.dimensions": ["ingredient_key"], "graph.metrics": ["total_consumed"]}, 12, 3, 12, 7, {}),
                ("Inventory · Shortage Trends (Unavailable Orders)", f"SELECT order_date, ingredient_key, unavailable_orders, requested_qty FROM analytics.v_shortage_trends {f_date_only} ORDER BY order_date DESC, unavailable_orders DESC", "table", {}, 0, 10, 12, 5, date_status_tags(True, False)),
                ("Inventory · Low-Stock & Supplier Watchlist", "SELECT ingredient_key, unit, quantity_on_hand, reserved_quantity, available_quantity, analytics_reorder_threshold, is_low_stock, supplier_name, supplier_sku FROM analytics.v_inventory_health ORDER BY is_low_stock DESC, available_quantity ASC", "table", {}, 12, 10, 12, 5, {}),
                ("Inventory · Recent Stock Movements (InvenTree)", "SELECT occurred_at, ingredient_key, movement_label, quantity_delta, quantity_after, order_id, notes FROM analytics.stock_movements ORDER BY occurred_at DESC, tracking_id DESC LIMIT 50", "table", {}, 0, 15, 24, 5, {}),
            ],
        },
        {
            "slug": "operations",
            "title": "Operational Analytics",
            "name": "Arivien Foods — Operational Analytics",
            "description": "Order lifecycle states, preparation & delivery durations, cancellations, and Activepieces / order service integration health.",
            "filters": [
                {"id": "p-start", "name": "Start Date", "slug": "start_date", "type": "date/single"},
                {"id": "p-end", "name": "End Date", "slug": "end_date", "type": "date/single"},
                {"id": "p-status", "name": "Order Status", "slug": "order_status", "type": "string/="},
            ],
            "cards": [
                ("Ops · Pending Orders", f"SELECT COUNT(*) FILTER (WHERE is_pending) AS pending_orders FROM analytics.v_orders_overview {f_orders}", "scalar", {}, 0, 0, 6, 3, date_status_tags(True, True)),
                ("Ops · Avg Prep Duration (sec)", f"SELECT ROUND(COALESCE(AVG(prep_duration_sec), 0)::NUMERIC, 1) AS avg_prep_sec FROM analytics.v_orders_overview {f_orders}", "scalar", {}, 6, 0, 6, 3, date_status_tags(True, True)),
                ("Ops · Avg Delivery Duration (sec)", f"SELECT ROUND(COALESCE(AVG(delivery_duration_sec), 0)::NUMERIC, 1) AS avg_delivery_sec FROM analytics.v_orders_overview {f_orders}", "scalar", {}, 12, 0, 6, 3, date_status_tags(True, True)),
                ("Ops · Integration Failures", "SELECT COUNT(*) FILTER (WHERE is_failure) AS failures FROM analytics.integration_events", "scalar", {}, 18, 0, 6, 3, {}),
                ("Ops · Order Status Distribution", f"SELECT state, COUNT(*) AS orders FROM analytics.v_orders_overview {f_orders} GROUP BY state ORDER BY orders DESC", "bar", {"graph.dimensions": ["state"], "graph.metrics": ["orders"]}, 0, 3, 12, 6, date_status_tags(True, True)),
                ("Ops · Cancellations by Stage", f"SELECT COALESCE(cancellation_stage, 'Not recorded') AS stage, COUNT(*) AS orders FROM analytics.v_orders_overview WHERE is_cancelled [[AND order_date >= {{{{start_date}}}}]] [[AND order_date <= {{{{end_date}}}}]] GROUP BY stage", "pie", {}, 12, 3, 12, 6, date_status_tags(True, False)),
                ("Ops · Fulfillment Durations per Order (sec)", f"SELECT order_id, state, prep_duration_sec, delivery_duration_sec, total_fulfillment_sec, driver_name FROM analytics.v_orders_overview {f_orders} ORDER BY created_at DESC LIMIT 50", "table", {}, 0, 9, 12, 6, date_status_tags(True, True)),
                ("Ops · Integration Events & Failures", "SELECT source_system, status, COUNT(*) AS events, ROUND(AVG(duration_ms)::NUMERIC, 1) AS avg_duration_ms FROM analytics.integration_events GROUP BY source_system, status ORDER BY events DESC", "bar", {"graph.dimensions": ["status"], "graph.metrics": ["events"]}, 12, 9, 12, 6, {}),
                ("Ops · Recent Sync Runs", "SELECT run_id, mode, status, started_at, duration_ms, records_upserted, error_summary FROM analytics.sync_runs ORDER BY run_id DESC LIMIT 20", "table", {}, 0, 15, 24, 5, {}),
            ],
        },
    ]


def ensure_dashboard(s: requests.Session, db_id: int, col_id: int, existing_dashboards: dict, existing_cards: dict, spec: dict) -> int:
    name = spec["name"]
    if name in existing_dashboards:
        dash_id = existing_dashboards[name]
    else:
        r = s.post(
            f"{MB_URL}/api/dashboard",
            json={
                "name": name,
                "description": spec["description"],
                "collection_id": col_id,
                "parameters": spec["filters"],
            },
            timeout=20,
        )
        r.raise_for_status()
        dash_id = r.json()["id"]
        existing_dashboards[name] = dash_id

    dashcards = []
    for idx, (cname, sql, display, viz, col, row, size_x, size_y, tags) in enumerate(spec["cards"], start=1):
        card_payload = sql_card_payload(cname, db_id, col_id, sql, display=display, viz=viz, template_tags=tags)
        card_id = ensure_card(s, existing_cards, card_payload)
        param_mappings = []
        for f in spec["filters"]:
            fslug = f["slug"]
            if fslug in tags:
                param_mappings.append({
                    "parameter_id": f["id"],
                    "card_id": card_id,
                    "target": ["variable", ["template-tag", fslug]],
                })
        dashcards.append({
            "id": -idx,
            "card_id": card_id,
            "col": col,
            "row": row,
            "size_x": size_x,
            "size_y": size_y,
            "parameter_mappings": param_mappings,
            "visualization_settings": {},
        })

    # Update dashboard layout, parameters, and enable signed static embedding (no public links!)
    r = s.put(
        f"{MB_URL}/api/dashboard/{dash_id}",
        json={
            "name": name,
            "description": spec["description"],
            "parameters": spec["filters"],
            "dashcards": dashcards,
            "enable_embedding": True,
            "embedding_params": {f["slug"]: "enabled" for f in spec["filters"]},
        },
        timeout=30,
    )
    if not r.ok:
        raise RuntimeError(f"Update dashboard '{name}' failed: HTTP {r.status_code}")
    print(f"Dashboard ready: {name} (id={dash_id}, cards={len(dashcards)})", flush=True)
    return dash_id


def main():
    wait_for_metabase()
    s = get_session()
    ensure_embedding_enabled(s)
    db_id = ensure_database(s)
    col_id = ensure_collection(s)

    # Index existing cards & dashboards in our collection
    existing_cards = {}
    items = s.get(f"{MB_URL}/api/collection/{col_id}/items", timeout=20).json()
    for it in items.get("data", items if isinstance(items, list) else []):
        if it.get("model") == "card":
            existing_cards[it["name"]] = it["id"]
    existing_dashboards = {}
    for it in items.get("data", items if isinstance(items, list) else []):
        if it.get("model") == "dashboard":
            existing_dashboards[it["name"]] = it["id"]

    # Reuse the previous card ID when upgrading an existing installation.
    legacy = existing_cards.get("Customers · Anonymized Customer Summary")
    if legacy:
        existing_cards.setdefault("Customers · Customer Summary", legacy)
    mapping = {}
    for spec in build_dashboards_spec():
        dash_id = ensure_dashboard(s, db_id, col_id, existing_dashboards, existing_cards, spec)
        mapping[spec["slug"]] = {
            "id": dash_id,
            "title": spec["title"],
            "name": spec["name"],
            "embeddable": True,
        }

    out_path = RUNTIME / "metabase-dashboards.json"
    out_path.write_text(json.dumps(mapping, indent=2))
    os.chmod(out_path, 0o600)
    print(f"Wrote dashboard mapping to {out_path}", flush=True)


if __name__ == "__main__":
    main()
