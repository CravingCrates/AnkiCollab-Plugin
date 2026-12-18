"""Unit tests for crowd_anki utility modules and note-deck context precomputation."""

from unittest.mock import MagicMock, patch

import pytest

from crowd_anki.representation import deck_initializer
from crowd_anki.representation.deck_initializer import _build_note_deck_context
from crowd_anki.utils.disambiguate_uuids import disambiguate_note_model_uuids
from crowd_anki.utils.filesystem.name_sanitizer import sanitize_anki_deck_name


class TestDisambiguateNoteModelUuids:
    def test_lowest_id_keeps_uuid_and_higher_id_clone_gets_new_uuid(self):
        orig = {"id": 100, "name": "Basic", "crowdanki_uuid": "dup-uuid"}
        clone = {"id": 200, "name": "Basic copy", "crowdanki_uuid": "dup-uuid"}
        untouched = {"id": 50, "name": "NoUuid"}
        unique = {"id": 150, "name": "Cloze", "crowdanki_uuid": "unique-uuid"}

        col = MagicMock()
        # Out-of-order models list so sorting by `id` is actually exercised.
        col.models.all.return_value = [clone, unique, orig, untouched]

        disambiguate_note_model_uuids(col, notifier=MagicMock())

        assert orig["crowdanki_uuid"] == "dup-uuid"
        assert unique["crowdanki_uuid"] == "unique-uuid"
        assert clone["crowdanki_uuid"] != "dup-uuid"
        assert len(clone["crowdanki_uuid"]) > 0
        assert "crowdanki_uuid" not in untouched
        col.models.save.assert_called_once_with(clone)

    def test_no_duplicates_performs_no_saves(self):
        col = MagicMock()
        col.models.all.return_value = [
            {"id": 1, "name": "A", "crowdanki_uuid": "u1"},
            {"id": 2, "name": "B", "crowdanki_uuid": "u2"},
        ]

        disambiguate_note_model_uuids(col, notifier=MagicMock())

        col.models.save.assert_not_called()


class TestSanitizeAnkiDeckName:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("Normal Deck", "Normal_Deck"),
            ('bad:*?"<>|/\\chars\n\x01', "bad_________chars__"),
            ("DeckName...", "DeckName"),
            ("trailing ", "trailing_"),
            ("", "_"),
            ("...", "_"),
            ("..", "_"),
            (".", "_"),
            ("CON", "_CON"),
            ("con.txt", "_con.txt"),
            ("COM1", "_COM1"),
            ("LPT9.deck", "_LPT9.deck"),
            ("AUX", "_AUX"),
            ("NUL", "_NUL"),
            ("PRN", "_PRN"),
            ("CON2", "CON2"),
        ],
    )
    def test_sanitizes_invalid_chars_trailing_dots_and_reserved_names(
        self, raw, expected
    ):
        assert sanitize_anki_deck_name(raw) == expected

    def test_custom_space_replace_char_strips_trailing_spaces(self):
        assert sanitize_anki_deck_name("trailing/", replace_char=" ") == "trailing"


class TestBuildNoteDeckContext:
    def test_empty_note_ids_short_circuits(self):
        col = MagicMock()
        assert _build_note_deck_context(col, []) == ({}, set())
        col.db.all.assert_not_called()

    @pytest.mark.parametrize(
        "db_value",
        [RuntimeError("db fail"), None, [(1, 2)], [("1", 2, 0)], []],
    )
    def test_invalid_or_empty_db_result_returns_none_tuple(self, db_value):
        class _FakeCollection:
            pass

        col = MagicMock()
        if isinstance(db_value, Exception):
            col.db.all.side_effect = db_value
        else:
            col.db.all.return_value = db_value
        with patch.object(
            deck_initializer.anki.collection, "Collection", _FakeCollection
        ):
            assert _build_note_deck_context(col, [1, 2]) == (None, None)

    def test_missing_db_returns_none_tuple(self):
        assert _build_note_deck_context(object(), [1]) == (None, None)

    def test_maps_normal_and_filtered_odid_and_skips_dynamic_deck_names(self):
        col = MagicMock()
        # Note 10 lives in deck 2; note 11 is filtered in deck 9 (home odid=3)
        col.db.all.return_value = [(10, 2, 0), (11, 9, 3)]
        col.decks.name.side_effect = {
            2: "Root::Sub",
            9: "Filtered",
            3: "Other::Home",
        }.get
        col.decks.by_name.side_effect = {
            "Root::Sub": {"name": "Root::Sub", "dyn": 0},
            "Filtered": {"name": "Filtered", "dyn": 1},
            "Other::Home": {"name": "Other::Home", "dyn": 0},
        }.get

        deck_note_map, relevant_names = _build_note_deck_context(col, [10, 11])

        assert deck_note_map == {2: {10}, 9: {11}, 3: {11}}
        assert relevant_names == {
            "root",
            "root::sub",
            "other",
            "other::home",
        }
        assert "filtered" not in relevant_names

    def test_missing_deck_name_returns_none_tuple(self):
        col = MagicMock()
        col.db.all.return_value = [(10, 2, 0)]
        col.decks.name.return_value = ""
        assert _build_note_deck_context(col, [10]) == (None, None)
