"""Reddit OAuth2: "connect account". The cluster gateway signs the person in; this only fetches
Reddit's tokens for the one account the vault reads."""

import logging
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from . import reddit, runtime, store

router = APIRouter(prefix="/auth")
log = logging.getLogger(__name__)


def flash(request: Request, message: str, kind: str = "info") -> None:
    """Queue a notice for the next page (kept in the signed session cookie)."""
    request.session["flash"] = [*request.session.get("flash", []), [kind, message]]


@router.get("/login")
def login(request: Request):
    """Send the browser to Reddit to connect the account."""
    # Generate state for CSRF protection
    state = secrets.token_urlsafe(32)
    request.session["oauth_state"] = state
    return RedirectResponse(reddit.authorize_url(_settings(), state), status_code=302)


@router.get("/callback")
def callback(request: Request):
    """Handle Reddit OAuth callback."""
    state = request.query_params.get("state")
    stored_state = request.session.pop("oauth_state", None)

    # No state at all must fail too: two Nones are equal.
    if not state or state != stored_state:
        flash(request, "Invalid state parameter. Please try again.", "error")
        return RedirectResponse("/", status_code=302)

    error = request.query_params.get("error")
    if error:
        flash(request, f"Reddit authorization failed: {error}", "error")
        return RedirectResponse("/", status_code=302)

    tokens = exchange_code_for_tokens(request.query_params.get("code") or "")
    if not tokens:
        flash(request, "Failed to get access token. Please try again.", "error")
        return RedirectResponse("/", status_code=302)

    user_info = get_reddit_user_info(tokens["access_token"])
    if not user_info:
        flash(request, "Failed to get user info from Reddit.", "error")
        return RedirectResponse("/", status_code=302)

    owner = store.find_user()
    if owner is not None and owner.reddit_id != user_info["id"]:
        # Every page reads the first account, so a second one would be stored and never shown.
        flash(
            request,
            f"This vault is connected to u/{owner.username}. "
            f"Sign in to Reddit as u/{owner.username} to reconnect.",
            "error",
        )
        return RedirectResponse("/", status_code=302)

    user, _ = store.upsert_user(
        user_info["id"],
        user_info["name"],
        tokens["access_token"],
        tokens.get("refresh_token"),
        datetime.now(UTC).replace(tzinfo=None)
        + timedelta(seconds=tokens["expires_in"]),
    )
    # sync imports this module for the token refresh: import it only when it is needed
    from . import sync  # pylint: disable=import-outside-toplevel,cyclic-import

    if sync.start("connect") is not False:
        flash(
            request, f"Connected u/{user.username}. Syncing your saved items now.", "ok"
        )
    else:
        flash(request, f"Connected u/{user.username}. A sync is already running.", "ok")
    return RedirectResponse("/", status_code=302)


def _settings() -> reddit.Settings:
    return reddit.Settings.from_mapping(runtime.config)


def exchange_code_for_tokens(code: str) -> dict | None:
    """Exchange authorization code for access and refresh tokens."""
    try:
        tokens = reddit.exchange_code(_settings(), code)
        # Reddit answers 200 with only an "error" for a code that is used or out of date
        if "access_token" in tokens:
            return tokens
        log.error("Token exchange failed: no token in the answer")
    except reddit.RedditAPIError as e:
        log.error("Token exchange failed: %s", e.status or "no answer")
    return None


def get_reddit_user_info(access_token: str) -> dict | None:
    """Get user identity from Reddit API."""
    try:
        return reddit.me(_settings(), access_token)
    except reddit.RedditAPIError as e:
        log.error("User info request failed: %s", e.status or "no answer")
    return None


def refresh_access_token(
    user: store.User, settings: reddit.Settings | None = None
) -> bool:
    """Refresh expired access token using refresh token."""
    if not user.refresh_token:
        return False

    try:
        tokens = reddit.refresh(settings or _settings(), user.refresh_token)
        store.save_tokens(
            user,
            tokens["access_token"],
            tokens["expires_in"],
            tokens.get("refresh_token"),
        )
        return True
    except (reddit.RedditAPIError, KeyError, TypeError) as e:
        status = getattr(e, "status", None)
        log.error("Token refresh failed: %s", status or "no answer")
    return False
