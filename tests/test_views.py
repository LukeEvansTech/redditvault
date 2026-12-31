"""Tests for the pages. The gateway signs the person in, so no request here carries a session."""

# pylint: disable=redefined-outer-name,unused-argument,missing-function-docstring  # fixtures are injected by name

import re
from datetime import datetime

import pytest
from webapp import store


def test_index_without_an_account_offers_to_connect(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert "Connect Reddit" in resp.text
    assert 'href="/auth/login"' in resp.text


def test_index_lists_items_and_categories(client, saved_item):
    resp = client.get("/")
    assert resp.status_code == 200
    assert "Test Post Title" in resp.text
    assert (
        "Self-Hosting &amp; Homelab" in resp.text
    )  # the home page lists the categories
    assert 'href="/category/Self-Hosting%20%26%20Homelab"' in resp.text


def test_pages_use_the_shared_design(client, saved_item):
    html = client.get("/").text
    assert '<html lang="en" data-app="redditvault">' in html
    assert 'href="/design/app.css' in html
    assert "cdn.tailwindcss.com" not in html
    assert client.get("/design/app.css").status_code == 200
    assert "/static/" not in html
    assert "<title>Saved · Redditvault</title>" in html


def test_there_is_no_login_session_or_logout(client, saved_item):
    assert "Logout" not in client.get("/").text
    assert client.get("/auth/logout").status_code == 404


def test_index_filters_by_subreddit_and_pages(client, user):
    for i in range(25):
        store.insert_item(**_fields(user, f"p{i}", subreddit="homelab"))
    store.insert_item(**_fields(user, "other", subreddit="python"))
    assert "r/python" in client.get("/?subreddit=python").text
    first = client.get("/?subreddit=homelab")
    assert first.text.count('class="title"') == 20
    assert 'class="pager"' in first.text
    assert client.get("/?subreddit=homelab&page=2").text.count('class="title"') == 5


def test_archived_rows_are_hidden_until_asked(client, user, saved_item):
    store.set_state(user.id, saved_item.reddit_id, {"archived": True})
    assert "Test Post Title" not in client.get("/").text
    assert "Test Post Title" not in client.get("/search?q=Test").text
    assert (
        "Test Post Title"
        not in client.get("/category/Self-Hosting%20%26%20Homelab").text
    )
    shown = client.get("/?archived=1").text
    assert "Test Post Title" in shown
    assert "archived" in shown
    assert "Test Post Title" in client.get("/search?q=Test&archived=1").text
    assert (
        "Test Post Title"
        in client.get("/category/Self-Hosting%20%26%20Homelab?archived=1").text
    )


def test_comment_without_a_parent_title_never_prints_none(client, user):
    fields = _fields(user, "c1")
    fields.update(item_type="comment", title=None, body="a reply")
    store.insert_item(**fields)
    html = client.get("/").text
    assert "None" not in html
    assert ">Comment</a>" in html


def test_notes_are_shown(client, user, saved_item):
    store.set_state(
        user.id, saved_item.reddit_id, {"notes": "[bucket] keep this - ACTION"}
    )
    assert "[bucket] keep this - ACTION" in client.get("/").text


def test_category_page(client, saved_item):
    resp = client.get("/category/Self-Hosting%20%26%20Homelab")
    assert resp.status_code == 200
    assert "Test Post Title" in resp.text
    assert '<span class="chip">r/homelab</span>' in resp.text
    assert '<details class="fold">' in resp.text and "<summary>Unsave" in resp.text
    other = client.get("/category/Self-Hosting%20%26%20Homelab?type=comment")
    assert "Test Post Title" not in other.text


def test_unknown_category_is_not_found(client, saved_item):
    resp = client.get("/category/Nope", headers={"Accept": "text/html"})
    assert resp.status_code == 404
    assert "Category not found." in resp.text
    assert '<a class="btn" href="/">Open Saved</a>' in resp.text


def test_category_with_every_item_archived_still_opens(client, user, saved_item):
    store.set_state(user.id, saved_item.reddit_id, {"archived": True})
    assert client.get("/category/Self-Hosting%20%26%20Homelab").status_code == 200


def test_home_category_chips_link_and_count(client, user, saved_item):
    for i in range(1200):
        store.insert_item(**_fields(user, f"t{i}"))
    html = client.get("/").text
    assert (
        '<a class="chip" href="/category/Tech">Tech <span class="muted num">1,200</span></a>'
        in html
    )
    assert 'href="/category/Tech?archived=1"' in client.get("/?archived=1").text
    assert "1,201 results for “title t”" in client.get("/search?q=title%20t").text


def test_category_without_an_account_goes_home(client):
    assert client.get("/category/test").status_code == 302


def test_search_empty_query(client, user):
    assert client.get("/search").status_code == 200


def test_search_with_query(client, saved_item):
    resp = client.get("/search?q=Test")
    assert resp.status_code == 200
    assert "Test Post Title" in resp.text
    assert "Test Post Title" not in client.get("/search?q=nomatch").text


def test_search_paging_keeps_ties_and_returns_to_the_last_live_page(client, user):
    for i in range(101):
        store.insert_item(**_fields(user, f"tie{i:03d}"))
    store.insert_item(**_fields(user, "other"))
    first = client.get("/search?q=title+tie").text
    assert 'href="/search?q=title+tie&amp;page=2">Next' in first
    second = client.get("/search?q=title+tie&page=2").text
    assert 'href="/search?q=title+tie&amp;page=1">Previous' in second
    assert 'name="next" value="/search?q=title+tie&amp;page=2"' in second
    assert 'href="/search?q=title+tie&amp;archived=1"' in second
    assert re.findall(r">Title (tie[0-9]+)</a>", first + second) == [
        f"tie{i:03d}" for i in range(100, -1, -1)
    ]
    store.set_state(user.id, "tie000", {"archived": True})
    shorter = client.get("/search?q=title+tie&page=2").text
    assert "Showing 1 to 100 of 100" in shorter and "Title tie000" not in shorter
    archived = client.get("/search?q=title+tie&archived=1&page=2").text
    assert "Title tie000" in archived
    assert 'href="/search?q=title+tie&amp;archived=1&amp;page=1">Previous' in archived
    assert 'href="/search?q=title+tie"' in archived
    assert client.get("/search?q=title+tie&page=-1").status_code == 400


def test_review_toggle_flips_and_goes_back(client, user, saved_item):
    resp = client.post(
        f"/item/{saved_item.reddit_id}/review", data={"next": "/?page=1", "seen": "0"}
    )
    assert (resp.status_code, resp.headers["location"]) == (303, "/?page=1")
    assert store.get_item(user.id, saved_item.reddit_id).reviewed is True
    client.post(f"/item/{saved_item.reddit_id}/review", data={"seen": "1"})
    assert store.get_item(user.id, saved_item.reddit_id).reviewed is False


def test_review_from_a_stale_page_changes_nothing(client, user, saved_item):
    # Two tabs showed it unreviewed; the first marks it, the second must not undo that.
    for _ in range(2):
        client.post(f"/item/{saved_item.reddit_id}/review", data={"seen": "0"})
    assert store.get_item(user.id, saved_item.reddit_id).reviewed is True
    page = client.get("/").text
    assert "This item changed since the page was loaded" in page
    assert '<p class="notice bad" role="alert">' in page  # a queued "error" is bad


@pytest.mark.parametrize(
    "target", ["https://evil.example/", "//evil.example", "/\\evil"]
)
def test_forms_never_redirect_off_site(client, saved_item, target):
    resp = client.post(
        f"/item/{saved_item.reddit_id}/review", data={"next": target, "seen": "0"}
    )
    assert resp.headers["location"] == "/"


def test_review_unknown_item(client, user):
    assert client.post("/item/nope/review", data={"seen": "0"}).status_code == 404


def test_review_unknown_item_from_a_browser_gets_the_shared_page(client, user):
    resp = client.post(
        "/item/nope/review", data={"seen": "0"}, headers={"Accept": "text/html"}
    )
    assert resp.status_code == 404
    assert "Item not found." in resp.text
    assert 'href="/"' in resp.text and "Open Saved" in resp.text


def test_unsave_failure_keeps_the_row_unarchived(
    client, user, saved_item, reddit_server
):
    # Reddit refuses the unsave (a stand-in, never the real one): the row is left as it was.
    reddit_server.on("POST /api/unsave", (500, {}, {"message": "Server error"}))
    resp = client.post(f"/item/{saved_item.reddit_id}/unsave", data={"next": "/"})
    assert resp.status_code == 303
    assert len(reddit_server.to("POST /api/unsave")) == 1
    assert store.get_item(user.id, saved_item.reddit_id).archived is False
    assert "Unsave failed" in client.get("/").text


def test_an_archived_row_can_be_saved_on_reddit_again(
    client, user, saved_item, reddit_server
):
    rid = saved_item.reddit_id
    assert "Save again on Reddit" not in client.get("/").text  # only an archived row
    client.post(f"/item/{rid}/unsave", data={"next": "/"})
    assert f'action="/item/{rid}/save"' in client.get("/?archived=1").text
    resp = client.post(f"/item/{rid}/save", data={"next": "/?archived=1"})
    assert resp.status_code == 303
    assert len(reddit_server.to("POST /api/save")) == 1
    assert store.get_item(user.id, rid).archived is False
    assert "Saved on Reddit again." in client.get("/").text


def test_recently_unsaved_lists_the_latest_first_and_empties_on_save(
    client, user, reddit_server
):
    assert "Nothing unsaved yet." in client.get("/unsaved").text
    assert 'href="/unsaved"' in client.get("/").text
    for rid in ("u1", "u2"):
        store.insert_item(**_fields(user, rid))
    client.post("/item/u1/unsave", data={"next": "/"})
    client.post("/item/u2/unsave", data={"next": "/"})
    listed = client.get("/unsaved").text
    assert listed.index("Title u2") < listed.index(
        "Title u1"
    )  # the latest unsaved first
    assert 'name="next" value="/unsaved"' in listed  # a press comes back here
    client.post("/item/u2/save", data={"next": "/unsaved"})
    after = client.get("/unsaved").text
    assert "Title u1" in after and "Title u2" not in after


def test_save_again_refused_by_reddit_keeps_the_row_archived(
    client, user, saved_item, reddit_server
):
    rid = saved_item.reddit_id
    client.post(f"/item/{rid}/unsave", data={"next": "/"})
    reddit_server.on("POST /api/save", (500, {}, {"message": "Server error"}))
    client.post(f"/item/{rid}/save", data={"next": "/?archived=1"})
    assert store.get_item(user.id, rid).archived is True
    assert "Save failed" in client.get("/?archived=1").text


def _fields(user, reddit_id, subreddit="homelab"):
    return {
        "user_id": user.id,
        "reddit_id": reddit_id,
        "reddit_fullname": f"t3_{reddit_id}",
        "item_type": "post",
        "subreddit": subreddit,
        "permalink": f"https://reddit.com/r/{subreddit}/{reddit_id}",
        "created_utc": datetime(2025, 1, 1),
        "title": f"Title {reddit_id}",
        "category": "Tech",
    }


EVIL = {"Origin": "https://evil.example"}


def test_unsave_from_another_origin_is_refused(client, user, saved_item):
    resp = client.post(f"/item/{saved_item.reddit_id}/unsave", headers=EVIL)
    assert resp.status_code == 403
    assert "Unsave failed" not in client.get("/").text  # it never even tried


@pytest.mark.parametrize(
    "path,method",
    [
        ("/runs/now", "post"),
        ("/item/abc123/review", "post"),
        ("/item/abc123/unsave", "post"),
        ("/item/abc123/save", "post"),
    ],
)
def test_every_browser_mutation_checks_the_origin(
    client, user, saved_item, path, method
):
    for headers in (EVIL, {"Sec-Fetch-Site": "cross-site"}):
        assert getattr(client, method)(path, headers=headers).status_code == 403


def test_review_from_the_same_origin_or_no_origin_works(client, user, saved_item):
    same = client.post(
        f"/item/{saved_item.reddit_id}/review",
        data={"seen": "0"},
        headers={"Origin": "http://localhost"},
    )
    assert same.status_code == 303
    assert store.get_item(user.id, saved_item.reddit_id).reviewed is True
    assert (
        client.post(
            f"/item/{saved_item.reddit_id}/review", data={"seen": "1"}
        ).status_code
        == 303
    )  # curl
    assert store.get_item(user.id, saved_item.reddit_id).reviewed is False


def test_home_search_keeps_the_archived_toggle(client, user, saved_item):
    assert 'name="archived" value="1"' in client.get("/?archived=1").text
    assert 'name="archived"' not in client.get("/").text


def test_subreddit_link_is_the_exact_filter(client, user):
    store.insert_item(**_fields(user, "a", subreddit="python"))
    store.insert_item(
        **{**_fields(user, "b", subreddit="snakes"), "title": "My python"}
    )
    page = client.get("/").text
    assert 'class="title"' in page
    assert 'href="/?subreddit=python"' in page
    assert 'href="/?subreddit=python&amp;archived=1"' in client.get("/?archived=1").text
    only = client.get("/?subreddit=python").text
    assert "Title a" in only
    assert "My python" not in only


def test_unsaving_the_only_item_on_the_last_page_lands_on_a_page_with_items(
    client, user, reddit_server
):
    for i in range(21):
        store.insert_item(
            **{**_fields(user, f"p{i}"), "created_utc": datetime(2025, 1, 1 + i)}
        )
    oldest = "p0"  # newest first, so the one item on page 2
    resp = client.post(f"/item/{oldest}/unsave", data={"next": "/?page=2"})
    assert store.get_item(user.id, oldest).archived is True
    landed = client.get(resp.headers["location"])
    assert landed.text.count('class="title"') == 20
    assert "Nothing saved here" not in landed.text


def test_category_link_keeps_the_archived_toggle(client, saved_item):
    # The search page has no category chips, so the link under test is the item's own.
    cat = "/category/Self-Hosting%20%26%20Homelab"
    assert f'href="{cat}?archived=1"' in client.get("/search?q=Test&archived=1").text
    assert f'href="{cat}"' in client.get("/search?q=Test").text


@pytest.mark.parametrize("page", ["99999999999999999999", "1000000000", "0", "-1", "x"])
@pytest.mark.parametrize("path", ["/", "/category/Tech", "/unsaved"])
def test_a_page_number_out_of_range_is_refused(client, user, path, page):
    store.insert_item(**_fields(user, "p0"))
    if path == "/unsaved":
        store.archive_item(user.id, "p0")
    resp = client.get(f"{path}?page={page}", headers={"Accept": "text/html"})
    assert resp.status_code == 400
    assert "Page must be a whole number from 1" in resp.text
    # The largest number allowed is only past the end: the last page is shown.
    last = client.get(f"{path}?page=999999999")
    assert last.status_code == 200 and "Title p0" in last.text


def _titles(html):
    return re.findall(r">Title (\w+)</a>", html)


def test_category_is_in_pages_newest_first_with_every_item_once(client, user):
    # Pairs of the same second, the one stored first shown first, across both page breaks.
    for i in range(45):
        at = datetime(2025, 1, 1 + (i + 1) // 2)
        store.insert_item(**{**_fields(user, f"p{i:02d}"), "created_utc": at})
    shown = [client.get(f"/category/Tech?page={n}").text for n in (1, 2, 3)]
    assert [len(_titles(html)) for html in shown] == [20, 20, 5]
    newest = sorted(range(45), key=lambda i: (-((i + 1) // 2), i))
    assert _titles("".join(shown)) == [f"p{i:02d}" for i in newest]
    for html in shown:  # the heading counts the category, not the page
        assert "45 of 45 items" in html
    assert "Showing 21 to 40 of 45 items" in shown[1]
    assert 'href="/category/Tech?page=1">Previous' in shown[1]
    assert 'href="/category/Tech?page=3">Next' in shown[1]


def test_category_pages_keep_the_filters_and_the_name(client, user):
    name = "Self-Hosting & Homelab"
    path = "/category/Self-Hosting%20%26%20Homelab"
    for i in range(41):
        fields = _fields(user, f"p{i:02d}", subreddit="python" if i else "rust")
        fields |= {"category": name, "created_utc": datetime(2025, 1, 1, 0, i)}
        store.insert_item(**fields)
        if i % 2:
            store.set_reviewed(user.id, f"p{i:02d}", False)
    query = "type=post&amp;status=unreviewed&amp;q=title"
    html = client.get(f"{path}?type=post&status=unreviewed&q=title").text
    assert "21 of 41 items" in html
    assert f'href="{path}?{query}&amp;page=2">Next' in html
    second = client.get(f"{path}?type=post&status=unreviewed&q=title&page=2").text
    assert _titles(second) == ["p00"]
    # The subreddits are the whole category's, whichever page is open.
    for page in (html, second):
        assert 'class="chip">r/python<' in page and 'class="chip">r/rust<' in page
    # The archived link starts again from page 1 and keeps the rest.
    assert f'href="{path}?{query}&amp;archived=1"' in second


def test_category_actions_return_to_their_page_or_the_last_one_left(
    client, user, reddit_server
):
    for i in range(21):
        store.insert_item(
            **{**_fields(user, f"p{i}"), "created_utc": datetime(2025, 1, 1 + i)}
        )
    second = client.get("/category/Tech?page=2").text
    assert _titles(second) == ["p0"]
    assert second.count('name="next" value="/category/Tech?page=2"') == 2
    back = {"next": "/category/Tech?page=2"}
    resp = client.post("/item/p0/review", data=back | {"seen": "0"})
    assert _titles(client.get(resp.headers["location"]).text) == ["p0"]
    resp = client.post("/item/p0/unsave", data=back)
    landed = client.get(resp.headers["location"]).text
    assert _titles(landed) == [f"p{i}" for i in range(20, 0, -1)]
    assert "Showing 1 to 20 of 20 items" in landed
