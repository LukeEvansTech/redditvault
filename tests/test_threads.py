"""Tests for the copies of whole threads: reading one, joining two, and its page."""

# pylint: disable=redefined-outer-name,unused-argument,missing-function-docstring  # fixtures are injected by name

import re
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from webapp import store, threads, words
from webapp.sync import sync_user_items

SAVED = "GET /user/testuser/saved"
MORE = "GET /api/morechildren"
NOW = int(datetime.now(UTC).timestamp())


def comment(cid, parent="t3_abc123", body=None, replies=None, **more):
    data = {
        "id": cid,
        "parent_id": parent,
        "author": f"by_{cid}",
        "body": body or f"text of {cid}",
        "score": 1,
        "created_utc": NOW,
        "replies": {"data": {"children": replies}} if replies else "",
        **more,
    }
    return {"kind": "t1", "data": data}


def stub(parent, *ids):
    return {"kind": "more", "data": {"parent_id": parent, "children": list(ids)}}


def page(*children, post=None):
    data = {
        "id": "abc123",
        "title": "A post",
        "author": "op",
        "selftext": "the post",
        "is_self": True,
        "created_utc": NOW,
        **(post or {}),
    }
    listing = {"data": {"children": list(children)}}
    return (200, {}, [{"data": {"children": [{"kind": "t3", "data": data}]}}, listing])


def things(*children):
    return (200, {}, {"json": {"errors": [], "data": {"things": list(children)}}})


@pytest.fixture
def vault(app, user, saved_item, reddit_server):
    """One saved post, and a saved list with nothing new in it."""
    reddit_server.on(SAVED, (200, {}, {"data": {"children": [], "after": None}}))
    reddit_server.on("GET /comments/abc123", page(comment("c1")))
    return user


def copy():
    held = threads.load("abc123")
    assert held is not None
    return held


def make_due(app):
    app.state.db.run("UPDATE threads SET due = '2020-01-01 00:00:00.000000'")


def a_week_on(app):
    make_due(app)
    app.state.db.run("UPDATE threads SET copied = '2020-01-01 00:00:00.000000'")


def last_run(app):
    run = app.state.db.one("SELECT * FROM runs ORDER BY id DESC LIMIT 1")
    rows = app.state.db.all("SELECT * FROM run_sources WHERE run_id = ?", run["id"])
    return run["status"], {r["name"]: r["error"] for r in rows}


def test_a_sync_copies_every_comment_reddit_gives(vault, reddit_server, app):
    reddit_server.on(
        "GET /comments/abc123",
        page(
            comment("c1", replies=[comment("c2", "t1_c1", replies=[stub("t1_c2")])]),
            stub("t3_abc123", "c4", "c5", "c6"),
        ),
        page(comment("c2", "t1_c1", replies=[comment("c3", "t1_c2")])),
    )
    # Reddit caps an answer without saying so: c5 comes only when asked again, c6 never does
    reddit_server.on(
        MORE,
        things(comment("c4"), stub("t1_c4", "c7")),
        things(comment("c5"), comment("c7", "t1_c4")),
        things(),
    )
    assert sync_user_items(vault.id)["status"] == "success"
    assert set(copy()["comments"]) == {"c1", "c2", "c3", "c4", "c5", "c7"}
    row = store.get_thread("abc123")
    assert (row.comments, row.missing) == (6, 1)
    asked = [
        parse_qs(urlsplit(r["target"]).query)["children"]
        for r in reddit_server.to(MORE)
    ]
    assert asked == [["c4,c5,c6"], ["c7,c5,c6"], ["c6"]]
    assert "comment=c2" in reddit_server.to("GET /comments/abc123")[1]["target"]
    assert last_run(app) == ("success", {"reddit": None})
    # copied: the next sync leaves it alone
    sync_user_items(vault.id)
    assert len(reddit_server.to("GET /comments/abc123")) == 2


def test_a_later_copy_keeps_what_is_gone_and_adds_what_is_new(
    vault, reddit_server, app
):
    media = {"media_metadata": {"m1": {"status": "valid"}}}
    first = page(comment("c1"), comment("c2"), comment("c3"), post=media)
    gone = {
        "title": "[deleted by user]",
        "selftext": "[removed]",
        "author": "[deleted]",
        "score": 9,
    }
    second = page(
        comment("c1", body="[deleted]", author="[deleted]"),
        comment("c2", body="edited"),
        comment("c4"),
        post=gone,
    )
    reddit_server.on("GET /comments/abc123", first, second)
    sync_user_items(vault.id)
    a_week_on(app)
    sync_user_items(vault.id)
    held = copy()
    post = held["post"]
    assert (post["title"], post["selftext"], post["author"], post["score"]) == (
        "A post",
        "the post",
        "op",
        9,
    )
    assert post["media_metadata"] == media["media_metadata"]
    c1 = held["comments"]["c1"]
    assert (c1["body"], c1["author"]) == ("text of c1", "by_c1")
    assert held["comments"]["c2"]["body"] == "edited"
    assert set(held["comments"]) == {"c1", "c2", "c3", "c4"}
    assert store.get_thread("abc123").due is None  # settled: two copies, no third


def test_an_old_thread_is_copied_once(vault, reddit_server):
    old = {"created_utc": NOW - 40 * 86400}
    reddit_server.on("GET /comments/abc123", page(comment("c1"), post=old))
    sync_user_items(vault.id)
    assert store.get_thread("abc123").due is None


def test_a_young_thread_is_due_again_in_a_week(vault):
    sync_user_items(vault.id)
    wait = store.get_thread("abc123").due - datetime.utcnow()
    assert timedelta(days=6) < wait <= timedelta(days=7)


@pytest.mark.parametrize("status", [403, 404])
def test_a_refused_thread_is_asked_for_three_times(vault, reddit_server, app, status):
    reddit_server.on("GET /comments/abc123", (status, {}, {}))
    for n in (1, 2, 3):
        assert sync_user_items(vault.id)["status"] == "success"
        assert len(reddit_server.to("GET /comments/abc123")) == n
        sync_user_items(vault.id)  # not due again the same day
        assert len(reddit_server.to("GET /comments/abc123")) == n
        app.state.db.run(
            "UPDATE threads SET due = '2020-01-01 00:00:00.000000' WHERE due IS NOT NULL"
        )
    sync_user_items(vault.id)
    assert len(reddit_server.to("GET /comments/abc123")) == 3


def test_a_refusal_leaves_the_copy_held(vault, reddit_server, app):
    reddit_server.on(
        "GET /comments/abc123", page(comment("c1")), (403, {}, {"reason": "private"})
    )
    sync_user_items(vault.id)
    make_due(app)
    sync_user_items(vault.id)
    assert set(copy()["comments"]) == {"c1"}
    assert store.copied_threads() == {"abc123"}


def _save(user, rid, **more):
    fields = {
        "user_id": user.id,
        "reddit_id": rid,
        "reddit_fullname": f"t3_{rid}",
        "item_type": "post",
        "subreddit": "homelab",
        "permalink": f"https://reddit.com/r/homelab/comments/{rid}/x/",
        "created_utc": datetime(2020, 1, 1),
        "title": rid,
        **more,
    }
    store.insert_item(**fields)


def test_an_outage_stops_the_copying_and_is_on_the_run(vault, reddit_server, app):
    for rid in ("p1", "p2", "p3", "p4"):
        _save(vault, rid)
    for rid in ("abc123", "p1", "p2", "p3", "p4"):
        reddit_server.on(f"GET /comments/{rid}", (503, {}, {}))
    assert sync_user_items(vault.id)["status"] == "success"
    assert last_run(app) == ("partial", {"reddit": None, "threads": "API error: 503"})
    asked = [r for r in reddit_server.requests if r["path"].startswith("/comments/")]
    assert len(asked) == 3
    # the three asked for wait until tomorrow; the rest go on with the next sync
    assert len(store.due_threads(vault.id)) == 2


def test_threads_that_keep_failing_do_not_hold_up_the_others(vault, reddit_server, app):
    for rid in ("bad1", "bad2"):
        _save(vault, rid)
    for rid in ("abc123", "bad1", "bad2"):
        reddit_server.on(f"GET /comments/{rid}", (500, {}, {}))
    sync_user_items(vault.id)
    make_due(app)
    _save(vault, "older", created_utc=datetime(2015, 1, 1))
    reddit_server.on("GET /comments/older", page(post={"id": "older"}))
    sync_user_items(vault.id)
    assert store.copied_threads() == {"older"}


def test_a_thread_is_put_off_before_it_is_read(vault, reddit_server, monkeypatch):
    """A read that takes the process down is not the first thing the restart does."""

    def killed(*args):
        raise SystemExit

    monkeypatch.setattr("webapp.sync.reddit.thread", killed)
    with pytest.raises(SystemExit):
        sync_user_items(vault.id)
    assert store.due_threads(vault.id) == []


def test_a_thread_that_cannot_be_stored_costs_only_itself(
    vault, reddit_server, app, monkeypatch
):
    _save(vault, "p1")
    reddit_server.on("GET /comments/p1", page(post={"id": "p1"}))
    keep = threads.keep

    def odd(user_id, thread_id, *found):
        if thread_id == "abc123":
            raise ValueError("odd")
        keep(user_id, thread_id, *found)

    monkeypatch.setattr(threads, "keep", odd)
    assert sync_user_items(vault.id)["status"] == "success"
    assert store.copied_threads() == {"p1"}
    assert last_run(app)[1]["threads"] == "A thread could not be stored (ValueError)"


def test_a_failure_part_way_keeps_what_was_read(vault, reddit_server, app):
    reddit_server.on(
        "GET /comments/abc123", page(comment("c1"), stub("t3_abc123", "c2"))
    )
    reddit_server.on(MORE, (500, {}, {}), things(comment("c2")))
    sync_user_items(vault.id)
    assert set(copy()["comments"]) == {"c1"}
    assert store.get_thread("abc123").missing == 1
    assert last_run(app)[1]["threads"] == "API error: 500"
    make_due(app)
    sync_user_items(vault.id)
    assert set(copy()["comments"]) == {"c1", "c2"}


def test_a_part_reddit_refuses_does_not_refuse_the_thread(vault, reddit_server, app):
    reddit_server.on(
        "GET /comments/abc123",
        page(comment("c1", replies=[stub("t1_c1")])),
        (404, {}, {}),
    )
    sync_user_items(vault.id)
    assert set(copy()["comments"]) == {"c1"}
    assert store.get_thread("abc123").refused == 0
    assert last_run(app) == ("success", {"reddit": None})


def test_a_part_that_always_fails_does_not_hide_the_rest(vault, reddit_server):
    ids = [f"n{i}" for i in range(150)]
    reddit_server.on("GET /comments/abc123", page(stub("t3_abc123", *ids)))
    rest = things(*[comment(i) for i in ids[100:]])
    reddit_server.on(MORE, (500, {}, {}), rest)
    sync_user_items(vault.id)
    assert set(copy()["comments"]) == set(ids[100:])
    assert store.get_thread("abc123").missing == 100


def test_what_an_older_copy_holds_is_not_missing(vault, reddit_server, app):
    reddit_server.on(
        "GET /comments/abc123",
        page(comment("c1"), comment("c2")),
        page(comment("c1"), stub("t3_abc123", "c2")),
    )
    reddit_server.on(MORE, things())
    sync_user_items(vault.id)
    make_due(app)
    sync_user_items(vault.id)
    row = store.get_thread("abc123")
    assert (row.comments, row.missing) == (2, 0)


def test_a_copy_finished_the_next_day_is_still_made_again(vault, reddit_server, app):
    sync_user_items(vault.id)
    make_due(app)
    sync_user_items(vault.id)
    assert store.get_thread("abc123").due > datetime.utcnow() + timedelta(days=6)


def test_reddit_refusing_everything_stops_and_says_so(vault, reddit_server, app):
    for n in range(12):
        _save(vault, f"p{n}")
        reddit_server.on(f"GET /comments/p{n}", (403, {}, {}))
    reddit_server.on("GET /comments/abc123", (403, {}, {}))
    sync_user_items(vault.id)
    assert last_run(app) == (
        "partial",
        {"reddit": None, "threads": "Reddit refused 10 threads in a row"},
    )
    assert len(store.due_threads(vault.id)) == 3


def test_a_huge_thread_stops_at_the_limit(vault, reddit_server, monkeypatch):
    monkeypatch.setattr("webapp.reddit.MAX_COMMENTS", 2)
    reddit_server.on(
        "GET /comments/abc123",
        page(comment("c1"), comment("c2"), stub("t3_abc123", "c3", "c4")),
    )
    sync_user_items(vault.id)
    assert (
        store.get_thread("abc123").comments,
        store.get_thread("abc123").missing,
    ) == (
        2,
        2,
    )
    assert not reddit_server.to(MORE)


@pytest.mark.parametrize(
    "notice",
    [
        "[ Removed by Reddit ]",
        "[ Removed by Reddit in response to a copyright notice. ]",
    ],
)
def test_reddits_own_removal_notice_replaces_nothing(notice):
    old = {"title": "A", "body": "words"}
    assert threads.join(old, {"title": notice, "body": notice}) == old


@pytest.mark.parametrize(
    "answer",
    [
        {},
        [],
        [{"data": {"children": []}}, {"data": {"children": []}}],
        page(comment("c1", parent=None))[2],
        page(post={"id": "another"})[2],
    ],
)
def test_an_answer_that_is_not_the_thread_stores_nothing(
    vault, reddit_server, app, answer
):
    reddit_server.on("GET /comments/abc123", (200, {}, answer))
    sync_user_items(vault.id)
    assert threads.load("abc123") is None and not store.copied_threads()
    assert last_run(app)[1]["threads"] == "Reddit returned an invalid thread."


def test_an_expired_token_is_refreshed_once_and_the_thread_read(vault, reddit_server):
    reddit_server.on("GET /comments/abc123", (401, {}, {}), page(comment("c1")))
    reddit_server.on(
        "POST /api/v1/access_token",
        (200, {}, {"access_token": "newer", "expires_in": 3600}),
    )
    assert sync_user_items(vault.id)["status"] == "success"
    assert set(copy()["comments"]) == {"c1"}
    sent = reddit_server.to("GET /comments/abc123")[1]["headers"]
    assert sent["authorization"] == "Bearer newer"


def test_a_saved_text_once_cut_is_made_whole(vault, reddit_server):
    whole = "word " * 500
    _save(vault, "p1", selftext=whole[: store.CUT])
    _save(vault, "p2", selftext="x" * store.CUT)  # edited since: the saved text stays
    for rid in ("p1", "p2"):
        reddit_server.on(
            f"GET /comments/{rid}", page(post={"id": rid, "selftext": whole})
        )
    sync_user_items(vault.id)
    assert store.get_item(vault.id, "p1").selftext == whole
    assert store.get_item(vault.id, "p2").selftext == "x" * store.CUT
    # its own page shows the whole of what it says now
    assert threads.own_text(store.get_item(vault.id, "p2")) == whole


@pytest.mark.parametrize("kind", ["post", "comment"])
def test_a_cut_text_gone_from_reddit_says_where_it_stops(vault, reddit_server, kind):
    cut = "R&amp;D " * 250
    if kind == "post":
        store.get_db().run("UPDATE saved_items SET selftext = ?", cut)
        answer = page(post={"selftext": "[removed]"})
    else:
        _saved_comment(vault, "c1")
        store.get_db().run("UPDATE saved_items SET body = ?", cut)
        answer = page(comment("c1", body="[deleted]"))
    rid = "abc123" if kind == "post" else "c1"
    said = "R&D " * 250 + "…\n\n" + words.CUT_SHORT
    assert threads.own_text(store.get_item(vault.id, rid)) == said  # before any copy
    reddit_server.on("GET /comments/abc123", answer)
    sync_user_items(vault.id)
    assert threads.own_text(store.get_item(vault.id, rid)) == said


def test_a_new_save_keeps_its_whole_text(vault, reddit_server):
    whole = "word " * 500
    item = {
        "id": "p9",
        "name": "t3_p9",
        "subreddit": "homelab",
        "permalink": "/r/homelab/comments/p9/x/",
        "created_utc": NOW,
        "selftext": whole,
    }
    children = [{"kind": "t3", "data": item}]
    reddit_server.on(SAVED, (200, {}, {"data": {"children": children, "after": None}}))
    reddit_server.on("GET /comments/p9", page(post={"id": "p9"}))
    sync_user_items(vault.id)
    assert store.get_item(vault.id, "p9").selftext == whole


def _saved_comment(user, cid):
    _save(
        user,
        cid,
        reddit_fullname=f"t1_{cid}",
        item_type="comment",
        permalink=f"https://reddit.com/r/homelab/comments/abc123/x/{cid}/",
        title=None,
        body=f"saved words of {cid}",
        author="kept_name",
    )


def test_words_the_vault_held_fill_a_comment_already_gone(vault, reddit_server):
    _saved_comment(vault, "c1")
    reddit_server.on(
        "GET /comments/abc123",
        page(comment("c1", body="[removed]", author="[deleted]")),
    )
    sync_user_items(vault.id)
    held = copy()["comments"]["c1"]
    assert (held["body"], held["author"]) == ("saved words of c1", "kept_name")
    assert len(reddit_server.to("GET /comments/abc123")) == 1  # two saves, one thread


def test_the_page_shows_the_thread_in_order(client, vault, reddit_server):
    assert "/item/abc123/copy" not in client.get("/").text
    assert "1 thread still to copy" in client.get("/").text
    reddit_server.on(
        "GET /comments/abc123",
        page(
            comment("low", score=1),
            comment(
                "top",
                score=50,
                replies=[comment("kid", "t1_top", replies=[comment("deep", "t1_kid")])],
            ),
            comment("lost", "t1_nowhere", score=2),
            comment("bad", body="&lt;script&gt;alert(1)&lt;/script&gt; a &amp; b"),
        ),
    )
    sync_user_items(vault.id)
    home = client.get("/").text
    assert "/item/abc123/copy" in home and "still to copy" not in home
    html = client.get("/item/abc123/copy").text
    order = re.findall(r'<article id="(\w+)"', html)
    assert order == ["top", "kid", "deep", "lost", "low", "bad"]
    assert html.count("<blockquote") == html.count("</blockquote>") == 2
    assert "&lt;script&gt;alert(1)&lt;/script&gt; a &amp; b" in html
    assert "The post and 6 comments, copied" in html


def test_a_saved_comment_links_to_its_page_of_the_conversation(
    client, vault, reddit_server
):
    _saved_comment(vault, "reply")
    tops = [comment(f"t{n}", score=100 - n) for n in range(60)]
    tops[55]["data"]["replies"] = {"data": {"children": [comment("reply", "t1_t55")]}}
    reddit_server.on("GET /comments/abc123", page(*tops))
    sync_user_items(vault.id)
    html = client.get("/item/reply/copy").text
    assert 'href="?page=2#reply"' in html and "saved words of reply" in html
    assert '<article id="reply"' not in html
    assert '<article id="reply"' in client.get("/item/reply/copy?page=2").text


def test_a_very_deep_thread_is_read_and_shown(client, vault, reddit_server):
    """Deeper than Python's or the template's recursion would allow."""
    chain = [comment("d0")] + [comment(f"d{n}", f"t1_d{n - 1}") for n in range(1, 3000)]
    reddit_server.on("GET /comments/abc123", page(stub("t3_abc123", "d0")))
    reddit_server.on(MORE, things(*chain))
    sync_user_items(vault.id)
    html = client.get("/item/abc123/copy").text
    assert html.count("<article") == 3000
    assert html.count("<blockquote") == threads.MAX_DEPTH


def test_no_copy_is_a_not_found_page(client, vault):
    for item in ("abc123", "nothing"):
        r = client.get(f"/item/{item}/copy", headers={"accept": "text/html"})
        assert r.status_code == 404 and "No saved copy" in r.text


def test_live_items_are_copied_before_archived_ones(app, user):
    _save(user, "gone", created_utc=datetime(2026, 1, 1), archived=True)
    _save(user, "old", created_utc=datetime(2020, 1, 1))
    _save(user, "new", created_utc=datetime(2025, 1, 1))
    assert store.due_threads(user.id) == ["new", "old", "gone"]
