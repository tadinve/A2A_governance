"""Load test the local system end to end, and check the business outcome under load.

    bash scripts/start_local.sh
    uv run python scripts/load_test.py                       # default: levels 1,5,10,20; 40 requests each
    uv run python scripts/load_test.py --levels 1,10 --requests 20
    bash scripts/stop_local.sh

Every request is a full purchasing round: human token -> Inventory Agent ->
Inventory MCP -> Zoho (read) -> A2A -> Procurement Agent -> Procurement MCP ->
Zoho (create). Every load request carries the same Idempotency-Key: they are
retries of *one* purchase intent, so the correct outcome is exactly one purchase
order however many requests or how much concurrency -- the rest must be
idempotent replays. The first wave fires its requests simultaneously to probe
the check-then-create race.

Then the other half of the contract: a few requests that are identical in every
business field but carry *different* keys are separate intents, and each must
create its own order (--independent, default 2).

No model is involved (the local demo has none), so this measures the system's
own capacity: identity, delegation, gateway, MCP and A2A hops. Model latency
is added on top in the cloud (Chapter 10).

Writes evidence/load_test.json.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from governance_demo.metrics import load_jsonl, percentile  # noqa: E402

BASE = "http://127.0.0.1"
ASK = {"text": "Check CK-GPU-42 and replenish it if stock is low."}


def token() -> str:
    response = httpx.post(f"{BASE}:8101/login", data={"user_id": "demo-user"}, timeout=20)
    response.raise_for_status()
    return response.json()["access_token"]


def one_request(bearer: str, barrier: threading.Barrier | None, intent: str) -> dict:
    if barrier is not None:
        barrier.wait()   # release every thread at once: the race probe
    started = time.perf_counter()
    try:
        response = httpx.post(f"{BASE}:8103/ask", json=ASK, headers={"Authorization": f"Bearer {bearer}", "Idempotency-Key": intent}, timeout=60)
        po = response.json().get("purchase_order", {}) if response.status_code == 200 else {}
        return {"ms": (time.perf_counter() - started) * 1000, "status": response.status_code,
                "po": po.get("purchaseorder_id")}
    except Exception as exc:  # noqa: BLE001
        return {"ms": (time.perf_counter() - started) * 1000, "status": type(exc).__name__, "po": None}


def run_level(bearer: str, concurrency: int, requests: int, simultaneous: bool, intent: str) -> dict:
    barrier = threading.Barrier(concurrency) if simultaneous else None
    count = concurrency if simultaneous else requests
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(pool.map(lambda _: one_request(bearer, barrier, intent), range(count)))
    elapsed = time.perf_counter() - started
    ok = [r for r in results if r["status"] == 200]
    ms = [r["ms"] for r in ok]
    return {
        "concurrency": concurrency, "requests": count, "simultaneous_start": simultaneous,
        "ok": len(ok), "errors": {str(s): sum(1 for r in results if r["status"] == s)
                                  for s in {r["status"] for r in results} if s != 200},
        "throughput_rps": round(len(ok) / elapsed, 2) if elapsed else None,
        "p50_ms": round(statistics.median(ms), 1) if ms else None,
        "p95_ms": round(percentile(ms, 95), 1) if ms else None,
        "max_ms": round(max(ms), 1) if ms else None,
        "distinct_orders_returned": sorted({r["po"] for r in ok if r["po"]}),
    }


def orders_created() -> int:
    return sum(1 for e in load_jsonl(ROOT / "evidence" / "audit.jsonl") if e.get("event") == "PURCHASE_ORDER_CREATED")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--levels", default="1,5,10,20")
    parser.add_argument("--requests", type=int, default=40)
    parser.add_argument("--independent", type=int, default=2,
                        help="separate intents with identical business fields; each must create an order")
    args = parser.parse_args()
    levels = [int(x) for x in args.levels.split(",")]

    try:
        bearer = token()
    except Exception as exc:  # noqa: BLE001
        print(f"Local services not reachable ({type(exc).__name__}). Run: bash scripts/start_local.sh")
        return 2
    before = orders_created()

    intent = f"load-{uuid.uuid4().hex[:12]}"
    report = {"levels": [], "intent": intent}
    # The race probe first, at the highest concurrency, before any order exists.
    report["race_probe"] = run_level(bearer, max(levels), max(levels), simultaneous=True, intent=intent)
    for level in levels:
        report["levels"].append(run_level(bearer, level, args.requests, simultaneous=False, intent=intent))
    retried_orders = orders_created() - before

    # Separate intents, identical business fields: each must be a new order.
    independent = [one_request(bearer, None, f"independent-{uuid.uuid4().hex[:12]}")
                   for _ in range(args.independent)]
    created = orders_created() - before
    report["independent_intents"] = {
        "requests": args.independent,
        "ok": sum(1 for r in independent if r["status"] == 200),
        "distinct_orders_returned": sorted({r["po"] for r in independent if r["po"]}),
        "orders_created": created - retried_orders,
    }
    report["orders_created"] = created
    report["expected_orders"] = 1 + args.independent
    report["duplicate_orders"] = max(retried_orders - 1, 0)
    report["missing_orders"] = max(args.independent - (created - retried_orders), 0)
    (ROOT / "evidence" / "load_test.json").write_text(json.dumps(report, indent=2) + "\n")

    probe = report["race_probe"]
    print(f"Race probe: {probe['requests']} identical requests released together -> "
          f"{len(probe['distinct_orders_returned'])} distinct order(s) returned")
    print(f"{'conc':>5} {'reqs':>5} {'ok':>4} {'rps':>7} {'p50 ms':>8} {'p95 ms':>8} {'max ms':>8}  errors")
    for row in report["levels"]:
        print(f"{row['concurrency']:>5} {row['requests']:>5} {row['ok']:>4} {row['throughput_rps']:>7} "
              f"{row['p50_ms']:>8} {row['p95_ms']:>8} {row['max_ms']:>8}  {row['errors'] or '-'}")
    independent_report = report["independent_intents"]
    print(f"One intent, retried: {retried_orders} order(s) created (expected 1); duplicates: {report['duplicate_orders']}")
    print(f"Independent intents: {independent_report['requests']} sent -> "
          f"{independent_report['orders_created']} new order(s) (expected {independent_report['requests']})")
    print("Wrote evidence/load_test.json")
    return 0 if report["duplicate_orders"] == 0 and report["missing_orders"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
