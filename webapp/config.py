"""Application configuration."""

import os


class Config:  # pylint: disable=too-few-public-methods
    """Application configuration from environment variables."""

    # Signs the session cookie that carries the OAuth state
    SECRET_KEY = os.environ.get("SECRET_KEY") or os.urandom(32).hex()

    # Database
    DATABASE_URI = os.environ.get("DATABASE_URL") or "sqlite:///reddit_saved.db"

    # Hosts the pages answer to, comma-separated; empty means localhost and the redirect host
    ALLOWED_HOSTS = os.environ.get("ALLOWED_HOSTS", "")

    # Reddit OAuth
    REDDIT_CLIENT_ID = os.environ.get("REDDIT_CLIENT_ID")
    REDDIT_CLIENT_SECRET = os.environ.get("REDDIT_CLIENT_SECRET")
    REDDIT_REDIRECT_URI = os.environ.get(
        "REDDIT_REDIRECT_URI", "http://localhost:5000/auth/callback"
    )
    REDDIT_USER_AGENT = os.environ.get("REDDIT_USER_AGENT", "RedditSavedViewer/1.0")
    REDDIT_SCOPES = ("identity", "history", "read", "save")

    # A raindrop.io token: the pages saved posts link to are sent there. It opens the whole
    # account, so it is never logged.
    ARCHIVE_TOKEN = os.environ.get("REDDITVAULT_ARCHIVE_TOKEN", "")

    # The daily sync inside the app. REDDITVAULT_SCHEDULER=off leaves it to the cluster CronJob.
    SCHEDULER = os.environ.get("REDDITVAULT_SCHEDULER", "on").strip().lower() not in (
        "off",
        "0",
        "false",
        "no",
    )
    SYNC_SCHEDULE = os.environ.get("REDDITVAULT_SCHEDULE") or "30 5 * * *"
    SYNC_TIMEZONE = os.environ.get("REDDITVAULT_TZ") or os.environ.get("TZ") or "UTC"
