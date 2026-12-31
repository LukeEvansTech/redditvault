"""Unsave and Save again are a person's own tap: each is over before the phone stops listening,
and says what happened. The clock is a fake one, and Reddit a local stand-in."""

# pylint: disable=redefined-outer-name,unused-argument,missing-function-docstring  # fixtures are injected by name

import socket
from datetime import UTC, datetime, timedelta

import pytest
from webapp import reddit, store, words

PHONE_GIVES_UP = 20
ACCESS = "POST /api/v1/access_token"
TOKENS: tuple[int, dict[str, str], dict[str, object]] = (
    200,
    {},
    {"access_token": "new-token", "expires_in": 3600},
)
FAILED = {"unsave": words.unsave_failed, "save": words.save_failed}


@pytest.fixture(params=["unsave", "save"])
def tap(request, client, saved_item, reddit_server):
    """One item in the state that offers the action, and the phone's tap on it."""
    if request.param == "save":
        store.archive_item(saved_item.user_id, "abc123")

    class Tap:
        """The action, what reached Reddit, and what is stored."""

        action = request.param
        call = f"POST /api/{request.param}"
        seen = request.param == "save"

        def phone(self):
            url = f"/api/v1/items/abc123/{self.action}"
            return client.post(url, json={"seen": self.seen})

        def page(self):
            client.post(f"/item/abc123/{self.action}", data={"next": "/"})
            return client.get("/").text

        def sent(self):
            return len(reddit_server.to(self.call))

        def changed(self):
            item = store.get_item(saved_item.user_id, "abc123")
            return item.archived is not self.seen

        def failed(self, response, why):
            assert response.status_code == 502
            assert response.json() == {"error": FAILED[self.action](why)}
            assert not self.changed()

    return Tap()


@pytest.fixture
def slow(monkeypatch, reddit_server):
    """Make each call take some seconds of the fake clock; keeps the deadline each one got."""
    deadlines, seconds = [], []
    call = reddit._call  # pylint: disable=protected-access

    def timed(cfg, *args, **kwargs):
        deadlines.append(cfg.call_deadline)
        assert cfg.call_timeout <= cfg.call_deadline
        reddit_server.now[0] += seconds.pop(0) if seconds else 0
        return call(cfg, *args, **kwargs)

    monkeypatch.setattr(reddit, "_call", timed)
    return seconds, deadlines


@pytest.mark.parametrize(
    "headers",
    [
        {"Retry-After": "290"},
        {"Retry-After": "6"},
        {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "300"},
        {},  # Reddit names no time: the 60 s a sync waits
    ],
)
def test_a_long_429_says_busy_at_once(tap, reddit_server, headers):
    reddit_server.on(tap.call, (429, headers, {}))
    tap.failed(tap.phone(), words.REDDIT_BUSY)
    assert tap.sent() == 1 and not reddit_server.waits
    # nothing is left behind: the next tap works
    reddit_server.on(tap.call, (200, {}, {}))
    assert tap.phone().status_code == 200
    assert tap.changed() and tap.sent() == 2


def test_the_page_says_busy_too(tap, reddit_server):
    reddit_server.on(tap.call, (429, {"Retry-After": "290"}, {}))
    assert FAILED[tap.action](words.REDDIT_BUSY) in tap.page()
    assert tap.sent() == 1 and not reddit_server.waits and not tap.changed()


def test_a_short_429_is_waited_out_in_full(tap, reddit_server):
    reddit_server.on(tap.call, (429, {"Retry-After": "4"}, {}), (200, {}, {}))
    assert tap.phone().status_code == 200
    assert reddit_server.waits == [4.0]
    assert tap.sent() == 2 and tap.changed()


def test_short_429s_share_one_wait(tap, reddit_server):
    reddit_server.on(tap.call, (429, {"Retry-After": "3"}, {}))
    tap.failed(tap.phone(), words.REDDIT_BUSY)
    assert reddit_server.waits == [3.0]  # a second would pass TAP_WAIT
    assert tap.sent() == 2


def test_a_second_tap_during_the_wait_is_refused(tap, app, reddit_server):
    reddit_server.on(tap.call, (429, {"Retry-After": "2"}, {}), (200, {}, {}))
    during = []
    app.config["REDDIT_SLEEP"] = lambda _: during.append(tap.phone())
    assert tap.phone().status_code == 200
    assert [r.status_code for r in during] == [409]
    assert during[0].json() == {"error": words.SAVE_BUSY, "current": tap.seen}
    assert tap.sent() == 2 and tap.changed()


def test_a_slow_token_refresh_leaves_no_late_write(tap, user, reddit_server, slow):
    seconds, deadlines = slow
    past = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1)
    store.update_user(user.id, token_expires_at=past)
    reddit_server.on(ACCESS, TOKENS)
    seconds[:] = [11]
    tap.failed(tap.phone(), words.REDDIT_BUSY)
    assert deadlines == [reddit.TAP_TIME]
    assert tap.sent() == 0
    # the refresh was kept, so the next tap goes straight through
    assert tap.phone().status_code == 200
    assert len(reddit_server.to(ACCESS)) == 1


def test_refused_token_refresh_and_repeat_share_the_time(tap, reddit_server, slow):
    seconds, deadlines = slow
    reddit_server.on(tap.call, (401, {}, {}), (200, {}, {}))
    reddit_server.on(ACCESS, TOKENS)
    seconds[:] = [4, 5]
    assert tap.phone().status_code == 200
    assert deadlines == [15.0, 11.0, 6.0]  # each ends at the same moment
    assert deadlines[0] == reddit.TAP_TIME < PHONE_GIVES_UP


def test_no_answer_is_not_repeated_and_says_so(tap, app, reddit_server):
    """Reddit may have acted on it, so neither "failed" alone nor another try is right."""
    with socket.socket() as mute:
        mute.bind(("127.0.0.1", 0))
        mute.listen(5)
        app.config["REDDIT_API_BASE"] = f"http://127.0.0.1:{mute.getsockname()[1]}"
        app.config["REDDIT_CALL_DEADLINE"] = 0.3
        tap.failed(tap.phone(), words.NO_ANSWER)
        mute.settimeout(2)
        mute.accept()[0].close()
        mute.settimeout(0.1)
        with pytest.raises(TimeoutError):
            mute.accept()  # one connection only
    app.config["REDDIT_API_BASE"] = reddit_server.url
    assert tap.phone().status_code == 200 and tap.changed()


def test_a_sync_keeps_its_own_waits(app, reddit_server):
    cfg = reddit.Settings.from_mapping(app.config)
    patience = reddit.Patience(cfg)
    assert patience.wait_budget == 600 and patience.limit(cfg) is cfg
    assert (cfg.max_rate_limited, cfg.wait_ceiling, cfg.call_deadline) == (4, 300, 45)
