"""Tests for hooks.py — field-protection tag parsing, linked-deck config
resolution, and the destructive note-removal request construction.

``remove_notes()``/``request_note_removal()`` ask a remote server to delete
notes from a published deck.  A bug that included the *wrong* note GUIDs would
silently destroy the wrong user data, so these tests pin down exactly which
note IDs are included in the removal request — same rigor as the path-traversal
test for import destinations.
"""

import struct
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests_mock as rmock

import auth_manager as auth_manager_module
import config_manager
import hooks
from tests.mocks import spy_config_writes  # noqa: F401 (used in config tests)
from hooks import (
    _get_linked_base_hashes,
    _get_protected_fields_from_tags,
    remove_notes,
)

# Matches var_defs.PREFIX_PROTECTED_FIELDS
PROTECT_PREFIX = "AnkiCollab_Protect"


@pytest.fixture(autouse=True)
def _valid_token():
    """remove_notes() posts through api_client, which requires a real token."""
    with patch.object(
        auth_manager_module.auth_manager, "get_token", return_value="test_token"
    ):
        yield


class _FakeNote:
    def __init__(self, tags, fields=("Front", "Back")):
        self.tags = list(tags)
        self._fields = list(fields)

    def keys(self):
        return self._fields


class _FakeSeq:
    """Minimal stand-in for the QKeySequence returned by ``fromString``."""

    def __init__(self, native="", empty=False):
        self._native = native
        self._empty = empty

    def isEmpty(self):
        return self._empty

    def toString(self, _format):
        return self._native


def _fake_qkeysequence(native="", empty=False):
    """Build a QKeySequence stand-in whose ``fromString`` yields a fixed seq."""

    class _QKS:
        SequenceFormat = SimpleNamespace(NativeText="native")

        @staticmethod
        def fromString(raw):
            return _FakeSeq(native=native, empty=empty)

    return _QKS


class TestGetProtectedFieldsFromTags:
    def test_correct_extraction(self):
        note = _FakeNote([f"{PROTECT_PREFIX}::Field_One", "normal_tag"])
        assert _get_protected_fields_from_tags(note) == ["Field One"]

    def test_multiple_fields_and_tags_protection(self):
        note = _FakeNote(
            [
                f"{PROTECT_PREFIX}::Tags",
                f"{PROTECT_PREFIX}::My_Field",
                "other",
            ]
        )
        assert _get_protected_fields_from_tags(note) == ["Tags", "My Field"]

    def test_all_tag_returns_all_fields_plus_tags(self):
        note = _FakeNote([f"{PROTECT_PREFIX}::All"], fields=["Front", "Back", "Extra"])
        assert _get_protected_fields_from_tags(note) == [
            "Front",
            "Back",
            "Extra",
            "Tags",
        ]

    def test_no_protection_tags_returns_empty(self):
        assert _get_protected_fields_from_tags(_FakeNote(["leech", "marked"])) == []
        assert _get_protected_fields_from_tags(_FakeNote([])) == []

    def test_case_insensitive_prefix(self):
        note = _FakeNote([f"{PROTECT_PREFIX.lower()}::field_x"])
        assert _get_protected_fields_from_tags(note) == ["field x"]

    def test_malformed_tag_syntax_does_not_crash(self):
        # Bare prefix (no ::), empty field part, and unrelated prefixes.
        note = _FakeNote(
            [PROTECT_PREFIX, f"{PROTECT_PREFIX}::", "Other_Prefix::Whatever"]
        )
        result = _get_protected_fields_from_tags(note)
        assert isinstance(result, list)


class TestGetLinkedBaseHashes:
    def test_chain_resolution_from_list(self, mw_mock):
        config = {
            "settings": {},
            "abc": {"linked_deck_hashes": ["base1", "base2"]},
        }
        config_manager.write_config(config)
        assert _get_linked_base_hashes("abc") == ["base1", "base2"]

    def test_legacy_single_hash_migrates_and_writes(self, mw_mock, monkeypatch):
        config = {"settings": {}, "abc": {"linked_deck_hash": "legacy_hash"}}
        config_manager.write_config(config)
        writes = spy_config_writes(monkeypatch)

        result = _get_linked_base_hashes("abc")
        assert result == ["legacy_hash"]
        # Legacy key migrated to list form and persisted
        assert writes and "linked_deck_hashes" in writes[0]["abc"]

    def test_empty_config_returns_empty_list(self, mw_mock):
        config_manager.write_config({})
        assert _get_linked_base_hashes("abc") == []

    def test_missing_subscriber_returns_empty(self, mw_mock):
        config_manager.write_config({"settings": {}})
        assert _get_linked_base_hashes("nope") == []

    def test_non_dict_details_returns_empty(self, mw_mock):
        config_manager.write_config({"abc": "not-a-dict"})
        assert _get_linked_base_hashes("abc") == []

    def test_empty_hashes_list_falls_through(self, mw_mock):
        config = {"abc": {"linked_deck_hashes": []}}
        config_manager.write_config(config)
        assert _get_linked_base_hashes("abc") == []


def _note_with_card(nid, deck_hash):
    """A fake anki note whose first card maps to *deck_hash*."""
    card = MagicMock()
    note = MagicMock()
    note.id = nid
    note.cards.return_value = [card]

    def _hash_from_card(_card):
        return deck_hash, None

    return note, _hash_from_card


class TestRemoveNotes:
    def _setup(self, mw_mock, nids, deck_hash="shared_hash"):
        """Wire aqt.mw.col so each nid resolves to a note with a card."""
        notes = {nid: _note_with_card(nid, deck_hash)[0] for nid in nids}
        mw_mock.col.get_note.side_effect = lambda nid: notes.get(nid)

    @patch("hooks.delete_notes")
    @patch("hooks.get_commit_info")
    @patch("hooks.get_guids_from_noteids")
    @patch("hooks.get_deck_hash_from_card")
    @patch("hooks.auth_manager")
    @patch("hooks.askUser")
    def test_removal_request_contains_only_intended_guids(
        self,
        mock_ask,
        mock_am,
        mock_hash,
        mock_guids,
        mock_commit,
        mock_delete,
        mw_mock,
    ):
        mock_am.is_logged_in.return_value = True
        nids = [101, 102]
        self._setup(mw_mock, nids, deck_hash="target_hash")
        mock_hash.return_value = ("target_hash", None)
        mock_guids.return_value = ["guid_101", "guid_102"]
        mock_commit.return_value = (11, "remove these", False)
        mock_ask.return_value = False  # do not delete locally

        with rmock.Mocker() as m:
            m.post(rmock.ANY, json="ok", status_code=200)
            remove_notes(nids)

        req = m.last_request
        assert req.method == "POST"
        assert "/requestRemoval" in req.url
        payload = req.json()
        assert payload["remote_deck"] == "target_hash"
        assert payload["note_guids"] == ["guid_101", "guid_102"]
        assert payload["commit_text"] == "remove these"
        assert payload["force_overwrite"] is False
        # No local deletion when the user declines
        mock_delete.assert_not_called()

    @patch("hooks.delete_notes")
    @patch("hooks.get_commit_info")
    @patch("hooks.get_guids_from_noteids")
    @patch("hooks.get_deck_hash_from_card")
    @patch("hooks.auth_manager")
    @patch("hooks.askUser")
    def test_no_request_when_not_logged_in(
        self,
        mock_ask,
        mock_am,
        mock_hash,
        mock_guids,
        mock_commit,
        mock_delete,
        mw_mock,
    ):
        mock_am.is_logged_in.return_value = False
        remove_notes([101])
        mock_guids.assert_not_called()
        mock_delete.assert_not_called()

    @patch("hooks.delete_notes")
    @patch("hooks.get_commit_info")
    @patch("hooks.get_guids_from_noteids")
    @patch("hooks.get_deck_hash_from_card")
    @patch("hooks.auth_manager")
    @patch("hooks.askUser")
    def test_mixed_deck_notes_are_refused(
        self,
        mock_ask,
        mock_am,
        mock_hash,
        mock_guids,
        mock_commit,
        mock_delete,
        mw_mock,
    ):
        """Notes from different published decks must not be removed together."""
        mock_am.is_logged_in.return_value = True
        self._setup(mw_mock, [101, 102], deck_hash="ignored")
        # First note maps to deck_a, second note maps to deck_b → mismatch
        mock_hash.side_effect = [("deck_a", None), ("deck_b", None)]
        mock_commit.return_value = (11, "x", False)
        mock_ask.return_value = False

        with rmock.Mocker() as m:
            m.post(rmock.ANY, json="ok")
            remove_notes([101, 102])

        # No request should have been sent for a mixed-deck selection
        assert m.last_request is None or "/requestRemoval" not in m.last_request.url
        mock_guids.assert_not_called()
        mock_delete.assert_not_called()


def test_hooks_delegation_and_non_blocking_manual_update(mw_mock):
    import startup_sync

    with patch.object(startup_sync, "on_profile_opened") as opened:
        hooks.autoUpdate()
    opened.assert_called_once_with()

    call_order = []
    with (
        patch.object(
            startup_sync,
            "on_profile_will_close",
            side_effect=lambda: call_order.append("startup_sync"),
        ),
        patch("main.media_manager") as mm,
    ):

        async def _close():
            call_order.append("media_manager")

        mm.close = _close
        hooks.onProfileWillClose()
    assert call_order == ["startup_sync", "media_manager"]

    with patch.object(startup_sync, "register_hooks") as reg:
        hooks.hooks_init()
    reg.assert_called_once_with()

    # Logged out: no network, tooltip only when not silent
    with (
        patch.object(hooks.auth_manager, "has_stored_token", return_value=False),
        patch.object(hooks, "handle_pull") as hp,
        patch.object(hooks.aqt.utils, "tooltip") as tooltip,
    ):
        hooks.async_update(False)
        tooltip.assert_called_once()
        hooks.async_update(True)
        tooltip.assert_called_once()
    hp.assert_not_called()

    # Logged in: delegates to handle_pull with validate_token=True, zero main-thread CheckUserToken
    with (
        patch.object(hooks.auth_manager, "has_stored_token", return_value=True),
        patch.object(hooks, "handle_pull") as hp,
        patch("api_client.api_client.post_empty") as post_empty,
    ):
        hooks.async_update(False)
    post_empty.assert_not_called()
    hp.assert_called_once_with(None, False, validate_token=True)


class TestHooksSecurityAndDimensions:
    def test_open_note_on_ankicollab_validates_url_host_and_scheme(self, mw_mock):
        from urllib.parse import urlparse

        note = MagicMock()
        note.cards.return_value = [MagicMock()]
        mw_mock.col.get_note.return_value = note
        trusted = urlparse(hooks.WEBSITE_BASE_URL)
        trusted_scheme = trusted.scheme
        trusted_host = trusted.netloc

        with (
            patch("hooks.get_note_guid_from_id", return_value="g1"),
            patch("hooks.get_deck_hash_from_card", return_value=("dh", None)),
            patch("hooks.webbrowser.open") as wb_open,
        ):
            for bad_url in (
                "https://evil.example/review",
                "javascript:alert(1)",
                f"https://{trusted_host}.evil.com/review",
                (
                    f"http://{trusted_host}/review"
                    if trusted_scheme == "https"
                    else "ftp://host/x"
                ),
            ):
                resp = MagicMock(status_code=200)
                resp.json.return_value = {"url": bad_url}
                with patch("api_client.api_client.post_json", return_value=resp):
                    hooks._open_note_on_ankicollab(1)
            wb_open.assert_not_called()

            good_url = f"{trusted_scheme}://app.{trusted_host}/review/123"
            resp_ok = MagicMock(status_code=200)
            resp_ok.json.return_value = {"url": good_url}
            with patch("api_client.api_client.post_json", return_value=resp_ok):
                hooks._open_note_on_ankicollab(1)
            wb_open.assert_called_once_with(good_url)

    def test_remove_notes_skips_cardless_and_no_local_delete_on_http_error(
        self, mw_mock
    ):
        import requests

        cardless = MagicMock()
        cardless.cards.return_value = []
        valid = MagicMock()
        valid.cards.return_value = [MagicMock()]
        mw_mock.col.get_note.side_effect = lambda nid: cardless if nid == 1 else valid

        with (
            patch("hooks.auth_manager.is_logged_in", return_value=True),
            patch("hooks.showInfo") as show_info,
            patch("api_client.api_client.post_json") as post_json,
        ):
            mw_mock.col.get_note.side_effect = lambda nid: cardless
            remove_notes([1])
        show_info.assert_called_once()
        post_json.assert_not_called()

        mw_mock.col.get_note.side_effect = lambda nid: cardless if nid == 1 else valid
        with (
            patch("hooks.auth_manager.is_logged_in", return_value=True),
            patch("hooks.get_deck_hash_from_card", return_value=("dh", None)),
            patch("hooks.get_guids_from_noteids", return_value=["g2"]),
            patch("hooks.get_commit_info", return_value=(11, "reason", None)),
            patch("hooks.showInfo") as show_info,
            patch("hooks.delete_notes") as delete_notes,
            patch(
                "api_client.api_client.post_json",
                side_effect=requests.RequestException("server down"),
            ) as post_json,
        ):
            remove_notes([1, 2])
        assert post_json.call_args.args[1]["note_guids"] == ["g2"]
        show_info.assert_called_once()
        delete_notes.assert_not_called()

    def test_protect_fields_handler_keeps_unrelated_protect_custom_tag(self, mw_mock):
        note = _FakeNote(
            [
                "AnkiCollab_Protect",
                "AnkiCollab_Protect::Old",
                "AnkiCollab_Protect_Custom",
                "keep",
            ],
            fields=("Front", "Back"),
        )
        note.mid = 1
        mw_mock.col.get_note.return_value = note
        mw_mock.col.add_custom_undo_entry = MagicMock(return_value=7)
        mw_mock.col.update_notes = MagicMock()
        mw_mock.col.merge_undo_entries = MagicMock()
        browser = MagicMock()
        dialog = MagicMock()
        dialog.exec.return_value = hooks.QDialog.DialogCode.Accepted
        dialog.get_selected_fields.return_value = (["Front"], False)

        def _run_immediately(*, task, on_done, label):
            task()

        mw_mock.taskman.with_progress.side_effect = _run_immediately
        with patch("hooks.ProtectFieldsDialog", return_value=dialog):
            hooks.protect_fields_handler(browser, [1])

        assert "AnkiCollab_Protect_Custom" in note.tags
        assert "keep" in note.tags
        assert "AnkiCollab_Protect" not in note.tags
        assert "AnkiCollab_Protect::Old" not in note.tags
        assert "AnkiCollab_Protect::Front" in note.tags

    def test_hk_get_image_dimensions_parses_vp8_vp8l_vp8x_and_rejects_truncated(
        self, tmp_path
    ):
        vp8 = tmp_path / "lossy.webp"
        vp8.write_bytes(
            b"RIFF\x00\x00\x00\x00WEBPVP8 "
            + b"\x00" * 10
            + struct.pack("<HH", 640, 480)
        )
        assert hooks.hk_get_image_dimensions(str(vp8)) == (640, 480)

        vp8x = tmp_path / "ext.webp"
        vp8x.write_bytes(
            b"RIFF\x00\x00\x00\x00WEBPVP8X"
            + b"\x00" * 8
            + struct.pack("<I", 1023)[:3]
            + struct.pack("<I", 767)[:3]
        )
        assert hooks.hk_get_image_dimensions(str(vp8x)) == (1024, 768)

        vp8l = tmp_path / "lossless.webp"
        vp8l.write_bytes(
            b"RIFF\x00\x00\x00\x00WEBPVP8L"
            + b"\x00" * 5
            + bytes([0x2C, 0x01 | 0x80, 50, 0])
        )
        assert hooks.hk_get_image_dimensions(str(vp8l)) == (301, 203)

        trunc = tmp_path / "trunc.webp"
        trunc.write_bytes(b"RIFF\x00\x00\x00\x00WEBP")
        with pytest.raises(ValueError, match="Unsupported WebP file"):
            hooks.hk_get_image_dimensions(str(trunc))
