"""Tests for app factory and configuration."""

# pylint: disable=redefined-outer-name,unused-argument  # pytest fixtures are injected by name

from fieldkit import clients, notify
from fieldkit import reddit as reddit_links
from fieldkit import runs
from webapp import runtime
from webapp.app import create_app
from webapp.ledger import open_ledger


def test_create_app(config):
    """The factory builds an app from the given config."""
    app = create_app(config)
    assert app.config["SECRET_KEY"] == "test-secret-key"


def test_the_routes_the_cluster_and_reddit_depend_on_exist(client):
    """Reddit redirects to /auth/callback, kubelet reads /health: each answers as its own
    route, not with a 404."""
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
    assert (
        "fieldkit_" in text and 'app="redditvault"' in text
    )  # the family's shared series


def test_metrics_count_phone_versions_and_not_browsers(client):
    """A phone's call to /api/v1 shows on /metrics by version; a browser's does not."""
    clients.reset()  # the counts live in the process, so other tests' calls would show
    client.get("/api/v1/home", headers={"User-Agent": "Mozilla/5.0 (iPhone)"})
    assert "phone_" not in client.get("/metrics").text
    client.get(
        "/api/v1/home", headers={"User-Agent": "Redditvault/0.2.3 (10; iOS 26.1)"}
    )
    text = client.get("/metrics").text
    labels = '{version="0.2.3",build="10",os="26.1"}'
    assert f"redditvault_phone_requests_total{labels} 1\n" in text
    assert f"redditvault_phone_last_seen_timestamp_seconds{labels} " in text
    clients.reset()


def test_serve_runs_the_app_on_port_5000(monkeypatch, tmp_path):
    """``python -m webapp serve`` is what the image runs, on the port the cluster expects."""
    import uvicorn  # pylint: disable=import-outside-toplevel
    from webapp import __main__ as command  # pylint: disable=import-outside-toplevel
    from webapp import config  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(config.Config, "DATABASE_URI", f"sqlite:///{tmp_path}/v.db")
    served = {}
    monkeypatch.setattr(
        uvicorn, "run", lambda app, host, port: served.update(app=app, port=port)
    )
    assert command.main(["serve"]) == 0
    assert served["port"] == 5000
    assert served["app"].title == "redditvault"


def test_a_reddit_link_on_a_page_follows_the_reddit_client_setting(
    client, user, saved_item
):
    """Straight to Reddit by default; through the opening page once a client is chosen."""
    permalink = "https://reddit.com/r/homelab/comments/abc123"
    page = client.get("/").text
    assert f'href="{permalink}"' in page
    assert 'href="/open/reddit"' in page  # the way to the setting
    setting = client.get("/open/reddit")
    assert setting.status_code == 200
    assert f"app.css?v={runtime.common.version}" in setting.text
    reddit_links.choose(runtime.db, "narwhal")
    page = client.get("/").text
    assert f'href="{permalink}"' not in page
    assert "/open/reddit?u=https%3A%2F%2Freddit.com%2Fr%2Fhomelab" in page


def test_the_notifications_page_lists_what_was_sent(client, app, user):
    notify.keep(app.state.db, "Problem: the sync failed", "Reddit said no", "sent")
    page = client.get("/notifications")
    assert page.status_code == 200
    assert "Problem: the sync failed" in page.text
    assert 'href="/notifications"' in client.get("/").text
