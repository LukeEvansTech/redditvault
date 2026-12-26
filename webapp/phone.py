"""The JSON a phone app reads, under /api/v1: the pages' queries, writes and words. No sign-in
here; the gateway checks the phone's token before a request arrives. Connecting Reddit stays on
the website."""

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from fieldkit import api, guard
from pydantic import BaseModel, ConfigDict, StrictBool

from . import store, threads, words
from .categories import get_all_categories
from .sync import start, sync_running, unsave_user_item
from .views import last_failure

router = APIRouter(prefix="/api/v1", dependencies=[Depends(guard.same_origin)])
MAX_QUERY = 200


class Seen(BaseModel):
    """A write's body: the state the phone showed when the person pressed the button."""

    model_config = ConfigDict(extra="forbid")
    seen: StrictBool


def _iso(stamp: datetime | None) -> str | None:
    # The store keeps naive UTC; api.iso would read a naive time as local.
    return api.iso(stamp.replace(tzinfo=UTC)) if stamp else None


def _owner() -> store.User:
    user = store.find_user()
    if user is None:
        raise api.Problem(422, words.CONNECT_FIRST)
    return user


def _only(request: Request, *keys: str) -> None:
    """Refuse a parameter this route does not apply, rather than answer as if it did."""
    for key in request.query_params:
        if key not in (*keys, "page"):
            raise api.Problem(400, f"{key} is not a filter here: use {', '.join(keys)}")


def _choice(request: Request, key: str, known: dict[str, str], default: str) -> str:
    value = request.query_params.get(key, default)
    if value not in known:
        raise api.Problem(400, f"{key} must be one of: {', '.join(known)}")
    return value


def _archived(request: Request) -> bool:
    return _choice(request, "archived", words.ARCHIVED, "0") == "1"


def _subreddit(request: Request, user: store.User) -> str | None:
    sub = request.query_params.get("subreddit") or None
    if sub is not None and sub not in {
        s["name"] for s in store.subreddit_counts(user.id, True)
    }:
        raise api.Problem(400, "subreddit must be one the vault holds")
    return sub


def _query(request: Request, required: bool) -> str:
    text = request.query_params.get("q", "").strip()
    if len(text) > MAX_QUERY or (required and not text):
        raise api.Problem(400, f"q must be 1 to {MAX_QUERY} characters")
    return text


def card(item: Any, full: bool = False) -> dict[str, Any]:
    """An item as the pages list it; ``full`` adds its whole text."""
    archived = bool(item.archived)
    out = {
        "id": item.reddit_id,
        "kind": item.item_type,
        "kind_label": words.kind(item),
        "kind_tone": words.KIND_TONE,
        "subreddit": item.subreddit,
        "subreddit_label": f"r/{item.subreddit}",
        "category": item.category,
        "title": words.title(item),
        "excerpt": words.excerpt(item),
        "author_text": words.author(item),
        "created_at": _iso(item.created_utc),
        "score": item.score,
        "score_text": words.points(item),
        "permalink": item.permalink,
        "permalink_label": words.OPEN,
        "notes": item.notes or None,
        "reviewed": bool(item.reviewed),
        "reviewed_label": words.REVIEWED_BADGE if item.reviewed else None,
        "reviewed_tone": words.REVIEWED_TONE if item.reviewed else None,
        "archived": archived,
        "archived_label": words.ARCHIVED_BADGE if archived else None,
        "archived_tone": words.ARCHIVED_TONE if archived else None,
        "labels": words.ITEM_LABELS,
        "review_action": words.review_action(item),
        "unsave_action": None if archived else words.UNSAVE,
        "unsave_ask": None if archived else words.UNSAVE_ASK,
        "save_action": words.SAVE_AGAIN if archived else None,
    }
    if full:
        out["text"] = threads.own_text(item)
        out["synced_at"] = _iso(item.synced_at)
    return out


@router.get("/home")
def home() -> dict[str, Any]:
    """The home page's figures, the account and its last sync."""
    user = store.find_user()
    syncing = sync_running()
    # Before Reddit is connected: the same keys, empty, and the connect page's words.
    counts = (
        store.user_counts(user.id)
        if user
        else {"items": 0, "unreviewed": 0, "archived": 0}
    )
    failed = last_failure() if user and not syncing else None
    synced = user.last_sync_at if user else None
    return {
        "account": (
            {"username": user.username, "label": f"u/{user.username}"} if user else None
        ),
        "connect_text": None if user else words.CONNECT,
        "connect_title": None if user else words.CONNECT_TITLE,
        "connect_first_text": None if user else words.CONNECT_FIRST,
        "syncing": syncing,
        "syncing_label": words.SYNCING if syncing else None,
        "sync_action": words.SYNC_NOW if user and not syncing else None,
        "last_sync_at": _iso(synced),
        "last_sync_label": words.NEVER if user and not synced else None,
        "last_sync_tone": words.sync_tone(synced, failed, syncing) if user else None,
        "labels": {"last_sync": words.LAST_SUCCESS if failed else words.LAST_SYNC},
        "last_failure_text": words.failure(failed["error"]) if failed else None,
        "reconnect_text": words.RECONNECT if failed and failed["reconnect"] else None,
        "items": counts["items"],
        "items_text": words.items_text(counts["items"], False),
        "unreviewed": counts["unreviewed"],
        "unreviewed_text": words.unreviewed_text(counts["unreviewed"]),
        "archived": counts["archived"],
        "archived_text": words.archived_text(counts["archived"]),
    }


@router.get("/filters")
def filters(request: Request) -> dict[str, Any]:
    """Every filter's choices with their words, and counts as the home page shows them."""
    _only(request, "archived")
    user, archived = _owner(), _archived(request)
    cats = store.category_counts(user.id, archived)
    return {
        "all_label": words.ALL,
        "categories": [
            {"value": c["name"], "label": c["name"], "count": c["count"]} for c in cats
        ],
        "no_categories_text": None if cats else words.no_categories(sync_running()),
        "subreddits": [
            {"value": s["name"], "label": f"r/{s['name']}", "count": s["count"]}
            for s in store.subreddit_counts(user.id, archived)
        ],
        "kinds": [{"value": k, "label": v} for k, v in words.KINDS.items()],
        "statuses": [{"value": k, "label": v} for k, v in words.STATUSES.items()],
        "archived": [{"value": k, "label": v} for k, v in words.ARCHIVED.items()],
        "defaults": {"kind": "all", "status": "all", "archived": "0"},
        "labels": words.FILTER_LABELS,
    }


@router.get("/items")
def items(request: Request) -> dict[str, Any]:
    """The home list, newest first: one subreddit or all, and the category page's type and
    status filters."""
    _only(request, "archived", "subreddit", "kind", "status")
    user, archived = _owner(), _archived(request)
    sub = _subreddit(request, user)
    kind = _choice(request, "kind", words.KINDS, "all")
    status = _choice(request, "status", words.STATUSES, "all")
    page = api.page_number(request)
    found = store.items_page(user.id, sub, page, api.PER_PAGE, archived, kind, status)
    out = api.paged([card(i) for i in found.items], page, found.total, api.PER_PAGE)
    out["count_text"] = words.items_text(found.total, archived)
    filtered = (kind, status) != ("all", "all")
    out["empty_text"] = None
    if not found.total:
        out["empty_text"] = (
            words.NO_MATCH
            if filtered
            else words.nothing_saved(archived, sync_running())
        )
    return out


@router.get("/categories/{name}")
def category(name: str, request: Request) -> dict[str, Any]:
    """One category, with the category page's type, status, text and archived filters."""
    _only(request, "archived", "kind", "status", "q")
    user, archived = _owner(), _archived(request)
    kind = _choice(request, "kind", words.KINDS, "all")
    status = _choice(request, "status", words.STATUSES, "all")
    text = _query(request, required=False)
    page = api.page_number(request)
    known = set(get_all_categories()) | {
        c["name"] for c in store.category_counts(user.id, True)
    }
    if name not in known:
        raise api.Problem(404, "No such category.")
    total, rows, subs = store.category_items(
        user.id, name, kind, status, text, archived
    )
    # shortcut: the category query reads every match and the page is cut here; fine for one
    # person's saves, give category_items a LIMIT if a category grows past a few thousand.
    first, end = (page - 1) * api.PER_PAGE, page * api.PER_PAGE
    out = api.paged(
        [card(i) for i in rows[first:end]],
        page,
        len(rows),
        api.PER_PAGE,
    )
    out["name"] = name
    out["count_text"] = words.category_text(len(rows), total)
    filtered = (kind, status) != ("all", "all")
    empty = words.no_results(text, archived, filtered) if text else words.NO_MATCH
    out["empty_text"] = None if rows else empty
    out["subreddits"] = [{"value": s, "label": f"r/{s}"} for s in subs]
    return out


@router.get("/search")
def search(request: Request) -> dict[str, Any]:
    """Search what the lists show and an item's whole text, newest first; optionally in one subreddit. Like the
    page's search it has no type or status filter, so those are refused."""
    _only(request, "archived", "q", "subreddit")
    user, archived = _owner(), _archived(request)
    text = _query(request, required=True)
    sub = _subreddit(request, user)
    page = api.page_number(request)
    total, rows = store.search_items(
        user.id, text, api.PER_PAGE, archived, (page - 1) * api.PER_PAGE, sub
    )
    out = api.paged([card(i) for i in rows], page, total, api.PER_PAGE)
    out["count_text"] = words.search_text(total, text)
    out["empty_text"] = None if total else words.no_results(text, archived, bool(sub))
    return out


@router.get("/unsaved")
def unsaved(request: Request) -> dict[str, Any]:
    """Recently unsaved: the archived items, the latest unsaved first, each with the way back."""
    user, page = _owner(), api.page_number(request)
    found = store.unsaved_page(user.id, page, api.PER_PAGE)
    out = api.paged([card(i) for i in found.items], page, found.total, api.PER_PAGE)
    out["title"] = words.RECENTLY_UNSAVED
    out["count_text"] = words.archived_text(found.total)
    out["empty_text"] = None if found.total else words.NOTHING_UNSAVED
    return out


def _item(user: store.User, item_id: str) -> Any:
    item = store.get_item(user.id, item_id)
    if item is None:
        raise api.Problem(404, words.NO_ITEM)
    return item


@router.get("/items/{item_id}")
def one_item(item_id: str) -> dict[str, Any]:
    """One item, with its whole text."""
    return card(_item(_owner(), item_id), full=True)


@router.post("/items/{item_id}/review")
def review(item_id: str, body: Seen) -> dict[str, Any]:
    """Flip reviewed, from the value the phone showed: the page form's write."""
    user = _owner()
    done = store.set_reviewed(user.id, item_id, body.seen)
    if done is None:
        raise api.Problem(404, words.NO_ITEM)
    if not done:
        current = bool(_item(user, item_id).reviewed)
        raise api.Problem(409, words.CHANGED, current=current)
    return card(_item(user, item_id), full=True)


@router.post("/items/{item_id}/save")
def save_again(item_id: str, body: Seen) -> dict[str, Any]:
    """Save an archived item on Reddit again: the way back from an unsave."""
    return _saved(item_id, body, save=True)


@router.post("/items/{item_id}/unsave")
def unsave(item_id: str, body: Seen) -> dict[str, Any]:
    """Unsave on Reddit and archive here: the page form's write. ``seen`` is archived."""
    return _saved(item_id, body, save=False)


def _saved(item_id: str, body: Seen, save: bool) -> dict[str, Any]:
    user = _owner()
    result = unsave_user_item(user.id, item_id, body.seen, save)
    if "error" in result:
        status = result["status"]
        if status == 404:
            raise api.Problem(404, words.NO_ITEM)
        if status == 409:
            raise api.Problem(409, result["error"], current=result["current"])
        if status == 422:
            raise api.Problem(422, result["error"])
        failed = words.save_failed if save else words.unsave_failed
        raise api.Problem(502, failed(result["error"]))
    message = words.SAVED_AGAIN if save else words.UNSAVED
    return {"message": message, "item": card(_item(user, item_id), full=True)}


@router.post("/sync", status_code=202)
def sync_now() -> Any:
    """Sync now: the page's button. Refused while a sync runs."""
    _owner()
    if start() is False:
        return api.problem(422, words.SYNC_RUNNING)
    return JSONResponse({"message": words.SYNC_STARTED}, status_code=202)
