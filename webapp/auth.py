"""Reddit OAuth2 authentication routes."""

import secrets
from datetime import UTC, datetime, timedelta

from flask import Blueprint, current_app, flash, redirect, request, session
from flask_login import current_user, login_required, login_user, logout_user

from . import reddit, store

auth_bp = Blueprint("auth", __name__, url_prefix="/auth")


@auth_bp.route("/login")
def login():
    """Initiate Reddit OAuth flow."""
    if current_user.is_authenticated:
        return redirect("/")

    # Generate state for CSRF protection
    state = secrets.token_urlsafe(32)
    session["oauth_state"] = state

    auth_url = reddit.authorize_url(_settings(), state)
    return redirect(auth_url)


@auth_bp.route("/callback")
def callback():
    """Handle Reddit OAuth callback."""
    # Verify state
    state = request.args.get("state")
    stored_state = session.pop("oauth_state", None)

    if state != stored_state:
        flash("Invalid state parameter. Please try again.", "error")
        return redirect("/")

    # Check for errors
    error = request.args.get("error")
    if error:
        flash(f"Reddit authorization failed: {error}", "error")
        return redirect("/")

    # Exchange code for tokens
    code = request.args.get("code")
    tokens = exchange_code_for_tokens(code)

    if not tokens:
        flash("Failed to get access token. Please try again.", "error")
        return redirect("/")

    # Get user identity from Reddit
    user_info = get_reddit_user_info(tokens["access_token"])

    if not user_info:
        flash("Failed to get user info from Reddit.", "error")
        return redirect("/")

    # Find or create user
    user, is_new_user = store.upsert_user(
        user_info["id"],
        user_info["name"],
        tokens["access_token"],
        tokens.get("refresh_token"),
        datetime.now(UTC).replace(tzinfo=None)
        + timedelta(seconds=tokens["expires_in"]),
    )

    # Log in user
    login_user(user, remember=True)

    if is_new_user:
        flash(
            f"Welcome, u/{user.username}! Starting to sync your saved items...",
            "success",
        )
    else:
        flash(f"Welcome back, u/{user.username}!", "success")

    return redirect("/")


@auth_bp.route("/logout")
@login_required
def logout():
    """Log out user."""
    logout_user()
    flash("You have been logged out.", "info")
    return redirect("/")


def _settings() -> reddit.Settings:
    return reddit.Settings.from_mapping(current_app.config)


def exchange_code_for_tokens(code: str) -> dict | None:
    """Exchange authorization code for access and refresh tokens."""
    try:
        return reddit.exchange_code(_settings(), code)
    except reddit.RedditAPIError as e:
        current_app.logger.error("Token exchange failed: %s", e.status or "no answer")
    return None


def get_reddit_user_info(access_token: str) -> dict | None:
    """Get user identity from Reddit API."""
    try:
        return reddit.me(_settings(), access_token)
    except reddit.RedditAPIError as e:
        current_app.logger.error(
            "User info request failed: %s", e.status or "no answer"
        )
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
        current_app.logger.error("Token refresh failed: %s", status or "no answer")
    return False
