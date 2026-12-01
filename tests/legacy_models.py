"""The SQLAlchemy models the app used before storage moved to fieldkit.db, minus Flask.

Kept only so tests can build the old schema and write rows the old way, to hold the new code
to the same file. Nothing in ``webapp`` imports this.
"""

from datetime import datetime

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    reddit_id = Column(String(20), unique=True, nullable=False, index=True)
    username = Column(String(50), nullable=False)
    access_token = Column(Text, nullable=True)
    refresh_token = Column(Text, nullable=True)
    token_expires_at = Column(DateTime, nullable=True)
    last_sync_at = Column(DateTime, nullable=True)
    sync_in_progress = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ApiKey(Base):
    __tablename__ = "api_keys"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    key_hash = Column(String(64), unique=True, nullable=False, index=True)
    name = Column(String(100), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    last_used_at = Column(DateTime, nullable=True)
    is_active = Column(Boolean, default=True)


class SavedItem(Base):
    __tablename__ = "saved_items"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    reddit_id = Column(String(20), nullable=False)
    reddit_fullname = Column(String(20), nullable=False)
    item_type = Column(String(10), nullable=False)
    subreddit = Column(String(50), nullable=False, index=True)
    author = Column(String(50), nullable=True)
    permalink = Column(Text, nullable=False)
    score = Column(Integer, default=0)
    created_utc = Column(DateTime, nullable=False, index=True)
    title = Column(Text, nullable=True)
    url = Column(Text, nullable=True)
    selftext = Column(Text, nullable=True)
    is_self = Column(Boolean, nullable=True)
    num_comments = Column(Integer, nullable=True)
    body = Column(Text, nullable=True)
    post_title = Column(Text, nullable=True)
    category = Column(String(100), nullable=True, index=True)
    synced_at = Column(DateTime, default=datetime.utcnow)
    reviewed = Column(Boolean, default=False)
    archived = Column(Boolean, default=False)
    notes = Column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint("user_id", "reddit_id", name="uq_user_reddit_item"),
        Index("ix_saved_items_user_category", "user_id", "category"),
    )
