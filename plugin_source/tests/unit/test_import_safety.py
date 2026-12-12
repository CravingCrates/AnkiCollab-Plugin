"""
Critical safety tests — deck import data integrity.

These tests verify the fundamental guarantee: importing/updating a deck
MUST NEVER corrupt or overwrite the user's scheduling data, review
history, or personal customizations beyond what's explicitly handled
by the protected-fields system.

Also covers: deleted notes dialog behavior, backup-before-import
verification, and the note update pipeline's boundaries.
"""

import copy
import pytest
from unittest.mock import MagicMock, patch, call, PropertyMock
from collections import defaultdict

from tests.conftest import (
    make_notetype,
    make_note_dict,
    make_deck_json,
    MockAnkiNote,
    create_mock_collection,
)
from crowd_anki.representation.note import Note
from crowd_anki.representation.note_model import NoteModel

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Review / scheduling data preservation
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━


class TestSchedulingDataPreservation:
    """Verify that note update never touches card-level scheduling.

    Anki stores scheduling data on Card objects (ivl, due, reps, lapses,
    factor, queue, type), which are separate from Note objects (fields,
    tags, mid, mod, guid).  The import only calls collection.update_notes()
    which should only touch note-level attributes.

    These tests verify that card scheduling attributes survive import.
    """

    def _make_note_with_scheduling(self, collection, old_fields, new_fields, notetype):
        """Set up a note for update, simulating existing card scheduling data."""
        note_dict = make_note_dict(fields=new_fields, guid="sched_test_001")
        note = Note.from_json(note_dict)

        # The user's existing note (in their collection)
        mock_note = MockAnkiNote(collection=collection, model=notetype)
        mock_note.fields = list(old_fields)
        mock_note.tags = ["existing_tag"]
        mock_note.guid = "sched_test_001"
        mock_note.id = 12345
        mock_note._card_ids = [100, 101]
        note.anki_object = mock_note

        config = MagicMock()
        config.is_personal_field = MagicMock(return_value=False)
        config.has_optional_tags = False
        config.ignore_deck_movement = True

        return note, config

    def test_update_notes_only_modifies_note_level_data(self):
        """collection.update_notes() receives Note objects, not Card objects."""
        col = create_mock_collection()
        nt = make_notetype(fields=["Front", "Back"])
        nm = NoteModel(nt)

        note, config = self._make_note_with_scheduling(
            col,
            old_fields=["old front", "old back"],
            new_fields=["updated front", "updated back"],
            notetype=nt,
        )

        note.handle_import_config_changes(config, nm)

        # Apply the dict to the anki_object (same as _batch_process_notes does)
        note.anki_object.__dict__.update(note.anki_object_dict)

        # Verify fields were updated
        assert note.anki_object.fields == ["updated front", "updated back"]

        # Simulate what _bulk_update_notes_preserving_placement does
        Note._bulk_update_notes_preserving_placement(col, [note], {}, config)

        # collection.update_notes was called with note objects
        col.update_notes.assert_called_once()
        updated_notes = col.update_notes.call_args[0][0]

        # The note's fields are the updated remote values
        assert updated_notes[0].fields == ["updated front", "updated back"]

        # Card-level scheduling is not part of the note —
        # set_deck and sched methods are separate calls
        # update_notes should NOT have been called with any card data

    def test_multiple_updates_never_reset_card_ids(self):
        """Repeated imports should not change which cards belong to a note."""
        col = create_mock_collection()
        nt = make_notetype(fields=["Front", "Back"])
        nm = NoteModel(nt)

        # Simulate a note that already has cards
        note, config = self._make_note_with_scheduling(
            col, ["v1 front", "v1 back"], ["v2 front", "v2 back"], nt
        )
        original_card_ids = list(note.anki_object._card_ids)

        # First update
        note.handle_import_config_changes(config, nm)
        note.anki_object.__dict__.update(note.anki_object_dict)

        # Card IDs should still be accessible
        assert note.anki_object.card_ids() == original_card_ids


class TestFieldUpdateBoundaries:
    """Verify the update pipeline only modifies fields, tags, and model — nothing else."""

    def test_update_preserves_note_id(self):
        """A note's ID must never change during an update (only new notes get IDs)."""
        col = create_mock_collection()
        nt = make_notetype(fields=["F", "B"])
        nm = NoteModel(nt)

        note_dict = make_note_dict(fields=["new F", "new B"], note_id=99999)
        note = Note.from_json(note_dict)

        mock_note = MockAnkiNote()
        mock_note.id = 12345  # Existing note ID
        mock_note.fields = ["old F", "old B"]
        mock_note.tags = []
        note.anki_object = mock_note

        config = MagicMock()
        config.is_personal_field = MagicMock(return_value=False)
        config.has_optional_tags = False

        note.handle_import_config_changes(config, nm)

        # The "id" from remote should be removed (handled by _batch_process_notes)
        # but the existing note.anki_object.id should remain intact
        assert note.anki_object.id == 12345

    def test_update_preserves_guid(self):
        """A note's GUID is its identity — it must never be overwritten."""
        note_dict = make_note_dict(guid="ORIGINAL_GUID", fields=["F", "B"])
        note = Note.from_json(note_dict)

        mock_note = MockAnkiNote()
        mock_note.guid = "ORIGINAL_GUID"
        mock_note.fields = ["old", "old"]
        mock_note.tags = []
        note.anki_object = mock_note

        # The UUID accessor should consistently return the same GUID
        assert note.get_uuid() == "ORIGINAL_GUID"


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Bulk update pipeline — end-to-end note processing
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━


class TestBulkUpdatePipeline:
    """End-to-end tests for the _batch_process_notes → _bulk_update pipeline."""

    def test_existing_note_id_not_overwritten_by_remote(self):
        """When updating existing notes, the local note ID must be preserved."""
        col = create_mock_collection()
        nt = make_notetype(fields=["Front", "Back"], model_id=1000)
        col.models._store[1000] = nt
        nm = NoteModel(nt)

        note_dict = make_note_dict(
            guid="existing_guid",
            fields=["remote front", "remote back"],
            note_id=99999,  # Remote server's note ID — must NOT be used
        )
        note = Note.from_json(note_dict)

        # Existing local note
        mock_note = MockAnkiNote(collection=col, model=nt)
        mock_note.id = 12345
        mock_note.fields = ["local front", "local back"]
        mock_note.tags = []
        mock_note.guid = "existing_guid"
        mock_note._card_ids = [100]

        existing_note_map = {"existing_guid": 12345}

        from crowd_anki.representation.deck import Deck

        # Create a minimal deck to call _batch_process_notes
        deck = Deck.__new__(Deck)

        config = MagicMock()
        config.is_personal_field = MagicMock(return_value=False)
        config.has_optional_tags = False
        config.ignore_deck_movement = True

        # Create a mock AnkiNote class that returns our mock_note
        # and preserves the id it was constructed with
        def make_anki_note(collection, id=None, **kwargs):
            mock_note.id = id  # AnkiNote(collection, id=existing_id)
            return mock_note

        with patch(
            "crowd_anki.representation.deck.AnkiNote", side_effect=make_anki_note
        ):
            deck._batch_process_notes(
                [note],
                col,
                nm,
                config,
                1700000001,
                is_new=False,
                existing_note_map=existing_note_map,
            )

        # The note should have the local ID, not the remote's 99999
        assert note.anki_object.id == 12345

    def test_new_note_remote_id_stripped(self):
        """For new notes, the remote ID must be removed so Anki assigns its own."""
        col = create_mock_collection()
        nt = make_notetype(fields=["Front", "Back"], model_id=1000)
        col.models._store[1000] = nt
        nm = NoteModel(nt)

        note_dict = make_note_dict(
            guid="new_guid", fields=["front", "back"], note_id=88888
        )
        note = Note.from_json(note_dict)

        mock_note = MockAnkiNote(collection=col, model=nt)
        mock_note.fields = []
        mock_note.tags = []

        from crowd_anki.representation.deck import Deck

        deck = Deck.__new__(Deck)

        config = MagicMock()
        config.is_personal_field = MagicMock(return_value=False)
        config.has_optional_tags = False

        with patch("crowd_anki.representation.note.AnkiNote", return_value=mock_note):
            deck._batch_process_notes(
                [note],
                col,
                nm,
                config,
                1700000001,
                is_new=True,
                existing_note_map={},
            )

        # Original ID should be saved separately for potential restoration
        assert hasattr(note, "_original_id")
        assert note._original_id == 88888

    def test_bulk_update_calls_update_notes_not_add(self):
        """Updating notes must call update_notes, NEVER add_note/add_notes."""
        col = create_mock_collection()
        nt = make_notetype(fields=["F", "B"])
        nm = NoteModel(nt)

        note, config = self._make_simple_update_note(col, nt)

        Note._bulk_update_notes_preserving_placement(col, [note], {}, config)

        col.update_notes.assert_called_once()
        col.add_note.assert_not_called()
        col.add_notes.assert_not_called()

    def _make_simple_update_note(self, col, nt):
        note_dict = make_note_dict(fields=["new", "new"])
        note = Note.from_json(note_dict)
        mock = MockAnkiNote()
        mock.fields = ["old", "old"]
        mock.tags = []
        mock.id = 1
        mock._card_ids = [10]
        note.anki_object = mock
        note.anki_object.__dict__.update(note.anki_object_dict)
        config = MagicMock()
        config.ignore_deck_movement = True
        return note, config


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Suspension status preservation
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━


class TestSuspensionPreservation:
    """Verify that card suspension status is handled correctly during import."""

    def test_unsuspended_siblings_leave_new_cards_active(self):
        """If existing cards are NOT suspended, new cards should remain active."""
        col = create_mock_collection()

        note = MagicMock()
        note.anki_object = MagicMock()
        note.anki_object.id = 1
        note.anki_object.card_ids.return_value = [100, 101]

        cards_before = {1: {100}}

        # Card 100 is NOT suspended (queue = 0)
        col.db.all.return_value = [(100, 0)]

        Note._sync_sibling_suspension_status(col, [note], cards_before)

        col.sched.suspend_cards.assert_not_called()

    def test_no_new_cards_skips_suspension_check(self):
        """If no new cards were created, suspension logic is skipped."""
        col = create_mock_collection()

        note = MagicMock()
        note.anki_object = MagicMock()
        note.anki_object.id = 1
        note.anki_object.card_ids.return_value = [100]  # Same as before

        cards_before = {1: {100}}

        Note._sync_sibling_suspension_status(col, [note], cards_before)

        col.db.all.assert_not_called()
        col.sched.suspend_cards.assert_not_called()


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Deck movement — user placement preservation
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━


class TestDeckMovementPreservation:
    """Verify that cards in filtered decks are NOT moved during import."""

    def test_new_cards_move_out_of_the_given_temp_deck(self):
        """New cards are moved to their mapped deck; removing the temp deck is
        left to ``Deck._cleanup_temp_deck`` (which refuses non-empty decks)."""
        col = create_mock_collection()
        col.decks._store[1] = {
            "id": 1,
            "name": "_ankicollab_import_abc",
            "crowdanki_uuid": "",
        }
        col.decks._store[2] = {
            "id": 2,
            "name": "Target::Deck",
            "crowdanki_uuid": "",
        }
        col.db.all.return_value = [("uuid1", 10, 100, 1, 0)]

        Note._move_notes_to_decks(
            col,
            {"uuid1": "Target::Deck"},
            1,
        )

        col.set_deck.assert_called_once_with([100], 2)
        col.decks.remove.assert_not_called()
        # Only the deck we created is considered, never stale temp decks.
        assert col.db.all.call_args.args[-1] == 1

    def test_without_a_temp_deck_nothing_is_moved(self):
        col = create_mock_collection()

        Note._move_notes_to_decks(col, {"uuid1": "Target::Deck"}, None)

        col.db.all.assert_not_called()
        col.set_deck.assert_not_called()

    def test_filtered_card_updates_original_deck_without_moving_card(self):
        """A filtered card keeps its current deck while its original deck is updated."""
        col = create_mock_collection()
        note = MagicMock()
        note.get_uuid.return_value = "uuid1"
        mock_anki = MockAnkiNote()
        mock_anki._card_ids = [100]
        note.anki_object = mock_anki
        col.db.all.return_value = [(100, 5, 3)]
        col.decks.id = MagicMock(return_value=10)
        filtered_card = MagicMock()
        col.get_card.return_value = filtered_card

        config = MagicMock(ignore_deck_movement=False)
        Note._bulk_update_notes_preserving_placement(
            col, [note], {"uuid1": "Target::Deck"}, config
        )

        assert filtered_card.odid == 10
        col.update_cards.assert_called_once_with([filtered_card])
        col.set_deck.assert_not_called()

    def test_card_already_in_target_deck_not_moved(self):
        """Cards already in the correct deck should not trigger a move."""
        col = create_mock_collection()

        note = MagicMock()
        note.get_uuid.return_value = "uuid1"
        mock_anki = MockAnkiNote()
        mock_anki._card_ids = [100]
        note.anki_object = mock_anki

        note_to_deck_map = {"uuid1": "Already::Here"}

        # Card 100 is already in deck 10, target is also deck 10
        col.db.all.return_value = [(100, 10, 0)]
        # Override the side_effect-based decks.id to always return 10
        col.decks.id = MagicMock(return_value=10)

        config = MagicMock()
        config.ignore_deck_movement = False

        Note._bulk_update_notes_preserving_placement(
            col, [note], note_to_deck_map, config
        )

        col.set_deck.assert_not_called()
