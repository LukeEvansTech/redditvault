"""The API keys are gone: no key header buys anything, no route or page names one, and a
database file that still holds the old tables opens."""

# pylint: disable=redefined-outer-name,unused-argument,missing-function-docstring,too-many-arguments,too-many-positional-arguments  # fixtures are injected by name

import secrets
import sqlite3

import pytest
from fastapi.testclient import TestClient
from webapp import auth, store, views
from webapp.app import create_app
from webapp.store import SCHEMA

REMOVED = (
    ("get", "/api/stats"),
    ("get", "/api/keys"),
    ("post", "/api/keys"),
    ("delete", "/api/keys/1"),
    ("post", "/api/sync"),
    ("get", "/api/sync/status"),
    ("post", "/api/item/abc123/state"),
    ("post", "/api/item/abc123/unsave"),
    ("get", "/settings/api-keys"),
    ("post", "/settings/api-keys"),
    ("post", "/settings/api-keys/1/revoke"),
)
GONE = ("/api/", "/settings/api-keys", "api-keys", "X-API-Key")
KEY_HEADERS = ({"X-API-Key": secrets.token_hex(32)}, {"Authorization": "Bearer abc"})


@pytest.mark.parametrize("headers", KEY_HEADERS)
@pytest.mark.parametrize("method,path", REMOVED)
def test_removed_routes_answer_404_with_or_without_a_key(
    client, user, saved_item, method, path, headers
):
    assert getattr(client, method)(path, headers=headers).status_code == 404
    assert getattr(client, method)(path).status_code == 404


@pytest.mark.parametrize("headers", KEY_HEADERS)
def test_a_key_header_changes_nothing_on_kept_routes(client, user, saved_item, headers):
    for path in ("/", "/search?q=test", "/health"):
        plain, keyed = client.get(path), client.get(path, headers=headers)
        assert (keyed.status_code, keyed.text) == (plain.status_code, plain.text)
    seen = {"seen": "0"}
    assert (
        client.post("/item/abc123/review", data=seen, headers=headers).status_code
        == 303
    )
    evil = {"Origin": "https://evil.example", **headers}
    assert (
        client.post("/item/abc123/review", data=seen, headers=evil).status_code == 403
    )


@pytest.mark.parametrize(
    "path",
    [
        "/runs/now",
        "/item/abc123/review",
        "/item/abc123/unsave",
        "/item/abc123/save",
        "/open/reddit",
    ],
)
@pytest.mark.parametrize(
    "headers",
    [{"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}],
)
def test_every_post_route_refuses_a_cross_origin_request(
    client, user, saved_item, path, headers
):
    assert client.post(path, headers=headers).status_code == 403
    assert store.get_item(user.id, "abc123").reviewed is False


def test_the_post_routes_tested_are_all_the_post_routes(app):
    # The routers' own routes, and the ones added on the app itself (Run now).
    posts = {
        r.path
        for router in (views.router, auth.router, app.router)
        for r in router.routes
        if "POST" in getattr(r, "methods", ())
        and not getattr(r, "path", "").startswith("/api/")
    }
    assert posts == {
        "/runs/now",
        "/item/{item_id}/review",
        "/item/{item_id}/unsave",
        "/item/{item_id}/save",
        "/open/reddit",
    }


def test_no_page_or_static_file_names_a_removed_route(client, user, saved_item):
    pages = ["/", "/search?q=test", "/category/Self-Hosting%20%26%20Homelab"]
    for path in pages:
        resp = client.get(path)
        assert resp.status_code == 200, path
        for text in GONE:
            assert text not in resp.text, (path, text)


def test_a_file_that_still_holds_key_and_user_rows_opens(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as c:
        c.executescript(SCHEMA)
        c.execute("INSERT INTO users (id, reddit_id, username) VALUES (1, 'u', 'luke')")
        c.execute(
            "INSERT INTO api_keys (user_id, key_hash, name, is_active) "
            "VALUES (1, ?, 'cron', 1)",
            (secrets.token_hex(32),),
        )
        c.execute(
            "INSERT INTO saved_items (user_id, reddit_id, reddit_fullname, item_type,"
            " subreddit, permalink, created_utc, title, category) VALUES"
            " (1, 'i1', 't3_i1', 'post', 'homelab', 'p', '2025-01-01 00:00:00.000000',"
            " 'An old save', 'Tech')"
        )
    app = create_app(
        type("C", (), {"DATABASE_URI": f"sqlite:///{path}", "SECRET_KEY": "x"})
    )
    page = TestClient(app, base_url="http://localhost").get("/")
    assert page.status_code == 200
    assert "An old save" in page.text
    with sqlite3.connect(path) as c:  # still there for the previous image
        assert c.execute("SELECT count(*) FROM api_keys").fetchone() == (1,)
