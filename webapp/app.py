#!/usr/bin/env python3
"""Web UI for browsing Reddit saved items."""

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import replace

from fastapi import FastAPI
from fieldkit import api, design, guard, metrics, pages
from fieldkit import reddit as reddit_links
from fieldkit import reports as fk_reports
from fieldkit import runs, scheduler
from fieldkit.config import Common
from starlette.middleware.sessions import SessionMiddleware

from . import auth, phone, reports, runtime, store, sync, views, words
from .config import Config
from .ledger import open_ledger
from .store import db_path, item_counts, open_db


class VaultApp(FastAPI):
    """The FastAPI app with the settings shared by the web and sync code."""

    config: dict


log = logging.getLogger(__name__)


def _start_schedule(settings: dict):
    """The daily sync, and a catch-up when a restart cost today's. None when switched off."""
    if not settings.get("SCHEDULER", False):
        return None
    expr, tz = settings["SYNC_SCHEDULE"], settings["SYNC_TIMEZONE"]
    ledger = open_ledger()
    # Waits for a sync someone started by hand, instead of losing the scheduled one.
    handle = scheduler.start(
        expr,
        tz,
        lambda: runs.scheduled(
            ledger, runtime.common, expr, sync.scheduled_sync, "sync"
        ),
        "sync",
    )
    if store.find_user() and scheduler.missed(expr, tz, runs.last_started(ledger)):
        log.info("Catching up the sync a restart cost")
        sync.start("start")
    return handle


def create_app(config_class=Config) -> VaultApp:
    """Application factory."""
    settings = {k: getattr(config_class, k) for k in dir(config_class) if k.isupper()}
    runtime.config = settings
    runtime.db = open_db(settings["DATABASE_URI"], str(runtime.INSTANCE_PATH))
    # What every app in the family reads (the version among them); the file stays DATABASE_URL's.
    common = Common.load(
        "REDDITVAULT",
        db_path=db_path(settings["DATABASE_URI"], str(runtime.INSTANCE_PATH)),
    )
    # fieldkit reads REDDITVAULT_TZ alone; the schedule also takes TZ, and its wait must match it.
    common = replace(common, timezone=settings.get("SYNC_TIMEZONE", "UTC"))
    runtime.common = common

    @asynccontextmanager
    async def lifespan(_app):
        # Database and lock work: off the event loop.
        handle = await asyncio.to_thread(_start_schedule, settings)
        try:
            yield
        finally:
            if handle:
                handle.stop()

    app = VaultApp(
        title="redditvault",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.config = settings
    app.state.db = runtime.db
    # Sign-in is the gateway's job: the app checks the Host. The redirect address's host is always
    # allowed, because Reddit sends the person back to it.
    # With neither set the app still answers this machine's own names only, never any host.
    hosts = guard.allowed_hosts(
        settings.get("ALLOWED_HOSTS", ""), settings.get("REDDIT_REDIRECT_URI", "")
    )
    app.add_middleware(guard.HostGuard, hosts=hosts or frozenset())
    # The session only carries the short OAuth state and queued notices.
    app.add_middleware(SessionMiddleware, secret_key=settings["SECRET_KEY"])
    design.mount(app)
    pages.errors(app, views.templates, version=common.version)

    app.include_router(auth.router)
    app.include_router(views.router)
    app.include_router(phone.router)

    def runs_context(request):
        return {
            "nav": "runs",
            "notices": views.notices(request),
            "version": common.version,
            "run_codes": {sync.NOT_CONNECTED: ("warn", words.NOT_CONNECTED)},
        }

    pages.runs_page(
        app,
        views.templates,
        db=runtime.db,
        items=("item", "items"),
        # the page says what the top bar and the phone say: "Sync now", "Last sync"
        noun="sync",
        doing="Syncing",
        schedule=(
            settings["SYNC_SCHEDULE"] if settings.get("SCHEDULER", False) else None
        ),
        tz=settings.get("SYNC_TIMEZONE", "UTC"),
        context=runs_context,
    )
    pages.run_now(app, start=sync.start)
    # The alerts a failed sync sent, as the phone's Notifications screen lists them.
    pages.notifications_page(
        app,
        views.templates,
        db=runtime.db,
        context=lambda request: {
            "nav": "notifications",
            "notices": views.notices(request),
            "version": common.version,
        },
    )
    # Figures about the vault, and the same sections for the phone.
    fk_reports.mount(
        app,
        views.templates,
        build=reports.build,
        db=runtime.db,
        context=lambda request: {
            "nav": "reports",
            "notices": views.notices(request),
            "version": common.version,
        },
    )
    # Which client a Reddit link on a page opens in: the setting and the opening page.
    reddit_links.mount(app, views.templates, db=runtime.db, version=common.version)

    # No sign-in here: a Prometheus scraper and a kubelet probe have no session.
    metrics.mount(
        app,
        "redditvault",
        common.version,
        lambda: runs.last_success(runtime.db),
        item_counts,
        # the fieldkit_* series every app in the family shares
        db=runtime.db,
        schedule=settings["SYNC_SCHEDULE"] if settings.get("SCHEDULER", False) else "",
        tz=settings.get("SYNC_TIMEZONE", "UTC"),
    )

    # After every other route and handler: the phone's status, runs and error shape.
    api.mount(
        app,
        name="redditvault",
        version=common.version,
        db=runtime.db,
        items=("item", "items"),
        # the phone's status says what the Runs page says: "Last sync", "Syncing now"
        noun="sync",
        doing="Syncing",
        common=common,
        next_run=(
            (
                lambda: scheduler.next_time(
                    settings["SYNC_SCHEDULE"], settings["SYNC_TIMEZONE"]
                )
            )
            if settings.get("SCHEDULER", False)
            else None
        ),
    )
    return app


def __getattr__(name: str):
    """``webapp.app:app`` for a server that wants the app by name: built on first use, so
    importing this module (tests do) opens no database."""
    if name == "app":
        return create_app()
    raise AttributeError(name)
