#!/usr/bin/env python3
"""Break one protection at a time and check that a test notices.

Works on a temporary copy. The unbroken copy must pass first: without that control, a
broken test setup would look like a caught fault. Writes bench/results/mutations.json.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.machine import machine  # noqa: E402
from scripts.throwaway_postgres import throwaway_server  # noqa: E402

FAULTS = [  # what is broken, file, text, replacement
    ("filter missing when reading one note", "app/db.py",
     "SELECT * FROM documents WHERE tenant_id = ? AND id = ?",
     "SELECT * FROM documents WHERE CAST(? AS TEXT) IS NOT NULL AND id = ?"),
    ("filter missing when listing notes", "app/db.py",
     "SELECT * FROM documents WHERE tenant_id = ? ORDER BY",
     "SELECT * FROM documents WHERE CAST(? AS TEXT) IS NOT NULL ORDER BY"),
    ("filter missing when deleting", "app/db.py",
     "DELETE FROM documents WHERE tenant_id = ? AND id = ?",
     "DELETE FROM documents WHERE CAST(? AS TEXT) IS NOT NULL AND id = ?"),
    ("filter missing in the cost report", "app/db.py",
     '" WHERE tenant_id = ? AND ts >= ?', '" WHERE CAST(? AS TEXT) IS NOT NULL AND ts >= ?'),
    ("tenant set for the session, not the transaction", "app/postgres.py",
     "'app.tenant_id', %s, true", "'app.tenant_id', %s, false"),
    ("read policy allows every row", "sql/postgres_rls.sql",
     "    USING (tenant_id = current_tenant())", "    USING (true)"),
    ("write policy allows every row", "sql/postgres_rls.sql",
     "    WITH CHECK (tenant_id = current_tenant())", "    WITH CHECK (true)"),
    ("policies do not cover the table owner", "sql/postgres_rls.sql",
     "ALTER TABLE documents FORCE ROW LEVEL SECURITY;", ""),
    ("startup accepts any database role", "app/postgres.py", "            check_role(conn)", "            pass"),
    ("one quota shared by all tenants", "app/auth.py",
     "limiter.check(principal.tenant_id)", 'limiter.check("everyone")'),
    ("token signature not verified", "app/auth.py",
     'options={"require"', 'options={"verify_signature": False, "require"'),
    ("sensitive values reach the model", "app/main.py",
     '"content": masker.mask(d["content"])', '"content": d["content"]'),
    ("model output not checked", "app/main.py", "    if reasons:", "    if False:"),
    ("metrics open to everyone", "app/main.py", "if not hmac.compare_digest(", "if False and hmac.compare_digest("),
]


def run_tests(folder: Path, server_url: str) -> tuple[int, int]:
    """Exit code and number of failing tests."""
    env = {**os.environ, "TEST_POSTGRES_URL": server_url, "REQUIRE_POSTGRES": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests",
                           "--ignore=tests/test_browser.py"],
                          cwd=folder, env=env, capture_output=True, text=True)
    failed = sum(int(n) for n in re.findall(r"(\d+) (?:failed|error)", proc.stdout))
    return proc.returncode, failed


def main() -> int:
    results = []
    with tempfile.TemporaryDirectory() as temporary, throwaway_server(durable=False) as server:
        clean = Path(temporary) / "clean"
        shutil.copytree(ROOT, clean, ignore=shutil.ignore_patterns(".venv", ".git", "*.db*", "__pycache__", "media"))
        if run_tests(clean, server) != (0, 0):
            print("control failed: the unbroken copy does not pass")
            return 2
        print("control: unbroken copy passes")
        for number, (name, file, text, replacement) in enumerate(FAULTS):
            copy = Path(temporary) / str(number)
            shutil.copytree(clean, copy)
            source = (copy / file).read_text()
            if text not in source:
                print(f"stale fault, text not found: {name}")
                return 2
            (copy / file).write_text(source.replace(text, replacement))
            code, failed = run_tests(copy, server)
            # Exit code 1 means tests ran and failed. Anything else is a broken run, not a catch.
            results.append({"fault": name, "file": file, "caught": code == 1, "failing_tests": failed})
            print(f"{'caught' if code == 1 else 'MISSED'}  {failed:>3} failing  {name}", flush=True)
            shutil.rmtree(copy)
    caught = sum(r["caught"] for r in results)
    out = ROOT / "bench" / "results" / "mutations.json"
    out.write_text(json.dumps({"machine": machine(), "control_passed": True, "faults": len(results),
                               "caught": caught, "results": results}, indent=2) + "\n")
    print(f"{caught} of {len(results)} faults caught")
    return 0 if caught == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
