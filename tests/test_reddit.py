"""The Reddit client against a fake Reddit server: what Reddit receives, and what the app does
with each answer."""

# pylint: disable=redefined-outer-name,unused-argument,missing-function-docstring,too-many-arguments,too-many-positional-arguments  # fixtures are injected by name; tests are one-liners

import base64
import logging
import socket
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fieldkit import runs
from webapp import __main__ as cli
from webapp import reddit, store
from webapp.auth import refresh_access_token
from webapp.config import Config
from webapp.sync import RedditSyncService, sync_user_items, unsave_user_item

from .test_sync import _post

pytestmark = pytest.mark.usefixtures("no_copies")

TOKEN = "tok-SECRET-123"
REFRESH = "ref-SECRET-456"
UA = "TestAgent/1.0"
SAVED = "GET /user/testuser/saved"
ACCESS = "POST /api/v1/access_token"
BASIC = "Basic " + base64.b64encode(b"test-client-id:test-client-secret").decode()
FORM = "application/x-www-form-urlencoded"


def _page(*ids, after=None):
    return {"data": {"children": [_post(i) for i in ids], "after": after}}


def _ok(body):
    return (200, {}, body)


@pytest.fixture
def cfg(app, reddit_server, config):
    return reddit.Settings.from_mapping(
        {
            "REDDIT_CLIENT_ID": config.REDDIT_CLIENT_ID,
            "REDDIT_CLIENT_SECRET": config.REDDIT_CLIENT_SECRET,
            "REDDIT_REDIRECT_URI": "https://vault.example/auth/callback",
            "REDDIT_USER_AGENT": UA,
            "REDDIT_AUTH_BASE": reddit_server.url,
            "REDDIT_API_BASE": reddit_server.url,
            "REDDIT_SLEEP": app.config["REDDIT_SLEEP"],
            "REDDIT_CLOCK": app.config["REDDIT_CLOCK"],
        }
    )


@pytest.fixture
def token_user(user):
    """The signed-in user, holding a token the tests look for in logs and the ledger."""
    store.update_user(user.id, access_token=TOKEN, refresh_token=REFRESH)
    return store.get_user(user.id)


def _arrived(r):
    """What a request carried that Reddit can see (the transport's own headers left out)."""
    keep = ("authorization", "user-agent", "content-type", "accept")
    return (
        r["method"],
        r["target"],
        {k: v for k, v in r["headers"].items() if k in keep},
        r["body"],
    )


def test_what_reddit_receives_is_what_the_old_code_sent(reddit_server, cfg):
    """The values are what the old requests-based code put on the wire (recorded from it)."""
    for call in (ACCESS, "GET /api/v1/me", SAVED, "POST /api/unsave"):
        reddit_server.on(call, _ok({"data": {"children": [], "after": None}}))
    reddit.exchange_code(cfg, "CODE")
    reddit.refresh(cfg, "REF")
    reddit.me(cfg, "TOK")
    list(reddit.saved_pages(cfg, "TOK", "testuser"))
    reddit.unsave(cfg, "TOK", "t3_abc")
    on_wire = [_arrived(r) for r in reddit_server.requests]
    token = {"authorization": BASIC, "user-agent": UA, "content-type": FORM}
    bearer = {"authorization": "Bearer TOK", "user-agent": UA}
    star = {"accept": "*/*"}
    assert on_wire == [
        (
            "POST",
            "/api/v1/access_token",
            {**token, **star},
            (
                "grant_type=authorization_code&code=CODE"
                "&redirect_uri=https%3A%2F%2Fvault.example%2Fauth%2Fcallback"
            ),
        ),
        (
            "POST",
            "/api/v1/access_token",
            {**token, **star},
            "grant_type=refresh_token&refresh_token=REF",
        ),
        ("GET", "/api/v1/me", {**bearer, **star}, ""),
        ("GET", "/user/testuser/saved?limit=100", {**bearer, **star}, ""),
        (
            "POST",
            "/api/unsave",
            {**bearer, "content-type": FORM, **star},
            "id=t3_abc",
        ),
    ]


def test_second_page_asks_with_after(reddit_server, cfg):
    reddit_server.on(SAVED, _ok(_page(1, after="t3_p1")), _ok(_page(2)))
    got = list(reddit.saved_pages(cfg, "TOK", "testuser"))
    assert len(got) == 2
    assert (
        reddit_server.requests[1]["target"]
        == "/user/testuser/saved?limit=100&after=t3_p1"
    )
    assert reddit_server.waits == [0.5]


def test_authorize_url_is_unchanged(cfg):
    url = reddit.authorize_url(cfg, "STATE")
    assert url == (
        f"{cfg.auth_base}/api/v1/authorize?client_id=test-client-id&response_type=code"
        "&state=STATE&redirect_uri=https%3A%2F%2Fvault.example%2Fauth%2Fcallback"
        "&duration=permanent&scope=identity+history+read+save"
    )


def test_login_redirect_keeps_client_id_and_scopes(client):
    location = client.get("/auth/login").headers["Location"]
    assert location.startswith(
        "https://www.reddit.com/api/v1/authorize?client_id=test-client-id&"
    )
    assert "scope=identity+history+read+save" in location
    assert "redirect_uri=http%3A%2F%2Flocalhost%3A5000%2Fauth%2Fcallback" in location


def test_sync_stores_every_page(app, reddit_server, token_user):
    reddit_server.on(SAVED, _ok(_page(1, 2, after="t3_p2")), _ok(_page(3)))
    result = sync_user_items(token_user.id)
    assert (result["status"], result["new_items"]) == ("success", 3)
    assert store.get_item(token_user.id, "p3") is not None
    run = app.state.db.one("SELECT * FROM runs")
    assert (run["status"], run["listings"]) == ("success", 3)


def test_pacing_waits_for_the_reset_when_few_calls_remain(
    app, reddit_server, token_user
):
    low = {"x-ratelimit-remaining": "2.0", "x-ratelimit-reset": "9"}
    reddit_server.on(SAVED, (200, low, _page(1)))
    sync_user_items(token_user.id)
    assert reddit_server.waits == [9.0]


def test_401_refreshes_the_token_then_retries_once(app, reddit_server, token_user):
    reddit_server.on(SAVED, (401, {}, {}), _ok(_page(1)))
    reddit_server.on(ACCESS, _ok({"access_token": "tok-NEW", "expires_in": 3600}))
    result = sync_user_items(token_user.id)
    assert result["status"] == "success"
    asked = [r["headers"]["authorization"] for r in reddit_server.to(SAVED)]
    assert asked == [f"Bearer {TOKEN}", "Bearer tok-NEW"]
    assert (
        reddit_server.to(ACCESS)[0]["body"]
        == f"grant_type=refresh_token&refresh_token={REFRESH}"
    )
    assert store.get_user(token_user.id).access_token == "tok-NEW"


def test_401_after_a_refresh_fails_the_run(app, reddit_server, token_user):
    reddit_server.on(SAVED, (401, {}, {}))
    reddit_server.on(ACCESS, _ok({"access_token": "tok-NEW", "expires_in": 3600}))
    assert sync_user_items(token_user.id)["error"] == "Token expired"
    assert len(reddit_server.to(SAVED)) == 2  # one retry, not a loop
    assert len(reddit_server.to(ACCESS)) == 1
    assert app.state.db.one("SELECT status FROM runs")["status"] == "failed"


def test_403_fails_the_run_without_retrying(app, client, reddit_server, token_user):
    reddit_server.on(SAVED, (403, {}, {}))
    result = sync_user_items(token_user.id)
    assert result["error"] == "Reddit refused access (HTTP 403)"
    assert len(reddit_server.to(SAVED)) == 1
    home = client.get("/api/v1/home").json()
    assert home["reconnect_text"] == "Reddit may need reconnecting on the website."
    run = app.state.db.one("SELECT status FROM runs")
    assert run["status"] == "failed"


def test_429_that_clears_honours_retry_after(app, reddit_server, token_user):
    reddit_server.on(SAVED, (429, {"Retry-After": "7"}, {}), _ok(_page(1)))
    assert sync_user_items(token_user.id)["status"] == "success"
    assert reddit_server.waits == [7.0]
    assert len(reddit_server.to(SAVED)) == 2


def test_429_that_never_clears_gives_up_and_keeps_stored_items(
    app, reddit_server, token_user
):
    reddit_server.on(
        SAVED, _ok(_page(1, after="t3_p1")), (429, {"Retry-After": "1"}, {})
    )
    result = sync_user_items(token_user.id)
    assert result["error"] == (
        "Reddit is rate limiting requests; gave up after 5 rate-limited replies"
    )
    # the first page, then the fifth 429 is one more than the four it puts up with
    assert len(reddit_server.to(SAVED)) == 1 + 5
    assert reddit_server.waits == [0.5] + [1.0] * 4  # the page pause, then the 429s
    ledger = app.state.db
    assert ledger.one("SELECT status FROM runs")["status"] == "failed"
    assert ledger.one("SELECT error FROM run_sources")["error"] == result["error"]
    assert runs.last_success(ledger) == 0
    assert (
        store.get_item(token_user.id, "p1") is not None
    )  # already stored, still there


def test_refresh_stores_the_new_tokens(app, reddit_server, cfg, token_user):
    reddit_server.on(
        ACCESS,
        _ok({"access_token": "tok-NEW", "expires_in": 60, "refresh_token": "ref-NEW"}),
    )
    assert refresh_access_token(token_user, cfg) is True
    row = store.get_user(token_user.id)
    assert (row.access_token, row.refresh_token) == ("tok-NEW", "ref-NEW")
    assert row.token_expires_at > datetime.now(UTC).replace(tzinfo=None)


def test_refresh_failure_is_false_and_not_retried(app, reddit_server, cfg, token_user):
    reddit_server.on(ACCESS, (429, {}, {}))
    assert refresh_access_token(token_user, cfg) is False
    assert len(reddit_server.to(ACCESS)) == 1


def test_unsave_is_repeated_after_a_429_but_the_token_post_is_not(reddit_server, cfg):
    reddit_server.on("POST /api/unsave", (429, {"Retry-After": "1"}, {}), _ok({}))
    reddit.unsave(cfg, "TOK", "t3_abc")
    assert len(reddit_server.to("POST /api/unsave")) == 2
    reddit_server.on(ACCESS, (429, {}, {}))
    with pytest.raises(reddit.RedditAPIError):
        reddit.exchange_code(cfg, "CODE")
    assert len(reddit_server.to(ACCESS)) == 1


def test_unsave_user_item_archives_the_row(app, reddit_server, token_user, saved_item):
    assert unsave_user_item(token_user.id, "abc123") == {"status": "success"}
    assert reddit_server.requests[0]["body"] == "id=t3_abc123"
    kept = store.get_item(token_user.id, "abc123")
    assert kept is not None  # the vault keeps what was removed from Reddit
    assert kept.archived is True


def test_an_unsave_does_not_wait_for_the_reset(
    app, reddit_server, token_user, saved_item
):
    """The person is waiting, and the row is archived only once this returns."""
    low = {"x-ratelimit-remaining": "2.0", "x-ratelimit-reset": "480"}
    reddit_server.on("POST /api/unsave", (200, low, {}))
    assert unsave_user_item(token_user.id, "abc123") == {"status": "success"}
    assert not reddit_server.waits


def test_a_failed_unsave_leaves_the_row_alone(
    app, reddit_server, token_user, saved_item
):
    reddit_server.on("POST /api/unsave", (403, {}, {}))
    assert "error" in unsave_user_item(token_user.id, "abc123")
    assert store.get_item(token_user.id, "abc123").archived is False


def test_service_still_takes_a_config_mapping(token_user, cfg):
    assert RedditSyncService(token_user, {"REDDIT_USER_AGENT": UA}).cfg.user_agent == UA


@pytest.mark.parametrize(
    "statuses",
    [
        [503, 404, 503, 404, 503],
        [503, 403, 503, 403, 503],
        [403] * 9 + [503, 403],
    ],
)
def test_mixed_thread_failures_leave_the_next_copy_a_turn(
    token_user, monkeypatch, statuses
):
    service = RedditSyncService(token_user, {"REDDIT_SLEEP": lambda _: None})
    answers = {str(i): status for i, status in enumerate(statuses)}
    due = [*answers, "ok"]
    postponed, refused, copied = [], [], []

    def copy(key):
        if answers.get(key) == 503:
            raise reddit.RedditAPIError("unavailable", 503)
        if key in answers:
            raise reddit.RedditAPIError("refused", answers[key])
        copied.append(key)

    monkeypatch.setattr(store, "due_threads", lambda user_id: due)
    monkeypatch.setattr(store, "postpone_thread", postponed.append)
    monkeypatch.setattr(store, "refuse_thread", refused.append)
    monkeypatch.setattr(service, "_copy_thread", copy)
    assert service.copy_threads() == "unavailable"
    assert postponed == due
    assert refused == [key for key, code in answers.items() if code in (403, 404)]
    assert copied == ["ok"]


@pytest.mark.parametrize(
    "error, expected",
    [
        (reddit.RedditAPIError("unavailable", 503), "unavailable"),
        (OSError(), "A file could not be stored (OSError)"),
    ],
)
def test_a_copy_error_breaks_the_media_refusal_streak(
    token_user, monkeypatch, error, expected
):
    service = RedditSyncService(token_user, {"REDDIT_SLEEP": lambda _: None})
    blocked = [str(i) for i in range(24)]
    refused, copied = [], []

    def copy(key):
        if key == "interrupted":
            raise error
        if key == "ok":
            copied.append(key)
            return
        raise reddit.RedditAPIError("refused", 403)

    monkeypatch.setattr(store, "unlisted_threads", lambda: [])
    due = blocked + ["interrupted", "last", "ok"]
    monkeypatch.setattr(store, "due_media", lambda: due)
    monkeypatch.setattr(store, "postpone_media", lambda _: None)
    monkeypatch.setattr(store, "refuse_media", refused.append)
    monkeypatch.setattr(service, "_copy_media", copy)
    assert service.copy_media() == expected
    assert refused == blocked + ["last"]
    assert copied == ["ok"]


@pytest.mark.parametrize("failure", ["forbidden", "rate-limited", "crash"])
def test_no_secret_reaches_a_log_or_the_ledger(
    app, reddit_server, token_user, caplog, monkeypatch, failure
):
    caplog.set_level(logging.DEBUG)
    if failure == "forbidden":
        reddit_server.on(SAVED, (403, {}, {}))
    elif failure == "rate-limited":
        reddit_server.on(SAVED, (429, {}, {}))
    else:
        reddit_server.on(SAVED, _ok(_page(1)))

        def boom(**_fields):
            raise RuntimeError(f"disk said {TOKEN} {REFRESH} test-client-secret")

        monkeypatch.setattr(store, "insert_item", boom)
    assert "error" in sync_user_items(token_user.id)
    ledger = app.state.db
    rows = [
        dict(r)
        for t in ("runs", "run_sources")
        for r in ledger.all(f"SELECT * FROM {t}")
    ]
    assert rows and all(r for r in rows)
    seen = str(rows) + "".join(r.getMessage() for r in caplog.records)
    for secret in (TOKEN, REFRESH, "test-client-secret", BASIC.split()[1]):
        assert secret not in seen
    assert any(r["status"] == "failed" for r in rows if "status" in r)


def test_cli_sync_runs_through_the_ledger(tmp_path, reddit_server, monkeypatch, capsys):
    monkeypatch.setattr(Config, "DATABASE_URI", f"sqlite:///{tmp_path}/vault.db")
    monkeypatch.setattr(Config, "SECRET_KEY", "x")
    monkeypatch.setattr(Config, "REDDIT_API_BASE", reddit_server.url, raising=False)
    monkeypatch.setattr(
        Config, "REDDIT_SLEEP", reddit_server.waits.append, raising=False
    )
    assert cli.main(["sync"]) == 1  # nobody has connected Reddit yet
    app = cli.create_app()
    store.upsert_user(
        "t1",
        "testuser",
        TOKEN,
        REFRESH,
        datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1),
    )
    reddit_server.on(SAVED, _ok(_page(1)))
    assert cli.main(["sync", "--full"]) == 0
    assert '"new_items": 1' in capsys.readouterr().out
    assert app.state.db.one("SELECT status FROM runs")["status"] == "success"
    reddit_server.on(SAVED, (403, {}, {}))
    assert cli.main(["sync"]) == 1


def test_429_with_no_calls_left_waits_for_the_reset_then_succeeds(
    app, reddit_server, token_user
):
    spent = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "300"}
    reddit_server.on(SAVED, (429, spent, {}), _ok(_page(1)))
    assert sync_user_items(token_user.id)["status"] == "success"
    assert reddit_server.waits == [
        300.0
    ]  # one wait, for the reset, not four quick tries
    assert len(reddit_server.to(SAVED)) == 2
    assert reddit_server.now[0] == 300.0


def test_429_for_ever_gives_up_inside_the_wait_budget(app, reddit_server, token_user):
    spent = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "300"}
    reddit_server.on(SAVED, (429, spent, {}))
    result = sync_user_items(token_user.id)
    assert result["error"].startswith("Reddit is rate limiting requests; gave up")
    assert reddit_server.waits == [300.0, 300.0]  # a third would pass the 600 s budget
    assert reddit_server.now[0] <= reddit.WAIT_BUDGET
    run = app.state.db.one("SELECT status FROM runs")
    assert run["status"] == "failed"


def test_a_call_that_never_answers_fails_inside_its_deadline(cfg):
    mute = socket.socket()
    mute.bind(("127.0.0.1", 0))
    mute.listen(
        5
    )  # accepts the connection (the kernel does) and never reads or answers
    quick = replace(
        cfg,
        api_base=f"http://127.0.0.1:{mute.getsockname()[1]}",
        call_timeout=0.3,
        call_deadline=0.6,
    )
    began = time.monotonic()
    try:
        with pytest.raises(reddit.RedditAPIError):
            reddit.unsave(quick, "TOK", "t3_abc")
    finally:
        mute.close()
    assert time.monotonic() - began < 2  # no retry: one try, not several


def test_one_call_fits_well_inside_the_gunicorn_worker_timeout():
    assert reddit.CALL_DEADLINE <= 120 / 2  # Dockerfile: gunicorn --timeout 120


@pytest.mark.parametrize(
    "broken",
    [
        {},
        {"data": {}},
        {"kind": "other", **_page(1)},
        {"data": {"children": []}},
        {"data": {"children": [], "after": "next"}},
        {"data": {"children": {}, "after": None}},
        {"data": {"children": [_post(1)], "after": 12}},
        {"data": {"children": [_post(1)], "after": " "}},
        {"data": {"children": [_post(1), {"kind": "t3", "data": {}}], "after": None}},
    ],
)
def test_bad_saved_page_is_never_accepted(app, reddit_server, token_user, broken):
    reddit_server.on(SAVED, _ok(broken), _ok(_page()))
    result = sync_user_items(token_user.id, alert=False)
    assert result == {"error": "Reddit returned an invalid saved page."}
    assert not store.get_item(token_user.id, "p1")
    assert not store.get_user(token_user.id).last_sync_at
    assert app.state.db.one("SELECT status FROM runs")["status"] == "failed"


def test_cursor_cycle_across_refresh_fails_once_and_allows_retry(
    app, reddit_server, token_user, monkeypatch
):
    alerts = []
    monkeypatch.setattr(
        "webapp.sync._alert",
        lambda message, crash: alerts.append((message, crash)) or "sent",
    )
    reddit_server.on(SAVED, _ok(_page()))
    assert sync_user_items(token_user.id)["status"] == "success"
    last = store.get_user(token_user.id).last_sync_at
    reddit_server.requests.clear()
    reddit_server.on(
        SAVED,
        _ok(_page(1, after="t3_p1")),
        _ok(_page(2, after="t3_p2")),
        (401, {}, {}),
        _ok(_page(3, after="t3_p1")),
        _ok(_page()),
    )
    reddit_server.on(ACCESS, _ok({"access_token": "fresh", "expires_in": 3600}))
    error = "Reddit repeated a saved page."
    assert sync_user_items(token_user.id) == {"error": error}
    assert alerts == [(error, None)]
    assert store.get_user(token_user.id).last_sync_at == last
    assert not store.get_user(token_user.id).sync_in_progress
    assert not store.get_item(token_user.id, "p3")
    requests = reddit_server.to(SAVED)
    assert len(requests) == 4
    assert (
        requests[2]["target"]
        == requests[3]["target"]
        == "/user/testuser/saved?limit=100&after=t3_p2"
    )
    assert (
        app.state.db.one("SELECT count(*) n FROM runs WHERE status='failed'")["n"] == 1
    )
    assert (
        app.state.db.one("SELECT error FROM run_sources WHERE error != ''")["error"]
        == error
    )
    reddit_server.on(SAVED, _ok(_page(1, 2, 3)))
    assert sync_user_items(token_user.id)["new_items"] == 1
