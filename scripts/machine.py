"""Where and when a result was measured. Every result file starts with this."""
import os
import platform
import subprocess
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _output(*command: str) -> str:
    try:
        return subprocess.run(command, cwd=ROOT, capture_output=True, text=True).stdout.strip()
    except OSError:
        return ""


def _cpu() -> str:
    if name := _output("sysctl", "-n", "machdep.cpu.brand_string"):
        return name
    try:
        lines = Path("/proc/cpuinfo").read_text().splitlines()
        return next(line.split(":", 1)[1].strip() for line in lines if line.startswith("model name"))
    except (OSError, StopIteration):
        return "unknown"


def machine() -> dict:
    changed = _output("git", "status", "--porcelain", "--", "app", "sql", "scripts", "bench", "loadtest")
    return {
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "commit": _output("git", "rev-parse", "--short", "HEAD"),
        "uncommitted_code": any(not line.endswith(".json") for line in changed.splitlines()),
        "cpu": _cpu(), "cores": os.cpu_count(),
        "system": platform.platform(), "python": platform.python_version(),
        "packages": {name: version(name) for name in ("fastapi", "uvicorn", "psycopg")},
        "load_average_at_start": [round(x, 2) for x in os.getloadavg()],
    }
