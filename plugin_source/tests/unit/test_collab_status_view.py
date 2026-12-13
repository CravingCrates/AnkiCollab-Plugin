"""Tests for the Browser column, search terms and review badge that show
whether a note is on AnkiCollab.

The search terms decide which notes a user sees when looking for notes to
suggest, so a term matching the wrong notes would hide work or invite
duplicates. These tests pin down which notes each term matches and that the
rest of the search is left alone.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import collab_status_view
import note_status
from note_status import CollabNoteStore, NoteStatus

# (nid, guid, did, odid), each note's cards in order.
_CARDS = [
    (1, "on", 10, 0),
    (2, "off", 10, 0),
    (3, "gone", 10, 0),
    (4, "personal", 99, 0),
    # Note 5's first card is in the subscribed deck, its second card isn't.
    (5, "split", 10, 0),
    (5, "split", 99, 0),
    # Note 6 is in a filtered deck, but its original deck is subscribed.
    (6, "filtered", 50, 10),
]


@pytest.fixture
def store(tmp_path):
    store = CollabNoteStore(tmp_path / note_status.DB_FILE_NAME)
    store.add_notes("deck1", ["on", "split"])
    store.mark_deleted("deck1", ["gone"])
    store.mark_complete("deck1")
    return store


@pytest.fixture
def collection(store):
    def deck_hash(card):
        did = card.odid or card.did
        return ("deck1", None) if did == 10 else (None, "not subscribed")

    def db_all(sql, *args):
        if args:
            return [row for row in _CARDS if row[0] == args[0]]
        return list(_CARDS)

    mw = MagicMock()
    mw.col.db.all.side_effect = db_all
    with (
        patch.object(collab_status_view, "mw", mw),
        patch.object(
            collab_status_view, "get_deck_hash_from_card", side_effect=deck_hash
        ),
        patch.object(CollabNoteStore, "for_current_profile", return_value=store),
    ):
        yield mw


class TestStatuses:
    def test_bulk_lookup_matches_single_lookups(self, store):
        pairs = [("on", "deck1"), ("gone", "deck1"), ("off", "deck1"), ("x", "deck2")]

        assert store.statuses(pairs) == {pair: store.status(*pair) for pair in pairs}
        assert store.statuses(pairs)[("x", "deck2")] is NoteStatus.UNKNOWN


class TestSearch:
    def test_each_term_matches_its_notes_by_first_card(self, collection):
        assert collab_status_view.matching_note_ids(NoteStatus.ON_COLLAB) == [1, 5]
        assert collab_status_view.matching_note_ids(NoteStatus.NOT_ON_COLLAB) == [
            2,
            6,
        ]
        assert collab_status_view.matching_note_ids(NoteStatus.DELETED) == [3]
        assert collab_status_view.matching_note_ids(NoteStatus.UNKNOWN) == []

    def test_terms_are_swapped_in_place_keeping_the_rest(self, collection):
        search, unknown = collab_status_view.rewrite_search(
            '"deck:Malleus*" -ankicollab:YES OR (ankicollab:deleted tag:x)'
        )

        assert search == '"deck:Malleus*" -nid:1,5 OR (nid:3 tag:x)'
        assert unknown == []

    def test_term_matching_nothing_matches_no_notes(self, collection):
        assert collab_status_view.rewrite_search("ankicollab:unknown") == (
            "nid:0",
            [],
        )

    def test_unrecognised_value_is_left_and_reported(self, collection):
        assert collab_status_view.rewrite_search("ankicollab:maybe") == (
            "ankicollab:maybe",
            ["maybe"],
        )

    def test_field_searches_containing_the_word_are_left_alone(self, collection):
        search = "front:ankicollab:no"

        assert collab_status_view.rewrite_search(search) == (search, [])


class TestColumn:
    @pytest.mark.parametrize(
        "nid, text", [(1, "Yes"), (2, "No"), (3, "Deleted"), (4, "")]
    )
    def test_cell_shows_the_note_status(self, collection, nid, text):
        row = SimpleNamespace(cells=[SimpleNamespace(text="x") for _ in range(2)])

        collab_status_view.fill_column(
            nid, True, row, ["noteFld", collab_status_view.COLUMN_KEY]
        )

        assert row.cells[1].text == text
        assert row.cells[0].text == "x"


class TestReviewBadge:
    def _badge(self, nid, kind="reviewQuestion", enabled=True):
        with patch.object(collab_status_view, "badge_enabled", return_value=enabled):
            return collab_status_view.add_review_badge(
                "<p>card</p>", SimpleNamespace(nid=nid), kind
            )

    def test_badge_is_added_during_review(self, collection):
        assert "Not on AnkiCollab" in self._badge(2)
        assert "On AnkiCollab" in self._badge(1, kind="reviewAnswer")

    @pytest.mark.parametrize(
        "nid, kind, enabled",
        [
            (1, "reviewQuestion", False),
            (1, "previewQuestion", True),
            (1, "clayoutQuestion", True),
            (4, "reviewQuestion", True),
        ],
    )
    def test_card_is_unchanged_otherwise(self, collection, nid, kind, enabled):
        assert self._badge(nid, kind, enabled) == "<p>card</p>"
