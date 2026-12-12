"""Tests for import_manager.py — manifest fetching, payload coercion,
path safety, optional tags, note ID lookups.
"""

import os
import zipfile
import pytest
import config_manager
import consent
import import_manager
from pathlib import Path
from unittest.mock import MagicMock, patch
import base64
import gzip
import json

from utils import OperationAbortedError

from import_manager import (
    CacheBootstrapError,
    _fetch_manifest,
    _safe_destination,
    _coerce_subscription_payload,
    _extract_media_entries,
    update_optional_tag_config,
    get_optional_tags,
    check_optional_tag_changes,
    update_timestamp,
    update_deck_stats_enabled,
    delete_notes,
    wants_to_share_stats,
    CacheBootstrapError,
    CacheArchiveRefreshError,
    async_start_pull,
    _install_deck_op,
    _on_deck_installed,
)
from crowd_anki.representation.deck import Deck
from crowd_anki.representation.note_model import NotetypeSaveError

# ──────────────────────────────────────────────────────────────────────
# _fetch_manifest
# ──────────────────────────────────────────────────────────────────────


class TestFetchManifest:
    @patch("import_manager.requests.get")
    def test_success(self, mock_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"version": 1, "files": []}
        mock_resp.raise_for_status = MagicMock()
        mock_get.return_value = mock_resp

        result = _fetch_manifest("http://example.com/manifest.json")
        assert result == {"version": 1, "files": []}
        mock_get.assert_called_once_with(
            "http://example.com/manifest.json",
            timeout=import_manager.DEFAULT_REQUEST_TIMEOUT,
        )
        mock_resp.raise_for_status.assert_called_once_with()
        mock_resp.json.assert_called_once_with()

    @patch("import_manager.requests.get")
    def test_network_error(self, mock_get):
        import requests

        mock_get.side_effect = requests.RequestException("timeout")
        with pytest.raises(CacheBootstrapError, match="Unable to download"):
            _fetch_manifest("http://example.com/manifest.json")
        mock_get.assert_called_once_with(
            "http://example.com/manifest.json",
            timeout=import_manager.DEFAULT_REQUEST_TIMEOUT,
        )

    @patch("import_manager.requests.get")
    def test_invalid_json(self, mock_get):
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.side_effect = ValueError("bad json")
        mock_get.return_value = mock_resp

        with pytest.raises(CacheBootstrapError, match="not valid JSON"):
            _fetch_manifest("http://example.com/bad.json")
        mock_resp.raise_for_status.assert_called_once_with()
        mock_resp.json.assert_called_once_with()

    @pytest.mark.parametrize(
        "bad_url",
        ["file:///etc/passwd", "ftp://example.com/m.json", "https:///m.json", ""],
    )
    def test_rejects_disallowed_or_empty_urls(self, bad_url):
        with patch("import_manager.requests.get") as mock_get:
            with pytest.raises(CacheBootstrapError):
                _fetch_manifest(bad_url)
        mock_get.assert_not_called()

    @patch("import_manager.requests.get")
    def test_rejects_non_dict_json_manifest(self, mock_get):
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.headers = {}
        mock_resp.iter_content.return_value = [b'["list"]']
        mock_resp.json.return_value = ["list"]
        mock_get.return_value = mock_resp

        with pytest.raises(CacheBootstrapError):
            _fetch_manifest("https://example.com/list.json")

    @patch("import_manager.requests.get")
    def test_rejects_oversized_manifest(self, mock_get, monkeypatch):
        monkeypatch.setattr(import_manager, "MAX_MANIFEST_BYTES", 16)
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.headers = {"Content-Length": "32"}
        mock_resp.content = b"x" * 32
        mock_resp.json.return_value = {"ok": True}
        mock_get.return_value = mock_resp

        with pytest.raises(CacheBootstrapError, match="maximum allowed size"):
            _fetch_manifest("https://example.com/big.json")


# ──────────────────────────────────────────────────────────────────────
# _safe_destination
# ──────────────────────────────────────────────────────────────────────


class TestSafeDestination:
    def test_normal_path(self, tmp_path):
        result = _safe_destination(tmp_path, "image.png")
        assert result == (tmp_path / "image.png").resolve()

    def test_nested_path(self, tmp_path):
        result = _safe_destination(tmp_path, "subdir/image.png")
        assert str(result).startswith(str(tmp_path.resolve()))

    def test_traversal_raises(self, tmp_path):
        with pytest.raises(CacheBootstrapError, match="escapes target"):
            _safe_destination(tmp_path, "../../etc/passwd")

    def test_absolute_path_stays_within_root(self, tmp_path):
        """Relative path that resolves safely should succeed."""
        result = _safe_destination(tmp_path, "subdir/../image.png")
        assert result == (tmp_path / "image.png").resolve()

    def test_symlink_escape_in_parent_directory_raises(self, tmp_path):
        media_dir = tmp_path / "media"
        outside_dir = tmp_path / "outside"
        media_dir.mkdir()
        outside_dir.mkdir()
        link = media_dir / "subdir"
        try:
            link.symlink_to(outside_dir, target_is_directory=True)
        except OSError:
            # Windows without Developer Mode raises WinError 1314 on symlink creation.
            with patch.object(
                Path,
                "is_symlink",
                autospec=True,
                side_effect=lambda self: self.name == "subdir",
            ):
                with pytest.raises(CacheBootstrapError, match="[Ss]ymlink"):
                    _safe_destination(media_dir, "subdir/escape.png")
            return

        with pytest.raises(CacheBootstrapError, match="escapes target|[Ss]ymlink"):
            _safe_destination(media_dir, "subdir/escape.png")


# ──────────────────────────────────────────────────────────────────────
# _coerce_subscription_payload
# ──────────────────────────────────────────────────────────────────────


class TestCoerceSubscriptionPayload:
    def test_dict_with_deck_key(self):
        payload = {"deck": {"name": "Test"}, "meta": True}
        result = _coerce_subscription_payload(payload, "2025-01-01")
        assert result["deck"]["name"] == "Test"
        assert result["deck_last_modified"] == "2025-01-01"

    def test_list_extracts_first_dict(self):
        payload = ["not_a_dict", {"deck": {"name": "X"}}]
        result = _coerce_subscription_payload(payload, None)
        assert result["deck"]["name"] == "X"

    def test_missing_deck_key_raises(self):
        with pytest.raises(CacheBootstrapError, match="missing 'deck'"):
            _coerce_subscription_payload({"other": 1}, None)

    def test_non_dict_raises(self):
        with pytest.raises(CacheBootstrapError, match="not a valid object"):
            _coerce_subscription_payload("string_data", None)

    def test_list_with_no_dicts_raises(self):
        """List containing only non-dict items should fail."""
        with pytest.raises(CacheBootstrapError, match="not a valid object"):
            _coerce_subscription_payload(["a", 42, None], None)

    def test_no_timestamp_skips_field(self):
        result = _coerce_subscription_payload({"deck": {}}, None)
        assert "deck_last_modified" not in result


# ──────────────────────────────────────────────────────────────────────
# _extract_media_entries
# ──────────────────────────────────────────────────────────────────────


class TestExtractMediaEntries:
    def test_extracts_files(self, tmp_path, mw_mock):
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        mw_mock.col.media.dir.return_value = str(media_dir)

        # Create a zip with one media file
        zip_path = tmp_path / "test.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("image.png", b"\x89PNG" + b"\x00" * 100)

        with zipfile.ZipFile(zip_path, "r") as zf:
            count = _extract_media_entries(zf, {"path_prefix": ""})

        assert count == 1
        assert (media_dir / "image.png").exists()

    def test_skips_existing_files(self, tmp_path, mw_mock):
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        (media_dir / "existing.png").write_bytes(b"already here")
        mw_mock.col.media.dir.return_value = str(media_dir)

        zip_path = tmp_path / "test.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("existing.png", b"new content")

        with zipfile.ZipFile(zip_path, "r") as zf:
            count = _extract_media_entries(zf, {"path_prefix": ""})

        assert count == 0
        # Original content preserved
        assert (media_dir / "existing.png").read_bytes() == b"already here"

    def test_empty_media_info(self, mw_mock):
        zip_path = MagicMock()
        assert _extract_media_entries(zip_path, {}) == 0
        assert _extract_media_entries(zip_path, None) == 0

    def test_raises_when_no_collection(self, mw_no_col):
        zip_path = MagicMock()
        with pytest.raises(CacheBootstrapError, match="not available"):
            _extract_media_entries(zip_path, {"path_prefix": "media/"})

    def test_respects_path_prefix(self, tmp_path, mw_mock):
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        mw_mock.col.media.dir.return_value = str(media_dir)

        zip_path = tmp_path / "test.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("prefix/img.png", b"\x89PNG" + b"\x00" * 100)
            zf.writestr("other/skip.png", b"\x89PNG" + b"\x00" * 100)

        with zipfile.ZipFile(zip_path, "r") as zf:
            count = _extract_media_entries(zf, {"path_prefix": "prefix/"})

        assert count == 1
        assert (media_dir / "img.png").exists()
        assert not (media_dir / "skip.png").exists()


# ──────────────────────────────────────────────────────────────────────
# Optional tags
# ──────────────────────────────────────────────────────────────────────


class TestOptionalTags:
    @pytest.fixture(autouse=True)
    def _deck_config(self, mw_mock):
        config = {
            "settings": {},
            "hash_ot": {
                "deckId": 1,
                "timestamp": "2025-01-01 00:00:00",
                "optional_tags": {"tag_a": True, "tag_b": False},
            },
        }
        config_manager.write_config(config)

    def test_get_optional_tags(self, mw_mock):
        tags = get_optional_tags("hash_ot")
        assert tags == {"tag_a": True, "tag_b": False}

    def test_get_optional_tags_missing_hash(self, mw_mock):
        assert get_optional_tags("missing") == {}

    def test_check_optional_tag_changes_no_change(self, mw_mock):
        assert check_optional_tag_changes("hash_ot", ["tag_a", "tag_b"]) is False

    def test_check_optional_tag_changes_with_change(self, mw_mock):
        assert check_optional_tag_changes("hash_ot", ["tag_a", "tag_c"]) is True


# ──────────────────────────────────────────────────────────────────────
# wants_to_share_stats
# ──────────────────────────────────────────────────────────────────────


class TestWantsToShareStats:
    def test_unknown_deck_returns_false(self, mw_mock):
        config_manager.write_config({"settings": {}})
        enabled, ts = wants_to_share_stats("nonexistent")
        assert enabled is False
        assert ts == 0

    def test_legacy_share_stats_flag_no_longer_grants(self, mw_mock, monkeypatch):
        # Consent granted under the old "Remember my decision" wording is stale:
        # it pauses uploads until the user confirms the new text.
        config = {
            "settings": {},
            "hash_s": {
                "deckId": 1,
                "timestamp": "2025-01-01 00:00:00",
                "share_stats": True,
                "last_stats_timestamp": 12345,
            },
        }
        config_manager.write_config(config)
        monkeypatch.setattr(consent, "current_account", lambda: "account-1")
        enabled, ts = wants_to_share_stats("hash_s")
        assert enabled is False
        assert ts == 12345

    def test_current_consent_grants(self, mw_mock, monkeypatch):
        config = {
            "settings": {},
            "hash_s": {
                "deckId": 1,
                "timestamp": "2025-01-01 00:00:00",
                "last_stats_timestamp": 12345,
                "review_data_consent": {
                    "granted": True,
                    "wording_version": consent.CURRENT_WORDING_VERSION,
                    "decided_at": "2026-10-29T11:50:41+00:00",
                    "account": "account-1",
                },
            },
        }
        config_manager.write_config(config)
        monkeypatch.setattr(consent, "current_account", lambda: "account-1")
        enabled, ts = wants_to_share_stats("hash_s")
        assert enabled is True
        assert ts == 12345


class TestCollectionMutatingImportOperations:
    def test_install_deck_op_saves_metadata_then_bulk_notes(self, mw_mock):
        col = mw_mock.col
        deck = MagicMock(spec=Deck)
        deck.calculate_total_work.return_value = 12
        deck.create_unified_progress_tracker.return_value = "progress"
        deck.save_decks_and_notes_bulk.return_value = (12, {"success": True})
        config = MagicMock(home_deck="Home")

        with (
            patch(
                "import_manager.check_collection_or_abort", return_value=col
            ) as check,
            patch("import_manager.deck_initializer"),
        ):
            result = _install_deck_op(deck, config)

        assert result == (12, {"success": True})
        deck.save_metadata.assert_called_once_with(col, "Home")
        deck.calculate_total_work.assert_called_once_with()
        deck.create_unified_progress_tracker.assert_called_once_with(12)
        deck.save_decks_and_notes_bulk.assert_called_once_with(
            collection=col, progress_tracker="progress", import_config=config
        )
        assert check.call_count == 2
        assert [call.args[0] for call in check.call_args_list] == [
            "deck_installation_start",
            "after_metadata_save",
        ]

    def test_install_deck_op_aborts_before_bulk_save_when_collection_closes(
        self, mw_mock
    ):
        col = mw_mock.col
        deck = MagicMock(spec=Deck)
        config = MagicMock(home_deck="Home")
        closed = OperationAbortedError("collection closed", phase="after_metadata_save")

        with patch(
            "import_manager.check_collection_or_abort",
            side_effect=[col, closed],
        ):
            with pytest.raises(OperationAbortedError):
                _install_deck_op(deck, config)

        deck.save_metadata.assert_called_once_with(col, "Home")
        deck.save_decks_and_notes_bulk.assert_not_called()

    def test_install_deck_op_does_not_import_notes_when_notetype_save_fails(
        self, mw_mock
    ):
        col = mw_mock.col
        deck = MagicMock(spec=Deck)
        deck.save_metadata.side_effect = NotetypeSaveError("mapping lost")
        config = MagicMock(home_deck="Home")

        with patch("import_manager.check_collection_or_abort", return_value=col):
            with pytest.raises(NotetypeSaveError):
                _install_deck_op(deck, config)

        deck.save_decks_and_notes_bulk.assert_not_called()

    def test_on_deck_installed_registers_new_subscription_and_updates_timestamp(
        self, mw_mock
    ):
        deck = MagicMock()
        deck.anki_dict = {"name": "Imported"}
        subscription = {
            "deck_hash": "hash1",
            "stats_enabled": False,
            "deleted_notes": [],
            "deck_last_modified": "2026-09-24T12:34:56Z",
        }
        config = {
            "hash1": {"deckId": 0},
        }
        mw_mock.col.decks.id.return_value = 44

        manager = MagicMock()
        manager.__enter__.return_value = manager
        manager.__iter__.return_value = iter([])
        manager.get_by_hash.return_value = config["hash1"]

        with (
            patch("import_manager.is_collection_available", return_value=True),
            patch("import_manager.DeckManager", return_value=manager),
            patch("import_manager.update_timestamp") as update_timestamp,
            patch("import_manager.ask_for_rating"),
            patch("import_manager._handle_stats_sharing_after_import"),
        ):
            result = _on_deck_installed(
                (1, {"success": True}),
                deck,
                subscription,
                input_hash="hash1",
                update_timestamp_after=True,
            )

        assert result == "Imported"
        assert config["hash1"]["deckId"] == 44
        assert config["hash1"]["stats_enabled"] is False
        assert "timestamp" in config["hash1"]
        update_timestamp.assert_called_once_with("hash1")
        mw_mock.reset.assert_called_once()

    def _install_existing_entry(self, mw_mock, stored_entry):
        deck = MagicMock()
        deck.anki_dict = {"name": "Imported"}
        subscription = {
            "deck_hash": "hash1",
            "stats_enabled": True,
            "deleted_notes": [],
        }
        config = {"hash1": stored_entry}
        mw_mock.col.decks.id.return_value = 44

        manager = MagicMock()
        manager.__enter__.return_value = manager
        manager.__iter__.return_value = iter([])
        manager.get_by_hash.return_value = config["hash1"]

        with (
            patch("import_manager.is_collection_available", return_value=True),
            patch("import_manager.DeckManager", return_value=manager),
            patch("import_manager.ask_for_rating"),
            patch("import_manager._handle_stats_sharing_after_import"),
        ):
            _on_deck_installed(
                (1, {"success": True}), deck, subscription, input_hash="hash1"
            )

        return config["hash1"]

    def test_first_install_of_a_subscription_starts_stats_from_zero(self, mw_mock):
        # The user may have owned the deck before and already have review
        # history, so the first upload has to cover everything.
        entry = self._install_existing_entry(
            mw_mock, {"deckId": 0, "last_stats_timestamp": 1793283241}
        )

        assert entry["last_stats_timestamp"] == 0

    def test_updating_an_existing_subscription_keeps_the_watermark(self, mw_mock):
        entry = self._install_existing_entry(
            mw_mock, {"deckId": 44, "last_stats_timestamp": 1793283241}
        )

        assert entry["last_stats_timestamp"] == 1793283241

    def test_on_deck_installed_deletes_only_after_dialog_accepts(self, mw_mock):
        deck = MagicMock()
        deck.anki_dict = {"name": "Imported"}
        subscription = {
            "deck_hash": "hash1",
            "stats_enabled": False,
            "deleted_notes": ["note-uuid"],
        }
        dialog = MagicMock()
        dialog.exec.return_value = 1

        with (
            patch("import_manager.is_collection_available", return_value=True),
            patch("import_manager.get_noteids_from_uuids", return_value=[10, 20]),
            patch("import_manager.DeletedNotesDialog", return_value=dialog),
            patch("import_manager.delete_notes") as delete_notes,
            patch("import_manager.open_browser_with_nids") as open_browser,
            patch("import_manager._handle_stats_sharing_after_import"),
        ):
            result = _on_deck_installed((1, {}), deck, subscription)

        assert result == "Imported"
        delete_notes.assert_called_once_with([10, 20])
        open_browser.assert_not_called()
        dialog.exec.assert_called_once_with()

    def test_on_deck_installed_keeps_notes_and_opens_browser_when_rejected(
        self, mw_mock
    ):
        deck = MagicMock()
        deck.anki_dict = {"name": "Imported"}
        subscription = {
            "deck_hash": "hash1",
            "stats_enabled": False,
            "deleted_notes": ["note-uuid"],
        }
        dialog = MagicMock()
        dialog.exec.return_value = 0

        with (
            patch("import_manager.is_collection_available", return_value=True),
            patch("import_manager.get_noteids_from_uuids", return_value=[10, 20]),
            patch("import_manager.DeletedNotesDialog", return_value=dialog),
            patch("import_manager.delete_notes") as delete_notes,
            patch("import_manager.open_browser_with_nids") as open_browser,
            patch("import_manager._handle_stats_sharing_after_import"),
        ):
            _on_deck_installed((1, {}), deck, subscription)

        delete_notes.assert_not_called()
        open_browser.assert_called_once_with([10, 20])

    def test_delete_notes_removes_notes_resets_collection_and_notifies(self, mw_mock):
        mw_mock.col.reset = MagicMock()
        with patch("import_manager.QApplication.focusWidget", return_value=None):
            import_manager.delete_notes([10, 11])

        mw_mock.col.remove_notes.assert_called_once_with([10, 11])
        mw_mock.col.reset.assert_called_once()
        mw_mock.reset.assert_called_once()
        mw_mock.taskman.run_on_main.assert_called_once()

    def test_on_deck_installed_parses_deck_last_modified_into_timestamp(self, mw_mock):
        config_manager.write_config(
            {"hash1": {"deckId": 0, "timestamp": "2020-01-01 00:00:00"}}
        )
        deck = MagicMock()
        deck.anki_dict = {"name": "Imported"}
        subscription = {
            "deck_hash": "hash1",
            "stats_enabled": False,
            "deleted_notes": [],
            "deck_last_modified": "2026-09-24T12:34:56Z",
        }
        mw_mock.col.decks.id.return_value = 44

        with (
            patch("import_manager.is_collection_available", return_value=True),
            patch("import_manager.ask_for_rating"),
            patch("import_manager._handle_stats_sharing_after_import"),
        ):
            _on_deck_installed(
                (1, {"success": True}),
                deck,
                subscription,
                input_hash="hash1",
                update_timestamp_after=True,
            )

        assert config_manager.get_stored_config()["hash1"]["timestamp"] == (
            "2026-09-24 12:34:56"
        )

    def test_handle_stats_sharing_skips_when_consent_cannot_be_recorded(self, mw_mock):
        config_manager.write_config({"hash1": {"deckId": 5, "stats_enabled": True}})
        with (
            patch("import_manager.consent.can_record_consent", return_value=False),
            patch("import_manager.consent.needs_prompt") as needs_prompt,
            patch("import_manager.ReviewDataConsentDialog") as dialog_cls,
        ):
            import_manager._handle_stats_sharing_after_import("hash1", "Deck")

        needs_prompt.assert_not_called()
        dialog_cls.assert_not_called()

    def test_handle_stats_sharing_prompts_and_records_when_needed(self, mw_mock):
        config_manager.write_config({"hash1": {"deckId": 5, "stats_enabled": True}})
        dialog = MagicMock()
        with (
            patch("import_manager.consent.can_record_consent", return_value=True),
            patch("import_manager.consent.needs_prompt", return_value=True),
            patch(
                "import_manager.ReviewDataConsentDialog", return_value=dialog
            ) as dialog_cls,
        ):
            import_manager._handle_stats_sharing_after_import("hash1", "Deck")

        dialog_cls.assert_called_once_with("Deck", "hash1", parent=import_manager.mw)
        dialog.exec.assert_called_once_with()

    def test_show_changelog_popup_empty_changelog_calls_install_directly(self, mw_mock):
        sub = {"deck_hash": "h1", "changelog": "", "stats_enabled": False}
        with (
            patch("import_manager.install_update") as install_mock,
            patch("import_manager.ChangelogDialog") as dialog_cls,
        ):
            import_manager.show_changelog_popup(sub)

        dialog_cls.assert_not_called()
        install_mock.assert_called_once_with(sub, update_timestamp_after=True)

    def test_show_changelog_popup_accept_reject_and_other_branches(self, mw_mock):
        sub = {"deck_hash": "h1", "changelog": "Fixed typo", "stats_enabled": False}
        dialog = MagicMock()
        dialog.exec.return_value = 1
        with (
            patch("import_manager.ChangelogDialog", return_value=dialog),
            patch("import_manager.install_update") as install_mock,
            patch("import_manager.postpone_update") as postpone_mock,
            patch("import_manager.abort_update") as abort_mock,
        ):
            import_manager.show_changelog_popup(sub)
        install_mock.assert_called_once_with(sub, update_timestamp_after=True)
        postpone_mock.assert_not_called()
        abort_mock.assert_not_called()

        dialog.exec.return_value = 0
        with (
            patch("import_manager.ChangelogDialog", return_value=dialog),
            patch("import_manager.install_update") as install_mock,
            patch("import_manager.postpone_update") as postpone_mock,
            patch("import_manager.abort_update") as abort_mock,
        ):
            import_manager.show_changelog_popup(sub)
        install_mock.assert_not_called()
        postpone_mock.assert_called_once_with()
        abort_mock.assert_not_called()

        dialog.exec.return_value = 2
        with (
            patch("import_manager.ChangelogDialog", return_value=dialog),
            patch("import_manager.install_update") as install_mock,
            patch("import_manager.postpone_update") as postpone_mock,
            patch("import_manager.abort_update") as abort_mock,
        ):
            import_manager.show_changelog_popup(sub)
        install_mock.assert_not_called()
        postpone_mock.assert_not_called()
        abort_mock.assert_called_once_with("h1")

    def test_prep_config_populates_personal_and_home_settings(self, mw_mock):
        config_manager.write_config(
            {
                "settings": {
                    "suspend_new_cards": True,
                    "auto_move_cards": True,
                    "keep_empty_subdecks": False,
                },
                "h1": {
                    "deckId": 5,
                    "personal_tags": ["my_tag"],
                    "optional_tags": {"opt": True},
                    "new_notes_home_deck": 0,
                },
            }
        )
        mw_mock.col.decks.name_if_exists.return_value = "MyHomeDeck"
        cfg = import_manager.prep_config(
            protected_fields=[{"name": "Basic", "fields": [{"name": "Extra"}]}],
            optional_tags={"opt": True},
            has_optional_tags=True,
            deck_hash="h1",
        )
        assert cfg.home_deck == "MyHomeDeck"
        assert cfg.new_notes_home_deck == "MyHomeDeck"
        assert "AnkiCollab_Protect" in cfg.personal_tags
        assert "AnkiCollab_Personal" in cfg.personal_tags
        assert "my_tag" in cfg.personal_tags
        assert cfg.has_optional_tags is True
        assert cfg.suspend_new_cards is True
        assert cfg.is_personal_field("Basic", "Extra") is True


# ──────────────────────────────────────────────────────────────────────
# _extract_media_entries — new hardening (symlinks, macOS junk, dirs)
# ──────────────────────────────────────────────────────────────────────


class TestExtractMediaEntriesHardening:
    def test_rejects_symlink_entries(self, tmp_path, mw_mock):
        """Archives must not be able to plant symlinks in the media folder."""
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        mw_mock.col.media.dir.return_value = str(media_dir)

        zip_path = tmp_path / "test.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zi = zipfile.ZipInfo("evil_link")
            zi.create_system = 3  # Unix
            zi.external_attr = 0o120777 << 16  # S_IFLNK | 0777
            zf.writestr(zi, "/etc/passwd")

        with zipfile.ZipFile(zip_path, "r") as zf:
            with pytest.raises(CacheBootstrapError, match="Symlink"):
                _extract_media_entries(zf, {"path_prefix": ""})

    def test_skips_macosx_entries_when_no_prefix(self, tmp_path, mw_mock):
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        mw_mock.col.media.dir.return_value = str(media_dir)

        zip_path = tmp_path / "test.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("__MACOSX/._foo", b"macosx metadata")
            zf.writestr("foo.png", b"\x89PNG" + b"\x00" * 100)

        with zipfile.ZipFile(zip_path, "r") as zf:
            count = _extract_media_entries(zf, {"path_prefix": ""})

        assert count == 1
        assert (media_dir / "foo.png").exists()
        assert not (media_dir / "._foo").exists()

    def test_skips_directory_entries(self, tmp_path, mw_mock):
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        mw_mock.col.media.dir.return_value = str(media_dir)

        zip_path = tmp_path / "test.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr(zipfile.ZipInfo("subdir/"), "")
            zf.writestr("subdir/img.png", b"\x89PNG" + b"\x00" * 100)

        with zipfile.ZipFile(zip_path, "r") as zf:
            count = _extract_media_entries(zf, {"path_prefix": ""})

        assert count == 1
        assert (media_dir / "subdir" / "img.png").exists()

    def test_rejects_oversized_media_entry(self, tmp_path, mw_mock, monkeypatch):
        monkeypatch.setattr(import_manager, "MAX_MEDIA_ENTRY_BYTES", 32)
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        mw_mock.col.media.dir.return_value = str(media_dir)

        zip_path = tmp_path / "big_entry.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("huge.png", b"A" * 64)

        with zipfile.ZipFile(zip_path, "r") as zf:
            with pytest.raises(CacheBootstrapError):
                _extract_media_entries(zf, {"path_prefix": ""})
        assert not (media_dir / "huge.png").exists()

    def test_rejects_oversized_total_extracted_media(
        self, tmp_path, mw_mock, monkeypatch
    ):
        monkeypatch.setattr(import_manager, "MAX_EXTRACTED_MEDIA_BYTES", 50)
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        mw_mock.col.media.dir.return_value = str(media_dir)

        zip_path = tmp_path / "big_total.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("a.png", b"A" * 30)
            zf.writestr("b.png", b"B" * 30)

        with zipfile.ZipFile(zip_path, "r") as zf:
            with pytest.raises(CacheBootstrapError):
                _extract_media_entries(zf, {"path_prefix": ""})
        assert not (media_dir / "b.png").exists()

    def test_rejects_too_many_archive_entries(self, tmp_path, mw_mock, monkeypatch):
        monkeypatch.setattr(import_manager, "MAX_ARCHIVE_ENTRY_COUNT", 2)
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        mw_mock.col.media.dir.return_value = str(media_dir)

        zip_path = tmp_path / "many.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("a.png", b"1")
            zf.writestr("b.png", b"2")
            zf.writestr("c.png", b"3")

        with zipfile.ZipFile(zip_path, "r") as zf:
            with pytest.raises(CacheBootstrapError):
                _extract_media_entries(zf, {"path_prefix": ""})

    def test_removes_partial_destination_on_midstream_read_error(
        self, tmp_path, mw_mock
    ):
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        mw_mock.col.media.dir.return_value = str(media_dir)

        class _FailingStream:
            def __init__(self):
                self._calls = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, _n=-1):
                self._calls += 1
                if self._calls == 1:
                    return b"partial-bytes"
                raise RuntimeError("corrupt stream")

        info = zipfile.ZipInfo("broken.png")
        info.file_size = 20
        zf = MagicMock()
        zf.infolist.return_value = [info]
        zf.open.return_value = _FailingStream()

        with pytest.raises(RuntimeError, match="corrupt stream"):
            _extract_media_entries(zf, {"path_prefix": ""})
        assert not (media_dir / "broken.png").exists()

    def test_safe_gzip_decompress_rejects_bomb(self):
        payload = gzip.compress(b"x" * 128)
        with pytest.raises(CacheBootstrapError, match="exceeded size limit"):
            import_manager._safe_gzip_decompress(payload, max_bytes=32)

    def test_safe_gzip_decompress_roundtrips_small_payload(self):
        data = b'{"deck": "ok"}'
        assert import_manager._safe_gzip_decompress(gzip.compress(data)) == data


class TestHomeDecks:
    def test_get_home_deck_returns_deck_name(self, mw_mock):
        mw_mock.col.decks.name_if_exists.return_value = "MyHome"
        with patch("import_manager.DeckManager") as m_dm:
            m_dm.return_value.get_by_hash.return_value = {"deckId": 5}
            assert import_manager.get_home_deck("hash1") == "MyHome"

    def test_get_home_deck_unregistered(self, mw_mock):
        with patch("import_manager.DeckManager") as m_dm:
            m_dm.return_value.get_by_hash.return_value = {"deckId": 0}
            assert import_manager.get_home_deck("hash1") is None

    def test_get_new_notes_home_deck_uses_new_notes_deck(self, mw_mock):
        mw_mock.col.decks.name_if_exists.side_effect = lambda did: (
            "NewNotes" if did == 9 else "Home"
        )
        with patch("import_manager.DeckManager") as m_dm:
            m_dm.return_value.get_by_hash.return_value = {
                "deckId": 5,
                "new_notes_home_deck": 9,
            }
            assert import_manager.get_new_notes_home_deck("hash1") == "NewNotes"

    def test_get_new_notes_home_deck_falls_back_to_home(self, mw_mock):
        mw_mock.col.decks.name_if_exists.side_effect = lambda did: (
            "Home" if did == 5 else None
        )
        with patch("import_manager.DeckManager") as m_dm:
            m_dm.return_value.get_by_hash.return_value = {
                "deckId": 5,
                "new_notes_home_deck": 0,
            }
            assert import_manager.get_new_notes_home_deck("hash1") == "Home"
