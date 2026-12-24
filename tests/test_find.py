"""The search boxes above the saved items, on the pages and the phone. Every item is invented."""

# pylint: disable=redefined-outer-name,unused-argument,missing-function-docstring  # fixtures are injected by name

from datetime import datetime

import pytest
from webapp import store

CATEGORY = "/category/Self-Hosting%20%26%20Homelab"


@pytest.fixture
def items(app, user):
    """60 plain saves and one older than all of them, so it is on the last page."""
    for n in range(61):
        old = n == 60
        store.insert_item(
            user_id=user.id,
            reddit_id=f"f{n}",
            reddit_fullname=f"t3_f{n}",
            item_type="post",
            subreddit="examplecooking" if old else "examplehomelab",
            author="sample_baker" if old else "sample_poster",
            permalink=f"https://reddit.com/r/example/comments/f{n}/sample/",
            score=1,
            created_utc=datetime(2025 if old else 2026, 1, 4),
            title="Crème BRÛLÉE at home" if old else f"Filler {n}",
            selftext="Long read. " * 40 + "Uses a blowtorch." if old else None,
            is_self=True,
            category="Self-Hosting & Homelab",
            notes="Try on Sunday" if old else None,
        )


@pytest.mark.parametrize(
    "q",
    [
        "home creme brulee",
        "BLOWTORCH",
        "u/sample_baker r/examplecooking",
        "sunday",
        "Brûlée",
    ],
)
def test_an_item_past_the_first_page_is_found_everywhere(client, items, q):
    for path in ("/", "/search", CATEGORY):
        page = client.get(path, params={"q": q}).text
        assert page.count('class="title"') == 1 and "Crème BRÛLÉE" in page, path
    for path in ("search", "categories/Self-Hosting%20%26%20Homelab"):
        got = client.get(f"/api/v1/{path}", params={"q": q}).json()
        assert [i["id"] for i in got["items"]] == ["f60"], path


def test_every_word_must_match_and_the_empty_list_names_the_search(client, items):
    for path in ("/", "/search", CATEGORY):
        page = client.get(path, params={"q": "brulee filler"}).text
        assert "Nothing matches “brulee filler”." in page, path
        assert 'id="results"' in page and 'class="title"' not in page, path
    got = client.get("/api/v1/search?q=brulee%20filler").json()
    said = "Nothing matches “brulee filler”."
    assert got["empty_text"].startswith(f"{said} Archived items are not searched")
    got = client.get("/api/v1/search?q=brulee%20filler&archived=1").json()
    assert got["empty_text"] == said


@pytest.mark.parametrize(
    "path,narrow",
    [
        ("/", "subreddit=examplehomelab"),
        ("/search", ""),
        (CATEGORY, "type=comment"),
        (CATEGORY, "status=reviewed"),
        ("/api/v1/search", "subreddit=examplehomelab"),
        ("/api/v1/categories/Self-Hosting%20%26%20Homelab", "kind=comment"),
    ],
)
def test_an_empty_search_names_what_it_left_out(client, items, path, narrow):
    archived = "Archived items are not searched: choose Show archived"
    for also, filtered in (("", False), (narrow, bool(narrow))):
        where = " with these filters" if filtered else ""
        plain = client.get(f"{path}?q=nowhere&{also}").text
        assert f"Nothing matches “nowhere”{where}. {archived}" in plain, also
        shown = client.get(f"{path}?q=nowhere&archived=1&{also}").text
        assert f"Nothing matches “nowhere”{where}." in shown, also
        assert archived not in shown, also


def test_a_link_post_is_found_by_the_address_it_shows(client, items, user):
    store.insert_item(
        user_id=user.id,
        reddit_id="link",
        reddit_fullname="t3_link",
        item_type="post",
        subreddit="examplelinks",
        author="sample_poster",
        permalink="https://reddit.com/r/examplelinks/comments/link/sample/",
        score=1,
        created_utc=datetime(2025, 1, 4),
        title="A page",
        url="https://pages.example.org/sample-page",
        is_self=None,
    )
    assert "A page" in client.get("/?q=example.org").text
    assert client.get("/api/v1/search?q=example.org").json()["total"] == 1


@pytest.mark.parametrize(
    "q,total",
    [
        ("AT&T", 1),
        ("a<b", 1),
        ("b>c", 1),
        ("page?x=1&y=2", 1),
        ("&lt;", 1),  # typed as that by its author, so it is shown as that
        ("amp;", 0),
        ("Self-Hosting & Homelab", 62),
    ],
)
def test_an_escaped_sign_is_found_as_it_is_shown(client, items, user, q, total):
    store.insert_item(
        user_id=user.id,
        reddit_id="signs",
        reddit_fullname="t3_signs",
        item_type="post",
        subreddit="examplelinks",
        permalink="https://reddit.com/r/examplelinks/comments/signs/sample/",
        created_utc=datetime(2025, 1, 4),
        title="AT&amp;T on a&lt;b and b&gt;c",
        selftext="Write &amp;lt; for it",
        url="https://pages.example.org/page?x=1&amp;y=2",
        category="Self-Hosting & Homelab",
    )
    assert client.get("/api/v1/search", params={"q": q}).json()["total"] == total


def test_the_links_keep_the_search(client, items):
    page = client.get("/?q=filler&subreddit=examplehomelab").text
    assert 'data-live="results"' in page and 'value="examplehomelab"' in page
    assert 'href="/?q=filler&amp;subreddit=examplehomelab&amp;page=2">Next' in page
    assert "60 items" in page
