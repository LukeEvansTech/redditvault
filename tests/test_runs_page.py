"""The shared Runs page and Run now: one start for page and phone, the lock decides."""

# pylint: disable=redefined-outer-name,unused-argument  # fixtures are injected by name

from fieldkit import runs
from webapp import sync

CROSS = {"Sec-Fetch-Site": "cross-site"}


def test_runs_page_lists_syncs_in_items(client, app, user):
    run_id = runs.start(app.state.db, "schedule")
    runs.source(app.state.db, run_id, "reddit", count=1234)
    runs.finish(app.state.db, run_id)
    page = client.get("/runs").text
    assert "<title>Runs · Redditvault</title>" in page
    assert 'href="/runs" aria-current="page">Runs</a>' in page
    assert '<td data-label="Read" class="num">1,234</td>' in page
    assert "reddit: ok, 1,234 items" in page
    assert 'action="/runs/now"' in page
    assert (
        "Sync now" in page and "Run now" not in page
    )  # the app's word, not the default
    assert 'action="/runs/now"' in client.get("/").text  # the top bar's Sync now


def test_run_now_started_and_busy(client, app, user, monkeypatch):
    with monkeypatch.context() as edits:
        edits.setattr(sync, "synced", lambda *_a: True)
        reply = client.post("/runs/now")
        assert (reply.status_code, reply.headers["location"]) == (
            303,
            "/runs?run=started",
        )
    with runs.only(app.state.db):  # Reddit is never asked: the sync is refused first
        reply = client.post("/runs/now")
        assert reply.headers["location"] == "/runs?run=busy"
        assert client.post("/api/v1/sync").status_code == 422  # the phone's start too
    assert "A run is already going." in client.get("/runs?run=busy").text
    assert client.post("/sync").status_code in (404, 405)  # the old path is gone


def test_run_now_without_an_account_says_connect(client, app):
    reply = client.post("/runs/now")
    assert reply.headers["location"] == "/runs?run=not-connected"
    assert "Connect Reddit first." in client.get(reply.headers["location"]).text
    assert not app.state.db.all("SELECT * FROM runs")


def test_a_refused_sync_returns_false(app, user):
    with runs.only(app.state.db):
        assert sync.synced(user.id, "manual") is False


def test_a_cross_site_press_starts_nothing(client, app, user, monkeypatch):
    started = []
    monkeypatch.setattr(sync, "synced", lambda *a: started.append(a) or True)
    assert client.post("/runs/now", headers=CROSS).status_code == 403
    assert started == [] and not app.state.db.all("SELECT * FROM runs")
