#!/usr/bin/env python3
"""Print the monthly cost table for every tenant (service owner tool).

Example: python scripts/cost_report.py --month 2026-03
"""
import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import db  # noqa: E402
from app.config import Settings, load_prices  # noqa: E402
from app.metering import cost_rows  # noqa: E402


def build_report(db_path: str, prices_path: str, month: str) -> str:
    conn = db.connect(db_path)
    try:
        rows = cost_rows(db.OperatorReports(conn).usage_by_tenant_and_model(month),
                         load_prices(prices_path))
    finally:
        conn.close()
    head = f"{'tenant':<20}{'model':<20}{'requests':>9}{'input_tok':>11}{'output_tok':>11}{'cost':>12}"
    lines = [f"Cost report for {month}. PRICES ARE PLACEHOLDERS (config/prices.json).", head,
             "-" * len(head)]
    totals: dict[str, float] = {}
    for r in rows:
        mark = "~" if r["tokens_estimated"] else " "
        lines.append(f"{r['tenant_id']:<20}{r['model']:<20}{r['requests']:>9}"
                     f"{r['input_tokens']:>10}{mark}{r['output_tokens']:>10}{mark}{r['cost']:>12.6f}")
        totals[r["tenant_id"]] = totals.get(r["tenant_id"], 0.0) + r["cost"]
    lines.append("-" * len(head))
    lines += [f"{tenant:<20}{'TOTAL':<20}{'':>31}{total:>12.6f}" for tenant, total in totals.items()]
    lines.append("~ = token counts estimated by the stub model, not measured by a tokenizer")
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--month", default=datetime.now(UTC).strftime("%Y-%m"))
    args = parser.parse_args()
    settings = Settings()
    print(build_report(settings.db_path, settings.prices_path, args.month))
