"""Pages. The cluster gateway signs the person in, so a page only needs the vault's one account;
Reddit is connected through ``/auth/login`` for tokens."""

from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from fieldkit import guard, pages
from fieldkit import reddit as reddit_links

from . import runtime, store, words
from .auth import flash
from .sync import sync_running, unsave_user_item

router = APIRouter(dependencies=[Depends(guard.same_origin)])
PER_PAGE = 20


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
    # A Reddit address on a page opens in the client the app is set to.
    # shortcut: the setting is read once a page and the opening address is made here, as
    # fieldkit's reddit.link makes it; use that again when it takes an already-read choice.
    default = reddit_links.client(runtime.db) == "standard"
    opener = runtime.common.link(reddit_links.PATH)

    def reddit_link(url: str) -> str:
        if default or not reddit_links.is_reddit(url):
            return url
        return f"{opener}?u={quote(url, safe='')}"

    context = {
        "reddit_link": reddit_link,
        "nav": nav,
        "user": user,
        "syncing": sync_running(),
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
    templates.env, "redditvault", [("saved", "Saved", "/"), ("runs", "Runs", "/runs")]
)
templates.env.globals["words"] = words


@router.get("/", response_class=HTMLResponse)
def index(
    request: Request, subreddit: str | None = None, page: int = 1, archived: int = 0
):
    """Home: the categories, and the saved items newest first."""
    user = store.find_user()
    if user is None:
        return render(request, "connect.html", "saved")
    show = bool(archived)
    found = store.items_page(user.id, subreddit, page, PER_PAGE, show)
    pg = pages.pager(page, PER_PAGE, found.total)
    if pg.page != found.page:  # the last item of a page was just archived
        found = store.items_page(user.id, subreddit, pg.page, PER_PAGE, show)
    return render(
        request,
        "index.html",
        "saved",
        last_failure=last_failure(),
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
    # A category whose every item is archived still exists; a name no item carries does not.
    if not total and name not in {
        c["name"] for c in store.category_counts(user.id, True)
    }:
        raise pages.not_found("Category not found", "Open Saved", "/")
    return render(
        request,
        "category.html",
        "saved",
        name=name,
        items=items,
        total=total,
        subreddits=[f"r/{s}" for s in subreddits],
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
