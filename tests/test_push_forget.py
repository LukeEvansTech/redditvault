"""``python -m webapp push-forget``: it removes the one phone named, or none and says why."""

import pytest
from fieldkit import push
from webapp import __main__ as cli
from webapp.config import Config

FIRST, TWIN, OTHER = "ab" * 32, "ab" * 4 + "ef" * 28, "cd" * 32


def _tokens(db):
    return {r["token"] for r in db.all("SELECT token FROM fk_devices")}


@pytest.fixture(name="db")
def three_phones(monkeypatch, tmp_path):
    """The database the command opens, with three phones: two tokens start alike."""
    monkeypatch.setattr(Config, "DATABASE_URI", f"sqlite:///{tmp_path}/vault.db")
    db = cli.create_app().state.db
    for token in (FIRST, TWIN, OTHER):
        push.register(db, token, "production")
    return db


def test_push_forget_removes_the_one_phone(db, capsys):
    """The eight characters push-test shows are enough, and no whole token is printed."""
    assert cli.main(["push-forget", OTHER[:8]]) == 0
    assert capsys.readouterr().out == "removed\n"
    assert _tokens(db) == {FIRST, TWIN}


@pytest.mark.parametrize(
    "device, why",
    [
        ("ffff", "no phone starts with that"),
        (FIRST[:8], "2 phones start with that"),
        ("", "no device given"),
    ],
)
def test_push_forget_removes_none_unless_exactly_one_fits(db, capsys, device, why):
    """No match, two matches and no characters at all each exit 1 and leave every phone."""
    assert cli.main(["push-forget", device]) == 1
    said = capsys.readouterr().out
    assert why in said and FIRST not in said and TWIN not in said
    assert _tokens(db) == {FIRST, TWIN, OTHER}
