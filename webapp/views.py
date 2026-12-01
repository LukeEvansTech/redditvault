"""Pages. The cluster gateway signs the person in, so a page only needs the vault's one account;
Reddit is connected through ``/auth/login`` for tokens."""

import os
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from . import store
from .api_auth import browser_guard, generate_api_key
from .auth import flash
from .sync import start_sync, sync_running, unsave_user_item

router = APIRouter(dependencies=[Depends(browser_guard)])
PER_PAGE = 20


def ago(stamp: datetime | None) -> str:
    """A UTC time as 'just now', '5 min ago', '3 h ago' or '4 days ago'."""
    if not stamp:
        return "never"
    mins = int((datetime.utcnow() - stamp).total_seconds() // 60)
    if mins < 1:
        return "just now"
    if mins < 60:
        return f"{mins} min ago"
    if mins < 60 * 36:
        return f"{mins // 60} h ago"
    return f"{mins // 1440} days ago"


def last_failure() -> dict | None:
    """The most recent finished run's error, or None when it succeeded (or none ran yet)."""
    row = store.get_db().one(
        "SELECT status, error FROM runs WHERE status NOT IN ('running', 'interrupted')"
        " ORDER BY id DESC LIMIT 1"
    )
    if row is None or row["status"] != "failed":
        return None
    error = row["error"] or "no reason recorded"
    auth = any(w in error.lower() for w in ("token", "unauthor", "401", "403"))
    return {"error": error.rstrip("."), "reconnect": auth}


def href(request: Request, **params) -> str:
    """This page's path with some query parameters set; None removes one."""
    query = {k: v for k, v in request.query_params.items() if k not in params}
    query.update({k: v for k, v in params.items() if v is not None})
    return request.url.path + ("?" + urlencode(query) if query else "")


def back(target: str) -> str:
    """Where a form sends the browser afterwards: a path on this site, never another host."""
    ok = target.startswith("/") and not target.startswith(("//", "/\\"))
    return target if ok else "/"


def render(request: Request, template: str, nav: str, **ctx):
    """One page on the shared base; queued notices show once."""
    notices = request.session.pop("flash", [])
    user = store.find_user()
    context = {
        "nav": nav,
        "user": user,
        "syncing": sync_running(),
        "notices": notices,
        "version": os.environ.get("APP_VERSION", "dev"),
        "href": lambda **p: href(request, **p),
        "here": request.url.path
        + (f"?{request.url.query}" if request.url.query else ""),
    }
    return templates.TemplateResponse(request, template, context | ctx)


templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters["ago"] = ago


@router.get("/", response_class=HTMLResponse)
def index(
    request: Request, subreddit: str | None = None, page: int = 1, archived: int = 0
):
    """Home: the categories, and the saved items newest first."""
    user = store.find_user()
    if user is None:
        return render(request, "connect.html", "saved")
    show = bool(archived)
    pagination = store.items_page(user.id, subreddit, page, PER_PAGE, show)
    if (
        pagination.page > pagination.pages > 0
    ):  # the last item of a page was just archived
        pagination = store.items_page(
            user.id, subreddit, pagination.pages, PER_PAGE, show
        )
    return render(
        request,
        "index.html",
        "saved",
        last_failure=last_failure(),
        categories=store.category_counts(user.id, show),
        subreddits=store.subreddit_counts(user.id, show),
        pagination=pagination,
        current_subreddit=subreddit,
        show_archived=show,
    )


@router.get("/category/{name}", response_class=HTMLResponse)
def category(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    request: Request,
    name: str,
    type: str = "all",  # pylint: disable=redefined-builtin  # the query parameter's name
    status: str = "all",
    q: str = "",
    archived: int = 0,
):
    """One category, all items."""
    user = store.find_user()
    if user is None:
        return RedirectResponse("/", status_code=302)
    total, items, subreddits = store.category_items(
        user.id, name, type, status, q.lower(), bool(archived)
    )
    return render(
        request,
        "category.html",
        "saved",
        name=name,
        items=items,
        total=total,
        subreddits=subreddits,
        filter_type=type,
        filter_status=status,
        search=q.lower(),
        show_archived=bool(archived),
    )


@router.get("/search", response_class=HTMLResponse)
def search(request: Request, q: str = "", archived: int = 0):
    """Search across all items."""
    user = store.find_user()
    if user is None:
        return RedirectResponse("/", status_code=302)
    query = q.lower()
    total, items = (
        store.search_items(user.id, query, archived=bool(archived))
        if query
        else (0, [])
    )
    return render(
        request,
        "search.html",
        "saved",
        items=items,
        query=query,
        total=total,
        show_archived=bool(archived),
    )


def _owner() -> store.User:
    user = store.find_user()
    if user is None:
        raise HTTPException(409, "Connect Reddit first")
    return user


@router.post("/item/{item_id}/review")
def review(item_id: str, next: str = Form("/")):  # pylint: disable=redefined-builtin
    """Flip an item between reviewed and not."""
    user = _owner()
    item = store.get_item(user.id, item_id)
    if item is None:
        raise HTTPException(404)
    store.set_state(user.id, item_id, {"reviewed": not item.reviewed})
    return RedirectResponse(back(next), status_code=303)


@router.post("/item/{item_id}/unsave")
def unsave(
    request: Request,
    item_id: str,
    next: str = Form("/"),  # pylint: disable=redefined-builtin
):
    """Unsave on Reddit; the row stays here, archived."""
    result = unsave_user_item(_owner().id, item_id)
    if "error" in result:
        flash(request, f"Unsave failed: {result['error']}", "error")
    else:
        flash(request, "Unsaved on Reddit. Kept here as archived.", "ok")
    return RedirectResponse(back(next), status_code=303)


@router.post("/sync")
def sync(request: Request):
    """Sync now: the same incremental sync the daily job runs, started in the background."""
    user = _owner()
    if start_sync(user):
        flash(request, "Sync started. This page updates when it finishes.", "ok")
    else:
        flash(request, "A sync is already running.", "info")
    return RedirectResponse("/", status_code=303)


@router.get("/settings/api-keys", response_class=HTMLResponse)
def api_keys_page(request: Request):
    """The API keys the sync job and scripts use."""
    user = store.find_user()
    if user is None:
        return RedirectResponse("/", status_code=302)
    return render(
        request,
        "api_keys.html",
        "keys",
        keys=store.list_api_keys(user.id),
        new_key=None,
    )


@router.post("/settings/api-keys", response_class=HTMLResponse)
def create_key(request: Request, name: str = Form("")):
    """Make a key and show it once on the page that answers."""
    user = _owner()
    if not name.strip():
        flash(request, "Give the key a name.", "error")
        return RedirectResponse("/settings/api-keys", status_code=303)
    raw_key, key_hash = generate_api_key()
    store.create_api_key(user.id, key_hash, name.strip())
    return render(
        request,
        "api_keys.html",
        "keys",
        keys=store.list_api_keys(user.id),
        new_key=raw_key,
    )


@router.post("/settings/api-keys/{key_id}/revoke")
def revoke_key(request: Request, key_id: int):
    """Revoke a key."""
    if not store.revoke_api_key(_owner().id, key_id):
        raise HTTPException(404)
    flash(request, "Key revoked.", "ok")
    return RedirectResponse("/settings/api-keys", status_code=303)
