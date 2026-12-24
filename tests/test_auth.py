"""Tests for the Reddit connect routes."""

# pylint: disable=redefined-outer-name,unused-argument,missing-function-docstring  # fixtures are injected by name

from urllib.parse import parse_qs, urlparse

from webapp import store


def _state(client) -> str:
    location = client.get("/auth/login").headers["location"]
    return parse_qs(urlparse(location).query)["state"][0]


def test_login_redirect(client):
    resp = client.get("/auth/login")
    assert resp.status_code == 302
    assert resp.headers["location"].startswith(
        "https://www.reddit.com/api/v1/authorize"
    )


def test_callback_missing_state(client):
    resp = client.get("/auth/callback?code=test")
    assert resp.status_code == 302
    assert "Invalid state" in client.get("/").text


def test_callback_wrong_state(client):
    _state(client)
    assert client.get("/auth/callback?state=forged&code=x").status_code == 302
    assert "Invalid state" in client.get("/").text


def test_callback_error_param(client):
    state = _state(client)
    resp = client.get(f"/auth/callback?state={state}&error=access_denied")
    assert resp.status_code == 302
    assert "Reddit authorization failed: access_denied" in client.get("/").text


def test_callback_connects_the_account(client, reddit_server):
    token = {"access_token": "a", "refresh_token": "r", "expires_in": 3600}
    reddit_server.on("POST /api/v1/access_token", (200, {}, token))
    reddit_server.on("GET /api/v1/me", (200, {}, {"id": "t1", "name": "luke"}))
    state = _state(client)
    resp = client.get(f"/auth/callback?state={state}&code=abc")
    assert (resp.status_code, resp.headers["location"]) == (302, "/")
    user = store.find_user()
    assert (user.username, user.access_token, user.refresh_token) == ("luke", "a", "r")
    page = client.get("/").text
    assert "Connected u/luke. Syncing your saved items now." in page
    assert "Connected u/luke." not in client.get("/").text  # a notice shows once


def test_a_code_reddit_no_longer_takes_asks_to_try_again(client, reddit_server):
    """Reddit answers it with a 200 that holds an error and no token."""
    reddit_server.on("POST /api/v1/access_token", (200, {}, {"error": "invalid_grant"}))
    resp = client.get(f"/auth/callback?state={_state(client)}&code=used")
    assert (resp.status_code, resp.headers["location"]) == (302, "/")
    assert "Failed to get access token. Please try again." in client.get("/").text
    assert store.find_user() is None


def test_reconnecting_as_another_account_is_refused(client, user, reddit_server):
    """The vault belongs to the first account: a second one must not be stored."""
    token = {
        "access_token": "b-token",
        "refresh_token": "b-refresh",
        "expires_in": 3600,
    }
    reddit_server.on("POST /api/v1/access_token", (200, {}, token))
    reddit_server.on("GET /api/v1/me", (200, {}, {"id": "other", "name": "bob"}))
    resp = client.get(f"/auth/callback?state={_state(client)}&code=abc")
    assert resp.status_code == 302
    assert len(store.get_db().all("SELECT id FROM users")) == 1
    kept = store.get_user(user.id)
    assert (kept.access_token, kept.refresh_token) == (
        "fake-access-token",
        "fake-refresh-token",
    )
    page = client.get("/").text
    assert "This vault is connected to u/testuser" in page
    assert "Connected u/bob" not in page
