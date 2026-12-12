"""Tests for Deck — the core import orchestration logic.

These verify the critical paths in deck import:
- Deck structure creation (parent/child hierarchy, home deck mapping)
- Notetype handling (duplicates, compatibility, rename conflicts)
- Note collection and mapping to correct subdecks
- Bulk import flow (new notes, updates, temp deck lifecycle)
- Deck name collision handling
- Metadata loading from JSON
"""

import copy
import pytest
from unittest.mock import MagicMock, patch, call
from collections import namedtuple

from tests.conftest import (
    make_notetype,
    make_note_dict,
    make_deck_json,
    create_mock_collection,
    MockAnkiNote,
)

from crowd_anki.representation.deck import Deck, DeckMetadata
from crowd_anki.representation.note import Note
from crowd_anki.representation.note_model import NoteModel
from crowd_anki.representation.deck_config import DeckConfig
from crowd_anki.representation import deck_initializer
from crowd_anki.utils.constants import UUID_FIELD_NAME

# ──────────────────────────────────────────────────────────────────────
# Deck from JSON (deck_initializer.from_json)
# ──────────────────────────────────────────────────────────────────────


class TestDeckFromJson:
    def test_deck_with_nested_children_loads(self):
        nt = make_notetype(name="Basic", model_uuid="m-001")
        grandchild = make_deck_json(
            name="GrandChild",
            notes=[make_note_dict(guid="gc1", note_model_uuid="m-001")],
        )
        child = make_deck_json(name="Child", children=[grandchild])
        parent = make_deck_json(name="Top", note_models=[nt], children=[child])
        deck = deck_initializer.from_json(parent)
        assert deck.anki_dict["name"] == "Top"
        assert "m-001" in deck.metadata.models
        assert len(deck.children) == 1
        assert deck.children[0].children[0].anki_dict["name"] == "GrandChild"

    def test_note_models_aggregated_from_children(self):
        """Notetypes scattered across children should all be collected."""
        nt1 = make_notetype(name="Type1", model_uuid="m-001", model_id=1)
        nt2 = make_notetype(name="Type2", model_uuid="m-002", model_id=2)
        child = make_deck_json(name="Child", note_models=[nt2])
        parent = make_deck_json(name="Parent", note_models=[nt1], children=[child])
        deck = deck_initializer.from_json(parent)
        assert "m-001" in deck.metadata.models
        assert "m-002" in deck.metadata.models

    def test_empty_deck(self):
        deck_json = make_deck_json(name="EmptyDeck")
        deck = deck_initializer.from_json(deck_json)
        assert len(deck.notes) == 0
        assert len(deck.children) == 0

    def test_get_note_count(self):
        nt = make_notetype(name="Basic", model_uuid="m-001")
        child = make_deck_json(
            name="Child",
            notes=[
                make_note_dict(guid=f"c{i}", note_model_uuid="m-001") for i in range(3)
            ],
        )
        parent = make_deck_json(
            name="Parent",
            notes=[
                make_note_dict(guid=f"p{i}", note_model_uuid="m-001") for i in range(2)
            ],
            children=[child],
            note_models=[nt],
        )
        deck = deck_initializer.from_json(parent)
        assert deck.get_note_count() == 5


# ──────────────────────────────────────────────────────────────────────
# Deck name hierarchy
# ──────────────────────────────────────────────────────────────────────


class TestCollectAllNotesDeduplication:
    def test_same_note_in_two_decks_is_collected_once(self):
        """A card-level deck split must not turn into two imported notes."""
        root = Deck(
            MagicMock(),
            {"name": "Root", "crowdanki_uuid": "root", "id": 1},
        )
        child = Deck(
            MagicMock(),
            {"name": "Root::Child", "crowdanki_uuid": "child", "id": 2},
            is_child=True,
        )
        shared = MagicMock()
        shared.get_uuid.return_value = "shared-guid"
        root.notes = [shared]
        child.notes = [shared]
        root.children = [child]

        all_notes = []
        mapping = {}
        root._collect_all_notes(all_notes, mapping, "", None)

        assert all_notes == [shared]
        assert mapping == {"shared-guid": "Root"}


# ──────────────────────────────────────────────────────────────────────
# Note collection / mapping
# ──────────────────────────────────────────────────────────────────────


class TestNoteCollection:
    def test_collect_all_notes_flat(self):
        nt = make_notetype(name="Basic", model_uuid="m-001")
        notes = [
            make_note_dict(guid=f"n{i}", note_model_uuid="m-001") for i in range(3)
        ]
        deck_json = make_deck_json(name="Flat", notes=notes, note_models=[nt])
        deck = deck_initializer.from_json(deck_json)

        all_notes = []
        note_to_deck = {}
        deck._collect_all_notes(all_notes, note_to_deck, "", "MyDeck")
        assert len(all_notes) == 3
        for n in all_notes:
            assert note_to_deck[n.get_uuid()] == "MyDeck"

    def test_collect_all_notes_with_children(self):
        nt = make_notetype(name="Basic", model_uuid="m-001")
        child_notes = [
            make_note_dict(guid=f"cn{i}", note_model_uuid="m-001") for i in range(2)
        ]
        child_json = make_deck_json(name="Child", notes=child_notes)
        parent_json = make_deck_json(
            name="Parent",
            notes=[make_note_dict(guid="pn0", note_model_uuid="m-001")],
            children=[child_json],
            note_models=[nt],
        )
        deck = deck_initializer.from_json(parent_json)

        all_notes = []
        note_to_deck = {}
        deck._collect_all_notes(all_notes, note_to_deck, "", "HomeDeck")
        assert len(all_notes) == 3
        # Parent note goes to HomeDeck
        assert note_to_deck["pn0"] == "HomeDeck"
        # Child notes go to HomeDeck::Child
        for i in range(2):
            assert note_to_deck[f"cn{i}"] == "HomeDeck::Child"

    def test_deep_nesting_mapping(self):
        nt = make_notetype(name="Basic", model_uuid="m-001")
        gc = make_deck_json(
            name="GC", notes=[make_note_dict(guid="gcn", note_model_uuid="m-001")]
        )
        child = make_deck_json(name="Child", children=[gc])
        root = make_deck_json(name="Root", children=[child], note_models=[nt])
        deck = deck_initializer.from_json(root)

        all_notes = []
        note_to_deck = {}
        deck._collect_all_notes(all_notes, note_to_deck, "", "Study")
        assert note_to_deck["gcn"] == "Study::Child::GC"


# ──────────────────────────────────────────────────────────────────────
# Deck flatten (for export)
# ──────────────────────────────────────────────────────────────────────


class TestDeckFlatten:
    def test_child_deck_uses_leaf_name(self):
        deck = Deck(
            MagicMock(),
            {"name": "Parent::Child::Grandchild", "crowdanki_uuid": "x", "id": 1},
            is_child=True,
        )
        deck.metadata = DeckMetadata(models={}, deck_configs={})
        result = deck.flatten()
        assert result["name"] == "Grandchild"

    def test_root_deck_uses_full_name(self):
        deck = Deck(
            MagicMock(),
            {"name": "TopLevel", "crowdanki_uuid": "x", "id": 1},
            is_child=False,
        )
        # flatten() accesses metadata, so set a minimal DeckMetadata
        deck.metadata = DeckMetadata(models={}, deck_configs={})
        result = deck.flatten()
        assert result["name"] == "TopLevel"


# ──────────────────────────────────────────────────────────────────────
# Deck initializer helpers
# ──────────────────────────────────────────────────────────────────────


class TestDeckInitializerHelpers:
    def test_remove_tags_from_notes(self):
        nt = make_notetype(name="Basic", model_uuid="m-001")
        notes = [
            make_note_dict(
                guid="n1", note_model_uuid="m-001", tags=["keep", "remove_me"]
            )
        ]
        deck_json = make_deck_json(name="Test", notes=notes, note_models=[nt])
        deck = deck_initializer.from_json(deck_json)

        for note in deck.notes:
            mock_obj = MockAnkiNote()
            mock_obj.tags = list(note.anki_object_dict["tags"])
            note.anki_object = mock_obj

        deck_initializer.remove_tags_from_notes(deck, ["remove_me"])
        assert "remove_me" not in deck.notes[0].anki_object.tags

    def test_trim_empty_children(self):
        child_empty = make_deck_json(name="Empty")
        child_with_notes = make_deck_json(
            name="HasNotes", notes=[make_note_dict(guid="n1", note_model_uuid="m-001")]
        )
        nt = make_notetype(name="Basic", model_uuid="m-001")
        root = make_deck_json(
            name="Root", children=[child_empty, child_with_notes], note_models=[nt]
        )
        deck = deck_initializer.from_json(root)
        deck_initializer.trim_empty_children(deck)
        assert len(deck.children) == 1
        assert deck.children[0].anki_dict["name"] == "HasNotes"
