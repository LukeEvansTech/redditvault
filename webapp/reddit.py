"""The Reddit client: plain functions over ``fieldkit.net``, with no Flask in them.

Every function takes a ``Settings`` first. What Reddit receives is what the old code sent: the
same methods, paths, query and form fields, the same ``User-Agent`` and the same kind of
``Authorization``. A failure raises ``RedditAPIError`` with a message written here: it never
holds the text of a lower-level exception, a URL or a token, so it is safe to store and show.
"""

import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from fieldkit import collect, net

AUTH_BASE = "https://www.reddit.com"
API_BASE = "https://oauth.reddit.com"
SCOPES = ("identity", "history", "read", "save")

# One try of one call: a socket that says nothing for 30 s fails it (as the old code's 30 s
# timeout did), and a server that trickles a reply is cut at 45 s. Nothing is retried below the
# client, so one call is over inside 45 s whatever the network does, well inside the 120 s of
# the Dockerfile's Gunicorn worker timeout.
CALL_TIMEOUT = 30.0
CALL_DEADLINE = 45.0

# A 429 is the client's own to handle: it waits for what Reddit asked (Retry-After, or the
# x-ratelimit-reset when no calls remain, else the old 60 s), at most WAIT_CEILING each time,
# for at most MAX_RATE_LIMITED 429s and WAIT_BUDGET seconds in all, then gives up.
MAX_RATE_LIMITED = 4
WAIT_CEILING = 300.0
WAIT_BUDGET = 600.0  # the CronJob's activeDeadlineSeconds
DEFAULT_WAIT = 60.0  # what the old code waited after a 429 whatever Reddit said

# A person's own tap (Unsave, Save again) is over before the phone stops listening at 20 s, so
# nothing is sent to Reddit after the person was told it failed. A 429 is waited out only when what
# Reddit asked for ends inside TAP_WAIT, and no call starts with less than TAP_LEAST left.
TAP_TIME = 15.0
TAP_WAIT = 5.0
TAP_LEAST = 5.0


class RedditAPIError(Exception):
    """A call to Reddit failed. The text is safe to store and to show on a page."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class Unauthorized(RedditAPIError):
    """Reddit answered 401: the access token is no longer good."""


class Busy(RedditAPIError):
    """Gave up on rate limiting, or on time, before Reddit accepted the call."""


class NoAnswer(RedditAPIError):
    """No reply to a call that was sent: Reddit may or may not have acted on it."""


@dataclass(frozen=True)
class Settings:  # pylint: disable=too-many-instance-attributes
    """The app's Reddit registration and how to reach Reddit. ``auth_base``, ``api_base``,
    the timeouts, ``sleep`` and ``clock`` are for tests, which point them at a local server.
    """

    client_id: str
    client_secret: str
    redirect_uri: str
    user_agent: str
    scopes: tuple[str, ...] = SCOPES
    auth_base: str = AUTH_BASE
    api_base: str = API_BASE
    call_timeout: float = CALL_TIMEOUT
    call_deadline: float = CALL_DEADLINE
    max_rate_limited: int = MAX_RATE_LIMITED
    wait_ceiling: float = WAIT_CEILING
    wait_budget: float = WAIT_BUDGET
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False)
    clock: Callable[[], float] = field(default=time.monotonic, repr=False)

    @classmethod
    def from_mapping(cls, config: Mapping[str, Any]) -> "Settings":
        """Read the app's config (Flask's ``app.config`` or a plain dict)."""
        return cls(
            client_id=config.get("REDDIT_CLIENT_ID") or "",
            client_secret=config.get("REDDIT_CLIENT_SECRET") or "",
            redirect_uri=config.get("REDDIT_REDIRECT_URI") or "",
            user_agent=config.get("REDDIT_USER_AGENT") or "RedditSavedViewer/1.0",
            scopes=tuple(config.get("REDDIT_SCOPES") or SCOPES),
            auth_base=config.get("REDDIT_AUTH_BASE") or AUTH_BASE,
            api_base=config.get("REDDIT_API_BASE") or API_BASE,
            call_timeout=config.get("REDDIT_CALL_TIMEOUT") or CALL_TIMEOUT,
            call_deadline=config.get("REDDIT_CALL_DEADLINE") or CALL_DEADLINE,
            sleep=config.get("REDDIT_SLEEP") or time.sleep,
            clock=config.get("REDDIT_CLOCK") or time.monotonic,
        )


def authorize_url(cfg: Settings, state: str) -> str:
    """Where to send the browser to connect an account."""
    params = {
        "client_id": cfg.client_id,
        "response_type": "code",
        "state": state,
        "redirect_uri": cfg.redirect_uri,
        "duration": "permanent",  # Get refresh token
        "scope": " ".join(cfg.scopes),
    }
    return f"{cfg.auth_base}/api/v1/authorize?{urlencode(params)}"


def _call(
    cfg: Settings, what: str, method: str, url: str, **kwargs: Any
) -> net.Response:
    """One call, never raising anything but ``RedditAPIError``. A 429 that is still there after
    the last attempt comes back as the response, and so does any other status."""
    headers = {"accept": "*/*"}  # requests sent it; keep what Reddit sees the same
    try:
        return net.request(
            method,
            url,
            headers=headers,
            user_agent=cfg.user_agent,
            raise_for_status=False,
            timeout=cfg.call_timeout,
            retry=net.Retry(attempts=1, deadline=cfg.call_deadline),
            **kwargs,
        )
    except net.RequestError as e:
        raise NoAnswer(f"{what} failed ({type(e).__name__})") from None


def _json(what: str, resp: net.Response) -> Any:
    try:
        return resp.json()
    except ValueError:
        raise RedditAPIError(f"{what}: Reddit sent a reply that is not JSON") from None


def _token_call(cfg: Settings, what: str, form: dict[str, str]) -> dict:
    """POST to the token endpoint. Sent once: an authorization code is single-use, and a
    refresh the old code never repeated."""
    resp = _call(
        cfg,
        what,
        "POST",
        f"{cfg.auth_base}/api/v1/access_token",
        basic=(cfg.client_id, cfg.client_secret),
        form=form,
    )
    if resp.status != 200:
        raise RedditAPIError(f"{what} failed: HTTP {resp.status}", resp.status)
    return _json(what, resp)


def exchange_code(cfg: Settings, code: str) -> dict:
    """Swap the code Reddit sent to the callback for the token set."""
    return _token_call(
        cfg,
        "Token exchange",
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": cfg.redirect_uri,
        },
    )


def refresh(cfg: Settings, refresh_token: str) -> dict:
    """Swap a refresh token for a new access token."""
    return _token_call(
        cfg,
        "Token refresh",
        {"grant_type": "refresh_token", "refresh_token": refresh_token},
    )


def me(cfg: Settings, token: str) -> dict:
    """The account the token belongs to."""
    resp = _call(
        cfg,
        "User info request",
        "GET",
        f"{cfg.api_base}/api/v1/me",
        bearer=token,
    )
    if resp.status != 200:
        raise RedditAPIError(
            f"User info request failed: HTTP {resp.status}", resp.status
        )
    return _json("User info request", resp)


def _header(resp: net.Response, name: str, default: float) -> float:
    try:
        return float(resp.headers.get(name, default))
    except ValueError:
        return default


def _pace(cfg: Settings, resp: net.Response) -> None:
    """Reddit says how many calls are left in the window and when it resets: wait for the
    reset when fewer than 5 remain (a missing header means 60 left, as before)."""
    if int(_header(resp, "x-ratelimit-remaining", 60)) < 5:
        cfg.sleep(max(_header(resp, "x-ratelimit-reset", 0), 1))


class Patience:  # pylint: disable=too-few-public-methods
    """How much rate limiting one sync (or one unsave) puts up with: the 429s so far and when
    it started. Make one per sync and pass it to every call. With ``tap`` a person is waiting:
    all its calls and waits together end inside ``TAP_TIME``."""

    def __init__(self, cfg: Settings, tap: bool = False):
        self.limited = 0
        self.started = cfg.clock()
        self.wait_budget = TAP_WAIT if tap else cfg.wait_budget
        self.ends = self.started + TAP_TIME if tap else None

    def limit(self, cfg: Settings) -> Settings:
        """The settings for the next call, cut to the time left; ``Busy`` when it is too short
        to start one."""
        if self.ends is None:
            return cfg
        left = self.ends - cfg.clock()
        if left < TAP_LEAST:
            raise Busy("Reddit took too long to answer")
        return replace(
            cfg,
            call_timeout=min(cfg.call_timeout, left),
            call_deadline=min(cfg.call_deadline, left),
        )


def _wait_for(resp: net.Response) -> float:
    """What the old code waited after a 429: the reset when no calls remained, and Reddit's
    Retry-After; with neither, the fixed 60 s."""
    asked = _header(resp, "retry-after", 0)
    if _header(resp, "x-ratelimit-remaining", 60) < 5:
        asked = max(asked, _header(resp, "x-ratelimit-reset", 0))
    return asked or DEFAULT_WAIT


def _api(
    cfg: Settings,
    method: str,
    path: str,
    token: str,
    patience: Patience | None = None,
    **kwargs: Any,
) -> dict:
    """A call to the API with the bearer token, 429s waited out within the patience, the
    rate-limit pacing, and Reddit's answers turned into messages written here."""
    patience = patience or Patience(cfg)
    while True:
        resp = _call(
            patience.limit(cfg),
            "Reddit request",
            method,
            f"{cfg.api_base}{path}",
            bearer=token,
            **kwargs,
        )
        if resp.status != 429:
            break
        patience.limited += 1
        wait = min(_wait_for(resp), cfg.wait_ceiling)
        spent = cfg.clock() - patience.started
        if (
            patience.limited > cfg.max_rate_limited
            or spent + wait > patience.wait_budget
        ):
            raise Busy(
                "Reddit is rate limiting requests; gave up after "
                f"{patience.limited} rate-limited replies",
                429,
            )
        cfg.sleep(wait)
    if (
        method == "GET"
    ):  # a write has nothing after it to space out, and a person waiting
        _pace(cfg, resp)
    if resp.status == 401:
        raise Unauthorized("Token expired", 401)
    if resp.status == 403:
        # the home page offers to reconnect when it reads the number
        raise RedditAPIError("Reddit refused access (HTTP 403)", 403)
    if resp.status not in (200, 202):
        raise RedditAPIError(f"API error: {resp.status}", resp.status)
    return _json("Reddit request", resp) if resp.body else {}


def _saved_item(child: Any) -> bool:
    """Check everything the store consumes before accepting any item in the page."""
    if not isinstance(child, dict) or child.get("kind") not in ("t1", "t3"):
        return False
    item = child.get("data")
    required = ("id", "subreddit", "permalink")
    if not isinstance(item, dict) or not all(
        isinstance(item.get(key), str) and item[key].strip() for key in required
    ):
        return False
    if item.get("name") != f"{child['kind']}_{item['id']}":
        return False
    words = ("author", "body", "link_title", "title", "url", "selftext")
    if any(item.get(k) is not None and not isinstance(item[k], str) for k in words):
        return False
    created = item.get("created_utc")
    if not isinstance(created, (float, int)) or isinstance(created, bool):
        return False
    if item.get("is_self") is not None and not isinstance(item["is_self"], bool):
        return False
    try:
        datetime.fromtimestamp(created, UTC)
        for key in ("score", "num_comments"):
            if not -(2**63) <= int(float(item.get(key) or 0)) < 2**63:
                return False
    except (ValueError, TypeError, OSError, OverflowError):
        return False
    return True


def _saved_page(page: Any, cursor: collect.Cursor) -> bool:
    if not isinstance(page, dict) or page.get("kind", "Listing") != "Listing":
        raise RedditAPIError("Reddit returned an invalid saved page.")
    data = page.get("data")
    if isinstance(data, dict) and "after" in data:
        items, after = data.get("children"), data["after"]
        if isinstance(items, list) and all(_saved_item(item) for item in items):
            try:
                return cursor.advance(after, count=len(items))
            except collect.RepeatedCursor as exc:
                raise RedditAPIError("Reddit repeated a saved page.") from exc
            except ValueError as exc:
                raise RedditAPIError("Reddit returned an invalid saved page.") from exc
    raise RedditAPIError("Reddit returned an invalid saved page.")


def saved_pages(
    cfg: Settings,
    token: str,
    username: str,
    *,
    patience: Patience | None = None,
    cursor: collect.Cursor | None = None,
) -> Iterator[dict]:
    """A page of up to 100 saved items. Keep the cursor across the one token refresh."""
    patience = patience or Patience(cfg)
    cursor = cursor or collect.Cursor()
    while True:
        params: dict[str, Any] = {"limit": 100}
        if cursor.current:
            params["after"] = cursor.current
        page = _api(
            cfg, "GET", f"/user/{username}/saved", token, patience, params=params
        )
        more = _saved_page(page, cursor)
        yield page
        if not more:
            return
        cfg.sleep(0.5)


def unsave(
    cfg: Settings, token: str, fullname: str, patience: Patience | None = None
) -> None:
    """Unsave a post or comment by fullname. The only repeat is after a 429, which Reddit
    refused before doing anything, so it cannot unsave twice; and unsave sets the state "not
    saved", so a repeat would leave the same state in any case."""
    _api(cfg, "POST", "/api/unsave", token, patience, form={"id": fullname})


def save(
    cfg: Settings, token: str, fullname: str, patience: Patience | None = None
) -> None:
    """Save a post or comment again by fullname. Like unsave it sets a state, so the repeat
    after a 429 leaves the same one."""
    _api(cfg, "POST", "/api/save", token, patience, form={"id": fullname})


# Values that repeat another field as HTML, or repeat the tree the parent ids already hold.
_DERIVED = {"body_html", "selftext_html", "replies"}
MORE_BATCH = 100  # the most ids /api/morechildren takes
MORE_ASKS = 3
# What the pod's memory holds; the rest of a larger thread is left out.
MAX_COMMENTS = 10_000


def _slim(item: dict) -> dict:
    """What Reddit said about a post or comment, without its empty values."""
    return {k: v for k, v in item.items() if v and k not in _DERIVED}


def _listed(children: Any) -> tuple[list[dict], list[str], list[str]]:
    """The comments in a listing at every depth, the ids it left out, and the comments whose
    replies need a call of their own ("continue this thread")."""
    comments, ids, deeper = [], [], []
    stack = [children]
    try:
        while stack:
            for child in stack.pop():
                data = child["data"]
                if child["kind"] == "more":
                    ids += data["children"]
                    if not data["children"]:
                        deeper.append(data["parent_id"].removeprefix("t1_"))
                    continue
                if not all(isinstance(data[k], str) for k in ("id", "parent_id")):
                    raise TypeError
                comments.append(_slim(data))
                if data.get("replies"):
                    stack.append(data["replies"]["data"]["children"])
    except (KeyError, TypeError, AttributeError):
        raise RedditAPIError("Reddit returned an invalid thread.") from None
    return comments, ids, deeper


def thread(  # pylint: disable=too-many-locals,too-many-statements
    cfg: Settings, token: str, thread_id: str
) -> tuple[dict, dict[str, dict], set[str], RedditAPIError | None]:
    """A whole thread: the post, every comment Reddit gives by id, those it listed but did not
    give (removed ones, nearly always), and the last failure in reading its parts, if any.
    """
    patience = Patience(cfg)
    comments: dict[str, dict] = {}
    asks: dict[str, int] = {}  # ids still wanted, and how often each was asked for
    lost: set[str] = set()
    deeper: list[str] = []
    opened = set()

    def take(children: Any) -> None:
        found, ids, under = _listed(children)
        comments.update((c["id"], c) for c in found)
        for i in ids:
            if i not in comments and i not in lost:
                asks.setdefault(i, 0)
        deeper.extend(c for c in under if c not in opened)

    def read(**params: Any) -> dict:
        page = _api(
            cfg,
            "GET",
            f"/comments/{thread_id}",
            token,
            patience,
            params={"limit": 500, "depth": 10, **params},
        )
        try:
            post = page[0]["data"]["children"][0]["data"]
            if post["id"] != thread_id:
                raise ValueError
            take(page[1]["data"]["children"])
        except (KeyError, IndexError, TypeError, ValueError):
            raise RedditAPIError("Reddit returned an invalid thread.") from None
        return post

    def more(batch: list[str]) -> None:
        params = {
            "link_id": f"t3_{thread_id}",
            "children": ",".join(batch),
            "api_type": "json",
        }
        reply = _api(cfg, "GET", "/api/morechildren", token, patience, params=params)
        try:
            take(reply["json"]["data"]["things"])
        except (KeyError, TypeError):
            raise RedditAPIError("Reddit returned an invalid thread.") from None

    post = _slim(read())
    stopped, failures = None, 0
    while (asks or deeper) and len(comments) < MAX_COMMENTS and failures < 3:
        cfg.sleep(0.5)
        root = deeper.pop() if deeper else None
        batch = [] if root else list(asks)[:MORE_BATCH]
        tried = {i: asks.pop(i) + 1 for i in batch}
        try:
            if root:
                opened.add(root)
                read(comment=root)
            else:
                more(batch)
        except Unauthorized:
            raise
        except RedditAPIError as e:
            # The thread itself was read: keep it, whatever happens to one part of it.
            if root:
                lost.add(f"under {root}")
            if e.status not in (403, 404):
                stopped = e
                failures += 1
                lost.update(tried)
                continue
        # Reddit caps an answer without saying so: an id it left out may come when asked again.
        for i, n in tried.items():
            if i in comments:
                continue
            if n < MORE_ASKS:
                asks[i] = n
            else:
                asks.pop(i, None)
                lost.add(i)
    lost.update(asks, (f"under {root}" for root in deeper))
    return post, comments, lost - set(comments), stopped
