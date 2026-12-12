"""Meta-tests: prove the fake Anki collection is strict (Phase 0.2).

A typo'd or renamed Anki API call (e.g. ``col.decks.get_deck(...)`` instead of
``col.decks.get(...)``) must raise ``AttributeError``.  A permissive
``MagicMock`` would silently accept any method name and let that regression
pass — exactly the failure mode this file exists to prevent.

These tests are designed to FAIL against the old, permissive ``FakeCol`` and
PASS once the core interfaces (``decks``, ``models``, ``db``, ``tags``,
``media``) are created with ``spec_set=``.
"""

import pytest

from tests.mocks import FakeCol, create_mock_mw


@pytest.fixture
def strict_col():
    return FakeCol()


@pytest.mark.parametrize(
    ("attr", "method"),
    [
        ("decks", "get_deck_that_does_not_exist"),
        ("decks", "get_deck"),
        ("models", "get_model_that_does_not_exist"),
        ("db", "query_table_that_does_not_exist"),
        ("tags", "purge_all_tags_that_do_not_exist"),
        ("media", "upload_that_does_not_exist"),
    ],
)
def test_collection_surfaces_reject_unknown_methods(strict_col, attr, method):
    with pytest.raises(AttributeError):
        getattr(getattr(strict_col, attr), method)()


def test_real_methods_remain_configureable(strict_col):
    """Strictness must not break configuring real method names."""
    strict_col.decks.get.return_value = {"id": 1, "name": "Default"}
    assert strict_col.decks.get(1)["name"] == "Default"

    strict_col.db.scalar.return_value = 42
    assert strict_col.db.scalar("select 1") == 42


def test_create_mock_mw_uses_strict_collection():
    """The fixture every unit test uses must also be strict."""
    mw = create_mock_mw()
    with pytest.raises(AttributeError):
        mw.col.decks.get_deck_that_does_not_exist()
