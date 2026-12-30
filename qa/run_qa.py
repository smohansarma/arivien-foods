#!/usr/bin/env python3
"""Reusable E2E test runner for Arivien Foods 500-user QA validation."""
import argparse
import concurrent.futures
import csv
import json
import os
PROJECT="arivien-foods-release" if os.getenv("ARIVIEN_RELEASE_TEST")=="1" else "arivien-foods"
import math
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from statistics import median

import requests

OUT_DIR = Path(__file__).resolve().parent
APP_URL = "http://127.0.0.1:18040"
HEADERS = {"X-Kitchen": "local", "Content-Type": "application/json"}
STATE_FILE = OUT_DIR / "results_state.json"
REPLENISH_FILE = OUT_DIR / "stock_replenishment.json"
RESOURCE_FILE = OUT_DIR / "resource_samples.jsonl"
PERF_FILE = OUT_DIR / "performance_metrics.csv"

LOCK = threading.Lock()
STOP_MONITOR = threading.Event()
CIRCUIT_OPEN = threading.Event()
METRICS = []  # list of dicts: {stage, concurrency, op, status, latency_ms, ok, ts, order_id}
WAIT_TIMES = []  # list of dicts: {stage, action, wait_ms, ok, order_id, ts}

STAGE_ORDER = ["smoke", "integration", "baseline", "moderate", "full"]


def pct(vals, p):
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(math.ceil(p / 100.0 * len(s))) - 1))
    return round(s[idx], 2)


def sample_resources(stage_label):
    try:
        mem_out = subprocess.check_output(["free", "-m"], text=True, timeout=5)
        lines = mem_out.splitlines()
        mem_parts = lines[1].split()
        swap_parts = lines[2].split()
        mem_total, mem_used, mem_avail = int(mem_parts[1]), int(mem_parts[2]), int(mem_parts[6])
        swap_total, swap_used, swap_free = int(swap_parts[1]), int(swap_parts[2]), int(swap_parts[3])

        stats_out = subprocess.check_output(
            ["docker", "stats", "--no-stream", "--format", "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}|{{.MemPerc}}"],
            text=True, timeout=15,
        )
        containers = {}
        for line in stats_out.strip().splitlines():
            if not line.startswith(PROJECT+"-"):
                continue
            name, cpu, mem_usage, mem_perc = line.split("|", 3)
            containers[name.replace(PROJECT+"-", "").replace("-1", "")] = {
                "cpu_pct": float(cpu.rstrip("%") or 0),
                "mem_usage": mem_usage.strip(),
                "mem_pct": float(mem_perc.rstrip("%") or 0),
            }

        sample = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "epoch": round(time.time(), 2),
            "stage": stage_label,
            "mem_total_mb": mem_total,
            "mem_used_mb": mem_used,
            "mem_avail_mb": mem_avail,
            "swap_total_mb": swap_total,
            "swap_used_mb": swap_used,
            "swap_free_mb": swap_free,
            "containers": containers,
        }
        with LOCK:
            with RESOURCE_FILE.open("a") as f:
                f.write(json.dumps(sample) + "\n")

        if mem_avail < 600:
            print(f"[CIRCUIT BREAKER] Low available RAM: {mem_avail} MB!", flush=True)
            CIRCUIT_OPEN.set()
        elif CIRCUIT_OPEN.is_set() and mem_avail > 900:
            CIRCUIT_OPEN.clear()
        return sample
    except Exception as e:
        return {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "stage": stage_label, "error": str(e)}


def monitor_loop(stage_label, interval=15):
    while not STOP_MONITOR.is_set():
        sample_resources(stage_label)
        STOP_MONITOR.wait(interval)


def record_metric(stage, concurrency, op, status, latency_ms, ok, order_id=""):
    with LOCK:
        METRICS.append({
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "stage": stage,
            "concurrency": concurrency,
            "op": op,
            "status": status,
            "latency_ms": round(latency_ms, 2),
            "ok": ok,
            "order_id": order_id,
        })


def api_get(path, stage="", concurrency=1, op=None, timeout=60):
    t0 = time.perf_counter()
    try:
        r = requests.get(APP_URL + path, timeout=timeout)
        ms = (time.perf_counter() - t0) * 1000
        record_metric(stage, concurrency, op or f"GET {path}", r.status_code, ms, r.ok)
        return r.status_code, (r.json() if r.content else {})
    except Exception as e:
        ms = (time.perf_counter() - t0) * 1000
        record_metric(stage, concurrency, op or f"GET {path}", 0, ms, False)
        return 0, {"error": str(e)}


def api_post(path, payload, stage="", concurrency=1, op=None, order_id="", timeout=90):
    t0 = time.perf_counter()
    try:
        r = requests.post(APP_URL + path, json=payload, headers=HEADERS, timeout=timeout)
        ms = (time.perf_counter() - t0) * 1000
        record_metric(stage, concurrency, op or f"POST {path}", r.status_code, ms, r.ok, order_id)
        try:
            data = r.json()
        except Exception:
            data = {"raw": r.text[:200]}
        return r.status_code, data
    except Exception as e:
        ms = (time.perf_counter() - t0) * 1000
        record_metric(stage, concurrency, op or f"POST {path}", 0, ms, False, order_id)
        return 0, {"error": str(e)}


def get_order_from_board(order_id, stage="", timeout=90):
    code, data = api_get("/board", stage=stage, op="GET /board (poll)", timeout=timeout)
    if code != 200:
        return None
    for o in data.get("orders", []):
        if o["id"] == order_id:
            return o
    return None


def wait_until_idle(order_id, stage="", action="", max_wait=120, poll_interval=0.4):
    """Wait until Activepieces finishes processing the queued action on order_id."""
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < max_wait:
        o = get_order_from_board(order_id, stage=stage)
        if o and not o.get("busy"):
            ms = (time.perf_counter() - t0) * 1000
            with LOCK:
                WAIT_TIMES.append({
                    "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                    "stage": stage, "action": action,
                    "wait_ms": round(ms, 2), "ok": not bool(o.get("error")),
                    "order_id": order_id,
                })
            return o
        time.sleep(poll_interval)
    return get_order_from_board(order_id, stage=stage)


# Cached board snapshot poller to reduce redundant /board calls during parallel waves
class BoardCache:
    def __init__(self, ttl=0.35):
        self.ttl = ttl
        self.lock = threading.Lock()
        self.ts = 0.0
        self.orders = {}

    def get(self, order_id, stage="", min_ts=0.0, force=False):
        with self.lock:
            now = time.time()
            if not force and self.orders and self.ts >= min_ts and (now - self.ts) < self.ttl:
                return self.orders.get(order_id)
        code, data = api_get("/board", stage=stage, op="GET /board (poll)", timeout=90)
        if code == 200:
            mp = {o["id"]: o for o in data.get("orders", [])}
            with self.lock:
                self.orders = mp
                self.ts = time.time()
            return mp.get(order_id)
        with self.lock:
            return self.orders.get(order_id)


BOARD_CACHE = BoardCache(ttl=0.35)


def wait_idle_cached(order_id, stage="", action="", min_ts=0.0, max_wait=180, poll_interval=0.4):
    t0 = time.perf_counter()
    after_ts = max(min_ts, time.time())
    while time.perf_counter() - t0 < max_wait:
        o = BOARD_CACHE.get(order_id, stage=stage, min_ts=after_ts)
        if o and not o.get("busy"):
            # Extra check: ensure this wasn't read while pending flag hadn't flipped
            ms = (time.perf_counter() - t0) * 1000
            with LOCK:
                WAIT_TIMES.append({
                    "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                    "stage": stage, "action": action,
                    "wait_ms": round(ms, 2), "ok": not bool(o.get("error")),
                    "order_id": order_id,
                })
            return o
        time.sleep(poll_interval)
    return BOARD_CACHE.get(order_id, stage=stage, force=True)


def docker_cmd(*args):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=60, check=True)


def wait_service_healthy(url, timeout=90, host_header=None):
    t0 = time.time()
    hdrs = {"Host": host_header} if host_header else {}
    while time.time() - t0 < timeout:
        try:
            r = requests.get(url, headers=hdrs, timeout=5)
            if r.ok or r.status_code in (401, 403):
                return True
        except Exception:
            pass
        time.sleep(1.5)
    return False


def replenish_stock(dataset):
    """Idempotently add auditable QA stock replenishment for non-cola items via InvenTree API."""
    if REPLENISH_FILE.exists():
        print("Stock replenishment already recorded in", REPLENISH_FILE.name)
        return json.loads(REPLENISH_FILE.read_text())

    needed = dataset["meta"]["total_expected_consumption"]
    code, current = api_get("/stock", stage="setup", op="GET /stock")
    assert code == 200 and len(current) == 25, f"Failed to read stock: {code}"

    to_add = {}
    for k, req_qty in needed.items():
        if k == "cola":
            # Keep cola untouched (18 available > 12 valid demand, and < 20..50 shortage test carts!)
            continue
        cur = current.get(k, 0)
        # Ensure comfortable buffer above exact QA consumption
        buffer = 500 if k in ("rice", "water", "milk", "yogurt", "chicken", "paneer") else (
            200 if k in ("oil", "spices", "onion", "tomato", "peas", "carrot", "beans", "sugar") else 50
        )
        target = req_qty + buffer
        if cur < target:
            to_add[k] = target - cur

    if to_add:
        payload_json = json.dumps(to_add)
        script = f"""
import app, json
to_add = json.loads({payload_json!r})
items = []
for k, qty in to_add.items():
    part_pk, stock_pk = app.items[k]
    items.append({{'pk': stock_pk, 'quantity': qty}})
res = app.api(app.stock + 'add/', {{'items': items, 'notes': 'QA500-REPLENISH'}})
print('OK:' + json.dumps(res)[:300])
"""
        out = subprocess.check_output(["docker", "exec", PROJECT+"-orders-1", "python", "-c", script], text=True, timeout=60)
        print("InvenTree add response:", out.strip())

    code, after = api_get("/stock", stage="setup", op="GET /stock")
    record = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "note": "QA500-REPLENISH",
        "before": current,
        "added": to_add,
        "after": after,
        "cola_kept_untouched": True,
    }
    REPLENISH_FILE.write_text(json.dumps(record, indent=2))
    print(f"Replenished {len(to_add)} ingredients (cola kept untouched at {after.get('cola')})")
    return record


def submit_order_and_wait(c, stage, workers):
    # Check if order already exists from a previous run (safe resume)
    existing = BOARD_CACHE.get(c["order_id"], stage=stage, force=True)
    if existing is not None:
        if existing.get("busy"):
            existing = wait_idle_cached(c["order_id"], stage=stage, action="Receive(resume)")
        # Return existing cleanly so caller can Retry if errored
        return existing, ""

    payload = {
        "id": c["order_id"],
        "name": c["name"],
        "phone": c["phone"],
        "address": c["address"],
        "cart": c["cart"],
    }
    code, resp = api_post("/order", payload, stage=stage, concurrency=workers, op="POST /order", order_id=c["order_id"])
    after_ts = time.time()
    if code != 200:
        return None, f"POST /order HTTP {code}: {resp.get('error')}"
    if resp.get("error"):
        return resp, f"POST /order returned error: {resp.get('error')}"
    o = wait_idle_cached(c["order_id"], stage=stage, action="Receive", min_ts=after_ts)
    if not o:
        return None, "Order disappeared from board after Receive"
    if o.get("busy"):
        return o, f"Order stuck busy after Receive: {o.get('busy')}"
    if o.get("error"):
        return o, f"Error after Receive: {o.get('error')}"
    return o, ""


def do_action_and_wait(order_id, action, stage, workers, max_wait=180):
    code, resp = api_post("/action", {"id": order_id, "action": action}, stage=stage, concurrency=workers, op=f"POST /action:{action}", order_id=order_id)
    after_ts = time.time()
    if code != 200:
        return None, code, resp.get("error", "")
    o = wait_idle_cached(order_id, stage=stage, action=action, min_ts=after_ts, max_wait=max_wait)
    if not o:
        return None, code, "Order disappeared from board"
    if o.get("busy"):
        return o, code, f"Stuck busy after {action}: {o.get('busy')}"
    if o.get("error"):
        return o, code, f"Error after {action}: {o.get('error')}"
    return o, code, ""


def build_invalid_order_payload(c):
    t = c["invalid_order_type"]
    base = {
        "id": c["order_id"],
        "name": c["name"],
        "phone": c["phone"],
        "address": c["address"],
        "cart": dict(c["cart"]),
    }
    if t == "empty_cart":
        base["cart"] = {}
    elif t == "unknown_item":
        base["cart"] = {"Nonexistent dish": 1}
    elif t == "zero_quantity_only":
        base["cart"] = {"Chicken biryani": 0}
    elif t == "negative_quantity":
        base["cart"] = {"Chicken biryani": -2}
    elif t == "quantity_over_50":
        base["cart"] = {"Coke": 51}
    elif t == "non_numeric_quantity":
        base["cart"] = {"Coke": "two"}
    elif t == "invalid_phone_short":
        base["phone"] = "12345"
    elif t == "invalid_phone_alpha":
        base["phone"] = "99abc00001"
    elif t == "name_too_short":
        base["name"] = "A"
    elif t == "name_too_long":
        base["name"] = "A" * 65
    elif t == "address_too_short":
        base["address"] = "Hi"
    elif t == "address_too_long":
        base["address"] = "X" * 185
    elif t == "invalid_order_id_format":
        base["id"] = "INVALID-ORDER-123"
    elif t == "missing_order_id":
        base.pop("id")
    elif t == "missing_cart":
        base.pop("cart")
    return base


def verify_order_fields(c, o, errors):
    exp = c["expected"]
    if o["state"] != exp["final_state"]:
        errors.append(f"state={o['state']} expected={exp['final_state']}")
    if o["total"] != c["expected_total"]:
        errors.append(f"total={o['total']} expected={c['expected_total']}")
    if o.get("needs") != c["expected_needs"]:
        errors.append("needs_mismatch")
    if bool(o.get("invoice")) != exp["invoice_created"]:
        errors.append(f"invoice={bool(o.get('invoice'))} expected={exp['invoice_created']}")
    if exp["invoice_created"] and float(o.get("amount") or 0) != c["expected_total"]:
        errors.append(f"invoice_amount={o.get('amount')} expected={c['expected_total']}")
    if exp["invoice_cancelled"] and not o.get("void"):
        errors.append("invoice_not_cancelled")
    if bool(o.get("payment")) != exp["payment_recorded"]:
        errors.append(f"payment={bool(o.get('payment'))} expected={exp['payment_recorded']}")
    if bool(o.get("consumed")) != exp["stock_consumed"]:
        errors.append(f"consumed={bool(o.get('consumed'))} expected={exp['stock_consumed']}")
    if o.get("held"):
        errors.append("reservation_still_held")
    if exp["crm_synced"] and o.get("crm") != exp["final_state"]:
        errors.append(f"crm={o.get('crm')} expected={exp['final_state']}")
    if o.get("error"):
        errors.append(f"order_error={o.get('error')}")
    if o.get("busy"):
        errors.append(f"order_busy={o.get('busy')}")


def drive_to_delivered(c, o, stage, workers, errors):
    # If resuming an order that previously errored on an action (e.g. Prepare HTTP 500), retry it first
    if o.get("error") and not o.get("busy"):
        o2, code, err = do_action_and_wait(c["order_id"], "Retry", stage, workers)
        if err:
            errors.append(f"Retry:{err}")
            return o2 or o
        o = o2
    if o["state"] == "Delivered" and str(o.get("crm") or "").startswith("Pending"):
        o2, code, err = do_action_and_wait(c["order_id"], "Sync CRM", stage, workers)
        if err:
            errors.append(f"Sync CRM:{err}")
            return o2 or o
        o = o2
    for act in ["Confirm", "Prepare", "Ready", "Dispatch", "Collect cash", "Deliver"]:
        if o["state"] == "Delivered":
            break
        if o["state"] == "Review" and act == "Confirm":
            pass
        elif o["state"] == "Confirmed" and act in ("Confirm",):
            continue
        elif o["state"] == "Preparing" and act in ("Confirm", "Prepare"):
            continue
        elif o["state"] == "Ready" and act in ("Confirm", "Prepare", "Ready"):
            continue
        elif o["state"] == "Dispatched" and act in ("Confirm", "Prepare", "Ready", "Dispatch"):
            continue
        elif o["state"] == "Paid" and act in ("Confirm", "Prepare", "Ready", "Dispatch", "Collect cash"):
            continue
        o2, code, err = do_action_and_wait(c["order_id"], act, stage, workers)
        if err:
            errors.append(f"{act}:{err}")
            return o2 or o
        o = o2
        if act == "Confirm":
            if not o.get("held") or not o.get("invoice"):
                errors.append(f"Confirm_post_check:held={o.get('held')},inv={bool(o.get('invoice'))}")
        elif act == "Prepare":
            if not o.get("consumed") or o.get("held"):
                errors.append(f"Prepare_post_check:consumed={o.get('consumed')},held={o.get('held')}")
        elif act == "Dispatch":
            if o.get("driver") not in ("Anu", "Dev", "Meera"):
                errors.append(f"invalid_driver={o.get('driver')}")
    # Feedback
    score = c.get("feedback_score")
    if score and o["state"] == "Delivered" and not o.get("rating"):
        fc, fresp = api_post("/feedback", {"id": c["order_id"], "score": score}, stage=stage, concurrency=workers, op="POST /feedback", order_id=c["order_id"])
        if fc != 200 or fresp.get("rating") != score:
            errors.append(f"feedback_failed:{fc}:{fresp}")
        else:
            o = BOARD_CACHE.get(c["order_id"], stage=stage, force=True) or o
    return o


def run_customer(c, stage, workers):
    t_start = time.time()
    scenario = c["scenario"]
    variant = c["variant"]
    errors = []
    notes = []
    actual_http = 0
    o = None

    while CIRCUIT_OPEN.is_set():
        time.sleep(2)

    try:
        if scenario == "successful_lifecycle":
            o, err = submit_order_and_wait(c, stage, workers)
            if err:
                errors.append(err)
            else:
                o = drive_to_delivered(c, o, stage, workers, errors)
                verify_order_fields(c, o, errors)
                # Verify messages contain Delivered and rating
                mc, msgs = api_post("/messages", {"id": c["order_id"]}, stage=stage, concurrency=workers, op="POST /messages", order_id=c["order_id"])
                if mc == 200 and isinstance(msgs, list):
                    texts = " | ".join(m.get("text", "") for m in msgs)
                    if "Delivered." not in texts:
                        errors.append("missing_delivered_msg")
                    if f"Meal rating: {c['feedback_score']}/5" not in texts:
                        errors.append("missing_feedback_msg")
                else:
                    errors.append(f"messages_fetch_failed:{mc}")
            actual_http = 200

        elif scenario == "cancel_before_confirm":
            o, err = submit_order_and_wait(c, stage, workers)
            if err:
                errors.append(err)
            else:
                if o["state"] == "Review":
                    o2, code, err = do_action_and_wait(c["order_id"], "Cancel", stage, workers)
                    if err:
                        errors.append(f"Cancel:{err}")
                    o = o2 or o
                elif o["state"] == "Cancelled" and str(o.get("crm") or "").startswith("Pending"):
                    o2, code, err = do_action_and_wait(c["order_id"], "Sync CRM", stage, workers)
                    if err:
                        errors.append(f"Sync CRM:{err}")
                    o = o2 or o
                verify_order_fields(c, o, errors)
            actual_http = 200

        elif scenario == "cancel_after_confirm":
            o, err = submit_order_and_wait(c, stage, workers)
            if err:
                errors.append(err)
            else:
                if o["state"] == "Review":
                    o2, code, err = do_action_and_wait(c["order_id"], "Confirm", stage, workers)
                    if err:
                        errors.append(f"Confirm:{err}")
                    o = o2 or o
                if o["state"] == "Confirmed":
                    if not o.get("held") or not o.get("invoice"):
                        errors.append("expected_held_and_invoice_after_confirm")
                    o3, code, err = do_action_and_wait(c["order_id"], "Cancel", stage, workers)
                    if err:
                        errors.append(f"Cancel:{err}")
                    o = o3 or o
                elif o["state"] == "Cancelled" and str(o.get("crm") or "").startswith("Pending"):
                    o3, code, err = do_action_and_wait(c["order_id"], "Sync CRM", stage, workers)
                    if err:
                        errors.append(f"Sync CRM:{err}")
                    o = o3 or o
                verify_order_fields(c, o, errors)
            actual_http = 200

        elif scenario == "insufficient_inventory":
            o, err = submit_order_and_wait(c, stage, workers)
            if err:
                errors.append(err)
            else:
                if o["state"] == "Review":
                    o2, code, err = do_action_and_wait(c["order_id"], "Confirm", stage, workers)
                    if err:
                        errors.append(f"Confirm:{err}")
                    o = o2 or o
                elif o["state"] == "Unavailable" and str(o.get("crm") or "").startswith("Pending"):
                    o2, code, err = do_action_and_wait(c["order_id"], "Sync CRM", stage, workers)
                    if err:
                        errors.append(f"Sync CRM:{err}")
                    o = o2 or o
                verify_order_fields(c, o, errors)
            actual_http = 200

        elif scenario == "invalid_order_or_transition":
            if c.get("invalid_order_type"):
                bad = build_invalid_order_payload(c)
                code, resp = api_post("/order", bad, stage=stage, concurrency=workers, op="POST /order (invalid)", order_id=c["order_id"])
                actual_http = code
                if code != 400:
                    errors.append(f"expected_400_got_{code}:{resp}")
                # Ensure no record created
                existing = BOARD_CACHE.get(c["order_id"], stage=stage, force=True)
                if existing is not None:
                    errors.append("invalid_order_persisted_in_db")
                else:
                    notes.append(f"rejected:{resp.get('error','')}")
            else:
                plan = c["transition_plan"]
                target_state = plan["reach_state"]
                bad_act = plan["bad_action"]
                o, err = submit_order_and_wait(c, stage, workers)
                if err:
                    errors.append(err)
                else:
                    # Advance to target_state
                    path_map = {
                        "Review": [],
                        "Confirmed": ["Confirm"],
                        "Preparing": ["Confirm", "Prepare"],
                        "Delivered": ["Confirm", "Prepare", "Ready", "Dispatch", "Collect cash", "Deliver"],
                    }
                    for act in path_map[target_state]:
                        o2, _, err = do_action_and_wait(c["order_id"], act, stage, workers)
                        if err:
                            errors.append(f"setup_{act}:{err}")
                            o = o2 or o
                            break
                        o = o2
                    if o["state"] == target_state:
                        if bad_act == "invalid_feedback_score":
                            fc, fresp = api_post("/feedback", {"id": c["order_id"], "score": 6}, stage=stage, concurrency=workers, op="POST /feedback (invalid)", order_id=c["order_id"])
                            actual_http = fc
                            if fc != 400:
                                errors.append(f"expected_400_bad_feedback_got_{fc}")
                            # Also test valid feedback afterwards
                            fc2, _ = api_post("/feedback", {"id": c["order_id"], "score": c["feedback_score"]}, stage=stage, concurrency=workers, op="POST /feedback", order_id=c["order_id"])
                            if fc2 != 200:
                                errors.append(f"valid_feedback_failed:{fc2}")
                            notes.append("invalid_score_6_rejected")
                        elif bad_act == "duplicate_feedback":
                            fc1, _ = api_post("/feedback", {"id": c["order_id"], "score": c["feedback_score"]}, stage=stage, concurrency=workers, op="POST /feedback", order_id=c["order_id"])
                            fc2, fresp2 = api_post("/feedback", {"id": c["order_id"], "score": 1}, stage=stage, concurrency=workers, op="POST /feedback (dup)", order_id=c["order_id"])
                            actual_http = fc2
                            if fc1 != 200:
                                errors.append(f"first_feedback_failed:{fc1}")
                            if fc2 != 400:
                                errors.append(f"expected_400_dup_feedback_got_{fc2}")
                            notes.append("duplicate_feedback_rejected")
                        else:
                            bc, bresp = api_post("/action", {"id": c["order_id"], "action": bad_act}, stage=stage, concurrency=workers, op=f"POST /action (invalid:{bad_act})", order_id=c["order_id"])
                            actual_http = bc
                            if bc != 400:
                                errors.append(f"expected_400_invalid_transition_got_{bc}:{bresp}")
                            notes.append(f"rejected:{bresp.get('error','')}")
                            # Finish cleanly to terminal state
                            if target_state in ("Review", "Confirmed"):
                                o2, _, err = do_action_and_wait(c["order_id"], "Cancel", stage, workers)
                                if err:
                                    errors.append(f"cleanup_Cancel:{err}")
                                o = o2 or o
                            elif target_state == "Preparing":
                                o = drive_to_delivered(c, o, stage, workers, errors)
                            elif target_state == "Delivered" and c.get("feedback_score") and not o.get("rating"):
                                fc, fresp = api_post("/feedback", {"id": c["order_id"], "score": c["feedback_score"]}, stage=stage, concurrency=workers, op="POST /feedback", order_id=c["order_id"])
                                if fc != 200:
                                    errors.append(f"feedback_failed:{fc}:{fresp}")
                                else:
                                    o = BOARD_CACHE.get(c["order_id"], stage=stage, force=True) or o
                        verify_order_fields(c, o, errors)

        elif scenario == "duplicate_idempotency":
            payload = {
                "id": c["order_id"], "name": c["name"], "phone": c["phone"],
                "address": c["address"], "cart": c["cart"],
            }
            if variant == "duplicate_order_exact":
                # Submit twice concurrently
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                    f1 = ex.submit(api_post, "/order", payload, stage, workers, "POST /order (dup1)", c["order_id"])
                    f2 = ex.submit(api_post, "/order", payload, stage, workers, "POST /order (dup2)", c["order_id"])
                    (c1, r1), (c2, r2) = f1.result(), f2.result()
                if c1 != 200 or c2 != 200:
                    errors.append(f"dup_order_codes:{c1},{c2}")
                if r1.get("id") != r2.get("id"):
                    errors.append("dup_order_id_mismatch")
                if r1.get("conversation") != r2.get("conversation"):
                    errors.append("dup_order_created_different_conversation")
                notes.append(f"concurrent_dup_same_conv={r1.get('conversation')}")
                o = wait_idle_cached(c["order_id"], stage=stage, action="Receive")
                o = drive_to_delivered(c, o, stage, workers, errors)
                verify_order_fields(c, o, errors)
            elif variant == "duplicate_order_modified_cart":
                o, err = submit_order_and_wait(c, stage, workers)
                if err:
                    errors.append(err)
                else:
                    mod = dict(payload, cart={"Coke": 1}, name="Modified Name")
                    mc, mr = api_post("/order", mod, stage=stage, concurrency=workers, op="POST /order (dup_mod)", order_id=c["order_id"])
                    if mc != 200:
                        errors.append(f"dup_mod_code:{mc}")
                    if mr.get("total") != c["expected_total"] or mr.get("cart") != c["cart"]:
                        errors.append("dup_order_mutated_existing_order")
                    notes.append("modified_dup_ignored_safely")
                    o = drive_to_delivered(c, o, stage, workers, errors)
                    verify_order_fields(c, o, errors)
            else:
                # duplicate_action_while_pending_and_replay
                o, err = submit_order_and_wait(c, stage, workers)
                if err:
                    errors.append(err)
                else:
                    c1, _ = api_post("/action", {"id": c["order_id"], "action": "Confirm"}, stage=stage, concurrency=workers, op="POST /action:Confirm", order_id=c["order_id"])
                    c2, r2 = api_post("/action", {"id": c["order_id"], "action": "Confirm"}, stage=stage, concurrency=workers, op="POST /action:Confirm (dup)", order_id=c["order_id"])
                    if c2 != 400:
                        notes.append(f"second_confirm_returned_{c2}_fast_processing")
                    else:
                        notes.append(f"second_confirm_blocked:{r2.get('error','')}")
                    # Stale /run replay check
                    t0 = time.perf_counter()
                    rr = requests.post(APP_URL + "/run", json={"event": "0" * 48}, timeout=15)
                    record_metric(stage, workers, "POST /run (stale)", rr.status_code, (time.perf_counter() - t0) * 1000, rr.ok, c["order_id"])
                    if rr.status_code != 200 or not rr.json().get("ignored"):
                        errors.append(f"stale_run_not_ignored:{rr.status_code}:{rr.text[:80]}")
                    o = wait_idle_cached(c["order_id"], stage=stage, action="Confirm")
                    o = drive_to_delivered(c, o, stage, workers, errors)
                    verify_order_fields(c, o, errors)
            actual_http = 200

        elif scenario == "integration_failure_recovery":
            # Executed sequentially (workers=1) so pause/unpause affects only this test
            if variant == "webhook_bad_event_and_resend":
                o, err = submit_order_and_wait(c, stage, 1)
                if err:
                    errors.append(err)
                else:
                    # Missing event
                    r_bad = requests.post(APP_URL + "/run", json={"foo": "bar"}, timeout=15)
                    if r_bad.status_code != 400:
                        errors.append(f"missing_event_expected_400_got_{r_bad.status_code}")
                    # Unknown event
                    r_unk = requests.post(APP_URL + "/run", json={"event": "deadbeef" * 6}, timeout=15)
                    if r_unk.status_code != 200 or not r_unk.json().get("ignored"):
                        errors.append(f"unknown_event_not_ignored:{r_unk.status_code}")
                    # Queue Confirm then immediately test Resend
                    api_post("/action", {"id": c["order_id"], "action": "Confirm"}, stage=stage, concurrency=1, op="POST /action:Confirm", order_id=c["order_id"])
                    api_post("/action", {"id": c["order_id"], "action": "Resend"}, stage=stage, concurrency=1, op="POST /action:Resend", order_id=c["order_id"])
                    o = wait_idle_cached(c["order_id"], stage=stage, action="Confirm+Resend")
                    notes.append("bad_run_rejected_and_resend_idempotent")
                    o = drive_to_delivered(c, o, stage, 1, errors)
                    verify_order_fields(c, o, errors)
            elif variant == "crm_outage_recovery":
                o, err = submit_order_and_wait(c, stage, 1)
                if err:
                    errors.append(err)
                else:
                    try:
                        docker_cmd("pause", PROJECT+"-tw-server-1")
                        # Confirm during CRM outage — app should gracefully set crm='Pending · ...' and still Confirm!
                        o2, _, err = do_action_and_wait(c["order_id"], "Confirm", stage, 1, max_wait=90)
                        if err:
                            notes.append(f"crm_outage_confirm_err:{err}")
                        elif o2 and str(o2.get("crm", "")).startswith("Pending"):
                            notes.append(f"crm_graceful_degrade:{o2.get('crm')}")
                        o = o2 or o
                    finally:
                        docker_cmd("unpause", PROJECT+"-tw-server-1")
                        wait_service_healthy("http://127.0.0.1:13000/healthz", timeout=60)
                    # Recover via Sync CRM
                    o3, _, err = do_action_and_wait(c["order_id"], "Sync CRM", stage, 1)
                    if err:
                        errors.append(f"crm_recovery_sync:{err}")
                    else:
                        notes.append(f"crm_recovered:{o3.get('crm')}")
                    o = drive_to_delivered(c, o3 or o, stage, 1, errors)
                    verify_order_fields(c, o, errors)
            elif variant == "stock_outage_recovery":
                o, err = submit_order_and_wait(c, stage, 1)
                if err:
                    errors.append(err)
                else:
                    o, _, err = do_action_and_wait(c["order_id"], "Confirm", stage, 1)
                    if err:
                        errors.append(f"Confirm:{err}")
                    else:
                        try:
                            docker_cmd("pause", PROJECT+"-stock-1")
                            o2, _, err2 = do_action_and_wait(c["order_id"], "Prepare", stage, 1, max_wait=90)
                            notes.append(f"stock_outage_captured:{err2}")
                            o = o2 or o
                        finally:
                            docker_cmd("unpause", PROJECT+"-stock-1")
                            wait_service_healthy("http://127.0.0.1:13003/api/", timeout=60, host_header="127.0.0.1:13003")
                        if o.get("error"):
                            o3, _, err3 = do_action_and_wait(c["order_id"], "Retry", stage, 1, max_wait=90)
                            if err3:
                                errors.append(f"stock_recovery_retry:{err3}")
                            else:
                                notes.append("stock_recovered_via_retry")
                            o = o3 or o
                        o = drive_to_delivered(c, o, stage, 1, errors)
                        verify_order_fields(c, o, errors)
            elif variant == "invoice_outage_recovery":
                o, err = submit_order_and_wait(c, stage, 1)
                if err:
                    errors.append(err)
                else:
                    try:
                        docker_cmd("pause", PROJECT+"-in-app-1")
                        o2, _, err2 = do_action_and_wait(c["order_id"], "Confirm", stage, 1, max_wait=90)
                        notes.append(f"invoice_outage_captured:{err2};held={o2.get('held') if o2 else None}")
                        o = o2 or o
                    finally:
                        docker_cmd("unpause", PROJECT+"-in-app-1")
                        wait_service_healthy("http://127.0.0.1:13002/health", timeout=60)
                    if o.get("error"):
                        o3, _, err3 = do_action_and_wait(c["order_id"], "Retry", stage, 1, max_wait=90)
                        if err3:
                            errors.append(f"invoice_recovery_retry:{err3}")
                        else:
                            notes.append("invoice_recovered_via_retry")
                        o = o3 or o
                    o = drive_to_delivered(c, o, stage, 1, errors)
                    verify_order_fields(c, o, errors)
            actual_http = 200

    except Exception as e:
        errors.append(f"exception:{type(e).__name__}:{e}")

    duration_s = round(time.time() - t_start, 2)
    status = "PASS" if not errors else "FAIL"
    return {
        "customer_id": c["customer_id"],
        "order_id": c["order_id"],
        "correlation_id": c["correlation_id"],
        "stage": stage,
        "scenario": scenario,
        "variant": variant,
        "expected_state": c["expected"]["final_state"],
        "actual_state": (o.get("state") if o else ("Rejected" if scenario == "invalid_order_or_transition" and c.get("invalid_order_type") and actual_http == 400 else "NONE")),
        "status": status,
        "http_status": actual_http,
        "duration_s": duration_s,
        "expected_total": c["expected_total"],
        "actual_total": o.get("total") if o else None,
        "invoice_number": o.get("number") if o else None,
        "invoice_cancelled": bool(o.get("void")) if o else False,
        "payment_recorded": bool(o.get("payment")) if o else False,
        "stock_consumed": bool(o.get("consumed")) if o else False,
        "stock_held": bool(o.get("held")) if o else False,
        "crm_status": o.get("crm") if o else None,
        "conversation_id": o.get("conversation") if o else None,
        "rating": o.get("rating") if o else None,
        "driver": o.get("driver") if o else None,
        "errors": errors,
        "notes": notes,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {}


def save_outputs(state, dataset):
    rows = [state[c["customer_id"]] for c in dataset["customers"] if c["customer_id"] in state]
    counts = Counter(r["status"] for r in rows)
    by_scenario = {}
    for r in rows:
        s = r["scenario"]
        by_scenario.setdefault(s, {"PASS": 0, "FAIL": 0})
        by_scenario[s][r["status"]] += 1

    STATE_FILE.write_text(json.dumps(state, indent=2))
    (OUT_DIR / "test_results.json").write_text(json.dumps({
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "completed": len(rows),
        "total_dataset": len(dataset["customers"]),
        "summary": dict(counts),
        "by_scenario": by_scenario,
        "results": rows,
    }, indent=2))

    with (OUT_DIR / "test_results.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "customer_id", "order_id", "correlation_id", "stage", "scenario", "variant",
            "expected_state", "actual_state", "status", "duration_s", "expected_total",
            "actual_total", "invoice_number", "invoice_cancelled", "payment_recorded",
            "stock_consumed", "stock_held", "crm_status", "conversation_id", "rating",
            "driver", "errors", "notes",
        ])
        for r in rows:
            w.writerow([
                r["customer_id"], r["order_id"], r["correlation_id"], r["stage"],
                r["scenario"], r["variant"], r["expected_state"], r["actual_state"],
                r["status"], r["duration_s"], r["expected_total"], r["actual_total"],
                r["invoice_number"], r["invoice_cancelled"], r["payment_recorded"],
                r["stock_consumed"], r["stock_held"], r["crm_status"], r["conversation_id"],
                r["rating"], r["driver"], "; ".join(r["errors"]), "; ".join(r["notes"]),
            ])

    # Append/write performance metrics
    if METRICS:
        existing_header = PERF_FILE.exists()
        with PERF_FILE.open("a", newline="") as f:
            w = csv.writer(f)
            if not existing_header:
                w.writerow(["ts", "stage", "concurrency", "op", "status", "latency_ms", "ok", "order_id"])
            for m in METRICS:
                w.writerow([m["ts"], m["stage"], m["concurrency"], m["op"], m["status"], m["latency_ms"], m["ok"], m["order_id"]])
        METRICS.clear()


def print_stage_summary(stage, results, elapsed):
    passed = sum(1 for r in results if r["status"] == "PASS")
    failed = sum(1 for r in results if r["status"] == "FAIL")
    waits = [w["wait_ms"] for w in WAIT_TIMES if w["stage"] == stage]
    lats = [m["latency_ms"] for m in METRICS if m["stage"] == stage]
    print(f"\n=== STAGE {stage.upper()} COMPLETE: {passed}/{len(results)} PASS, {failed} FAIL in {elapsed:.1f}s ===", flush=True)
    if waits:
        print(f"  AP workflow wait (ms): avg={sum(waits)/len(waits):.1f} med={median(waits):.1f} p95={pct(waits,95):.1f} p99={pct(waits,99):.1f} (n={len(waits)})", flush=True)
    if lats:
        print(f"  HTTP latency (ms):     avg={sum(lats)/len(lats):.1f} med={median(lats):.1f} p95={pct(lats,95):.1f} p99={pct(lats,99):.1f} (n={len(lats)})", flush=True)
    for r in results:
        if r["status"] == "FAIL":
            print(f"  FAIL {r['customer_id']} ({r['order_id']}) [{r['scenario']}/{r['variant']}]: {r['errors']}", flush=True)


def run_stage(stage, dataset, state, workers, only_failed=False):
    targets = [c for c in dataset["customers"] if c["stage"] == stage]
    if only_failed:
        targets = [c for c in targets if state.get(c["customer_id"], {}).get("status") == "FAIL"]
    else:
        targets = [c for c in targets if state.get(c["customer_id"], {}).get("status") != "PASS"]

    if not targets:
        print(f"Stage {stage}: nothing to run.")
        return []

    # Separate integration_failure_recovery (runs strictly serial!) from normal pipelined workload
    normal = [c for c in targets if c["scenario"] != "integration_failure_recovery"]
    recovery = [c for c in targets if c["scenario"] == "integration_failure_recovery"]

    print(f"\n>>> Starting stage '{stage}': {len(normal)} normal (workers={workers}) + {len(recovery)} recovery (serial)", flush=True)
    STOP_MONITOR.clear()
    mon = threading.Thread(target=monitor_loop, args=(stage, 15), daemon=True)
    mon.start()
    sample_resources(f"{stage}:start")
    t0 = time.time()
    stage_results = []
    done_count = 0

    try:
        if normal:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
                futs = {ex.submit(run_customer, c, stage, workers): c for c in normal}
                for fut in concurrent.futures.as_completed(futs):
                    res = fut.result()
                    state[res["customer_id"]] = res
                    stage_results.append(res)
                    done_count += 1
                    if done_count % 10 == 0 or done_count == len(normal) or res["status"] == "FAIL":
                        print(f"  [{stage}] {done_count}/{len(normal)} {res['status']} {res['customer_id']} {res['scenario']} ({res['duration_s']}s)", flush=True)
                    if done_count % 25 == 0:
                        save_outputs(state, dataset)

        for c in recovery:
            res = run_customer(c, stage, 1)
            state[res["customer_id"]] = res
            stage_results.append(res)
            print(f"  [{stage}:rec] {res['status']} {res['customer_id']} {res['variant']} ({res['duration_s']}s) notes={res['notes']} errs={res['errors']}", flush=True)
            save_outputs(state, dataset)

    finally:
        sample_resources(f"{stage}:end")
        STOP_MONITOR.set()
        mon.join(timeout=5)
        print_stage_summary(stage, stage_results, time.time() - t0)
        save_outputs(state, dataset)

    return stage_results


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--stage", default="smoke", choices=STAGE_ORDER + ["all", "retry-failed"])
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--replenish", action="store_true")
    p.add_argument("--stop-on-fail", action="store_true")
    args = p.parse_args()

    dataset = json.loads((OUT_DIR / "synthetic_customers.json").read_text())
    state = load_state()

    if args.replenish:
        replenish_stock(dataset)

    if args.stage == "retry-failed":
        for st in STAGE_ORDER:
            res = run_stage(st, dataset, state, args.workers, only_failed=True)
            if args.stop_on_fail and any(r["status"] == "FAIL" for r in res):
                sys.exit(1)
    elif args.stage == "all":
        for st in STAGE_ORDER:
            res = run_stage(st, dataset, state, args.workers)
            if args.stop_on_fail and any(r["status"] == "FAIL" for r in res):
                sys.exit(1)
    else:
        res = run_stage(args.stage, dataset, state, args.workers)
        if args.stop_on_fail and any(r["status"] == "FAIL" for r in res):
            sys.exit(1)


if __name__ == "__main__":
    main()
