"""A post and a comment that share a short Reddit id are two items, everywhere the vault names
one. Every item here is invented and Reddit is the local stand-in."""

# pylint: disable=redefined-outer-name,unused-argument,missing-function-docstring  # fixtures are injected by name

import sqlite3
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from tests import legacy_models as old
from tests.test_storage_compat import _old_file, _shape
from webapp import store, threads, words
from webapp.app import create_app
from webapp.sync import sync_user_items

SAVED = "GET /user/testuser/saved"
POST, COMMENT = "t3_abc", "t1_abc"
ORDERS = pytest.mark.parametrize("first", [POST, COMMENT])
CREATED = 1700000000


def post(score=10, **more):
    data = {
        "id": "abc",
        "name": POST,
        "subreddit": "homelab",
        "author": "op",
        "permalink": "/r/homelab/comments/abc/a_post/",
        "score": score,
        "num_comments": 5,
        "created_utc": CREATED,
        "title": "A post",
        "url": "https://news.example/story",
        "is_self": False,
        **more,
    }
    return {"kind": "t3", "data": data}


def comment(score=20, thread="zzz", **more):
    data = {
        "id": "abc",
        "name": COMMENT,
        "subreddit": "python",
        "author": "someone",
        "permalink": f"/r/python/comments/{thread}/other/abc/",
        "score": score,
        "created_utc": CREATED,
        "body": "A comment",
        "link_title": "Another post",
        **more,
    }
    return {"kind": "t1", "data": data}


def listing(*children):
    return (200, {}, {"data": {"children": list(children), "after": None}})


def in_order(first, a, b):
    return (a, b) if first == POST else (b, a)


def sync(user, server, *children, full=False):
    server.requests.clear()  # the stand-in counts them to pick its answer
    server.on(SAVED, listing(*children))
    result = sync_user_items(user.id, full)
    assert result["status"] == "success"
    return result["new_items"], result["updated_items"]


def rows(app):
    found = app.state.db.all("SELECT * FROM saved_items ORDER BY id")
    return {r["reddit_fullname"]: dict(r) for r in found}


def other(name):
    return COMMENT if name == POST else POST


@pytest.fixture
def pair(app, user, reddit_server, no_copies):
    """Both items stored, in the order asked for."""

    def make(first):
        assert sync(user, reddit_server, *in_order(first, post(), comment())) == (2, 0)
        return user

    return make


@ORDERS
def test_syncs_keep_the_two_apart(app, pair, reddit_server, first):
    user = pair(first)
    held = rows(app)
    assert [r["reddit_id"] for r in held.values()] == ["abc", other(first)]
    assert (held[POST]["score"], held[COMMENT]["score"]) == (10, 20)
    assert (held[POST]["title"], held[COMMENT]["body"]) == ("A post", "A comment")

    store.archive_item(user.id, COMMENT)
    assert store.set_reviewed(user.id, POST, seen=False) is True
    # Notes from the old app must survive a full sync, even when the short ID is shared.
    store.get_db().run(
        "UPDATE saved_items SET notes = ? WHERE reddit_fullname = ?", "mine", POST
    )
    # Reddit lists them the other way round now, and one of them twice
    again = *in_order(other(first), post(11), comment(21)), post(11)
    assert sync(user, reddit_server, *again) == (0, 0)
    assert (rows(app)[POST]["score"], rows(app)[COMMENT]["score"]) == (10, 20)
    assert sync(user, reddit_server, *again, full=True) == (0, 3)

    now = rows(app)
    assert store.user_counts(user.id) == {"items": 1, "unreviewed": 0, "archived": 1}
    assert (now[POST]["score"], now[COMMENT]["score"]) == (11, 21)
    assert (now[POST]["num_comments"], now[COMMENT]["num_comments"]) == (5, None)
    state = {n: (r["reviewed"], r["archived"], r["notes"]) for n, r in now.items()}
    assert state == {POST: (1, 0, "mine"), COMMENT: (0, 1, None)}
    assert {n: r["reddit_id"] for n, r in now.items()} == {
        n: r["reddit_id"] for n, r in held.items()
    }


@ORDERS
def test_the_same_item_twice_is_still_refused(app, pair, first):
    pair(first)
    for row in rows(app).values():
        same = {k: v for k, v in row.items() if k not in ("id", "synced_at")}
        same |= {"reddit_id": "abc", "created_utc": datetime(2025, 1, 1)}
        with pytest.raises(sqlite3.IntegrityError):
            store.insert_item(**same)
    assert len(rows(app)) == 2


@ORDERS
def test_a_short_id_keeps_its_item_and_a_fullname_names_either(
    client, app, user, reddit_server, no_copies, first
):
    one, two = in_order(first, post(), comment())
    sync(user, reddit_server, one)
    before = client.get("/api/v1/items/abc").json()
    # The other of the pair is not stored: its fullname is not answered with this one.
    assert client.get(f"/api/v1/items/{other(first)}").status_code == 404
    refused = client.post(f"/api/v1/items/{other(first)}/review", json={"seen": False})
    assert refused.status_code == 404
    assert client.get(f"/api/v1/items/{first}").json() == before

    sync(user, reddit_server, two, one)
    assert client.get("/api/v1/items/abc").json() == before
    listed = client.get("/api/v1/items").json()["items"]
    assert {(i["id"], i["kind"]) for i in listed} == {
        ("abc", before["kind"]),
        (other(first), "comment" if first == POST else "post"),
    }
    for item in listed:
        assert client.get(f"/api/v1/items/{item['id']}").json()["kind"] == item["kind"]


@ORDERS
def test_review_changes_only_the_item_named(client, app, pair, first):
    pair(first)

    def reviewed():
        return {n for n, r in rows(app).items() if r["reviewed"]}

    second = other(first)
    done = client.post(f"/api/v1/items/{second}/review", json={"seen": False})
    assert done.status_code == 200 and reviewed() == {second}
    stale = client.post(f"/api/v1/items/{second}/review", json={"seen": False})
    assert (stale.status_code, stale.json()["current"]) == (409, True)
    assert client.post("/item/abc/review", data={"seen": "0"}).status_code == 303
    assert reviewed() == {first, second}
    assert client.post(f"/item/{second}/review", data={"seen": "1"}).status_code == 303
    assert reviewed() == {first}


@ORDERS
@pytest.mark.parametrize("phone", [True, False])
def test_unsave_and_save_again_reach_only_the_item_named(
    client, app, pair, reddit_server, first, phone
):
    user, second = pair(first), other(first)

    def act(key, action):
        if phone:
            body = {"seen": action == "save"}
            r = client.post(f"/api/v1/items/{key}/{action}", json=body)
            assert r.status_code == 200 and r.json()["item"]["id"] == key
        else:
            r = client.post(f"/item/{key}/{action}", data={"next": "/"})
            assert r.status_code == 303

    def archived():
        found = client.get("/api/v1/unsaved").json()["items"]
        assert len(found) == sum(r["archived"] for r in rows(app).values())
        return [i["id"] for i in found]

    act("abc", "unsave")
    assert archived() == ["abc"]
    act(second, "unsave")
    assert archived() == [second, "abc"]
    act("abc", "save")
    assert archived() == [second]
    act(second, "save")
    assert archived() == []
    assert app.state.db.all("SELECT * FROM unsaved") == []
    sent = [q["body"] for q in reddit_server.to("POST /api/unsave")]
    assert sent == [f"id={first}", f"id={second}"]
    sent = [q["body"] for q in reddit_server.to("POST /api/save")]
    assert sent == [f"id={first}", f"id={second}"]
    # A fullname records the unsave under the row's own key.
    assert store.archive_item(user.id, first)
    assert app.state.db.one("SELECT reddit_id FROM unsaved")["reddit_id"] == "abc"


@ORDERS
def test_the_page_a_post_links_to_is_the_posts_alone(app, pair, first):
    user = pair(first)

    def queued():
        return [r["key"] for r in app.state.db.all("SELECT key FROM fk_archive")]

    key = rows(app)[POST]["reddit_id"]
    store.queue_pages(user.id)
    store.queue_pages(user.id)
    assert queued() == [key]
    assert store.linked_page(key) == ("https://news.example/story", "A post")
    assert store.linked_page(rows(app)[COMMENT]["reddit_id"]) is None
    store.archive_item(user.id, COMMENT)
    assert queued() == [key]
    store.archive_item(user.id, POST)
    assert not queued()


def _comments(*found):
    return [{"kind": "t1", "data": {"created_utc": CREATED, **c}} for c in found]


def _thread(thread, *found):
    top = {"id": thread, "title": "T", "author": "op", "created_utc": CREATED}
    top |= {"is_self": True, "selftext": "the post"}
    return (
        200,
        {},
        [
            {"data": {"children": [{"kind": "t3", "data": top}]}},
            {"data": {"children": _comments(*found)}},
        ],
    )


@ORDERS
def test_threads_are_asked_for_and_kept_by_the_posts_own_id(
    client, app, user, reddit_server, first
):
    gone = {"id": "abc", "parent_id": "t3_zzz", "author": "[deleted]"}
    reddit_server.on("GET /comments/abc", _thread("abc"))
    reddit_server.on(
        "GET /comments/zzz", _thread("zzz", gone | {"body": "[deleted]", "score": 1})
    )
    reddit_server.on(SAVED, listing(*in_order(first, post(), comment())))
    assert sync_user_items(user.id)["status"] == "success"
    assert store.copied_threads() == {"abc", "zzz"}
    assert store.due_threads(user.id) == []
    # What the vault held of each fills in only its own thread.
    assert threads.load("zzz")["comments"]["abc"]["body"] == "A comment"
    assert not threads.load("abc")["comments"]
    held = rows(app)
    page = client.get(f"/item/{held[COMMENT]['reddit_id']}/copy").text
    assert f"{words.SAVED_COMMENT}</h2>" in page and 'href="?page=1#abc"' in page
    page = client.get(f"/item/{held[POST]['reddit_id']}/copy").text
    assert f"{words.SAVED_COMMENT}</h2>" not in page


@ORDERS
def test_one_thread_can_hold_both(client, app, user, reddit_server, first):
    """The comment sits in the post's own thread: its parent, ``t3_abc``, is not itself."""
    own = {"id": "abc", "parent_id": POST, "author": "someone", "body": "A comment"}
    reply = {"id": "c2", "parent_id": COMMENT, "author": "b", "body": "A reply"}
    reddit_server.on("GET /comments/abc", _thread("abc", own, reply))
    both = in_order(first, post(), comment(thread="abc"))
    reddit_server.on(SAVED, listing(*both))
    assert sync_user_items(user.id)["status"] == "success"
    assert threads.top_of(threads.load("abc"), "c2") == "abc"
    for name, row in rows(app).items():
        page = client.get(f"/item/{row['reddit_id']}/copy")
        assert page.status_code == 200
        assert page.text.count(f">{words.SAVED_BADGE}<") == 1
        said = page.text.index(f">{words.SAVED_BADGE}<")
        assert (said > page.text.index('<article id="abc"')) == (name == COMMENT)


@ORDERS
def test_a_vault_from_the_old_code_takes_the_second_and_can_go_back(
    tmp_path, reddit_server, no_copies, first
):
    path = _old_file(tmp_path / "old.db")
    shape = _shape(path)
    engine = create_engine(f"sqlite:///{path}")
    with Session(engine) as s:
        s.add(old.User(reddit_id="test123", username="testuser", access_token="a"))
        s.add(
            old.SavedItem(
                user_id=1,
                reddit_id="abc",
                reddit_fullname=first,
                item_type="post" if first == POST else "comment",
                subreddit="homelab",
                permalink="https://reddit.com/r/homelab/comments/abc/a_post/",
                created_utc=datetime(2025, 1, 1),
                score=1,
                reviewed=True,
                archived=True,
                notes="kept",
            )
        )
        s.commit()

    settings = {
        "DATABASE_URI": f"sqlite:///{path}",
        "SECRET_KEY": "x",
        "REDDIT_USER_AGENT": "TestAgent/1.0",
        "REDDIT_API_BASE": reddit_server.url,
        "REDDIT_SLEEP": lambda _: None,
    }
    app = create_app(type("C", (), settings))
    store.update_user(1, token_expires_at=datetime(2100, 1, 1))
    user = store.get_user(1)
    both = (post(), comment())
    assert sync(user, reddit_server, *both) == (1, 0)
    assert sync(user, reddit_server, *both, full=True) == (0, 2)
    client = TestClient(app, base_url="http://localhost", follow_redirects=False)
    assert client.get("/api/v1/items/abc").json()["notes"] == "kept"
    assert _shape(path) == shape

    with Session(engine) as s:  # the old code, after a rollback
        find = select(old.SavedItem).where(old.SavedItem.user_id == 1)
        row = s.scalars(find.where(old.SavedItem.reddit_id == "abc")).one()
        assert (row.reddit_fullname, row.reviewed, row.archived, row.notes) == (
            first,
            True,
            True,
            "kept",
        )
        row = s.scalars(find.where(old.SavedItem.reddit_id == other(first))).one()
        assert (row.reddit_fullname, row.reviewed, row.archived) == (
            other(first),
            False,
            False,
        )
    engine.dispose()
