"""The guided demo in a real browser: live on SQLite, and the recorded replay with no server code."""
import functools
import os
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from demo.__main__ import sqlite_demo
from demo.record import served, wait_for_step

sync_api = pytest.importorskip("playwright.sync_api")
DOCS = Path(__file__).resolve().parent.parent / "docs"
SIZES = [{"width": 1366, "height": 768}, {"width": 390, "height": 844}]
STEPS = 7


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except sync_api.Error as error:
            if os.getenv("REQUIRE_BROWSER") == "1":
                raise
            pytest.skip(f"no browser: {error}")
        yield browser
        browser.close()


@pytest.fixture(scope="module")
def live_url():
    with sqlite_demo() as app, served(app) as url:
        yield url


@pytest.fixture(scope="module")
def replay_url():
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(DOCS)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/demo/"
    server.shutdown()


@pytest.fixture(params=SIZES, ids=["desktop", "phone"])
def page(browser, request):
    page = browser.new_page(viewport=request.param)
    page.problems = []
    page.on("pageerror", lambda e: page.problems.append(str(e)))
    yield page
    assert page.problems == []
    page.close()


def walk(page, url) -> list[str]:
    """Click through the guide. Returns the title and text of each step."""
    page.goto(url)
    seen = []
    for step in range(1, STEPS + 1):
        wait_for_step(page, step)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"step {step} scrolls sideways"
        seen.append(page.inner_text("#guide-title") + " " + page.inner_text("#guide-text"))
        if step < STEPS:
            page.click("#next")
    return seen


def test_live_guide_shows_the_refusal_the_leak_and_the_flood(page, live_url):
    steps = walk(page, live_url)
    assert "Refused" in steps[2]
    assert "Leaked" in steps[3]  # SQLite has no second layer, and the page says so
    assert "Alder ran out of quota. Birch kept all of its own." in steps[4]
    assert "estimate" in steps[5]
    page.click("#next")
    wait_for_step(page, 1)


def test_costs_are_labelled_as_estimates(page, live_url):
    page.goto(live_url)
    for step in range(1, 6):
        wait_for_step(page, step)
        page.click("#next")
    wait_for_step(page, 6)
    table = page.inner_text("#centre")
    assert "Cost, estimated" in table and "Tokens, estimated" in table and "placeholders" in table


def test_replay_says_it_is_recorded_before_any_scrolling(page, replay_url):
    page.goto(replay_url)
    wait_for_step(page, 1)
    assert page.evaluate("scrollY") == 0
    for step in range(1, STEPS + 1):
        wait_for_step(page, step)
        page.evaluate("scrollTo(0, document.body.scrollHeight)")
        sync_api.expect(page.locator("#replay")).to_be_in_viewport()
        assert "Recorded replay" in page.inner_text("#replay")
        page.evaluate("scrollTo(0, 0)")
        page.click("#next")


def test_replay_shows_the_database_refusing_and_makes_no_requests(page, replay_url):
    requests = []
    page.on("request", lambda r: requests.append((r.method, r.url)))
    steps = walk(page, replay_url)
    assert "Refused again, now by the database" in steps[3]
    assert all(method == "GET" and url.startswith(replay_url) for method, url in requests)
    assert "/api/" not in str(requests) and "/v1/" not in str(requests)


def test_controls_that_need_a_server_are_off_in_the_replay(page, replay_url):
    page.goto(replay_url)
    wait_for_step(page, 1)
    for button in page.locator("#try button").all():
        assert button.is_disabled()
    assert "Off in the recording" in page.inner_text("#try-note")


def test_free_controls_and_keyboard(page, live_url):
    page.goto(live_url)
    wait_for_step(page, 1)
    page.select_option("#who", "birch")
    page.get_by_role("button", name="Ask for the other tenant's note").focus()
    page.keyboard.press("Enter")
    sync_api.expect(page.locator("#centre")).to_contain_text("Birch asks for")
    sync_api.expect(page.locator("#centre")).to_contain_text("Refused with 404")


def test_a_lost_server_is_explained(page, live_url):
    page.goto(live_url)
    wait_for_step(page, 1)
    page.route("**/service/**", lambda route: route.abort())
    page.click("#next")
    sync_api.expect(page.locator("#problem")).to_contain_text("Check the terminal")
    assert page.inner_text("#guide-count") == "Step 1 of 7"
    sync_api.expect(page.locator("#next")).to_be_enabled()  # the same button tries again
