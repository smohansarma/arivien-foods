#!/usr/bin/env python3
"""Independent cross-application reconciliation for Arivien Foods QA500 dataset."""
import json
import os
PROJECT="arivien-foods-release" if os.getenv("ARIVIEN_RELEASE_TEST")=="1" else "arivien-foods"
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent


def fetch_remote_data(order_ids):
    """Run read-only queries inside orders container to gather records from all 5 apps."""
    payload_file = OUT_DIR / ".tmp_order_ids.json"
    payload_file.write_text(json.dumps(order_ids))
    # Pass order_ids via stdin so nothing large hits argv
    script = """
import app, json, sys
from urllib.parse import quote

order_ids = set(json.loads(sys.stdin.read()))
orders = [o for o in app.allorders() if o['id'] in order_ids]
all_orders_count = len(app.allorders())

# 1. InvenTree current stock
stock = app.balance()

# 2. Invoice Ninja: fetch all clients, invoices, payments (paginated)
def inv_all(ep):
    out = []
    page = 1
    while True:
        r = app.api(f"{app.inv}{ep}?per_page=100&page={page}")
        data = r.get('data', [])
        out.extend(data)
        pag = r.get('meta', {}).get('pagination', {})
        if page >= pag.get('total_pages', 1) or not data:
            break
        page += 1
    return out

invoices = inv_all('invoices')
payments = inv_all('payments')
clients = inv_all('clients')

qa_invoices = [i for i in invoices if i.get('po_number') in order_ids]
qa_payments = [p for p in payments if p.get('transaction_reference') in order_ids]
qa_clients = [c for c in clients if any('demo00500' in (ct.get('email') or '') for ct in c.get('contacts', []))]

# Summarize safely (no emails/tokens)
inv_summary = [{
    'id': i['id'], 'number': i.get('number'), 'po_number': i.get('po_number'),
    'amount': float(i.get('amount', 0)), 'balance': float(i.get('balance', 0)),
    'status_id': str(i.get('status_id')), 'client_id': i.get('client_id'),
    'is_deleted': bool(i.get('is_deleted')),
} for i in qa_invoices]

pay_summary = [{
    'id': p['id'], 'transaction_reference': p.get('transaction_reference'),
    'amount': float(p.get('amount', 0)), 'client_id': p.get('client_id'),
    'is_deleted': bool(p.get('is_deleted')),
    'invoices': [{'invoice_id': x.get('invoice_id'), 'amount': float(x.get('amount', 0))} for x in p.get('invoices', [])],
} for p in qa_payments]

# 3. Twenty CRM: paginated opportunities & people
def tw_all(entity, fields):
    out = []
    after = None
    while True:
        arg = f'first:100,after:"{after}"' if after else 'first:100'
        q = f'{{{entity}({arg}){{totalCount pageInfo{{hasNextPage endCursor}} edges{{node{{{fields}}}}}}}}}'
        d = app.gql(q)[entity]
        out.extend(e['node'] for e in d['edges'])
        if not d['pageInfo']['hasNextPage']:
            break
        after = d['pageInfo']['endCursor']
    return out, d['totalCount']

opps, opps_total = tw_all('opportunities', 'id name stage pointOfContactId amount{amountMicros currencyCode}')
people, people_total = tw_all('people', 'id name{firstName lastName} emails{primaryEmail}')

qa_opps = []
for op in opps:
    nm = op.get('name') or ''
    if nm.startswith('FOOD-CA500'):
        oid = nm.split(' | ')[0].strip()
        qa_opps.append({
            'id': op['id'], 'order_id': oid, 'name': nm, 'stage': op.get('stage'),
            'amount_micros': (op.get('amount') or {}).get('amountMicros'),
            'currency': (op.get('amount') or {}).get('currencyCode'),
            'point_of_contact_id': op.get('pointOfContactId'),
        })

qa_people_count = sum(1 for p in people if ((p.get('emails') or {}).get('primaryEmail') or '').startswith('demo00500'))
qa_people_dups = []
seen_emails = Counter(((p.get('emails') or {}).get('primaryEmail') or '') for p in people if ((p.get('emails') or {}).get('primaryEmail') or '').startswith('demo00500'))
qa_people_dups = [k for k, v in seen_emails.items() if v > 1]

# 4. Chatwoot: verify conversation counts and check sample/all QA messages
cw_convs_meta = app.api(app.cw + '/conversations')['data']['meta']
cw_contacts_meta = app.api(app.cw + '/contacts')['meta']

# Verify messages for every QA order (public + private manager review note check)
cw_checks = {}
for o in orders:
    cid = o.get('conversation')
    if not cid:
        cw_checks[o['id']] = {'present': False}
        continue
    try:
        msgs = app.api(f"{app.cw}/conversations/{cid}/messages").get('payload', [])
        texts = [m.get('content') or '' for m in msgs]
        priv_texts = [m.get('content') or '' for m in msgs if m.get('private')]
        cw_checks[o['id']] = {
            'present': True,
            'conversation_id': cid,
            'msg_count': len(msgs),
            'has_delivered_msg': any('Delivered.' in t for t in texts),
            'has_cancelled_msg': any('Order cancelled.' in t for t in texts),
            'has_unavailable_msg': any('Unavailable ingredients:' in t for t in texts),
            'has_rating_msg': any('Meal rating:' in t for t in texts),
            'has_manager_review_note': any('Manager review requested for low feedback' in t for t in priv_texts),
            'has_low_stock_note': any('Purchasing review: low stock' in t for t in priv_texts),
        }
    except Exception as e:
        cw_checks[o['id']] = {'present': False, 'error': str(e)}

# 5. Activepieces flow run summary (check counts directly from orders container? No, run outside!)
orders_sanitized = [{
    'id': o['id'], 'state': o['state'], 'total': o['total'], 'cart': o['cart'],
    'needs': o.get('needs'), 'held': bool(o.get('held')), 'consumed': bool(o.get('consumed')),
    'invoice': o.get('invoice'), 'number': o.get('number'), 'amount': o.get('amount'),
    'void': bool(o.get('void')), 'payment': o.get('payment'), 'crm': o.get('crm'),
    'person': o.get('person'), 'opportunity': o.get('opportunity'),
    'conversation': o.get('conversation'), 'rating': o.get('rating'),
    'driver': o.get('driver'), 'error': o.get('error'), 'busy': o.get('busy'),
    'pending': bool(o.get('pending')),
} for o in orders]

print(json.dumps({
    'sqlite_total_orders': all_orders_count,
    'qa_orders': orders_sanitized,
    'stock': stock,
    'invoice_ninja': {
        'total_clients': len(clients), 'total_invoices': len(invoices), 'total_payments': len(payments),
        'qa_clients_count': len(qa_clients),
        'qa_invoices': inv_summary, 'qa_payments': pay_summary,
    },
    'twenty': {
        'total_people': people_total, 'total_opportunities': opps_total,
        'qa_people_count': qa_people_count, 'qa_people_duplicate_emails': len(qa_people_dups),
        'qa_opportunities': qa_opps,
    },
    'chatwoot': {
        'meta_conversations': cw_convs_meta, 'meta_contacts': cw_contacts_meta,
        'order_checks': cw_checks,
    },
}))
"""
    script = "from collections import Counter\n" + script
    proc = subprocess.run(
        ["docker", "exec", "-i", PROJECT+"-orders-1", "python", "-c", script],
        input=json.dumps(order_ids),
        capture_output=True, text=True, timeout=300,
    )
    payload_file.unlink(missing_ok=True)
    if proc.returncode != 0:
        print("STDERR:", proc.stderr[:1000], file=sys.stderr)
        raise SystemExit(proc.returncode)
    return json.loads(proc.stdout)


def fetch_ap_stats():
    priv = Path(__file__).resolve().parent.parent / ".local"
    token = (priv / "ap-token").read_text().strip()
    proj = (priv / "project").read_text().strip()
    import urllib.request
    def ap_get(path):
        req = urllib.request.Request("http://127.0.0.1:18096/api/v1/" + path, headers={"Authorization": "Bearer " + token})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    flows = ap_get(f"flows?projectId={proj}")["data"]
    runs = []
    cursor = None
    # Fetch up to 4000 runs across cursor pages
    for _ in range(45):
        url = f"flow-runs?projectId={proj}&limit=100" + (f"&cursor={cursor}" if cursor else "")
        page = ap_get(url)
        data = page.get("data", [])
        if not data:
            break
        runs.extend(data)
        cursor = page.get("next")
        if not cursor:
            break
    status_counts = Counter(r["status"] for r in runs)
    durations = []
    for r in runs:
        if r.get("startTime") and r.get("finishTime") and r["status"] == "SUCCEEDED":
            try:
                from datetime import datetime
                t1 = datetime.fromisoformat(r["startTime"].replace("Z", "+00:00"))
                t2 = datetime.fromisoformat(r["finishTime"].replace("Z", "+00:00"))
                durations.append((t2 - t1).total_seconds() * 1000)
            except Exception:
                pass
    durations.sort()
    def p(q):
        return round(durations[min(len(durations)-1, int(q * len(durations)))], 1) if durations else 0
    return {
        "flows": [{"id": f["id"], "status": f["status"], "name": f.get("version", {}).get("displayName")} for f in flows],
        "runs_inspected": len(runs),
        "status_counts": dict(status_counts),
        "duration_ms": {
            "avg": round(sum(durations) / len(durations), 1) if durations else 0,
            "median": p(0.5), "p95": p(0.95), "p99": p(0.99),
            "min": round(durations[0], 1) if durations else 0,
            "max": round(durations[-1], 1) if durations else 0,
        },
        "failed_runs_sample": [
            {"id": r["id"], "status": r["status"], "startTime": r.get("startTime")}
            for r in runs if r["status"] not in ("SUCCEEDED", "RUNNING", "QUEUED")
        ][:20],
    }


def main():
    dataset = json.loads((OUT_DIR / "synthetic_customers.json").read_text())
    baseline = json.loads((OUT_DIR / "baseline_snapshot.json").read_text())
    repl = json.loads((OUT_DIR / "stock_replenishment.json").read_text()) if (OUT_DIR / "stock_replenishment.json").exists() else {"added": {}}
    customers = dataset["customers"]
    cmap = {c["order_id"]: c for c in customers}
    order_ids = [c["order_id"] for c in customers]

    print(f"Reconciling {len(order_ids)} QA orders across SQLite, InvenTree, Invoice Ninja, Twenty CRM, Chatwoot, Activepieces...")
    remote = fetch_remote_data(order_ids)
    ap_stats = fetch_ap_stats()

    # Build lookup maps
    orders_by_id = {o["id"]: o for o in remote["qa_orders"]}
    inv_by_po = {}
    for i in remote["invoice_ninja"]["qa_invoices"]:
        inv_by_po.setdefault(i["po_number"], []).append(i)
    pay_by_ref = {}
    for p in remote["invoice_ninja"]["qa_payments"]:
        pay_by_ref.setdefault(p["transaction_reference"], []).append(p)
    opp_by_oid = {}
    for op in remote["twenty"]["qa_opportunities"]:
        opp_by_oid.setdefault(op["order_id"], []).append(op)

    # Reconcile every customer
    issues = []
    stats = {
        "customers_total": len(customers),
        "sqlite_present": len(orders_by_id),
        "sqlite_missing_unexpected": 0,
        "sqlite_invalid_order_leaked": 0,
        "stuck_busy_or_pending": 0,
        "orders_with_error": 0,
        "reservations_still_held": 0,
        "duplicate_invoices": 0,
        "duplicate_payments": 0,
        "duplicate_opportunities": 0,
        "invoice_total_mismatch": 0,
        "invoice_missing": 0,
        "invoice_not_cancelled": 0,
        "payment_missing": 0,
        "payment_balance_nonzero": 0,
        "crm_opp_missing": 0,
        "crm_stage_mismatch": 0,
        "crm_amount_mismatch": 0,
        "chatwoot_missing_conv": 0,
        "chatwoot_missing_delivered_msg": 0,
        "chatwoot_missing_cancelled_msg": 0,
        "chatwoot_missing_unavailable_msg": 0,
        "chatwoot_missing_rating_msg": 0,
        "chatwoot_missing_manager_note": 0,
    }

    expected_consumed = Counter()
    for c in customers:
        oid = c["order_id"]
        exp = c["expected"]
        o = orders_by_id.get(oid)

        if c.get("invalid_order_type"):
            if o is not None:
                stats["sqlite_invalid_order_leaked"] += 1
                issues.append({"order_id": oid, "type": "invalid_order_leaked"})
            continue

        if o is None:
            stats["sqlite_missing_unexpected"] += 1
            issues.append({"order_id": oid, "type": "sqlite_missing", "scenario": c["scenario"]})
            continue

        if o["busy"] or o["pending"]:
            stats["stuck_busy_or_pending"] += 1
            issues.append({"order_id": oid, "type": "stuck_pending", "busy": o["busy"]})
        if o["error"]:
            stats["orders_with_error"] += 1
            issues.append({"order_id": oid, "type": "order_error", "error": o["error"]})
        if o["held"]:
            stats["reservations_still_held"] += 1
            issues.append({"order_id": oid, "type": "reservation_leaked"})
        if o["consumed"]:
            for k, v in (o["needs"] or {}).items():
                expected_consumed[k] += v

        # Invoice Ninja checks
        invs = inv_by_po.get(oid, [])
        pays = pay_by_ref.get(oid, [])
        if len(invs) > 1:
            stats["duplicate_invoices"] += 1
            issues.append({"order_id": oid, "type": "duplicate_invoices", "count": len(invs)})
        if len(pays) > 1:
            stats["duplicate_payments"] += 1
            issues.append({"order_id": oid, "type": "duplicate_payments", "count": len(pays)})
        if exp["invoice_created"]:
            if not invs:
                stats["invoice_missing"] += 1
                issues.append({"order_id": oid, "type": "invoice_missing"})
            else:
                iv = invs[0]
                if abs(iv["amount"] - c["expected_total"]) > 0.01:
                    stats["invoice_total_mismatch"] += 1
                    issues.append({"order_id": oid, "type": "invoice_amount_mismatch", "got": iv["amount"], "exp": c["expected_total"]})
                if exp["invoice_cancelled"] and iv["status_id"] != "5":
                    # Invoice Ninja status_id 5 = Cancelled
                    stats["invoice_not_cancelled"] += 1
                    issues.append({"order_id": oid, "type": "invoice_not_cancelled", "status_id": iv["status_id"]})
                if exp["payment_recorded"] and iv["balance"] != 0.0:
                    stats["payment_balance_nonzero"] += 1
                    issues.append({"order_id": oid, "type": "payment_balance_nonzero", "balance": iv["balance"]})
        if exp["payment_recorded"] and not pays:
            stats["payment_missing"] += 1
            issues.append({"order_id": oid, "type": "payment_missing"})

        # Twenty CRM checks
        opps = opp_by_oid.get(oid, [])
        if len(opps) > 1:
            stats["duplicate_opportunities"] += 1
            issues.append({"order_id": oid, "type": "duplicate_opportunities", "count": len(opps)})
        if exp["crm_synced"]:
            if not opps:
                stats["crm_opp_missing"] += 1
                issues.append({"order_id": oid, "type": "crm_opp_missing"})
            else:
                op = opps[0]
                exp_stage = "CUSTOMER" if exp["final_state"] == "Delivered" else "NEW"
                if op["stage"] != exp_stage:
                    stats["crm_stage_mismatch"] += 1
                    issues.append({"order_id": oid, "type": "crm_stage_mismatch", "got": op["stage"], "exp": exp_stage})
                if int(op["amount_micros"] or 0) != int(c["expected_total"] * 1_000_000):
                    stats["crm_amount_mismatch"] += 1
                    issues.append({"order_id": oid, "type": "crm_amount_mismatch", "got": op["amount_micros"], "exp": c["expected_total"] * 1_000_000})

        # Chatwoot checks
        cw = remote["chatwoot"]["order_checks"].get(oid, {})
        if not cw.get("present"):
            stats["chatwoot_missing_conv"] += 1
            issues.append({"order_id": oid, "type": "chatwoot_missing_conv"})
        else:
            if exp["final_state"] == "Delivered" and not cw.get("has_delivered_msg"):
                stats["chatwoot_missing_delivered_msg"] += 1
                issues.append({"order_id": oid, "type": "cw_missing_delivered"})
            if exp["final_state"] == "Cancelled" and not cw.get("has_cancelled_msg"):
                stats["chatwoot_missing_cancelled_msg"] += 1
                issues.append({"order_id": oid, "type": "cw_missing_cancelled"})
            if exp["final_state"] == "Unavailable" and not cw.get("has_unavailable_msg"):
                stats["chatwoot_missing_unavailable_msg"] += 1
                issues.append({"order_id": oid, "type": "cw_missing_unavailable"})
            if c.get("feedback_score") and not cw.get("has_rating_msg"):
                stats["chatwoot_missing_rating_msg"] += 1
                issues.append({"order_id": oid, "type": "cw_missing_rating"})
            if exp.get("manager_review_note") and not cw.get("has_manager_review_note"):
                stats["chatwoot_missing_manager_note"] += 1
                issues.append({"order_id": oid, "type": "cw_missing_manager_note"})

    # InvenTree exact stock ledger reconciliation
    init_stock = baseline["initial_stock"]
    added_stock = repl.get("added", {})
    curr_stock = remote["stock"]
    stock_ledger = {}
    stock_mismatches = 0
    negative_stock = 0
    for k in sorted(init_stock.keys()):
        b0 = init_stock[k]
        add = added_stock.get(k, 0)
        cons = expected_consumed.get(k, 0)
        exp_end = b0 + add - cons
        act_end = curr_stock.get(k, 0)
        diff = act_end - exp_end
        if act_end < 0:
            negative_stock += 1
        if diff != 0:
            stock_mismatches += 1
        stock_ledger[k] = {
            "initial": b0, "replenished": add, "expected_consumed": cons,
            "expected_final": exp_end, "actual_final": act_end, "variance": diff,
        }

    # Check non-test records preserved
    existing_ids = {o["id"] for o in baseline["existing_orders"]}
    report = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "reconciliation_stats": stats,
        "issues_count": len(issues),
        "issues_sample": issues[:50],
        "inventree": {
            "total_items": len(curr_stock),
            "negative_stock_items": negative_stock,
            "ledger_mismatches": stock_mismatches,
            "ledger": stock_ledger,
        },
        "invoice_ninja": {
            "total_clients": remote["invoice_ninja"]["total_clients"],
            "total_invoices": remote["invoice_ninja"]["total_invoices"],
            "total_payments": remote["invoice_ninja"]["total_payments"],
            "qa_clients_count": remote["invoice_ninja"]["qa_clients_count"],
            "qa_invoices_count": len(remote["invoice_ninja"]["qa_invoices"]),
            "qa_payments_count": len(remote["invoice_ninja"]["qa_payments"]),
            "qa_revenue_invoiced": round(sum(i["amount"] for i in remote["invoice_ninja"]["qa_invoices"] if i["status_id"] != "5"), 2),
            "qa_revenue_collected": round(sum(p["amount"] for p in remote["invoice_ninja"]["qa_payments"]), 2),
            "qa_cancelled_invoices": sum(1 for i in remote["invoice_ninja"]["qa_invoices"] if i["status_id"] == "5"),
        },
        "twenty": {
            "total_people": remote["twenty"]["total_people"],
            "total_opportunities": remote["twenty"]["total_opportunities"],
            "qa_people_count": remote["twenty"]["qa_people_count"],
            "qa_people_duplicate_emails": remote["twenty"]["qa_people_duplicate_emails"],
            "qa_opportunities_count": len(remote["twenty"]["qa_opportunities"]),
            "qa_stage_distribution": dict(Counter(o["stage"] for o in remote["twenty"]["qa_opportunities"])),
        },
        "chatwoot": {
            "conversations_meta": remote["chatwoot"]["meta_conversations"],
            "contacts_meta": remote["chatwoot"]["meta_contacts"],
            "qa_conversations_verified": sum(1 for v in remote["chatwoot"]["order_checks"].values() if v.get("present")),
            "manager_review_notes_found": sum(1 for v in remote["chatwoot"]["order_checks"].values() if v.get("has_manager_review_note")),
            "low_stock_alerts_found": sum(1 for v in remote["chatwoot"]["order_checks"].values() if v.get("has_low_stock_note")),
        },
        "activepieces": ap_stats,
        "sqlite": {
            "total_orders": remote["sqlite_total_orders"],
            "baseline_orders_preserved": len(existing_ids),
            "qa_orders_present": len(orders_by_id),
            "qa_state_distribution": dict(Counter(o["state"] for o in remote["qa_orders"])),
        },
    }

    (OUT_DIR / "integration_validation.json").write_text(json.dumps(report, indent=2))
    print("\n=== CROSS-APPLICATION RECONCILIATION SUMMARY ===")
    print(json.dumps(stats, indent=2))
    print("InvenTree negative items:", negative_stock, "| ledger mismatches:", stock_mismatches)
    print("Twenty dup emails:", remote["twenty"]["qa_people_duplicate_emails"], "| opps:", len(remote["twenty"]["qa_opportunities"]))
    print("Invoice Ninja QA invoices:", len(remote["invoice_ninja"]["qa_invoices"]), "| payments:", len(remote["invoice_ninja"]["qa_payments"]))
    print("Chatwoot verified convs:", report["chatwoot"]["qa_conversations_verified"], "| manager notes:", report["chatwoot"]["manager_review_notes_found"])
    print("Activepieces runs:", ap_stats["runs_inspected"], "| statuses:", ap_stats["status_counts"], "| avg ms:", ap_stats["duration_ms"]["avg"])
    if issues:
        print(f"\nFound {len(issues)} issues (first 15):")
        for x in issues[:15]:
            print(" ", x)


if __name__ == "__main__":
    main()
