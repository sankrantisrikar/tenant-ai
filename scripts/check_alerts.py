#!/usr/bin/env python3
"""Evaluate alerts/rules.json against the request rows recorded in the usage table.

Exit code 0 means no alert is firing, 1 means at least one is. Only requests that
carried a valid token are recorded, so unauthenticated traffic is not covered.
"""
import argparse
import json
import math
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import db  # noqa: E402
from app.config import Settings  # noqa: E402


def compute_metrics(rows: list[dict]) -> dict[str, float]:
    n = len(rows)
    if n == 0:
        return {"requests": 0, "error_rate_5xx": 0.0, "rate_limited_share": 0.0,
                "p95_latency_ms": 0.0}
    latencies = sorted(r["latency_ms"] for r in rows)
    return {"requests": n,
            "error_rate_5xx": sum(r["status"] >= 500 for r in rows) / n,
            "rate_limited_share": sum(r["status"] == 429 for r in rows) / n,
            "p95_latency_ms": latencies[max(0, math.ceil(0.95 * n) - 1)]}  # nearest rank


def evaluate(rules: dict, metrics: dict[str, float]) -> list[dict]:
    if metrics["requests"] < rules.get("min_requests", 0):
        return []  # too few requests in the window to judge
    ops = {">": lambda a, b: a > b, "<": lambda a, b: a < b}
    return [{**rule, "value": metrics[rule["metric"]]} for rule in rules["rules"]
            if ops[rule["op"]](metrics[rule["metric"]], rule["threshold"])]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rules", default=str(ROOT / "alerts" / "rules.json"))
    parser.add_argument("--window-minutes", type=int, help="override the window in the rule file")
    args = parser.parse_args()
    rules = json.loads(Path(args.rules).read_text())
    window = args.window_minutes or rules["window_minutes"]
    since = (datetime.now(UTC) - timedelta(minutes=window)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    conn = db.connect(Settings().db_path)
    metrics = compute_metrics(db.OperatorReports(conn).requests_since(since))
    conn.close()
    firing = evaluate(rules, metrics)
    print(json.dumps({"window_minutes": window, "metrics": metrics, "firing": firing}, indent=2))
    sys.exit(1 if firing else 0)
