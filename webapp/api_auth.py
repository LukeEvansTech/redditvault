"""API key authentication for programmatic access."""

import hashlib
import secrets
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from . import store


def generate_api_key() -> tuple[str, str]:
    """Generate a new API key.

    Returns:
        Tuple of (raw_key, key_hash). Raw key is shown once at creation.
    """
    raw_key = secrets.token_hex(32)
    key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
    return raw_key, key_hash


def verify_api_key(raw_key: str) -> store.User | None:
    """Verify an API key and return the associated user.

    Returns:
        User instance if valid, None otherwise.
    """
    key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
    return store.user_for_key(key_hash)


class ApiError(Exception):
    """An API answer that is an error: the body is ``{"error": message}``."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def api_user(request: Request) -> store.User:
    """The user a request's API key belongs to: ``Authorization: Bearer`` or ``X-API-Key``.
    The browser has no key; the cluster gateway signs it in and it uses the pages instead.
    """
    api_key = None
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        api_key = auth_header[7:]
    if not api_key:
        api_key = request.headers.get("X-API-Key")
    if not api_key:
        raise ApiError(401, "Authentication required")
    user = verify_api_key(api_key)
    if not user:
        raise ApiError(401, "Invalid API key")
    return user


def same_origin(request: Request) -> None:
    """Refuse a browser mutation that another site's page sent. The routes carry no session
    or token (the gateway signs the person in), so the browser's own headers are the check.
    A request with neither header (curl) passes. Host is taken as the request's, because the
    app does not trust X-Forwarded-Host."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    site = request.headers.get("sec-fetch-site")
    origin = request.headers.get("origin")
    if site == "cross-site":
        raise HTTPException(403, "Cross-site request refused")
    if origin is not None and urlsplit(origin).netloc != request.headers.get("host"):
        raise HTTPException(403, "Cross-origin request refused")
    if site == "same-site" and origin is None:  # cannot tell which host sent it
        raise HTTPException(403, "Cross-origin request refused")
