"""Tests for storage: the behaviour the old SQLAlchemy models tests covered, on fieldkit.db."""

import sqlite3
from datetime import datetime, timedelta

import pytest
from webapp import store


def test_user_creation(app):
    user, is_new = store.upsert_user("u1", "alice", None, None, None)
    assert is_new is True
    assert user.id is not None
    assert user.username == "alice"
    assert user.sync_in_progress is False


def test_user_signs_in_again(app, user):
    again, is_new = store.upsert_user("test123", "other", "new-token", None, None)
    assert is_new is False
    assert again.id == user.id
    assert again.access_token == "new-token"
    assert (
        again.refresh_token == "fake-refresh-token"
    )  # Reddit sent none, so the old one stays
    assert again.username == "testuser"


def test_user_is_token_expired_no_expiry(user):
    user.token_expires_at = None
    assert user.is_token_expired() is True


def test_user_is_token_expired_future(user):
    user.token_expires_at = datetime.utcnow() + timedelta(hours=1)
    assert user.is_token_expired() is False


def test_user_is_token_expired_past(user):
    user.token_expires_at = datetime.utcnow() - timedelta(minutes=1)
    assert user.is_token_expired() is True


def test_user_is_token_expired_within_buffer(user):
    user.token_expires_at = datetime.utcnow() + timedelta(minutes=3)
    assert user.is_token_expired() is True


def test_saved_item_creation(saved_item):
    assert saved_item.id is not None
    assert saved_item.item_type == "post"
    assert saved_item.subreddit == "homelab"
    assert saved_item.reviewed is False


def test_saved_item_unique_constraint(app, user):
    fields = {
        "user_id": user.id,
        "reddit_id": "dup1",
        "reddit_fullname": "t3_dup1",
        "item_type": "post",
        "subreddit": "test",
        "author": "a",
        "permalink": "https://reddit.com/test",
        "score": 1,
        "created_utc": datetime.utcnow(),
    }
    store.insert_item(**fields)
    with pytest.raises(sqlite3.IntegrityError):
        store.insert_item(**fields)


def test_api_key_creation(app, user):
    key = store.create_api_key(user.id, "abc123hash", "my-key")
    assert key.is_active is True
    assert key.last_used_at is None
