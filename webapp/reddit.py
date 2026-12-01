"""The Reddit client: plain functions over ``fieldkit.net``, with no Flask in them.

Every function takes a ``Settings`` first. What Reddit receives is what the old code sent: the
same methods, paths, query and form fields, the same ``User-Agent`` and the same kind of
``Authorization``. A failure raises ``RedditAPIError`` with a message written here: it never
holds the text of a lower-level exception, a URL or a token, so it is safe to store and show.
"""

import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

from fieldkit import net

AUTH_BASE = "https://www.reddit.com"
API_BASE = "https://oauth.reddit.com"
SCOPES = ("identity", "history", "read", "save")

# Reddit asks a client to wait out a 429. A 429 is retried this many times in all, each wait
# the Retry-After it sent (up to two minutes) or 30 s, then 60 s, then 60 s; then the call
# gives up. Only a 429 is retried: any other error status is the answer.
RETRY = net.Retry(
    attempts=4,
    backoff=30,
    backoff_max=60,
    retry_after_max=120,
    deadline=420,
    statuses=frozenset({429}),
)


class RedditAPIError(Exception):
    """A call to Reddit failed. The text is safe to store and to show on a page."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class Unauthorized(RedditAPIError):
    """Reddit answered 401: the access token is no longer good."""


@dataclass(frozen=True)
class Settings:  # pylint: disable=too-many-instance-attributes
    """The app's Reddit registration and how to reach Reddit. ``auth_base``, ``api_base``,
    ``retry`` and ``sleep`` are for tests, which point them at a local server."""

    client_id: str
    client_secret: str
    redirect_uri: str
    user_agent: str
    scopes: tuple[str, ...] = SCOPES
    auth_base: str = AUTH_BASE
    api_base: str = API_BASE
    retry: net.Retry = RETRY
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False)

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
            retry=config.get("REDDIT_RETRY") or RETRY,
            sleep=config.get("REDDIT_SLEEP") or time.sleep,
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
            **kwargs,
        )
    except net.RequestError as e:
        raise RedditAPIError(f"{what} failed ({type(e).__name__})") from None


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
        retry=net.Retry(attempts=1),
        idempotent=False,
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
        retry=net.Retry(attempts=1),
    )
    if resp.status != 200:
        raise RedditAPIError(
            f"User info request failed: HTTP {resp.status}", resp.status
        )
    return _json("User info request", resp)


def _pace(cfg: Settings, resp: net.Response) -> None:
    """Reddit says how many calls are left in the window and when it resets: wait for the
    reset when fewer than 5 remain (a missing header means 60 left, as before)."""
    try:
        remaining = int(float(resp.headers.get("x-ratelimit-remaining", 60)))
        reset = float(resp.headers.get("x-ratelimit-reset", 0))
    except ValueError:
        return
    if remaining < 5:
        cfg.sleep(max(reset, 1))


def _api(cfg: Settings, method: str, path: str, token: str, **kwargs: Any) -> dict:
    """A call to the API with the bearer token, the rate-limit pacing, and Reddit's answers
    turned into messages written here."""
    resp = _call(
        cfg,
        "Reddit request",
        method,
        f"{cfg.api_base}{path}",
        bearer=token,
        retry=cfg.retry,
        **kwargs,
    )
    _pace(cfg, resp)
    if resp.status == 401:
        raise Unauthorized("Token expired", 401)
    if resp.status == 403:
        raise RedditAPIError(
            "Insufficient permissions. Please log out and log back in to re-authorize.",
            403,
        )
    if resp.status == 429:
        raise RedditAPIError(
            f"Reddit is rate limiting requests; gave up after {resp.attempts} attempts",
            429,
        )
    if resp.status not in (200, 202):
        raise RedditAPIError(f"API error: {resp.status}", resp.status)
    return _json("Reddit request", resp) if resp.body else {}


def saved_pages(
    cfg: Settings, token: str, username: str, after: str | None = None
) -> Iterator[dict]:
    """The saved listing a page of up to 100 at a time, following ``after`` until Reddit sends
    none or an empty page. Start from ``after`` to resume."""
    while True:
        params: dict[str, Any] = {"limit": 100}
        if after:
            params["after"] = after
        page = _api(cfg, "GET", f"/user/{username}/saved", token, params=params)
        yield page
        data = page.get("data", {})
        after = data.get("after")
        if not data.get("children") or not after:
            return
        cfg.sleep(0.5)


def unsave(cfg: Settings, token: str, fullname: str) -> None:
    """Unsave a post or comment by fullname. Reddit's unsave sets the state "not saved", so
    sending it twice leaves the same state: it is safe to repeat after a 429 or a dropped
    connection, which is what ``idempotent=True`` allows."""
    _api(cfg, "POST", "/api/unsave", token, form={"id": fullname}, idempotent=True)
