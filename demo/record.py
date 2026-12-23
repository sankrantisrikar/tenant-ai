"""Record the guided demo from a real run on PostgreSQL. Takes about 80 seconds, on purpose.

  python -m demo.record

From the same run it writes:
  docs/media/demo.mp4, demo.gif      the walkthrough
  docs/media/refused.png, flood.png  screenshots
  docs/demo/                         the page with the recorded frames, which needs no server

It refuses to run with uncommitted code, so the commit in the replay is the code that ran.
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import imageio_ffmpeg
import uvicorn
from fastapi import FastAPI
from playwright.sync_api import sync_playwright

from demo.__main__ import postgres_demo
from scripts.running_service import free_port

ROOT = Path(__file__).resolve().parent.parent
MEDIA, REPLAY, STATIC = ROOT / "docs" / "media", ROOT / "docs" / "demo", ROOT / "demo" / "static"
SIZE = {"width": 1366, "height": 850}
READ_SECONDS = [7, 10, 11, 11, 11, 10, 11]  # time to read each step before the next click


@contextmanager
def served(app: FastAPI) -> Iterator[str]:
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}/"
    finally:
        server.should_exit = True
        thread.join()


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()


def wait_for_step(page, number: int) -> None:
    page.wait_for_function("""n => document.getElementById('guide-count').textContent.startsWith(`Step ${n} `)
                              && !document.getElementById('next').disabled""", arg=number, timeout=30_000)


def build_replay(recording: dict, commit: str) -> None:
    for tenant in recording["start"]["tenants"].values():
        tenant["token"] = "removed from the recording"  # noqa: S105
    shutil.rmtree(REPLAY, ignore_errors=True)
    shutil.copytree(STATIC, REPLAY)
    page = REPLAY / "index.html"
    html = page.read_text()
    live = 'name="demo-mode" content="live"'
    assert live in html
    page.write_text(html.replace(live, 'name="demo-mode" content="replay"'))
    data = {"recorded_at": datetime.now(UTC).isoformat(timespec="seconds"), "commit": commit, **recording}
    (REPLAY / "replay.json").write_text(json.dumps(data, indent=1) + "\n")


def encode(video: Path) -> None:
    ffmpeg = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(video)]
    subprocess.run([*ffmpeg, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "24", "-movflags", "+faststart",
                    str(MEDIA / "demo.mp4")], check=True)
    subprocess.run([*ffmpeg, "-vf", "fps=3,scale=900:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128:"
                    "stats_mode=diff[p];[b][p]paletteuse=dither=none:diff_mode=rectangle",
                    str(MEDIA / "demo.gif")], check=True)


def main() -> None:
    if git("status", "--porcelain", "--", "app", "demo", "scripts", "sql", "bench"):
        raise SystemExit("Commit your code first, so the recording can name the commit it shows.")
    MEDIA.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as folder, postgres_demo() as app, served(app) as url, sync_playwright() as p:
        logging.getLogger("mtai").setLevel(logging.ERROR)  # after the app set its own level
        browser = p.chromium.launch()
        context = browser.new_context(viewport=SIZE, record_video_dir=folder, record_video_size=SIZE)
        page = context.new_page()
        page.goto(url)
        for step, seconds in enumerate(READ_SECONDS, start=1):
            wait_for_step(page, step)
            if step == 4:
                page.screenshot(path=MEDIA / "refused.png")
            if step == 5:
                page.screenshot(path=MEDIA / "flood.png")
            page.wait_for_timeout(seconds * 1000)
            if step < len(READ_SECONDS):
                page.locator("#next").hover()
                page.wait_for_timeout(300)
                page.locator("#next").click()
        recording = page.evaluate("window.tenantDemo.recording()")
        context.close()
        browser.close()
        encode(next(Path(folder).glob("*.webm")))
    assert len(recording["frames"]) == len(READ_SECONDS)
    commit = git("rev-parse", "--short", "HEAD")
    build_replay(recording, commit)
    print(f"Recorded at commit {commit}. Wrote {MEDIA} and {REPLAY}")


if __name__ == "__main__":
    main()
