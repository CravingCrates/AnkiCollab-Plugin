"""Tests for export_manager.py — regex patterns, media validation, helpers."""

import os
import requests
import export_manager
from typing import cast
import pytest
from unittest.mock import MagicMock, patch

from export_manager import (
    COMPILED_SOUND_REGEXES,
    COMPILED_HTML_MEDIA_REGEXES,
    ALL_COMPILED_MEDIA_REGEXES,
    _is_valid_media_file,
    _filter_valid_filename_mapping,
    _compute_media_reference_updates,
    _apply_media_reference_updates,
    update_media_references,
    update_notetype_media_references,
    get_maintainer_data,
    get_note_guid_from_id,
    get_note_id_from_guid,
    get_server_missing_media,
    _create_deck_op,
    _on_export_media_optimized,
    _on_suggest_deck_submitted,
    _on_suggest_media_only_optimized,
    _on_suggest_media_optimized,
    _start_media_upload,
    _sync_optimize_media_and_update_refs,
    _sync_run_async,
    handle_media_references,
    schedule_media_reference_updates,
    _handle_operation_aborted,
    ASYNC_MEDIA_REF_THRESHOLD,
    BATCH_UPDATE_NOTES_SIZE,
)
from utils import OperationAbortedError
from crowd_anki.representation.deck import Deck

# ──────────────────────────────────────────────────────────────────────
# Constants → behavior at the boundaries (not tautological `> 0` checks)
# ──────────────────────────────────────────────────────────────────────


class TestBatchUpdateNotesSize:
    """BATCH_UPDATE_NOTES_SIZE controls the batch size for mw.col.update_notes.

    Construct exactly N-1 / N / N+1 notes-to-save and assert the batching loop
    produces the correct number of batches and batch sizes at each boundary.
    """

    @pytest.fixture
    def media_dir(self, tmp_path):
        d = tmp_path / "media"
        d.mkdir()
        (d / "new.mp3").write_bytes(b"x" * 100)  # valid (>= 100 bytes)
        return d

    def _make_updates(self, n):
        return [
            {
                "note_id": i,
                "note_guid": f"guid_{i}",
                "fields": [f"front {i}", "back"],
                "old_fields": ["front", "back"],
                "mod": 1234,
                "old_filenames": ["old.mp3"],
            }
            for i in range(n)
        ]

    def _run(self, mw_mock, n, media_dir):
        results = {
            "updates": self._make_updates(n),
            "filename_mapping": {"old.mp3": "new.mp3"},
        }
        mw_mock.col.media.dir.return_value = str(media_dir)

        class _Note:
            def __init__(self, nid):
                self.id = nid
                self.mod = 1234
                self.fields = ["front", "back"]

        mw_mock.col.get_note.side_effect = lambda nid: _Note(nid)
        mw_mock.col.update_notes.reset_mock()

        count, _opchanges = _apply_media_reference_updates(results)
        batch_sizes = [
            len(call.kwargs["notes"])
            for call in mw_mock.col.update_notes.call_args_list
        ]
        return count, batch_sizes

    def test_one_less_than_batch_size(self, mw_mock, media_dir):
        count, batch_sizes = self._run(mw_mock, BATCH_UPDATE_NOTES_SIZE - 1, media_dir)
        assert count == BATCH_UPDATE_NOTES_SIZE - 1
        assert batch_sizes == [BATCH_UPDATE_NOTES_SIZE - 1]

    def test_exactly_batch_size(self, mw_mock, media_dir):
        count, batch_sizes = self._run(mw_mock, BATCH_UPDATE_NOTES_SIZE, media_dir)
        assert count == BATCH_UPDATE_NOTES_SIZE
        assert batch_sizes == [BATCH_UPDATE_NOTES_SIZE]

    def test_one_more_than_batch_size(self, mw_mock, media_dir):
        count, batch_sizes = self._run(mw_mock, BATCH_UPDATE_NOTES_SIZE + 1, media_dir)
        assert count == BATCH_UPDATE_NOTES_SIZE + 1
        assert batch_sizes == [BATCH_UPDATE_NOTES_SIZE, 1]

    def test_two_batches_exactly(self, mw_mock, media_dir):
        count, batch_sizes = self._run(mw_mock, 2 * BATCH_UPDATE_NOTES_SIZE, media_dir)
        assert count == 2 * BATCH_UPDATE_NOTES_SIZE
        assert batch_sizes == [BATCH_UPDATE_NOTES_SIZE, BATCH_UPDATE_NOTES_SIZE]


class TestAsyncMediaRefThreshold:
    """ASYNC_MEDIA_REF_THRESHOLD decides sync vs async reference updates.

    Just below the threshold the synchronous path must be taken; at and above
    it the async (QueryOp) path must be taken.
    """

    def _run(self, mw_mock, n, force_async=False):
        filename_mapping = {f"old_{i}": f"new_{i}" for i in range(n)}
        media_files = [(f"old_{i}", f"note_{i}") for i in range(n)]
        continuation = MagicMock()
        with (
            patch(
                "export_manager.update_media_references", return_value=(n, None)
            ) as mock_sync,
            patch("export_manager.QueryOp") as mock_qop,
        ):
            schedule_media_reference_updates(
                cast(Deck, None),
                filename_mapping,
                media_files,
                None,
                continuation,
                force_async=force_async,
            )
        return mock_sync, mock_qop, continuation

    def test_below_threshold_uses_sync_path(self, mw_mock):
        mock_sync, mock_qop, cont = self._run(mw_mock, ASYNC_MEDIA_REF_THRESHOLD - 1)
        mock_sync.assert_called_once()
        mock_qop.assert_not_called()
        cont.assert_called_once()

    def test_at_threshold_uses_async_path(self, mw_mock):
        mock_sync, mock_qop, cont = self._run(mw_mock, ASYNC_MEDIA_REF_THRESHOLD)
        mock_sync.assert_not_called()
        mock_qop.assert_called_once()
        cont.assert_not_called()  # runs via QueryOp, which is mocked out

    def test_above_threshold_uses_async_path(self, mw_mock):
        mock_sync, mock_qop, cont = self._run(mw_mock, ASYNC_MEDIA_REF_THRESHOLD + 1)
        mock_sync.assert_not_called()
        mock_qop.assert_called_once()
        cont.assert_not_called()

    def test_force_async_overrides_small_set(self, mw_mock):
        mock_sync, mock_qop, cont = self._run(mw_mock, 1, force_async=True)
        mock_sync.assert_not_called()
        mock_qop.assert_called_once()
        cont.assert_not_called()

    def test_async_operation_receives_collection_and_preserves_mapping(self, mw_mock):
        continuation = MagicMock()
        result = {"updates": [], "count": 0}
        with (
            patch("export_manager.QueryOp") as mock_qop,
            patch(
                "export_manager._compute_media_reference_updates", return_value=result
            ) as compute,
            patch(
                "export_manager._apply_media_reference_updates",
                return_value=(3, ["change"]),
            ) as apply,
        ):
            schedule_media_reference_updates(
                cast(Deck, None),
                {"old.mp3": "new.mp3"},
                [("old.mp3", "note-1")],
                "editor",
                continuation,
                force_async=True,
            )

            operation = mock_qop.call_args.kwargs["op"]
            background_result = operation(mw_mock.col)
            assert background_result["filename_mapping"] == {"old.mp3": "new.mp3"}
            assert compute.call_args.args[:3] == (
                mw_mock.col,
                {"old.mp3": "new.mp3"},
                [("old.mp3", "note-1")],
            )
            assert callable(compute.call_args.args[3])

            success = mock_qop.call_args.kwargs["success"]
            success(background_result)

        apply.assert_called_once_with(background_result, "editor")
        continuation.assert_called_once_with(3, ["change"])

    def test_empty_mapping_completes_without_background_work(self, mw_mock):
        continuation = MagicMock()
        with patch("export_manager.QueryOp") as mock_qop:
            schedule_media_reference_updates(
                cast(Deck, None), {}, [("old.mp3", "note-1")], None, continuation
            )

        mock_qop.assert_not_called()
        continuation.assert_called_once_with(0, None)

    def test_async_apply_failure_reports_no_updates(self, mw_mock):
        continuation = MagicMock()
        with (
            patch("export_manager.QueryOp") as mock_qop,
            patch(
                "export_manager._compute_media_reference_updates",
                return_value={"updates": []},
            ),
            patch(
                "export_manager._apply_media_reference_updates",
                side_effect=RuntimeError("apply failed"),
            ),
        ):
            schedule_media_reference_updates(
                cast(Deck, None),
                {"old.mp3": "new.mp3"},
                [("old.mp3", "note-1")],
                None,
                continuation,
                force_async=True,
            )
            result = mock_qop.call_args.kwargs["op"](mw_mock.col)
            mock_qop.call_args.kwargs["success"](result)

        continuation.assert_called_once_with(0, None)


# ──────────────────────────────────────────────────────────────────────
# Media regex patterns
# ──────────────────────────────────────────────────────────────────────


class TestMediaRegexes:
    # ---- sound patterns ----
    def test_sound_regex_simple(self):
        text = "[sound:audio.mp3]"
        for regex in COMPILED_SOUND_REGEXES:
            m = regex.search(text)
            if m:
                assert m.group("fname") == "audio.mp3"
                return
        pytest.fail("No sound regex matched")

    def test_sound_regex_with_path(self):
        text = "[sound:subdir/audio file.mp3]"
        matched = False
        for regex in COMPILED_SOUND_REGEXES:
            m = regex.search(text)
            if m:
                assert "audio file.mp3" in m.group("fname")
                matched = True
        assert matched

    def test_sound_regex_case_insensitive(self):
        text = "[Sound:Test.MP3]"
        matched = any(r.search(text) for r in COMPILED_SOUND_REGEXES)
        assert matched

    # ---- HTML media patterns ----
    def test_img_src_double_quoted(self):
        text = '<img src="photo.jpg">'
        found = False
        for regex in COMPILED_HTML_MEDIA_REGEXES:
            m = regex.search(text)
            if m:
                assert m.group("fname") == "photo.jpg"
                found = True
        assert found

    def test_img_src_single_quoted(self):
        text = "<img src='photo.png'>"
        found = False
        for regex in COMPILED_HTML_MEDIA_REGEXES:
            m = regex.search(text)
            if m:
                assert m.group("fname") == "photo.png"
                found = True
        assert found

    def test_img_src_unquoted(self):
        text = "<img src=photo.gif>"
        found = any(r.search(text) for r in COMPILED_HTML_MEDIA_REGEXES)
        assert found

    def test_audio_src(self):
        text = '<audio src="clip.mp3">'
        found = any(r.search(text) for r in COMPILED_HTML_MEDIA_REGEXES)
        assert found

    def test_object_data(self):
        text = '<object data="file.svg"></object>'
        found = any(r.search(text) for r in COMPILED_HTML_MEDIA_REGEXES)
        assert found

    def test_no_match_on_plain_text(self):
        text = "Just some plain text with no media references"
        found = any(r.search(text) for r in ALL_COMPILED_MEDIA_REGEXES)
        assert not found

    def test_multiple_images_in_field(self):
        text = '<img src="a.jpg"> some text <img src="b.png">'
        fnames = []
        for regex in COMPILED_HTML_MEDIA_REGEXES:
            for m in regex.finditer(text):
                fnames.append(m.group("fname"))
        assert "a.jpg" in fnames
        assert "b.png" in fnames

    def test_replace_field_media_avoids_substring_corruption(self):
        text = '<img src="a.png"> <img src="extra.png"> [sound:a.png]'
        updated = export_manager._replace_field_media(text, {"a.png": "renamed.webp"})
        assert (
            updated
            == '<img src="renamed.webp"> <img src="extra.png"> [sound:renamed.webp]'
        )


# ──────────────────────────────────────────────────────────────────────
# _is_valid_media_file
# ──────────────────────────────────────────────────────────────────────


class TestIsValidMediaFile:
    def test_valid_file(self, tmp_path):
        f = tmp_path / "valid.png"
        f.write_bytes(b"\x00" * 200)
        assert _is_valid_media_file(str(f)) is True

    def test_too_small_file(self, tmp_path):
        f = tmp_path / "tiny.png"
        f.write_bytes(b"\x00" * 50)  # < 100 bytes
        assert _is_valid_media_file(str(f)) is False

    def test_missing_file(self):
        assert _is_valid_media_file("/does/not/exist.png") is False

    def test_none_path(self):
        assert _is_valid_media_file(cast(str, None)) is False

    def test_exactly_100_bytes(self, tmp_path):
        f = tmp_path / "exact.png"
        f.write_bytes(b"\x00" * 100)
        assert _is_valid_media_file(str(f)) is True


# ──────────────────────────────────────────────────────────────────────
# _filter_valid_filename_mapping
# ──────────────────────────────────────────────────────────────────────


class TestFilterValidFilenameMapping:
    def test_empty_mapping(self):
        assert _filter_valid_filename_mapping({}) == {}

    def test_filters_invalid_files(self, tmp_path, mw_mock):
        # Create one valid and one invalid file
        valid = tmp_path / "good.png"
        valid.write_bytes(b"\x00" * 200)
        # "bad.png" does not exist

        mapping = {"old_good.png": "good.png", "old_bad.png": "bad.png"}
        result = _filter_valid_filename_mapping(mapping, media_dir=str(tmp_path))
        assert "old_good.png" in result
        assert "old_bad.png" not in result

    def test_all_valid(self, tmp_path, mw_mock):
        for name in ("a.png", "b.jpg"):
            (tmp_path / name).write_bytes(b"\x00" * 200)
        mapping = {"x.png": "a.png", "y.jpg": "b.jpg"}
        result = _filter_valid_filename_mapping(mapping, media_dir=str(tmp_path))
        assert len(result) == 2

    def test_is_valid_media_file_size_and_dir_boundaries(self, tmp_path):
        too_small = tmp_path / "small.png"
        too_small.write_bytes(b"x" * 99)
        exact_min = tmp_path / "min.png"
        exact_min.write_bytes(b"x" * 100)
        subdir = tmp_path / "subdir"
        subdir.mkdir()

        assert _is_valid_media_file(str(too_small)) is False
        assert _is_valid_media_file(str(exact_min)) is True
        assert _is_valid_media_file(str(subdir)) is False

    @pytest.mark.parametrize(
        "bad_target",
        ["../escape.png", "sub\\file.png", "bad\x00.png", ".", ".."],
    )
    def test_filter_valid_filename_mapping_rejects_unsafe_targets(
        self, tmp_path, mw_mock, bad_target
    ):
        outside = tmp_path.parent / "escape.png"
        outside.write_bytes(b"x" * 120)
        result = _filter_valid_filename_mapping(
            {"orig.png": bad_target}, media_dir=str(tmp_path)
        )
        assert result == {}

    def test_filter_valid_filename_mapping_rejects_symlink_escape(
        self, tmp_path, mw_mock
    ):
        media_dir = tmp_path / "media"
        outside_dir = tmp_path / "outside"
        media_dir.mkdir()
        outside_dir.mkdir()
        secret = outside_dir / "secret.png"
        secret.write_bytes(b"x" * 120)
        link = media_dir / "link.png"
        try:
            link.symlink_to(secret)
        except OSError:
            with patch("export_manager.os.path.islink", return_value=True):
                result = _filter_valid_filename_mapping(
                    {"orig.png": "link.png"}, media_dir=str(media_dir)
                )
            assert result == {}
            return

        result = _filter_valid_filename_mapping(
            {"orig.png": "link.png"}, media_dir=str(media_dir)
        )
        assert result == {}


# ──────────────────────────────────────────────────────────────────────
# _handle_operation_aborted
# ──────────────────────────────────────────────────────────────────────


class TestHandleOperationAborted:
    @patch("export_manager.aqt.utils.showInfo")
    def test_handles_operation_aborted(self, mock_show, mw_mock):
        err = OperationAbortedError("closed", phase="export")
        result = _handle_operation_aborted(err, "Export")
        assert result is True

    def test_returns_false_for_other_exceptions(self, mw_mock):
        err = ValueError("something else")
        assert _handle_operation_aborted(err, "Export") is False


class TestMediaReferenceConflictSafety:
    def test_stale_background_update_recomputes_against_latest_note(
        self, mw_mock, tmp_path
    ):
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        (media_dir / "new.mp3").write_bytes(b"x" * 100)
        mw_mock.col.media.dir.return_value = str(media_dir)

        note = MagicMock(id=42, mod=9, fields=["user edit [sound:old.mp3]"])
        mw_mock.col.get_note.return_value = note
        results = {
            "filename_mapping": {"old.mp3": "new.mp3"},
            "updates": [
                {
                    "note_id": 42,
                    "note_guid": "guid-42",
                    "fields": ["background snapshot [sound:new.mp3]"],
                    "mod": 8,
                    "old_filenames": ["old.mp3"],
                }
            ],
        }

        count, _ = _apply_media_reference_updates(results)

        assert count == 1
        assert note.fields == ["user edit [sound:new.mp3]"]
        mw_mock.col.update_notes.assert_called_once_with(notes=[note])

    def test_apply_media_updates_noop_when_collection_unavailable(
        self, mw_mock, monkeypatch
    ):
        update_notes = mw_mock.col.update_notes
        no_col = MagicMock(col=None)
        monkeypatch.setattr(export_manager, "mw", no_col)
        results = {
            "updates": [{"note_id": 1, "mod": 0, "fields": ["x"], "old_filenames": []}],
            "filename_mapping": {},
        }
        count, opchanges = _apply_media_reference_updates(results)
        assert count == 0
        assert opchanges is None
        update_notes.assert_not_called()


class TestComputeMediaReferenceUpdates:
    def _col(self, note=None):
        col = MagicMock()
        col.media.dir.return_value = "/media"
        col.db.first.return_value = (note.id if note else 1,)
        col.get_note.return_value = note
        return col

    def test_empty_mapping(self):
        col = self._col()
        result = _compute_media_reference_updates(col, {}, [("old.mp3", "g1")])
        assert result == {"updates": [], "count": 0}

    def test_filename_in_multiple_fields(self):
        note = MagicMock()
        note.id = 10
        note.fields = ["[sound:old.mp3] and text", "[sound:old.mp3] again"]
        note.mod = 5
        col = self._col(note)
        with patch(
            "export_manager._filter_valid_filename_mapping",
            return_value={"old.mp3": "new.mp3"},
        ):
            result = _compute_media_reference_updates(
                col, {"old.mp3": "new.mp3"}, [("old.mp3", "g1")]
            )
        assert result["count"] == 1
        upd = result["updates"][0]
        assert upd["note_id"] == 10
        assert upd["note_guid"] == "g1"
        assert upd["fields"] == ["[sound:new.mp3] and text", "[sound:new.mp3] again"]
        assert upd["old_fields"] == [
            "[sound:old.mp3] and text",
            "[sound:old.mp3] again",
        ]

    def test_chained_mapping_single_pass_no_double_replace(self):
        """a->b and b->c on one note must not double-replace a->c."""
        note = MagicMock()
        note.id = 10
        note.fields = ["[sound:old.mp3] [sound:mid.mp3]"]
        note.mod = 5
        col = self._col(note)
        mapping = {"old.mp3": "mid.mp3", "mid.mp3": "new.mp3"}
        with patch(
            "export_manager._filter_valid_filename_mapping", return_value=mapping
        ):
            result = _compute_media_reference_updates(
                col, mapping, [("old.mp3", "g1"), ("mid.mp3", "g1")]
            )
        assert result["count"] == 1
        assert result["updates"][0]["fields"] == ["[sound:mid.mp3] [sound:new.mp3]"]

    def test_nothing_needs_updating(self):
        note = MagicMock()
        note.id = 10
        note.fields = ["no media here"]
        note.mod = 5
        col = self._col(note)
        with patch(
            "export_manager._filter_valid_filename_mapping",
            return_value={"old.mp3": "new.mp3"},
        ):
            result = _compute_media_reference_updates(
                col, {"old.mp3": "new.mp3"}, [("old.mp3", "g1")]
            )
        assert result == {"updates": [], "count": 0}

    def test_missing_note_row_skipped(self):
        col = self._col()
        col.db.first.return_value = None
        with patch(
            "export_manager._filter_valid_filename_mapping",
            return_value={"old.mp3": "new.mp3"},
        ):
            result = _compute_media_reference_updates(
                col, {"old.mp3": "new.mp3"}, [("old.mp3", "g1")]
            )
        assert result == {"updates": [], "count": 0}

    def test_duplicate_file_note_pairs_are_applied_once(self):
        note = MagicMock()
        note.id = 10
        note.fields = ["[sound:old.mp3]"]
        note.mod = 5
        col = self._col(note)
        with patch(
            "export_manager._filter_valid_filename_mapping",
            return_value={"old.mp3": "new.mp3"},
        ):
            result = _compute_media_reference_updates(
                col,
                {"old.mp3": "new.mp3"},
                [("old.mp3", "g1"), ("old.mp3", "g1")],
            )
        assert result["count"] == 1
        assert result["updates"][0]["old_filenames"] == ["old.mp3"]

    def test_unmapped_file_note_pair_is_ignored(self):
        note = MagicMock()
        note.id = 10
        note.fields = ["[sound:old.mp3]"]
        note.mod = 5
        col = self._col(note)
        with patch(
            "export_manager._filter_valid_filename_mapping",
            return_value={"other.mp3": "new.mp3"},
        ):
            result = _compute_media_reference_updates(
                col,
                {"other.mp3": "new.mp3"},
                [("old.mp3", "g1")],
            )
        assert result == {"updates": [], "count": 0}


class TestUpdateMediaReferences:
    def _seed_media(self, mw_mock, tmp_path, files):
        media = tmp_path / "media"
        media.mkdir()
        for name, data in files.items():
            (media / name).write_bytes(data)
        mw_mock.col.media.dir.return_value = str(media)
        return media

    def test_one_note_multiple_files(self, mw_mock, tmp_path):
        self._seed_media(
            mw_mock,
            tmp_path,
            {"new_a.mp3": b"x" * 100, "new_b.mp3": b"x" * 100},
        )
        mw_mock.col.db.first.return_value = (1,)
        note = MagicMock(id=1, fields=["[sound:old_a.mp3] [sound:old_b.mp3]", ""])
        mw_mock.col.get_note.return_value = note

        count, _ = update_media_references(
            {"old_a.mp3": "new_a.mp3", "old_b.mp3": "new_b.mp3"},
            [("old_a.mp3", "guid-1"), ("old_b.mp3", "guid-1")],
        )

        assert count == 1
        assert note.fields == ["[sound:new_a.mp3] [sound:new_b.mp3]", ""]
        mw_mock.col.update_notes.assert_called_once()

    def test_multiple_notes_sharing_one_file(self, mw_mock, tmp_path):
        self._seed_media(mw_mock, tmp_path, {"new.png": b"x" * 100})
        mw_mock.col.db.first.side_effect = [(1,), (2,)]
        note1 = MagicMock(id=1, fields=['<img src="old.png">', ""])
        note2 = MagicMock(id=2, fields=['<img src="old.png">', ""])
        mw_mock.col.get_note.side_effect = lambda nid: {1: note1, 2: note2}[nid]

        count, _ = update_media_references(
            {"old.png": "new.png"},
            [("old.png", "guid-1"), ("old.png", "guid-2")],
        )

        assert count == 2
        assert note1.fields[0] == '<img src="new.png">'
        assert note2.fields[0] == '<img src="new.png">'

    def test_zero_changes_needed(self, mw_mock, tmp_path):
        self._seed_media(mw_mock, tmp_path, {"new.png": b"x" * 100})
        mw_mock.col.db.first.return_value = (1,)
        note = MagicMock(id=1, fields=['<img src="new.png">', ""])
        mw_mock.col.get_note.return_value = note

        count, _ = update_media_references(
            {"old.png": "new.png"}, [("old.png", "guid-1")]
        )

        assert count == 0
        assert note.fields[0] == '<img src="new.png">'
        mw_mock.col.update_notes.assert_not_called()

    def test_missing_new_file_is_filtered_out(self, mw_mock, tmp_path):
        self._seed_media(mw_mock, tmp_path, {"unrelated.png": b"x" * 100})
        mw_mock.col.db.first.return_value = (1,)
        note = MagicMock(id=1, fields=["[sound:old.mp3]", ""])
        mw_mock.col.get_note.return_value = note

        count, _ = update_media_references(
            {"old.mp3": "does_not_exist.mp3"}, [("old.mp3", "guid-1")]
        )

        assert count == 0
        assert note.fields[0] == "[sound:old.mp3]"

    def test_apply_skips_save_when_note_missing_and_unchanged(self, mw_mock):
        mw_mock.col.get_note.side_effect = Exception("deleted note")
        results = {
            "updates": [
                {
                    "note_id": 999,
                    "note_guid": "g-missing",
                    "fields": ["new"],
                    "old_fields": ["old"],
                    "mod": 5,
                }
            ],
            "count": 1,
        }
        count, _opchanges = _apply_media_reference_updates(results)
        assert count == 0
        mw_mock.col.update_notes.assert_not_called()
        mw_mock.col.update_notes.assert_not_called()


class TestMaintainerAuthentication:
    def test_validates_and_refreshes_expired_token(self):
        response_expired = MagicMock(status_code=200, text="false")
        response_valid = MagicMock(status_code=200, text="true")
        with (
            patch.object(
                export_manager.auth_manager, "get_token", side_effect=["old", "new"]
            ),
            patch.object(
                export_manager.config_manager, "get_auto_approve", return_value=True
            ),
            patch(
                "api_client.api_client.post_empty",
                side_effect=[response_expired, response_valid],
            ),
            patch.object(
                export_manager.auth_manager, "refresh_token", return_value=True
            ),
        ):
            token, auto_approve = get_maintainer_data("deck-hash")

        assert token == "new"
        assert auto_approve is True

    def test_no_token_skips_remote_validation(self):
        with (
            patch.object(export_manager.auth_manager, "get_token", return_value=None),
            patch.object(
                export_manager.config_manager, "get_auto_approve", return_value=False
            ),
            patch("api_client.api_client.post_empty") as post_empty,
        ):
            result = get_maintainer_data("deck-hash")

        assert result == (None, False)
        post_empty.assert_not_called()

    def test_get_maintainer_data_401_refreshes_token_and_retries(self):
        resp_401 = MagicMock(status_code=401)
        resp_200 = MagicMock(status_code=200, text="true")
        with (
            patch.object(
                export_manager.auth_manager,
                "get_token",
                side_effect=["old-tok", "new-tok"],
            ),
            patch.object(
                export_manager.config_manager, "get_auto_approve", return_value=True
            ),
            patch.object(
                export_manager.auth_manager, "refresh_token", return_value=True
            ),
            patch("api_client.api_client.post_empty", side_effect=[resp_401, resp_200]),
        ):
            token, auto_approve = get_maintainer_data("deck-hash")

        assert token == "new-tok"
        assert auto_approve is True

    def test_get_maintainer_data_401_refresh_fails_forces_logout(self, mw_mock):
        resp_401 = MagicMock(status_code=401)
        with (
            patch.object(
                export_manager.auth_manager, "get_token", return_value="old-tok"
            ),
            patch.object(
                export_manager.config_manager, "get_auto_approve", return_value=True
            ),
            patch.object(
                export_manager.auth_manager, "refresh_token", return_value=False
            ),
            patch("menu.force_logout") as force_logout,
            patch("api_client.api_client.post_empty", return_value=resp_401),
        ):
            token, auto_approve = get_maintainer_data("deck-hash")

        assert token == ""
        assert auto_approve is True
        mw_mock.taskman.run_on_main.assert_called_once_with(force_logout)

    def test_get_maintainer_data_network_error_preserves_token(self):
        with (
            patch.object(export_manager.auth_manager, "get_token", return_value="tok"),
            patch.object(
                export_manager.config_manager, "get_auto_approve", return_value=True
            ),
            patch(
                "api_client.api_client.post_empty",
                side_effect=requests.RequestException("down"),
            ),
        ):
            assert get_maintainer_data("deck-hash") == ("tok", True)

    def test_get_server_missing_media_returns_hash_and_list(self):
        resp = MagicMock(status_code=200)
        resp.json.return_value = ["a.png", "b.mp3"]
        with patch("api_client.api_client.get", return_value=resp):
            deck_hash, missing = get_server_missing_media("deck-hash")
        assert deck_hash == "deck-hash"
        assert missing == ["a.png", "b.mp3"]

    def test_get_server_missing_media_error_and_malformed_json_return_empty(self):
        err_resp = MagicMock(status_code=500)
        err_resp.raise_for_status.side_effect = requests.HTTPError("500")
        with patch("api_client.api_client.get", return_value=err_resp):
            assert get_server_missing_media("deck-hash") == ("deck-hash", [])

        bad_json = MagicMock(status_code=200)
        bad_json.json.side_effect = requests.exceptions.JSONDecodeError("bad", "", 0)
        with patch("api_client.api_client.get", return_value=bad_json):
            assert get_server_missing_media("deck-hash") == ("deck-hash", [])


class TestMediaOperationWrappers:
    def test_start_media_upload_without_media_finishes_and_calls_callback(
        self, mw_mock
    ):
        callback = MagicMock()
        _start_media_upload(None, callback)

        mw_mock.progress.finish.assert_called_once()
        callback.assert_called_once()
        assert callback.call_args.args[0]["silent"] is True

    def test_media_optimization_empty_input_does_not_start_async_work(self):
        with patch("export_manager._sync_run_async") as run_async:
            assert _sync_optimize_media_and_update_refs([]) == ({}, [], {})
        run_async.assert_not_called()

    def test_media_optimization_preserves_abort_error(self):
        abort = OperationAbortedError("closed", phase="media_optimization_start")
        with patch("export_manager.check_collection_or_abort", side_effect=abort):
            with pytest.raises(OperationAbortedError):
                _sync_optimize_media_and_update_refs([("old.mp3", "guid")])

    def test_media_missing_network_failure_returns_empty_safely(self):
        from api_client import api_client

        with patch.object(
            api_client, "get", side_effect=requests.ConnectionError("down")
        ):
            deck_hash, missing = get_server_missing_media("deck-hash")
        assert deck_hash == "deck-hash"
        assert missing == []


class TestNotetypeRefsAndNoteLookupAndPipelineCallbacks:
    def test_update_notetype_media_references_updates_only_matching_models(
        self, mw_mock
    ):
        mw_mock.col.models.all.reset_mock()
        assert update_notetype_media_references({}) == 0
        mw_mock.col.models.all.assert_not_called()

        nt_changed = {
            "name": "Changed",
            "css": "body { background: url('old.png'); }",
            "tmpls": [
                {"name": "C1", "qfmt": "<img src='old.png'>", "afmt": "plain"},
                {"name": "C2", "qfmt": "none", "afmt": "[sound:old2.mp3]"},
            ],
        }
        nt_untouched = {
            "name": "Untouched",
            "css": "body { color: red; }",
            "tmpls": [{"name": "C1", "qfmt": "{{Front}}", "afmt": "{{Back}}"}],
        }
        mw_mock.col.models.all.return_value = [nt_changed, nt_untouched]
        mw_mock.col.models.save = MagicMock()

        count = update_notetype_media_references(
            {"old.png": "new.webp", "old2.mp3": "new2.mp3"}
        )

        assert count == 1
        assert nt_changed["css"] == "body { background: url('new.webp'); }"
        assert nt_changed["tmpls"][0]["qfmt"] == "<img src='new.webp'>"
        assert nt_changed["tmpls"][1]["afmt"] == "[sound:new2.mp3]"
        assert nt_untouched["css"] == "body { color: red; }"
        mw_mock.col.models.save.assert_called_once_with(nt_changed)

    def test_note_id_and_guid_lookup_helpers(self, mw_mock):
        mw_mock.col.db.first.side_effect = [(101,), None, RuntimeError("db err")]
        assert get_note_id_from_guid("g1") == 101
        assert get_note_id_from_guid("missing") is None
        assert get_note_id_from_guid("err") is None

        mw_mock.col.db.first.side_effect = [("g101",), None, RuntimeError("db err")]
        assert get_note_guid_from_id(101) == "g101"
        assert get_note_guid_from_id(999) is None
        assert get_note_guid_from_id(1) is None

    def test_sync_run_async_direct_fallback_and_unrelated_runtime_error(self):
        async def _add(x, y):
            return x + y

        assert _sync_run_async(_add, 2, 3) == 5

        fake_loop = MagicMock()
        fake_loop.run_until_complete.side_effect = lambda coro: coro.close() or 42
        with (
            patch(
                "export_manager.asyncio.run",
                side_effect=lambda coro: (
                    coro.close(),
                    exec('raise RuntimeError("cannot run current event loop")'),
                ),
            ),
            patch("export_manager.asyncio.get_event_loop", return_value=fake_loop),
        ):
            assert _sync_run_async(_add, 1, 2) == 42
        fake_loop.run_until_complete.assert_called_once()

        with patch(
            "export_manager.asyncio.run",
            side_effect=lambda coro: (
                coro.close(),
                exec('raise RuntimeError("other failure")'),
            ),
        ):
            with pytest.raises(RuntimeError, match="other failure"):
                _sync_run_async(_add, 1, 2)

    def test_sync_optimize_media_and_update_refs_progress_and_error_wrapping(
        self, mw_mock
    ):
        mw_mock.progress.busy.return_value = True
        mw_mock.taskman.run_on_main.side_effect = lambda fn: fn()

        async def _fake_opt(media_files, cb, notetype_media_files):
            cb(0.42)
            return ({"a.png": "a.webp"}, [{"hash": "h"}], {"h": "/tmp/a.webp"})

        with (
            patch("export_manager.check_collection_or_abort"),
            patch(
                "export_manager.main.media_manager.optimize_media_for_upload",
                side_effect=_fake_opt,
            ),
        ):
            res = _sync_optimize_media_and_update_refs(
                [("a.png", "g1")], [("t.js", "m1")]
            )

        assert res[0] == {"a.png": "a.webp"}
        mw_mock.progress.update.assert_called_once_with(
            label="Optimizing media for upload", value=42, max=100
        )

        with (
            patch("export_manager.check_collection_or_abort"),
            patch(
                "export_manager._sync_run_async",
                side_effect=ValueError("bad media"),
            ),
        ):
            with pytest.raises(
                RuntimeError, match="Media optimization failed: bad media"
            ):
                _sync_optimize_media_and_update_refs([("a.png", "g1")])

    def test_handle_media_references_and_suggestion_export_callbacks(self, mw_mock):
        deck_repr = MagicMock()
        after = MagicMock()

        # Empty mapping bypasses scheduler
        with patch("export_manager.schedule_media_reference_updates") as sched:
            handle_media_references(mw_mock, deck_repr, {}, [], after=after)
        sched.assert_not_called()
        after.assert_called_once_with(0, None)

        # Non-empty mapping delegates through schedule_media_reference_updates
        after.reset_mock()
        with patch(
            "export_manager.schedule_media_reference_updates",
            side_effect=lambda **kw: kw["continuation"](3, "op-chg"),
        ):
            handle_media_references(
                mw_mock, deck_repr, {"a.png": "a.webp"}, [("a.png", "g1")], after=after
            )
        after.assert_called_once_with(3, "op-chg")

        # _on_suggest_media_optimized: rationale 6 stays silent (no with_progress),
        # other rationales show progress and submit deck
        for rationale_id, expect_progress in ((6, False), (2, True)):
            with (
                patch(
                    "export_manager.handle_media_references",
                    side_effect=lambda *a, **kw: kw["after"](0, None),
                ),
                patch("export_manager.QueryOp") as qop_cls,
                patch("export_manager._submit_deck_op", return_value="ok") as submit_op,
            ):
                _on_suggest_media_optimized(
                    ({}, [], {}),
                    deck_repr,
                    [("a.png", "g1")],
                    did=5,
                    rationale_id=rationale_id,
                    commit_text="msg",
                    editor=None,
                    auto_approve=True,
                )
                op_inst = qop_cls.return_value
                assert op_inst.with_progress.called is expect_progress
                op_inst.run_in_background.assert_called_once()
                qop_cls.call_args.kwargs["op"](None)
                submit_op.assert_called_once()

        # _on_suggest_media_only_optimized guards + happy path
        with patch("export_manager.get_deck_hash_from_did", return_value=None):
            with pytest.raises(ValueError, match="deck hash"):
                _on_suggest_media_only_optimized(({}, [], {}), deck_repr, [], did=5)

        with (
            patch("export_manager.get_deck_hash_from_did", return_value="dh"),
            patch("export_manager.get_maintainer_data", return_value=("", False)),
        ):
            with pytest.raises(ValueError, match="Login required"):
                _on_suggest_media_only_optimized(
                    ({}, [{"h": "1"}], {}), deck_repr, [], did=5
                )

        with (
            patch("export_manager.get_deck_hash_from_did", return_value="dh"),
            patch("export_manager.get_maintainer_data", return_value=("tok", False)),
            patch(
                "export_manager.handle_media_references",
                side_effect=lambda *a, **kw: kw["after"](0, None),
            ),
            patch("export_manager._start_media_upload") as start_up,
        ):
            _on_suggest_media_only_optimized(
                ({}, [{"hash": "h1"}], {"h1": "/p"}), deck_repr, [], did=5
            )
        start_up.assert_called_once()

        # _on_suggest_deck_submitted updates editor note status when editor is passed
        editor = MagicMock()
        with (
            patch("hooks.update_editor_note_status") as upd_status,
            patch("export_manager._start_media_upload") as start_up,
        ):
            _on_suggest_deck_submitted(("dh", "op", [], {}, False), editor)
        upd_status.assert_called_once_with(editor)
        start_up.assert_called_once()

        # _on_export_media_optimized aborts if collection closes; else starts create_deck_op
        with (
            patch("export_manager.is_collection_available", return_value=False),
            patch("export_manager.aqt.utils.showWarning") as warn,
            patch("export_manager.handle_media_references") as hmr,
        ):
            _on_export_media_optimized(({}, [], {}), deck_repr, did=5, media_files=[])
        warn.assert_called_once()
        hmr.assert_not_called()

        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch(
                "export_manager.handle_media_references",
                side_effect=lambda *a, **kw: kw["after"](0, None),
            ),
            patch("export_manager.QueryOp") as qop_cls,
            patch("export_manager._create_deck_op") as create_op,
        ):
            _on_export_media_optimized(({}, [], {}), deck_repr, did=5, media_files=[])
            qop_cls.return_value.with_progress.assert_called_once()
            qop_cls.return_value.run_in_background.assert_called_once()
            qop_cls.call_args.kwargs["op"](None)
            create_op.assert_called_once()
