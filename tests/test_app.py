"""Tests for app factory and configuration."""

from webapp.app import create_app


def test_create_app():
    from tests.conftest import TestConfig
    app = create_app(TestConfig)
    assert app is not None
    assert app.config["TESTING"] is True


def test_create_app_has_blueprints():
    from tests.conftest import TestConfig
    app = create_app(TestConfig)
    blueprint_names = list(app.blueprints.keys())
    assert "auth" in blueprint_names
    assert "views" in blueprint_names
    assert "api" in blueprint_names


def test_health_and_metrics_need_no_login(client):
    health = client.get("/health")
    assert health.status_code == 200
    assert health.get_json()["ok"] is True
    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert "redditvault_last_success_timestamp_seconds 0\n" in metrics.text


def test_other_routes_still_need_login(client):
    assert client.get("/category/x").status_code == 302
    assert client.get("/api/stats").status_code in (302, 401)


def test_metrics_gauges_and_last_success(app, saved_item, client):
    from fieldkit import runs

    from webapp.ledger import open_ledger

    ledger = open_ledger()
    run_id = runs.start(ledger, "manual")
    runs.source(ledger, run_id, "reddit", count=3)
    runs.finish(ledger, run_id)
    text = client.get("/metrics").text
    assert "redditvault_saved_items 1\n" in text
    assert "redditvault_unreviewed 1\n" in text
    assert "redditvault_last_success_timestamp_seconds 0\n" not in text
