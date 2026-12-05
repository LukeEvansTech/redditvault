"""Which Host headers the routes answer: a hostile name that resolves to this machine
(DNS rebinding) must not read the vault."""

# pylint: disable=redefined-outer-name,unused-argument,missing-function-docstring  # fixtures are injected by name

import pytest
from fastapi.testclient import TestClient
from webapp.app import create_app

EVIL = {"Host": "evil.example"}


def test_pages_refuse_an_unknown_host(client, user, saved_item):
    resp = client.get("/", headers=EVIL)
    assert resp.status_code == 400
    assert "Test Post Title" not in resp.text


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


def test_probes_take_any_host(client):
    assert client.get("/health", headers=EVIL).status_code == 200
    assert client.get("/metrics", headers=EVIL).status_code == 200


def test_the_redirect_host_stays_allowed_beside_allowed_hosts(config, user):
    """Reddit sends the person back to the redirect address, so its host must answer."""
    app = create_app(
        type(
            "C",
            (config,),
            {
                "ALLOWED_HOSTS": "vault.lan",
                "REDDIT_REDIRECT_URI": "https://vault.example.net/auth/callback",
            },
        )
    )
    client = TestClient(app, follow_redirects=False)
    assert client.get("/", headers={"Host": "vault.example.net"}).status_code == 200


def test_a_non_ascii_host_fails_at_start_up_and_its_xn_form_works(config, user):
    with pytest.raises(ValueError):
        create_app(type("C", (config,), {"ALLOWED_HOSTS": "bücher.example"}))
    app = create_app(type("C", (config,), {"ALLOWED_HOSTS": "xn--bcher-kva.example"}))
    client = TestClient(app, follow_redirects=False)
    assert client.get("/", headers={"Host": "xn--bcher-kva.example"}).status_code == 200


def test_allowed_hosts_overrides_the_default(config, user):
    app = create_app(type("C", (config,), {"ALLOWED_HOSTS": "vault.lan, other.lan"}))
    client = TestClient(app, follow_redirects=False)
    assert client.get("/", headers={"Host": "other.lan"}).status_code == 200
    assert client.get("/", headers={"Host": "vault.lan"}).status_code == 200
    assert client.get("/", headers={"Host": "elsewhere.lan"}).status_code == 400


def test_with_no_host_configured_only_this_machine_is_answered(config, user):
    """No allow-list and no redirect address must not mean any host."""
    app = create_app(
        type("C", (config,), {"ALLOWED_HOSTS": "", "REDDIT_REDIRECT_URI": ""})
    )
    client = TestClient(app, follow_redirects=False)
    assert client.get("/", headers=EVIL).status_code == 400
    assert client.get("/", headers={"Host": "localhost:8000"}).status_code == 200


HTML = {"Accept": "text/html"}


def test_a_missing_page_gets_the_shared_not_found_page(client, user):
    resp = client.get("/no/such/page", headers=HTML)
    assert resp.status_code == 404
    assert "Page not found" in resp.text
    assert 'href="/design/app.css' in resp.text


def test_a_missing_api_path_still_answers_json(client, user):
    resp = client.get("/api/v1/no-such-thing", headers=HTML)
    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/json")


def test_the_not_found_page_refuses_an_unknown_host(client, user):
    resp = client.get("/no/such/page", headers=EVIL | HTML)
    assert resp.status_code == 400
    assert "Page not found" not in resp.text
