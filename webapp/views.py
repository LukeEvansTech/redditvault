"""Web view routes for browsing Reddit saved items."""

from flask import Blueprint, render_template, request
from flask_login import login_required, current_user
from . import store

views_bp = Blueprint("views", __name__)


@views_bp.route("/")
def index():
    """Home page with paginated recent items and subreddit nav."""
    if not current_user.is_authenticated:
        return render_template("login.html")

    PER_PAGE = 20

    page = request.args.get("page", 1, type=int)
    current_subreddit = request.args.get("subreddit", None)

    subreddits = store.subreddit_counts(current_user.id)
    pagination = store.items_page(current_user.id, current_subreddit, page, PER_PAGE)

    return render_template(
        "index.html",
        items=pagination.items,
        pagination=pagination,
        subreddits=subreddits,
        current_subreddit=current_subreddit,
        total=pagination.total,
    )


@views_bp.route("/category/<name>")
@login_required
def category(name):
    """View items in a category."""
    filter_type = request.args.get("type", "all")
    filter_status = request.args.get("status", "all")
    search = request.args.get("q", "").lower()

    total, items, subreddits = store.category_items(
        current_user.id, name, filter_type, filter_status, search
    )

    return render_template(
        "category.html",
        name=name,
        items=items,
        total=total,
        subreddits=subreddits,
        filter_type=filter_type,
        filter_status=filter_status,
        search=search,
    )


@views_bp.route("/search")
@login_required
def search():
    """Search across all items."""
    query_str = request.args.get("q", "").lower()

    if not query_str:
        return render_template("search.html", items=[], query="", total=0)

    total, items = store.search_items(current_user.id, query_str)

    return render_template("search.html", items=items, query=query_str, total=total)
