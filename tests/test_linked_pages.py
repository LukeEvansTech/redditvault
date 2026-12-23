"""The pages saved posts link to, sent to the archive at the end of a sync. Every page here is
invented, and the archive is a stand-in."""

# pylint: disable=redefined-outer-name,unused-argument,missing-function-docstring  # fixtures are injected by name

import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fieldkit import archive, net
from webapp import store
from webapp.sync import sync_user_items, unsave_user_item

pytestmark = pytest.mark.usefixtures("no_copies")
TOKEN = "invented-" + "token"
WAITING = "redditvault_archive_oldest_unsent_timestamp_seconds "


@pytest.fixture
def there(app, monkeypatch):
    """The archive: what it holds, and the status it answers instead of doing its work."""
    service = SimpleNamespace(held=[], status=200)

    def request(method, url, *, json_body, bearer, **_kw):
        assert bearer == TOKEN
        body: dict = {"result": False, "ids": []}
        if service.status == 200 and url.endswith("/raindrop"):
            service.held.append(json_body)
            body = {"item": {"_id": len(service.held)}}
        return net.Response(service.status, {}, json.dumps(body).encode(), 0, 1, 0)

    monkeypatch.setattr(archive.net, "request", request)
    monkeypatch.setattr(archive, "PAUSE", 0)
    app.config["ARCHIVE_TOKEN"] = TOKEN
    return service


def save(user, rid, url="https://news.example/story", **more):
    store.insert_item(
        **{
            "user_id": user.id,
            "reddit_id": rid,
            "reddit_fullname": f"t3_{rid}",
            "item_type": "post",
            "subreddit": "homelab",
            "permalink": f"https://reddit.com/r/homelab/comments/{rid}/x/",
            "created_utc": datetime(2020, 1, 1),
            "title": f"Post {rid}",
            "url": url,
            "is_self": False,
            **more,
        }
    )


def sync(user):
    with patch("webapp.sync.reddit.saved_pages", side_effect=lambda *a, **k: iter([])):
        assert sync_user_items(user.id)["status"] == "success"


def last_run(app):
    db = app.state.db
    run = db.one("SELECT id, status FROM runs ORDER BY id DESC LIMIT 1")
    found = db.all("SELECT name, error FROM run_sources WHERE run_id = ?", run["id"])
    return run["status"], {r["name"]: r["error"] for r in found}


def waiting(client):
    return float(client.get("/metrics").text.split("\n" + WAITING)[1].split()[0])


def test_the_page_of_every_post_still_saved_is_sent_once(app, client, user, there):
    save(user, "a", "https://news.example/?a=1&amp;b=2", title="Fast &amp; quiet")
    save(user, "gone", "https://news.example/gone", archived=True)
    sync(user)
    sync(user)
    assert there.held == [
        {
            "link": "https://news.example/?a=1&b=2",
            "title": "Fast & quiet",
            "tags": ["redditvault"],
            "pleaseParse": {},
        }
    ]
    assert waiting(client) == 0 and "linked pages" not in last_run(app)[1]


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "/r/homelab/comments/x/",
        "https://www.reddit.com/gallery/x",
        "https://i.redd.it/x",
        "https://v.redd.it/x",
        "https://youtu.be/x",
        "https://m.youtube.com/watch?v=x",
        "https://news.example/photo.JPG",
        "ftp://news.example/x",
        "https://[broken/x",
    ],
)
def test_an_address_that_is_no_page_is_not_sent(user, there, url):
    save(user, "a", url)
    sync(user)
    assert not there.held


def test_a_site_whose_name_only_ends_the_same_is_a_page(user, there):
    save(user, "a", "https://notreddit.com/x")
    sync(user)
    assert len(there.held) == 1


def test_a_text_post_and_a_comment_are_not_sent(user, there):
    save(user, "a", is_self=True)
    save(user, "b", item_type="comment", is_self=None)
    sync(user)
    assert not there.held


def test_an_outage_is_on_the_run_and_the_next_sync_sends_it(app, client, user, there):
    save(user, "a")
    there.status = 503
    sync(user)
    status, sources = last_run(app)
    assert status == "partial" and sources["reddit"] is None
    assert sources["linked pages"] == "The archive did not take a page (HTTP 503)"
    assert waiting(client) > 0
    there.status = 200
    sync(user)
    assert len(there.held) == 1 and waiting(client) == 0


def test_a_fault_in_sending_leaves_the_sync_a_success(app, user, there, monkeypatch):
    def broken(_user_id):
        raise OSError("disk")

    monkeypatch.setattr(store, "queue_pages", broken)
    sync(user)
    status, sources = last_run(app)
    assert status == "partial" and sources["linked pages"].endswith("(OSError)")


def test_an_unsave_takes_back_only_a_page_not_sent_yet(app, client, user, there):
    save(user, "sent")
    sync(user)
    save(user, "late")
    there.status = 503
    sync(user)
    with patch("webapp.sync.reddit.unsave"):
        for rid in ("sent", "late"):
            assert unsave_user_item(user.id, rid)["status"] == "success"
    there.status = 200
    sync(user)
    assert len(there.held) == 1 and waiting(client) == 0
    assert [r["key"] for r in app.state.db.all("SELECT key FROM fk_archive")] == [
        "sent"
    ]


def test_without_a_token_nothing_is_queued_or_sent(app, client, user, there):
    app.config["ARCHIVE_TOKEN"] = ""
    save(user, "a")
    sync(user)
    assert not there.held and waiting(client) == 0
    assert not app.state.db.all("SELECT * FROM fk_archive")
