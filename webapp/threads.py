"""Copies of whole threads: what one holds, how a newer copy joins an older one, and the rows
its page shows. The text stays as Reddit's API sends it (``&amp;``), as ``saved_items`` keeps it.
"""

import gzip
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from html import unescape
from typing import Any

from fieldkit import markdown

from . import store

# What Reddit puts in place of words and names that are gone.
GONE = ("[deleted]", "[removed]", "[deleted by user]")
GONE_NOTICE = "[ Removed by Reddit"  # then a reason, or the closing bracket
_WORDS = ("author", "title", "selftext", "body")
MAX_DEPTH = 8  # replies below this are drawn at it, so a deep thread stays readable


def gone(text: str | None) -> bool:
    """Whether Reddit put this in place of what was written."""
    return text in GONE or str(text).startswith(GONE_NOTICE)


def join(old: dict, new: dict) -> dict:
    """The newer copy of a post or comment, keeping from the older what is gone from Reddit."""
    kept = {k: old[k] for k in _WORDS if k in old and gone(new.get(k))}
    return {**old, **new, **kept}


def _saved_words(item: store.Record) -> dict:
    """What the vault already held of a saved item, in a copy's shape."""
    own = {k: getattr(item, k) for k in _WORDS}
    return {k: v for k, v in own.items() if v}


def keep(
    user_id: int,
    thread_id: str,
    post: dict,
    comments: dict[str, dict],
    missing: set[str],
) -> None:
    """Store a copy just read, joined to the one held, and mend saved text once cut short."""
    old = load(thread_id) or {"post": {}, "comments": {}}
    post = join(old["post"], post)
    comments = {
        **old["comments"],
        **{i: join(old["comments"].get(i, {}), c) for i, c in comments.items()},
    }
    for item in store.thread_items(user_id, thread_id):
        if item.item_type == "post":
            post = join(_saved_words(item), post)
            store.mend_text(item, post.get("selftext", ""))
        elif item.reddit_id in comments:
            own = join(_saved_words(item), comments[item.reddit_id])
            comments[item.reddit_id] = own
            store.mend_text(item, own.get("body", ""))
    data = gzip.compress(json.dumps({"post": post, "comments": comments}).encode())
    created = datetime.fromtimestamp(post.get("created_utc", 0), UTC)
    store.put_thread(
        thread_id,
        data,
        len(comments),
        len(missing - set(comments)),
        created.replace(tzinfo=None),
    )


def load(thread_id: str) -> dict | None:
    """The copy of a thread: ``post``, and ``comments`` by id. None when there is none."""
    row = store.get_thread(thread_id)
    return json.loads(gzip.decompress(row.data)) if row and row.data else None


def when(entry: dict) -> datetime:
    """When a post or comment was written."""
    return datetime.fromtimestamp(entry.get("created_utc", 0), UTC)


def prose(text: str | None) -> Any:
    """A post's or comment's Markdown as safe HTML."""
    return markdown.render(unescape(text or ""))


def replies(copy: dict) -> dict[str, list[dict]]:
    """Every comment under what it answers, best first; ``""`` holds the top level. One whose
    parent is not in the copy (Reddit removed it) is shown at the top level."""
    under: dict[str, list[dict]] = {}
    for c in copy["comments"].values():
        parent = c.get("parent_id", "").removeprefix("t1_")
        under.setdefault(parent if parent in copy["comments"] else "", []).append(c)
    for group in under.values():
        group.sort(key=lambda c: c.get("score", 0), reverse=True)
    return under


def rows(tops: list[dict], under: dict[str, list[dict]]) -> Iterator[tuple[int, dict]]:
    """Those top-level comments and all below them, in reading order, each with its depth."""
    stack = [(0, c) for c in reversed(tops)]
    while stack:
        depth, comment = stack.pop()
        yield min(depth, MAX_DEPTH), comment
        stack += [(depth + 1, c) for c in reversed(under.get(comment["id"], []))]


def top_of(copy: dict, comment_id: str) -> str:
    """The id of the top-level comment that ``comment_id`` sits under."""
    comments = copy["comments"]
    while (parent := comments[comment_id].get("parent_id", "")[3:]) in comments:
        comment_id = parent
    return comment_id
