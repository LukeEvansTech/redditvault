"""Tests for the API routes: the key-authenticated JSON the sync CronJob and scripts call."""

# pylint: disable=redefined-outer-name,unused-argument,missing-function-docstring  # fixtures are injected by name

import pytest
from webapp import store


@pytest.fixture
def key(api_key):
    return {"Authorization": f"Bearer {api_key[0]}"}


def test_stats_unauthenticated(client):
    resp = client.get("/api/stats")
    assert resp.status_code == 401
    assert resp.json() == {"error": "Authentication required"}


def test_stats_with_api_key(client, key, saved_item):
    resp = client.get("/api/stats", headers=key)
    assert resp.status_code == 200
    assert resp.json()["total"] >= 1


def test_update_item_state(client, key, saved_item):
    resp = client.post(
        f"/api/item/{saved_item.reddit_id}/state", json={"reviewed": True}, headers=key
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["success"] is True
    assert data["state"]["reviewed"] is True


def test_update_item_state_not_found(client, key):
    resp = client.post(
        "/api/item/nonexistent/state", json={"reviewed": True}, headers=key
    )
    assert resp.status_code == 404


def test_state_needs_a_key(client, saved_item):
    resp = client.post(
        f"/api/item/{saved_item.reddit_id}/state", json={"reviewed": True}
    )
    assert resp.status_code == 401


def test_sync_status(client, key):
    resp = client.get("/api/sync/status", headers=key)
    assert resp.status_code == 200
    assert "sync_in_progress" in resp.json()


def test_invalid_api_key(client):
    resp = client.get("/api/stats", headers={"Authorization": "Bearer bad-key"})
    assert resp.status_code == 401
    assert resp.json() == {"error": "Invalid API key"}


def test_api_key_via_x_api_key_header(client, api_key):
    raw_key, _ = api_key
    assert client.get("/api/stats", headers={"X-API-Key": raw_key}).status_code == 200


def test_sync_with_the_cronjobs_request(client, key, user, reddit_server):
    """What the CronJob sends: POST {} with the key, answered by the sync's own result."""
    reddit_server.on(
        "GET /user/testuser/saved", (200, {}, {"data": {"children": [], "after": None}})
    )
    resp = client.post(
        "/api/sync", json={}, headers={**key, "Content-Type": "application/json"}
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "success"


def test_sync_refused_while_another_runs(client, key, user):
    from fieldkit import runs  # pylint: disable=import-outside-toplevel

    with runs.only(store.get_db()):
        resp = client.post("/api/sync", json={}, headers=key)
    assert (resp.status_code, resp.json()) == (
        409,
        {"error": "Sync already in progress"},
    )


def test_sync_needs_a_key(client):
    assert client.post("/api/sync", json={}).status_code == 401


def test_unsave_unknown_item(client, key, user):
    resp = client.post("/api/item/nope/unsave", headers=key)
    assert (resp.status_code, resp.json()) == (400, {"error": "Item not found"})


def test_key_routes(client, user):
    made = client.post("/api/keys", json={"name": "cron"})
    assert made.status_code == 200
    assert len(made.json()["key"]) == 64
    assert client.post("/api/keys", json={"name": " "}).status_code == 400
    listed = client.get("/api/keys").json()
    assert [k["name"] for k in listed] == ["cron"]
    assert "key" not in listed[0]
    assert client.delete(f"/api/keys/{made.json()['id']}").json() == {"success": True}
    assert client.delete("/api/keys/999").status_code == 404
