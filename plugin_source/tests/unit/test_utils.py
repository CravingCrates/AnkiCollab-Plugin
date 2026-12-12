"""Tests for utils.py — DeckManager, collection helpers, backup, logging."""

import pytest
from unittest.mock import MagicMock, patch, PropertyMock
from datetime import datetime

import config_manager
from utils import (
    DeckManager,
    CollectionUnavailableError,
    OperationAbortedError,
    BackupFailedError,
    ensure_collection,
    is_collection_available,
    check_collection_or_abort,
    get_hash_from_local_id,
    get_did_from_hash,
    get_local_deck_from_hash,
    get_deck_hash_from_did,
    get_deck_hash_from_card,
    get_deck_and_subdecks,
    create_backup,
    get_noteids_from_uuids,
    get_guids_from_noteids,
    get_personal_tags,
)

# ──────────────────────────────────────────────────────────────────────
# Exception classes
# ──────────────────────────────────────────────────────────────────────


class TestExceptions:
    def test_operation_aborted_stores_phase(self):
        err = OperationAbortedError("aborted", phase="importing")
        assert err.phase == "importing"
        assert "importing" in str(err)


# ──────────────────────────────────────────────────────────────────────
# ensure_collection / is_collection_available / check_collection_or_abort
# ──────────────────────────────────────────────────────────────────────


class TestCollectionAvailability:
    def test_ensure_collection_success(self, mw_mock):
        col = ensure_collection()
        assert col is mw_mock.col

    def test_ensure_collection_raises_when_no_col(self, mw_no_col):
        with pytest.raises(CollectionUnavailableError):
            ensure_collection()

    def test_is_collection_available_true(self, mw_mock):
        assert is_collection_available() is True

    def test_is_collection_available_false(self, mw_no_col):
        assert is_collection_available() is False

    def test_check_collection_or_abort_success(self, mw_mock):
        col = check_collection_or_abort(phase="test")
        assert col is mw_mock.col

    def test_check_collection_or_abort_raises(self, mw_no_col):
        with pytest.raises(OperationAbortedError, match="importing"):
            check_collection_or_abort(phase="importing")


# ──────────────────────────────────────────────────────────────────────
# DeckManager
# ──────────────────────────────────────────────────────────────────────


class TestDeckManager:
    @pytest.fixture
    def deck_config(self):
        return {
            "settings": {"push_counter": 0},
            "auth": {"token": "tok"},
            "hash_abc": {"deckId": 42, "timestamp": "2025-06-01 12:00:00"},
            "hash_xyz": {"deckId": 99, "timestamp": "2025-01-01 00:00:00"},
        }

    @pytest.fixture
    def mw_with_deck_config(self, mw_mock, deck_config):
        config_manager.write_config(deck_config)
        return mw_mock

    def test_filters_settings_and_auth(self, mw_with_deck_config):
        dm = DeckManager()
        hashes = [h for h, _ in dm]
        assert "settings" not in hashes
        assert "auth" not in hashes
        assert "hash_abc" in hashes
        assert "hash_xyz" in hashes

    def test_get_by_hash(self, mw_with_deck_config):
        dm = DeckManager()
        details = dm.get_by_hash("hash_abc")
        assert details is not None
        assert details["deckId"] == 42

    def test_get_by_hash_missing(self, mw_with_deck_config):
        dm = DeckManager()
        assert dm.get_by_hash("nonexistent") is None

    def test_context_manager_saves(self, mw_with_deck_config):
        with DeckManager() as dm:
            dm.get_by_hash("hash_abc")["deckId"] = 123
        # The write on exit is observed through the stored (on-disk) view.
        assert config_manager.get_stored_config()["hash_abc"]["deckId"] == 123

    def test_none_config_yields_empty(self, mw_mock):
        """An empty stored config should not crash DeckManager."""
        config_manager.write_config({})
        dm = DeckManager()
        assert list(dm) == []
        assert dm.get_by_hash("anything") is None

    def test_save_preserves_keys_it_does_not_own(self, tmp_path):
        config_manager.reset_for_tests(tmp_path / "user_files")
        config_manager.activate_for_tests("Medicine")
        config_manager.write_config(
            {"settings": {"push_counter": 1}, "deckA": {"deckId": 1}}
        )

        with DeckManager() as manager:
            manager._filtered_items["deckA"]["timestamp"] = "2026-01-01 00:00:00"
            manager._filtered_items["deckB"] = {"deckId": 2}

        stored = config_manager._read_json(
            config_manager.profile_dir("Medicine") / "config.json"
        )
        assert stored["settings"] == {"push_counter": 1}
        assert stored["deckA"]["timestamp"] == "2026-01-01 00:00:00"
        assert stored["deckB"] == {"deckId": 2}

    def test_save_does_not_materialise_shipped_defaults(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config_manager, "_shipped_defaults", lambda: {"shipped": 1})
        config_manager.reset_for_tests(tmp_path / "user_files")
        config_manager.activate_for_tests("Medicine")
        config_manager.write_config({"deckA": {"deckId": 1}})

        with DeckManager() as manager:
            manager._filtered_items["deckA"]["deckId"] = 42

        stored = config_manager._read_json(
            config_manager.profile_dir("Medicine") / "config.json"
        )
        assert "shipped" not in stored
        assert stored == {"deckA": {"deckId": 42}}

    def test_a_profile_switch_between_open_and_save_writes_nothing(self, tmp_path):
        config_manager.reset_for_tests(tmp_path / "user_files")
        config_manager.activate_for_tests("Medicine")
        config_manager.write_config({"deckA": {"deckId": 1}})

        manager = DeckManager()
        manager._filtered_items["deckA"]["deckId"] = 99
        config_manager.activate_for_tests("Languages")
        config_manager.write_config({"deckB": {"deckId": 2}})

        manager.save()

        languages = config_manager._read_json(
            config_manager.profile_dir("Languages") / "config.json"
        )
        assert languages == {"deckB": {"deckId": 2}}
        medicine = config_manager._read_json(
            config_manager.profile_dir("Medicine") / "config.json"
        )
        assert medicine == {"deckA": {"deckId": 1}}

    def test_save_without_a_profile_is_a_no_op_not_a_crash(self, tmp_path):
        config_manager.reset_for_tests(tmp_path / "user_files")
        manager = DeckManager()
        manager._filtered_items["deckA"] = {"deckId": 1}
        manager.save()  # must not raise


# ──────────────────────────────────────────────────────────────────────
# Lookup helpers
# ──────────────────────────────────────────────────────────────────────


class TestLookupHelpers:
    @pytest.fixture(autouse=True)
    def _setup_deck_config(self, mw_mock):
        config = {
            "settings": {},
            "hash_a": {"deckId": 10, "timestamp": "2025-06-01 12:00:00"},
            "hash_b": {"deckId": 20, "timestamp": "2025-01-15 08:30:00"},
        }
        config_manager.write_config(config)

    def test_get_hash_from_local_id(self, mw_mock):
        assert get_hash_from_local_id(10) == "hash_a"
        assert get_hash_from_local_id(20) == "hash_b"
        assert get_hash_from_local_id(999) is None

    def test_get_did_from_hash(self, mw_mock):
        assert get_did_from_hash("hash_a") == 10
        assert get_did_from_hash("hash_b") == 20
        assert get_did_from_hash("nope") is None
        config_manager.write_config({"empty_hash": {}, "settings": {}})
        assert get_did_from_hash("empty_hash") is None

    def test_get_local_deck_from_hash(self, mw_mock):
        mw_mock.col.decks.name.return_value = "My Deck"
        name = get_local_deck_from_hash("hash_a")
        assert name == "My Deck"

    def test_get_local_deck_from_hash_missing(self, mw_mock):
        result = get_local_deck_from_hash("missing")
        assert result == "None"


class TestGetDeckHashFromDid:
    @pytest.fixture(autouse=True)
    def _setup(self, mw_mock):
        config = {
            "settings": {},
            "hash_parent": {"deckId": 1, "timestamp": "2025-01-01 00:00:00"},
        }
        config_manager.write_config(config)
        mw_mock.col.decks.parents.return_value = []

    def test_direct_match(self, mw_mock):
        assert get_deck_hash_from_did(1) == "hash_parent"

    def test_no_match_no_parent(self, mw_mock):
        assert get_deck_hash_from_did(999) is None

    def test_falls_back_to_parent(self, mw_mock):
        config = {
            "settings": {},
            "hash_grandparent": {"deckId": 1, "timestamp": "2025-01-01 00:00:00"},
            "hash_parent": {"deckId": 2, "timestamp": "2025-01-01 00:00:00"},
        }
        config_manager.write_config(config)
        # Grandparent precedes immediate parent in Anki's parents() list;
        # nearest subscribed ancestor (2 -> hash_parent) must win.
        mw_mock.col.decks.parents.return_value = [
            {"id": 1, "name": "Grandparent"},
            {"id": 2, "name": "Grandparent::Parent"},
        ]
        assert get_deck_hash_from_did(999) == "hash_parent"


class TestGetDeckHashFromCard:
    @pytest.fixture(autouse=True)
    def _setup(self, mw_mock):
        config = {
            "settings": {},
            "hash_deck": {"deckId": 5, "timestamp": "2025-01-01 00:00:00"},
        }
        config_manager.write_config(config)
        mw_mock.col.decks.parents.return_value = []
        mw_mock.col.decks.get.return_value = {"dyn": False}

    def test_normal_card(self, mw_mock):
        card = MagicMock()
        card.odid = 0
        card.did = 5
        deck_hash, err = get_deck_hash_from_card(card)
        assert deck_hash == "hash_deck"
        assert err is None

    def test_filtered_deck_uses_odid(self, mw_mock):
        card = MagicMock()
        card.odid = 5
        card.did = 100
        mw_mock.col.decks.get.return_value = {"dyn": False}
        deck_hash, err = get_deck_hash_from_card(card)
        assert deck_hash == "hash_deck"

    def test_unknown_card_returns_error(self, mw_mock):
        card = MagicMock()
        card.odid = 0
        card.did = 9999
        deck_hash, err = get_deck_hash_from_card(card)
        assert deck_hash is None
        assert err is not None
        assert "Cannot find" in err

    def test_dynamic_deck_returns_filtered_error(self, mw_mock):
        """Card resolved to a dynamic/filtered deck (dyn=True) with no valid original."""
        card = MagicMock()
        card.odid = 0
        card.did = 5
        mw_mock.col.decks.get.return_value = {"dyn": True}
        deck_hash, err = get_deck_hash_from_card(card)
        assert deck_hash is None
        assert "filtered deck" in err


# ──────────────────────────────────────────────────────────────────────
# get_deck_and_subdecks
# ──────────────────────────────────────────────────────────────────────


class TestGetDeckAndSubdecks:
    def test_returns_empty_for_invalid_ids(self, mw_mock):
        assert get_deck_and_subdecks(None) == []
        assert get_deck_and_subdecks(-1) == []
        assert get_deck_and_subdecks(0) == []

    def test_returns_self_when_no_children(self, mw_mock):
        mw_mock.col.decks.children.return_value = []
        assert get_deck_and_subdecks(1) == [1]

    def test_does_not_duplicate_nested_subdecks(self, mw_mock):
        children_by_deck = {
            1: [("A::B", 2), ("A::B::C", 3), ("A::B::C::D", 4)],
            2: [("A::B::C", 3), ("A::B::C::D", 4)],
            3: [("A::B::C::D", 4)],
            4: [],
        }
        mw_mock.col.decks.children.side_effect = lambda did: children_by_deck[did]

        result = get_deck_and_subdecks(1)

        assert result == [1, 2, 3, 4]
        mw_mock.col.decks.children.assert_called_once_with(1)


# ──────────────────────────────────────────────────────────────────────
# create_backup
# ──────────────────────────────────────────────────────────────────────


class TestCreateBackup:
    def test_raises_value_error_bg_and_critical(self, mw_mock):
        with pytest.raises(ValueError, match="Cannot use background"):
            create_backup(background=True, critical=True)

    def test_returns_false_when_no_collection(self, mw_no_col):
        assert create_backup() is False

    def test_critical_raises_when_no_collection(self, mw_no_col):
        with pytest.raises(BackupFailedError):
            create_backup(critical=True)

    def test_sync_backup_success_and_missing_folder_and_failure(self, mw_mock):
        mw_mock.pm.backupFolder.return_value = "/tmp/backups"
        mw_mock.col.create_backup = MagicMock()
        assert create_backup() is True
        mw_mock.col.create_backup.assert_called_once_with(
            backup_folder="/tmp/backups",
            force=True,
            wait_for_completion=True,
        )

        mw_mock.col.create_backup.side_effect = RuntimeError("disk full")
        assert create_backup(critical=False) is False
        with pytest.raises(BackupFailedError):
            create_backup(critical=True)

        mw_mock.pm.backupFolder.return_value = None
        assert create_backup(critical=False) is False
        with pytest.raises(BackupFailedError):
            create_backup(critical=True)

    def test_background_backup_uses_query_op_and_checks_mw(self, mw_mock):
        with patch("utils.QueryOp") as mock_op:
            mock_op.return_value.run_in_background.return_value = None
            assert create_backup(background=True) is True
        mock_op.return_value.run_in_background.assert_called_once()

        with patch("utils.mw", None):
            assert create_backup(background=True) is False


# ──────────────────────────────────────────────────────────────────────
# Note ID / GUID lookups
# ──────────────────────────────────────────────────────────────────────


class TestNoteIdLookups:
    def test_get_noteids_empty_input(self, mw_mock):
        assert get_noteids_from_uuids(None, []) == []

    def test_get_noteids_no_collection(self, mw_no_col):
        assert get_noteids_from_uuids(None, ["guid1"]) == []

    def test_get_noteids_batch(self, mw_mock):
        mw_mock.col.db.list.return_value = [100, 101]
        result = get_noteids_from_uuids(None, ["g1", "g2"])
        assert result == [100, 101]

    def test_get_guids_empty_input(self, mw_mock):
        assert get_guids_from_noteids(None, []) == []

    def test_get_guids_no_collection(self, mw_no_col):
        assert get_guids_from_noteids(None, [1, 2]) == []

    def test_get_guids_batch(self, mw_mock):
        mw_mock.col.db.list.return_value = ["g1", "g2"]
        result = get_guids_from_noteids(None, [100, 101])
        assert result == ["g1", "g2"]

    def test_get_noteids_from_uuids_batches_over_1000_and_no_dup_on_batch2_fallback(
        self, mw_mock
    ):
        guids = [f"g{i}" for i in range(1001)]
        mw_mock.col.db.list.side_effect = [
            list(range(1000)),
            RuntimeError("batch 2 fail"),
        ]
        mw_mock.col.db.scalar.return_value = 9999
        result = get_noteids_from_uuids(MagicMock(), guids)
        assert len(mw_mock.col.db.list.call_args_list) == 2
        assert result == list(range(1000)) + [9999]

    def test_get_guids_from_noteids_batches_over_1000_and_no_dup_on_batch2_fallback(
        self, mw_mock
    ):
        nids = list(range(1001))
        mw_mock.col.db.list.side_effect = [
            [f"g{i}" for i in range(1000)],
            RuntimeError("batch 2 fail"),
        ]
        mw_mock.col.db.scalar.return_value = "g1000"
        result = get_guids_from_noteids(MagicMock(), nids)
        assert len(mw_mock.col.db.list.call_args_list) == 2
        assert result == [f"g{i}" for i in range(1000)] + ["g1000"]


# ──────────────────────────────────────────────────────────────────────
# Read-modify-write: must not materialise shipped defaults into the file
# ──────────────────────────────────────────────────────────────────────


class TestReadModifyWriteDoesNotMaterialiseDefaults:
    def test_get_personal_tags_keeps_defaults_out_of_the_file(
        self, tmp_path, monkeypatch
    ):
        import config_manager
        import utils

        config_manager.reset_for_tests(tmp_path / "user_files")
        config_manager.activate_for_tests("Medicine")
        config_manager.write_config({"abc123": {"deckId": 1}})
        monkeypatch.setattr(config_manager, "_shipped_defaults", lambda: {"shipped": 1})

        utils.get_personal_tags("abc123")

        stored = config_manager.get_stored_config()
        assert "shipped" not in stored
        assert stored["abc123"]["personal_tags"]


class TestGetPersonalTags:
    def test_default_protected_tags_when_deck_not_found(self, mw_mock):
        config_manager.write_config({"settings": {}})
        tags = get_personal_tags("nonexistent_hash")
        assert set(tags) == {
            "leech",
            "marked",
            "missing-media",
            "AnkiCollab_Protect",
            "AnkiCollab_Personal",
        }

    def test_custom_personal_tags(self, mw_mock):
        config_manager.write_config(
            {"my_hash": {"personal_tags": ["custom_tag_1", "custom_tag_2"]}}
        )
        tags = get_personal_tags("my_hash")
        assert set(tags) == {
            "custom_tag_1",
            "custom_tag_2",
            "AnkiCollab_Protect",
            "AnkiCollab_Personal",
        }

    def test_deck_without_personal_tags_key_gets_defaults(self, mw_mock):
        config_manager.write_config({"hash_abc": {"deckId": 1}})
        tags = get_personal_tags("hash_abc")
        assert "leech" in tags
        assert "marked" in tags
        assert config_manager.get_stored_config()["hash_abc"]["personal_tags"] == [
            "leech",
            "marked",
            "missing-media",
        ]

    def test_none_config(self, mw_mock):
        config_manager.write_config({})
        tags = get_personal_tags("any_hash")
        assert "leech" in tags
        assert "AnkiCollab_Protect" in tags
        assert "AnkiCollab_Personal" in tags
