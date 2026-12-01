"""Which Host headers the unkeyed routes answer: a hostile name that resolves to this machine
(DNS rebinding) must not read the vault or mint a key."""

# pylint: disable=redefined-outer-name,unused-argument,missing-function-docstring  # fixtures are injected by name

from fastapi.testclient import TestClient
from webapp import store
from webapp.app import create_app

EVIL = {"Host": "evil.example"}


def test_pages_refuse_an_unknown_host(client, user, saved_item):
    resp = client.get("/", headers=EVIL)
    assert resp.status_code == 400
    assert "Test Post Title" not in resp.text


def test_key_routes_refuse_an_unknown_host_and_create_nothing(client, user):
    resp = client.post(
        "/api/keys",
        json={"name": "x"},
        headers={**EVIL, "Origin": "http://evil.example"},
    )
    assert resp.status_code == 400
    assert client.get("/api/keys", headers=EVIL).status_code == 400
    assert store.list_api_keys(user.id) == []


def test_localhost_with_a_port_and_the_redirect_uris_host_work(config, user):
    app = create_app(
        type(
            "C",
            (config,),
            {"REDDIT_REDIRECT_URI": "https://vault.example.net/auth/callback"},
        )
    )
    client = TestClient(app, follow_redirects=False)
    for host in (
        "localhost:5050",
        "127.0.0.1",
        "[::1]:5050",
        "VAULT.example.net",
        "vault.example.net:443",
    ):
        assert client.get("/", headers={"Host": host}).status_code == 200, host


def test_probes_and_the_keyed_api_take_any_host(client, api_key, user, reddit_server):
    assert client.get("/health", headers=EVIL).status_code == 200
    assert client.get("/metrics", headers=EVIL).status_code == 200
    reddit_server.on(
        "GET /user/testuser/saved", (200, {}, {"data": {"children": [], "after": None}})
    )
    resp = client.post(
        "/api/sync",
        json={},
        headers={"Host": "redditvault.custom.svc", "X-API-Key": api_key[0]},
    )
    assert resp.status_code == 200


def test_allowed_hosts_overrides_the_default(config, user):
    app = create_app(type("C", (config,), {"ALLOWED_HOSTS": "vault.lan, other.lan"}))
    client = TestClient(app, follow_redirects=False)
    assert client.get("/", headers={"Host": "other.lan"}).status_code == 200
    assert client.get("/", headers={"Host": "localhost"}).status_code == 400
