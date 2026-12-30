#!/usr/bin/env python3
"""Generate exactly 500 reproducible synthetic customers and test cases for Arivien Foods QA."""
import csv
import json
import random
from collections import Counter
from pathlib import Path

SEED = 20261230
OUT_DIR = Path(__file__).resolve().parent
APP_DIR = OUT_DIR.parent
MENU = json.loads((APP_DIR / "menu.json").read_text()) if (APP_DIR / "menu.json").exists() else json.loads((APP_DIR / "app" / "menu.json").read_text())
DELIVERY_FEE = 30

FIRST_NAMES = [
    "Aarav", "Vivaan", "Aditya", "Vihaan", "Arjun", "Sai", "Reyansh", "Ayaan", "Krishna", "Ishaan",
    "Shaurya", "Atharv", "Advik", "Pranav", "Kabir", "Rohan", "Karthik", "Nikhil", "Siddharth", "Varun",
    "Ananya", "Diya", "Aadhya", "Saanvi", "Kiara", "Myra", "Meera", "Priya", "Kavya", "Divya",
    "Sneha", "Neha", "Pooja", "Riya", "Shreya", "Tanvi", "Ishita", "Nandini", "Lakshmi", "Deepika",
    "Maya", "Zoya", "Elena", "Lucas", "Liam", "Noah", "Ethan", "Oliver", "Aria", "Hannah",
]
LAST_NAMES = [
    "Sharma", "Verma", "Patel", "Nair", "Reddy", "Iyer", "Rao", "Gupta", "Mehta", "Joshi",
    "Kulkarni", "Desai", "Menon", "Pillai", "Subramanian", "Krishnan", "Bhat", "Hegde", "Kapoor", "Malhotra",
    "Singh", "Kumar", "Choudhary", "Banerjee", "Chatterjee", "Sen", "Bose", "Dutta", "Das", "Mishra",
    "Pandey", "Tiwari", "Agarwal", "Jain", "Shah", "Shetty", "Kamath", "Gowda", "Fernandes", "DSouza",
    "Thomas", "Joseph", "Mathew", "George", "Khan", "Siddiqui", "Ansari", "Qureshi", "Bansal", "Mittal",
]
STREETS = [
    "QA Test Lane", "Demo Residency Road", "Sample Market Street", "Synthetic Park Avenue",
    "Validation Cross", "Mock Garden Way", "Fixture Boulevard", "Sandbox Court",
]
AREAS = [
    "Indiranagar Test", "Koramangala Demo", "Jayanagar Sample", "Whitefield QA",
    "Malleshwaram Mock", "HSR Synthetic", "BTM Fixture", "JP Nagar Sandbox",
]

# Regular items for successful/cancel/duplicate/failure orders (keeps Coke qty modest for valid orders)
FOOD_ITEMS = [k for k in MENU.keys() if k != "Coke"]
ALL_ITEMS = list(MENU.keys())

# Stage allocation counts per scenario (total = 5 + 20 + 50 + 100 + 325 = 500)
STAGE_PLAN = [
    ("smoke", {
        "successful_lifecycle": 2,
        "cancel_before_confirm": 1,
        "cancel_after_confirm": 1,
        "insufficient_inventory": 1,
        "invalid_order_or_transition": 0,
        "duplicate_idempotency": 0,
        "integration_failure_recovery": 0,
    }),
    ("integration", {
        "successful_lifecycle": 12,
        "cancel_before_confirm": 2,
        "cancel_after_confirm": 2,
        "insufficient_inventory": 1,
        "invalid_order_or_transition": 2,
        "duplicate_idempotency": 1,
        "integration_failure_recovery": 0,
    }),
    ("baseline", {
        "successful_lifecycle": 30,
        "cancel_before_confirm": 5,
        "cancel_after_confirm": 4,
        "insufficient_inventory": 4,
        "invalid_order_or_transition": 3,
        "duplicate_idempotency": 2,
        "integration_failure_recovery": 2,
    }),
    ("moderate", {
        "successful_lifecycle": 60,
        "cancel_before_confirm": 10,
        "cancel_after_confirm": 8,
        "insufficient_inventory": 8,
        "invalid_order_or_transition": 6,
        "duplicate_idempotency": 4,
        "integration_failure_recovery": 4,
    }),
    ("full", {
        "successful_lifecycle": 196,
        "cancel_before_confirm": 32,
        "cancel_after_confirm": 25,
        "insufficient_inventory": 26,
        "invalid_order_or_transition": 19,
        "duplicate_idempotency": 13,
        "integration_failure_recovery": 14,
    }),
]

INVALID_ORDER_VARIANTS = [
    "empty_cart",
    "unknown_item",
    "zero_quantity_only",
    "negative_quantity",
    "quantity_over_50",
    "non_numeric_quantity",
    "invalid_phone_short",
    "invalid_phone_alpha",
    "name_too_short",
    "name_too_long",
    "address_too_short",
    "address_too_long",
    "invalid_order_id_format",
    "missing_order_id",
    "missing_cart",
]

INVALID_TRANSITION_VARIANTS = [
    ("Review", "Deliver"),
    ("Review", "Dispatch"),
    ("Review", "Prepare"),
    ("Review", "Ready"),
    ("Review", "Collect cash"),
    ("Review", "Receive"),
    ("Review", "UnknownAction"),
    ("Confirmed", "Deliver"),
    ("Confirmed", "Dispatch"),
    ("Confirmed", "Collect cash"),
    ("Preparing", "Cancel"),
    ("Preparing", "Confirm"),
    ("Delivered", "Cancel"),
    ("Delivered", "invalid_feedback_score"),
    ("Delivered", "duplicate_feedback"),
]

DUPLICATE_VARIANTS = [
    "duplicate_order_exact",
    "duplicate_order_exact",
    "duplicate_order_exact",
    "duplicate_order_exact",
    "duplicate_order_exact",
    "duplicate_order_exact",
    "duplicate_order_exact",
    "duplicate_order_exact",
    "duplicate_order_exact",
    "duplicate_order_exact",
    "duplicate_order_modified_cart",
    "duplicate_order_modified_cart",
    "duplicate_order_modified_cart",
    "duplicate_order_modified_cart",
    "duplicate_order_modified_cart",
    "duplicate_action_while_pending_and_replay",
    "duplicate_action_while_pending_and_replay",
    "duplicate_action_while_pending_and_replay",
    "duplicate_action_while_pending_and_replay",
    "duplicate_action_while_pending_and_replay",
]

RECOVERY_VARIANTS = [
    "crm_outage_recovery",
    "crm_outage_recovery",
    "crm_outage_recovery",
    "crm_outage_recovery",
    "crm_outage_recovery",
    "crm_outage_recovery",
    "crm_outage_recovery",
    "crm_outage_recovery",
    "stock_outage_recovery",
    "stock_outage_recovery",
    "stock_outage_recovery",
    "stock_outage_recovery",
    "invoice_outage_recovery",
    "invoice_outage_recovery",
    "invoice_outage_recovery",
    "invoice_outage_recovery",
    "webhook_bad_event_and_resend",
    "webhook_bad_event_and_resend",
    "webhook_bad_event_and_resend",
    "webhook_bad_event_and_resend",
]

# Items that can be requested at high valid qty (<=50) to reliably exceed stock
# We keep Coke at its real low stock (18) during insufficient_inventory wave,
# and also vary across Paneer pulao/Mint raita/Filter coffee/Chicken biryani when safe.
SHORTAGE_CARTS = [
    {"Coke": 25},
    {"Coke": 30},
    {"Coke": 40},
    {"Coke": 50},
    {"Coke": 20},
]


def calc_needs(cart):
    needs = {}
    for item, qty in cart.items():
        if item in MENU and isinstance(qty, int) and qty > 0:
            for ing, amt in MENU[item]["recipe"].items():
                needs[ing] = needs.get(ing, 0) + amt * qty
    return needs


def calc_total(cart):
    if not cart or any(k not in MENU or not isinstance(v, int) or v < 1 for k, v in cart.items()):
        return 0
    return DELIVERY_FEE + sum(MENU[k]["price"] * v for k, v in cart.items())


def random_cart(rng, allow_coke=True):
    pool = ALL_ITEMS if allow_coke else FOOD_ITEMS
    k = rng.choices([1, 2, 3], weights=[40, 40, 20])[0]
    chosen = rng.sample(pool, k=k)
    cart = {}
    for item in chosen:
        if item == "Coke":
            cart[item] = rng.choices([1, 2], weights=[75, 25])[0]
        else:
            cart[item] = rng.choices([1, 2, 3], weights=[60, 30, 10])[0]
    return cart


def main():
    rng = random.Random(SEED)

    # Generate 500 unique fictional names
    all_names = [f"{fn} {ln}" for fn in FIRST_NAMES for ln in LAST_NAMES]
    rng.shuffle(all_names)
    assert len(all_names) >= 500
    unique_names = all_names[:500]

    # Build ordered list of (stage, scenario) entries
    entries = []
    for stage, counts in STAGE_PLAN:
        stage_items = []
        for scenario, count in counts.items():
            stage_items.extend([(stage, scenario)] * count)
        # Keep smoke deterministic: first two successful, then cancel_before, cancel_after, insufficient
        if stage != "smoke":
            rng.shuffle(stage_items)
        entries.extend(stage_items)

    assert len(entries) == 500, len(entries)

    # Prepare variant queues
    invalid_variants = (
        [("invalid_order", v) for v in INVALID_ORDER_VARIANTS]
        + [("invalid_transition", v) for v in INVALID_TRANSITION_VARIANTS]
    )
    rng.shuffle(invalid_variants)
    dup_variants = list(DUPLICATE_VARIANTS)
    rng.shuffle(dup_variants)
    rec_variants = list(RECOVERY_VARIANTS)
    rng.shuffle(rec_variants)

    # Track low-rating assignment (30 low ratings across 300 successful orders: 15x rating 1, 15x rating 2)
    low_rating_pool = [1] * 15 + [2] * 15 + [3] * 60 + [4] * 100 + [5] * 110
    rng.shuffle(low_rating_pool)
    # Guarantee smoke stage has one 5 and one 2
    smoke_ratings = [5, 2]
    # Remove one 5 and one 2 from pool
    low_rating_pool.remove(5)
    low_rating_pool.remove(2)
    ratings_iter = iter(smoke_ratings + low_rating_pool)

    inv_idx = 0
    dup_idx = 0
    rec_idx = 0
    short_idx = 0

    customers = []
    for idx, (stage, scenario) in enumerate(entries, start=1):
        cid = f"QA500-CUST-{idx:04d}"
        order_id = f"FOOD-CA500{idx:05X}"
        corr_id = f"CORR-QA500-{idx:04d}"
        name = unique_names[idx - 1]
        phone = f"00500{idx:05d}"  # 10 digits, non-contactable 00-prefix
        email = f"qa500.{idx:04d}@example.test"
        app_email = f"demo{phone}@example.test"
        address = f"{rng.randint(1, 240)} {rng.choice(STREETS)}, Block {rng.choice('ABCDEF')}, {rng.choice(AREAS)} ({cid})"

        variant = scenario
        expected_state = None
        expected_http = 200
        expected_invoice = False
        expected_invoice_cancelled = False
        expected_payment = False
        expected_stock_consumed = False
        expected_crm_synced = False
        expected_chat_manager_note = False
        feedback_score = None
        invalid_payload = None
        transition_plan = None

        # Choose cart (note: for valid orders allow Coke only after insufficient wave or in modest qty)
        if scenario == "insufficient_inventory":
            # Guaranteed shortage using Coke qty > remaining stock (we keep Coke reserved for shortage test!)
            cart = dict(SHORTAGE_CARTS[short_idx % len(SHORTAGE_CARTS)])
            # Optional extra item on half of shortage orders to test mixed-cart atomic rejection
            if short_idx % 2 == 1:
                extra = rng.choice(FOOD_ITEMS)
                cart[extra] = 1
            short_idx += 1
            expected_state = "Unavailable"
            expected_crm_synced = True
            variant = "insufficient_stock_cola"
        elif scenario == "successful_lifecycle":
            # Avoid Coke in successful orders? Better: test Coke in ~20% of successful orders!
            # Runner runs insufficient_inventory wave BEFORE topping up Coke for full run OR
            # uses exact stock tracking (top up Coke by exact needed amount AFTER shortage wave).
            cart = random_cart(rng, allow_coke=(idx % 5 == 0))
            feedback_score = next(ratings_iter)
            expected_state = "Delivered"
            expected_invoice = True
            expected_payment = True
            expected_stock_consumed = True
            expected_crm_synced = True
            expected_chat_manager_note = feedback_score <= 2
        elif scenario == "cancel_before_confirm":
            cart = random_cart(rng, allow_coke=False)
            expected_state = "Cancelled"
            expected_crm_synced = True
        elif scenario == "cancel_after_confirm":
            cart = random_cart(rng, allow_coke=False)
            expected_state = "Cancelled"
            expected_invoice = True
            expected_invoice_cancelled = True
            expected_crm_synced = True
        elif scenario == "invalid_order_or_transition":
            kind, spec = invalid_variants[inv_idx]
            inv_idx += 1
            if kind == "invalid_order":
                variant = f"invalid_order:{spec}"
                cart = random_cart(rng, allow_coke=False)
                expected_state = "Rejected"
                expected_http = 400
                invalid_payload = spec
            else:
                from_state, bad_action = spec
                variant = f"invalid_transition:{from_state}->{bad_action}"
                cart = random_cart(rng, allow_coke=False)
                transition_plan = {"reach_state": from_state, "bad_action": bad_action}
                if from_state == "Delivered":
                    expected_state = "Delivered"
                    expected_invoice = True
                    expected_payment = True
                    expected_stock_consumed = True
                    expected_crm_synced = True
                    feedback_score = 4
                elif from_state == "Preparing":
                    expected_state = "Delivered"
                    expected_invoice = True
                    expected_payment = True
                    expected_stock_consumed = True
                    expected_crm_synced = True
                    feedback_score = 5
                elif from_state in ("Review", "Confirmed"):
                    expected_state = "Cancelled"
                    expected_invoice = from_state == "Confirmed"
                    expected_invoice_cancelled = from_state == "Confirmed"
                    expected_crm_synced = True
                expected_http = 400  # for the illegal transition call
        elif scenario == "duplicate_idempotency":
            variant = dup_variants[dup_idx]
            dup_idx += 1
            cart = random_cart(rng, allow_coke=False)
            feedback_score = rng.choice([3, 4, 5])
            expected_state = "Delivered"
            expected_invoice = True
            expected_payment = True
            expected_stock_consumed = True
            expected_crm_synced = True
        elif scenario == "integration_failure_recovery":
            variant = rec_variants[rec_idx]
            rec_idx += 1
            cart = random_cart(rng, allow_coke=False)
            feedback_score = rng.choice([3, 4, 5])
            expected_state = "Delivered"
            expected_invoice = True
            expected_payment = True
            expected_stock_consumed = True
            expected_crm_synced = True

        needs = calc_needs(cart) if scenario != "invalid_order_or_transition" or invalid_payload is None else {}
        total = calc_total(cart) if scenario != "invalid_order_or_transition" or invalid_payload is None else 0

        rec = {
            "seq": idx,
            "customer_id": cid,
            "order_id": order_id,
            "correlation_id": corr_id,
            "stage": stage,
            "scenario": scenario,
            "variant": variant,
            "name": name,
            "phone": phone,
            "email": email,
            "app_derived_email": app_email,
            "address": address,
            "cart": cart,
            "expected_needs": needs,
            "expected_total": total,
            "delivery_fee": DELIVERY_FEE,
            "feedback_score": feedback_score,
            "invalid_order_type": invalid_payload,
            "transition_plan": transition_plan,
            "expected": {
                "final_state": expected_state,
                "http_status_target": expected_http,
                "invoice_created": expected_invoice,
                "invoice_cancelled": expected_invoice_cancelled,
                "payment_recorded": expected_payment,
                "stock_consumed": expected_stock_consumed,
                "crm_synced": expected_crm_synced,
                "manager_review_note": expected_chat_manager_note,
                "zero_duplicates": True,
            },
        }
        customers.append(rec)

    assert len(customers) == 500
    assert len({c["customer_id"] for c in customers}) == 500
    assert len({c["order_id"] for c in customers}) == 500
    assert len({c["phone"] for c in customers}) == 500
    assert len({c["email"] for c in customers}) == 500
    assert len({c["name"] for c in customers}) == 500
    assert len({c["correlation_id"] for c in customers}) == 500

    # Calculate total ingredient consumption across all orders that consume stock
    total_consumption = Counter()
    coke_consuming = 0
    for c in customers:
        if c["expected"]["stock_consumed"]:
            for ing, amt in c["expected_needs"].items():
                total_consumption[ing] += amt
            if "cola" in c["expected_needs"]:
                coke_consuming += c["expected_needs"]["cola"]

    dataset = {
        "meta": {
            "seed": SEED,
            "total_customers": len(customers),
            "delivery_fee": DELIVERY_FEE,
            "scenario_counts": dict(Counter(c["scenario"] for c in customers)),
            "stage_counts": dict(Counter(c["stage"] for c in customers)),
            "total_expected_consumption": dict(sorted(total_consumption.items())),
            "coke_consuming_total": coke_consuming,
            "low_feedback_orders": sum(1 for c in customers if c["expected"]["manager_review_note"]),
            "email_note": "app.py derives customer email from 10-digit phone as demo<phone>@example.test (RFC 2606 .test domain). Non-contactable 00-prefix phone identifiers are used.",
        },
        "customers": customers,
    }

    (OUT_DIR / "synthetic_customers.json").write_text(json.dumps(dataset, indent=2))

    # Write test_cases.csv
    with (OUT_DIR / "test_cases.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "test_case_id", "customer_id", "order_id", "correlation_id", "stage",
            "scenario", "variant", "cart", "expected_total_inr", "expected_final_state",
            "expected_http_target", "expected_invoice", "expected_invoice_cancelled",
            "expected_payment", "expected_stock_consumed", "expected_crm_synced",
            "feedback_score", "expected_manager_note",
        ])
        for c in customers:
            exp = c["expected"]
            w.writerow([
                f"TC-{c['seq']:04d}", c["customer_id"], c["order_id"], c["correlation_id"],
                c["stage"], c["scenario"], c["variant"], json.dumps(c["cart"]),
                c["expected_total"], exp["final_state"], exp["http_status_target"],
                exp["invoice_created"], exp["invoice_cancelled"], exp["payment_recorded"],
                exp["stock_consumed"], exp["crm_synced"], c["feedback_score"] or "",
                exp["manager_review_note"],
            ])

    print("Generated 500 synthetic customers with seed", SEED)
    print("Scenarios:", dataset["meta"]["scenario_counts"])
    print("Stages:", dataset["meta"]["stage_counts"])
    print("Low feedback orders (1-2/5):", dataset["meta"]["low_feedback_orders"])
    print("Total expected consumption:", json.dumps(dataset["meta"]["total_expected_consumption"], indent=2))


if __name__ == "__main__":
    main()
