"""The phone's JSON under /api/v1. ``tests/fixtures/phone/*.json`` are the exact answers to the
invented data below; the phone app decodes copies of the same files.

Set ``RECORD_PHONE=1`` to write the fixtures again from the current answers, then run prettier
on them."""

# pylint: disable=redefined-outer-name,unused-argument,missing-function-docstring  # fixtures are injected by name

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Event

import pytest
from fieldkit import api, runs
from webapp import reddit, store, words

FIXTURES = Path(__file__).parent / "fixtures" / "phone"
SECRETS = (
    "fake-access-token",
    "fake-refresh-token",
    "test-client-secret",
    "test-secret-key",
)
# Longer than a list shows, and Markdown as Reddit's API sends it: &, < and > escaped.
LONG = "Rack notes. " * 20 + r"""

For me it is

\- **Patch panel** for the runs

\- Shelf for the switch &amp; router

&gt; Label both ends.

1. Measure the [rails](https://example.org/rails).
2. Fit the cage nuts:

---

    depth: 600
    units: &lt;12&gt;
"""


@pytest.fixture
def vault(app, user):
    """Invented saves, a failed last sync and two runs before it."""
    rows = [
        (
            "ex1",
            "post",
            "examplehomelab",
            "Self-Hosting & Homelab",
            "A tidy sample rack & shelf",
        ),
        ("ex2", "comment", "examplehomelab", "Self-Hosting & Homelab", None),
        ("ex3", "post", "examplelinks", "Uncategorized", "A link to a sample page"),
        (
            "ex4",
            "post",
            "examplehomelab",
            "Self-Hosting & Homelab",
            "An archived sample",
        ),
    ]
    for n, (rid, kind, sub, cat, title) in enumerate(rows):
        store.insert_item(
            user_id=user.id,
            reddit_id=rid,
            reddit_fullname=f"{'t3' if kind == 'post' else 't1'}_{rid}",
            item_type=kind,
            subreddit=sub,
            author="sample_poster" if rid != "ex3" else None,
            permalink=f"https://reddit.com/r/{sub}/comments/{rid}/sample/",
            score=10 + n,
            created_utc=datetime(2026, 1, 4 - n, 8, 0),
            synced_at=datetime(2026, 1, 5, 6, 0),
            title=title and title.replace("&", "&amp;"),
            selftext=LONG if rid == "ex1" else None,
            is_self=rid != "ex3",
            url="https://example.org/sample-page" if rid == "ex3" else None,
            body="A sample reply about cable ties." if kind == "comment" else None,
            post_title="Show me your sample rack" if kind == "comment" else None,
            category=cat,
            reviewed=rid == "ex2",
            archived=rid == "ex4",
            notes="Check the cable ties." if rid == "ex1" else None,
        )
    store.update_user(user.id, last_sync_at=datetime(2026, 1, 5, 6, 0))
    db = app.state.db
    db.run(
        "INSERT INTO runs (id, started, finished, status, trigger, listings, alerts, error)"
        " VALUES (1, '2026-01-04 05:30:00', '2026-01-04 05:31:00', 'success', 'schedule', 4,"
        " '', NULL), (2, '2026-01-05 05:30:00', '2026-01-05 05:30:05', 'failed', 'manual', 0,"
        " '', 'Token refresh failed')"
    )
    db.run(
        "INSERT INTO run_sources (run_id, name, count, error, seconds, partial) VALUES"
        " (1, 'reddit', 4, NULL, 1.5, 0), (2, 'reddit', NULL, 'Token refresh failed', 0.2, 0)"
    )
    return user


def _same(name: str, got: dict) -> None:
    path = FIXTURES / f"{name}.json"
    if os.environ.get("RECORD_PHONE"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(got, indent=2, ensure_ascii=False) + "\n")
    assert got == json.loads(path.read_text())
    for secret in SECRETS:
        assert secret not in json.dumps(got)


@pytest.mark.parametrize(
    "name,path",
    [
        ("status", "/api/v1/status"),
        ("runs", "/api/v1/runs"),
        ("home", "/api/v1/home"),
        ("filters", "/api/v1/filters"),
        ("items", "/api/v1/items"),
        ("items-archived", "/api/v1/items?subreddit=examplehomelab&archived=1"),
        (
            "category",
            "/api/v1/categories/Self-Hosting%20%26%20Homelab?kind=post&q=rack",
        ),
        ("search", "/api/v1/search?q=sample"),
        ("items-filtered", "/api/v1/items?kind=post&status=unreviewed"),
        ("search-subreddit", "/api/v1/search?q=sample&subreddit=examplelinks"),
        ("item", "/api/v1/items/ex1"),
        ("item-link", "/api/v1/items/ex3"),
    ],
)
def test_answers_match_fixtures(client, vault, name, path):
    r = client.get(path)
    assert r.status_code == 200
    _same(name, r.json())


def test_first_sync_replaces_idle_instructions_on_the_page_and_phone(
    client, user, monkeypatch
):
    idle = client.get("/").text
    assert "Use Sync now" in idle and "No categories yet. Sync" in idle
    assert "Use Sync now" in client.get("/api/v1/items").json()["empty_text"]
    assert (
        "No categories yet. Sync"
        in client.get("/api/v1/filters").json()["no_categories_text"]
    )
    for module in ("webapp.views", "webapp.phone"):
        monkeypatch.setattr(f"{module}.sync_running", lambda: True)
    page = client.get("/").text
    assert "Syncing now" in page and "Refresh now" in page
    assert "Sync now" not in page and "No categories yet. Sync" not in page
    home = client.get("/api/v1/home").json()
    assert (
        home["items"] == 0 and home["last_sync_at"] is None and not home["sync_action"]
    )
    items = client.get("/api/v1/items").json()
    filters = client.get("/api/v1/filters").json()
    assert items["empty_text"] == "Fetching your saved items from Reddit."
    assert (
        filters["no_categories_text"]
        == "Categories will appear as your saved items arrive."
    )
    assert items["empty_text"] in page and filters["no_categories_text"] in page
    _same("home-first-sync", home)
    _same("items-first-sync", items)
    _same("filters-first-sync", filters)


def test_home_sync_replaces_a_previous_failure(client, vault, monkeypatch):
    for module in ("webapp.views", "webapp.phone"):
        monkeypatch.setattr(f"{module}.sync_running", lambda: True)
    current = client.get("/api/v1/home").json()
    _same("home-syncing", current)
    assert current["syncing"] and current["sync_action"] is None
    assert current["last_sync_tone"] == "warn" and not current["last_failure_text"]
    page = client.get("/").text
    assert "Syncing now" in page and "The last sync failed" not in page
    for module in ("webapp.views", "webapp.phone"):
        monkeypatch.setattr(f"{module}.sync_running", lambda: False)
        monkeypatch.setattr(f"{module}.last_failure", lambda: None)
    finished = client.get("/api/v1/home").json()
    _same("home-synced", finished)
    assert finished["last_sync_tone"] == "ok" and finished["sync_action"]


def test_home_before_reddit_is_connected(client):
    _same("home-unconnected", client.get("/api/v1/home").json())
    r = client.get("/api/v1/items")
    assert r.status_code == 422
    _same("refused-unconnected", r.json())
    assert r.json()["error"] == client.get("/api/v1/home").json()["connect_first_text"]


def test_paging(client, vault, monkeypatch):
    monkeypatch.setattr(api, "PER_PAGE", 1)
    two = client.get("/api/v1/items?page=2").json()
    assert [i["id"] for i in two["items"]] == ["ex2"]
    assert (two["page"], two["pages"], two["total"]) == (2, 3, 3)
    assert client.get("/api/v1/items?page=9").json()["items"] == []
    cat = client.get("/api/v1/categories/Self-Hosting%20%26%20Homelab?page=2").json()
    assert ([i["id"] for i in cat["items"]], cat["total"]) == (["ex2"], 2)
    found = client.get("/api/v1/search?q=sample&page=3").json()
    assert ([i["id"] for i in found["items"]], found["pages"]) == (["ex3"], 3)


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/items",
        "/api/v1/categories/Uncategorized",
        "/api/v1/search?q=a",
        "/api/v1/runs",
    ],
)
@pytest.mark.parametrize("page", ["0", "x", "-1", "1.5"])
def test_bad_page_is_400(client, vault, path, page):
    sep = "&" if "?" in path else "?"
    r = client.get(f"{path}{sep}page={page}")
    assert (r.status_code, r.json()) == (
        400,
        {"error": "Page must be a whole number from 1."},
    )


@pytest.mark.parametrize(
    "path,error",
    [
        ("/api/v1/items?archived=2", "archived must be one of: 0, 1"),
        ("/api/v1/items?subreddit=nowhere", "subreddit must be one the vault holds"),
        (
            "/api/v1/categories/Uncategorized?kind=video",
            "kind must be one of: all, post, comment",
        ),
        (
            "/api/v1/categories/Uncategorized?status=maybe",
            "status must be one of: all, unreviewed, reviewed",
        ),
        ("/api/v1/search", "q must be 1 to 200 characters"),
        ("/api/v1/search?q=%20", "q must be 1 to 200 characters"),
        ("/api/v1/search?q=" + "x" * 201, "q must be 1 to 200 characters"),
        ("/api/v1/filters?archived=yes", "archived must be one of: 0, 1"),
        ("/api/v1/items?kind=video", "kind must be one of: all, post, comment"),
        (
            "/api/v1/items?status=maybe",
            "status must be one of: all, unreviewed, reviewed",
        ),
        (
            "/api/v1/search?q=a&subreddit=nowhere",
            "subreddit must be one the vault holds",
        ),
    ],
)
def test_unknown_filter_values_are_400(client, vault, path, error):
    r = client.get(path)
    assert (r.status_code, r.json()) == (400, {"error": runs.sentence(error)})


def test_not_found_has_the_error_shape(client, vault):
    assert client.get("/api/v1/items/nope").json() == {"error": "No such item."}
    r = client.get("/api/v1/categories/Nowhere")
    assert (r.status_code, r.json()) == (404, {"error": "No such category."})
    for action in ("review", "unsave"):
        r = client.post(f"/api/v1/items/nope/{action}", json={"seen": False})
        assert (r.status_code, r.json()) == (404, {"error": "No such item."})
    assert set(client.get("/api/v1/elsewhere").json()) == {"error"}


def test_review_flips_from_what_the_phone_saw(client, vault):
    r = client.post("/api/v1/items/ex1/review", json={"seen": False})
    assert r.status_code == 200
    _same("reviewed", r.json())
    # a second phone (or tab) that also saw it unreviewed must not undo that
    r = client.post("/api/v1/items/ex1/review", json={"seen": False})
    assert r.status_code == 409
    _same("refused-stale", r.json())
    assert store.get_item(vault.id, "ex1").reviewed is True


def test_page_and_phone_share_the_stale_check(client, vault):
    client.post("/item/ex1/review", data={"seen": "0"})
    assert (
        client.post("/api/v1/items/ex1/review", json={"seen": False}).status_code == 409
    )
    assert (
        client.post("/api/v1/items/ex1/review", json={"seen": True}).status_code == 200
    )
    client.post("/item/ex1/review", data={"seen": "1"})  # stale now: nothing changes
    assert store.get_item(vault.id, "ex1").reviewed is False


@pytest.mark.parametrize(
    "body", [{}, {"seen": "false"}, {"seen": 0}, {"seen": False, "x": 1}]
)
def test_unreadable_body_is_422(client, vault, body):
    r = client.post("/api/v1/items/ex1/review", json=body)
    assert (r.status_code, r.json()) == (
        422,
        {"error": "The request could not be read."},
    )
    assert store.get_item(vault.id, "ex1").reviewed is False


def test_unsave(client, vault, reddit_server):
    r = client.post("/api/v1/items/ex1/unsave", json={"seen": False})
    assert r.status_code == 200
    _same("unsaved", r.json())
    assert [q["body"] for q in reddit_server.to("POST /api/unsave")] == ["id=t3_ex1"]
    # the phone that still shows it saved: stale, and Reddit is not asked again
    r = client.post("/api/v1/items/ex1/unsave", json={"seen": False})
    assert r.status_code == 409 and r.json()["current"] is True
    r = client.post("/api/v1/items/ex1/unsave", json={"seen": True})
    assert (r.status_code, r.json()) == (
        422,
        {"error": "This item is already unsaved and archived."},
    )
    assert len(reddit_server.to("POST /api/unsave")) == 1


def test_page_and_phone_cannot_change_the_same_save_at_once(
    client, vault, reddit_server, monkeypatch
):
    accepted, release = Event(), Event()
    unsave = reddit.unsave

    def delayed(cfg, token, fullname, patience):
        unsave(cfg, token, fullname, patience)
        if fullname == "t3_ex1" and not accepted.is_set():
            accepted.set()
            assert release.wait(30)

    monkeypatch.setattr(reddit, "unsave", delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        page = pool.submit(client.post, "/item/ex1/unsave", data={"next": "/"})
        try:
            assert accepted.wait(30)
            for action, seen in (("unsave", False), ("save", True)):
                response = client.post(
                    f"/api/v1/items/ex1/{action}", json={"seen": seen}
                )
                assert response.status_code == 409
                assert response.json() == {"error": words.SAVE_BUSY, "current": False}
            # A different item can still reach Reddit and write to the database.
            other = client.post("/api/v1/items/ex3/unsave", json={"seen": False})
            assert other.status_code == 200
        finally:
            release.set()
        assert page.result().status_code == 303
    assert [q["body"] for q in reddit_server.to("POST /api/unsave")] == [
        "id=t3_ex1",
        "id=t3_ex3",
    ]
    assert not reddit_server.to("POST /api/save")
    assert store.get_item(vault.id, "ex1").archived is True
    assert client.post("/api/v1/items/ex1/save", json={"seen": True}).status_code == 200
    assert [q["body"] for q in reddit_server.to("POST /api/save")] == ["id=t3_ex1"]
    assert store.get_item(vault.id, "ex1").archived is False
    assert [i["id"] for i in client.get("/api/v1/unsaved").json()["items"]] == [
        "ex3",
        "ex4",
    ]


def test_recently_unsaved_and_the_way_back(client, vault, reddit_server):
    def listed():
        return [i["id"] for i in client.get("/api/v1/unsaved").json()["items"]]

    assert listed() == ["ex4"]  # archived before the time was kept: last
    for item in ("ex1", "ex3"):
        r = client.post(f"/api/v1/items/{item}/unsave", json={"seen": False})
        assert r.status_code == 200
    r = client.get("/api/v1/unsaved")
    assert listed() == ["ex3", "ex1", "ex4"]  # the latest first
    _same("recently-unsaved", r.json())
    # an item still saved has no way back to offer, and Reddit is not asked
    r = client.post("/api/v1/items/ex2/save", json={"seen": False})
    assert (r.status_code, r.json()) == (
        422,
        {"error": "This item is already saved on Reddit."},
    )
    r = client.post("/api/v1/items/ex1/save", json={"seen": True})
    assert r.status_code == 200
    _same("saved-again", r.json())
    assert [q["body"] for q in reddit_server.to("POST /api/save")] == ["id=t3_ex1"]
    assert store.get_item(vault.id, "ex1").archived is False
    assert listed() == ["ex3", "ex4"]


def test_save_again_refused_by_reddit_keeps_it_archived(client, vault, reddit_server):
    client.post("/api/v1/items/ex1/unsave", json={"seen": False})
    reddit_server.on("POST /api/save", (403, {}, {"message": "Forbidden"}))
    r = client.post("/api/v1/items/ex1/save", json={"seen": True})
    assert r.status_code == 502 and r.json()["error"].startswith("Save failed: ")
    assert store.get_item(vault.id, "ex1").archived is True
    reddit_server.on("POST /api/save", (200, {}, {}))
    assert client.post("/api/v1/items/ex1/save", json={"seen": True}).status_code == 200


def test_unsave_refused_by_reddit_keeps_the_row(client, vault, reddit_server):
    reddit_server.on("POST /api/unsave", (403, {}, {"message": "Forbidden"}))
    r = client.post("/api/v1/items/ex1/unsave", json={"seen": False})
    assert r.status_code == 502
    assert r.json()["error"].startswith("Unsave failed: ")
    assert store.get_item(vault.id, "ex1").archived is False


def test_sync_now(app, client, vault, reddit_server):
    with runs.only(app.state.db) as mine:
        assert mine
        r = client.post("/api/v1/sync")
        assert r.status_code == 422
        _same("sync-refused", r.json())
    r = client.post("/api/v1/sync")
    assert r.status_code == 202
    _same("sync-started", r.json())


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/items/ex1/review",
        "/api/v1/items/ex1/unsave",
        "/api/v1/items/ex1/save",
        "/api/v1/sync",
    ],
)
@pytest.mark.parametrize(
    "headers", [{"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}]
)
def test_cross_site_write_refused(client, vault, path, headers):
    r = client.post(path, json={"seen": False}, headers=headers)
    assert r.status_code == 403 and set(r.json()) == {"error"}
    assert store.get_item(vault.id, "ex1").reviewed is False
    assert not runs.busy(client.app.state.db)


def test_unknown_host_refused(client, vault):
    assert (
        client.get("/api/v1/home", headers={"Host": "elsewhere.example"}).status_code
        == 400
    )


@pytest.mark.parametrize(
    "markdown, shown",
    [
        (
            "Mine:\n\n\\- **OpenCode** for coding\n\n\\- OpenTodo\n* `x`",
            "Mine: • OpenCode for coding • OpenTodo • x",
        ),
        ("## A *b*\n\n---\n\n1. ***c*** **d *e* f** ~~g~~", "A b 1. c d e f g"),
        ("&gt; &gt; said\n\n&gt;!secret!&lt; R&amp;D", "said secret R&D"),
        (
            "[a](https://x.example/y_(z)) [](https://x.example) ![b](https://x.example 't')",
            "a b",
        ),
        ("![img](abc123) &amp;#x200B; [E]: \\[c\\]", "[picture] [E]: [c]"),
        ("```yaml\nkey: 1\n```\n|a|b|\n|:-|-:|\n|1|2|", "key: 1 |a|b| |1|2|"),
        ("max_age_s 5 * 3 * 2 \\*x\\* _it_ a > b", "max_age_s 5 * 3 * 2 *x* it a > b"),
        ("[" + "w" * 199 + "](https://x.example/long) no", "w" * 199 + " …"),
        (
            "`*.a.example` and `*.b` `__init__.py` `C:\\_d`",
            "*.a.example and *.b __init__.py C:\\_d",
        ),
        ("\\[Guide\\](https://x.example/g)", "[Guide](https://x.example/g)"),
        ("[\\[EU\\] thing](https://x.example/g)", "[EU] thing"),
        ("&gt; a\n&gt; ---\n&gt; b", "a b"),
        ("[a](https://x.example/" + "b" * 1970 + ")\n\nmore words", "a more…"),
        ("---", None),
    ],
)
def test_a_preview_has_no_markdown(vault, markdown, shown):
    store.get_db().run("UPDATE saved_items SET selftext = ?", markdown)
    assert words.excerpt(store.get_item(vault.id, "ex1")) == shown


def test_empty_search_offers_archived_without_losing_the_terms(client, vault):
    for path in ("/", "/search", "/category/Self-Hosting%20%26%20Homelab"):
        page = client.get(f"{path}?q=nowhere").text
        # The filter bar already includes a general link; check the action in the empty panel.
        panel = page.split("Nothing matches “nowhere”", 1)[1].split("</div>", 1)[0]
        assert f'href="{path}?q=nowhere&amp;archived=1">Show archived</a>' in panel


def test_pages_use_the_same_words(client, vault):
    home = client.get("/").text
    assert "The last sync failed: Token refresh failed." in home
    assert "3 items" in home and "12 pts" in home and "Mark unreviewed" in home
    assert "Comment on: Show me your sample rack" in home and "by u/[deleted]" in home
    assert LONG[:200] + "…" in home and "https://example.org/sample-page" in home
    cat = client.get("/category/Self-Hosting%20%26%20Homelab?type=post").text
    assert "1 of 2 items</span>" in cat and ">Comments</option>" in cat
    assert "3 results for “sample”" in client.get("/search?q=sample").text
    assert '<span class="badge">post</span>' in home  # kind_label, kind_tone "plain"
    assert '<span class="badge ok">reviewed</span>' in home  # reviewed_tone
    assert "u/testuser · Last successful sync" in home
    assert '<i class="dot ok"></i>u/testuser' not in home
    assert (
        '<time class="when"' in home
        and '<a class="btn" href="/auth/login">Reconnect Reddit</a>' in home
    )
    assert (
        '<label class="field grow">Search' in home
        and 'placeholder="Title, text, subreddit or author"' in home
    )
    assert '<label class="field">Type' in cat and '<label class="field">Status' in cat
    assert '<label class="field grow">Search in category' in cat
    archived = client.get("/?archived=1").text
    assert '<span class="badge warn">archived</span>' in archived  # archived_tone
    assert ">Hide archived</a>" in archived and ">Show archived</a>" in home


def test_connect_page_uses_the_same_words(client):
    page = client.get("/").text
    assert "<h3>Connect Reddit</h3>" in page
    home = client.get("/api/v1/home").json()
    assert home["connect_title"] == "Connect Reddit"
    assert home["connect_text"] in page


def test_a_row_with_no_reviewed_value_counts_as_unreviewed(client, vault, app):
    """NULL reads as not reviewed on the card, in the home count and in the filter alike."""
    app.state.db.run("UPDATE saved_items SET reviewed = NULL WHERE reddit_id = 'ex1'")
    unreviewed = client.get("/api/v1/items?status=unreviewed").json()
    assert "ex1" in [i["id"] for i in unreviewed["items"]]
    assert unreviewed["total"] == client.get("/api/v1/home").json()["unreviewed"]


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/search?q=sample&kind=comment",
        "/api/v1/search?q=sample&status=reviewed",
        "/api/v1/search?q=sample&type=post",
        "/api/v1/items?q=sample",
        "/api/v1/categories/Uncategorized?subreddit=examplelinks",
        "/api/v1/filters?kind=post",
    ],
)
def test_a_filter_the_route_does_not_apply_is_refused(client, vault, path):
    r = client.get(path)
    assert r.status_code == 400 and set(r.json()) == {"error"}


def test_search_count_groups_thousands():
    assert words.search_text(1234, "nas") == "1,234 results for “nas”"
