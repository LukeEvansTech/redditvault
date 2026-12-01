"""The run ledger: fieldkit's run tables, in the same SQLite file as the app's own tables."""

from fieldkit.db import DB

from .store import get_db


def open_ledger() -> DB:
    """The ledger is the app's own database: its schema includes the run tables."""
    return get_db()
