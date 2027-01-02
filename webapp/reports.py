"""The Reports page's figures, as the sections ``fieldkit.reports`` draws and the phone reads
from ``/api/v1/reports``. Each section's words are beside its figures: both show what is sent.

The vault does not record when something was saved or reviewed, and ``created_utc`` is the day it
was written on Reddit, so no section here is a pace of saving or reviewing."""

import sqlite3
from collections import Counter
from typing import Any

from fieldkit import reports as fk
from fieldkit.pages import count

from . import store, words

TOP = 10  # the bars of a ranked section: a phone would scroll past hundreds
NOTHING = "Nothing is saved yet."


def percent(part: int, whole: int) -> str:
    """A whole percent, for a whole that is not nought."""
    return f"{round(part / whole * 100)}%"


def ranked(n: Counter[str]) -> list[tuple[str, int]]:
    """The most first, and by name among equals."""
    return sorted(n.items(), key=lambda one: (-one[1], one[0].casefold()))


def now(live: list[Any], archived: int) -> dict[str, Any]:
    """What is saved, how much of it is reviewed, and what was unsaved and kept here."""
    total, done = len(live), sum(r["reviewed"] for r in live)
    tiles = [
        ("Saved", total, "not archived"),
        ("Reviewed", done, f"{percent(done, total)} of saved" if total else ""),
        (
            "Still to review",
            total - done,
            f"{percent(total - done, total)} of saved" if total else "",
        ),
        ("Unsaved so far", archived, "archived here"),
    ]
    return fk.stats(
        "The vault now",
        tiles if total or archived else [],
        note="An item unsaved from this app stays here, archived. It counts in Unsaved so far and"
        " in the copies, and nowhere else on this page. One unsaved on Reddit itself still"
        " counts as saved.",
        empty=NOTHING,
    )


def backlog(live: list[Any]) -> dict[str, Any]:
    """What is still to review in each category, and how much of the category that is."""
    whole = Counter(r["category"] for r in live)
    left = ranked(Counter(r["category"] for r in live if not r["reviewed"]))
    clear = len(whole) - len(left)
    more = f" The first {TOP} of {len(left)} are shown." if len(left) > TOP else ""
    return fk.bars(
        "Still to review by category",
        [
            (name, n, f"{n:,} of {whole[name]:,} ({percent(n, whole[name])})")
            for name, n in left[:TOP]
        ],
        note="Items not reviewed, of all that is saved in the category."
        f" {count(clear, 'category has', 'categories have')} nothing left to review."
        + more,
        empty="Everything saved is reviewed." if live else NOTHING,
    )


def kinds(live: list[Any]) -> dict[str, Any]:
    """Posts against comments, each with what is left of it."""
    whole = Counter(r["item_type"] for r in live)
    left = Counter(r["item_type"] for r in live if not r["reviewed"])
    return fk.stats(
        "Posts and comments",
        [
            (words.KINDS[kind], whole[kind], f"{left[kind]:,} to review")
            for kind in ("post", "comment")
            if live
        ],
        empty=NOTHING,
    )


def places(live: list[Any]) -> dict[str, Any]:
    """The subreddits with the most saved items."""
    subs = ranked(Counter(r["subreddit"] for r in live))
    shown = subs[:TOP]
    note = ""
    if len(subs) > TOP:
        held = percent(sum(n for _, n in shown), len(live))
        once = sum(n == 1 for _, n in subs)
        note = (
            f"The first {TOP} of {len(subs)} subreddits, with {held} of what is saved."
            f" {count(once, 'subreddit has', 'subreddits have')} a single item."
        )
    return fk.bars(
        "Where my saves come from",
        [(f"r/{name}", n) for name, n in shown],
        note=note,
        empty=NOTHING,
    )


def ages(live: list[Any]) -> dict[str, Any]:
    """The year each item was written, the latest first."""
    years = Counter(r["year"] for r in live)
    return fk.bars(
        "How old my saves are",
        sorted(years.items(), reverse=True),
        note="By the year the post or comment was written on Reddit. The day it was saved is"
        " not recorded.",
        empty=NOTHING,
    )


def copies(con: sqlite3.Connection, items: list[Any]) -> dict[str, Any]:
    """The whole threads kept for these items, archived ones too, as a sync copies them."""
    rows = {
        r["thread_id"]: r
        for r in con.execute(
            "SELECT thread_id, copied, due, comments, missing FROM threads"
        )
    }
    wanted = {store.thread_id(store.Record(**dict(i))) for i in items} - {None}
    asked = [rows[t] for t in wanted if t in rows]
    held = [r for r in asked if r["copied"]]
    # One with no copy and no day to ask again was given up on: store.refuse_thread
    refused = sum(not r["copied"] and not r["due"] for r in asked)
    missing = sum(r["missing"] or 0 for r in held)
    tiles = [
        ("Threads copied", len(held), f"of {len(wanted):,}"),
        ("Waiting", len(wanted) - len(held) - refused, "to be copied"),
        ("Refused", refused, "by Reddit", "warn" if refused else ""),
        (
            "Comments held",
            sum(r["comments"] or 0 for r in held),
            count(missing, "gap", sep=True) if missing else "",
        ),
    ]
    return fk.stats(
        "How well the vault is kept",
        tiles if wanted else [],
        note="The whole thread around each item, unsaved ones included. A gap is a comment, or"
        " a run of replies, that Reddit listed and the copy does not have.",
        empty="No thread to copy yet.",
    )


def build(con: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every section for the vault's account, from one reading of its items."""
    items = con.execute(
        "SELECT item_type, reddit_id, permalink, subreddit, substr(created_utc, 1, 4) AS year,"
        " coalesce(category, 'No category') AS category, coalesce(reviewed, 0) AS reviewed,"
        " coalesce(archived, 0) AS archived FROM saved_items"
        # the account every page shows: store.find_user, read from the same moment
        " WHERE user_id = (SELECT id FROM users ORDER BY id LIMIT 1)"
    ).fetchall()
    live = [i for i in items if not i["archived"]]
    return [
        now(live, len(items) - len(live)),
        backlog(live),
        kinds(live),
        places(live),
        ages(live),
        copies(con, items),
    ]
