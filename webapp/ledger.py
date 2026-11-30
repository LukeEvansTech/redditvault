"""The run ledger: fieldkit's run tables, in the same SQLite file as the app's own tables."""

from flask import current_app
from fieldkit import runs
from fieldkit.db import DB

from .extensions import db


def open_ledger() -> DB:
    """Open the ledger beside the existing tables. ``LEDGER_DB`` overrides the path (tests use
    an in-memory SQLAlchemy URL, which has no file to share)."""
    path = current_app.config.get("LEDGER_DB") or db.engine.url.database
    return DB(path, runs.SCHEMA)
