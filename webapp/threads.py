"""Copies of whole threads: what one holds, how a newer copy joins an older one, and the rows
its page shows. The text stays as Reddit's API sends it (``&amp;``), as ``saved_items`` keeps it.
"""

import gzip
import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from html import unescape
from typing import Any

from fieldkit import markdown

from . import media, store, words

# What Reddit puts in place of words and names that are gone.
GONE = ("[deleted]", "[removed]", "[deleted by user]")
GONE_NOTICE = "[ Removed by Reddit"  # then a reason, or the closing bracket
_WORDS = ("author", "title", "selftext", "body")
_SHOWN = ("url", "post_hint", "preview", "media", "crosspost_parent_list")
# What the shared Markdown leaves as typed: Reddit's mark for a picture (one it hosts is drawn
# below the text, a Giphy one is linked), a link with words of its own, and an escape. Not in code.
_REDDIT = re.compile(
    r"(?P<code>```.*?```|`[^`\n]+`)"
    r"|!\[(?:img|gif)\]\((?:giphy\|(?P<giphy>[\w-]++)[^)\s]*+|[\w-]++)(?:\s[^)\n]{0,300}+)?\)"
    r"|(?<!!)\[(?P<words>[^\[\]\n]++)\]\((?P<to>[^()\s]{1,2000}+)(?:\s[^)\n]{0,300}+)?\)"
    r"|\\(?P<mark>[-_.!()\[\]~>+&])",
    re.S,
)
_ESCAPE = re.compile(r"\\([-_.!()\[\]~>+&])")
MAX_DEPTH = 8  # replies below this are drawn at it, so a deep thread stays readable


def gone(text: str | None) -> bool:
    """Whether Reddit put this in place of what was written."""
    return text in GONE or str(text).startswith(GONE_NOTICE)


def join(old: dict, new: dict) -> dict:
    """The newer copy of a post or comment, keeping from the older what is gone from Reddit."""
    kept = {k: old[k] for k in _WORDS if k in old and gone(new.get(k))}
    both = {**old, **new, **kept}
    if inside := old.get("media_metadata"):
        fresh = new.get("media_metadata", {}).items()
        both["media_metadata"] = inside | {
            k: v for k, v in fresh if k not in inside or v.get("status") == "valid"
        }
    if media.of(old).keys() - media.of(both).keys():  # the picture or video is gone
        both.update({k: old[k] for k in _SHOWN if k in old})
    return both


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
        elif (short := store.short_id(item)) in comments:
            own = join(_saved_words(item), comments[short])
            comments[short] = own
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


def own_text(item: store.Record) -> str | None:
    """An item's text for its own page. One of exactly ``store.CUT`` characters was cut when it
    was saved: if it was edited since, the copy has a whole one; if not, it says where it stops.
    """
    post = item.item_type == "post"
    shown = words.text(item)
    if len((item.selftext if post else item.body) or "") != store.CUT:
        return shown
    copy = load(store.thread_id(item) or "") or {"post": {}, "comments": {}}
    own = copy["post"] if post else copy["comments"].get(store.short_id(item), {})
    whole = own.get("selftext" if post else "body") or ""
    if len(whole) > store.CUT:
        return unescape(whole)
    return f"{shown}…\n\n{words.CUT_SHORT}"


def when(entry: dict) -> datetime:
    """When a post or comment was written."""
    return datetime.fromtimestamp(entry.get("created_utc", 0), UTC)


def _plainer(m: re.Match) -> str:
    if m["code"]:
        return m["code"]
    if m["giphy"]:
        return f"https://giphy.com/gifs/{m['giphy']}"
    if m["words"]:  # the address stays in sight, as the shared Markdown means it to
        said, to = (_ESCAPE.sub(r"\1", m[k]) for k in ("words", "to"))
        return to if said == to else f"{said} ({to})"
    return m["mark"] or words.PICTURE_MARK


def prose(text: str | None) -> Any:
    """A post's or comment's Markdown as safe HTML."""
    return markdown.render(_REDDIT.sub(_plainer, unescape(text or "")))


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
    # Only t1_ is a comment: the post (t3_) can share a comment's short id.
    while (
        parent := comments[comment_id].get("parent_id", "").removeprefix("t1_")
    ) in comments:
        comment_id = parent
    return comment_id
