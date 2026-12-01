"""The database file must not change: the old image opens what this one writes, and this one
opens what the old image wrote. The old code is tests/legacy_models.py (plain SQLAlchemy).
"""

# pylint: disable=redefined-outer-name,protected-access  # pytest fixtures; the helper reads store's tables

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from tests import legacy_models as old
from webapp import store
from webapp.app import create_app

TABLES = ("users", "api_keys", "saved_items")
FIXED = datetime(2026, 3, 4, 5, 6, 7, 123456)


class _Clock(datetime):
    current = FIXED

    @classmethod
    def utcnow(cls):
        return cls.current


def _shape(path: Path) -> dict:
    """Everything about the three tables that a reader of the file could tell apart."""
    c = sqlite3.connect(path)
    shape: dict[str, Any] = {}
    for table in TABLES:
        indexes = {}
        for _, name, unique, origin, partial in c.execute(
            f"PRAGMA index_list({table})"
        ):
            indexes[name] = (
                unique,
                origin,
                partial,
                c.execute(f"PRAGMA index_info({name})").fetchall(),
            )
        sql = c.execute(
            "SELECT sql FROM sqlite_master WHERE name = ?", (table,)
        ).fetchone()[0]
        shape[table] = {
            "columns": c.execute(f"PRAGMA table_info({table})").fetchall(),
            "foreign_keys": c.execute(f"PRAGMA foreign_key_list({table})").fetchall(),
            "indexes": indexes,
            "sql": " ".join(sql.replace("IF NOT EXISTS ", "").split()),
        }
    named = c.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL"
        " AND tbl_name IN ('users', 'api_keys', 'saved_items')"
    ).fetchall()
    shape["index_sql"] = sorted(
        (n, " ".join(s.replace("IF NOT EXISTS ", "").split())) for n, s in named
    )
    c.close()
    return shape


def _old_file(path: Path) -> Path:
    engine = create_engine(f"sqlite:///{path}")
    old.Base.metadata.create_all(engine)
    engine.dispose()
    return path


def _new_file(path: Path) -> Path:
    store.open_db(f"sqlite:///{path}", str(path.parent))
    return path


def test_schema_text_is_what_sqlalchemy_creates(tmp_path):
    assert _shape(_new_file(tmp_path / "new.db")) == _shape(
        _old_file(tmp_path / "old.db")
    )


def test_schema_comparison_can_fail(tmp_path):
    """Control: a table that differs by one nullability, one default or one index is caught."""
    left = _old_file(tmp_path / "left.db")
    for breakage in (
        "ALTER TABLE saved_items ADD COLUMN extra TEXT",
        "DROP INDEX ix_saved_items_subreddit",
    ):
        right = _old_file(tmp_path / "right.db")
        c = sqlite3.connect(right)
        c.execute(breakage)
        c.close()
        assert _shape(left) != _shape(right)
        right.unlink()
    right = _old_file(tmp_path / "right.db")
    c = sqlite3.connect(right)
    c.executescript(
        "DROP TABLE api_keys;"
        "CREATE TABLE api_keys (id INTEGER NOT NULL, user_id INTEGER NOT NULL, "
        "key_hash VARCHAR(64) NOT NULL, name VARCHAR(100), created_at DATETIME, "
        "last_used_at DATETIME, is_active BOOLEAN, PRIMARY KEY (id), "
        "FOREIGN KEY(user_id) REFERENCES users (id));"
    )
    c.close()
    assert _shape(left) != _shape(right)


def test_opening_leaves_an_old_file_alone(tmp_path):
    path = _old_file(tmp_path / "vault.db")
    before = _shape(path)
    store.open_db(f"sqlite:///{path}", str(tmp_path))
    store.open_db(f"sqlite:///{path}", str(tmp_path))
    assert _shape(path) == before


def _row_dump(path: Path) -> dict:
    """Every stored value and its SQLite storage class, per table."""
    c = sqlite3.connect(path)
    dump = {}
    for table in TABLES:
        cols = [r[1] for r in c.execute(f"PRAGMA table_info({table})")]
        sel = ", ".join(f"{n}, typeof({n})" for n in cols)
        dump[table] = c.execute(f"SELECT {sel} FROM {table} ORDER BY id").fetchall()
    c.close()
    return dump


ITEM = {
    "reddit_id": "abc123",
    "reddit_fullname": "t3_abc123",
    "item_type": "post",
    "subreddit": "homelab",
    "author": "someone",
    "permalink": "https://reddit.com/r/homelab/abc123",
    "score": 42,
    "created_utc": datetime(2025, 5, 6, 7, 8, 9, 123),
    "title": "Café ☃",
    "url": "https://example.com",
    "selftext": "",
    "is_self": True,
    "num_comments": 7,
    "category": "Self-Hosting & Homelab",
    "synced_at": FIXED,
}


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {
            "created_utc": datetime(2025, 5, 6, 7, 8, 9)
        },  # whole second: still six digits of fraction
        {"is_self": False},
        {
            "is_self": None,
            "author": None,
            "title": None,
            "url": None,
            "num_comments": None,
        },
        {"score": -3},
        {"selftext": "line one\nline two \U0001f600", "body": "x", "post_title": "y"},
    ],
)
def test_item_rows_are_identical_to_the_old_code(tmp_path, monkeypatch, changes):
    fields = {**ITEM, **changes}
    old_path = _old_file(tmp_path / "old.db")
    with Session(create_engine(f"sqlite:///{old_path}")) as s:
        s.add(
            old.User(
                reddit_id="u",
                username="n",
                sync_in_progress=False,
                created_at=FIXED,
                updated_at=FIXED,
            )
        )
        s.add(
            old.SavedItem(user_id=1, **fields)
        )  # reviewed, archived: the old defaults
        s.commit()

    monkeypatch.setattr(store, "datetime", _Clock)
    new_path = tmp_path / "new.db"
    app = create_app(
        type("C", (), {"DATABASE_URI": f"sqlite:///{new_path}", "SECRET_KEY": "x"})
    )
    with app.app_context():
        store.upsert_user("u", "n", None, None, None)
        store.insert_item(user_id=1, **fields)
    assert _row_dump(new_path) == _row_dump(old_path)


def test_user_rows_are_identical_to_the_old_code(tmp_path, monkeypatch):
    expires = datetime(2026, 1, 2, 3, 4, 5)
    earlier = FIXED - timedelta(hours=1)
    old_path = _old_file(tmp_path / "old.db")
    with Session(create_engine(f"sqlite:///{old_path}")) as s:
        s.add(
            old.User(
                reddit_id="u",
                username="n",
                access_token="a",
                refresh_token="r",
                token_expires_at=expires,
                created_at=earlier,
                updated_at=earlier,
            )
        )
        s.commit()
        user = s.get(old.User, 1)
        user.last_sync_at = FIXED
        user.sync_in_progress = True
        user.updated_at = FIXED  # every update moves updated_at
        s.commit()

    monkeypatch.setattr(store, "datetime", _Clock)
    _Clock.current = earlier
    new_path = tmp_path / "new.db"
    app = create_app(
        type("C", (), {"DATABASE_URI": f"sqlite:///{new_path}", "SECRET_KEY": "x"})
    )
    with app.app_context():
        store.upsert_user("u", "n", "a", "r", expires)
        _Clock.current = FIXED
        store.update_user(1, last_sync_at=FIXED, sync_in_progress=True)
    assert _row_dump(new_path) == _row_dump(old_path)


def test_api_key_rows_and_state_updates_are_identical_to_the_old_code(
    tmp_path, monkeypatch
):
    old_path = _old_file(tmp_path / "old.db")
    with Session(create_engine(f"sqlite:///{old_path}")) as s:
        s.add(old.User(reddit_id="u", username="n", created_at=FIXED, updated_at=FIXED))
        s.add(old.ApiKey(user_id=1, key_hash="h", name="k", created_at=FIXED))
        s.add(old.SavedItem(user_id=1, **ITEM))
        s.commit()
        key = s.get(old.ApiKey, 1)
        key.last_used_at = FIXED
        key.is_active = False
        item = s.get(old.SavedItem, 1)
        item.reviewed = True
        item.notes = "[bucket] summary — ACTION"
        item.archived = False
        s.commit()

    monkeypatch.setattr(store, "datetime", _Clock)
    new_path = tmp_path / "new.db"
    app = create_app(
        type("C", (), {"DATABASE_URI": f"sqlite:///{new_path}", "SECRET_KEY": "x"})
    )
    with app.app_context():
        store.upsert_user("u", "n", None, None, None)
        key = store.create_api_key(1, "h", "k")
        store.insert_item(user_id=1, **ITEM)
        assert store.user_for_key("h").id == 1
        assert store.revoke_api_key(1, key.id)
        store.set_state(
            1,
            "abc123",
            {"reviewed": True, "notes": "[bucket] summary — ACTION", "archived": False},
        )
    assert _row_dump(new_path) == _row_dump(old_path)


def test_set_state_refuses_what_sqlalchemy_refused(app, saved_item, user):
    """The old Boolean column raised on a string; the new code does too, and stores nothing."""
    with pytest.raises(TypeError):
        store.set_state(user.id, saved_item.reddit_id, {"reviewed": "yes"})
    assert store.get_item(user.id, saved_item.reddit_id).reviewed is False


def test_file_from_the_old_code_works_through_the_new(tmp_path):
    """Read and write a file the old code filled, then check the old code still reads it."""
    path = _old_file(tmp_path / "reddit_saved.db")
    engine = create_engine(f"sqlite:///{path}")
    with Session(engine) as s:
        s.add(
            old.User(
                reddit_id="u1",
                username="luke",
                access_token="a",
                refresh_token="r",
                token_expires_at=datetime.utcnow() + timedelta(hours=1),
            )
        )
        s.commit()
        for i, sub in enumerate(("homelab", "homelab", "python")):
            s.add(
                old.SavedItem(
                    user_id=1,
                    reddit_id=f"i{i}",
                    reddit_fullname=f"t3_i{i}",
                    item_type="post",
                    subreddit=sub,
                    permalink="p",
                    created_utc=datetime(2025, 1, 1 + i, 1, 2, 3, 4 + i),
                    title=f"Post {i}",
                    category="Tech",
                )
            )
        s.add(old.ApiKey(user_id=1, key_hash="hash", name="cron"))
        s.commit()

    app = create_app(
        type(
            "C",
            (),
            {"DATABASE_URI": f"sqlite:///{path}", "SECRET_KEY": "x", "TESTING": True},
        )
    )
    client = app.test_client()
    with app.app_context():
        user = store.get_user(1)
        assert (user.username, user.sync_in_progress, user.is_token_expired()) == (
            "luke",
            False,
            False,
        )
        assert [i.reddit_id for i in store.items_page(1, None, 1, 20).items] == [
            "i2",
            "i1",
            "i0",
        ]
        assert store.subreddit_counts(1)[0] == {"name": "homelab", "count": 2}
        assert store.get_item(1, "i0").created_utc == datetime(2025, 1, 1, 1, 2, 3, 4)
        assert store.user_for_key("hash").id == 1
    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
    assert client.get("/").status_code == 200
    assert client.get("/api/stats").get_json()["total"] == 3
    resp = client.post("/api/item/i1/state", json={"reviewed": True, "notes": "n"})
    assert resp.get_json()["state"] == {
        "reviewed": True,
        "archived": False,
        "notes": "n",
    }
    with app.app_context():
        store.update_user(1, last_sync_at=datetime(2026, 1, 1))

    with Session(engine) as s:  # the old code, after the new code wrote
        assert s.get(old.SavedItem, 2).reviewed is True
        assert s.get(old.SavedItem, 2).notes == "n"
        assert s.get(old.SavedItem, 1).reviewed is False
        assert s.get(old.User, 1).last_sync_at == datetime(2026, 1, 1)
        assert s.get(old.ApiKey, 1).last_used_at is not None
