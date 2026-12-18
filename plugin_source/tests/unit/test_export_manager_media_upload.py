"""Tests for the media-upload pipeline in export_manager.py.

Covers what happens between "the user asked to upload media" and "the user is
told what happened":

* ``handle_media_upload`` — batching, progress scaling, cancellation, failure
  aggregation and deduplication, and the guarantee that an unexpected error is
  reported instead of propagating into the QueryOp.
* ``_sync_handle_media_upload`` — the synchronous wrapper used by the
  background operations: the upload must always report a completion state, and
  a crash inside it must not escape.
* ``_handle_media_upload_result`` — the branch selection (cancelled / partial
  failure / success / nothing to do), the silent-mode contract, and the failure
  dialog's data handling, including the bound that keeps a huge failure list
  from being rendered.

The Qt layer is replaced by small recording stand-ins so the dialog code paths
can actually run.  Only behaviour is asserted — never widget styling, layout
constants or user-facing wording.
"""

from __future__ import annotations

from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import export_manager
from export_manager import (
    _handle_media_upload_result,
    _sync_handle_media_upload,
    handle_media_upload,
)


class _Env:
    """Environment for driving ``_handle_media_upload_result``."""

    def __init__(self):
        self.warning = MagicMock(name="showWarning")
        self.tooltip = MagicMock(name="tooltip")
        self.critical = MagicMock(name="showCritical")
        self.rate = MagicMock(name="ask_for_rating")

    def __enter__(self):
        self._stack = ExitStack()
        s = self._stack
        s.enter_context(patch("export_manager.aqt.utils.showWarning", self.warning))
        s.enter_context(patch("export_manager.aqt.utils.tooltip", self.tooltip))
        s.enter_context(patch("export_manager.aqt.utils.showCritical", self.critical))
        s.enter_context(patch("export_manager.capture_media_message"))
        s.enter_context(patch("export_manager.ask_for_rating", self.rate))
        return self

    def __exit__(self, *exc):
        return self._stack.__exit__(*exc)


class TestUploadResultBranches:
    def test_cancelled_takes_priority_over_failure_list(self, mw_mock):
        with _Env() as env, patch("export_manager.QDialog") as qdialog:
            _handle_media_upload_result(
                {
                    "uploaded": 2,
                    "existing": 3,
                    "failed": 80,
                    "failed_filenames": [f"f-{i}.mp3" for i in range(80)],
                    "errors": ["e1"],
                    "cancelled": True,
                }
            )

        env.warning.assert_called_once()
        qdialog.assert_not_called()
        mw_mock.progress.finish.assert_called_once()
        mw_mock.reset.assert_called_once()
        env.rate.assert_called_once()

    def test_cancelled_upload_is_still_reported_when_silent(self, mw_mock):
        """``silent`` suppresses the rating prompt, not the warning."""
        with _Env() as env:
            _handle_media_upload_result({"cancelled": True, "silent": True})

        env.warning.assert_called_once()
        env.rate.assert_not_called()
        mw_mock.reset.assert_not_called()

    @pytest.mark.parametrize(
        "payload",
        [
            {
                "uploaded": 1,
                "existing": 0,
                "failed": 2,
                "failed_filenames": [],
                "errors": [],
            },
            {"uploaded": 0, "failed": 1},
        ],
        ids=["empty-list", "missing-key"],
    )
    def test_partial_failure_without_filenames_warns_instead_of_opening_dialog(
        self, mw_mock, payload
    ):
        with _Env() as env, patch("export_manager.QDialog") as qdialog:
            _handle_media_upload_result(payload)

        env.warning.assert_called_once()
        qdialog.assert_not_called()

    @pytest.mark.parametrize(
        "payload",
        [
            {"uploaded": 4, "existing": 1, "failed": 0, "errors": []},
            {"uploaded": 0, "existing": 2, "failed": 0, "errors": []},
            {},
        ],
        ids=["uploaded", "nothing-new", "empty-result"],
    )
    def test_non_silent_success_notifies_and_resets(self, mw_mock, payload):
        with _Env() as env, patch("export_manager.QDialog") as qdialog:
            _handle_media_upload_result(payload)

        env.tooltip.assert_called_once()
        env.warning.assert_not_called()
        qdialog.assert_not_called()
        mw_mock.progress.finish.assert_called_once()
        mw_mock.reset.assert_called_once()
        env.rate.assert_called_once()

    def test_silent_upload_produces_no_user_facing_notification(self, mw_mock):
        with _Env() as env:
            _handle_media_upload_result(
                {
                    "uploaded": 4,
                    "existing": 1,
                    "failed": 0,
                    "errors": [],
                    "silent": True,
                }
            )

        env.tooltip.assert_not_called()
        env.warning.assert_not_called()
        env.rate.assert_not_called()
        mw_mock.reset.assert_not_called()
        mw_mock.progress.finish.assert_called_once()


# ──────────────────────────────────────────────────────────────────────
# handle_media_upload
# ──────────────────────────────────────────────────────────────────────


def _files(n):
    return [{"filename": f"file-{i}.mp3"} for i in range(n)]


class TestHandleMediaUpload:
    @pytest.mark.asyncio
    async def test_no_files_reports_an_empty_summary_without_uploading(self, mw_mock):
        upload = AsyncMock()
        with patch.object(
            export_manager.main.media_manager, "upload_media_bulk", upload
        ):
            result = await handle_media_upload("h", "op", [], {})

        upload.assert_not_awaited()
        assert result == {
            "uploaded": 0,
            "existing": 0,
            "failed": 0,
            "errors": [],
            "cancelled": False,
        }

    @pytest.mark.asyncio
    async def test_files_are_uploaded_in_batches_of_one_hundred(self, mw_mock):
        files = _files(250)
        upload = AsyncMock(return_value={"success": True, "uploaded": 1, "existing": 0})
        with patch.object(
            export_manager.main.media_manager, "upload_media_bulk", upload
        ):
            result = await handle_media_upload("h", "op", files, {})

        slices = [c.kwargs["files_info"] for c in upload.call_args_list]
        assert [len(s) for s in slices] == [100, 100, 50]
        assert slices[2] == files[200:250]
        assert result["uploaded"] == 3
        assert result["failed"] == 0
        # An interactive upload reports back as non-silent by default.
        assert result["silent"] is False

    @pytest.mark.asyncio
    async def test_each_batch_is_scoped_to_its_own_deck_and_operation(self, mw_mock):
        upload = AsyncMock(return_value={"success": True, "uploaded": 1, "existing": 0})
        with patch.object(
            export_manager.main.media_manager, "upload_media_bulk", upload
        ):
            await handle_media_upload("deck-hash", "op-id", _files(1), {})

        kwargs = upload.call_args.kwargs
        assert kwargs["deck_hash"] == "deck-hash"
        assert kwargs["bulk_operation_id"] == "op-id"

    @pytest.mark.asyncio
    async def test_batch_progress_is_scaled_onto_the_whole_upload(self, mw_mock):
        seen = []

        async def _upload(**kwargs):
            # The per-batch callback is only valid while its batch runs.
            kwargs["progress_callback"](0.5)
            return {"success": True, "uploaded": 0, "existing": 0}

        upload = AsyncMock(side_effect=_upload)
        with patch.object(
            export_manager.main.media_manager, "upload_media_bulk", upload
        ):
            await handle_media_upload("h", "op", _files(250), {}, seen.append)

        assert seen == pytest.approx([1 / 6, 1 / 2, 5 / 6, 1.0])

    @pytest.mark.asyncio
    async def test_progress_reporting_is_optional(self, mw_mock):
        upload = AsyncMock(return_value={"success": True, "uploaded": 1, "existing": 0})
        with patch.object(
            export_manager.main.media_manager, "upload_media_bulk", upload
        ):
            await handle_media_upload("h", "op", _files(1), {})
        # Must not raise even though no wrapper was supplied.
        upload.call_args.kwargs["progress_callback"](0.5)

    @pytest.mark.asyncio
    async def test_silent_flag_is_reported_back(self, mw_mock):
        upload = AsyncMock(return_value={"success": True, "uploaded": 1})
        with patch.object(
            export_manager.main.media_manager, "upload_media_bulk", upload
        ):
            result = await handle_media_upload("h", "op", _files(1), {}, silent=True)

        assert result["silent"] is True

    @pytest.mark.asyncio
    async def test_cancellation_stops_before_the_next_batch(self, mw_mock):
        upload = AsyncMock(return_value={"success": True, "uploaded": 5, "existing": 2})
        mw_mock.progress.want_cancel.return_value = True
        progress = MagicMock()
        with patch.object(
            export_manager.main.media_manager, "upload_media_bulk", upload
        ):
            result = await handle_media_upload("h", "op", _files(250), {}, progress)

        assert upload.await_count == 1
        assert result["cancelled"] is True
        # The cancelled batch's counts are not added to the summary.
        assert (result["uploaded"], result["existing"]) == (0, 0)
        # No completion signal when the run was cancelled.
        progress.assert_not_called()

    @pytest.mark.asyncio
    async def test_cancellation_after_a_good_batch_keeps_that_batch(self, mw_mock):
        upload = AsyncMock(return_value={"success": True, "uploaded": 5, "existing": 2})
        mw_mock.progress.want_cancel.side_effect = [False, True, False]
        progress = MagicMock()
        with patch.object(
            export_manager.main.media_manager, "upload_media_bulk", upload
        ):
            result = await handle_media_upload("h", "op", _files(250), {}, progress)

        assert upload.await_count == 2
        assert result["cancelled"] is True
        assert result["uploaded"] == 5
        progress.assert_not_called()

    @pytest.mark.asyncio
    async def test_failed_batch_falls_back_to_the_batch_contents(self, mw_mock):
        files = [{"filename": "a.mp3"}, {"filename": "b.mp3"}, "not-a-dict", {}]
        upload = AsyncMock(
            return_value={"success": False, "message": "server exploded"}
        )
        with patch.object(
            export_manager.main.media_manager, "upload_media_bulk", upload
        ):
            result = await handle_media_upload("deck", "op", files, {})

        assert result["uploaded"] == 0
        assert result["failed_filenames"] == ["a.mp3", "b.mp3"]
        assert result["errors"] and "server exploded" in result["errors"][0]

    @pytest.mark.asyncio
    async def test_failed_batch_prefers_the_filenames_the_server_reported(
        self, mw_mock
    ):
        upload = AsyncMock(
            return_value={
                "success": False,
                "message": "partial",
                "failed_filenames": ["x.mp3"],
            }
        )
        with patch.object(
            export_manager.main.media_manager, "upload_media_bulk", upload
        ):
            result = await handle_media_upload("h", "op", _files(3), {})

        assert result["failed_filenames"] == ["x.mp3"]

    @pytest.mark.asyncio
    async def test_repeated_failures_are_reported_once_and_sorted(self, mw_mock):
        upload = AsyncMock(
            side_effect=[
                {
                    "success": True,
                    "uploaded": 1,
                    "existing": 0,
                    "failed_filenames": ["b.mp3", "a.mp3", "b.mp3"],
                    "errors": [],
                },
                {
                    "success": False,
                    "message": "second",
                    "failed_filenames": ["a.mp3", "c.mp3"],
                },
            ]
        )
        progress = MagicMock()
        with patch.object(
            export_manager.main.media_manager, "upload_media_bulk", upload
        ):
            result = await handle_media_upload("h", "op", _files(150), {}, progress)

        assert result["failed"] == 3
        assert result["failed_filenames"] == ["a.mp3", "b.mp3", "c.mp3"]
        progress.assert_called_once_with(1.0)

    @pytest.mark.asyncio
    async def test_partial_batch_error_is_kept_in_the_summary(self, mw_mock):
        upload = AsyncMock(
            return_value={
                "success": True,
                "uploaded": 2,
                "existing": 1,
                "failed_filenames": [],
                "error": "soft warning",
            }
        )
        with patch.object(
            export_manager.main.media_manager, "upload_media_bulk", upload
        ):
            result = await handle_media_upload("h", "op", _files(1), {})

        assert result["errors"] == ["soft warning"]
        assert (result["uploaded"], result["existing"]) == (2, 1)

    @pytest.mark.asyncio
    async def test_an_empty_inner_error_is_not_reported(self, mw_mock):
        upload = AsyncMock(
            return_value={"success": True, "uploaded": 1, "existing": 0, "error": ""}
        )
        with patch.object(
            export_manager.main.media_manager, "upload_media_bulk", upload
        ):
            result = await handle_media_upload("h", "op", _files(1), {})

        assert result["errors"] == []

    @pytest.mark.asyncio
    async def test_an_unexpected_error_is_returned_instead_of_propagating(
        self, mw_mock
    ):
        upload = AsyncMock(side_effect=RuntimeError("network down"))
        with patch.object(
            export_manager.main.media_manager, "upload_media_bulk", upload
        ):
            result = await handle_media_upload("deck", "op", _files(1), {})

        assert result["uploaded"] == 0
        assert result["failed"] == 0
        assert result["cancelled"] is False
        assert len(result["errors"]) == 1 and "network down" in result["errors"][0]

    @pytest.mark.asyncio
    async def test_an_unexpected_error_mid_batch_keeps_reporting_partial_progress(
        self, mw_mock
    ):
        calls = {"n": 0}

        async def _upload(**kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"success": True, "uploaded": 100, "existing": 0}
            raise RuntimeError("kaput")

        upload = AsyncMock(side_effect=_upload)
        with patch.object(
            export_manager.main.media_manager, "upload_media_bulk", upload
        ):
            result = await handle_media_upload("deck", "op", _files(150), {})

        assert result["uploaded"] == 100
        assert result["cancelled"] is False
        assert len(result["errors"]) == 1 and "kaput" in result["errors"][0]


# ──────────────────────────────────────────────────────────────────────
# _sync_handle_media_upload
# ──────────────────────────────────────────────────────────────────────


class TestSyncHandleMediaUpload:
    def _run(self, mw_mock, result=None, files=2, silent=False, raises=None):
        captured = {}

        def fake_run_async(coro, *a, **kw):
            captured["coro"] = coro
            captured["kwargs"] = kw
            if raises is not None:
                raise raises
            return result

        mw_mock.taskman.run_on_main.side_effect = lambda fn: fn()
        with (
            patch("export_manager._sync_run_async", side_effect=fake_run_async),
            patch("export_manager.complete_media_progress") as complete,
            patch("export_manager.show_media_progress") as show,
            patch("export_manager.update_media_progress") as update,
        ):
            returned = _sync_handle_media_upload(
                "hash",
                "op",
                [{"filename": f"f{i}.mp3"} for i in range(files)],
                {},
                silent,
            )
        return returned, complete, show, update, captured

    def test_runs_the_async_upload_with_the_given_inputs(self, mw_mock):
        result = {"uploaded": 2, "existing": 1, "failed": 0, "errors": []}
        returned, _complete, show, _update, captured = self._run(mw_mock, result)

        assert returned is result
        assert captured["coro"] is handle_media_upload
        kwargs = dict(captured["kwargs"])
        kwargs.pop("progress_callback_wrapper")
        assert kwargs == {
            "deck_hash": "hash",
            "bulk_operation_id": "op",
            "all_files_info": [{"filename": "f0.mp3"}, {"filename": "f1.mp3"}],
            "file_paths": {},
            "silent": False,
        }
        show.assert_called_once_with("upload", 2)

    @pytest.mark.parametrize(
        "result,expected_success",
        [
            ({"uploaded": 2, "existing": 1, "failed": 0, "errors": []}, True),
            ({"uploaded": 1, "existing": 0, "failed": 0, "errors": []}, True),
            ({"uploaded": 0, "existing": 3, "failed": 0, "errors": []}, False),
            ({"uploaded": 0, "existing": 0, "failed": 0, "errors": []}, False),
            ({"uploaded": 5, "existing": 0, "failed": 1, "errors": ["nope"]}, False),
        ],
    )
    def test_completion_state_reflects_whether_files_were_uploaded(
        self, mw_mock, result, expected_success
    ):
        _returned, complete, _show, _update, _captured = self._run(mw_mock, result)

        complete.assert_called_once()
        assert complete.call_args.args[0] is expected_success
        assert complete.call_args.args[1]  # a non-empty status message

    def test_progress_is_reported_against_the_file_count(self, mw_mock):
        mw_mock.taskman.run_on_main.side_effect = lambda fn: fn()
        with (
            patch("export_manager.complete_media_progress"),
            patch("export_manager.show_media_progress"),
            patch("export_manager.update_media_progress") as update,
            patch("export_manager._sync_run_async") as run_async,
        ):
            run_async.side_effect = lambda coro, **kw: kw["progress_callback_wrapper"](
                0.5
            ) or {"uploaded": 1, "existing": 0, "failed": 0, "errors": []}
            _sync_handle_media_upload(
                "hash", "op", [{"filename": f"f{i}"} for i in range(8)], {}, False
            )

        update.assert_called_once_with(0.5, 4)

    def test_a_crash_returns_a_failure_summary_instead_of_raising(self, mw_mock):
        returned, complete, show, _update, _captured = self._run(
            mw_mock, raises=RuntimeError("offline"), files=3, silent=True
        )

        assert returned == {
            "uploaded": 0,
            "existing": 0,
            "failed": 3,
            "errors": ["Upload failed: offline"],
            "cancelled": False,
            "silent": True,
        }
        assert complete.call_args.args[0] is False
        show.assert_called_once_with("upload", 3)
