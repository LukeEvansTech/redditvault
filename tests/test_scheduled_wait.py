"""A scheduled sync that finds another one going waits for it; one started by hand does not."""

# pylint: disable=redefined-outer-name,unused-argument,missing-function-docstring  # fixtures are injected by name

import datetime as dt
import threading
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from fieldkit import notify, runs
from webapp import app as webapp_app
from webapp import store
from webapp.app import create_app

pytestmark = pytest.mark.usefixtures("no_copies")


@pytest.fixture
def scheduled(config, user_for, monkeypatch):
    """The app, a signed-in client and the schedule's job, caught instead of started."""
    jobs = []
    # The wait is a part of the time to the next run.
    far = dt.datetime.now(dt.UTC) + dt.timedelta(hours=8)
    monkeypatch.setattr(runs, "EVERY", 0.02)
    monkeypatch.setattr(webapp_app.scheduler, "next_time", lambda *_: far)
    monkeypatch.setattr(webapp_app.scheduler, "missed", lambda *_: False)
    monkeypatch.setattr(
        webapp_app.scheduler, "start", lambda _e, _tz, job, _n: jobs.append(job)
    )
    monkeypatch.setattr(config, "SCHEDULER", True, raising=False)
    monkeypatch.setattr(config, "SYNC_SCHEDULE", "30 5 * * *", raising=False)
    monkeypatch.setattr(config, "SYNC_TIMEZONE", "Europe/Paris", raising=False)
    app = create_app(config)
    user_for(app)
    with (
        patch("webapp.sync.reddit.saved_pages", side_effect=lambda *a, **k: iter([])),
        TestClient(app, base_url="http://localhost", follow_redirects=False) as client,
    ):
        yield app, client, jobs[0]


def test_it_waits_for_the_lock_and_sync_now_is_refused_at_once(scheduled):
    app, client, job = scheduled
    due = threading.Thread(target=job, daemon=True)
    with runs.only(app.state.db) as mine:
        assert mine
        due.start()
        due.join(0.5)
        assert due.is_alive()  # refused, and still waiting
        pressed = client.post("/runs/now")
        assert pressed.headers["location"] == "/runs?run=busy"
        assert not app.state.db.all("SELECT * FROM runs")
    due.join(10)
    assert not due.is_alive()
    rows = app.state.db.all("SELECT * FROM runs")
    assert [(r["trigger"], r["status"]) for r in rows] == [("schedule", "success")]


def test_giving_up_is_told_again_once_a_sync_has_worked(scheduled, monkeypatch):
    app, _, job = scheduled
    told = []
    monkeypatch.setattr(runs, "LONGEST", 0.1)
    monkeypatch.setattr(notify, "send", lambda *a, **_: told.append(a[1]) or "sent")
    for _ in range(2):  # one alert for a streak
        with runs.only(app.state.db):
            job()
        assert len(told) == 1
    job()  # the lock is free: this one works
    with runs.only(app.state.db):
        job()
    assert told == ["Problem: the sync failed"] * 2


def test_the_wait_is_worked_out_in_the_schedules_zone(scheduled, monkeypatch):
    """REDDITVAULT_TZ is unset here, so fieldkit's own reading of it would be Europe/London."""
    app, _, job = scheduled
    zones = []
    far = dt.datetime.now(dt.UTC) + dt.timedelta(hours=8)
    monkeypatch.setattr(runs, "LONGEST", 0.1)
    monkeypatch.setattr(
        webapp_app.scheduler, "next_time", lambda _e, tz, _n: zones.append(tz) or far
    )
    with runs.only(app.state.db):
        job()
    assert zones == ["Europe/Paris"]


def test_a_failed_sync_is_not_tried_again(scheduled, monkeypatch):
    app, _, job = scheduled
    monkeypatch.setattr(runs, "LONGEST", 0.1)  # a retry fails here, not in an hour
    store.update_user(store.find_user().id, token_expires_at=dt.datetime(2020, 1, 1))
    with patch("webapp.sync.refresh_access_token", return_value=False):
        assert job() is not False
    rows = app.state.db.all("SELECT status FROM runs")
    assert [r["status"] for r in rows] == ["failed"]
