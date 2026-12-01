"""Shared test fixtures."""

# pylint: disable=redefined-outer-name,unused-argument,missing-function-docstring  # fixtures are injected by name; some only need the app up

from datetime import UTC, datetime, timedelta

import pytest
from webapp import store
from webapp.api_auth import generate_api_key
from webapp.app import create_app

from .fake_reddit import FakeReddit


class TestConfig:  # pylint: disable=too-few-public-methods
    """The app's settings for tests."""

    TESTING = True
    SECRET_KEY = "test-secret-key"
    REDDIT_CLIENT_ID = "test-client-id"
    REDDIT_CLIENT_SECRET = "test-client-secret"
    REDDIT_REDIRECT_URI = "http://localhost:5000/auth/callback"
    REDDIT_USER_AGENT = "TestAgent/1.0"
    REDDIT_SCOPES = ("identity", "history", "read", "save")
    REDIS_URL = "redis://localhost:6379/0"
    WTF_CSRF_ENABLED = False


@pytest.fixture
def config(tmp_path):
    """TestConfig with its own database file: the storage is a real SQLite file."""
    return type(
        "Config", (TestConfig,), {"DATABASE_URI": f"sqlite:///{tmp_path}/vault.db"}
    )


@pytest.fixture
def app(config):
    app = create_app(config)
    with app.app_context():
        yield app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def user(app):
    u, _ = store.upsert_user(
        "test123",
        "testuser",
        "fake-access-token",
        "fake-refresh-token",
        datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1),
    )
    return u


@pytest.fixture
def saved_item(app, user):
    store.insert_item(
        user_id=user.id,
        reddit_id="abc123",
        reddit_fullname="t3_abc123",
        item_type="post",
        subreddit="homelab",
        author="testauthor",
        permalink="https://reddit.com/r/homelab/comments/abc123",
        score=42,
        created_utc=datetime.now(UTC).replace(tzinfo=None),
        title="Test Post Title",
        category="Self-Hosting & Homelab",
    )
    return store.get_item(user.id, "abc123")


@pytest.fixture
def api_key(app, user):
    raw_key, key_hash = generate_api_key()
    key = store.create_api_key(user.id, key_hash, "test-key")
    return raw_key, key


@pytest.fixture
def auth_client(client, user):
    """Client with authenticated session."""
    with client.session_transaction() as sess:
        sess["_user_id"] = str(user.id)
    return client


@pytest.fixture
def reddit_server(app):
    """A fake Reddit, with the app pointed at it and its waits recorded instead of slept."""
    server = FakeReddit()
    server.waits = []
    server.now = [0.0]  # a fake clock: waiting moves it, nothing really sleeps

    def sleep(seconds):
        server.waits.append(seconds)
        server.now[0] += seconds

    app.config.update(
        REDDIT_AUTH_BASE=server.url,
        REDDIT_API_BASE=server.url,
        REDDIT_SLEEP=sleep,
        REDDIT_CLOCK=lambda: server.now[0],
    )
    yield server
    server.close()
