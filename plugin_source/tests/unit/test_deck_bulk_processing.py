"""Mutation-driven tests for bulk note processing in deck.py.

Targets survivors in:
- ``_bulk_process_all_notes``: new/update categorization, separate new-notes
  deck mapping, missing-model skipping, cancel handling.
- ``_restore_original_note_ids``: safe/conflicted ID restoration and the SQL
  issued to the DB.
- ``_batch_process_notes`` / ``process_single_note``: model-id resolution and
  per-note error fallback.

The chunk-boundary lookup logic itself is covered by ``test_deck_chunking.py``.
"""

from unittest.mock import MagicMock, patch

import pytest
from contextlib import ExitStack

from tests.conftest import create_mock_collection, make_notetype

from crowd_anki.representation import deck as deck_module
from crowd_anki.representation.deck import CHUNK_SIZE, Deck, DeckImportCancelled
from crowd_anki.representation.note import Note
from crowd_anki.representation.note_model import NoteModel
from utils import OperationAbortedError


def _patch_logger(method="info"):
    return patch.object(deck_module.logger, method)


class _Note:
    """Minimal note stand-in carrying a uuid + notetype-model uuid."""

    def __init__(self, uuid, model="m1"):
        self._uuid = uuid
        self.note_model_uuid = model
        self.anki_object_dict = {"guid": uuid, "fields": [], "tags": []}

    def get_uuid(self):
        return self._uuid

    def handle_import_config_changes(self, *args, **kwargs):
        pass


def _make_deck(notes, models=None):
    deck = Deck(lambda *a, **kw: None, {"name": "Test", "id": 1})
    deck.notes = notes
    deck.metadata = MagicMock()
    if models is None:
        models = {"m1": MagicMock()}
    deck.metadata.models = models
    return deck


def _cfg(new_notes_home_deck=None, home_deck=None):
    cfg = MagicMock()
    cfg.new_notes_home_deck = new_notes_home_deck
    cfg.home_deck = home_deck
    return cfg


# ──────────────────────────────────────────────────────────────────────
# _bulk_process_all_notes
# ──────────────────────────────────────────────────────────────────────


class TestBulkProcessAllNotes:
    def _patch_mw(self):
        mw = MagicMock()
        mw.progress.want_cancel.return_value = False
        return patch.object(deck_module, "mw", mw), mw

    def _run(self, deck, notes, col, cfg, note_to_deck_map=None):
        progress = MagicMock()
        mw_patcher, _ = self._patch_mw()
        with (
            mw_patcher,
            patch.object(Note, "bulk_add_notes") as m_add,
            patch.object(Note, "_bulk_update_notes_preserving_placement") as m_pres,
            patch.object(Deck, "_restore_original_note_ids") as m_restore,
        ):
            # Let the real _batch_process_* run; they only touch mocked notes.
            result = deck._bulk_process_all_notes(
                col, notes, cfg, progress, note_to_deck_map or {}
            )
        return result, m_add, m_pres, m_restore

    def test_all_new_notes_batched_to_add(self):
        col = create_mock_collection()
        col.db.all.return_value = []  # no existing notes
        notes = [_Note("n1"), _Note("n2")]
        deck = _make_deck(notes)
        result, m_add, m_pres, m_restore = self._run(deck, notes, col, _cfg())
        # Both notes are new -> bulk_add_notes called with both.
        assert result[0] == 2
        added = m_add.call_args.args[1]
        assert {n.get_uuid() for n in added} == {"n1", "n2"}
        m_restore.assert_called_once()
        m_pres.assert_not_called()

    def test_existing_notes_go_to_update(self):
        col = create_mock_collection()
        # db.all returns (guid, id) for the pre-existing note.
        col.db.all.return_value = [("n1", 100)]
        notes = [_Note("n1"), _Note("n2")]
        deck = _make_deck(notes)
        result, m_add, m_pres, m_restore = self._run(
            deck, notes, col, _cfg(), {"n1": "Deck", "n2": "Deck"}
        )
        assert result[0] == 2
        # n1 is an update -> not added as new.
        added = m_add.call_args.args[1]
        assert [n.get_uuid() for n in added] == ["n2"]
        # updates are preserved-placement
        m_pres.assert_called_once()

    def test_new_notes_deck_mapping_applied(self):
        col = create_mock_collection()
        col.db.all.return_value = []
        notes = [_Note("n1"), _Note("n2")]
        deck = _make_deck(notes)
        cfg = _cfg(new_notes_home_deck="NewDeck", home_deck="Home")
        note_to_deck_map = {"n1": "Home", "n2": "Home::Sub"}
        result, m_add, m_pres, m_restore = self._run(
            deck, notes, col, cfg, note_to_deck_map
        )
        assert result[0] == 2
        added = m_add.call_args.args[1]
        assert {n.get_uuid() for n in added} == {"n1", "n2"}
        assert note_to_deck_map == {"n1": "NewDeck", "n2": "NewDeck::Sub"}

    def test_new_notes_mapping_requires_a_deck_boundary(self):
        col = create_mock_collection()
        col.db.all.return_value = []
        notes = [_Note("n1")]
        deck = _make_deck(notes)
        cfg = _cfg(new_notes_home_deck="NewDeck", home_deck="Home")
        note_to_deck_map = {"n1": "HomeOther"}

        self._run(deck, notes, col, cfg, note_to_deck_map)

        assert note_to_deck_map["n1"] == "NewDeck"

    def test_missing_metadata_returns_empty_processing_result(self):
        col = create_mock_collection()
        deck = _make_deck([_Note("n1")])
        deck.metadata = None

        result = deck._bulk_process_all_notes(
            col, deck.notes, _cfg(), MagicMock(), {"n1": "Home"}
        )

        assert result == (0, None, None)

    def test_missing_model_notes_skipped(self):
        col = create_mock_collection()
        col.db.all.return_value = []
        notes = [_Note("n1", model="m1"), _Note("n2", model="m2")]
        deck = _make_deck(notes)  # metadata.models only has m1
        with _patch_logger("warning") as mock_warn:
            result, m_add, m_pres, m_restore = self._run(deck, notes, col, _cfg())
        assert result[0] == 1
        added = m_add.call_args.args[1]
        assert [n.get_uuid() for n in added] == ["n1"]
        assert mock_warn.called

    def test_temp_deck_created(self):
        col = create_mock_collection()
        col.db.all.return_value = []
        notes = [_Note("n1")]
        deck = _make_deck(notes)
        self._run(deck, notes, col, _cfg())
        # A temp import deck must have been created and tracked.
        assert deck.root_deck_id is not None
        temp_name = [
            d["name"]
            for d in col.decks.all()
            if d["name"].startswith("_ankicollab_import_")
        ]
        assert len(temp_name) == 1

    def test_stale_empty_temp_decks_are_removed_but_filled_ones_are_kept(self):
        col = create_mock_collection()
        col.decks._store[10] = {"id": 10, "name": "_ankicollab_import_empty"}
        col.decks._store[11] = {"id": 11, "name": "_ankicollab_import_has_cards"}
        col.decks._store[12] = {"id": 12, "name": "Normal"}
        col.decks.card_count.side_effect = lambda did, include_subdecks=False: (
            1 if did == 11 else 0
        )
        deck = _make_deck([])

        deck._remove_stale_empty_temp_decks(col)

        assert 10 not in col.decks._store
        assert 11 in col.decks._store
        assert 12 in col.decks._store

    def test_cancel_mid_processing_aborts_before_writing_anything(self):
        col = create_mock_collection()
        col.db.all.return_value = []
        notes = [_Note(f"n{i}") for i in range(50)]
        deck = _make_deck(notes)
        progress = MagicMock()

        mw_patcher, mw = self._patch_mw()
        mw.progress.want_cancel.return_value = True

        with (
            mw_patcher,
            patch.object(Note, "bulk_add_notes") as m_add,
            patch.object(Note, "_bulk_update_notes_preserving_placement") as m_upd,
            patch.object(Deck, "_restore_original_note_ids") as m_restore,
            patch.object(Deck, "_cleanup_temp_deck") as m_cleanup,
        ):
            with pytest.raises(DeckImportCancelled):
                deck._bulk_process_all_notes(col, notes, _cfg(), progress, {})

        # A cancelled import must not write notes, cards or IDs.
        m_add.assert_not_called()
        m_upd.assert_not_called()
        m_restore.assert_not_called()
        # The empty temp deck is removed instead of being left behind.
        m_cleanup.assert_called_once()
        assert m_cleanup.call_args.args[1] == deck.root_deck_id

    def test_bulk_write_failure_cleans_up_the_temp_deck(self):
        col = create_mock_collection()
        col.db.all.return_value = []
        notes = [_Note("n1")]
        deck = _make_deck(notes)
        progress = MagicMock()

        mw_patcher, _ = self._patch_mw()
        with (
            mw_patcher,
            patch.object(Note, "bulk_add_notes", side_effect=RuntimeError("disk full")),
            patch.object(Deck, "_restore_original_note_ids"),
            patch.object(Deck, "_cleanup_temp_deck") as m_cleanup,
        ):
            with pytest.raises(RuntimeError, match="disk full"):
                deck._bulk_process_all_notes(col, notes, _cfg(), progress, {})

        m_cleanup.assert_called_once()
        assert m_cleanup.call_args.args[1] == deck.root_deck_id
        assert m_cleanup.call_args.args[3] == "bulk_write_failure"


# ──────────────────────────────────────────────────────────────────────
# _restore_original_note_ids
# ──────────────────────────────────────────────────────────────────────


class TestRestoreOriginalNoteIds:
    def _note_with_id(self, uuid, original_id, current_id=1000):
        n = _Note(uuid)
        n._original_id = original_id
        n.anki_object = MagicMock()
        n.anki_object.id = current_id
        return n

    def test_no_notes_returns(self):
        col = create_mock_collection()
        deck = _make_deck([])
        deck._restore_original_note_ids(col, [])
        col.db.all.assert_not_called()
        col.db.execute.assert_not_called()

    def test_notes_without_original_id_skipped(self):
        col = create_mock_collection()
        deck = _make_deck([])
        n = _Note("n1")
        with _patch_logger("debug") as mock_debug:
            deck._restore_original_note_ids(col, [n])
        col.db.execute.assert_not_called()
        assert mock_debug.called

    def test_safe_notes_restored(self):
        col = create_mock_collection()
        col.db.all.return_value = []  # no original IDs are taken
        deck = _make_deck([])
        notes = [
            self._note_with_id("n1", 111, current_id=1000),
            self._note_with_id("n2", 222, current_id=1001),
        ]
        deck._restore_original_note_ids(col, notes)
        assert col.db.execute.call_count == 2
        notes_sql, *notes_params = col.db.execute.call_args_list[0].args
        cards_sql, *cards_params = col.db.execute.call_args_list[1].args
        assert (
            notes_sql
            == "UPDATE notes SET id = CASE id WHEN ? THEN ? WHEN ? THEN ? END WHERE id IN (?, ?);"
        )
        assert (
            cards_sql
            == "UPDATE cards SET nid = CASE nid WHEN ? THEN ? WHEN ? THEN ? END WHERE nid IN (?, ?);"
        )
        assert tuple(notes_params) == (1000, 111, 1001, 222, 1000, 1001)
        assert tuple(cards_params) == (1000, 111, 1001, 222, 1000, 1001)
        assert notes[0].anki_object.id == 111
        assert notes[1].anki_object.id == 222
        assert not hasattr(notes[0], "_original_id")

    @pytest.mark.parametrize(
        "bad_id",
        ["1 END; DROP TABLE notes; --", True, 1.5, -1, 0, None],
    )
    def test_invalid_or_injection_original_ids_rejected_and_cleaned(self, bad_id):
        col = create_mock_collection()
        deck = _make_deck([])
        n = self._note_with_id("n1", bad_id, current_id=1000)

        deck._restore_original_note_ids(col, [n])

        col.db.all.assert_not_called()
        col.db.execute.assert_not_called()
        assert n.anki_object.id == 1000
        assert not hasattr(n, "_original_id")

    @pytest.mark.parametrize(
        ("note_count", "expected_update_calls"),
        [(300, 2), (301, 4)],
    )
    def test_restore_update_chunks_respect_sqlite_variable_limit(
        self, note_count, expected_update_calls
    ):
        col = create_mock_collection()
        col.db.all.return_value = []
        deck = _make_deck([])
        notes = [
            self._note_with_id(f"n{i}", 10_000 + i, current_id=50_000 + i)
            for i in range(note_count)
        ]

        deck._restore_original_note_ids(col, notes)

        assert col.db.execute.call_count == expected_update_calls
        for c in col.db.execute.call_args_list:
            assert len(c.args) - 1 <= 900

    def test_conflicted_notes_not_restored(self):
        col = create_mock_collection()
        # original id 111 is already taken by another note.
        col.db.all.return_value = [(111,)]
        deck = _make_deck([])
        notes = [self._note_with_id("n1", 111, current_id=1000)]
        with _patch_logger("warning") as mock_warn:
            deck._restore_original_note_ids(col, notes)
        col.db.execute.assert_not_called()
        assert notes[0].anki_object.id == 1000  # kept the new id
        assert mock_warn.called

    def test_duplicate_original_ids_are_not_restored(self):
        col = create_mock_collection()
        col.db.all.return_value = []
        deck = _make_deck([])
        notes = [
            self._note_with_id("n1", 111, current_id=1000),
            self._note_with_id("n2", 111, current_id=1001),
        ]

        with _patch_logger("warning") as mock_warn:
            deck._restore_original_note_ids(col, notes)

        col.db.execute.assert_not_called()
        assert [note.anki_object.id for note in notes] == [1000, 1001]
        assert not any(hasattr(note, "_original_id") for note in notes)
        mock_warn.assert_called_once()

    def test_sql_variable_limit_chunking(self):
        col = create_mock_collection()
        col.db.all.return_value = []  # none taken
        deck = _make_deck([])
        # More notes than SQL_VARIABLE_LIMIT (900) -> multiple lookups.
        notes = [self._note_with_id(f"n{i}", 1000 + i) for i in range(950)]
        deck._restore_original_note_ids(col, notes)
        # Lookups in chunks of 900: ceil(950/900) = 2 SELECT lookups.
        select_calls = [
            c for c in col.db.all.call_args_list if c.args[0].startswith("SELECT")
        ]
        assert len(select_calls) == 2


# ──────────────────────────────────────────────────────────────────────
# _batch_process_notes / process_single_note
# ──────────────────────────────────────────────────────────────────────


class TestBatchProcessNotes:
    def test_new_note_model_id_resolved(self):
        col = create_mock_collection()
        model = make_notetype(name="Basic", fields=["A", "B"], model_id=5)
        col.models.add(model)
        note_model = NoteModel(model)
        note = _Note("n1")

        deck = _make_deck([note])
        # model id present in anki_dict -> no UUID fetch needed.
        note_model.anki_dict["id"] = 5
        with patch.object(deck_module, "AnkiNote") as mock_anki_note:
            deck._batch_process_new_notes([note], col, note_model, _cfg(), 100)
        # AnkiNote constructed for a new note (no id kwarg) and model id set.
        kwargs = mock_anki_note.call_args.kwargs
        assert "id" not in kwargs

    def test_new_note_model_missing_id_fetches_by_uuid(self):
        col = create_mock_collection()
        model = make_notetype(name="Basic", fields=["A", "B"], model_id=5)
        col.models.add(model)
        note_model = NoteModel(model)
        note_model.anki_dict["id"] = None  # force UUID-based fetch
        note = _Note("n1")

        deck = _make_deck([note])
        with patch.object(deck_module, "AnkiNote") as mock_anki_note:
            deck._batch_process_new_notes([note], col, note_model, _cfg(), 100)
        # Model id must have been resolved from the collection.
        assert note_model.anki_dict["id"] == 5

    def test_missing_model_id_drops_the_note(self):
        col = create_mock_collection()  # empty model store
        note_model = NoteModel(
            make_notetype(name="Basic", fields=["A", "B"], model_id=99)
        )
        note_model.anki_dict["id"] = None
        note = _Note("n1")
        batch = [note]
        deck = _make_deck([note])
        with patch.object(deck_module, "AnkiNote"):
            with _patch_logger("warning") as mock_warn:
                deck._batch_process_new_notes(batch, col, note_model, _cfg(), 100)
        assert mock_warn.called
        # A note that could not be prepared must never be added.
        assert batch == []

    def test_a_failing_note_is_dropped_while_others_survive(self):
        col = create_mock_collection()
        model = make_notetype(name="Basic", fields=["A", "B"], model_id=5)
        col.models.add(model)
        note_model = NoteModel(model)
        note_model.anki_dict["id"] = 5
        good_a, bad, good_b = _Note("a"), _Note("bad"), _Note("b")
        bad.handle_import_config_changes = MagicMock(side_effect=ValueError("boom"))
        batch = [good_a, bad, good_b]
        deck = _make_deck(batch)

        with patch.object(deck_module, "AnkiNote") as mock_anki_note:
            with _patch_logger("warning"):
                deck._batch_process_new_notes(batch, col, note_model, _cfg(), 100)

        assert [note.get_uuid() for note in batch] == ["a", "b"]
        # good_a must NOT be re-processed in the fallback loop after bad fails.
        assert mock_anki_note.call_count == 3

    def test_attribute_allowlist_and_mid_mod_applied(self):
        col = create_mock_collection()
        model = make_notetype(name="Basic", fields=["A", "B"], model_id=5)
        col.models.add(model)
        note_model = NoteModel(model)
        note = _Note("n1")
        note.anki_object_dict = {
            "id": 777,
            "guid": "n1",
            "fields": ["f1", "f2"],
            "tags": ["t1"],
            "flags": 1,
            "data": "d",
            "col": "evil_col",
            "_model": "evil_model",
            "_fmap": "evil_fmap",
            "usn": -999,
            "__type__": "Note",
        }
        deck = _make_deck([note])

        from types import SimpleNamespace

        created_obj = SimpleNamespace(existing=True)
        with patch.object(deck_module, "AnkiNote", return_value=created_obj):
            deck._batch_process_new_notes([note], col, note_model, _cfg(), 123456)

        assert note._original_id == 777
        assert created_obj.guid == "n1"
        assert created_obj.fields == ["f1", "f2"]
        assert created_obj.tags == ["t1"]
        assert created_obj.flags == 1
        assert created_obj.data == "d"
        assert created_obj.mid == 5
        assert created_obj.mod == 123456
        for forbidden in ("col", "_model", "_fmap", "usn", "__type__", "id"):
            assert forbidden not in created_obj.__dict__


class TestOptimizedNotetypeChanges:
    def test_large_batch_failure_falls_back_to_chunked_changes(self):
        deck = _make_deck([])
        collection = create_mock_collection()
        note_ids = list(range(5001))

        def apply_change(_collection, _old_mid, _new_mid, batch):
            return len(batch) <= 1000

        with patch.object(
            deck, "_apply_notetype_change", side_effect=apply_change
        ) as apply:
            assert (
                deck._apply_notetype_change_optimized(collection, 1, 2, note_ids)
                is True
            )

        assert apply.call_count == 7
        assert len(apply.call_args_list[1].args[3]) == 1000
        assert len(apply.call_args_list[-1].args[3]) == 1
