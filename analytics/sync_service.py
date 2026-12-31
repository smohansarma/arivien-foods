"""Arivien Foods Analytics Sync & Reconciliation Service.

Synchronizes operational data (orders, invoices, payments, inventory,
stock movements, CRM opportunities, Chatwoot transition timestamps, and
Activepieces workflow runs) into a separate PostgreSQL analytics warehouse.

Design principles:
- Strictly read-only against all operational systems.
- Never stores raw customer emails, full phone numbers, or street addresses.
- Idempotent upserts keyed by deterministic natural/composite IDs.
- Partial failures are isolated per source and logged for recovery.
"""
import hashlib
import json
import os
import re
import signal
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

import psycopg
from psycopg.types.json import Jsonb

KEYS_DIR = Path(os.environ.get("ARIVIEN_KEYS", "/keys"))
TWENTY_KEY_FILE = Path(os.environ.get("ARIVIEN_TWENTY", "/twenty"))
SECRETS_DIR = Path(os.environ.get("ANALYTICS_SECRETS_DIR", "/secrets"))
SCHEMA_FILE = Path(__file__).with_name("schema.sql")

DB_HOST = os.environ.get("ANALYTICS_DB_HOST", "bi-db")
DB_PORT = int(os.environ.get("ANALYTICS_DB_PORT", "5432"))
DB_NAME = os.environ.get("ANALYTICS_DB_NAME", "arivien_analytics")
DB_USER = os.environ.get("ANALYTICS_DB_USER", "analytics_etl")
ORDERS_URL = os.environ.get("ORDERS_URL", "http://orders:8040")
SYNC_INTERVAL = int(os.environ.get("SYNC_INTERVAL_SECONDS", "30"))
RECONCILE_INTERVAL = int(os.environ.get("RECONCILE_INTERVAL_SECONDS", "300"))
HTTP_PORT = int(os.environ.get("SYNC_HTTP_PORT", "8050"))

INV_BASE = "http://in-web/api/v1/"
STOCK_BASE = "http://proxy/api/"
TW_URL = "http://tw-server:3000/graphql"
AP_BASE = "http://activepieces/api/v1/"
CW_HOST = "http://cw-rails:3000"

INVOICE_STATUS_MAP = {
    "1": "Draft",
    "2": "Sent",
    "3": "Partial",
    "4": "Paid",
    "5": "Cancelled",
    "6": "Reversed",
}

ORDER_REF_RE = re.compile(r"FOOD-[0-9A-F]{10}")
RATING_RE = re.compile(r"Meal rating:\s*([1-5])/5")
TERMINAL_STATES = {"Delivered", "Cancelled", "Unavailable"}

STATE_MSG_RULES = [
    ("Request received.", "Review"),
    ("Order confirmed.", "Confirmed"),
    ("The kitchen is preparing", "Preparing"),
    ("Packed and ready", "Ready"),
    ("Your order is out for delivery", "Dispatched"),
    ("Payment recorded.", "Paid"),
    ("Delivered. How was your meal?", "Delivered"),
    ("Order cancelled.", "Cancelled"),
    ("Unavailable ingredients:", "Unavailable"),
]


def read_secret(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def get_db_conn():
    pw = read_secret(SECRETS_DIR / "analytics_etl_password")
    if not pw:
        pw = os.environ.get("ANALYTICS_DB_PASSWORD", "")
    return psycopg.connect(
        host=DB_HOST,
        port=DB_PORT,
        dbname=DB_NAME,
        user=DB_USER,
        password=pw,
        autocommit=False,
        connect_timeout=10,
    )


def load_chat_config():
    raw = read_secret(KEYS_DIR / "chat.json")
    if not raw:
        return None
    acct, inbox, ident, cwkey = json.loads(raw)
    return {"acct": acct, "inbox": inbox, "ident": ident, "cwkey": cwkey}


def http_json(url: str, headers=None, body=None, method=None, timeout=12, retries=1):
    hdrs = {"Accept": "application/json"}
    if body is not None:
        hdrs["Content-Type"] = "application/json"
    if headers:
        hdrs.update(headers)
    data = None if body is None else json.dumps(body).encode()
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = Request(url, data=data, headers=hdrs, method=method)
            with urlopen(req, timeout=timeout) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except HTTPError as e:
            last_err = f"{urlsplit(url).hostname} HTTP {e.code}"
            if e.code < 500 and e.code != 429:
                raise RuntimeError(last_err) from None
        except Exception as e:
            last_err = f"{urlsplit(url).hostname} unavailable ({type(e).__name__})"
        if attempt < retries:
            time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(last_err or "HTTP request failed")


def parse_ts(val):
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        try:
            if val <= 0:
                return None
            return datetime.fromtimestamp(float(val), tz=timezone.utc)
        except Exception:
            return None
    s = str(val).strip()
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def parse_date(val):
    if not val:
        return None
    s = str(val).strip()
    try:
        return datetime.fromisoformat(s[:10]).date()
    except Exception:
        return None


class ActivepiecesClient:
    def __init__(self):
        self._token = ""
        self._project = ""

    def _load_cached(self):
        if not self._project:
            self._project = read_secret(SECRETS_DIR / "ap_project")
        if not self._token:
            self._token = read_secret(SECRETS_DIR / "ap_token")

    def _signin(self):
        pw = read_secret(SECRETS_DIR / "ap_password")
        if not pw:
            return False
        try:
            r = http_json(
                AP_BASE + "authentication/sign-in",
                body={"email": "operator@arivien.test", "password": pw},
                timeout=20,
                retries=1,
            )
            self._token = r.get("token", "")
            self._project = r.get("projectId", self._project)
            return bool(self._token and self._project)
        except Exception:
            return False

    def get(self, path: str):
        self._load_cached()
        if not self._token or not self._project:
            if not self._signin():
                raise RuntimeError("Activepieces credentials unavailable")
        try:
            return http_json(
                AP_BASE + path,
                headers={"Authorization": "Bearer " + self._token},
                timeout=25,
                retries=1,
            )
        except RuntimeError as e:
            if "HTTP 401" in str(e) and self._signin():
                return http_json(
                    AP_BASE + path,
                    headers={"Authorization": "Bearer " + self._token},
                    timeout=25,
                    retries=1,
                )
            raise

    @property
    def project_id(self):
        self._load_cached()
        if not self._project:
            self._signin()
        return self._project


class SyncEngine:
    def __init__(self):
        self.lock = threading.Lock()
        self.phase_lock = threading.Lock()
        self.phase = "idle"
        self.phase_started_at = None
        self.ap = ActivepiecesClient()
        self.stop_event = threading.Event()
        self.schema_ready = False
        self.last_reconcile_ts = 0.0
        self.cached_status = {
            "online": True,
            "last_sync": None,
            "last_reconcile": None,
        }

    def _set_phase(self, phase: str):
        with self.phase_lock:
            self.phase = phase
            self.phase_started_at = datetime.now(timezone.utc).isoformat() if phase != "idle" else None

    def _get_phase(self):
        with self.phase_lock:
            return self.phase, self.phase_started_at

    def ensure_schema(self):
        if self.schema_ready:
            return
        sql = SCHEMA_FILE.read_text()
        with get_db_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql)
            conn.commit()
        self.schema_ready = True
        print("Analytics schema verified", flush=True)

    def _update_source_state(self, conn, source: str, ok: bool, count: int, watermark=None, error=None, started_at=None):
        now = datetime.now(timezone.utc)
        with conn.cursor() as cur:
            if ok:
                cur.execute(
                    """
                    INSERT INTO analytics.sync_state
                      (source_name, last_started_at, last_success_at, last_status, last_watermark, records_synced, consecutive_failures, last_error, updated_at)
                    VALUES (%s, %s, %s, 'ok', %s, %s, 0, NULL, %s)
                    ON CONFLICT (source_name) DO UPDATE SET
                      last_started_at = EXCLUDED.last_started_at,
                      last_success_at = EXCLUDED.last_success_at,
                      last_status = 'ok',
                      last_watermark = COALESCE(EXCLUDED.last_watermark, analytics.sync_state.last_watermark),
                      records_synced = EXCLUDED.records_synced,
                      consecutive_failures = 0,
                      last_error = NULL,
                      updated_at = EXCLUDED.updated_at
                    """,
                    (source, started_at or now, now, str(watermark) if watermark is not None else None, count, now),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO analytics.sync_state
                      (source_name, last_started_at, last_status, records_synced, consecutive_failures, last_error, updated_at)
                    VALUES (%s, %s, 'error', 0, 1, %s, %s)
                    ON CONFLICT (source_name) DO UPDATE SET
                      last_started_at = EXCLUDED.last_started_at,
                      last_status = 'error',
                      consecutive_failures = analytics.sync_state.consecutive_failures + 1,
                      last_error = EXCLUDED.last_error,
                      updated_at = EXCLUDED.updated_at
                    """,
                    (source, started_at or now, (error or "unknown error")[:400], now),
                )

    def _get_watermark(self, conn, source: str):
        with conn.cursor() as cur:
            cur.execute("SELECT last_watermark FROM analytics.sync_state WHERE source_name = %s", (source,))
            row = cur.fetchone()
            return row[0] if row else None

    def _sync_orders(self, conn):
        token = read_secret(SECRETS_DIR / "analytics_export_token")
        wm = self._get_watermark(conn, "orders_service")
        since_event_id = int(wm) if (wm and wm.isdigit()) else 0
        url = f"{ORDERS_URL}/internal/export?since_event_id={since_event_id}"
        payload = http_json(url, headers={"X-Analytics-Token": token}, timeout=30)
        menu = payload.get("menu", {})
        orders = payload.get("orders", [])
        events = payload.get("events", [])
        now = datetime.now(timezone.utc)
        upserts = 0

        with conn.cursor() as cur:
            for item_name, spec in menu.items():
                cur.execute(
                    """
                    INSERT INTO analytics.menu_items (item_name, unit_price, category, recipe_json, synced_at)
                    VALUES (%s, %s, NULL, %s, %s)
                    ON CONFLICT (item_name) DO UPDATE SET
                      unit_price = EXCLUDED.unit_price,
                      recipe_json = EXCLUDED.recipe_json,
                      synced_at = EXCLUDED.synced_at
                    """,
                    (item_name, spec.get("price", 0), Jsonb(spec.get("recipe", {})), now),
                )
                upserts += 1

            # Sort chronologically (oldest -> newest) so the latest order preserves the intended display_name
            # and invoice_client_id rather than being overwritten by older rows returned by ORDER BY rowid DESC.
            ordered_orders = sorted(orders, key=lambda x: float(x.get("created") or 0))
            seen_customers = {}
            for o in ordered_orders:
                ck = o["customer_key"]
                seen_customers[ck] = {
                    "contact_key": o.get("contact_key"),
                    "display_name": o.get("display_name") or "Demo customer",
                    "phone_last4": o.get("phone_last4"),
                    "twenty_person_id": o.get("person"),
                    "invoice_client_id": o.get("client"),
                    "is_synthetic": bool(o.get("is_synthetic", True)),
                }
            for ck, c in seen_customers.items():
                cur.execute(
                    """
                    INSERT INTO analytics.customers
                      (customer_key, contact_key, display_name, phone_last4, twenty_person_id, invoice_client_id, is_synthetic, synced_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (customer_key) DO UPDATE SET
                      contact_key = COALESCE(EXCLUDED.contact_key, analytics.customers.contact_key),
                      display_name = EXCLUDED.display_name,
                      phone_last4 = COALESCE(EXCLUDED.phone_last4, analytics.customers.phone_last4),
                      twenty_person_id = COALESCE(EXCLUDED.twenty_person_id, analytics.customers.twenty_person_id),
                      invoice_client_id = COALESCE(EXCLUDED.invoice_client_id, analytics.customers.invoice_client_id),
                      is_synthetic = EXCLUDED.is_synthetic,
                      synced_at = EXCLUDED.synced_at
                    """,
                    (ck, c["contact_key"], c["display_name"], c["phone_last4"], c["twenty_person_id"], c["invoice_client_id"], c["is_synthetic"], now),
                )

            for o in orders:
                oid = o["id"]
                state = o.get("state") or "New"
                cart = o.get("cart") or {}
                needs = o.get("needs") or {}
                total = float(o.get("total") or 0)
                delivery_fee = 30.0 if total >= 30 else 0.0
                subtotal = max(0.0, total - delivery_fee)
                item_count = sum(int(v) for v in cart.values())
                is_completed = state == "Delivered"
                is_cancelled = state == "Cancelled"
                is_unavailable = state == "Unavailable"
                is_pending = state not in TERMINAL_STATES
                cancel_stage = None
                if is_cancelled:
                    cancel_stage = "After confirmation" if (o.get("invoice") or o.get("void")) else "Before confirmation"
                created_dt = parse_ts(o.get("created")) or now
                queued_dt = parse_ts(o.get("queued"))
                rating = o.get("rating")
                if rating is not None:
                    rating = int(rating)

                cur.execute(
                    """
                    INSERT INTO analytics.orders (
                      order_id, customer_key, state, is_completed, is_cancelled,
                      cancellation_stage, cancellation_reason, is_unavailable, is_pending,
                      order_total, subtotal, delivery_fee, item_count, held_stock, consumed_stock,
                      driver_name, rating, invoice_id, invoice_number, invoice_amount, invoice_voided,
                      payment_id, payment_mode, twenty_person_id, twenty_opportunity_id, crm_sync_state,
                      chatwoot_conversation_id, last_error, last_action, is_synthetic,
                      created_at, order_date, order_hour, queued_at, synced_at
                    ) VALUES (
                      %s,%s,%s,%s,%s,%s,NULL,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                      'Cash on Delivery (Simulated)',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s
                    )
                    ON CONFLICT (order_id) DO UPDATE SET
                      customer_key = EXCLUDED.customer_key,
                      state = EXCLUDED.state,
                      is_completed = EXCLUDED.is_completed,
                      is_cancelled = EXCLUDED.is_cancelled,
                      cancellation_stage = EXCLUDED.cancellation_stage,
                      is_unavailable = EXCLUDED.is_unavailable,
                      is_pending = EXCLUDED.is_pending,
                      order_total = EXCLUDED.order_total,
                      subtotal = EXCLUDED.subtotal,
                      delivery_fee = EXCLUDED.delivery_fee,
                      item_count = EXCLUDED.item_count,
                      held_stock = EXCLUDED.held_stock,
                      consumed_stock = EXCLUDED.consumed_stock,
                      driver_name = COALESCE(EXCLUDED.driver_name, analytics.orders.driver_name),
                      rating = COALESCE(EXCLUDED.rating, analytics.orders.rating),
                      invoice_id = COALESCE(EXCLUDED.invoice_id, analytics.orders.invoice_id),
                      invoice_number = COALESCE(EXCLUDED.invoice_number, analytics.orders.invoice_number),
                      invoice_amount = COALESCE(EXCLUDED.invoice_amount, analytics.orders.invoice_amount),
                      invoice_voided = EXCLUDED.invoice_voided,
                      payment_id = COALESCE(EXCLUDED.payment_id, analytics.orders.payment_id),
                      twenty_person_id = COALESCE(EXCLUDED.twenty_person_id, analytics.orders.twenty_person_id),
                      twenty_opportunity_id = COALESCE(EXCLUDED.twenty_opportunity_id, analytics.orders.twenty_opportunity_id),
                      crm_sync_state = EXCLUDED.crm_sync_state,
                      chatwoot_conversation_id = COALESCE(EXCLUDED.chatwoot_conversation_id, analytics.orders.chatwoot_conversation_id),
                      last_error = EXCLUDED.last_error,
                      last_action = EXCLUDED.last_action,
                      is_synthetic = EXCLUDED.is_synthetic,
                      queued_at = COALESCE(EXCLUDED.queued_at, analytics.orders.queued_at),
                      synced_at = EXCLUDED.synced_at
                    """,
                    (
                        oid, o["customer_key"], state, is_completed, is_cancelled,
                        cancel_stage, is_unavailable, is_pending,
                        total, subtotal, delivery_fee, item_count,
                        bool(o.get("held")), bool(o.get("consumed")),
                        o.get("driver"), rating,
                        str(o["invoice"]) if o.get("invoice") else None,
                        str(o["number"]) if o.get("number") else None,
                        float(o["amount"]) if o.get("amount") is not None else None,
                        bool(o.get("void")),
                        str(o["payment"]) if o.get("payment") else None,
                        o.get("person"), o.get("opportunity"), o.get("crm"),
                        o.get("conversation"), (o.get("error") or None), (o.get("last") or None),
                        bool(o.get("is_synthetic", True)),
                        created_dt, created_dt.date(), created_dt.hour, queued_dt, now,
                    ),
                )
                upserts += 1

                # Order created baseline history record (idempotent)
                cur.execute(
                    """
                    INSERT INTO analytics.order_status_history
                      (event_key, order_id, source_system, event_type, to_state, detail, occurred_at, synced_at)
                    VALUES (%s, %s, 'orders_sqlite', 'created', 'New', 'Order created in kitchen service', %s, %s)
                    ON CONFLICT (event_key) DO NOTHING
                    """,
                    (f"created:{oid}", oid, created_dt, now),
                )

                for item_name, qty in cart.items():
                    unit_price = float(menu.get(item_name, {}).get("price", 0))
                    qty_i = int(qty)
                    cur.execute(
                        """
                        INSERT INTO analytics.order_items
                          (order_id, item_name, quantity, unit_price, line_total, category, order_date, order_state)
                        VALUES (%s, %s, %s, %s, %s, NULL, %s, %s)
                        ON CONFLICT (order_id, item_name) DO UPDATE SET
                          quantity = EXCLUDED.quantity,
                          unit_price = EXCLUDED.unit_price,
                          line_total = EXCLUDED.line_total,
                          order_state = EXCLUDED.order_state
                        """,
                        (oid, item_name, qty_i, unit_price, unit_price * qty_i, created_dt.date(), state),
                    )

                for ing_key, qty in needs.items():
                    cur.execute(
                        """
                        INSERT INTO analytics.order_ingredient_needs
                          (order_id, ingredient_key, quantity, consumed, held, order_date)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (order_id, ingredient_key) DO UPDATE SET
                          quantity = EXCLUDED.quantity,
                          consumed = EXCLUDED.consumed,
                          held = EXCLUDED.held
                        """,
                        (oid, ing_key, float(qty), bool(o.get("consumed")), bool(o.get("held")), created_dt.date()),
                    )

                if rating is not None:
                    cur.execute(
                        """
                        INSERT INTO analytics.customer_ratings
                          (order_id, customer_key, score, requires_manager_review, is_synthetic, synced_at)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (order_id) DO UPDATE SET
                          customer_key = EXCLUDED.customer_key,
                          score = EXCLUDED.score,
                          requires_manager_review = EXCLUDED.requires_manager_review,
                          is_synthetic = EXCLUDED.is_synthetic,
                          synced_at = EXCLUDED.synced_at
                        """,
                        (oid, o["customer_key"], rating, rating <= 2, bool(o.get("is_synthetic", True)), now),
                    )

                if o.get("error"):
                    err_hash = hashlib.sha256(f"{oid}:{o.get('last','')}:{o.get('error','')}".encode()).hexdigest()[:12]
                    cur.execute(
                        """
                        INSERT INTO analytics.integration_events
                          (event_key, source_system, order_id, status, is_failure, detail, started_at, synced_at)
                        VALUES (%s, 'orders_service', %s, 'ERROR', TRUE, %s, %s, %s)
                        ON CONFLICT (event_key) DO NOTHING
                        """,
                        (f"order_err:{oid}:{err_hash}", oid, str(o["error"])[:240], queued_dt or created_dt, now),
                    )

            max_ev_id = since_event_id
            for ev in events:
                ev_id = int(ev["id"])
                if ev_id > max_ev_id:
                    max_ev_id = ev_id
                ev_ts = parse_ts(ev.get("ts")) or now
                cur.execute(
                    """
                    INSERT INTO analytics.order_status_history
                      (event_key, order_id, source_system, event_type, from_state, to_state, action, detail, occurred_at, synced_at)
                    VALUES (%s, %s, 'orders_sqlite', %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (event_key) DO NOTHING
                    """,
                    (
                        f"sqlite_ev:{ev_id}",
                        ev["order_id"],
                        ev.get("event_type") or "event",
                        ev.get("from_state"),
                        ev.get("to_state"),
                        ev.get("action"),
                        ev.get("detail"),
                        ev_ts,
                        now,
                    ),
                )
                if ev.get("event_type") in ("error", "retry"):
                    status = "FAILED" if ev.get("event_type") == "error" else "RECOVERED"
                    cur.execute(
                        """
                        INSERT INTO analytics.integration_events
                          (event_key, source_system, order_id, status, is_failure, detail, started_at, synced_at)
                        VALUES (%s, 'orders_service', %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (event_key) DO NOTHING
                        """,
                        (
                            f"sqlite_int:{ev_id}",
                            ev["order_id"],
                            status,
                            status == "FAILED",
                            ev.get("detail"),
                            ev_ts,
                            now,
                        ),
                    )
                upserts += 1

        return upserts, str(max_ev_id), menu, orders

    def _sync_invoices_and_payments(self, conn):
        token = read_secret(KEYS_DIR / "invoice")
        if not token:
            raise RuntimeError("Invoice Ninja token unavailable")
        headers = {"X-API-TOKEN": token, "X-Requested-With": "XMLHttpRequest", "Host": "localhost:13002"}

        def fetch_all(ep):
            out = []
            page = 1
            while page <= 50:
                r = http_json(f"{INV_BASE}{ep}?per_page=100&page={page}", headers=headers, timeout=25)
                data = r.get("data", [])
                out.extend(data)
                total_pages = r.get("meta", {}).get("pagination", {}).get("total_pages", 1)
                if page >= total_pages or not data:
                    break
                page += 1
            return out

        invoices = fetch_all("invoices")
        payments = fetch_all("payments")
        now = datetime.now(timezone.utc)
        upserts = 0

        with conn.cursor() as cur:
            for iv in invoices:
                sid = str(iv.get("status_id") or "")
                label = INVOICE_STATUS_MAP.get(sid, f"Status {sid}")
                po = iv.get("po_number") or None
                order_id = po if (po and ORDER_REF_RE.fullmatch(po)) else None
                notes = (iv.get("public_notes") or "").lower()
                is_syn = "demo" in notes or order_id is not None
                cur.execute(
                    """
                    INSERT INTO analytics.invoices
                      (invoice_id, invoice_number, order_id, client_id, status_id, status_label,
                       amount, paid_to_date, balance, is_deleted, is_synthetic,
                       invoice_date, created_at, updated_at, synced_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (invoice_id) DO UPDATE SET
                      invoice_number = EXCLUDED.invoice_number,
                      order_id = EXCLUDED.order_id,
                      status_id = EXCLUDED.status_id,
                      status_label = EXCLUDED.status_label,
                      amount = EXCLUDED.amount,
                      paid_to_date = EXCLUDED.paid_to_date,
                      balance = EXCLUDED.balance,
                      is_deleted = EXCLUDED.is_deleted,
                      invoice_date = EXCLUDED.invoice_date,
                      updated_at = EXCLUDED.updated_at,
                      synced_at = EXCLUDED.synced_at
                    """,
                    (
                        str(iv["id"]),
                        iv.get("number"),
                        order_id,
                        str(iv.get("client_id") or ""),
                        sid,
                        label,
                        float(iv.get("amount") or 0),
                        float(iv.get("paid_to_date") or 0),
                        float(iv.get("balance") or 0),
                        bool(iv.get("is_deleted")),
                        is_syn,
                        parse_date(iv.get("date")),
                        parse_ts(iv.get("created_at")),
                        parse_ts(iv.get("updated_at")),
                        now,
                    ),
                )
                upserts += 1

            for p in payments:
                ref = p.get("transaction_reference") or None
                order_id = ref if (ref and ORDER_REF_RE.fullmatch(ref)) else None
                linked = p.get("invoices") or []
                inv_id = str(linked[0].get("invoice_id")) if linked else None
                cur.execute(
                    """
                    INSERT INTO analytics.payments
                      (payment_id, payment_number, order_id, client_id, invoice_id, amount,
                       status_id, payment_mode, is_deleted, is_synthetic,
                       payment_date, created_at, updated_at, synced_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,'Cash on Delivery (Simulated)',%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (payment_id) DO UPDATE SET
                      payment_number = EXCLUDED.payment_number,
                      order_id = EXCLUDED.order_id,
                      invoice_id = EXCLUDED.invoice_id,
                      amount = EXCLUDED.amount,
                      status_id = EXCLUDED.status_id,
                      is_deleted = EXCLUDED.is_deleted,
                      payment_date = EXCLUDED.payment_date,
                      updated_at = EXCLUDED.updated_at,
                      synced_at = EXCLUDED.synced_at
                    """,
                    (
                        str(p["id"]),
                        p.get("number"),
                        order_id,
                        str(p.get("client_id") or ""),
                        inv_id,
                        float(p.get("amount") or 0),
                        str(p.get("status_id") or ""),
                        bool(p.get("is_deleted")),
                        True,
                        parse_date(p.get("date")),
                        parse_ts(p.get("created_at")),
                        parse_ts(p.get("updated_at")),
                        now,
                    ),
                )
                upserts += 1

        return upserts, now.isoformat()

    def _sync_inventory(self, conn, menu: dict):
        token = read_secret(KEYS_DIR / "inventory")
        items_raw = read_secret(KEYS_DIR / "items.json")
        if not token or not items_raw:
            raise RuntimeError("InvenTree credentials unavailable")
        item_map = json.loads(items_raw)  # key -> [part_id, stock_item_id]
        stock_to_key = {int(pair[1]): k for k, pair in item_map.items()}
        headers = {"Authorization": "Token " + token, "Host": "127.0.0.1:13003"}

        stock_rows = http_json(f"{STOCK_BASE}stock/?limit=200", headers=headers, timeout=25).get("results", [])
        stock_by_pk = {int(r["pk"]): r for r in stock_rows}

        parts_by_pk = {}
        try:
            for p in http_json(f"{STOCK_BASE}part/?limit=200", headers=headers, timeout=25).get("results", []):
                parts_by_pk[int(p["pk"])] = p
        except Exception:
            pass

        suppliers_by_part = {}
        try:
            for sp in http_json(f"{STOCK_BASE}company/part/?limit=200", headers=headers, timeout=25).get("results", []):
                pid = sp.get("part")
                if pid:
                    suppliers_by_part[int(pid)] = (
                        (sp.get("supplier_detail") or {}).get("name"),
                        sp.get("SKU"),
                    )
        except Exception:
            pass

        # Compute analytics-derived threshold (2x max single-dish need) matching app.py alert rule
        max_need = {}
        for spec in menu.values():
            for ing, qty in (spec.get("recipe") or {}).items():
                max_need[ing] = max(max_need.get(ing, 0), float(qty))

        # Active local reservations from orders table
        reserved = {}
        with conn.cursor() as cur:
            cur.execute(
                "SELECT ingredient_key, SUM(quantity) FROM analytics.order_ingredient_needs WHERE held = TRUE GROUP BY ingredient_key"
            )
            for k, q in cur.fetchall():
                reserved[k] = float(q or 0)

        now = datetime.now(timezone.utc)
        snap_hour = now.replace(minute=0, second=0, microsecond=0)
        upserts = 0

        with conn.cursor() as cur:
            for key, pair in item_map.items():
                part_id, stock_id = int(pair[0]), int(pair[1])
                s = stock_by_pk.get(stock_id, {})
                p = parts_by_pk.get(part_id, {})
                on_hand = float(s.get("quantity") or 0)
                in_stock = bool(s.get("in_stock")) and s.get("status") == 10 and not s.get("expired")
                res_qty = reserved.get(key, 0.0)
                avail_qty = on_hand - res_qty if in_stock else 0.0
                inv_min = float(p.get("minimum_stock") or 0)
                analytics_thr = max(inv_min, 2.0 * max_need.get(key, 0.0))
                is_low = avail_qty < analytics_thr
                sup_name, sup_sku = suppliers_by_part.get(part_id, (None, None))

                cur.execute(
                    """
                    INSERT INTO analytics.inventory_items (
                      ingredient_key, part_id, stock_item_id, part_name, unit,
                      quantity_on_hand, reserved_quantity, available_quantity,
                      inventree_minimum_stock, analytics_reorder_threshold,
                      is_low_stock, in_stock, status_code, supplier_name, supplier_sku, synced_at
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (ingredient_key) DO UPDATE SET
                      part_name = EXCLUDED.part_name,
                      unit = EXCLUDED.unit,
                      quantity_on_hand = EXCLUDED.quantity_on_hand,
                      reserved_quantity = EXCLUDED.reserved_quantity,
                      available_quantity = EXCLUDED.available_quantity,
                      inventree_minimum_stock = EXCLUDED.inventree_minimum_stock,
                      analytics_reorder_threshold = EXCLUDED.analytics_reorder_threshold,
                      is_low_stock = EXCLUDED.is_low_stock,
                      in_stock = EXCLUDED.in_stock,
                      status_code = EXCLUDED.status_code,
                      supplier_name = COALESCE(EXCLUDED.supplier_name, analytics.inventory_items.supplier_name),
                      supplier_sku = COALESCE(EXCLUDED.supplier_sku, analytics.inventory_items.supplier_sku),
                      synced_at = EXCLUDED.synced_at
                    """,
                    (
                        key, part_id, stock_id,
                        p.get("name") or f"Food demo {key}",
                        p.get("units") or ("pcs" if key in ("lemon", "cola", "cup", "box") else ("ml" if key in ("oil", "water", "milk") else "g")),
                        on_hand, res_qty, avail_qty, inv_min, analytics_thr,
                        is_low, in_stock, s.get("status"), sup_name, sup_sku, now,
                    ),
                )
                cur.execute(
                    """
                    INSERT INTO analytics.inventory_snapshots
                      (snapshot_hour, snapshot_date, ingredient_key, quantity_on_hand, reserved_quantity, available_quantity, is_low_stock)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (snapshot_hour, ingredient_key) DO UPDATE SET
                      quantity_on_hand = EXCLUDED.quantity_on_hand,
                      reserved_quantity = EXCLUDED.reserved_quantity,
                      available_quantity = EXCLUDED.available_quantity,
                      is_low_stock = EXCLUDED.is_low_stock
                    """,
                    (snap_hour, snap_hour.date(), key, on_hand, res_qty, avail_qty, is_low),
                )
                upserts += 1

            # Sync stock movements from InvenTree 1.8+ unified audit log (/api/audit/)
            obj_name_re = re.compile(r"Food demo\s+([a-z0-9_-]+)\s*@", re.I)
            offset = 0
            limit = 200
            while offset < 4000:
                resp = http_json(f"{STOCK_BASE}audit/?limit={limit}&offset={offset}", headers=headers, timeout=25)
                rows = resp.get("results", resp if isinstance(resp, list) else [])
                if not rows:
                    break
                for tr in rows:
                    if tr.get("model_type") != "stock.stockitem":
                        continue
                    changes = tr.get("changes") or {}
                    qty_change = changes.get("quantity")
                    if not isinstance(qty_change, list) or len(qty_change) != 2:
                        continue
                    obj_repr = tr.get("object_repr") or ""
                    km = obj_name_re.search(obj_repr)
                    ing_key = km.group(1).lower() if km else None
                    if not ing_key or ing_key not in item_map:
                        continue
                    tid = int(tr["pk"])
                    part_id, item_id = int(item_map[ing_key][0]), int(item_map[ing_key][1])
                    old_q = float(qty_change[0]) if qty_change[0] is not None else None
                    new_q = float(qty_change[1]) if qty_change[1] is not None else None
                    qty_delta = (new_q - old_q) if (old_q is not None and new_q is not None) else None
                    notes = tr.get("notes") or ""
                    m = ORDER_REF_RE.search(notes)
                    oid = m.group(0) if m else None
                    ts_raw = tr.get("timestamp") or tr.get("date")
                    occ = parse_ts(ts_raw.replace(" ", "T") + "Z" if isinstance(ts_raw, str) and " " in ts_raw and "T" not in ts_raw else ts_raw) or now
                    action_lbl = tr.get("action_label") or "update"
                    label = "Stock consumed" if (qty_delta is not None and qty_delta < 0) else ("Stock added" if (qty_delta is not None and qty_delta > 0) else f"Stock {action_lbl}")
                    cur.execute(
                        """
                        INSERT INTO analytics.stock_movements
                          (tracking_id, stock_item_id, ingredient_key, part_id, tracking_type,
                           movement_label, quantity_delta, quantity_after, notes, order_id, occurred_at, synced_at)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        ON CONFLICT (tracking_id) DO UPDATE SET
                          quantity_delta = EXCLUDED.quantity_delta,
                          quantity_after = EXCLUDED.quantity_after,
                          movement_label = EXCLUDED.movement_label,
                          notes = EXCLUDED.notes,
                          order_id = EXCLUDED.order_id,
                          synced_at = EXCLUDED.synced_at
                        """,
                        (
                            tid, item_id, ing_key, part_id,
                            tr.get("action"), label,
                            qty_delta, new_q,
                            notes[:300], oid, occ, now,
                        ),
                    )
                    upserts += 1
                if len(rows) < limit:
                    break
                offset += limit

        # Derive delta between consecutive stock_movements when InvenTree only reports quantity_after
        with conn.cursor() as cur:
            cur.execute(
                """
                WITH ordered AS (
                  SELECT tracking_id, ingredient_key, quantity_after,
                         LAG(quantity_after) OVER (PARTITION BY ingredient_key ORDER BY occurred_at, tracking_id) AS prev_qty
                  FROM analytics.stock_movements
                  WHERE quantity_after IS NOT NULL
                )
                UPDATE analytics.stock_movements m
                SET quantity_delta = o.quantity_after - o.prev_qty
                FROM ordered o
                WHERE m.tracking_id = o.tracking_id
                  AND m.quantity_delta IS NULL
                  AND o.prev_qty IS NOT NULL
                """
            )

        return upserts, now.isoformat()

    def _sync_twenty(self, conn):
        key = read_secret(TWENTY_KEY_FILE)
        if not key:
            return 0, None
        headers = {"Authorization": "Bearer " + key, "Host": "localhost:13000"}

        def tw_all(entity, fields):
            out = []
            after = None
            for _ in range(50):
                arg = f'first:100,after:"{after}"' if after else "first:100"
                q = f"{{{entity}({arg}){{pageInfo{{hasNextPage endCursor}} edges{{node{{{fields}}}}}}}}}"
                r = http_json(TW_URL, headers=headers, body={"query": q}, timeout=25)
                if r.get("errors"):
                    raise RuntimeError("Twenty GraphQL error")
                d = r["data"][entity]
                out.extend(e["node"] for e in d["edges"])
                if not d["pageInfo"]["hasNextPage"]:
                    break
                after = d["pageInfo"]["endCursor"]
            return out

        opps = tw_all("opportunities", "id name stage pointOfContactId createdAt updatedAt amount{amountMicros currencyCode}")
        people = tw_all("people", "id createdAt updatedAt")
        now = datetime.now(timezone.utc)
        upserts = 0

        with conn.cursor() as cur:
            for op in opps:
                name = op.get("name") or ""
                m = ORDER_REF_RE.search(name)
                oid = m.group(0) if m else None
                amt = op.get("amount") or {}
                micros = amt.get("amountMicros")
                amount_inr = float(micros) / 1_000_000.0 if micros is not None else None
                cur.execute(
                    """
                    INSERT INTO analytics.crm_opportunities
                      (opportunity_id, order_id, name, stage, amount_inr, currency_code,
                       point_of_contact_id, created_at, updated_at, synced_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (opportunity_id) DO UPDATE SET
                      order_id = EXCLUDED.order_id,
                      name = EXCLUDED.name,
                      stage = EXCLUDED.stage,
                      amount_inr = EXCLUDED.amount_inr,
                      currency_code = EXCLUDED.currency_code,
                      point_of_contact_id = EXCLUDED.point_of_contact_id,
                      updated_at = EXCLUDED.updated_at,
                      synced_at = EXCLUDED.synced_at
                    """,
                    (
                        op["id"], oid, name[:200], op.get("stage"), amount_inr, amt.get("currencyCode"),
                        op.get("pointOfContactId"), parse_ts(op.get("createdAt")), parse_ts(op.get("updatedAt")), now,
                    ),
                )
                upserts += 1

            for p in people:
                pid = p.get("id")
                cdt = parse_ts(p.get("createdAt"))
                if pid and cdt:
                    cur.execute(
                        "UPDATE analytics.customers SET crm_created_at = COALESCE(crm_created_at, %s) WHERE twenty_person_id = %s",
                        (cdt, pid),
                    )
                    upserts += cur.rowcount

        return upserts, now.isoformat()

    def _sync_chatwoot(self, conn, orders: list):
        cfg = load_chat_config()
        if not cfg:
            raise RuntimeError("Chatwoot config unavailable")
        headers = {"api_access_token": cfg["cwkey"]}
        base = f"{CW_HOST}/api/v1/accounts/{cfg['acct']}"
        now = datetime.now(timezone.utc)

        # Only fetch conversations that either lack final timestamps or are non-terminal
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT order_id, chatwoot_conversation_id, state,
                       confirmed_at, preparing_at, ready_at, dispatched_at, paid_at, delivered_at, cancelled_at, unavailable_at
                FROM analytics.orders
                WHERE chatwoot_conversation_id IS NOT NULL
                """
            )
            rows = cur.fetchall()

        upserts = 0
        for row in rows:
            oid, cid, state, conf_at, prep_at, rdy_at, disp_at, paid_at, deliv_at, canc_at, unav_at = row
            need_fetch = (
                state not in TERMINAL_STATES
                or (state == "Delivered" and not (prep_at and rdy_at and disp_at and deliv_at))
                or (state == "Cancelled" and not canc_at)
                or (state == "Unavailable" and not unav_at)
            )
            if not need_fetch:
                continue
            try:
                msgs = http_json(f"{base}/conversations/{cid}/messages", headers=headers, timeout=15, retries=1).get("payload", [])
            except Exception:
                continue

            ts_map = {}
            rated_at = None
            has_mgr_note = False
            with conn.cursor() as cur:
                for m in msgs:
                    txt = m.get("content") or ""
                    occ = parse_ts(m.get("created_at"))
                    if not occ:
                        continue
                    mid = m.get("id")
                    if m.get("private"):
                        if "Manager review requested for low feedback" in txt:
                            has_mgr_note = True
                            cur.execute(
                                """
                                INSERT INTO analytics.order_status_history
                                  (event_key, order_id, source_system, event_type, detail, occurred_at, synced_at)
                                VALUES (%s,%s,'chatwoot','manager_review',%s,%s,%s)
                                ON CONFLICT (event_key) DO NOTHING
                                """,
                                (f"cw_priv:{mid}", oid, txt[:240], occ, now),
                            )
                            upserts += 1
                        elif "Purchasing review: low stock" in txt:
                            cur.execute(
                                """
                                INSERT INTO analytics.order_status_history
                                  (event_key, order_id, source_system, event_type, detail, occurred_at, synced_at)
                                VALUES (%s,%s,'chatwoot','low_stock_alert',%s,%s,%s)
                                ON CONFLICT (event_key) DO NOTHING
                                """,
                                (f"cw_priv:{mid}", oid, txt[:240], occ, now),
                            )
                            upserts += 1
                        continue

                    if RATING_RE.search(txt):
                        rated_at = occ
                        cur.execute(
                            """
                            INSERT INTO analytics.order_status_history
                              (event_key, order_id, source_system, event_type, detail, occurred_at, synced_at)
                            VALUES (%s,%s,'chatwoot','rating',%s,%s,%s)
                            ON CONFLICT (event_key) DO NOTHING
                            """,
                            (f"cw_rate:{mid}", oid, txt[:120], occ, now),
                        )
                        upserts += 1
                        continue

                    for needle, st in STATE_MSG_RULES:
                        if needle in txt:
                            ts_map[st] = occ
                            cur.execute(
                                """
                                INSERT INTO analytics.order_status_history
                                  (event_key, order_id, source_system, event_type, to_state, detail, occurred_at, synced_at)
                                VALUES (%s,%s,'chatwoot','state_change',%s,%s,%s,%s)
                                ON CONFLICT (event_key) DO NOTHING
                                """,
                                (f"cw_msg:{mid}", oid, st, txt[:200], occ, now),
                            )
                            upserts += 1
                            break

                cur.execute(
                    """
                    UPDATE analytics.orders SET
                      confirmed_at   = COALESCE(%s, confirmed_at),
                      preparing_at   = COALESCE(%s, preparing_at),
                      ready_at       = COALESCE(%s, ready_at),
                      dispatched_at  = COALESCE(%s, dispatched_at),
                      paid_at        = COALESCE(%s, paid_at),
                      delivered_at   = COALESCE(%s, delivered_at),
                      cancelled_at   = COALESCE(%s, cancelled_at),
                      unavailable_at = COALESCE(%s, unavailable_at)
                    WHERE order_id = %s
                    """,
                    (
                        ts_map.get("Confirmed"), ts_map.get("Preparing"), ts_map.get("Ready"),
                        ts_map.get("Dispatched"), ts_map.get("Paid"), ts_map.get("Delivered"),
                        ts_map.get("Cancelled"), ts_map.get("Unavailable"), oid,
                    ),
                )
                if rated_at or has_mgr_note:
                    cur.execute(
                        """
                        UPDATE analytics.customer_ratings SET
                          rated_at = COALESCE(%s, rated_at),
                          manager_note_recorded = (manager_note_recorded OR %s)
                        WHERE order_id = %s
                        """,
                        (rated_at, has_mgr_note, oid),
                    )

        # Recompute durations cleanly from available timestamps
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE analytics.orders SET
                  prep_duration_sec = CASE
                    WHEN ready_at IS NOT NULL AND preparing_at IS NOT NULL AND ready_at >= preparing_at
                    THEN ROUND(EXTRACT(EPOCH FROM (ready_at - preparing_at))::NUMERIC, 2)
                    ELSE prep_duration_sec END,
                  delivery_duration_sec = CASE
                    WHEN delivered_at IS NOT NULL AND dispatched_at IS NOT NULL AND delivered_at >= dispatched_at
                    THEN ROUND(EXTRACT(EPOCH FROM (delivered_at - dispatched_at))::NUMERIC, 2)
                    ELSE delivery_duration_sec END,
                  total_fulfillment_sec = CASE
                    WHEN delivered_at IS NOT NULL AND delivered_at >= created_at
                    THEN ROUND(EXTRACT(EPOCH FROM (delivered_at - created_at))::NUMERIC, 2)
                    ELSE total_fulfillment_sec END
                """
            )

        return upserts, now.isoformat()

    def _sync_activepieces(self, conn):
        proj = self.ap.project_id
        if not proj:
            raise RuntimeError("Activepieces project ID unavailable")
        now = datetime.now(timezone.utc)
        flows_map = {}
        try:
            for f in self.ap.get(f"flows?projectId={proj}").get("data", []):
                flows_map[f["id"]] = f.get("version", {}).get("displayName") or f.get("displayName") or f["id"]
        except Exception:
            pass

        cursor = None
        upserts = 0
        for _ in range(35):
            path = f"flow-runs?projectId={proj}&limit=100" + (f"&cursor={cursor}" if cursor else "")
            page = self.ap.get(path)
            data = page.get("data", [])
            if not data:
                break
            with conn.cursor() as cur:
                for r in data:
                    rid = r["id"]
                    st = r.get("status") or "UNKNOWN"
                    is_fail = st not in ("SUCCEEDED", "RUNNING", "QUEUED", "PAUSED")
                    s_dt = parse_ts(r.get("startTime") or r.get("created")) or now
                    f_dt = parse_ts(r.get("finishTime"))
                    dur = round((f_dt - s_dt).total_seconds() * 1000.0, 2) if (f_dt and s_dt and f_dt >= s_dt) else None
                    fid = r.get("flowId")
                    cur.execute(
                        """
                        INSERT INTO analytics.integration_events
                          (event_key, source_system, flow_id, flow_name, order_id, status, is_failure, duration_ms, detail, started_at, finished_at, synced_at)
                        VALUES (%s, 'activepieces', %s, %s, NULL, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (event_key) DO UPDATE SET
                          status = EXCLUDED.status,
                          is_failure = EXCLUDED.is_failure,
                          duration_ms = EXCLUDED.duration_ms,
                          finished_at = EXCLUDED.finished_at,
                          synced_at = EXCLUDED.synced_at
                        """,
                        (f"ap:{rid}", fid, flows_map.get(fid, fid), st, is_fail, dur, r.get("failedStepName"), s_dt, f_dt, now),
                    )
                    upserts += 1
            cursor = page.get("next")
            if not cursor:
                break
        return upserts, now.isoformat()

    def _refresh_rollups(self, conn):
        with conn.cursor() as cur:
            cur.execute(
                """
                WITH agg AS (
                  SELECT
                    customer_key,
                    MIN(created_at) AS first_order_at,
                    MAX(created_at) AS last_order_at,
                    COUNT(*) AS total_orders,
                    COUNT(*) FILTER (WHERE is_completed) AS delivered_orders,
                    COUNT(*) FILTER (WHERE is_cancelled) AS cancelled_orders,
                    COUNT(*) FILTER (WHERE is_unavailable) AS unavailable_orders,
                    COALESCE(SUM(order_total) FILTER (WHERE is_completed), 0) AS total_spent,
                    ROUND(AVG(rating)::NUMERIC, 2) AS avg_rating
                  FROM analytics.orders
                  GROUP BY customer_key
                )
                UPDATE analytics.customers c SET
                  first_order_at = agg.first_order_at,
                  last_order_at = agg.last_order_at,
                  total_orders = agg.total_orders,
                  delivered_orders = agg.delivered_orders,
                  cancelled_orders = agg.cancelled_orders,
                  unavailable_orders = agg.unavailable_orders,
                  total_spent = agg.total_spent,
                  avg_rating = agg.avg_rating
                FROM agg
                WHERE c.customer_key = agg.customer_key
                """
            )
            # Prune obsolete customer_key rows that no longer back any order (e.g. after identity key migration)
            cur.execute(
                """
                DELETE FROM analytics.customers c
                WHERE NOT EXISTS (SELECT 1 FROM analytics.orders o WHERE o.customer_key = c.customer_key)
                """
            )
            # Backfill timestamps from order_status_history (orders_sqlite events take priority when present)
            for col, st in [
                ("confirmed_at", "Confirmed"),
                ("preparing_at", "Preparing"),
                ("ready_at", "Ready"),
                ("dispatched_at", "Dispatched"),
                ("paid_at", "Paid"),
                ("delivered_at", "Delivered"),
                ("cancelled_at", "Cancelled"),
                ("unavailable_at", "Unavailable"),
            ]:
                cur.execute(
                    f"""
                    UPDATE analytics.orders o SET {col} = h.min_ts
                    FROM (
                      SELECT order_id, MIN(occurred_at) AS min_ts
                      FROM analytics.order_status_history
                      WHERE to_state = %s
                      GROUP BY order_id
                    ) h
                    WHERE o.order_id = h.order_id AND o.{col} IS NULL
                    """,
                    (st,),
                )
            cur.execute(
                """
                UPDATE analytics.orders SET
                  prep_duration_sec = CASE
                    WHEN ready_at IS NOT NULL AND preparing_at IS NOT NULL AND ready_at >= preparing_at
                    THEN ROUND(EXTRACT(EPOCH FROM (ready_at - preparing_at))::NUMERIC, 2)
                    ELSE prep_duration_sec END,
                  delivery_duration_sec = CASE
                    WHEN delivered_at IS NOT NULL AND dispatched_at IS NOT NULL AND delivered_at >= dispatched_at
                    THEN ROUND(EXTRACT(EPOCH FROM (delivered_at - dispatched_at))::NUMERIC, 2)
                    ELSE delivery_duration_sec END,
                  total_fulfillment_sec = CASE
                    WHEN delivered_at IS NOT NULL AND delivered_at >= created_at
                    THEN ROUND(EXTRACT(EPOCH FROM (delivered_at - created_at))::NUMERIC, 2)
                    ELSE total_fulfillment_sec END
                """
            )

    def _run_sync_locked(self, mode: str = "incremental"):
        """Execute a full incremental sync across all 6 sources. Caller MUST hold self.lock."""
        self._set_phase("synchronizing")
        started = datetime.now(timezone.utc)
        t0 = time.monotonic()
        results = {}
        errors = []
        total_upserts = 0
        menu = {}
        orders = []

        self.ensure_schema()
        with get_db_conn() as conn:
            # 1. Orders (primary)
            st = datetime.now(timezone.utc)
            try:
                n, wm, menu, orders = self._sync_orders(conn)
                self._update_source_state(conn, "orders_service", True, n, watermark=wm, started_at=st)
                conn.commit()
                results["orders_service"] = {"status": "ok", "records": n}
                total_upserts += n
            except Exception as e:
                conn.rollback()
                msg = str(e)[:200]
                errors.append(f"orders_service: {msg}")
                self._update_source_state(conn, "orders_service", False, 0, error=msg, started_at=st)
                conn.commit()
                results["orders_service"] = {"status": "error", "error": msg}

            # 2. Invoice Ninja
            st = datetime.now(timezone.utc)
            try:
                n, wm = self._sync_invoices_and_payments(conn)
                self._update_source_state(conn, "invoice_ninja", True, n, watermark=wm, started_at=st)
                conn.commit()
                results["invoice_ninja"] = {"status": "ok", "records": n}
                total_upserts += n
            except Exception as e:
                conn.rollback()
                msg = str(e)[:200]
                errors.append(f"invoice_ninja: {msg}")
                self._update_source_state(conn, "invoice_ninja", False, 0, error=msg, started_at=st)
                conn.commit()
                results["invoice_ninja"] = {"status": "error", "error": msg}

            # 3. InvenTree
            st = datetime.now(timezone.utc)
            try:
                n, wm = self._sync_inventory(conn, menu)
                self._update_source_state(conn, "inventree", True, n, watermark=wm, started_at=st)
                conn.commit()
                results["inventree"] = {"status": "ok", "records": n}
                total_upserts += n
            except Exception as e:
                conn.rollback()
                msg = str(e)[:200]
                errors.append(f"inventree: {msg}")
                self._update_source_state(conn, "inventree", False, 0, error=msg, started_at=st)
                conn.commit()
                results["inventree"] = {"status": "error", "error": msg}

            # 4. Twenty CRM
            st = datetime.now(timezone.utc)
            try:
                n, wm = self._sync_twenty(conn)
                self._update_source_state(conn, "twenty_crm", True, n, watermark=wm, started_at=st)
                conn.commit()
                results["twenty_crm"] = {"status": "ok", "records": n}
                total_upserts += n
            except Exception as e:
                conn.rollback()
                msg = str(e)[:200]
                errors.append(f"twenty_crm: {msg}")
                self._update_source_state(conn, "twenty_crm", False, 0, error=msg, started_at=st)
                conn.commit()
                results["twenty_crm"] = {"status": "error", "error": msg}

            # 5. Chatwoot message timestamps
            st = datetime.now(timezone.utc)
            try:
                n, wm = self._sync_chatwoot(conn, orders)
                self._update_source_state(conn, "chatwoot", True, n, watermark=wm, started_at=st)
                conn.commit()
                results["chatwoot"] = {"status": "ok", "records": n}
                total_upserts += n
            except Exception as e:
                conn.rollback()
                msg = str(e)[:200]
                errors.append(f"chatwoot: {msg}")
                self._update_source_state(conn, "chatwoot", False, 0, error=msg, started_at=st)
                conn.commit()
                results["chatwoot"] = {"status": "error", "error": msg}

            # 6. Activepieces workflow runs
            st = datetime.now(timezone.utc)
            try:
                n, wm = self._sync_activepieces(conn)
                self._update_source_state(conn, "activepieces", True, n, watermark=wm, started_at=st)
                conn.commit()
                results["activepieces"] = {"status": "ok", "records": n}
                total_upserts += n
            except Exception as e:
                conn.rollback()
                msg = str(e)[:200]
                errors.append(f"activepieces: {msg}")
                self._update_source_state(conn, "activepieces", False, 0, error=msg, started_at=st)
                conn.commit()
                results["activepieces"] = {"status": "error", "error": msg}

            # 7. Refresh customer & duration rollups
            try:
                self._refresh_rollups(conn)
                conn.commit()
            except Exception as e:
                conn.rollback()
                errors.append(f"rollups: {str(e)[:150]}")

            finished = datetime.now(timezone.utc)
            dur_ms = round((time.monotonic() - t0) * 1000.0, 2)
            ok_sources = sum(1 for v in results.values() if v.get("status") == "ok")
            status = "ok" if not errors else ("partial" if ok_sources > 0 else "failed")

            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO analytics.sync_runs
                      (mode, status, started_at, finished_at, duration_ms, records_upserted, source_results, error_summary)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                    RETURNING run_id
                    """,
                    (mode, status, started, finished, dur_ms, total_upserts, Jsonb(results), "; ".join(errors)[:500] if errors else None),
                )
                sync_run_id = int(cur.fetchone()[0])
            conn.commit()

            summary = {
                "run_id": sync_run_id,
                "mode": mode,
                "status": status,
                "started_at": started.isoformat(),
                "finished_at": finished.isoformat(),
                "duration_ms": dur_ms,
                "records_upserted": total_upserts,
                "sources": results,
                "errors": errors,
            }
            self.cached_status["last_sync"] = summary
            print(f"[sync] run={sync_run_id} {mode} {status} upserts={total_upserts} duration_ms={dur_ms} errors={len(errors)}", flush=True)
            return summary

    def _get_latest_sync_snapshot(self, conn):
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT run_id, started_at, finished_at, status, source_results
                FROM analytics.sync_runs
                ORDER BY run_id DESC LIMIT 1
                """
            )
            r = cur.fetchone()
            if not r:
                return None
            return {
                "run_id": int(r[0]),
                "started_at": r[1],
                "finished_at": r[2],
                "status": r[3],
                "sources": r[4] or {},
            }

    def _reconcile_locked(self, sync_info=None, allow_catchup=True):
        """Reconcile live operational records against the synchronized PG snapshot.

        Caller MUST hold self.lock so no sync can run concurrently.
        Distinguishes:
          - match: all critical sources reachable, 0 genuine mismatches, 0 pending lags
          - pending_verification: transient in-flight changes arrived after snapshot_started_at
          - mismatch: genuine discrepancy (never suppressed or retried away)
          - source_unavailable: one or more critical live sources unreachable
        """
        self._set_phase("reconciling")
        self.ensure_schema()
        catchup_used = False

        def evaluate_once(snap):
            snap_start = parse_ts(snap["started_at"]) if snap else None
            snap_end = parse_ts(snap["finished_at"]) if snap else None
            sync_run_id = snap.get("run_id") if snap else None

            genuine_issues = []
            pending_items = []
            unavailable_sources = []
            non_critical_warnings = []

            # Record any non-critical source errors from the sync snapshot transparently
            for src_name in ("twenty_crm", "chatwoot", "activepieces"):
                s_info = (snap.get("sources") or {}).get(src_name) if snap else None
                if s_info and s_info.get("status") == "error":
                    non_critical_warnings.append(f"{src_name}: {s_info.get('error', 'error')}")

            # 1. Fetch live orders snapshot
            src_orders = None
            try:
                token = read_secret(SECRETS_DIR / "analytics_export_token")
                payload = http_json(f"{ORDERS_URL}/internal/export?since_event_id=999999999", headers={"X-Analytics-Token": token}, timeout=12, retries=1)
                src_orders = payload.get("orders", [])
            except Exception as e:
                unavailable_sources.append({"source": "orders_service", "error": str(e)[:120]})

            # 2. Fetch live Invoice Ninja snapshot
            live_invoices = None
            live_payments = None
            try:
                itok = read_secret(KEYS_DIR / "invoice")
                if not itok:
                    raise RuntimeError("Invoice Ninja token missing")
                ih = {"X-API-TOKEN": itok, "X-Requested-With": "XMLHttpRequest", "Host": "localhost:13002"}

                def inv_all(ep):
                    out = []
                    page = 1
                    while page <= 50:
                        resp = http_json(f"{INV_BASE}{ep}?per_page=100&page={page}", headers=ih, timeout=12, retries=1)
                        data = resp.get("data", [])
                        out.extend(data)
                        total_pages = resp.get("meta", {}).get("pagination", {}).get("total_pages", 1)
                        if page >= total_pages or not data:
                            break
                        page += 1
                    return out

                live_invoices = [i for i in inv_all("invoices") if not i.get("is_deleted")]
                live_payments = [p for p in inv_all("payments") if not p.get("is_deleted")]
            except Exception as e:
                unavailable_sources.append({"source": "invoice_ninja", "error": str(e)[:120]})

            # 3. Fetch live InvenTree stock snapshot
            live_stock = None
            try:
                stok = read_secret(KEYS_DIR / "inventory")
                imap = json.loads(read_secret(KEYS_DIR / "items.json") or "{}")
                if not stok or not imap:
                    raise RuntimeError("InvenTree credentials missing")
                sh = {"Authorization": "Token " + stok, "Host": "127.0.0.1:13003"}
                rows = {int(r["pk"]): float(r.get("quantity") or 0) for r in http_json(f"{STOCK_BASE}stock/?limit=200", headers=sh, timeout=12, retries=1).get("results", [])}
                live_stock = {k: rows.get(int(pair[1]), 0.0) for k, pair in imap.items()}
            except Exception as e:
                unavailable_sources.append({"source": "inventree", "error": str(e)[:120]})

            # 4. Read PostgreSQL snapshot consistently within one READ COMMITTED query set
            in_flight_order_ids = set()
            in_flight_ingredients = set()
            orders_sqlite_count = len(src_orders) if src_orders is not None else None
            orders_pg_count = 0
            pg_invoiced = 0.0
            pg_payments_total = 0.0
            inv_invoiced_total = 0.0
            inv_paid_total = 0.0
            inv_mismatches = 0

            with get_db_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT order_id, state, order_total, invoice_id, payment_id, consumed_stock, needs_json FROM (SELECT o.order_id, o.state, o.order_total, o.invoice_id, o.payment_id, o.consumed_stock, COALESCE((SELECT jsonb_object_agg(ingredient_key, quantity) FROM analytics.order_ingredient_needs n WHERE n.order_id = o.order_id), '{}'::jsonb) AS needs_json FROM analytics.orders o) t")
                    pg_orders = {
                        r[0]: {
                            "state": r[1],
                            "total": round(float(r[2] or 0), 2),
                            "invoice_id": r[3],
                            "payment_id": r[4],
                            "consumed": bool(r[5]),
                            "needs": r[6] or {},
                        }
                        for r in cur.fetchall()
                    }
                    orders_pg_count = len(pg_orders)

                    cur.execute("SELECT invoice_id, order_id, status_id, amount, balance FROM analytics.invoices WHERE NOT is_deleted")
                    pg_invoices = {
                        str(r[0]): {"order_id": r[1], "status_id": str(r[2] or ""), "amount": round(float(r[3] or 0), 2), "balance": round(float(r[4] or 0), 2)}
                        for r in cur.fetchall()
                    }
                    pg_invoiced = round(sum(v["amount"] for v in pg_invoices.values() if v["status_id"] != "5"), 2)

                    cur.execute("SELECT payment_id, order_id, amount FROM analytics.payments WHERE NOT is_deleted")
                    pg_payments = {
                        str(r[0]): {"order_id": r[1], "amount": round(float(r[2] or 0), 2)}
                        for r in cur.fetchall()
                    }
                    pg_payments_total = round(sum(v["amount"] for v in pg_payments.values()), 2)

                    cur.execute("SELECT ingredient_key, quantity_on_hand FROM analytics.inventory_items")
                    pg_stock = {r[0]: float(r[1] or 0) for r in cur.fetchall()}

            # 5. Reconcile Orders (per-order ID + watermark-aware!)
            if src_orders is not None:
                live_order_map = {o["id"]: o for o in src_orders}
                # Check live SQLite -> PG
                for oid, lo in live_order_map.items():
                    created_dt = parse_ts(lo.get("created"))
                    last_act_dt = parse_ts(lo.get("last_event_ts") or lo.get("queued") or lo.get("created"))
                    changed_after_snap = bool(snap_start and ((created_dt and created_dt >= snap_start) or (last_act_dt and last_act_dt >= snap_start)))

                    if oid not in pg_orders:
                        if snap_start and created_dt and created_dt >= snap_start:
                            in_flight_order_ids.add(oid)
                            in_flight_ingredients.update((lo.get("needs") or {}).keys())
                            pending_items.append(f"new_order_pending_sync:{oid}")
                        else:
                            genuine_issues.append(f"order_missing_in_analytics:{oid}")
                    else:
                        po = pg_orders[oid]
                        ltotal = round(float(lo.get("total") or 0), 2)
                        if abs(ltotal - po["total"]) > 0.01:
                            genuine_issues.append(f"order_total_mismatch:{oid}: sqlite={ltotal} pg={po['total']}")
                        if lo.get("state") != po["state"]:
                            if changed_after_snap:
                                in_flight_order_ids.add(oid)
                                in_flight_ingredients.update((lo.get("needs") or {}).keys())
                                pending_items.append(f"order_state_pending_sync:{oid}: sqlite={lo.get('state')} pg={po['state']}")
                            else:
                                genuine_issues.append(f"order_state_mismatch:{oid}: sqlite={lo.get('state')} pg={po['state']}")
                        if bool(lo.get("consumed")) != po["consumed"]:
                            if changed_after_snap:
                                in_flight_order_ids.add(oid)
                                in_flight_ingredients.update((lo.get("needs") or {}).keys())
                                pending_items.append(f"order_consumption_pending_sync:{oid}")
                            else:
                                genuine_issues.append(f"order_consumption_mismatch:{oid}: sqlite={bool(lo.get('consumed'))} pg={po['consumed']}")

                # Check PG -> live SQLite (detect orphaned/deleted records in PG)
                for oid in pg_orders:
                    if oid not in live_order_map:
                        genuine_issues.append(f"orphan_order_in_analytics:{oid}")

            # 6. Reconcile Invoices & Payments (per-record ID/amount/balance + watermark-aware!)
            if live_invoices is not None:
                live_inv_ids = set()
                inv_invoiced_total = round(sum(float(i.get("amount") or 0) for i in live_invoices if str(i.get("status_id")) != "5"), 2)
                for iv in live_invoices:
                    iid = str(iv["id"])
                    live_inv_ids.add(iid)
                    po_ref = iv.get("po_number") or None
                    sid = str(iv.get("status_id") or "")
                    amt = round(float(iv.get("amount") or 0), 2)
                    bal = round(float(iv.get("balance") or 0), 2)
                    upd_dt = parse_ts(iv.get("updated_at") or iv.get("created_at"))
                    is_in_flight = (po_ref in in_flight_order_ids) or bool(snap_start and upd_dt and upd_dt >= snap_start)

                    if iid not in pg_invoices:
                        if is_in_flight:
                            pending_items.append(f"invoice_pending_sync:{iv.get('number') or iid}")
                        else:
                            genuine_issues.append(f"invoice_missing_in_analytics:{iv.get('number') or iid}")
                    else:
                        pi = pg_invoices[iid]
                        if abs(amt - pi["amount"]) > 0.01 or abs(bal - pi["balance"]) > 0.01 or sid != pi["status_id"]:
                            if is_in_flight:
                                pending_items.append(f"invoice_update_pending_sync:{iv.get('number') or iid}")
                            else:
                                genuine_issues.append(
                                    f"invoice_mismatch:{iv.get('number') or iid}: "
                                    f"live(amt={amt},bal={bal},st={sid}) pg(amt={pi['amount']},bal={pi['balance']},st={pi['status_id']})"
                                )
                for iid in pg_invoices:
                    if iid not in live_inv_ids:
                        genuine_issues.append(f"orphan_invoice_in_analytics:{iid}")

            if live_payments is not None:
                live_pay_ids = set()
                inv_paid_total = round(sum(float(p.get("amount") or 0) for p in live_payments), 2)
                for p in live_payments:
                    pid = str(p["id"])
                    live_pay_ids.add(pid)
                    ref = p.get("transaction_reference") or None
                    amt = round(float(p.get("amount") or 0), 2)
                    upd_dt = parse_ts(p.get("updated_at") or p.get("created_at"))
                    is_in_flight = (ref in in_flight_order_ids) or bool(snap_start and upd_dt and upd_dt >= snap_start)

                    if pid not in pg_payments:
                        if is_in_flight:
                            pending_items.append(f"payment_pending_sync:{p.get('number') or pid}")
                        else:
                            genuine_issues.append(f"payment_missing_in_analytics:{p.get('number') or pid}")
                    else:
                        pp = pg_payments[pid]
                        if abs(amt - pp["amount"]) > 0.01:
                            if is_in_flight:
                                pending_items.append(f"payment_update_pending_sync:{p.get('number') or pid}")
                            else:
                                genuine_issues.append(f"payment_amount_mismatch:{p.get('number') or pid}: live={amt} pg={pp['amount']}")
                for pid in pg_payments:
                    if pid not in live_pay_ids:
                        genuine_issues.append(f"orphan_payment_in_analytics:{pid}")

            # 7. Reconcile Inventory (per-ingredient)
            if live_stock is not None:
                for k, qty in live_stock.items():
                    pg_q = pg_stock.get(k)
                    if pg_q is None or abs(qty - pg_q) > 0.001:
                        if k in in_flight_ingredients:
                            pending_items.append(f"stock_pending_sync:{k}: live={qty} pg={pg_q}")
                        else:
                            inv_mismatches += 1
                            genuine_issues.append(f"stock_mismatch:{k}: live={qty} pg={pg_q}")

            # 8. Decide honest final status (never hide mismatches or unavailable sources!)
            if genuine_issues:
                status = "mismatch"
            elif unavailable_sources:
                status = "source_unavailable"
            elif pending_items:
                status = "pending_verification"
            else:
                status = "match"

            return {
                "status": status,
                "sync_run_id": sync_run_id,
                "snapshot_started_at": snap_start,
                "snapshot_finished_at": snap_end,
                "orders_sqlite_count": orders_sqlite_count,
                "orders_analytics_count": orders_pg_count,
                "invoice_ninja_invoiced_total": inv_invoiced_total,
                "invoice_ninja_paid_total": inv_paid_total,
                "analytics_payments_total": pg_payments_total,
                "pg_invoiced_total": pg_invoiced,
                "inventory_mismatches": inv_mismatches,
                "pending_items": pending_items,
                "genuine_issues": genuine_issues,
                "unavailable_sources": unavailable_sources,
                "non_critical_warnings": non_critical_warnings,
                "stock_items_checked": len(live_stock) if live_stock is not None else 0,
            }

        snap = sync_info
        if snap is None:
            with get_db_conn() as conn:
                snap = self._get_latest_sync_snapshot(conn)

        ev = evaluate_once(snap)

        # Bounded single catch-up sync if ONLY transient in-flight lag was observed
        if allow_catchup and ev["status"] == "pending_verification" and not ev["genuine_issues"] and not ev["unavailable_sources"]:
            print(f"[reconcile] transient lag detected ({len(ev['pending_items'])} pending); running 1 bounded catch-up sync", flush=True)
            catchup_used = True
            new_snap = self._run_sync_locked(mode="catchup")
            self._set_phase("reconciling")
            ev = evaluate_once(new_snap)

        all_issues = ev["genuine_issues"] + [f"unavailable:{u['source']}: {u['error']}" for u in ev["unavailable_sources"]]
        details = {
            "issues": all_issues,
            "genuine_issues": ev["genuine_issues"],
            "pending_items": ev["pending_items"],
            "unavailable_sources": ev["unavailable_sources"],
            "non_critical_warnings": ev["non_critical_warnings"],
            "catchup_sync_used": catchup_used,
            "pg_invoiced_total": ev["pg_invoiced_total"],
            "pg_payments_total": ev["analytics_payments_total"],
            "stock_items_checked": ev["stock_items_checked"],
        }

        with get_db_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO analytics.reconciliation_runs
                      (sync_run_id, snapshot_started_at, snapshot_finished_at, status,
                       orders_sqlite_count, orders_analytics_count,
                       invoice_ninja_invoiced_total, invoice_ninja_paid_total,
                       analytics_payments_total, inventory_mismatches, pending_count,
                       issues_count, unavailable_sources, mismatch_details, details)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    RETURNING run_id, checked_at
                    """,
                    (
                        ev["sync_run_id"],
                        ev["snapshot_started_at"],
                        ev["snapshot_finished_at"],
                        ev["status"],
                        ev["orders_sqlite_count"],
                        ev["orders_analytics_count"],
                        ev["invoice_ninja_invoiced_total"],
                        ev["invoice_ninja_paid_total"],
                        ev["analytics_payments_total"],
                        ev["inventory_mismatches"],
                        len(ev["pending_items"]),
                        len(ev["genuine_issues"]),
                        Jsonb(ev["unavailable_sources"]),
                        Jsonb(ev["genuine_issues"]),
                        Jsonb(details),
                    ),
                )
                rec_run_id, checked_at = cur.fetchone()
            conn.commit()

        result = {
            "run_id": int(rec_run_id),
            "sync_run_id": ev["sync_run_id"],
            "checked_at": checked_at.isoformat(),
            "snapshot_started_at": ev["snapshot_started_at"].isoformat() if ev["snapshot_started_at"] else None,
            "snapshot_finished_at": ev["snapshot_finished_at"].isoformat() if ev["snapshot_finished_at"] else None,
            "status": ev["status"],
            "orders_sqlite_count": ev["orders_sqlite_count"],
            "orders_analytics_count": ev["orders_analytics_count"],
            "invoice_ninja_invoiced_total": ev["invoice_ninja_invoiced_total"],
            "invoice_ninja_paid_total": ev["invoice_ninja_paid_total"],
            "analytics_payments_total": ev["analytics_payments_total"],
            "inventory_mismatches": ev["inventory_mismatches"],
            "pending_count": len(ev["pending_items"]),
            "pending_items": ev["pending_items"],
            "issues_count": len(ev["genuine_issues"]),
            "issues": ev["genuine_issues"],
            "unavailable_sources": ev["unavailable_sources"],
            "non_critical_warnings": ev["non_critical_warnings"],
            "catchup_sync_used": catchup_used,
        }
        self.cached_status["last_reconcile"] = result
        self.last_reconcile_ts = time.monotonic()
        print(
            f"[reconcile] run={rec_run_id} sync={ev['sync_run_id']} status={ev['status']} "
            f"issues={len(ev['genuine_issues'])} pending={len(ev['pending_items'])} "
            f"unavailable={len(ev['unavailable_sources'])} catchup={catchup_used}",
            flush=True,
        )
        return result

    def run_pipeline(self, mode: str = "incremental", do_reconcile: bool = True, skip_sync: bool = False, wait_timeout: float = 0.0):
        """Coordinated entrypoint serializing sync and reconciliation under a single lock."""
        if wait_timeout > 0:
            acquired = self.lock.acquire(timeout=wait_timeout)
        else:
            acquired = self.lock.acquire(blocking=False)
        if not acquired:
            phase, phase_started = self._get_phase()
            return {"status": "busy", "pipeline_phase": phase, "phase_started_at": phase_started, "message": "Pipeline busy"}
        try:
            sync_summary = None
            rec_summary = None
            if not skip_sync:
                sync_summary = self._run_sync_locked(mode=mode)
            if do_reconcile:
                rec_summary = self._reconcile_locked(sync_info=sync_summary, allow_catchup=(not skip_sync))
            if sync_summary and rec_summary:
                out = dict(sync_summary)
                out["reconcile"] = rec_summary
                out["reconcile_status"] = rec_summary["status"]
                return out
            return rec_summary if rec_summary is not None else sync_summary
        except Exception as e:
            msg = str(e)[:200]
            print(f"[pipeline] fatal: {msg}", flush=True)
            return {"status": "failed", "error": msg}
        finally:
            self._set_phase("idle")
            self.lock.release()

    def run_sync(self, mode: str = "incremental", include_reconcile: bool = True):
        return self.run_pipeline(mode=mode, do_reconcile=include_reconcile, wait_timeout=30.0 if mode == "manual" else 0.0)

    def run_reconcile(self, skip_sync: bool = False):
        return self.run_pipeline(mode="manual", do_reconcile=True, skip_sync=skip_sync, wait_timeout=30.0)

    def get_status(self):
        phase, phase_started = self._get_phase()
        out = {
            "online": True,
            "pipeline_phase": phase,
            "phase_started_at": phase_started,
            "sync_interval_seconds": SYNC_INTERVAL,
            "reconcile_interval_seconds": RECONCILE_INTERVAL,
            "sources": [],
            "last_sync": self.cached_status.get("last_sync"),
            "last_reconcile": self.cached_status.get("last_reconcile"),
            "kpis": {},
        }
        try:
            with get_db_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT source_name, last_status, last_success_at, records_synced, consecutive_failures, last_error
                        FROM analytics.sync_state ORDER BY source_name
                        """
                    )
                    out["sources"] = [
                        {
                            "source": r[0],
                            "status": r[1],
                            "last_success_at": r[2].isoformat() if r[2] else None,
                            "records_synced": r[3],
                            "consecutive_failures": r[4],
                            "last_error": r[5],
                        }
                        for r in cur.fetchall()
                    ]
                    cur.execute(
                        """
                        SELECT
                          COUNT(*),
                          COUNT(*) FILTER (WHERE is_completed),
                          COUNT(*) FILTER (WHERE is_cancelled),
                          COUNT(*) FILTER (WHERE is_unavailable),
                          COUNT(*) FILTER (WHERE is_pending),
                          COALESCE(SUM(order_total), 0),
                          COALESCE(SUM(collected_amount), 0),
                          COALESCE(SUM(outstanding_amount), 0),
                          ROUND(AVG(order_total)::NUMERIC, 2),
                          ROUND(AVG(rating)::NUMERIC, 2)
                        FROM analytics.v_orders_overview
                        """
                    )
                    k = cur.fetchone()
                    cur.execute("SELECT COUNT(*) FROM analytics.inventory_items WHERE is_low_stock")
                    low_cnt = int(cur.fetchone()[0])
                    cur.execute("SELECT COUNT(*) FROM analytics.customers")
                    cust_cnt = int(cur.fetchone()[0])
                    cur.execute("SELECT COUNT(*) FROM analytics.integration_events WHERE is_failure")
                    fail_cnt = int(cur.fetchone()[0])
                    out["kpis"] = {
                        "total_orders": int(k[0]),
                        "completed_orders": int(k[1]),
                        "cancelled_orders": int(k[2]),
                        "unavailable_orders": int(k[3]),
                        "pending_orders": int(k[4]),
                        "total_order_value": float(k[5]),
                        "collected_payments": float(k[6]),
                        "outstanding_payments": float(k[7]),
                        "avg_order_value": float(k[8]) if k[8] is not None else 0.0,
                        "avg_rating": float(k[9]) if k[9] is not None else None,
                        "cancellation_rate_pct": round((int(k[2]) / int(k[0]) * 100.0), 1) if int(k[0]) else 0.0,
                        "low_stock_items": low_cnt,
                        "total_customers": cust_cnt,
                        "integration_failures": fail_cnt,
                    }
                    if not out["last_reconcile"]:
                        cur.execute(
                            """
                            SELECT run_id, sync_run_id, checked_at, snapshot_started_at, snapshot_finished_at,
                                   status, orders_sqlite_count, orders_analytics_count,
                                   invoice_ninja_paid_total, analytics_payments_total,
                                   inventory_mismatches, pending_count, issues_count,
                                   unavailable_sources, mismatch_details, details
                            FROM analytics.reconciliation_runs ORDER BY run_id DESC LIMIT 1
                            """
                        )
                        rr = cur.fetchone()
                        if rr:
                            det = rr[15] or {}
                            out["last_reconcile"] = {
                                "run_id": int(rr[0]),
                                "sync_run_id": int(rr[1]) if rr[1] is not None else None,
                                "checked_at": rr[2].isoformat(),
                                "snapshot_started_at": rr[3].isoformat() if rr[3] else None,
                                "snapshot_finished_at": rr[4].isoformat() if rr[4] else None,
                                "status": rr[5],
                                "orders_sqlite_count": rr[6],
                                "orders_analytics_count": rr[7],
                                "invoice_ninja_paid_total": float(rr[8]) if rr[8] is not None else 0.0,
                                "analytics_payments_total": float(rr[9]) if rr[9] is not None else 0.0,
                                "inventory_mismatches": rr[10],
                                "pending_count": int(rr[11] or 0),
                                "issues_count": int(rr[12] or 0),
                                "unavailable_sources": rr[13] or [],
                                "issues": rr[14] if rr[14] is not None else det.get("issues", []),
                                "pending_items": det.get("pending_items", []),
                                "non_critical_warnings": det.get("non_critical_warnings", []),
                                "catchup_sync_used": bool(det.get("catchup_sync_used", False)),
                            }
        except Exception as e:
            out["db_error"] = str(e)[:150]
        return out

    def loop(self):
        # Wait briefly for bi-db to accept connections
        for attempt in range(30):
            try:
                self.ensure_schema()
                break
            except Exception as e:
                print(f"[sync] waiting for analytics DB ({attempt+1}/30): {e}", flush=True)
                if self.stop_event.wait(2):
                    return

        self.run_pipeline(mode="initial", do_reconcile=True)

        while not self.stop_event.wait(SYNC_INTERVAL):
            due_reconcile = (time.monotonic() - self.last_reconcile_ts) >= RECONCILE_INTERVAL
            self.run_pipeline(mode="incremental", do_reconcile=due_reconcile)


engine = SyncEngine()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/health":
            try:
                with get_db_conn() as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT 1")
                return self.send_json({"online": True, "db": "ok"})
            except Exception as e:
                return self.send_json({"online": False, "error": str(e)[:100]}, 503)
        if self.path == "/status":
            return self.send_json(engine.get_status())
        return self.send_json({}, 404)

    def do_POST(self):
        parsed = urlsplit(self.path)
        path = parsed.path
        if path == "/sync":
            return self.send_json(engine.run_sync(mode="manual", include_reconcile=True))
        if path == "/reconcile":
            skip_sync = "skip_sync=1" in (parsed.query or "")
            return self.send_json(engine.run_reconcile(skip_sync=skip_sync))
        return self.send_json({}, 404)


def main():
    def _stop(*_):
        engine.stop_event.set()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    t = threading.Thread(target=engine.loop, daemon=True)
    t.start()
    print(f"Analytics sync HTTP server listening on :{HTTP_PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", HTTP_PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
