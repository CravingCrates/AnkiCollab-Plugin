"""Tests for suggesting deck changes from export_manager.py.

Covers the two halves of a suggestion:

* ``suggest_notes`` — the guards that stop a suggestion from being started
  (no collection, nothing selected, notes from different cloud decks, too many
  notes) and the background operation it hands off to.
* ``_on_suggest_deck_prepared`` / ``_submit_deck_op`` — the commit-info step and
  the request that carries the deck to the server, including every way the
  server can refuse it.

Assertions target the decisions that decide whether a suggestion is accepted,
rejected locally, or rejected by the server.  Message wording is not pinned.
"""

from __future__ import annotations

from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import pytest
import requests

import export_manager
from export_manager import (
    _create_deck_op,
    _on_suggest_deck_prepared,
    _prepare_deck_for_suggestion,
    _submit_deck_op,
    _sync_optimize_media_and_update_refs,
    _tags_to_strip_on_export,
    start_suggest_missing_media,
    suggest_notes,
)
from utils import OperationAbortedError, get_personal_tags
from crowd_anki.representation.deck import Deck, DeckMetadata
from crowd_anki.representation.note import Note


def _enter(patchers):
    stack = ExitStack()
    for p in patchers:
        stack.enter_context(p)
    return stack


def _deck(mw_mock):
    """A real Deck whose serialization collapses to a plain dict."""
    deck = Deck(
        lambda *a, **kw: None, {"name": "Deck", "crowdanki_uuid": "d1", "id": 1}
    )
    deck.metadata = DeckMetadata(models={}, deck_configs={})
    deck.collection = mw_mock.col
    deck.notes = []
    deck.children = []
    return deck


def _resp(status=200, text="", json_payload=None):
    resp = MagicMock()
    resp.status_code = status
    resp.text = text
    resp.raise_for_status = MagicMock()
    if json_payload is not None:
        resp.json.return_value = json_payload
    return resp


def _http_error(response):
    err = requests.exceptions.HTTPError("http error")
    err.response = response
    return err


# Keep the mock collection/metadata away from json.dumps.
_DEFAULT_JSON = patch.object(
    export_manager.Deck,
    "default_json",
    staticmethod(lambda obj: {"name": "Deck", "id": 1}),
)


def _submit_env(deck_hash="h1", token="tok", force=False, personal_tags=None):
    return (
        patch("export_manager.get_deck_hash_from_did", return_value=deck_hash),
        patch(
            "export_manager.get_personal_tags",
            return_value=[] if personal_tags is None else personal_tags,
        ),
        patch("export_manager.get_local_deck_from_hash", return_value="LocalName"),
        patch("export_manager.get_maintainer_data", return_value=(token, force)),
        _DEFAULT_JSON,
        patch("export_manager.deck_initializer"),
    )


def _note_with_card():
    note = MagicMock()
    note.cards.return_value = [MagicMock()]
    return note


class _CheapNote:
    """A note stand-in cheap enough to build 2000 of them."""

    __slots__ = ("_cards",)

    def __init__(self):
        self._cards = [object()]

    def cards(self):
        return self._cards


# ──────────────────────────────────────────────────────────────────────
# _submit_deck_op
# ──────────────────────────────────────────────────────────────────────


class TestSubmitDeckOpGuards:
    def test_an_unknown_deck_hash_fails_before_any_network_call(self, mw_mock):
        with (
            _enter(_submit_env(deck_hash=None)),
            patch("api_client.api_client.post_gzip") as post,
        ):
            with pytest.raises(ValueError):
                _submit_deck_op(_deck(mw_mock), 7, 5, "c", [], {})
        post.assert_not_called()

    def test_an_expired_login_with_auto_approve_is_rejected(self, mw_mock):
        with _enter(_submit_env(token=None, force=True)):
            with pytest.raises(ValueError):
                _submit_deck_op(_deck(mw_mock), 1, 5, "c", [], {}, auto_approve=True)

    def test_media_cannot_be_submitted_without_a_login(self, mw_mock):
        with _enter(_submit_env(token=None, force=False)):
            with pytest.raises(ValueError):
                _submit_deck_op(_deck(mw_mock), 1, 5, "c", [{"filename": "a.mp3"}], {})

    def test_auto_approve_keeps_the_chosen_rationale_and_details(self, mw_mock):
        deck = _deck(mw_mock)
        resp = _resp(status=200)
        with (
            _enter(_submit_env(token="tok")),
            patch("api_client.api_client.post_gzip", return_value=resp) as mock_post,
        ):
            _submit_deck_op(deck, 1, 5, "commit", [], {}, auto_approve=True)
        payload = mock_post.call_args.args[1]
        assert payload["force_overwrite"] is True
        assert payload["rationale"] == 5
        assert payload["commit_text"] == "commit"

    def test_the_stored_setting_alone_does_not_auto_approve(self, mw_mock):
        deck = _deck(mw_mock)
        resp = _resp(status=200)
        with (
            _enter(_submit_env(token="tok", force=True)),
            patch("api_client.api_client.post_gzip", return_value=resp) as mock_post,
        ):
            _submit_deck_op(deck, 1, 5, "commit", [], {}, auto_approve=False)
        assert mock_post.call_args.args[1]["force_overwrite"] is False

    def test_a_missing_rationale_is_rejected(self, mw_mock):
        with _enter(_submit_env()):
            with pytest.raises(ValueError):
                _submit_deck_op(_deck(mw_mock), 1, None, "c", [], {})

    def test_auto_approve_still_needs_a_rationale(self, mw_mock):
        with _enter(_submit_env(token="tok")):
            with pytest.raises(ValueError):
                _submit_deck_op(_deck(mw_mock), 1, None, "c", [], {}, auto_approve=True)


class TestSubmitDeckOpRequest:
    def test_the_deck_is_gzipped_to_submitcard_with_a_long_timeout(self, mw_mock):
        mw_mock.col.decks.name.return_value = "Parent::Child"
        deck = _deck(mw_mock)
        with (
            _enter(_submit_env(personal_tags=["personal"])),
            patch("api_client.api_client.post_gzip", return_value=_resp()) as post,
            patch("export_manager.deck_initializer") as deck_initializer,
        ):
            _submit_deck_op(deck, 1, 5, "my commit", [], {})

        assert post.call_args.args[0] == "/submitCard"
        assert post.call_args.kwargs["timeout"] == 120
        payload = post.call_args.args[1]
        assert payload == {
            "remote_deck": "h1",
            "deck_path": "Parent::Child",
            "new_name": "LocalName",
            "deck": payload["deck"],
            "rationale": 5,
            "commit_text": "my commit",
            "force_overwrite": False,
        }
        # Personal tags must never leave the machine.
        deck_initializer.remove_tags_from_notes.assert_called_once_with(
            deck, ["personal"]
        )

    def test_without_personal_tags_nothing_is_scrubbed(self, mw_mock):
        with (
            _enter(_submit_env(personal_tags=[])),
            patch("api_client.api_client.post_gzip", return_value=_resp()),
            patch("export_manager.deck_initializer") as deck_initializer,
        ):
            _submit_deck_op(_deck(mw_mock), 1, 5, "c", [], {})
        deck_initializer.remove_tags_from_notes.assert_not_called()

    def test_none_auto_approve_and_commit_text_are_coerced(self, mw_mock):
        with (
            _enter(_submit_env()),
            patch("api_client.api_client.post_gzip", return_value=_resp()) as post,
        ):
            _submit_deck_op(
                _deck(mw_mock), 1, 5, None, [], {}, auto_approve=None  # type: ignore[arg-type]
            )
        payload = post.call_args.args[1]
        assert payload["force_overwrite"] is False
        assert payload["commit_text"] == ""

    def test_every_lookup_is_scoped_to_the_deck_hash_and_id(self, mw_mock):
        deck = _deck(mw_mock)
        with (
            patch(
                "export_manager.get_deck_hash_from_did", return_value="hash-x"
            ) as hash_for,
            patch("export_manager.get_personal_tags", return_value=[]) as tags,
            patch("export_manager.get_local_deck_from_hash", return_value="L") as local,
            patch(
                "export_manager.get_maintainer_data", return_value=("tok", False)
            ) as maintainer,
            _DEFAULT_JSON,
            patch("api_client.api_client.post_gzip", return_value=_resp()),
            patch("export_manager.deck_initializer"),
        ):
            _submit_deck_op(deck, 7, 5, "c", [], {})

        # The deck id selects the cloud deck; a wrong argument here would
        # submit the suggestion against the wrong deck.
        assert hash_for.call_args.args == (7,)
        tags.assert_called_once_with("hash-x")
        maintainer.assert_called_once_with("hash-x")
        local.assert_called_once_with("hash-x")
        assert mw_mock.col.decks.name.call_args.args == (7,)

    def test_a_stale_deck_representation_is_refreshed_inside_the_request(self, mw_mock):
        deck = _deck(mw_mock)
        deck.refresh_notes = MagicMock()
        with (
            _enter(_submit_env()),
            patch("api_client.api_client.post_gzip", return_value=_resp()),
        ):
            _submit_deck_op(deck, 1, 5, "c", [], {}, media_files_refresh=[("a", "g")])
        deck.refresh_notes.assert_called_once_with([("a", "g")])

    def test_a_failed_refresh_does_not_block_the_submission(self, mw_mock):
        deck = _deck(mw_mock)
        deck.refresh_notes = MagicMock(side_effect=RuntimeError("stale"))
        with (
            _enter(_submit_env()),
            patch("api_client.api_client.post_gzip", return_value=_resp()) as post,
        ):
            _submit_deck_op(deck, 1, 5, "c", [], {}, media_files_refresh=[("a", "g")])

        post.assert_called_once()

    def test_without_a_refresh_list_the_deck_is_left_alone(self, mw_mock):
        deck = _deck(mw_mock)
        deck.refresh_notes = MagicMock()
        with (
            _enter(_submit_env()),
            patch("api_client.api_client.post_gzip", return_value=_resp()),
        ):
            _submit_deck_op(deck, 1, 5, "c", [], {}, media_files_refresh=None)
        deck.refresh_notes.assert_not_called()

    def test_media_returns_the_upload_instructions(self, mw_mock):
        with (
            _enter(_submit_env()),
            patch("api_client.api_client.post_gzip", return_value=_resp()),
        ):
            result = _submit_deck_op(
                _deck(mw_mock),
                1,
                5,
                "c",
                [{"filename": "a.mp3"}],
                {"a.mp3": "/a.mp3"},
            )

        assert result == (
            "h1",
            "",
            [{"filename": "a.mp3"}],
            {"a.mp3": "/a.mp3"},
            False,
        )

    def test_without_media_the_pipeline_stops(self, mw_mock):
        with (
            _enter(_submit_env()),
            patch("api_client.api_client.post_gzip", return_value=_resp()),
        ):
            assert _submit_deck_op(_deck(mw_mock), 1, 5, "c", [], {}) is None

    def test_the_serialized_deck_is_utf8_and_readable(self, mw_mock):
        with (
            _enter(_submit_env()),
            patch.object(
                export_manager.Deck,
                "default_json",
                staticmethod(lambda obj: {"name": "Ünïcode", "id": 3}),
            ),
            patch("api_client.api_client.post_gzip", return_value=_resp()) as post,
        ):
            _submit_deck_op(_deck(mw_mock), 1, 5, "c", [], {})

        raw = post.call_args.args[1]["deck"]
        assert "Ünïcode" in raw
        assert '\n    "name"' in raw


class TestSubmitDeckOpServerErrors:
    def _raise(self, exc):
        return patch("api_client.api_client.post_gzip", side_effect=exc)

    def test_a_missing_response_is_reported_as_a_network_error(self, mw_mock):
        err = requests.exceptions.HTTPError("no response")
        err.response = None
        with _enter(_submit_env()), self._raise(err):
            with pytest.raises(RuntimeError):
                _submit_deck_op(_deck(mw_mock), 1, 5, "c", [], {})

    @pytest.mark.parametrize(
        "server_text,expected_type",
        [
            # Errors the user can act on are ValueErrors …
            ("Notetype Error: abc-123", ValueError),
            ("Subdecks are not allowed", ValueError),
            ("Deck does not exist", ValueError),
            # … an unknown server failure is not.
            ("Something else", RuntimeError),
        ],
    )
    def test_server_refusals_map_to_the_right_error_class(
        self, mw_mock, server_text, expected_type
    ):
        resp = _resp(400, server_text)
        with _enter(_submit_env()), self._raise(_http_error(resp)):
            with pytest.raises(expected_type):
                _submit_deck_op(_deck(mw_mock), 1, 5, "c", [], {})

    def test_an_empty_error_body_is_still_an_error(self, mw_mock):
        resp = _resp(500, "")
        with _enter(_submit_env()), self._raise(_http_error(resp)):
            with pytest.raises(RuntimeError):
                _submit_deck_op(_deck(mw_mock), 1, 5, "c", [], {})

    def test_an_unexpected_failure_is_reported_and_reraised(self, mw_mock):
        with (
            _enter(_submit_env()),
            self._raise(RuntimeError("kaboom")),
            patch("export_manager.capture_media_exception") as capture,
            pytest.raises(RuntimeError),
        ):
            _submit_deck_op(_deck(mw_mock), 3, 5, "c", [], {})

        capture.assert_called_once()


# ──────────────────────────────────────────────────────────────────────
# suggest_notes
# ──────────────────────────────────────────────────────────────────────


class TestSuggestNotesGuards:
    def test_without_a_collection_nothing_is_suggested(self, mw_mock):
        with (
            patch("export_manager.is_collection_available", return_value=False),
            patch("export_manager.aqt.utils.showWarning") as warning,
            patch("export_manager.QueryOp") as query_op,
        ):
            suggest_notes([1], 5)

        warning.assert_called_once()
        query_op.assert_not_called()

    def test_an_empty_selection_is_rejected(self, mw_mock):
        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch("export_manager.aqt.utils.showWarning") as warning,
            patch("export_manager.QueryOp") as query_op,
        ):
            suggest_notes([], 5)

        warning.assert_called_once()
        query_op.assert_not_called()

    def test_a_note_that_no_longer_exists_is_reported(self, mw_mock):
        mw_mock.col.get_note.return_value = None
        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch("export_manager.show_exception") as show_exception,
            patch("export_manager.QueryOp") as query_op,
        ):
            suggest_notes([42], 5)

        assert isinstance(show_exception.call_args.kwargs["exception"], ValueError)
        query_op.assert_not_called()

    def test_more_than_two_thousand_notes_is_rejected(self, mw_mock):
        mw_mock.col.get_note.side_effect = lambda nid: MagicMock()
        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch("export_manager.aqt.utils.showInfo") as info,
            patch("export_manager.QueryOp") as query_op,
        ):
            suggest_notes(list(range(2001)), 5)

        info.assert_called_once()
        query_op.assert_not_called()

    def test_exactly_two_thousand_notes_is_allowed(self, mw_mock):
        notes = [_CheapNote() for _ in range(2000)]
        mw_mock.col.get_note.side_effect = lambda nid: notes[nid]
        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch(
                "export_manager.get_deck_hash_from_card", return_value=("hash", None)
            ),
            patch("export_manager.get_did_from_hash", return_value=7),
            patch("export_manager.QueryOp") as query_op,
            patch("export_manager.aqt.utils.showInfo") as info,
        ):
            suggest_notes(list(range(2000)), 5)

        info.assert_not_called()
        query_op.assert_called_once()

    def test_notes_that_are_not_in_a_cloud_deck_are_rejected(self, mw_mock):
        mw_mock.col.get_note.return_value = _note_with_card()
        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch(
                "export_manager.get_deck_hash_from_card", return_value=(None, "reason")
            ),
            patch("export_manager.aqt.utils.showInfo") as info,
            patch("export_manager.QueryOp") as query_op,
        ):
            suggest_notes([1], 5)

        info.assert_called_once()
        query_op.assert_not_called()

    def test_notes_from_different_cloud_decks_are_rejected(self, mw_mock):
        notes = [_note_with_card(), _note_with_card()]
        mw_mock.col.get_note.side_effect = lambda nid: notes[nid]
        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch(
                "export_manager.get_deck_hash_from_card",
                side_effect=[("hash-a", None), ("hash-b", None)],
            ),
            patch("export_manager.aqt.utils.showInfo") as info,
            patch("export_manager.QueryOp") as query_op,
        ):
            suggest_notes([0, 1], 5)

        info.assert_called_once()
        query_op.assert_not_called()

    def test_a_cloud_deck_without_a_local_deck_is_rejected(self, mw_mock):
        mw_mock.col.get_note.return_value = _note_with_card()
        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch(
                "export_manager.get_deck_hash_from_card", return_value=("hash", None)
            ),
            patch("export_manager.get_did_from_hash", return_value=None),
            patch("export_manager.aqt.utils.showInfo") as info,
            patch("export_manager.QueryOp") as query_op,
        ):
            suggest_notes([1], 5)

        info.assert_called_once()
        query_op.assert_not_called()


class TestSuggestNotesPreparation:
    def _run(self, mw_mock, nids=(11, 12), invoke_success=False):
        mw_mock.col.get_note.side_effect = lambda nid: _note_with_card()
        editor = MagicMock(name="editor")
        with (
            patch("export_manager.QApplication.focusWidget", return_value=None),
            patch("export_manager.is_collection_available", return_value=True),
            patch(
                "export_manager.get_deck_hash_from_card", return_value=("hash", None)
            ),
            patch("export_manager.get_did_from_hash", return_value=7),
            patch("export_manager.QueryOp") as query_op,
            patch("export_manager.QTimer") as timer,
            patch("export_manager._on_suggest_deck_prepared") as prepared,
        ):
            suggest_notes(list(nids), 5, editor=editor)
            if invoke_success:
                query_op.call_args.kwargs["success"]("prepare-result")
                timer.singleShot.call_args.args[1]()
        return query_op, timer, prepared, editor

    def test_preparation_runs_in_the_background_for_the_selected_notes(self, mw_mock):
        query_op, _timer, _prepared, editor = self._run(mw_mock)
        kwargs = query_op.call_args.kwargs
        assert kwargs["parent"] is editor.widget

        with patch("export_manager._prepare_deck_for_suggestion") as prepare:
            prepare.return_value = "prepared"
            assert kwargs["op"]("col") == "prepared"
        prepare.assert_called_once_with(7, [11, 12], "hash")

        op_result = query_op.return_value.failure.return_value
        op_result.with_progress.assert_called_once()
        op_result.run_in_background.assert_called_once()

    def test_the_prepared_deck_is_handed_to_the_next_step(self, mw_mock):
        _query_op, timer, prepared, editor = self._run(mw_mock, invoke_success=True)

        assert timer.singleShot.call_args.args[0] == 0
        prepared.assert_called_once_with("prepare-result", 7, "hash", 5, editor, None)

    def test_a_connection_error_is_reported(self, mw_mock):
        query_op, _timer, _prepared, _editor = self._run(mw_mock)
        failure = query_op.return_value.failure.call_args.args[0]
        with (
            patch("export_manager.aqt.utils.showWarning") as warning,
            patch("export_manager._handle_operation_aborted") as aborted,
        ):
            failure(export_manager.ApiConnectionError("offline"))

        warning.assert_called_once()
        aborted.assert_not_called()

    def test_an_aborted_preparation_is_swallowed(self, mw_mock):
        query_op, _timer, _prepared, _editor = self._run(mw_mock)
        failure = query_op.return_value.failure.call_args.args[0]
        with patch("export_manager._handle_operation_aborted", return_value=True):
            failure(OperationAbortedError("closed", phase="suggestion"))

    def test_an_unexpected_preparation_failure_is_reraised(self, mw_mock):
        query_op, _timer, _prepared, _editor = self._run(mw_mock)
        failure = query_op.return_value.failure.call_args.args[0]
        with (
            patch("export_manager._handle_operation_aborted", return_value=False),
            pytest.raises(ValueError),
        ):
            failure(ValueError("boom"))

    def test_a_setup_failure_is_reported_instead_of_crashing(self, mw_mock):
        mw_mock.col.get_note.return_value = _note_with_card()
        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch(
                "export_manager.get_deck_hash_from_card",
                side_effect=ValueError("boom"),
            ),
            patch("export_manager.show_exception") as show_exception,
        ):
            suggest_notes([1], 5)

        show_exception.assert_called_once()

    def test_a_setup_connection_error_is_reported_directly(self, mw_mock):
        mw_mock.col.get_note.return_value = _note_with_card()
        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch(
                "export_manager.get_deck_hash_from_card",
                side_effect=export_manager.ApiConnectionError("offline"),
            ),
            patch("export_manager.aqt.utils.showWarning") as warning,
            patch("export_manager.show_exception") as show_exception,
        ):
            suggest_notes([1], 5)

        warning.assert_called_once()
        show_exception.assert_not_called()


# ──────────────────────────────────────────────────────────────────────
# _on_suggest_deck_prepared
# ──────────────────────────────────────────────────────────────────────


class TestOnSuggestDeckPrepared:
    def test_without_a_collection_nothing_happens(self, mw_mock):
        with (
            patch("export_manager.is_collection_available", return_value=False),
            patch("export_manager.aqt.utils.showWarning") as warning,
            patch("export_manager.get_maintainer_data") as maintainer,
        ):
            _on_suggest_deck_prepared(("deck", []), 7, "hash", 5, None)

        warning.assert_called_once()
        maintainer.assert_not_called()

    def test_a_missing_login_stops_the_suggestion(self, mw_mock):
        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch("export_manager.get_maintainer_data", return_value=(None, False)),
            patch("export_manager.aqt.utils.showWarning") as warning,
            patch("export_manager.QueryOp") as query_op,
        ):
            _on_suggest_deck_prepared(("deck", []), 7, "hash", 5, None)

        warning.assert_called_once()
        query_op.assert_not_called()

    def test_a_cancelled_commit_dialog_stops_the_suggestion(self, mw_mock):
        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch("export_manager.get_maintainer_data", return_value=("tok", False)),
            patch("export_manager.get_commit_info", return_value=None) as commit_info,
            patch("export_manager.QueryOp") as query_op,
            patch("export_manager.aqt.utils.tooltip") as tooltip,
        ):
            _on_suggest_deck_prepared(("deck", []), 7, "hash", 5, "ED")

        assert commit_info.call_args.args[0] == 5
        tooltip.assert_called_once()
        query_op.assert_not_called()

    def test_a_commit_dialog_without_a_rationale_stops_the_suggestion(self, mw_mock):
        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch("export_manager.get_maintainer_data", return_value=("tok", False)),
            patch("export_manager.get_commit_info", return_value=(None, None, False)),
            patch("export_manager.QueryOp") as query_op,
            patch("export_manager.aqt.utils.tooltip") as tooltip,
        ):
            _on_suggest_deck_prepared(("deck", []), 7, "hash", 5, None)

        tooltip.assert_called_once()
        query_op.assert_not_called()

    def test_the_commit_dialog_values_are_used_for_the_submission(self, mw_mock):
        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch(
                "export_manager.get_maintainer_data", return_value=("tok", False)
            ) as maintainer,
            patch(
                "export_manager.get_commit_info", return_value=(7, "my reason", False)
            ) as commit_info,
            patch("export_manager.QueryOp") as query_op,
            patch("export_manager._on_suggest_media_optimized") as optimized,
        ):
            _on_suggest_deck_prepared(("deck", ["m"]), 7, "hash", 5, "ED")
            query_op.call_args.kwargs["success"]("opt")

        assert maintainer.call_args.args == ("hash",)
        assert commit_info.call_args.args[0] == 5
        optimized.assert_called_once_with(
            "opt", "deck", ["m"], 7, 7, "my reason", "ED", False
        )

        op_obj = query_op.return_value
        op_obj.with_progress.assert_called_once()
        op_obj.run_in_background.assert_called_once()

    def test_a_new_card_opens_the_dialog_without_a_progress_bar(self, mw_mock):
        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch("export_manager.get_maintainer_data", return_value=("tok", False)),
            patch(
                "export_manager.get_commit_info", return_value=(6, "", False)
            ) as commit_info,
            patch("export_manager.QueryOp") as query_op,
            patch("export_manager._on_suggest_media_optimized") as optimized,
        ):
            _on_suggest_deck_prepared(("deck", []), 7, "hash", 6, None)
            query_op.call_args.kwargs["success"]("opt")

        assert commit_info.call_args.args[0] == 6
        optimized.assert_called_once_with("opt", "deck", [], 7, 6, "", None, False)
        op_obj = query_op.return_value
        op_obj.with_progress.assert_not_called()
        op_obj.run_in_background.assert_called_once()

    def test_the_decks_setting_only_pre_fills_the_checkbox(self, mw_mock):
        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch("export_manager.get_maintainer_data", return_value=("tok", True)),
            patch(
                "export_manager.get_commit_info", return_value=(5, "why", False)
            ) as commit_info,
            patch("export_manager.QueryOp") as query_op,
            patch("export_manager._on_suggest_media_optimized") as optimized,
        ):
            _on_suggest_deck_prepared(("deck", []), 7, "hash", 5, None)
            query_op.call_args.kwargs["success"]("opt")

        assert commit_info.call_args.kwargs["auto_approve"] is True
        optimized.assert_called_once_with("opt", "deck", [], 7, 5, "why", None, False)

    def test_ticking_the_checkbox_auto_approves_this_suggestion(self, mw_mock):
        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch("export_manager.get_maintainer_data", return_value=("tok", False)),
            patch("export_manager.get_commit_info", return_value=(5, "why", True)),
            patch("export_manager.QueryOp") as query_op,
            patch("export_manager._on_suggest_media_optimized") as optimized,
        ):
            _on_suggest_deck_prepared(("deck", []), 7, "hash", 5, None)
            query_op.call_args.kwargs["success"]("opt")

        optimized.assert_called_once_with("opt", "deck", [], 7, 5, "why", None, True)

    def test_prepare_deck_aborts_when_collection_closed(self, mw_mock, monkeypatch):
        no_col = MagicMock(col=None)
        monkeypatch.setattr("utils.mw", no_col)
        with patch("export_manager.deck_initializer.from_collection") as mock_from:
            with pytest.raises(export_manager.OperationAbortedError):
                export_manager._prepare_deck_for_suggestion(1, [1], "hash")
        mock_from.assert_not_called()

    def test_a_connection_error_is_reported(self, mw_mock):
        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch(
                "export_manager.get_maintainer_data",
                side_effect=export_manager.ApiConnectionError("offline"),
            ),
            patch("export_manager.aqt.utils.showWarning") as warning,
            patch("export_manager.show_exception") as show_exception,
        ):
            _on_suggest_deck_prepared(("deck", []), 7, "hash", 5, None)

        warning.assert_called_once()
        show_exception.assert_not_called()

    def test_an_unexpected_failure_is_reported(self, mw_mock):
        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch("export_manager.get_maintainer_data", side_effect=ValueError("boom")),
            patch("export_manager.show_exception") as show_exception,
        ):
            _on_suggest_deck_prepared(("deck", []), 7, "hash", 5, None)

        show_exception.assert_called_once()

    def test_suggest_deck_prepared_optimizes_only_note_media_without_notetype_media(
        self, mw_mock
    ):
        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch("export_manager.get_maintainer_data", return_value=("tok", False)),
            patch(
                "export_manager.get_commit_info", return_value=(5, "rationale", False)
            ),
            patch("export_manager.QueryOp") as query_op,
            patch("export_manager._sync_optimize_media_and_update_refs") as optimize,
        ):
            media_files = [("note_pic.png", "guid-1")]
            _on_suggest_deck_prepared(("deck", media_files), 7, "hash", 5, None)
            query_op.call_args.kwargs["op"](None)

        optimize.assert_called_once_with(media_files)


# ──────────────────────────────────────────────────────────────────────
# start_suggest_missing_media
# ──────────────────────────────────────────────────────────────────────


class TestStartSuggestMissingMedia:
    def test_passes_filtered_note_media_and_notetype_media_to_optimizer(self, mw_mock):
        deck_hash = "deck_hash_123"
        did = 42
        missing_files = ["note1.png", "_script.js"]
        webresult = (deck_hash, missing_files)

        mw_mock.col.decks.get.return_value = {
            "id": did,
            "name": "TestDeck",
            "dyn": False,
        }
        mw_mock.col.decks.name.return_value = "TestDeck"

        deck_repr = MagicMock()
        deck_repr.anki_dict = {}
        deck_repr.get_protected_fields.return_value = set()
        deck_repr.get_media_file_note_map.return_value = [
            ("note1.png", "note-guid-1"),
            ("note2.png", "note-guid-2"),
        ]
        deck_repr.get_notetype_media_file_map.return_value = [
            ("_script.js", "model-uuid-1"),
            ("_unused.css", "model-uuid-2"),
        ]

        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch("export_manager.get_did_from_hash", return_value=did),
            patch("export_manager.disambiguate_note_model_uuids"),
            patch(
                "export_manager.deck_initializer.from_collection",
                return_value=deck_repr,
            ),
            patch("export_manager.deck_initializer.trim_empty_children"),
            patch("export_manager.QueryOp") as query_op,
            patch("export_manager._sync_optimize_media_and_update_refs") as optimize,
        ):
            start_suggest_missing_media(webresult)

            assert query_op.called
            query_op.call_args.kwargs["op"](None)

            optimize.assert_called_once_with(
                [("note1.png", "note-guid-1")],
                [("_script.js", "model-uuid-1")],
            )
            query_op.return_value.run_in_background.assert_called_once()

    def test_no_missing_media_shows_info_and_aborts_without_query_op(self, mw_mock):
        deck_hash = "deck_hash_123"
        did = 42
        missing_files = ["unrelated.png"]
        webresult = (deck_hash, missing_files)

        mw_mock.col.decks.get.return_value = {
            "id": did,
            "name": "TestDeck",
            "dyn": False,
        }
        mw_mock.col.decks.name.return_value = "TestDeck"

        deck_repr = MagicMock()
        deck_repr.anki_dict = {}
        deck_repr.get_protected_fields.return_value = set()
        deck_repr.get_media_file_note_map.return_value = [("note1.png", "note-guid-1")]
        deck_repr.get_notetype_media_file_map.return_value = [
            ("_script.js", "model-uuid-1")
        ]

        with (
            patch("export_manager.is_collection_available", return_value=True),
            patch("export_manager.get_did_from_hash", return_value=did),
            patch("export_manager.disambiguate_note_model_uuids"),
            patch(
                "export_manager.deck_initializer.from_collection",
                return_value=deck_repr,
            ),
            patch("export_manager.deck_initializer.trim_empty_children"),
            patch("export_manager.QueryOp") as query_op,
            patch("export_manager.aqt.utils.showInfo") as show_info,
        ):
            start_suggest_missing_media(webresult)

            show_info.assert_called_once()
            assert "No missing media files to upload." in show_info.call_args[0][0]
            query_op.assert_not_called()

    def test_early_guards_and_error_paths_for_missing_media(self, mw_mock):
        from api_client import ApiConnectionError

        # Empty missing files
        with (
            patch("export_manager.aqt.utils.showInfo") as show_info,
            patch("export_manager.get_did_from_hash") as get_did,
        ):
            start_suggest_missing_media(("dh", []))
        show_info.assert_called_once()
        get_did.assert_not_called()

        # Unknown deck id
        with (
            patch("export_manager.get_did_from_hash", return_value=None),
            patch("export_manager.aqt.utils.showWarning") as show_warn,
        ):
            start_suggest_missing_media(("dh", ["a.png"]))
        show_warn.assert_called_once()

        # Filtered / dynamic deck
        mw_mock.col.decks.get.return_value = {"id": 9, "dyn": True}
        with (
            patch("export_manager.get_did_from_hash", return_value=9),
            patch("export_manager.deck_initializer.from_collection") as from_col,
        ):
            start_suggest_missing_media(("dh", ["a.png"]))
        from_col.assert_not_called()

        # ApiConnectionError -> showWarning, not show_exception
        mw_mock.col.decks.get.return_value = {"id": 9, "dyn": False}
        mw_mock.col.decks.name.return_value = "Parent::Leaf"
        with (
            patch("export_manager.get_did_from_hash", return_value=9),
            patch(
                "export_manager.deck_initializer.from_collection",
                side_effect=ApiConnectionError("offline"),
            ),
            patch("export_manager.aqt.utils.showWarning") as show_warn,
            patch("export_manager.show_exception") as show_exc,
        ):
            start_suggest_missing_media(("dh", ["a.png"]))
        show_warn.assert_called_once()
        show_exc.assert_not_called()

        # Unexpected exception -> show_exception
        with (
            patch("export_manager.get_did_from_hash", return_value=9),
            patch(
                "export_manager.deck_initializer.from_collection",
                side_effect=RuntimeError("boom"),
            ),
            patch("export_manager.show_exception") as show_exc,
        ):
            start_suggest_missing_media(("dh", ["a.png"]))
        show_exc.assert_called_once()

        # Nested deck name trimmed to leaf before background QueryOp
        deck_repr = MagicMock()
        deck_repr.anki_dict = {}
        deck_repr.get_media_file_note_map.return_value = [("a.png", "g1")]
        deck_repr.get_notetype_media_file_map.return_value = []
        with (
            patch("export_manager.get_did_from_hash", return_value=9),
            patch("export_manager.disambiguate_note_model_uuids"),
            patch(
                "export_manager.deck_initializer.from_collection",
                return_value=deck_repr,
            ),
            patch("export_manager.deck_initializer.trim_empty_children"),
            patch("export_manager.QueryOp"),
        ):
            start_suggest_missing_media(("dh", ["a.png"]))
        assert deck_repr.anki_dict["name"] == "Leaf"


# ──────────────────────────────────────────────────────────────────────
# Protect-tag preservation on upload
# ──────────────────────────────────────────────────────────────────────


class _SerializableAnkiNote:
    def __init__(self, guid, fields, tags):
        self.id = 1
        self.guid = guid
        self.fields = list(fields)
        self.tags = list(tags)


def _deck_with_note(mw_mock, tags):
    deck = _deck(mw_mock)
    note = Note(
        anki_note=_SerializableAnkiNote(
            guid="note-guid-1",
            fields=["Front value", "Back value"],
            tags=tags,
        )
    )
    note.note_model_uuid = "model-uuid-1"
    deck.notes = [note]
    return deck


class TestProtectTagsPreservedOnUpload:
    def test_tags_to_strip_on_export_excludes_protect_prefix(self):
        tags = [
            "leech",
            "marked",
            "AnkiCollab_Personal",
            "AnkiCollab_Protect",
            "ankicollab_protect",
            "AnkiCollab_Protect::Front",
            "AnkiCollab_Protect_Extra",
            "custom_tag",
        ]
        assert _tags_to_strip_on_export(tags) == [
            "leech",
            "marked",
            "AnkiCollab_Personal",
            "AnkiCollab_Protect_Extra",
            "custom_tag",
        ]

    @pytest.mark.parametrize(
        "protect_tag",
        [
            "AnkiCollab_Protect::Front",
            "AnkiCollab_Protect::All",
            "AnkiCollab_Protect::Tags",
        ],
    )
    def test_submit_deck_op_keeps_protect_tags_and_strips_personal_tags(
        self, mw_mock, protect_tag
    ):
        import json

        mw_mock.col.decks.name.return_value = "Parent"
        deck = _deck_with_note(
            mw_mock,
            tags=["topic", "leech", "AnkiCollab_Personal::Mine", protect_tag],
        )
        with (
            patch("export_manager.get_deck_hash_from_did", return_value="h1"),
            patch(
                "export_manager.get_personal_tags",
                side_effect=lambda h: get_personal_tags(h),
            ),
            patch("export_manager.config_manager.get_stored_config", return_value={}),
            patch("export_manager.get_local_deck_from_hash", return_value="Parent"),
            patch("export_manager.get_maintainer_data", return_value=("tok", False)),
            patch("api_client.api_client.post_gzip", return_value=_resp()) as post,
        ):
            _submit_deck_op(deck, 1, 5, "commit", [], {})

        payload = post.call_args.args[1]
        sent_tags = json.loads(payload["deck"])["notes"][0]["tags"]
        assert protect_tag in sent_tags
        assert "topic" in sent_tags
        assert "leech" not in sent_tags
        assert "AnkiCollab_Personal::Mine" not in sent_tags

    def test_create_deck_op_keeps_protect_tags_and_strips_personal_tags(self, mw_mock):
        import json

        deck = _deck_with_note(
            mw_mock,
            tags=[
                "topic",
                "leech",
                "AnkiCollab_Personal::Mine",
                "AnkiCollab_Protect::Front",
            ],
        )
        with (
            patch(
                "export_manager.get_personal_tags",
                side_effect=lambda h: get_personal_tags(h),
            ),
            patch("export_manager.config_manager.get_stored_config", return_value={}),
            patch(
                "api_client.api_client.post_gzip",
                return_value=_resp(json_payload={"status": 0}),
            ) as post,
        ):
            _create_deck_op(deck)

        payload = post.call_args.args[1]
        sent_tags = json.loads(payload["deck"])["notes"][0]["tags"]
        assert "AnkiCollab_Protect::Front" in sent_tags
        assert "topic" in sent_tags
        assert "leech" not in sent_tags
        assert "AnkiCollab_Personal::Mine" not in sent_tags

    def test_protected_field_media_skips_optimization_and_upload(self, mw_mock):
        from crowd_anki.representation.note_model import NoteModel
        from tests.conftest import make_notetype

        nt = make_notetype(
            name="Basic",
            fields=["Front", "MaintainerProtected", "UserProtected"],
            model_uuid="model-uuid-1",
            model_id=10,
        )
        deck = _deck(mw_mock)
        deck.metadata = DeckMetadata(
            models={"model-uuid-1": NoteModel(nt)}, deck_configs={}
        )
        anki_note = _SerializableAnkiNote(
            guid="note-guid-1",
            fields=["plain text", '<img src="secret1.png">', '<img src="secret2.png">'],
            tags=["AnkiCollab_Protect::UserProtected"],
        )
        anki_note.mid = 10
        note = Note(anki_note=anki_note)
        note.note_model_uuid = "model-uuid-1"
        deck.notes = [note]

        mw_mock.col.decks.name.return_value = "Parent"
        mw_mock.col.media.files_in_str.side_effect = lambda mid, field: (
            ["secret1.png"]
            if "secret1.png" in field
            else (["secret2.png"] if "secret2.png" in field else [])
        )

        response = _resp(
            json_payload=[
                {
                    "guid": "model-uuid-1",
                    "name": "Basic",
                    "fields": [{"name": "MaintainerProtected"}],
                }
            ]
        )

        with (
            patch("export_manager.disambiguate_note_model_uuids"),
            patch("export_manager.deck_initializer.from_collection", return_value=deck),
            patch("export_manager.deck_initializer.trim_empty_children"),
            patch("export_manager.NoteSorter"),
            patch("api_client.api_client.get", return_value=response),
            patch("export_manager.main.media_manager.optimize_media_for_upload") as opt,
        ):
            _prepared_deck, media_files = _prepare_deck_for_suggestion(
                did=1, nids=[1], deckHash="h1"
            )
            assert media_files == []

            filename_mapping, files_info, file_paths = (
                _sync_optimize_media_and_update_refs(media_files)
            )
            assert filename_mapping == {}
            assert files_info == []
            assert file_paths == {}
            opt.assert_not_called()

    def test_create_deck_op_status_1_records_pull_in_note_status_store(self):
        deck = MagicMock()
        deck.get_media_file_note_map.return_value = []
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"status": 1, "message": "h-new"}
        store = MagicMock()

        with (
            patch("export_manager.deck_initializer.remove_tags_from_notes"),
            patch("export_manager.json.dumps", return_value="{}"),
            patch("api_client.api_client.post_gzip", return_value=resp),
            patch(
                "export_manager.note_status.CollabNoteStore.for_current_profile",
                return_value=store,
            ),
            patch("export_manager.note_status.record_pull") as record_pull,
        ):
            res = _create_deck_op(deck)

        assert res["status"] == 1
        record_pull.assert_called_once_with(store, "h-new", deck, [], full_deck=True)

    def test_create_deck_op_handles_413_and_network_and_unexpected_errors(self):
        deck = MagicMock()
        deck.get_media_file_note_map.return_value = []
        resp_413 = MagicMock(status_code=413, text="Payload Too Large")
        http_413 = requests.HTTPError("413", response=resp_413)
        resp_413.raise_for_status.side_effect = http_413

        with (
            patch("export_manager.deck_initializer.remove_tags_from_notes"),
            patch("export_manager.json.dumps", return_value="{}"),
        ):
            with patch("api_client.api_client.post_gzip", return_value=resp_413):
                with pytest.raises(RuntimeError, match="too large"):
                    _create_deck_op(deck)

            with patch(
                "api_client.api_client.post_gzip",
                side_effect=requests.RequestException("network fail"),
            ):
                with pytest.raises(RuntimeError, match="Deck creation failed"):
                    _create_deck_op(deck)

            with patch(
                "api_client.api_client.post_gzip",
                side_effect=ValueError("boom"),
            ):
                with pytest.raises(RuntimeError, match="unexpected error"):
                    _create_deck_op(deck)

    def test_create_deck_op_refreshes_notes_and_tolerates_refresh_error(self):
        deck = MagicMock()
        deck.refresh_notes.side_effect = RuntimeError("stale cache")
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"status": 0, "message": "ok"}

        with (
            patch("export_manager.deck_initializer.remove_tags_from_notes"),
            patch("export_manager.json.dumps", return_value="{}"),
            patch("api_client.api_client.post_gzip", return_value=resp),
        ):
            res = _create_deck_op(deck, media_files_refresh=[("a.png", "g1")])

        deck.refresh_notes.assert_called_once_with([("a.png", "g1")])
        assert res == {"status": 0, "message": "ok"}
