"""The browser guard every page route sits behind."""

from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from . import runtime


def _hostname(host: str) -> str:
    """A Host header's name, lower case, without port or brackets."""
    return (urlsplit("//" + host.strip()).hostname or "").lower()


def allowed_hosts() -> set[str]:
    """ALLOWED_HOSTS if set; otherwise localhost and the redirect URI's host, which is the
    public host in the cluster."""
    configured = runtime.config.get("ALLOWED_HOSTS") or ""
    if configured.strip():
        return {_hostname(h) for h in configured.split(",") if h.strip()}
    redirect = urlsplit(runtime.config.get("REDDIT_REDIRECT_URI") or "").hostname
    return {"localhost", "127.0.0.1", "::1"} | (
        {redirect.lower()} if redirect else set()
    )


def browser_guard(request: Request) -> None:
    """For every page route. The host must be one of ours, or a hostile name
    that resolves here (DNS rebinding) could read the vault. Then a mutation must not come
    from another site: the routes carry no session or token (the gateway signs the person
    in), so the browser's own headers are the check. A request with neither header (curl)
    passes. Host is the request's own, because the app does not trust X-Forwarded-Host.
    """
    host = request.headers.get("host")
    if not host or _hostname(host) not in allowed_hosts():
        raise HTTPException(400, "Unknown host")
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    site = request.headers.get("sec-fetch-site")
    origin = request.headers.get("origin")
    if site == "cross-site":
        raise HTTPException(403, "Cross-site request refused")
    if origin is not None and urlsplit(origin).netloc != host:
        raise HTTPException(403, "Cross-origin request refused")
    if site == "same-site" and origin is None:  # cannot tell which host sent it
        raise HTTPException(403, "Cross-origin request refused")
