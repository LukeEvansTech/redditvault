"""Every word the pages and the phone show about an item, a filter or a sync, in one place."""

import re
from html import unescape

from fieldkit.pages import count

ALL = "All"
KINDS = {"all": ALL, "post": "Posts", "comment": "Comments"}
STATUSES = {"all": ALL, "unreviewed": "Unreviewed", "reviewed": "Reviewed"}
# The archived toggle names the action that leads to each value.
ARCHIVED = {"0": "Hide archived", "1": "Show archived"}

REVIEWED_BADGE = "reviewed"
ARCHIVED_BADGE = "archived"
# Badge tones are the design's badge classes; "plain" is a badge with no tone class.
KIND_TONE = "plain"
REVIEWED_TONE = "ok"
ARCHIVED_TONE = "warn"
OPEN = "Open on Reddit"
ITEM_LABELS = {
    "category": "Category",
    "score": "Score",
    "posted": "Posted",
    "synced": "Synced",
    "note": "Note",
}
FILTER_LABELS = {
    "subreddit": "Subreddit",
    "type": "Type",
    "status": "Status",
    "archived": "Archived",
    "search": "Search",
    "search_hint": "Title, text, subreddit or author",
    "category_search": "Search in category",
}
MARK_REVIEWED = "Mark reviewed"
MARK_UNREVIEWED = "Mark unreviewed"
UNSAVE = "Unsave on Reddit"
UNSAVE_ASK = "Remove this from your saved list on Reddit? It stays here, archived."
UNSAVED = "Unsaved on Reddit. Kept here as archived."
ALREADY_ARCHIVED = "This item is already unsaved and archived."
SAVE_AGAIN = "Save again on Reddit"
SAVED_AGAIN = "Saved on Reddit again."
ALREADY_SAVED = "This item is already saved on Reddit."
RECENTLY_UNSAVED = "Recently unsaved"
NOTHING_UNSAVED = "Nothing unsaved yet. An item you unsave on Reddit is listed here."
CHANGED = "This item changed since the page was loaded. Nothing was changed."
SAVE_BUSY = "A change to this item is already in progress. Try again in a moment."
REDDIT_BUSY = "Reddit is busy. Nothing was changed. Try again in a few minutes."
NO_ANSWER = (
    "Reddit did not answer, so it may still have made the change. "
    "Nothing was changed here. Try again."
)

COPY = "Saved copy"
NO_COPY = "No saved copy of this thread yet"
SAVED_COMMENT = "The comment you saved"
IN_THREAD = "Show it in the conversation"
CONVERSATION = "Conversation"
DISK_FULL = "The disk is nearly full, so no more pictures or videos were kept"
PICTURE, VIDEO = "Picture", "Video"
PICTURE_MARK = "[picture]"  # where the text had one; it is drawn below the text
NO_COMMENTS = "Nobody had commented when this was copied."
SAVED_BADGE = "saved"

SYNC_NOW = "Sync now"
SYNC_STARTED = "Sync started."
SYNC_RUNNING = "A sync is already running."
NOT_CONNECTED = "Connect Reddit first."  # Run now with no account
SYNCING = "Syncing now"
REFRESH = "Refresh now"
NEVER = "never"
CONNECT = (
    "Redditvault reads the posts and comments you saved on Reddit and keeps a copy here. "
    "Connect the account to start."
)
CONNECT_TITLE = "Connect Reddit"
CONNECT_FIRST = "Connect Reddit on the website first."
LAST_SYNC = "synced"
LAST_SUCCESS = "Last successful sync"
RECONNECT = "Reddit may need reconnecting on the website."
RECONNECT_LINK = "Reconnect Reddit"
REDDIT_LINKS = "Reddit links"  # the setting page's own title

NO_ITEM = "No such item."
NO_MATCH = "No items match these filters."
EXCERPT = 200
CUT_SHORT = "[This copy stops at 2,000 characters.]"
INCLUDING_ARCHIVED = " including archived"


def items_text(n: int, archived: bool) -> str:
    """The home list's count."""
    return count(n, "item", sep=True) + (INCLUDING_ARCHIVED if archived else "")


def category_text(shown: int, total: int) -> str:
    """A category's count: what the filters let through of all it holds.
    The page's heading and the phone both show it."""
    return f"{count(shown, sep=True)} of {count(total, 'item', sep=True)}"


def copying_text(left: int) -> str:
    """The home page's line while threads wait to be copied."""
    return f"{count(left, 'thread', sep=True)} still to copy"


def fetching_text(left: int) -> str:
    """The home page's line while pictures and videos wait to be fetched."""
    return f"{count(left, 'picture or video', 'pictures and videos', sep=True)} still to copy"


def no_file_text(n: int) -> str:
    """Under a post or comment: pictures and videos it had that are not held."""
    return f"{count(n, 'picture or video', 'pictures and videos', sep=True)} not in this copy"


def missing_text(n: int) -> str:
    """Under a copy: comments Reddit listed and would not give."""
    return f"Not in this copy: {count(n, 'comment', sep=True)} Reddit listed but did not give, usually removed ones."


def search_text(n: int, query: str) -> str:
    """A search's count, the same words on the page and the phone."""
    return f"{count(n, 'result', sep=True)} for “{query}”"


def no_results(query: str, archived: bool, filtered: bool = False) -> str:
    """A search that found nothing, and what it left out."""
    hidden = (
        ""
        if archived
        else f" Archived items are not searched: choose {ARCHIVED['1']} to include them."
    )
    where = " with these filters" if filtered else ""
    return f"Nothing matches “{query}”{where}.{hidden}"


def no_categories(syncing: bool) -> str:
    """A running sync has no Sync now button."""
    if syncing:
        return "Categories will appear as your saved items arrive."
    return "No categories yet. Sync to fetch your saved items."


def nothing_saved(archived: bool, syncing: bool) -> str:
    """The home list's empty state."""
    if syncing:
        return "Fetching your saved items from Reddit."
    hidden = "" if archived else ", or all of it is archived"
    return f"Nothing saved here{hidden}. Use Sync now to fetch your saves."


def unsave_failed(error: str) -> str:
    """Unsave refused by Reddit, or by the stale check."""
    return f"Unsave failed: {error}"


def save_failed(error: str) -> str:
    """Saving again refused by Reddit."""
    return f"Save failed: {error}"


# The alert when a sync fails in a way it reports (Reddit refused, the token is gone); the
# body is the run's own error. A crash is fieldkit's "Problem: the sync crashed".
SYNC_FAILED_ALERT = "Problem: the sync failed"
OPEN_RUNS = "Open the runs"


def failure(error: str) -> str:
    """The notice for a failed last sync."""
    return f"The last sync failed: {error}."


def title(item) -> str:
    """The line an item is listed under."""
    if item.item_type == "post":
        return unescape(item.title or "") or "Untitled post"
    return f"Comment on: {unescape(item.post_title)}" if item.post_title else "Comment"


def _own(item) -> str | None:
    # Reddit's API answers with &, < and > escaped, and the store keeps its answer as it came
    return (
        unescape((item.selftext if item.item_type == "post" else item.body) or "")
        or None
    )


def text(item) -> str | None:
    """An item's own text; a link post without any shows its link, as plain text."""
    if _own(item):
        return _own(item)
    if item.item_type == "post" and not item.is_self and item.url:
        return unescape(str(item.url))
    return None


# Reddit's Markdown taken off a preview, in this order: code first has its marks escaped, so the
# rules after it leave them, and escapes go last, so a typed star stays one.
_PLAIN = [
    (re.compile(pattern, re.M), to)
    for pattern, to in (
        (r">!([^\n]*?)!<", r"\1"),
        (r"^[ \t]*(?:>[ \t]*)+", ""),
        (r"^[ \t]*(?:(?:```|~~~)[^`\n]*|(?:[-*_][ \t]*){3,}|[|:\- \t]+)$", ""),
        (r"^[ \t]*#{1,6}[ \t]+", ""),
        (r"^[ \t]*(?:\\?-|[*+])[ \t]+", "• "),
        (r"(`{1,3})([^`\n]+)\1", lambda m: re.sub(r"([!-/:-@\[-`{-~])", r"\\\1", m[2])),
        (r"!\[(?:img|gif)\]\([^)\n]*\)", PICTURE_MARK),
        (
            r"(?<!\\)!?\[((?:\\.|[^\[\]\\\n])*)\]"
            r"\([^()\s]+(?:\([^()\s]*\)[^()\s]*)*(?: [^)\n]*)?\)",
            r"\1",
        ),
        (r"(?<!\\)(\*{1,3}|~~)(?=[^\s*~])([^\n]*?[^\s\\])\1", r"\2"),
        (r"(?<!\\)(\*{1,3})(?=[^\s*])([^*\n]*[^\s*\\])\1", r"\2"),  # one inside another
        (r"(?<![\w\\])(_{1,3})(?=[^\s_])([^\n]*?[^\s\\])\1(?!\w)", r"\2"),
        (r"\\([!-/:-@\[-`{-~])", r"\1"),
    )
]
_READ = (
    EXCERPT * 10
)  # far more of a text than a preview needs, however much of it is marks


def _plain(markdown: str) -> str:
    """The start of a text as one run of words, for a preview."""
    out = markdown[:_READ]
    for pattern, to in _PLAIN:
        out = pattern.sub(to, out)
    out = " ".join(unescape(out).replace("\u200b", "").split())
    return out[:EXCERPT] + "…" if len(out) > EXCERPT or len(markdown) > _READ else out


def excerpt(item) -> str | None:
    """The start of ``text`` the lists show, without its Markdown; a link is never cut."""
    own = _own(item)
    if not own:
        return text(item)
    return _plain(own) or None


def sync_tone(synced, failed, syncing) -> str:
    """A past success is history while the current sync is running or failed."""
    if syncing:
        return "warn"
    if failed:
        return "plain"
    return "ok" if synced else "warn"


def kind(item) -> str:
    """The kind badge's word: the stored value, as the pages show it."""
    return str(item.item_type)


def points(item) -> str:
    """'42 pts'."""
    return score_text(item.score)


def score_text(score: int) -> str:
    """'42 pts', for a score on its own."""
    return f"{score} pts"


def by(name: str | None) -> str:
    """'by u/name', for a name on its own."""
    return f"by u/{name or '[deleted]'}"


def copied_text(comments: int) -> str:
    """Above a copy, before the time it was made."""
    return f"The post and {count(comments, 'comment', sep=True)}, copied"


def unreviewed_text(n: int) -> str:
    """The home figure for items waiting to be reviewed."""
    return f"{n} unreviewed"


def archived_text(n: int) -> str:
    """The home figure for items unsaved on Reddit and kept here."""
    return f"{n} archived"


def author(item) -> str:
    """'by u/name'."""
    return by(item.author)


def review_action(item) -> str:
    """The review button's label."""
    return MARK_UNREVIEWED if item.reviewed else MARK_REVIEWED
