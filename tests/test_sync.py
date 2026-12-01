"""Tests for sync service."""

# pylint: disable=protected-access,redefined-outer-name  # tests call internals; pytest fixtures

from unittest.mock import MagicMock, patch

from fieldkit import runs
from webapp import store
from webapp.sync import (
    RedditAPIError,
    RedditSyncService,
    sync_running,
    sync_user_items,
    unsave_user_item,
)


def test_reddit_api_error():
    err = RedditAPIError("Token expired")
    assert str(err) == "Token expired"


def test_sync_service_init(app, user):
    config = {"REDDIT_USER_AGENT": "TestAgent/1.0"}
    service = RedditSyncService(user, config)
    assert service.user == user
    assert "Bearer" in service.headers["Authorization"]


def test_check_rate_limit(app, user):
    service = RedditSyncService(user, {})
    response = MagicMock()
    response.headers = {"x-ratelimit-remaining": "50", "x-ratelimit-reset": "10"}
    service._check_rate_limit(response)
    assert service.rate_limit_remaining == 50


def test_sync_user_items_user_not_found(app):
    result = sync_user_items(999)
    assert result["error"] == "User not found"


def test_sync_user_items_stale_flag_does_not_block(app, user):
    store.update_user(user.id, sync_in_progress=True)
    empty = {"data": {"children": [], "after": None}}
    with _fake_reddit(app, [empty]):
        assert sync_user_items(user.id)["status"] == "success"
    assert store.get_user(user.id).sync_in_progress is False


def test_triage_scripts_call_shape(app, user):
    """The triage scripts run ``create_app()`` then ``sync_user_items(1, False)`` by kubectl exec."""
    empty = {"data": {"children": [], "after": None}}
    with _fake_reddit(app, [empty]):
        assert sync_user_items(user.id, False)["status"] == "success"


def test_sync_start_failure_clears_flag(app, user):
    with patch("webapp.sync.runs.start", side_effect=RuntimeError("disk full")):
        assert sync_user_items(user.id)["error"] == "disk full"
    assert store.get_user(user.id).sync_in_progress is False


def test_sync_running_follows_the_lock(app):
    assert sync_running() is False
    with runs.only(_ledger(app)):
        assert sync_running() is True


def _ledger(app):
    return app.extensions["vault_db"]


def _fake_reddit(app, pages):
    """Stand in for Reddit: each call to the API returns the next page."""
    return patch.object(RedditSyncService, "_make_request", side_effect=pages)


def _post(i):
    return {
        "kind": "t3",
        "data": {
            "id": f"p{i}",
            "name": f"t3_p{i}",
            "subreddit": "homelab",
            "author": "a",
            "permalink": f"/r/homelab/p{i}",
            "score": 1,
            "created_utc": 1700000000,
            "title": "t",
        },
    }


def test_sync_lock_held_elsewhere(app, user):
    with runs.only(_ledger(app)) as mine:
        assert mine
        result = sync_user_items(user.id)
    assert result["error"] == "Sync already in progress"
    assert _ledger(app).all("SELECT * FROM runs") == []


def test_sync_records_run(app, user):
    page = {"data": {"children": [_post(1), _post(2)], "after": None}}
    with _fake_reddit(app, [page]):
        assert sync_user_items(user.id)["new_items"] == 2
    ledger = _ledger(app)
    run = ledger.one("SELECT * FROM runs")
    assert (run["status"], run["listings"]) == ("success", 2)
    assert ledger.one("SELECT * FROM run_sources")["name"] == "reddit"
    assert runs.last_success(ledger) > 0


def test_sync_failure_recorded(app, user):
    with _fake_reddit(app, [RedditAPIError("Token expired")]):
        assert sync_user_items(user.id)["error"] == "Token expired"
    ledger = _ledger(app)
    run = ledger.one("SELECT * FROM runs")
    assert (run["status"], run["listings"]) == ("failed", 0)
    assert ledger.one("SELECT * FROM run_sources")["error"] == "Token expired"
    assert runs.last_success(ledger) == 0


def test_sync_reading_nothing_is_not_a_success(app, user):
    empty = {"data": {"children": [], "after": None}}
    with _fake_reddit(app, [empty]):
        assert sync_user_items(user.id)["status"] == "success"
    ledger = _ledger(app)
    assert ledger.one("SELECT status, listings FROM runs")["listings"] == 0
    assert runs.last_success(ledger) == 0


def test_unsave_user_item_user_not_found(app):
    result = unsave_user_item(999, "abc")
    assert result["error"] == "User not found"


def test_unsave_user_item_item_not_found(app, user):
    result = unsave_user_item(user.id, "nonexistent")
    assert result["error"] == "Item not found"
