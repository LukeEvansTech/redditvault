"""Storage: the app's SQLite file, read and written through ``fieldkit.db``.

The tables are the ones SQLAlchemy created, spelled out as ``CREATE TABLE IF NOT EXISTS`` so a
file made by an older image opens untouched, and an older image opens a file made by this one.
Values keep SQLAlchemy's on-disk forms: a DateTime is naive UTC text with microseconds
(``2026-01-02 03:04:05.000123``), a Boolean is 0 or 1, and column defaults are applied here
because the old schema had none in the file.
"""

import re
import sqlite3
from datetime import datetime, timedelta
from html import unescape
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

from fieldkit import archive, runs
from fieldkit.db import DB, add_column

from . import runtime

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER NOT NULL,
    reddit_id VARCHAR(20) NOT NULL,
    username VARCHAR(50) NOT NULL,
    access_token TEXT,
    refresh_token TEXT,
    token_expires_at DATETIME,
    last_sync_at DATETIME,
    sync_in_progress BOOLEAN,
    created_at DATETIME,
    updated_at DATETIME,
    PRIMARY KEY (id)
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_users_reddit_id ON users (reddit_id);
CREATE TABLE IF NOT EXISTS api_keys (
    id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    key_hash VARCHAR(64) NOT NULL,
    name VARCHAR(100) NOT NULL,
    created_at DATETIME,
    last_used_at DATETIME,
    is_active BOOLEAN,
    PRIMARY KEY (id),
    FOREIGN KEY(user_id) REFERENCES users (id)
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_api_keys_key_hash ON api_keys (key_hash);
CREATE INDEX IF NOT EXISTS ix_api_keys_user_id ON api_keys (user_id);
CREATE TABLE IF NOT EXISTS saved_items (
    id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    reddit_id VARCHAR(20) NOT NULL,
    reddit_fullname VARCHAR(20) NOT NULL,
    item_type VARCHAR(10) NOT NULL,
    subreddit VARCHAR(50) NOT NULL,
    author VARCHAR(50),
    permalink TEXT NOT NULL,
    score INTEGER,
    created_utc DATETIME NOT NULL,
    title TEXT,
    url TEXT,
    selftext TEXT,
    is_self BOOLEAN,
    num_comments INTEGER,
    body TEXT,
    post_title TEXT,
    category VARCHAR(100),
    synced_at DATETIME,
    reviewed BOOLEAN,
    archived BOOLEAN,
    notes TEXT,
    PRIMARY KEY (id),
    CONSTRAINT uq_user_reddit_item UNIQUE (user_id, reddit_id),
    FOREIGN KEY(user_id) REFERENCES users (id)
);
CREATE INDEX IF NOT EXISTS ix_saved_items_category ON saved_items (category);
CREATE INDEX IF NOT EXISTS ix_saved_items_created_utc ON saved_items (created_utc);
CREATE INDEX IF NOT EXISTS ix_saved_items_subreddit ON saved_items (subreddit);
CREATE INDEX IF NOT EXISTS ix_saved_items_user_category ON saved_items (user_id, category);
CREATE INDEX IF NOT EXISTS ix_saved_items_user_id ON saved_items (user_id);
-- When each archived item was unsaved: the order of Recently unsaved. Its own table, because
-- saved_items stays as the older image made it.
CREATE TABLE IF NOT EXISTS unsaved (
    reddit_id TEXT PRIMARY KEY,
    at DATETIME NOT NULL
);
CREATE TABLE IF NOT EXISTS threads (
    thread_id TEXT PRIMARY KEY,
    copied DATETIME,
    due DATETIME,
    refused INTEGER NOT NULL DEFAULT 0,
    comments INTEGER,
    missing INTEGER,
    data BLOB
);
CREATE TABLE IF NOT EXISTS media (
    media_id TEXT PRIMARY KEY,
    addresses TEXT NOT NULL,
    due DATETIME,
    refused INTEGER NOT NULL DEFAULT 0,
    file TEXT
);
"""
CUT = 2000  # saved text was once cut to this many characters
# A thread young when it is copied is copied once more, when most of its talk is over.
YOUNG, SETTLE = timedelta(days=30), timedelta(days=7)
REFUSALS = (
    3  # a thread Reddit refuses (gone, or private) is asked for this often, a day apart
)
# Where a link post's address is not a page to keep: Reddit's own, or a video or picture.
_NOT_PAGES = tuple(
    "reddit.com redd.it redditmedia.com youtube.com youtu.be vimeo.com streamable.com imgur.com "
    "giphy.com gfycat.com".split()
)
_FILE = re.compile(r"\.(?:jpe?g|png|gifv?|webp|mp4|webm)$", re.I)
_THREAD = re.compile(r"/comments/([a-z0-9]+)", re.I)

_STAMP = "%Y-%m-%d %H:%M:%S.%f"
_DATETIMES = {
    "token_expires_at",
    "last_sync_at",
    "created_at",
    "updated_at",
    "last_used_at",
    "created_utc",
    "synced_at",
    "copied",
    "due",
}
_BOOLEANS = {"sync_in_progress", "is_active", "is_self", "reviewed", "archived"}
_USER_FIELDS = {
    "access_token",
    "refresh_token",
    "token_expires_at",
    "last_sync_at",
    "sync_in_progress",
}
_ITEM_FIELDS = (
    "user_id reddit_id reddit_fullname item_type subreddit author permalink score created_utc "
    "title url selftext is_self num_comments body post_title category synced_at reviewed "
    "archived notes"
).split()
# fieldkit's rule: every word typed is somewhere in these, ignoring case and accents.
# A link post shows its address as its text; any other item's address is only its place on Reddit.
# Reddit's own words are stored with &, < and > escaped, and searched as they are shown.
_SHOWN = "replace(replace(replace({}, '&lt;', '<'), '&gt;', '>'), '&amp;', '&')".format
_SEARCH = (
    f"found(?, {_SHOWN('title')}, {_SHOWN('post_title')}, {_SHOWN('body')}, {_SHOWN('selftext')}, "
    "'r/' || subreddit, 'u/' || author, category, notes, "
    f"CASE WHEN item_type = 'post' AND is_self IS NOT 1 THEN {_SHOWN('url')} END)"
)


class Record(SimpleNamespace):  # pylint: disable=too-few-public-methods
    """One row, read by attribute, with dates as datetimes and flags as bools."""


class User:  # pylint: disable=too-few-public-methods
    """A Reddit account."""

    id: int
    reddit_id: str
    username: str
    access_token: str | None
    refresh_token: str | None
    token_expires_at: datetime | None
    last_sync_at: datetime | None
    sync_in_progress: bool | None
    created_at: datetime | None
    updated_at: datetime | None

    def __init__(self, **columns: Any):
        self.__dict__.update(columns)

    def is_token_expired(self) -> bool:
        """Check if access token needs refresh."""
        if not self.token_expires_at:
            return True
        # Refresh 5 minutes early to avoid edge cases
        return datetime.utcnow() >= (self.token_expires_at - timedelta(minutes=5))


class Page:
    """One page of results: its items and the count of all of them."""

    def __init__(self, items: list[Record], page: int, per_page: int, total: int):
        self.items = items
        self.page = page
        self.per_page = per_page
        self.total = total


def db_path(uri: str, instance_path: str) -> Path:
    """The file a ``sqlite:`` URL names, resolved as Flask-SQLAlchemy resolved it: the part
    after ``sqlite:///`` up to any ``?`` is the path, and a relative one sits in the instance
    folder (made if missing). Any other database, an in-memory one, or a ``uri=true`` file URL
    is refused, because each would open something other than the file on the volume."""
    scheme, sep, rest = uri.partition("://")
    if sep == "" or scheme not in ("sqlite", "sqlite+pysqlite"):
        raise ValueError(
            f"DATABASE_URL must be a SQLite file URL such as sqlite:////data/reddit_saved.db, "
            f"not {scheme or 'a bare path'}"
        )
    authority, slash, tail = rest.partition("/")
    if authority or not slash:
        raise ValueError(
            "DATABASE_URL must be sqlite:///relative.db or sqlite:////absolute.db "
            "(three slashes, then the path)"
        )
    name, _, query = tail.partition("?")
    if name in ("", ":memory:"):
        raise ValueError("DATABASE_URL names an in-memory database; it needs a file")
    if parse_qs(query).get("uri", [""])[-1]:
        raise ValueError(
            "DATABASE_URL with uri=true is not supported; give a plain file path"
        )
    path = Path(name)
    if not path.is_absolute():
        Path(instance_path).mkdir(parents=True, exist_ok=True)
        path = Path(instance_path) / path
    return path


def open_db(uri: str, instance_path: str) -> DB:
    """Open the file, creating whatever tables it lacks, the run ledger's included."""

    def migrate(c: sqlite3.Connection) -> None:
        # Whether a copy's pictures and videos are in ``media``. A newer copy resets it.
        add_column(c, "threads", "listed", "INTEGER NOT NULL DEFAULT 0")

    return DB(
        db_path(uri, instance_path), SCHEMA + runs.SCHEMA + archive.SCHEMA, migrate
    )


def get_db() -> DB:
    """The current app's database."""
    assert runtime.db is not None, "create_app has not run"
    return runtime.db


def _stamp(value: datetime | None) -> str | None:
    return None if value is None else value.strftime(_STAMP)


def _flag(value: Any) -> int | None:
    # SQLAlchemy's Boolean takes None, True, False, 0 and 1 and refuses the rest.
    if value not in (None, True, False):
        raise TypeError(f"Not a boolean value: {value!r}")
    return None if value is None else int(value)


def _read(row: Any, cls: type = Record) -> Any:
    if row is None:
        return None
    fields = dict(row)
    for name, value in fields.items():
        if value is None:
            continue
        if name in _DATETIMES:
            fields[name] = datetime.fromisoformat(value)
        elif name in _BOOLEANS:
            fields[name] = bool(value)
    return cls(**fields)


# Users


def get_user(user_id: int) -> User | None:
    """The user with this id, or None."""
    return _read(get_db().one("SELECT * FROM users WHERE id = ?", user_id), User)


def find_user(username: str | None = None) -> User | None:
    """The named user, or the first one when no name is given."""
    if username:
        row = get_db().one("SELECT * FROM users WHERE username = ?", username)
    else:
        row = get_db().one("SELECT * FROM users ORDER BY id LIMIT 1")
    return _read(row, User)


def upsert_user(
    reddit_id: str,
    username: str,
    access_token: str | None,
    refresh_token: str | None,
    token_expires_at: datetime | None,
) -> tuple[User, bool]:
    """Sign a user in: create the row, or refresh its tokens. Returns (user, is_new).
    An existing user keeps its refresh token when Reddit sends none."""
    db = get_db()
    now = _stamp(datetime.utcnow())
    existing = db.one("SELECT * FROM users WHERE reddit_id = ?", reddit_id)
    if existing is None:
        user_id = db.run(
            "INSERT INTO users (reddit_id, username, access_token, refresh_token, "
            "token_expires_at, sync_in_progress, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
            reddit_id,
            username,
            access_token,
            refresh_token,
            _stamp(token_expires_at),
            now,
            now,
        )
    else:
        user_id = existing["id"]
        db.run(
            "UPDATE users SET access_token = ?, refresh_token = ?, token_expires_at = ?, "
            "updated_at = ? WHERE id = ?",
            access_token,
            refresh_token or existing["refresh_token"],
            _stamp(token_expires_at),
            now,
            user_id,
        )
    user = get_user(user_id)
    assert user is not None  # the row was just written
    return user, existing is None


def update_user(user_id: int, **fields: Any) -> None:
    """Set some of a user's columns; ``updated_at`` moves with every change."""
    unknown = set(fields) - _USER_FIELDS
    if unknown:
        raise ValueError(f"not a user column: {sorted(unknown)}")
    values = [
        _flag(v) if k == "sync_in_progress" else _stamp(v) if k in _DATETIMES else v
        for k, v in fields.items()
    ]
    sets = "".join(f"{name} = ?, " for name in fields)
    get_db().run(
        f"UPDATE users SET {sets}updated_at = ? WHERE id = ?",
        *values,
        _stamp(datetime.utcnow()),
        user_id,
    )


def save_tokens(
    user: User, access_token: str, expires_in: int, refresh_token: str | None = None
) -> None:
    """Store a refreshed token set on the row and on the object the caller holds."""
    expires_at = datetime.utcnow() + timedelta(seconds=expires_in)
    fields = {"access_token": access_token, "token_expires_at": expires_at}
    if refresh_token:
        fields["refresh_token"] = refresh_token
    update_user(user.id, **fields)
    user.__dict__.update(fields)


# Saved items
#
# An item is one Reddit fullname (``t3_abc``): a post and a comment can share the short id
# ``abc``. The file allows a ``reddit_id`` once per user and must not change, so that column is
# the row's key: the short id for the first of such a pair stored, the fullname for the second.
# A key never changes, so an address, a queued page or a phone that holds one keeps its item.


def _which(user_id: int, item_id: str) -> tuple[str, list[Any]]:
    """The clause for one item, named by its key or its fullname. A short id is only ever the
    row that holds it as its key, never the other item of a pair."""
    short = item_id.partition("_")[2]
    if not short:
        return "user_id = ? AND reddit_id = ?", [user_id, item_id]
    # Both keys the fullname can have, so that the unique index finds it.
    where = "user_id = ? AND reddit_id IN (?, ?) AND reddit_fullname = ?"
    return where, [user_id, short, item_id, item_id]


def short_id(item: Any) -> str:
    """An item's id as Reddit's threads give it, without its type."""
    return str(item.reddit_id).rpartition("_")[2]


def get_item(user_id: int, item_id: str) -> Record | None:
    """One saved item by its key or its fullname, or None."""
    where, args = _which(user_id, item_id)
    return _read(get_db().one(f"SELECT * FROM saved_items WHERE {where}", *args))


def insert_item(**fields: Any) -> None:
    """Store a new saved item. ``user_id``, ``reddit_id``, ``reddit_fullname``, ``item_type``,
    ``subreddit``, ``permalink`` and ``created_utc`` are required. When another item holds the
    short id, this one's key is its fullname; the same item twice is still refused."""
    unknown = set(fields) - set(_ITEM_FIELDS)
    if unknown:
        raise ValueError(f"not a saved_items column: {sorted(unknown)}")
    row = {
        "score": 0,
        "synced_at": datetime.utcnow(),
        "reviewed": False,
        "archived": False,
        **fields,
    }
    names = [n for n in _ITEM_FIELDS if n in row]
    values = [
        (
            _flag(row[n])
            if n in _BOOLEANS
            else _stamp(row[n]) if n in _DATETIMES else row[n]
        )
        for n in names
    ]
    key = (
        "CASE WHEN EXISTS (SELECT 1 FROM saved_items WHERE user_id = :user_id"
        " AND reddit_id = :reddit_id AND reddit_fullname <> :reddit_fullname)"
        " THEN :reddit_fullname ELSE :reddit_id END"
    )
    marks = ", ".join(key if n == "reddit_id" else f":{n}" for n in names)
    with get_db().tx() as c:
        c.execute(
            f"INSERT INTO saved_items ({', '.join(names)}) VALUES ({marks})",
            dict(zip(names, values)),
        )


def touch_item(item: Record, score: int, num_comments: int | None) -> None:
    """Record a re-sync of an item already stored: new score, new comment count if known."""
    get_db().run(
        "UPDATE saved_items SET score = ?, synced_at = ?, num_comments = ? WHERE id = ?",
        score,
        _stamp(datetime.utcnow()),
        item.num_comments if num_comments is None else num_comments,
        item.id,
    )


def delete_item(item_id: int) -> None:
    """Remove a saved item row."""
    get_db().run("DELETE FROM saved_items WHERE id = ?", item_id)


def set_state(user_id: int, item_id: str, state: dict) -> Record | None:
    """Apply the ``reviewed``, ``notes`` and ``archived`` keys present in ``state``.
    Returns the item as stored afterwards, or None when there is no such item."""
    item = get_item(user_id, item_id)
    if item is None:
        return None
    sets, values = [], []
    for name in ("reviewed", "notes", "archived"):
        if name in state:
            sets.append(f"{name} = ?")
            values.append(_flag(state[name]) if name in _BOOLEANS else state[name])
    if sets:
        get_db().run(
            f"UPDATE saved_items SET {', '.join(sets)} WHERE id = ?", *values, item.id
        )
    return get_item(user_id, item_id)


def set_reviewed(user_id: int, item_id: str, seen: bool) -> bool | None:
    """Flip ``reviewed``, but only away from ``seen``, the value the page or phone showed: one
    conditional UPDATE. True: flipped. False: it had changed meanwhile. None: no such item.
    """
    where, args = _which(user_id, item_id)
    with get_db().tx() as c:
        cur = c.execute(
            f"UPDATE saved_items SET reviewed = ? WHERE {where}"
            " AND coalesce(reviewed, 0) = ?",
            (int(not seen), *args, int(seen)),
        )
        if cur.rowcount:
            return True
        found = c.execute(f"SELECT 1 FROM saved_items WHERE {where}", args).fetchone()
        return False if found else None


def archive_item(user_id: int, item_id: str) -> bool:
    """Mark an item archived unless it already is. True when this call archived it."""
    item = get_item(user_id, item_id)
    if item is None:
        return False
    with get_db().tx() as c:
        cur = c.execute(
            "UPDATE saved_items SET archived = 1 WHERE id = ?"
            " AND coalesce(archived, 0) = 0",
            (item.id,),
        )
        archive.drop(c, item.reddit_id)
        if cur.rowcount:
            c.execute(
                "INSERT OR REPLACE INTO unsaved (reddit_id, at) VALUES (?, ?)",
                (item.reddit_id, _stamp(datetime.utcnow())),
            )
        return cur.rowcount > 0


def unarchive_item(user_id: int, item_id: str) -> bool:
    """Take an item saved on Reddit again out of the archive. True when this call did."""
    item = get_item(user_id, item_id)
    if item is None:
        return False
    with get_db().tx() as c:
        cur = c.execute(
            "UPDATE saved_items SET archived = 0 WHERE id = ? AND archived = 1",
            (item.id,),
        )
        c.execute("DELETE FROM unsaved WHERE reddit_id = ?", (item.reddit_id,))
        return cur.rowcount > 0


def unsaved_page(user_id: int, page: int, per_page: int) -> Page:
    """The archived items, the latest unsaved first; one with no time recorded comes last."""
    page = max(page, 1)
    db, where = get_db(), "user_id = ? AND archived = 1"
    total = db.one(f"SELECT count(*) AS n FROM saved_items WHERE {where}", user_id)["n"]
    rows = db.all(
        f"SELECT saved_items.* FROM saved_items LEFT JOIN unsaved USING (reddit_id) WHERE {where}"
        " ORDER BY at IS NULL, at DESC, id DESC LIMIT ? OFFSET ?",
        user_id,
        per_page,
        (page - 1) * per_page,
    )
    return Page([_read(r) for r in rows], page, per_page, total)


def _live(archived: bool) -> str:
    """The clause that hides archived rows, unless the page was asked to show them."""
    return "" if archived else " AND coalesce(archived, 0) = 0"


def _kind_status(item_type: str, status: str) -> tuple[str, list[Any]]:
    """The type and review-status filters as SQL; "all" adds nothing."""
    where, args = "", []
    if item_type != "all":
        where += " AND item_type = ?"
        args.append(item_type)
    # A row from before the column had a default holds NULL: it reads as not reviewed.
    if status == "reviewed":
        where += " AND coalesce(reviewed, 0) = 1"
    elif status == "unreviewed":
        where += " AND coalesce(reviewed, 0) = 0"
    return where, args


def items_page(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    user_id: int,
    subreddit: str | None,
    page: int,
    per_page: int,
    archived: bool = False,
    item_type: str = "all",
    status: str = "all",
    text: str = "",
) -> Page:
    """Newest first, those ``text`` finds. A page below 1 is page 1, and one past the end is
    empty."""
    page = max(page, 1)
    where = "user_id = ?" + _live(archived)
    args: list[Any] = [user_id]
    if subreddit:
        where += " AND subreddit = ?"
        args.append(subreddit)
    more, more_args = _kind_status(item_type, status)
    where += more
    args += more_args
    if text:
        where += f" AND {_SEARCH}"
        args.append(text)
    db = get_db()
    total = db.one(f"SELECT count(*) AS n FROM saved_items WHERE {where}", *args)["n"]
    rows = db.all(
        f"SELECT * FROM saved_items WHERE {where} ORDER BY created_utc DESC, id DESC LIMIT ? OFFSET ?",
        *args,
        per_page,
        (page - 1) * per_page,
    )
    return Page([_read(r) for r in rows], page, per_page, total)


def subreddit_counts(user_id: int, archived: bool = False) -> list[dict]:
    """Every subreddit with its item count, biggest first."""
    rows = get_db().all(
        "SELECT subreddit, count(id) AS n FROM saved_items WHERE user_id = ?"
        f"{_live(archived)} GROUP BY subreddit ORDER BY count(id) DESC",
        user_id,
    )
    return [{"name": r["subreddit"], "count": r["n"]} for r in rows]


def category_counts(user_id: int, archived: bool = False) -> list[dict]:
    """Every category with its item count, biggest first."""
    rows = get_db().all(
        "SELECT category, count(id) AS n FROM saved_items WHERE user_id = ? "
        f"AND category IS NOT NULL{_live(archived)} "
        "GROUP BY category ORDER BY count(id) DESC, category",
        user_id,
    )
    return [{"name": r["category"], "count": r["n"]} for r in rows]


def category_items(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    user_id: int,
    name: str,
    item_type: str,
    status: str,
    text: str,
    archived: bool,
    limit: int,
    offset: int,
) -> tuple[int, int, list[Record], list[str]]:
    """Some of a category, newest first: (total ignoring filters, how many the filters let
    through, those from ``offset``, the whole category's subreddits)."""
    where = "user_id = ? AND category = ?" + _live(archived)
    args: list[Any] = [user_id, name]
    subs = get_db().all(
        f"SELECT subreddit, count(*) AS n FROM saved_items WHERE {where} GROUP BY subreddit",
        *args,
    )
    more, more_args = _kind_status(item_type, status)
    where += more
    args += more_args
    if text:
        where += f" AND {_SEARCH}"
        args.append(text)
    found = get_db().one(f"SELECT count(*) AS n FROM saved_items WHERE {where}", *args)
    # The id settles items of the same second, or one could be on two pages and another on none.
    rows = get_db().all(
        f"SELECT * FROM saved_items WHERE {where} ORDER BY created_utc DESC, id LIMIT ? OFFSET ?",
        *args,
        limit,
        offset,
    )
    return (
        sum(r["n"] for r in subs),
        found["n"],
        [_read(r) for r in rows],
        sorted(r["subreddit"] for r in subs),
    )


def search_items(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    user_id: int,
    text: str,
    limit: int = 100,
    archived: bool = False,
    offset: int = 0,
    subreddit: str | None = None,
) -> tuple[int, list[Record]]:
    """Items ``text`` finds: (all matches, first few)."""
    db = get_db()
    where = f"user_id = ? AND {_SEARCH}{_live(archived)}"
    args: list[Any] = [user_id, text]
    if subreddit:
        where += " AND subreddit = ?"
        args.append(subreddit)
    total = db.one(f"SELECT count(*) AS n FROM saved_items WHERE {where}", *args)["n"]
    rows = db.all(
        f"SELECT * FROM saved_items WHERE {where} ORDER BY created_utc DESC, id DESC LIMIT ? OFFSET ?",
        *args,
        limit,
        offset,
    )
    return total, [_read(r) for r in rows]


def user_counts(user_id: int) -> dict:
    """The home figures: items not archived, how many of them unreviewed, and archived."""
    row = get_db().one(
        "SELECT coalesce(sum(coalesce(archived, 0) = 0), 0) AS items,"
        " coalesce(sum(coalesce(archived, 0) = 0 AND coalesce(reviewed, 0) = 0), 0)"
        " AS unreviewed, coalesce(sum(archived = 1), 0) AS archived"
        " FROM saved_items WHERE user_id = ?",
        user_id,
    )
    return dict(row)


def item_counts() -> dict:
    """The gauges on ``/metrics``, across every user."""
    row = get_db().one(
        "SELECT count(*) AS saved_items, coalesce(sum(reviewed = 0), 0) AS unreviewed "
        "FROM saved_items"
    )
    # 0 with no token, or a token taken away would leave the alert on this waiting for ever
    on = runtime.config.get("ARCHIVE_TOKEN")
    waiting = archive.oldest(get_db()) if on else 0.0
    return {**row, "archive_oldest_unsent_timestamp_seconds": waiting}


# The pages saved posts link to


def _is_page(address: str | None) -> bool:
    """Whether a link post's address is a page worth a copy."""
    try:
        parts = urlsplit(unescape(address or ""))
        host = parts.hostname or ""
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not host or _FILE.search(parts.path):
        return False
    return not any(host == site or host.endswith("." + site) for site in _NOT_PAGES)


def queue_pages(user_id: int) -> None:
    """Queue the page of every post still saved that was not queued before."""
    with get_db().tx() as c:
        c.execute(
            "BEGIN IMMEDIATE"
        )  # or an unsave could come between the read and the write
        rows = c.execute(
            "SELECT reddit_id, url FROM saved_items WHERE user_id = ? AND item_type = 'post'"
            " AND is_self IS NOT 1 AND coalesce(archived, 0) = 0"
            " AND reddit_id NOT IN (SELECT key FROM fk_archive)",
            (user_id,),
        ).fetchall()
        for row in rows:
            if _is_page(row["url"]):
                archive.queue(c, row["reddit_id"])


def linked_page(reddit_id: str) -> tuple[str, str] | None:
    """The address and title of the page a queued post links to."""
    row = get_db().one(
        "SELECT url, title FROM saved_items WHERE reddit_id = ? AND item_type = 'post'",
        reddit_id,
    )
    return (unescape(row["url"]), unescape(row["title"] or "")) if row else None


# Copies of threads


def thread_id(item: Any) -> str | None:
    """The id of the thread an item belongs to: a post's own, a comment's from its address."""
    if item.item_type == "post":
        return short_id(item)
    found = _THREAD.search(item.permalink)
    return found.group(1) if found else None


def thread_items(user_id: int, thread: str) -> list[Record]:
    """The saved items in one thread."""
    rows = get_db().all(
        "SELECT * FROM saved_items WHERE user_id = ?"
        " AND (reddit_id IN (?, ?) OR permalink LIKE ?)",
        user_id,
        thread,
        f"t3_{thread}",
        f"%/comments/{thread}%",
    )
    return [i for i in map(_read, rows) if thread_id(i) == thread]


def due_threads(user_id: int) -> list[str]:
    """The threads to copy now: those never asked for (live items first, newest first), then the
    rest in the order they fell due, so one that keeps failing never holds up the others.
    """
    db = get_db()
    now = _stamp(datetime.utcnow())
    asked = db.all("SELECT thread_id, due FROM threads ORDER BY due")
    known = {r["thread_id"] for r in asked}
    items = db.all(
        "SELECT item_type, reddit_id, permalink FROM saved_items WHERE user_id = ?"
        " ORDER BY coalesce(archived, 0), created_utc DESC",
        user_id,
    )
    ids = dict.fromkeys(thread_id(_read(r)) for r in items)
    again = [r["thread_id"] for r in asked if r["due"] and r["due"] <= now]
    return [i for i in ids if i and i not in known] + [i for i in again if i in ids]


def copied_threads() -> set[str]:
    """The threads the vault holds a copy of."""
    rows = get_db().all("SELECT thread_id FROM threads WHERE copied IS NOT NULL")
    return {r["thread_id"] for r in rows}


def get_thread(thread: str) -> Record | None:
    """A thread's row, or None."""
    return _read(get_db().one("SELECT * FROM threads WHERE thread_id = ?", thread))


def put_thread(
    thread: str, data: bytes, comments: int, missing: int, created: datetime
) -> None:
    """Store a copy. A young thread is due again once it has settled, unless this copy is
    that one: made long enough after the one before."""
    now = datetime.utcnow()
    row = get_thread(thread)
    before = row.copied if row else None
    soon = before is None or now - before < SETTLE - timedelta(days=1)
    again = soon and now - created < YOUNG
    get_db().run(
        "INSERT OR REPLACE INTO threads (thread_id, copied, due, comments, missing, data)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        thread,
        _stamp(now),
        _stamp(now + SETTLE) if again else None,
        comments,
        missing,
        data,
    )


def _tomorrow() -> str | None:
    # an hour short of a day, so the next daily sync asks
    return _stamp(datetime.utcnow() + timedelta(hours=23))


def postpone_thread(thread: str) -> None:
    """Leave this thread for tomorrow. Written before each read, so one that fails, or that
    takes the process down with it, does not come first again; a stored copy sets its own.
    """
    get_db().run(
        "INSERT INTO threads (thread_id, due) VALUES (?, ?)"
        " ON CONFLICT (thread_id) DO UPDATE SET due = excluded.due",
        thread,
        _tomorrow(),
    )


def refuse_thread(thread: str) -> None:
    """Reddit would not give this thread: after REFUSALS stop asking. A copy held stays."""
    get_db().run(
        "UPDATE threads SET refused = refused + 1,"
        " due = CASE WHEN refused + 1 < ? THEN due END WHERE thread_id = ?",
        REFUSALS,
        thread,
    )


# Pictures and videos


def unlisted_threads() -> list[str]:
    """The copied threads whose pictures and videos are not in ``media`` yet."""
    rows = get_db().all(
        "SELECT thread_id FROM threads WHERE copied IS NOT NULL AND NOT listed"
    )
    return [r["thread_id"] for r in rows]


def list_media(thread: str, found: dict[str, list[str]]) -> None:
    """Put a copied thread's pictures and videos in line. One not held is asked for afresh: a
    newer copy may know better addresses, and Reddit may only have been refusing for a while.
    """
    now = _stamp(datetime.utcnow())
    with get_db().tx() as c:
        c.executemany(
            "INSERT INTO media (media_id, addresses, due) VALUES (?, ?, ?)"
            " ON CONFLICT (media_id) DO UPDATE SET addresses = excluded.addresses,"
            " due = excluded.due, refused = 0 WHERE file IS NULL",
            [(i, "\n".join(urls), now) for i, urls in found.items()],
        )
        c.execute("UPDATE threads SET listed = 1 WHERE thread_id = ?", (thread,))


def due_media() -> list[str]:
    """The pictures and videos to fetch now, in the order they fell due; those once refused go
    last, so a gallery that is gone never holds up a new picture."""
    rows = get_db().all(
        "SELECT media_id FROM media WHERE due <= ? ORDER BY refused, due, rowid",
        _stamp(datetime.utcnow()),
    )
    return [r["media_id"] for r in rows]


def waiting_media() -> int:
    """How many are still asked for."""
    row = get_db().one("SELECT count(*) AS n FROM media WHERE due IS NOT NULL")
    return int(row["n"]) if row else 0


def media_wanted(media_id: str) -> tuple[list[str], bool]:
    """Where to ask for one, best first, and whether a refusal now would be the last."""
    row = get_db().one("SELECT * FROM media WHERE media_id = ?", media_id)
    if row is None:
        return [], True
    return row["addresses"].split("\n"), row["refused"] + 1 >= REFUSALS


def media_files(ids: list[str]) -> dict[str, str]:
    """The file of each of these that is held."""
    marks = ", ".join("?" * len(ids))
    rows = get_db().all(
        f"SELECT media_id, file FROM media WHERE file IS NOT NULL AND media_id IN ({marks})",
        *ids,
    )
    return {r["media_id"]: r["file"] for r in rows}


def put_media(media_id: str, file: str) -> None:
    """One is held now."""
    get_db().run(
        "UPDATE media SET file = ?, due = NULL WHERE media_id = ?", file, media_id
    )


def postpone_media(media_id: str) -> None:
    """Leave this one for tomorrow, written before each fetch as ``postpone_thread`` is."""
    get_db().run("UPDATE media SET due = ? WHERE media_id = ?", _tomorrow(), media_id)


def refuse_media(media_id: str) -> None:
    """Reddit would not give this one: after REFUSALS stop asking."""
    get_db().run(
        "UPDATE media SET refused = refused + 1,"
        " due = CASE WHEN refused + 1 < ? THEN due END WHERE media_id = ?",
        REFUSALS,
        media_id,
    )


def mend_text(item: Record, whole: str) -> None:
    """Replace a saved text that was cut at CUT with the whole of it."""
    column = "selftext" if item.item_type == "post" else "body"
    held = getattr(item, column) or ""
    if len(held) == CUT and len(whole) > CUT and whole.startswith(held):
        get_db().run(
            f"UPDATE saved_items SET {column} = ? WHERE id = ?", whole, item.id
        )
