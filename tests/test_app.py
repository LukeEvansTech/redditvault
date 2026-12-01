"""Tests for app factory and configuration."""

# pylint: disable=redefined-outer-name,unused-argument  # pytest fixtures are injected by name

from fieldkit import runs
from webapp.app import create_app
from webapp.ledger import open_ledger


def test_create_app(config):
    """The factory builds an app from the given config."""
    app = create_app(config)
    assert app.config["SECRET_KEY"] == "test-secret-key"


def test_the_routes_the_cluster_and_reddit_depend_on_exist(client):
    """The CronJob posts /api/sync, Reddit redirects to /auth/callback, kubelet reads /health:
    each answers as its own route, not with a 404."""
    assert (
        client.post("/api/sync", json={}).status_code == 401
    )  # there, and wants its key
    assert client.get("/auth/callback").status_code == 302
    assert client.get("/health").status_code == 200


def test_app_by_name_for_a_server(tmp_path, monkeypatch):
    """``webapp.app:app`` is built on first use, from the environment."""
    import webapp.app as module  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(module.Config, "DATABASE_URI", f"sqlite:///{tmp_path}/v.db")
    assert module.app.title == "redditvault"


def test_health_and_metrics_need_no_login(client):
    """A scraper has no session, so both routes answer without one."""
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["ok"] is True
    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert "redditvault_last_success_timestamp_seconds 0\n" in metrics.text


def test_api_routes_still_need_a_key(client):
    """/health and /metrics are open; the JSON API is not."""
    assert client.get("/api/stats").status_code == 401


def test_metrics_gauges_and_last_success(app, saved_item, client):
    """The gauge moves after a delivered run and the item counts are real."""
    ledger = open_ledger()
    run_id = runs.start(ledger, "manual")
    runs.source(ledger, run_id, "reddit", count=3)
    runs.finish(ledger, run_id)
    text = client.get("/metrics").text
    assert "redditvault_saved_items 1\n" in text
    assert "redditvault_unreviewed 1\n" in text
    assert "redditvault_last_success_timestamp_seconds 0\n" not in text
