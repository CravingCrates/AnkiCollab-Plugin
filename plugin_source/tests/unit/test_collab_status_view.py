"""Tests for the Browser column, search terms and review status indicator that
show whether a note is on AnkiCollab.

The search terms decide which notes a user sees when looking for notes to
suggest, so a term matching the wrong notes would hide work or invite
duplicates. These tests pin down which notes each term matches, that quoted
phrases and field searches are left alone, and that single-row / per-card hot
paths use point lookups instead of full-deck scans.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import collab_status_view
import config_manager
import note_status
from note_status import CollabNoteStore, NoteStatus

# (cid, nid, guid, did, odid), each note's cards in ord order.
_CARD_ROWS = [
    (101, 1, "on", 10, 0),
    (102, 2, "off", 10, 0),
    (103, 3, "gone", 10, 0),
    (104, 4, "personal", 99, 0),
    # Note 5's first card is in the subscribed deck, its second card isn't.
    (105, 5, "split", 10, 0),
    (106, 5, "split", 99, 0),
    # Note 6 is in a filtered deck, but its original deck is subscribed.
    (107, 6, "filtered", 50, 10),
    # Note 7 is in an incomplete subscribed deck (status UNKNOWN).
    (108, 7, "unindexed", 20, 0),
]

_ALL_CARDS = [(nid, guid, did, odid) for _cid, nid, guid, did, odid in _CARD_ROWS]


@pytest.fixture
def store(tmp_path):
    store = CollabNoteStore(tmp_path / note_status.DB_FILE_NAME)
    store.add_notes("deck1", ["on", "split"])
    store.mark_deleted("deck1", ["gone"])
    store.mark_complete("deck1")
    return store


@pytest.fixture
def collection(store, mw_mock):
    def deck_hash(card):
        did = card.odid or card.did
        if did == 10:
            return ("deck1", None)
        if did == 20:
            return ("deck_incomplete", None)
        return (None, "not subscribed")

    def db_first(sql, *args):
        if "SELECT nid FROM cards WHERE id = ?" in sql:
            cid = args[0]
            nid = next((r[1] for r in _CARD_ROWS if r[0] == cid), None)
            if nid is None:
                return None
            return next(
                ((r[2], r[3], r[4]) for r in _CARD_ROWS if r[1] == nid),
                None,
            )
        nid = args[0]
        return next(
            ((r[2], r[3], r[4]) for r in _CARD_ROWS if r[1] == nid),
            None,
        )

    def db_all(sql, *_args):
        if "SELECT c.id, n.id" in sql:
            return list(_CARD_ROWS)
        return list(_ALL_CARDS)

    mw_mock.col.db.first.side_effect = db_first
    mw_mock.col.db.all.side_effect = db_all
    with (
        patch.object(
            collab_status_view, "get_deck_hash_from_card", side_effect=deck_hash
        ),
        patch.object(CollabNoteStore, "for_current_profile", return_value=store),
    ):
        yield mw_mock


class TestStatuses:
    def test_bulk_lookup_matches_single_lookups(self, store):
        pairs = [("on", "deck1"), ("gone", "deck1"), ("off", "deck1"), ("x", "deck2")]

        assert store.statuses(pairs) == {pair: store.status(*pair) for pair in pairs}
        assert store.statuses(pairs)[("x", "deck2")] is NoteStatus.UNKNOWN


class TestPointLookups:
    def test_status_of_note_uses_point_lookup_not_bulk_scan(self, collection, store):
        with (
            patch.object(store, "status", wraps=store.status) as spy_status,
            patch.object(store, "statuses") as spy_statuses,
        ):
            assert collab_status_view.status_of_note(1) is NoteStatus.ON_COLLAB
            assert collab_status_view.status_of_note(2) is NoteStatus.NOT_ON_COLLAB
            assert collab_status_view.status_of_note(3) is NoteStatus.DELETED
            assert collab_status_view.status_of_note(4) is None
            assert collab_status_view.status_of_note(7) is NoteStatus.UNKNOWN

        assert spy_status.call_count == 4  # Note 4 exits before touching the store
        spy_statuses.assert_not_called()

    def test_unavailable_collection_returns_empty_safely(self, mw_no_col):
        assert collab_status_view.status_of_note(1) is None
        assert collab_status_view.status_of_card(101) is None
        assert collab_status_view.matching_note_ids(NoteStatus.ON_COLLAB) == []


class TestSearch:
    def test_each_term_matches_its_notes_by_first_card(self, collection):
        assert collab_status_view.matching_note_ids(NoteStatus.ON_COLLAB) == [1, 5]
        assert collab_status_view.matching_note_ids(NoteStatus.NOT_ON_COLLAB) == [
            2,
            6,
        ]
        assert collab_status_view.matching_note_ids(NoteStatus.DELETED) == [3]
        assert collab_status_view.matching_note_ids(NoteStatus.UNKNOWN) == [7]

    def test_terms_are_swapped_in_place_keeping_the_rest(self, collection):
        search, unknown = collab_status_view.rewrite_search(
            '"deck:Malleus*" -ankicollab:YES OR (ankicollab:deleted tag:x)'
        )

        assert search == '"deck:Malleus*" -nid:1,5 OR (nid:3 tag:x)'
        assert unknown == []

    def test_negated_term_inside_parens_is_rewritten(self, collection):
        assert collab_status_view.rewrite_search("(-ankicollab:no)") == (
            "(-nid:2,6)",
            [],
        )

    def test_term_matching_nothing_matches_no_notes(self, collection, store):
        store.mark_complete("deck_incomplete")
        assert collab_status_view.rewrite_search("ankicollab:unknown") == (
            "nid:0",
            [],
        )

    @pytest.mark.parametrize(
        "query, expected_unknown",
        [
            ("ankicollab:maybe", ["maybe"]),
            ("ankicollab:123", ["123"]),
            ("ankicollab:", [""]),
        ],
    )
    def test_unrecognised_value_is_left_and_reported(
        self, collection, query, expected_unknown
    ):
        assert collab_status_view.rewrite_search(query) == (query, expected_unknown)

    @pytest.mark.parametrize(
        "query",
        [
            "front:ankicollab:no",
            "foo-ankicollab:yes",
            '"ankicollab:yes"',
            '"foo ankicollab:yes bar"',
            r'"say \"hello\" ankicollab:yes"',
            'front:"foo ankicollab:yes"',
            'ankicollab:"yes"',
            '"unclosed ankicollab:yes',
        ],
    )
    def test_quoted_and_field_searches_are_left_alone(self, collection, query):
        assert collab_status_view.rewrite_search(query) == (query, [])
        collection.col.db.all.assert_not_called()

    def test_escaped_backslash_closes_quote_before_term(self, collection):
        search, unknown = collab_status_view.rewrite_search(
            r'"escaped\\" ankicollab:deleted'
        )
        assert search == r'"escaped\\" nid:3'
        assert unknown == []

    def test_multi_term_search_scans_collection_and_store_once(self, collection, store):
        with patch.object(store, "statuses", wraps=store.statuses) as spy_statuses:
            search, unknown = collab_status_view.rewrite_search(
                "ankicollab:yes OR ankicollab:no OR ankicollab:deleted"
            )

        assert search == "nid:1,5 OR nid:2,6 OR nid:3"
        assert unknown == []
        assert collection.col.db.all.call_count == 1
        assert spy_statuses.call_count == 1

    def test_on_browser_will_search_rewrites_and_shows_tooltip_for_unknown(
        self, collection
    ):
        ctx = SimpleNamespace(search="ankicollab:yes", browser="b")
        collab_status_view.on_browser_will_search(ctx)
        assert ctx.search == "nid:1,5"

        unknown_ctx = SimpleNamespace(search="ankicollab:bogus", browser="b")
        with patch("aqt.utils.tooltip") as mock_tooltip:
            collab_status_view.on_browser_will_search(unknown_ctx)
        assert unknown_ctx.search == "ankicollab:bogus"
        mock_tooltip.assert_called_once()

        plain_ctx = SimpleNamespace(search="deck:current", browser="b")
        collab_status_view.on_browser_will_search(plain_ctx)
        assert plain_ctx.search == "deck:current"

        # Exceptions degrade safely without breaking the search.
        err_ctx = SimpleNamespace(search="ankicollab:yes", browser="b")
        with patch.object(
            collab_status_view, "rewrite_search", side_effect=RuntimeError("boom")
        ):
            collab_status_view.on_browser_will_search(err_ctx)
        assert err_ctx.search == "ankicollab:yes"


class TestColumn:
    @pytest.mark.parametrize(
        "nid, text",
        [(1, "Yes"), (2, "No"), (3, "Deleted"), (4, "No"), (7, "Unknown")],
    )
    def test_cell_shows_the_note_status_in_notes_mode(
        self, collection, store, nid, text
    ):
        row = SimpleNamespace(cells=[SimpleNamespace(text="x") for _ in range(2)])

        with patch.object(store, "statuses") as spy_statuses:
            collab_status_view.fill_column(
                nid, True, row, ["noteFld", collab_status_view.COLUMN_KEY]
            )

        assert row.cells[1].text == text
        assert row.cells[0].text == "x"
        spy_statuses.assert_not_called()

    def test_cell_shows_status_in_cards_mode_using_first_card(self, collection, store):
        # Card 106 is note 5's second card (in deck 99), but status comes from card 0 (deck 10).
        row = SimpleNamespace(cells=[SimpleNamespace(text="x") for _ in range(2)])

        with patch.object(store, "statuses") as spy_statuses:
            collab_status_view.fill_column(
                106, False, row, ["noteFld", collab_status_view.COLUMN_KEY]
            )

        assert row.cells[1].text == "Yes"
        spy_statuses.assert_not_called()

    def test_inactive_column_does_not_touch_db(self, collection):
        row = SimpleNamespace(cells=[SimpleNamespace(text="x")])
        collab_status_view.fill_column(1, True, row, ["noteFld"])
        assert row.cells[0].text == "x"
        collection.col.db.first.assert_not_called()

    def test_fill_column_degrades_to_blank_on_error_or_no_collection(self, collection):
        row = SimpleNamespace(cells=[SimpleNamespace(text="x")])
        collection.col.db.first.side_effect = RuntimeError("db error")
        collab_status_view.fill_column(1, True, row, [collab_status_view.COLUMN_KEY])
        assert row.cells[0].text == ""

        row2 = SimpleNamespace(cells=[SimpleNamespace(text="x")])
        collection.col = None
        collab_status_view.fill_column(1, True, row2, [collab_status_view.COLUMN_KEY])
        assert row2.cells[0].text == ""

    def test_add_column_supports_modern_and_legacy_anki_column_api(self):
        columns = {}
        collab_status_view.add_column(columns)
        assert collab_status_view.COLUMN_KEY in columns

        # Simulate Anki 2.1.50-23.06 where BrowserColumns.Column rejects tooltip kwargs.
        legacy_calls = []

        def _legacy_column(**kwargs):
            if "cards_mode_tooltip" in kwargs or "notes_mode_tooltip" in kwargs:
                raise ValueError(
                    'Protocol message Column has no "cards_mode_tooltip" field.'
                )
            legacy_calls.append(kwargs)
            return SimpleNamespace(**kwargs)

        fake_bc = SimpleNamespace(
            Column=_legacy_column,
            SORTING_NONE=0,
            SORTING_ASCENDING=1,
            ALIGNMENT_CENTER=1,
        )
        legacy_columns = {}
        with patch("anki.collection.BrowserColumns", fake_bc, create=True):
            collab_status_view.add_column(legacy_columns)
        assert collab_status_view.COLUMN_KEY in legacy_columns
        assert len(legacy_calls) == 1
        assert legacy_calls[0]["sorting_cards"] == fake_bc.SORTING_ASCENDING
        assert legacy_calls[0]["sorting_notes"] == fake_bc.SORTING_ASCENDING


class TestColumnSorting:
    def _ctx(self, ids, *, notes_mode: bool, reverse: bool = False, search: str = ""):
        browser = SimpleNamespace(
            table=SimpleNamespace(is_notes_mode=lambda: notes_mode)
        )
        return SimpleNamespace(
            search=search,
            browser=browser,
            order=SimpleNamespace(key=collab_status_view.COLUMN_KEY),
            reverse=reverse,
            addon_metadata={},
            ids=list(ids),
        )

    def test_sorts_notes_mode_ascending_and_descending(self, collection):
        # Ranks: Yes (1, 5) < No-subscribed (2, 6) < No-personal (4) < Deleted (3) < Unknown (7)
        ctx = self._ctx([7, 3, 4, 6, 2, 5, 1], notes_mode=True, reverse=False)
        collab_status_view.on_browser_will_search(ctx)
        assert ctx.order is False
        assert ctx.reverse is False

        collab_status_view.on_browser_did_search(ctx)
        assert ctx.ids == [1, 5, 2, 6, 4, 3, 7]

        ctx_desc = self._ctx([1, 2, 3, 4, 5, 6, 7], notes_mode=True, reverse=True)
        collab_status_view.on_browser_will_search(ctx_desc)
        collab_status_view.on_browser_did_search(ctx_desc)
        assert ctx_desc.ids == [7, 3, 4, 6, 2, 5, 1]

    def test_sorts_cards_mode_using_first_card_status(self, collection):
        # Card 106 is note 5's second card (deck 99), so it sorts in the "Yes" group with 101 & 105.
        ctx = self._ctx(
            [108, 103, 104, 107, 102, 106, 105, 101], notes_mode=False, reverse=False
        )
        collab_status_view.on_browser_will_search(ctx)
        assert ctx.order is False
        collab_status_view.on_browser_did_search(ctx)
        assert ctx.ids == [101, 105, 106, 102, 107, 104, 103, 108]

    def test_sorting_combines_with_ankicollab_search_rewrite(self, collection):
        ctx = self._ctx(
            [3, 1, 5],
            notes_mode=True,
            reverse=False,
            search="ankicollab:yes OR ankicollab:deleted",
        )
        collab_status_view.on_browser_will_search(ctx)
        assert ctx.search == "nid:1,5 OR nid:3"
        assert ctx.order is False
        collab_status_view.on_browser_did_search(ctx)
        assert ctx.ids == [1, 5, 3]

    def test_unrelated_sort_column_is_left_untouched(self, collection):
        other_order = SimpleNamespace(key="noteCrt")
        ctx = SimpleNamespace(
            search="",
            browser=SimpleNamespace(table=SimpleNamespace(is_notes_mode=lambda: True)),
            order=other_order,
            reverse=True,
            addon_metadata={},
            ids=[3, 1, 2],
        )
        collab_status_view.on_browser_will_search(ctx)
        assert ctx.order is other_order
        assert ctx.reverse is True
        collab_status_view.on_browser_did_search(ctx)
        assert ctx.ids == [3, 1, 2]

    def test_sort_error_leaves_ids_intact(self, collection):
        ctx = self._ctx([3, 1, 2], notes_mode=True)
        collab_status_view.on_browser_will_search(ctx)
        with patch.object(
            collab_status_view,
            "_all_note_statuses",
            side_effect=RuntimeError("boom"),
        ):
            collab_status_view.on_browser_did_search(ctx)
        assert ctx.ids == [3, 1, 2]


class TestReviewBadge:
    def _set_badge(self, enabled: bool) -> None:
        config_manager.write_config(
            {"settings": {collab_status_view.BADGE_SETTING: enabled}}
        )

    def test_badge_enabled_uses_fast_setting_read_not_get_config(self, collection):
        self._set_badge(False)
        with patch.object(
            config_manager, "get_config", side_effect=AssertionError("must not call")
        ):
            assert collab_status_view.badge_enabled() is False

        self._set_badge(True)
        with patch.object(
            config_manager, "get_config", side_effect=AssertionError("must not call")
        ):
            assert collab_status_view.badge_enabled() is True

    def test_badge_is_added_during_review_without_pill_chrome(self, collection, store):
        self._set_badge(True)
        with patch.object(store, "statuses") as spy_statuses:
            not_on = collab_status_view.add_review_badge(
                "<p>card</p>", SimpleNamespace(nid=2), "reviewQuestion"
            )
            on_ans = collab_status_view.add_review_badge(
                "<p>card</p>", SimpleNamespace(nid=1), "reviewAnswer"
            )
            deleted = collab_status_view.add_review_badge(
                "<p>card</p>", SimpleNamespace(nid=3), "reviewQuestion"
            )

        spy_statuses.assert_not_called()
        assert "Not on AnkiCollab" in not_on
        assert 'data-status="not_on_collab"' in not_on
        assert "On AnkiCollab" in on_ans
        assert 'data-status="on_collab"' in on_ans
        assert "Deleted from AnkiCollab" in deleted
        assert 'data-status="deleted"' in deleted
        for rendered in (not_on, on_ans, deleted):
            assert 'id="ankicollab-status-badge"' in rendered
            assert "<svg " in rendered
            assert "border-radius" not in rendered
            assert rendered.endswith("<p>card</p>")

    @pytest.mark.parametrize(
        "nid, kind, enabled",
        [
            (1, "reviewQuestion", False),
            (1, "previewQuestion", True),
            (1, "clayoutQuestion", True),
            (4, "reviewQuestion", True),
            (7, "reviewQuestion", True),
        ],
    )
    def test_card_is_unchanged_otherwise(self, collection, nid, kind, enabled):
        self._set_badge(enabled)
        assert (
            collab_status_view.add_review_badge(
                "<p>card</p>", SimpleNamespace(nid=nid), kind
            )
            == "<p>card</p>"
        )

    def test_badge_degrades_cleanly_on_exception(self, collection):
        self._set_badge(True)
        with patch.object(
            collab_status_view, "status_of_note", side_effect=RuntimeError("boom")
        ):
            assert (
                collab_status_view.add_review_badge(
                    "<p>card</p>", SimpleNamespace(nid=1), "reviewQuestion"
                )
                == "<p>card</p>"
            )
