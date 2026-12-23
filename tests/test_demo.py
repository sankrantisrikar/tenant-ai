"""The demo server must report what really happened, because the page draws what it says."""
import json
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from demo.server import BURST, create_demo, demo_settings
from demo.trace import explain_note_request

ROOT = Path(__file__).resolve().parent.parent
REPLAY = ROOT / "docs" / "demo"


@pytest.fixture
def demo(tmp_path, backend):
    if backend:
        settings = demo_settings(database_url=backend.app_url, operator_database_url=backend.operator_url)
    else:
        settings = demo_settings(db_path=str(tmp_path / "demo.db"))

    def empty():
        if backend:
            with psycopg.connect(backend.admin_url) as conn:
                conn.execute("TRUNCATE documents, usage, tenants")

    with TestClient(create_demo(settings, empty)) as client:
        yield client, client.post("/api/start").json()


def ask_for_birch_note(client, start, service):
    note = start["tenants"]["birch"]["notes"][0]["id"]
    r = client.get(f"{service}/v1/documents/{note}",
                   headers={"Authorization": f"Bearer {start['tenants']['alder']['token']}"})
    why = client.get(f"/api/explain/{r.headers['X-Request-ID']}?status={r.status_code}").json()
    return r, why


def test_with_the_filter_the_application_layer_stops_the_request(demo, backend):
    client, start = demo
    r, why = ask_for_birch_note(client, start, "/service")
    assert r.status_code == 404 and why["statement"]["rows"] == 0
    assert "tenant_id = ?" in why["statement"]["sql"]
    assert why["layers"]["filter"] == "stopped"
    assert why["layers"]["policy"] == ("also on" if backend else "missing")


def test_without_the_filter_only_postgres_stops_it(demo, backend):
    client, start = demo
    r, why = ask_for_birch_note(client, start, "/service-without-filter")
    assert "tenant_id" not in why["statement"]["sql"] and why["layers"]["filter"] == "removed"
    if backend:
        assert r.status_code == 404 and why["statement"]["rows"] == 0 and why["layers"]["policy"] == "stopped"
    else:
        assert r.status_code == 200 and why["statement"]["rows"] == 1 and why["layers"]["policy"] == "missing"


def test_quota_is_shared_by_both_copies_and_the_ledger_counts_refusals(demo):
    client, start = demo
    token = {"Authorization": f"Bearer {start['tenants']['alder']['token']}"}
    for i in range(BURST + 6):
        client.get(("/service", "/service-without-filter")[i % 2] + "/v1/documents", headers=token)
    state = client.get("/api/state").json()
    alder, birch = state["ledger"]["alder"], state["ledger"]["birch"]
    assert alder["answered"] + alder["over_quota"] == BURST + 6 and alder["over_quota"] >= 4
    assert state["quota_left"]["alder"] <= 1 and state["quota_left"]["birch"] == BURST
    assert birch["answered"] == birch["over_quota"] == 0


def test_refusals_before_the_database_are_explained_too():
    assert explain_note_request(401, [], "postgres")["layers"]["token"] == "stopped"
    assert explain_note_request(429, [], "postgres")["layers"]["quota"] == "stopped"


def test_demo_answers_only_to_local_names(demo):
    client, _ = demo
    assert client.post("/api/start", headers={"Host": "attacker.example"}).status_code == 400


def test_replay_is_built_from_the_current_page_and_holds_no_token():
    static = ROOT / "demo" / "static"
    for name in ("app.js", "style.css", "tokens.css", "icon.svg"):
        assert (REPLAY / name).read_text() == (static / name).read_text(), f"{name}: run make record"
    live = 'name="demo-mode" content="live"'
    page = (static / "index.html").read_text().replace(live, live.replace("live", "replay"))
    assert (REPLAY / "index.html").read_text() == page
    text = (REPLAY / "replay.json").read_text()
    assert "eyJ" not in text  # how every JWT starts
    recording = json.loads(text)
    assert recording["start"]["database"] == "postgres" and len(recording["frames"]) == 7
    # The recorded run must show both refusals, by two different layers.
    assert [f["centre"]["layers"]["filter"] for f in recording["frames"][2:4]] == ["stopped", "removed"]
    assert [f["centre"]["layers"]["policy"] for f in recording["frames"][2:4]] == ["also on", "stopped"]
