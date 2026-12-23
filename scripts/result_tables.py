#!/usr/bin/env python3
"""Fill the result tables in the documents from the committed result files.

  python scripts/result_tables.py            rewrite the tables
  python scripts/result_tables.py --check    exit 1 if a table differs from its result file
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCUMENTS = [ROOT / "README.md", ROOT / "docs" / "benchmarks.md"]
CONDITIONS = {"alone": "Birch alone", "flood_with_quota": "Alder floods, quota on",
              "flood_without_quota": "Alder floods, no quota"}


def load(path: str) -> dict:
    return json.loads((ROOT / path).read_text())


def table(header: list[str], rows: list[list]) -> str:
    lines = [header, ["---"] * len(header), *rows]
    return "\n".join("| " + " | ".join(str(cell) for cell in line) + " |" for line in lines)


def signed(value: float) -> str:
    return f"{value:+g}"


def contention(name: str) -> str:
    conditions = load(f"bench/results/contention-{name}.json")["conditions"]
    return table(
        ["Condition", "Birch p50", "Birch p95", "p95 range over blocks", "Birch answered",
         "Alder answered / tried per second"],
        [[label, f"{c['birch_p50_ms']} ms", f"{c['birch_p95_ms']} ms",
          f"{min(c['birch_p95_ms_by_block'])} to {max(c['birch_p95_ms_by_block'])} ms",
          f"{100 * c['birch_success_rate']:.1f}% of {c['birch_requests']:,}",
          "quiet" if key == "alone" else f"{c['alder_accepted_per_second']:,} / {c['alder_attempts_per_second']:,}"]
         for key, label in CONDITIONS.items() for c in [conditions[key]]])


def comparisons() -> str:
    names = {"alone": "alone", "flood_with_quota": "flood, quota on", "flood_without_quota": "flood, no quota"}
    rows = []
    for kind in ("sqlite", "postgres", "postgres-slow-model"):
        for c in load(f"bench/results/contention-{kind}.json")["comparisons"]:
            rows.append([kind, f"{names[c['from']]} → {names[c['to']]}",
                         f"{signed(c['median_change_in_birch_p95_ms'])} ms",
                         f"{signed(c['range_ms'][0])} to {signed(c['range_ms'][1])} ms", f"{c['paired_p_value']:.3f}"])
    return table(["Setup", "Change", "Median change in Birch's p95", "Range over 10 blocks", "Paired p"], rows)


def rls_cost() -> str:
    calls = load("bench/results/rls-cost.json")["calls"]
    return table(["Call", "Filter only", "Filter and RLS", "Added (median)", "Added, range over blocks", "Paired p"],
                 [[name, f"{c['filter_only_ms']} ms", f"{c['filter_and_rls_ms']} ms", f"{c['median_added_ms']} ms",
                   f"{c['added_ms_range'][0]} to {c['added_ms_range'][1]} ms", f"{c['paired_p_value']:.4f}"]
                  for name, c in calls.items()])


def load_test() -> str:
    rows = []
    for kind, label in (("sqlite", "SQLite"), ("postgres", "PostgreSQL with RLS, in Docker")):
        r = load(f"loadtest/results-{kind}.json")
        rows.append([label, r["requests_per_second"], f"{r['p50_latency_ms']} ms", f"{r['p95_latency_ms']} ms",
                     f"{r['p99_latency_ms']} ms", f"{r['failures']} of {r['requests']:,}"])
    return table(["Database", "Requests per second", "p50", "p95", "p99", "Failures"], rows)


def machines() -> str:
    files = {"Load test, SQLite": "loadtest/results-sqlite.json",
             "Load test, PostgreSQL": "loadtest/results-postgres.json",
             "Cost of RLS": "bench/results/rls-cost.json", "Contention, SQLite": "bench/results/contention-sqlite.json",
             "Contention, PostgreSQL": "bench/results/contention-postgres.json",
             "Contention, slow model": "bench/results/contention-postgres-slow-model.json",
             "Faults": "bench/results/mutations.json"}
    rows = []
    for label, path in files.items():
        m = load(path)["machine"]
        average = " → ".join(str(m[k][0]) for k in ("load_average_at_start", "load_average_at_end") if k in m)
        rows.append([label, f"[{path}](../{path})", m["date"].replace("T", " ")[:16], f"`{m['commit']}`", average])
    return table(["Run", "File", "Started (UTC)", "Commit", "1 minute load average"], rows)


def faults() -> str:
    return table(["Protection broken on purpose", "Tests that failed"],
                 [[r["fault"], r["failing_tests"] if r["caught"] else "none: missed"]
                  for r in load("bench/results/mutations.json")["results"]])


TABLES = {"contention-sqlite": lambda: contention("sqlite"), "contention-postgres": lambda: contention("postgres"),
          "contention-slow-model": lambda: contention("postgres-slow-model"), "comparisons": comparisons,
          "rls-cost": rls_cost, "load-test": load_test, "machines": machines, "faults": faults}


def fill(text: str) -> str:
    return re.sub(r"(<!-- table:([\w-]+) -->\n).*?(<!-- /table -->)",
                  lambda m: f"{m[1]}\n{TABLES[m[2]]()}\n\n{m[3]}", text, flags=re.S)


def main() -> int:
    stale = []
    for path in DOCUMENTS:
        text = path.read_text()
        if fill(text) != text:
            stale.append(path.name)
            if "--check" not in sys.argv:
                path.write_text(fill(text))
    print(("stale: " if "--check" in sys.argv else "updated: ") + (", ".join(stale) or "none"))
    return 1 if stale and "--check" in sys.argv else 0


if __name__ == "__main__":
    sys.exit(main())
