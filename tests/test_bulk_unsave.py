"""bulk_unsave.py runs against the store; Reddit is stubbed, the database is a real file."""

import importlib.util
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from webapp import store
from webapp.app import create_app
from webapp.config import Config
from webapp.sync import RedditSyncService

SCRIPT = Path(__file__).resolve().parent.parent / "bulk_unsave.py"


def _load():
    spec = importlib.util.spec_from_file_location("bulk_unsave", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _item(user_id, n):
    store.insert_item(
        user_id=user_id,
        reddit_id=f"id{n}",
        reddit_fullname=f"t3_id{n}",
        item_type="post",
        subreddit="homelab",
        permalink=f"https://reddit.com/r/homelab/comments/id{n}/title",
        created_utc=datetime(2025, 1, 1),
        title=f"Post {n}",
    )


def test_script_unsaves_and_removes_rows(tmp_path, monkeypatch, capsys):
    db_file = tmp_path / "vault.db"
    monkeypatch.setattr(Config, "DATABASE_URI", f"sqlite:///{db_file}")
    monkeypatch.setattr(Config, "SECRET_KEY", "x")
    with create_app().app_context():
        user, _ = store.upsert_user("r1", "luke", "tok", "ref", datetime(2099, 1, 1))
        for n in (1, 2, 3):
            _item(user.id, n)
    urls = tmp_path / "urls.md"
    urls.write_text(
        "```\nhttps://reddit.com/r/homelab/comments/id1/title\n"
        "https://reddit.com/r/homelab/comments/id3/title\n"
        "https://reddit.com/r/homelab/comments/missing/title\n```\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "sys.argv", ["bulk_unsave.py", "--file", str(urls), "--user", "luke"]
    )
    unsaved = []
    with (
        patch.object(
            RedditSyncService, "unsave_item", lambda _s, name: unsaved.append(name)
        ),
        patch("time.sleep"),
    ):
        _load().main()

    assert unsaved == ["t3_id1", "t3_id3"]
    with create_app().app_context():
        assert store.get_item(user.id, "id1") is None
        assert store.get_item(user.id, "id3") is None
        assert store.get_item(user.id, "id2") is not None
    out = capsys.readouterr().out
    assert "NOT FOUND in DB" in out and "Successfully unsaved: 2" in out


def test_script_keeps_a_row_when_reddit_refuses(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "DATABASE_URI", f"sqlite:///{tmp_path / 'vault.db'}")
    monkeypatch.setattr(Config, "SECRET_KEY", "x")
    with create_app().app_context():
        user, _ = store.upsert_user("r1", "luke", "tok", "ref", datetime(2099, 1, 1))
        _item(user.id, 1)
    urls = tmp_path / "urls.md"
    urls.write_text("```\nhttps://reddit.com/r/homelab/comments/id1/title\n```\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["bulk_unsave.py", "--file", str(urls)])

    def refuse(_s, _name):
        raise RuntimeError("403")

    with patch.object(RedditSyncService, "unsave_item", refuse), patch("time.sleep"):
        _load().main()
    with create_app().app_context():
        assert store.get_item(user.id, "id1") is not None


def test_script_needs_a_user(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "DATABASE_URI", f"sqlite:///{tmp_path / 'vault.db'}")
    monkeypatch.setattr(Config, "SECRET_KEY", "x")
    urls = tmp_path / "urls.md"
    urls.write_text("```\nhttps://reddit.com/r/x/y\n```\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["bulk_unsave.py", "--file", str(urls)])
    with pytest.raises(SystemExit) as stop:
        _load().main()
    assert stop.value.code == 1
