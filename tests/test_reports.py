"""The Reports page: each section's figures on an invented vault, and its empty words.
``tests/fixtures/phone/reports.json`` is the phone's exact answer to the same data
(``RECORD_PHONE=1`` writes it again; run prettier on it after)."""

# pylint: disable=redefined-outer-name,unused-argument,missing-function-docstring  # fixtures are injected by name

from datetime import datetime

import pytest
from webapp import reports, store

from .test_phone import _same

HOMELAB, COOKING = "Self-Hosting & Homelab", "Food & Cooking"
ITEMS = [  # id, kind, subreddit, category, year, reviewed, archived
    ("ex1", "post", "examplehomelab", HOMELAB, 2026, False, False),
    ("ex2", "post", "examplehomelab", HOMELAB, 2026, True, False),
    ("ex3", "comment", "examplehomelab", HOMELAB, 2024, False, False),
    ("ex4", "post", "examplerecipes", COOKING, 2024, False, False),
    ("ex5", "comment", "examplerecipes", COOKING, 2019, True, False),
    ("ex6", "post", "examplelinks", None, 2026, True, False),
    ("ex7", "post", "examplelinks", None, 2018, False, True),  # unsaved
]
THREADS = [  # thread, copied, due, refused, comments, missing
    ("ex1", "2026-01-04 06:00:00", "2026-01-11 06:00:00", 0, 1200, 30),
    ("ex2", "2026-01-04 06:00:00", None, 3, 40, 0),  # refused since: its copy stays
    ("ex4", None, "2026-01-06 06:00:00", 1, None, None),  # asked for again tomorrow
    ("ex6", None, None, 3, None, None),  # given up on
    ("ex7", "2026-01-04 06:00:00", None, 0, 5, 1),
    ("other", "2026-01-04 06:00:00", None, 0, 9999, 9999),  # no item of this account
]


def insert(user_id, item):
    rid, kind, sub, category, year, reviewed, archived = item
    store.insert_item(
        user_id=user_id,
        reddit_id=rid,
        reddit_fullname=f"{'t3' if kind == 'post' else 't1'}_{rid}",
        item_type=kind,
        subreddit=sub,
        # a comment's thread is the one in its address: ex3 is in ex2's
        permalink=f"https://reddit.com/r/{sub}/comments/{'ex2' if rid == 'ex3' else rid}/x/",
        created_utc=datetime(year, 1, 4, 8, 0),
        category=category,
        reviewed=reviewed,
        archived=archived,
    )


@pytest.fixture
def vault(app, user):
    for item in ITEMS:
        insert(user.id, item)
    for row in THREADS:
        app.state.db.run(
            "INSERT INTO threads (thread_id, copied, due, refused, comments, missing)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            *row,
        )
    return user


@pytest.fixture
def sections(app, vault):
    return built(app)


def built(app):
    with app.state.db.tx() as con:
        return {s["title"]: s for s in reports.build(con)}


def tiles(section):
    return [(i["label"], i["value"], i.get("note", "")) for i in section["items"]]


def bars(section):
    return [(r["label"], r["value"], r["text"]) for r in section["rows"]]


def test_the_vault_now(sections):
    assert tiles(sections["The vault now"]) == [
        ("Saved", "6", "not archived"),
        ("Reviewed", "3", "50% of saved"),
        ("Still to review", "3", "50% of saved"),
        ("Unsaved so far", "1", "archived here"),
    ]


def test_a_share_and_the_rest_make_a_hundred():
    assert (reports.percent(17, 40), reports.percent(23, 40)) == ("42%", "58%")


def test_the_backlog_by_category(sections):
    section = sections["Still to review by category"]
    assert bars(section) == [
        (HOMELAB, 2, "2 of 3 (67%)"),
        (COOKING, 1, "1 of 2 (50%)"),
    ]
    assert "1 category has nothing left to review." in section["note"]


def test_no_category_is_not_the_category_uncategorized(app, user):
    """Its filters match the name alone, so an item with none is not one of its items."""
    insert(user.id, ("ex1", "post", "examplelinks", None, 2026, False, False))
    insert(user.id, ("ex2", "post", "examplelinks", "Uncategorized", 2026, True, False))
    section = built(app)["Still to review by category"]
    assert bars(section) == [("No category", 1, "1 of 1 (100%)")]


def test_a_finished_backlog_is_not_an_empty_vault(app, vault):
    app.state.db.run("UPDATE saved_items SET reviewed = 1")
    section = built(app)["Still to review by category"]
    assert (section["rows"], section["empty"]) == ([], "Everything saved is reviewed.")


def test_posts_and_comments(sections):
    assert tiles(sections["Posts and comments"]) == [
        ("Posts", "4", "2 to review"),
        ("Comments", "2", "1 to review"),
    ]


def test_where_saves_come_from(sections):
    section = sections["Where my saves come from"]
    assert bars(section) == [
        ("r/examplehomelab", 3, "3"),
        ("r/examplerecipes", 2, "2"),
        ("r/examplelinks", 1, "1"),
    ]
    assert "note" not in section  # all of them are shown


def test_a_ranked_section_says_what_it_leaves_out(app, vault):
    for n in range(9):
        sub, topic = f"examplesub{n}", f"Topic {n}"
        insert(vault.id, (f"more{n}", "post", sub, topic, 2026, False, False))
    got = built(app)
    places = got["Where my saves come from"]
    assert len(places["rows"]) == reports.TOP
    # 3 + 2 + 8 single ones of 15
    assert places["note"] == (
        "The first 10 of 12 subreddits, with 87% of what is saved."
        " 10 subreddits have a single item."
    )
    backlog = got["Still to review by category"]
    assert len(backlog["rows"]) == reports.TOP
    assert backlog["note"].endswith("The first 10 of 11 are shown.")


def test_how_old_saves_are(sections):
    assert bars(sections["How old my saves are"]) == [
        ("2026", 3, "3"),
        ("2024", 2, "2"),
        ("2019", 1, "1"),
    ]


def test_how_well_the_vault_is_kept(sections):
    # ex3 is a comment in ex2's thread, so seven items are in six threads; ex5's was never asked
    assert tiles(sections["How well the vault is kept"]) == [
        ("Threads copied", "3", "of 6"),
        ("Waiting", "2", "to be copied"),
        ("Refused", "1", "by Reddit"),
        ("Comments held", "1,245", "31 gaps"),
    ]


def test_another_account_is_not_counted(app, vault):
    """The pages read the vault's first account, and so do its figures."""
    before = built(app)
    other, _ = store.upsert_user("other456", "otheruser", "t", "r", None)
    item = ("other", "post", "examplesecond", "Other topic", 2020, False, False)
    insert(other.id, item)
    assert built(app) == before


def test_an_empty_vault_says_so(app, client, user):
    for section in built(app).values():
        assert not section.get("items") and not section.get("rows")
        assert section["empty"] != "Nothing to show yet."
        assert section["empty"] in client.get("/reports").text


def test_no_account_yet(client, app):
    assert client.get("/reports").status_code == 200
    sections = client.get("/api/v1/reports").json()["sections"]
    assert not any(s.get("items") or s.get("rows") for s in sections)


def test_the_page_and_the_phone_show_the_same(client, app, vault):
    page = client.get("/reports")
    assert page.status_code == 200
    assert 'href="/reports" aria-current="page">Reports</a>' in page.text
    got = client.get("/api/v1/reports").json()
    assert got["sections"] == list(built(app).values())
    for section in got["sections"]:
        assert section["title"] in page.text
    got["generated"] = "2026-01-05T06:00:00Z"  # the clock's, so not recorded
    _same("reports", got)
