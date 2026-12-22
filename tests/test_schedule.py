"""The sync inside the app: the schedule, Sync now off the request path, and the shared lock."""

# pylint: disable=redefined-outer-name,unused-argument,missing-function-docstring,protected-access  # fixtures are injected by name; tests read the scheduler thread

import datetime as dt
import importlib
import sqlite3
import threading
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from fieldkit import runs, scheduler
from webapp import config, store, sync
from webapp.app import create_app
from webapp.reddit import RedditAPIError

from .conftest import wait_idle

pytestmark = pytest.mark.usefixtures("no_copies")


@contextmanager
def held_sync():
    """Reddit as a page that does not come back until the test lets it."""
    release = threading.Event()
    reading = threading.Event()

    def pages(*_args, **_kwargs):
        reading.set()
        assert release.wait(10), "the test never released the sync"
        yield {"data": {"children": [], "after": None}}

    with patch("webapp.sync.reddit.saved_pages", side_effect=pages):
        yield reading, release


def _runs(app):
    return app.state.db.all("SELECT * FROM runs ORDER BY id")


def test_sync_now_returns_while_the_sync_runs(client, app, user):
    with held_sync() as (reading, release):
        resp = client.post("/runs/now")
        assert (resp.status_code, resp.headers["location"]) == (
            303,
            "/runs?run=started",
        )
        assert reading.wait(5)
        assert "Run started." in client.get(resp.headers["location"]).text
        page = client.get("/").text
        assert "Syncing now" in page
        assert 'http-equiv="refresh"' not in page
        assert 'href="">Refresh now</a>' in page
        assert 'action="/runs/now"' not in page  # no second button while it runs
        release.set()
        wait_idle(app)
    assert [(r["status"], r["trigger"]) for r in _runs(app)] == [("success", "manual")]
    assert "Syncing now" not in client.get("/").text


def test_second_trigger_while_running_does_not_overlap(client, app, user):
    with held_sync() as (reading, release):
        assert client.post("/runs/now").status_code == 303
        assert reading.wait(5)
        # another click and the schedule: each finds the lock held
        resp = client.post("/runs/now")
        assert resp.headers["location"] == "/runs?run=busy"
        assert "A run is already going." in client.get(resp.headers["location"]).text
        assert sync.scheduled_sync()["error"] == "Sync already in progress"
        assert sync.sync_user_items(user.id)["error"] == "Sync already in progress"
        release.set()
        wait_idle(app)
    assert len(_runs(app)) == 1


def test_failed_background_sync_is_a_failed_run(client, app, user):
    with patch(
        "webapp.sync.reddit.saved_pages", side_effect=RedditAPIError("Reddit said no")
    ):
        client.post("/runs/now")
        wait_idle(app)
    run = _runs(app)[0]
    assert (run["status"], run["listings"], run["error"]) == (
        "failed",
        0,
        "Reddit said no",
    )
    assert runs.last_success(app.state.db) == 0
    assert store.get_user(user.id).sync_in_progress is False


def test_home_shows_a_failed_sync_until_a_later_one_succeeds(client, app, user):
    with patch(
        "webapp.sync.reddit.saved_pages", side_effect=RedditAPIError("Reddit said no")
    ):
        client.post("/runs/now")
        wait_idle(app)
    page = client.get("/").text
    assert 'class="notice bad"' in page and "Reddit said no" in page
    assert "may need" not in page  # not an auth error: no pointer to reconnect
    empty = {"data": {"children": [], "after": None}}
    with patch(
        "webapp.sync.reddit.saved_pages", side_effect=lambda *a, **k: iter([empty])
    ):
        client.post("/runs/now")
        wait_idle(app)
    assert "Reddit said no" not in client.get("/").text


def test_failed_sync_with_a_token_error_points_to_reconnect(client, app, user):
    with patch(
        "webapp.sync.reddit.saved_pages",
        side_effect=RedditAPIError("Token refresh failed"),
    ):
        client.post("/runs/now")
        wait_idle(app)
    page = client.get("/").text
    assert "Token refresh failed" in page
    assert "Reconnect Reddit" in page.split("Token refresh failed")[1].split("</p>")[0]


def test_failed_sync_notice_escapes_the_error(client, app, user):
    with patch(
        "webapp.sync.reddit.saved_pages", side_effect=RedditAPIError("<b>no</b>")
    ):
        client.post("/runs/now")
        wait_idle(app)
    page = client.get("/").text
    assert "&lt;b&gt;no&lt;/b&gt;" in page and "<b>no</b>" not in page


def test_refresh_while_syncing_is_manual_and_keeps_filters(client, app, user):
    with held_sync() as (reading, release):
        client.post("/runs/now")
        assert reading.wait(5)
        for path in ("/?subreddit=tech&page=2", "/search?q=x&archived=1"):
            page = client.get(path).text
            assert 'http-equiv="refresh"' not in page
            assert 'href="">Refresh now</a>' in page
        release.set()
        wait_idle(app)


def test_crashed_sync_is_a_failed_run_and_clears_the_flag(client, app, user):
    with patch("webapp.sync.reddit.saved_pages", side_effect=RuntimeError("boom")):
        client.post("/runs/now")
        wait_idle(app)
    run = _runs(app)[0]
    assert (run["status"], run["error"]) == ("failed", "Sync failed unexpectedly")
    assert store.get_user(user.id).sync_in_progress is False


def _short_busy_timeout():
    """Every ledger and app write waits 0.3 s for a lock instead of 30 s."""
    real = sqlite3.connect
    return patch(
        "fieldkit.db.sqlite3.connect",
        side_effect=lambda path, timeout=30, **kw: real(path, timeout=0.3, **kw),
    )


def test_the_short_timeout_catches_a_write_under_an_open_transaction(app, user):
    """Control: this harness can fail, which the next test relies on."""
    db = app.state.db
    with _short_busy_timeout(), db.tx() as c:
        c.execute("UPDATE users SET username = 'x'")  # a write transaction stays open
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            runs.start(db, "manual")


def test_the_real_sync_path_writes_no_ledger_row_under_an_open_transaction(
    app, user, reddit_server
):
    page = {
        "data": {
            "after": None,
            "children": [
                {
                    "kind": "t3",
                    "data": {
                        "id": f"p{i}",
                        "name": f"t3_p{i}",
                        "subreddit": "homelab",
                        "author": "a",
                        "permalink": f"/r/homelab/p{i}",
                        "score": 1,
                        "created_utc": 1700000000,
                        "title": "t",
                    },
                }
                for i in range(3)
            ],
        }
    }
    reddit_server.on("GET /user/testuser/saved", (200, {}, page))
    with _short_busy_timeout():
        result = sync.sync_user_items(user.id)
    assert (result["status"], result["new_items"]) == ("success", 3)
    run = _runs(app)[0]
    assert (run["status"], run["listings"]) == ("success", 3)
    assert runs.last_success(app.state.db) > 0


def test_sync_never_unarchives_a_row(app, user, saved_item):
    store.set_state(user.id, "abc123", {"archived": True})
    page = {
        "data": {
            "after": None,
            "children": [
                {
                    "kind": "t3",
                    "data": {
                        "id": "abc123",
                        "name": "t3_abc123",
                        "subreddit": "homelab",
                        "permalink": "/r/homelab/abc123",
                        "created_utc": 1700000000,
                        "score": 5,
                    },
                }
            ],
        }
    }
    with patch(
        "webapp.sync.reddit.saved_pages", side_effect=lambda *a, **k: iter([page])
    ):
        sync.sync_user_items(user.id, full_sync=True)
    assert store.get_item(user.id, "abc123").archived is True


# --- the schedule in the lifespan ---------------------------------------------------------


@pytest.fixture
def scheduled(config):
    """An app whose lifespan starts the schedule; the thread is always stopped."""
    handles = []
    real = scheduler.start

    def start(*args, **kwargs):
        handles.append(real(*args, **kwargs))
        return handles[-1]

    cfg = type(
        "Scheduled",
        (config,),
        {
            "SCHEDULER": True,
            "SYNC_SCHEDULE": "30 5 * * *",
            "SYNC_TIMEZONE": "Europe/London",
        },
    )
    with patch("webapp.app.scheduler.start", side_effect=start):
        yield cfg, handles
    for h in handles:
        h.stop(5)
        assert not h.is_alive()


def test_lifespan_starts_and_stops_the_schedule(scheduled):
    cfg, handles = scheduled
    app = create_app(cfg)
    with TestClient(app, base_url="http://localhost"):
        assert len(handles) == 1 and handles[0].is_alive()
        assert handles[0]._expr == "30 5 * * *"
        assert handles[0]._tz == "Europe/London"
    handles[0].join(5)
    assert not handles[0].is_alive()  # stopped with the app


def test_schedule_off_starts_nothing(scheduled):
    cfg, handles = scheduled
    cfg.SCHEDULER = False
    with TestClient(create_app(cfg), base_url="http://localhost"):
        assert handles == []


def test_the_default_config_is_on_and_the_switch_turns_it_off(monkeypatch):
    try:
        with monkeypatch.context() as env:
            default = importlib.reload(config).Config
            assert (default.SCHEDULER, default.SYNC_SCHEDULE) == (True, "30 5 * * *")
            env.setenv("REDDITVAULT_SCHEDULER", "Off")
            assert importlib.reload(config).Config.SCHEDULER is False
    finally:
        importlib.reload(config)


def test_restart_catches_up_a_missed_sync(scheduled, user_for):
    cfg, _ = scheduled
    app = create_app(cfg)
    user_for(app)
    empty = {"data": {"children": [], "after": None}}
    with (
        patch(
            "webapp.sync.reddit.saved_pages", side_effect=lambda *a, **k: iter([empty])
        ),
        TestClient(app, base_url="http://localhost"),
    ):
        wait_idle(app)
    assert [r["trigger"] for r in _runs(app)] == ["start"]


def test_no_catch_up_when_the_last_run_is_recent(scheduled, user_for):
    cfg, _ = scheduled
    app = create_app(cfg)
    user_for(app)
    run_id = runs.start(app.state.db, "schedule")
    runs.source(app.state.db, run_id, "reddit", count=1)
    runs.finish(app.state.db, run_id)
    with TestClient(app, base_url="http://localhost"):
        wait_idle(app)
    assert [r["trigger"] for r in _runs(app)] == ["schedule"]


def test_no_catch_up_before_reddit_is_connected(scheduled):
    cfg, _ = scheduled
    app = create_app(cfg)
    with TestClient(app, base_url="http://localhost"):
        wait_idle(app)
    assert _runs(app) == []


def test_catch_up_decision_uses_the_clock():
    """The decision itself, on a fake clock: before 05:30 yesterday's run is current."""
    zone = dt.UTC
    last = dt.datetime(2026, 12, 1, 5, 30, tzinfo=zone).timestamp()
    before = dt.datetime(2026, 12, 2, 5, 29, tzinfo=zone)
    after = dt.datetime(2026, 12, 2, 5, 31, tzinfo=zone)
    assert not scheduler.missed("30 5 * * *", "UTC", last, before)
    assert scheduler.missed("30 5 * * *", "UTC", last, after)


def test_scheduled_sync_skips_when_not_connected(app):
    assert sync.scheduled_sync() is None
    assert _runs(app) == []


def test_scheduled_sync_records_a_scheduled_run(app, user):
    empty = {"data": {"children": [], "after": None}}
    with patch(
        "webapp.sync.reddit.saved_pages", side_effect=lambda *a, **k: iter([empty])
    ):
        assert sync.scheduled_sync()["status"] == "success"
    assert [r["trigger"] for r in _runs(app)] == ["schedule"]


def test_a_failed_sync_sends_its_problem_alert(app, user):
    with (
        patch(
            "webapp.sync.reddit.saved_pages",
            side_effect=RedditAPIError("Reddit said no"),
        ),
        patch("webapp.sync.notify.send", return_value="sent") as send,
        patch("webapp.sync.notify.crashed") as crashed,
    ):
        sync.sync_user_items(user.id)
    ((args, kwargs),) = send.call_args_list
    assert args[1:3] == ("Problem: the sync failed", "Reddit said no")
    assert kwargs["collapse"] == "sync-failed" and kwargs["db"] is app.state.db
    crashed.assert_not_called()
    assert _runs(app)[0]["alerts"] == "sent"  # the run says what became of its alert


def test_a_crashed_sync_sends_the_shared_crash_alert(app, user):
    with (
        patch(
            "webapp.sync.reddit.saved_pages", side_effect=RuntimeError("secret text")
        ),
        patch("webapp.sync.notify.send") as send,
        patch("webapp.sync.notify.crashed", return_value="sent") as crashed,
    ):
        sync.sync_user_items(user.id)
    ((args, kwargs),) = crashed.call_args_list
    assert isinstance(args[2], RuntimeError) and kwargs["noun"] == "sync"
    send.assert_not_called()


def test_a_sync_that_succeeds_or_is_told_not_to_sends_no_alert(app, user):
    with (
        patch("webapp.sync.reddit.saved_pages", return_value=iter([])),
        patch("webapp.sync.notify.send") as send,
    ):
        assert sync.sync_user_items(user.id)["status"] == "success"
    with (
        patch("webapp.sync.reddit.saved_pages", side_effect=RedditAPIError("no")),
        patch("webapp.sync.notify.send") as quiet,
    ):
        sync.sync_user_items(user.id, alert=False)
    send.assert_not_called()
    quiet.assert_not_called()


def test_a_ledger_that_fails_before_the_sync_starts_still_alerts(app, user):
    with (
        patch("webapp.sync.runs.only", side_effect=sqlite3.OperationalError("disk")),
        patch("webapp.sync.notify.crashed", return_value="sent") as crashed,
        pytest.raises(sqlite3.OperationalError),
    ):
        sync.sync_user_items(user.id)
    assert crashed.call_args.kwargs["noun"] == "sync"
