#!/usr/bin/env python3
"""Read-only & controlled concurrency benchmark across 1, 5, 10, 20, 50 workers."""
import concurrent.futures
import csv
import json
import math
import subprocess
import time
from pathlib import Path
from statistics import median

import requests

OUT_DIR = Path(__file__).resolve().parent
APP_URL = "http://127.0.0.1:18040"
HEADERS = {"X-Kitchen": "local", "Content-Type": "application/json"}


def pct(vals, p):
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(math.ceil(p / 100.0 * len(s))) - 1))
    return round(s[idx], 2)


def get_mem_mb():
    out = subprocess.check_output(["free", "-m"], text=True).splitlines()
    mem = out[1].split()
    swp = out[2].split()
    return {"mem_used_mb": int(mem[2]), "mem_avail_mb": int(mem[6]), "swap_used_mb": int(swp[2])}


def bench_endpoint(name, fn, concurrency, total_requests):
    latencies = []
    errors = 0
    codes = {}
    t0 = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as ex:
        futs = [ex.submit(fn) for _ in range(total_requests)]
        for f in concurrent.futures.as_completed(futs):
            code, ms = f.result()
            latencies.append(ms)
            codes[code] = codes.get(code, 0) + 1
            if code < 200 or code >= 400:
                errors += 1
    elapsed = time.perf_counter() - t0
    rps = round(total_requests / elapsed, 2) if elapsed > 0 else 0
    return {
        "endpoint": name,
        "concurrency": concurrency,
        "requests": total_requests,
        "elapsed_s": round(elapsed, 3),
        "rps": rps,
        "errors": errors,
        "error_rate_pct": round(100.0 * errors / total_requests, 2),
        "avg_ms": round(sum(latencies) / len(latencies), 2) if latencies else 0,
        "median_ms": round(median(latencies), 2) if latencies else 0,
        "p95_ms": pct(latencies, 95),
        "p99_ms": pct(latencies, 99),
        "max_ms": round(max(latencies), 2) if latencies else 0,
        "codes": codes,
        "host_mem": get_mem_mb(),
    }


def make_get(path):
    def _call():
        t = time.perf_counter()
        try:
            r = requests.get(APP_URL + path, timeout=30)
            return r.status_code, (time.perf_counter() - t) * 1000
        except Exception:
            return 0, (time.perf_counter() - t) * 1000
    return _call


def make_invalid_post():
    payload = {"id": "BAD", "name": "A", "phone": "123", "address": "x", "cart": {}}
    def _call():
        t = time.perf_counter()
        try:
            r = requests.post(APP_URL + "/order", json=payload, headers=HEADERS, timeout=30)
            # 400 is expected validation rejection — treat as handled
            return (200 if r.status_code == 400 else r.status_code), (time.perf_counter() - t) * 1000
        except Exception:
            return 0, (time.perf_counter() - t) * 1000
    return _call


def main():
    results = []
    levels = [1, 5, 10, 20, 50]
    tests = [
        ("GET /health", make_get("/health"), lambda c: max(20, c * 2)),
        ("GET /board", make_get("/board"), lambda c: max(10, c * 2)),
        ("GET /stock", make_get("/stock"), lambda c: max(10, c)),
        ("POST /order (validation 400)", make_invalid_post(), lambda c: max(10, c)),
    ]

    for name, fn, n_fn in tests:
        for c in levels:
            mem = get_mem_mb()
            if mem["mem_avail_mb"] < 600:
                print(f"[SAFETY STOP] mem_avail={mem['mem_avail_mb']} MB before {name} c={c}")
                break
            n = n_fn(c)
            row = bench_endpoint(name, fn, c, n)
            results.append(row)
            print(f"{name:28s} c={c:2d} n={n:3d} rps={row['rps']:6.1f} avg={row['avg_ms']:7.1f}ms p95={row['p95_ms']:7.1f}ms p99={row['p99_ms']:7.1f}ms err={row['errors']} avail={row['host_mem']['mem_avail_mb']}MB", flush=True)
            if row["error_rate_pct"] >= 50:
                print(f"  High error rate at c={c}, skipping higher concurrency for {name}.")
                break

    (OUT_DIR / "concurrency_results.json").write_text(json.dumps({
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "results": results,
    }, indent=2))

    # Also write CSV summary
    with (OUT_DIR / "concurrency_results.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["endpoint", "concurrency", "requests", "elapsed_s", "rps", "errors", "error_rate_pct", "avg_ms", "median_ms", "p95_ms", "p99_ms", "max_ms", "mem_avail_mb", "swap_used_mb"])
        for r in results:
            w.writerow([r["endpoint"], r["concurrency"], r["requests"], r["elapsed_s"], r["rps"], r["errors"], r["error_rate_pct"], r["avg_ms"], r["median_ms"], r["p95_ms"], r["p99_ms"], r["max_ms"], r["host_mem"]["mem_avail_mb"], r["host_mem"]["swap_used_mb"]])
    print("Saved concurrency_results.json and concurrency_results.csv")


if __name__ == "__main__":
    main()
