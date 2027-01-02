"""Pages. The cluster gateway signs the person in, so a page only needs the vault's one account;
Reddit is connected through ``/auth/login`` for tokens."""

from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from fieldkit import guard, images, pages
from fieldkit import reddit as reddit_links

from . import media, runtime, store, threads, words
from .auth import flash
from .sync import sync_running, unsave_user_item

router = APIRouter(dependencies=[Depends(guard.same_origin)])
PER_PAGE = 20
SEARCH_PAGE = 100
COPY_PAGE = 50  # top-level comments, each with everything below it


def last_failure() -> dict | None:
    """The most recent finished run's error, or None when it succeeded (or none ran yet).
    ``reconnect``: the error reads like Reddit refusing the stored token."""
    row = store.get_db().one(
        "SELECT status, error FROM runs WHERE status NOT IN ('running', 'interrupted')"
        " ORDER BY id DESC LIMIT 1"
    )
    if row is None or row["status"] != "failed":
        return None
    error = row["error"] or "no reason recorded"
    auth = any(w in error.lower() for w in ("token", "unauthor", "401", "403"))
    return {"error": error.rstrip("."), "reconnect": auth}


def back(target: str) -> str:
    """Where a form sends the browser afterwards: a path on this site, never another host."""
    ok = target.startswith("/") and not target.startswith(("//", "/\\"))
    return target if ok else "/"


def notices(request: Request) -> list[tuple[str, str]]:
    """The queued notices, once."""
    # The shared notices colour ok, warn and bad; a queued "error" is bad.
    return [
        ("bad" if kind == "error" else kind, text)
        for kind, text in request.session.pop("flash", [])
    ]


def render(request: Request, template: str, nav: str, **ctx):
    """One page on the shared base; queued notices show once."""
    user = store.find_user()
    # A Reddit address on a page opens in the client the app is set to, read once a page.
    chosen = reddit_links.client(runtime.db)
    syncing = sync_running()
    context = {
        "reddit_link": lambda url: reddit_links.link(
            runtime.db, runtime.common, url, chosen
        ),
        "nav": nav,
        "user": user,
        "syncing": syncing,
        "last_failure": last_failure() if user and not syncing else None,
        "copied": store.copied_threads(),
        "notices": notices(request),
        "version": runtime.common.version,
        # The shared links refuse a path with spaces, which a category name can have.
        "path": quote(request.url.path),
        "here": request.url.path
        + (f"?{request.url.query}" if request.url.query else ""),
    }
    return templates.TemplateResponse(request, template, context | ctx)


templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
pages.register(
    templates.env,
    "redditvault",
    [
        ("saved", "Saved", "/"),
        ("reports", "Reports", "/reports"),
        ("runs", "Runs", "/runs"),
        ("notifications", "Notifications", "/notifications"),
    ],
)
templates.env.globals.update(
    words=words, thread_id=store.thread_id, short_id=store.short_id
)


@router.get("/", response_class=HTMLResponse)
def index(
    request: Request,
    subreddit: str | None = None,
    archived: int = 0,
    q: str = "",
):
    """Home: the categories, and the saved items newest first."""
    q = q.strip()
    user = store.find_user()
    if user is None:
        return render(request, "connect.html", "saved")
    page = pages.page_number(request)
    show = bool(archived)
    found = store.items_page(user.id, subreddit, page, PER_PAGE, show, text=q)
    pg = pages.pager(page, PER_PAGE, found.total)
    if pg.page != found.page:  # the last item of a page was just archived
        found = store.items_page(user.id, subreddit, pg.page, PER_PAGE, show, text=q)
    return render(
        request,
        "index.html",
        "saved",
        to_copy=len(store.due_threads(user.id)),
        to_fetch=store.waiting_media(),
        categories=[  # linked chips for the shared macro
            {
                "text": c["name"],
                "href": f"/category/{quote(c['name'], safe='')}"
                + ("?archived=1" if show else ""),
                "count": c["count"],
            }
            for c in store.category_counts(user.id, show)
        ],
        subreddits=[  # (value, label) for the shared filter links: the 30 biggest
            (s["name"], f"r/{s['name']} {pages.count(s['count'], sep=True)}")
            for s in store.subreddit_counts(user.id, show)[:30]
        ],
        items=found.items,
        pg=pg,
        current_subreddit=subreddit,
        search=q,
        show_archived=show,
    )


@router.get("/unsaved", response_class=HTMLResponse)
def unsaved(request: Request):
    """Recently unsaved: the archived items, the latest unsaved first, each with the way back."""
    user = store.find_user()
    if user is None:
        return RedirectResponse("/", status_code=302)
    page = pages.page_number(request)
    found = store.unsaved_page(user.id, page, PER_PAGE)
    pg = pages.pager(page, PER_PAGE, found.total)
    if pg.page != found.page:  # the last item of a page was just saved again
        found = store.unsaved_page(user.id, pg.page, PER_PAGE)
    return render(request, "unsaved.html", "saved", items=found.items, pg=pg)


@router.get("/category/{name}", response_class=HTMLResponse)
def category(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    request: Request,
    name: str,
    type: str = "all",  # pylint: disable=redefined-builtin  # the query parameter's name
    status: str = "all",
    q: str = "",
    archived: int = 0,
):
    """One category, newest first."""
    q = q.strip()
    user = store.find_user()
    if user is None:
        return RedirectResponse("/", status_code=302)
    page = pages.page_number(request)

    def read(offset):
        return store.category_items(
            user.id, name, type, status, q, bool(archived), PER_PAGE, offset
        )

    total, found, items, subreddits = read((page - 1) * PER_PAGE)
    # A category whose every item is archived still exists; a name no item carries does not.
    if not total and name not in {
        c["name"] for c in store.category_counts(user.id, True)
    }:
        raise pages.not_found("Category not found", "Open Saved", "/")
    pg = pages.pager(page, PER_PAGE, found)
    if pg.page != page:  # the last item of a page was just archived or reviewed
        items = read(pg.offset)[2]
    return render(
        request,
        "category.html",
        "saved",
        name=name,
        items=items,
        pg=pg,
        total=total,
        subreddits=[f"r/{s}" for s in subreddits],
        filter_type=type,
        filter_status=status,
        search=q,
        show_archived=bool(archived),
    )


@router.get("/search", response_class=HTMLResponse)
def search(request: Request, q: str = "", archived: int = 0):
    """Search across all items."""
    user = store.find_user()
    if user is None:
        return RedirectResponse("/", status_code=302)
    query = q.strip()
    page = pages.page_number(request)

    def read(offset):
        return store.search_items(
            user.id, query, limit=SEARCH_PAGE, archived=bool(archived), offset=offset
        )

    total, items = read((page - 1) * SEARCH_PAGE) if query else (0, [])
    pg = pages.pager(page, SEARCH_PAGE, total)
    if query and pg.page != page:  # the last live item on this page was archived
        _, items = read(pg.offset)
    filters = {"q": q, "archived": "1" if archived else None}
    return render(
        request,
        "search.html",
        "saved",
        items=items,
        query=query,
        pg=pg,
        filters=filters,
        here=pages.href("/search", filters, page=pg.page if pg.page > 1 else None),
        show_archived=bool(archived),
    )


@router.get("/item/{item_id}/copy", response_class=HTMLResponse)
def saved_copy(request: Request, item_id: str):
    """The vault's own copy of the thread an item belongs to."""
    user = store.find_user()
    if user is None:
        return RedirectResponse("/", status_code=302)
    item = store.get_item(user.id, item_id)
    thread = item and store.thread_id(item)
    row = store.get_thread(thread) if thread else None
    copy = threads.load(thread) if thread else None
    if item is None or row is None or copy is None:
        raise pages.not_found(words.NO_COPY, "Open Saved", "/")
    under = threads.replies(copy)
    tops = under.get("", [])
    pg = pages.pager(pages.page_number(request), COPY_PAGE, len(tops))
    saved_page = None  # the page of the conversation a saved comment is on
    own_id = store.short_id(item) if item.item_type == "comment" else ""
    if own_id in copy["comments"]:
        top = threads.top_of(copy, own_id)
        at = next(n for n, c in enumerate(tops) if c["id"] == top)
        saved_page = at // COPY_PAGE + 1
    shown = list(threads.rows(tops[pg.offset : pg.offset + COPY_PAGE], under))
    mine = copy["comments"].get(own_id)  # shown above, whichever page it is on
    inside = {
        f"t1_{c['id']}": list(media.of(c)) for c in (*(c for _, c in shown), mine) if c
    }
    inside[f"t3_{copy['post'].get('id')}"] = list(media.of(copy["post"]))
    return render(
        request,
        "copy.html",
        "saved",
        item=item,
        row=row,
        post=copy["post"],
        rows=shown,
        inside=inside,
        files=store.media_files([i for ids in inside.values() for i in ids]),
        pg=pg,
        saved_page=saved_page,
        prose=threads.prose,
        written=threads.when,
    )


@router.get("/media/{name}")
def media_file(request: Request, name: str):
    """A picture or video the vault holds; the player asks for a video in parts."""
    media_id, _, ending = name.rpartition(".")
    if store.media_files([media_id]).get(media_id) != name:
        raise HTTPException(404)
    return images.response(
        request,
        media.folder() / name,
        immutable=True,
        media_type=media.KINDS[f".{ending}"],
    )


def _owner() -> store.User:
    user = store.find_user()
    if user is None:
        raise HTTPException(409, "Connect Reddit first")
    return user


@router.post("/item/{item_id}/review")
def review(
    request: Request,
    item_id: str,
    seen: bool = Form(),
    next: str = Form("/"),  # pylint: disable=redefined-builtin
):
    """Flip an item between reviewed and not, from the state the page showed (``seen``)."""
    done = store.set_reviewed(_owner().id, item_id, seen)
    if done is None:
        raise pages.not_found("Item not found", "Open Saved", "/")
    if not done:
        flash(request, words.CHANGED, "error")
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
        flash(request, words.unsave_failed(result["error"]), "error")
    else:
        flash(request, words.UNSAVED, "ok")
    return RedirectResponse(back(next), status_code=303)


@router.post("/item/{item_id}/save")
def save_again(
    request: Request,
    item_id: str,
    next: str = Form("/"),  # pylint: disable=redefined-builtin
):
    """Save an archived item on Reddit again; it leaves the archive."""
    result = unsave_user_item(_owner().id, item_id, seen=True, save=True)
    if "error" in result:
        flash(request, words.save_failed(result["error"]), "error")
    else:
        flash(request, words.SAVED_AGAIN, "ok")
    return RedirectResponse(back(next), status_code=303)
