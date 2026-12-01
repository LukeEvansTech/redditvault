"""Storage: the app's SQLite file, read and written through ``fieldkit.db``.

The tables are the ones SQLAlchemy created, spelled out as ``CREATE TABLE IF NOT EXISTS`` so a
file made by an older image opens untouched, and an older image opens a file made by this one.
Values keep SQLAlchemy's on-disk forms: a DateTime is naive UTC text with microseconds
(``2026-01-02 03:04:05.000123``), a Boolean is 0 or 1, and column defaults are applied here
because the old schema had none in the file.
"""

import math
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator
from urllib.parse import parse_qs

from fieldkit import runs
from fieldkit.db import DB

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
"""

_STAMP = "%Y-%m-%d %H:%M:%S.%f"
_DATETIMES = {
    "token_expires_at",
    "last_sync_at",
    "created_at",
    "updated_at",
    "last_used_at",
    "created_utc",
    "synced_at",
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
_SEARCH = (
    "(lower(title) LIKE lower(?) OR lower(body) LIKE lower(?) "
    "OR lower(selftext) LIKE lower(?) OR lower(subreddit) LIKE lower(?))"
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
    """One page of results, shaped like the pagination object the templates were written for."""

    # pylint: disable=missing-function-docstring  # the properties are named for what they say

    def __init__(self, items: list[Record], page: int, per_page: int, total: int):
        self.items = items
        self.page = page
        self.per_page = per_page
        self.total = total

    @property
    def pages(self) -> int:
        return math.ceil(self.total / self.per_page) if self.per_page else 0

    @property
    def has_prev(self) -> bool:
        return self.page > 1

    @property
    def prev_num(self) -> int | None:
        return self.page - 1 if self.has_prev else None

    @property
    def has_next(self) -> bool:
        return self.page < self.pages

    @property
    def next_num(self) -> int | None:
        return self.page + 1 if self.has_next else None

    def iter_pages(
        self,
        *,
        left_edge: int = 2,
        left_current: int = 2,
        right_current: int = 4,
        right_edge: int = 2,
    ) -> Iterator[int | None]:
        """Page numbers for a pager, with None for each gap."""
        pages_end = self.pages + 1
        if pages_end == 1:
            return
        left_end = min(1 + left_edge, pages_end)
        yield from range(1, left_end)
        if left_end == pages_end:
            return
        mid_start = max(left_end, self.page - left_current)
        mid_end = min(self.page + right_current + 1, pages_end)
        if mid_start - left_end > 0:
            yield None
        yield from range(mid_start, mid_end)
        if mid_end == pages_end:
            return
        right_start = max(mid_end, pages_end - right_edge)
        if right_start - mid_end > 0:
            yield None
        yield from range(right_start, pages_end)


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
    return DB(db_path(uri, instance_path), SCHEMA + runs.SCHEMA)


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


def get_item(user_id: int, reddit_id: str) -> Record | None:
    """One saved item by its Reddit id, or None."""
    return _read(
        get_db().one(
            "SELECT * FROM saved_items WHERE user_id = ? AND reddit_id = ?",
            user_id,
            reddit_id,
        )
    )


def find_item_by_permalink(user_id: int, fragment: str) -> Record | None:
    """The first of a user's items whose permalink contains ``fragment``, or None."""
    return _read(
        get_db().one(
            "SELECT * FROM saved_items WHERE user_id = ? AND permalink LIKE ?",
            user_id,
            f"%{fragment}%",
        )
    )


def insert_item(**fields: Any) -> None:
    """Store a new saved item. ``user_id``, ``reddit_id``, ``reddit_fullname``, ``item_type``,
    ``subreddit``, ``permalink`` and ``created_utc`` are required."""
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
    marks = ", ".join("?" * len(names))
    get_db().run(
        f"INSERT INTO saved_items ({', '.join(names)}) VALUES ({marks})", *values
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


def set_state(user_id: int, reddit_id: str, state: dict) -> Record | None:
    """Apply the ``reviewed``, ``notes`` and ``archived`` keys present in ``state``.
    Returns the item as stored afterwards, or None when there is no such item."""
    item = get_item(user_id, reddit_id)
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
    return get_item(user_id, reddit_id)


def _live(archived: bool) -> str:
    """The clause that hides archived rows, unless the page was asked to show them."""
    return "" if archived else " AND coalesce(archived, 0) = 0"


def items_page(
    user_id: int,
    subreddit: str | None,
    page: int,
    per_page: int,
    archived: bool = False,
) -> Page:
    """Newest first. A page below 1 is page 1, and one past the end is empty."""
    page = max(page, 1)
    where = "user_id = ?" + _live(archived)
    args: list[Any] = [user_id]
    if subreddit:
        where += " AND subreddit = ?"
        args.append(subreddit)
    db = get_db()
    total = db.one(f"SELECT count(*) AS n FROM saved_items WHERE {where}", *args)["n"]
    rows = db.all(
        f"SELECT * FROM saved_items WHERE {where} ORDER BY created_utc DESC LIMIT ? OFFSET ?",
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
    archived: bool = False,
) -> tuple[int, list[Record], list[str]]:
    """Everything in a category: (total ignoring filters, filtered items, its subreddits)."""
    db = get_db()
    base, args = "user_id = ? AND category = ?" + _live(archived), [user_id, name]
    where, found = base, list(args)
    if item_type != "all":
        where += " AND item_type = ?"
        found.append(item_type)
    if status == "reviewed":
        where += " AND reviewed = 1"
    elif status == "unreviewed":
        where += " AND reviewed = 0"
    if text:
        where += f" AND {_SEARCH}"
        found += [f"%{text}%"] * 4
    total = db.one(f"SELECT count(*) AS n FROM saved_items WHERE {base}", *args)["n"]
    rows = db.all(
        f"SELECT * FROM saved_items WHERE {where} ORDER BY created_utc DESC", *found
    )
    subs = db.all(f"SELECT DISTINCT subreddit FROM saved_items WHERE {base}", *args)
    return total, [_read(r) for r in rows], sorted(r["subreddit"] for r in subs)


def search_items(
    user_id: int, text: str, limit: int = 100, archived: bool = False
) -> tuple[int, list[Record]]:
    """Items matching ``text`` in title, body, selftext or subreddit: (all matches, first few)."""
    db = get_db()
    where = f"user_id = ? AND {_SEARCH}{_live(archived)}"
    args = [user_id] + [f"%{text}%"] * 4
    total = db.one(f"SELECT count(*) AS n FROM saved_items WHERE {where}", *args)["n"]
    rows = db.all(
        f"SELECT * FROM saved_items WHERE {where} ORDER BY created_utc DESC LIMIT ?",
        *args,
        limit,
    )
    return total, [_read(r) for r in rows]


def user_stats(user_id: int) -> dict:
    """The counts behind ``/api/stats``."""
    db = get_db()
    counts = db.one(
        "SELECT count(*) AS total, coalesce(sum(reviewed = 1), 0) AS reviewed "
        "FROM saved_items WHERE user_id = ?",
        user_id,
    )
    by_type = db.all(
        "SELECT item_type, count(id) AS n FROM saved_items WHERE user_id = ? GROUP BY item_type",
        user_id,
    )
    categories = db.one(
        "SELECT count(*) AS n FROM (SELECT DISTINCT category FROM saved_items WHERE user_id = ?)",
        user_id,
    )["n"]
    return {
        "total": counts["total"],
        "reviewed": counts["reviewed"],
        "by_type": {r["item_type"]: r["n"] for r in by_type},
        "categories": categories,
    }


def item_counts() -> dict:
    """The gauges on ``/metrics``, across every user."""
    row = get_db().one(
        "SELECT count(*) AS saved_items, coalesce(sum(reviewed = 0), 0) AS unreviewed "
        "FROM saved_items"
    )
    return dict(row)


# API keys


def create_api_key(user_id: int, key_hash: str, name: str) -> Record:
    """Store the hash of a new key."""
    db = get_db()
    key_id = db.run(
        "INSERT INTO api_keys (user_id, key_hash, name, created_at, is_active) "
        "VALUES (?, ?, ?, ?, 1)",
        user_id,
        key_hash,
        name,
        _stamp(datetime.utcnow()),
    )
    return _read(db.one("SELECT * FROM api_keys WHERE id = ?", key_id))


def list_api_keys(user_id: int) -> list[Record]:
    """A user's keys, newest first."""
    rows = get_db().all(
        "SELECT * FROM api_keys WHERE user_id = ? ORDER BY created_at DESC", user_id
    )
    return [_read(r) for r in rows]


def user_for_key(key_hash: str) -> User | None:
    """The owner of an active key, marking the key used; None for an unknown or revoked one."""
    db = get_db()
    key = db.one(
        "SELECT * FROM api_keys WHERE key_hash = ? AND is_active = 1", key_hash
    )
    if key is None:
        return None
    db.run(
        "UPDATE api_keys SET last_used_at = ? WHERE id = ?",
        _stamp(datetime.utcnow()),
        key["id"],
    )
    return get_user(key["user_id"])


def revoke_api_key(user_id: int, key_id: int) -> bool:
    """Deactivate a key; False when the user has no such key."""
    db = get_db()
    if (
        db.one("SELECT id FROM api_keys WHERE id = ? AND user_id = ?", key_id, user_id)
        is None
    ):
        return False
    db.run("UPDATE api_keys SET is_active = 0 WHERE id = ?", key_id)
    return True
