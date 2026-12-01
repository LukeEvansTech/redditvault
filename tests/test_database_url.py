"""DATABASE_URL must open the same file the old Flask-SQLAlchemy setup opened."""

from pathlib import Path

import pytest
from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from webapp import store


def _old_path(uri: str, instance: Path) -> str | None:
    """The file the old code opened for ``uri``: Flask-SQLAlchemy's own resolution."""
    app = Flask("old", instance_path=str(instance))
    app.config["SQLALCHEMY_DATABASE_URI"] = uri
    old = SQLAlchemy()
    old.init_app(app)
    with app.app_context():
        database = old.engine.url.database
        old.engine.dispose()
    return database


FILE_URLS = [
    "sqlite:///reddit_saved.db",  # the code's own default
    "sqlite:////data/reddit_saved.db",  # the cluster's value and the Dockerfile's
    "sqlite:////data/reddit_saved.db?timeout=30",
    "sqlite:///sub/dir/vault.db?timeout=30&check_same_thread=false",
    "sqlite+pysqlite:///relative.db",
    "sqlite+pysqlite:////abs/path.db",
]


@pytest.mark.parametrize("uri", FILE_URLS)
def test_resolves_to_the_file_the_old_code_opened(tmp_path, uri):
    assert str(store.db_path(uri, str(tmp_path))) == _old_path(uri, tmp_path)


def test_cluster_value_is_the_volume_file(tmp_path):
    assert store.db_path("sqlite:////data/reddit_saved.db", str(tmp_path)) == Path(
        "/data/reddit_saved.db"
    )
    assert store.db_path("sqlite:///reddit_saved.db", str(tmp_path)) == (
        tmp_path / "reddit_saved.db"
    )


def test_query_string_is_not_part_of_the_name(tmp_path):
    path = store.db_path("sqlite:////data/reddit_saved.db?timeout=30", str(tmp_path))
    assert path.name == "reddit_saved.db"


@pytest.mark.parametrize(
    "uri",
    [
        "sqlite://",
        "sqlite:///",
        "sqlite:///:memory:",
        "sqlite:///file:x.db?uri=true",
        "postgresql://u:p@host/db",
        "mysql+pymysql://u:p@host/db",
        "sqlite://host/x.db",
        "/data/reddit_saved.db",
        "",
    ],
)
def test_other_databases_fail_at_startup(tmp_path, uri):
    with pytest.raises(ValueError, match="DATABASE_URL"):
        store.db_path(uri, str(tmp_path))


def test_in_memory_urls_were_in_memory_before(tmp_path):
    """The old code ran these without a file, so there is no file to keep working."""
    for uri in ("sqlite://", "sqlite:///:memory:"):
        assert _old_path(uri, tmp_path) in (None, "", ":memory:")
