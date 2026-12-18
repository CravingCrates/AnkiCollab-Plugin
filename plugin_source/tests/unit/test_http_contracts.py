"""
HTTP contract tests: verify the *real production functions* send requests
that match what the Rust backend (Axum) expects.

Previously these tests hand-built the expected payload dict and fired it
through ``api_client`` directly — meaning a production function that stopped
building the correct payload (e.g. ``subscribe_to_deck()``) would never be
caught.  Now each test calls the actual production function that builds the
payload, mocks the HTTP transport with ``requests-mock``, and inspects the
outgoing request (method, URL, headers, body).

These are NOT end-to-end tests — all HTTP traffic is intercepted.
"""

import base64
import gzip
import json
from unittest.mock import MagicMock, patch

import pytest
import requests_mock as rmock

import config_manager
import consent
from auth_manager import auth_manager
from api_client import _ApiClient
from dialogs import AddChangelogDialog
from export_manager import (
    _create_deck_op,
    _submit_deck_op,
    get_server_missing_media,
)
from gear_menu_setup import on_deck_browser_will_show_options_menu
from hooks import create_note_links_handler, remove_notes
from identifier import (
    get_user_hash,
    subscribe_to_deck,
    unsubscribe_from_deck,
)
from stats import ReviewHistory
from crowd_anki.representation.deck import Deck

# ── Backend struct field contracts ────────────────────────────────────
# Mirrors plugin-backend/src/structs.rs — kept in sync manually.
# If the backend adds/removes a required field, the corresponding test
# below must be updated.

SUBSCRIPTION_FIELDS = {"deck_hash"}  # SubscriptionRequest
SUBMIT_CHANGELOG_FIELDS = {"deck_hash", "changelog"}  # SubmitChangelog
CREATE_DECK_LINK_FIELDS = {"subscriber_deck_hash", "base_deck_hash"}
CREATE_NOTE_LINK_FIELDS = {"subscriber_deck_hash", "base_deck_hash", "note_guids"}
NOTE_REMOVAL_FIELDS = {"remote_deck", "note_guids", "commit_text", "force_overwrite"}
STATS_INFO_FIELDS = {
    "deck_hash",
    "review_history",
    "consent_version",
}  # StatsInfo (gzip)
SUBMIT_CARD_FIELDS = {  # SubmitCardReq (gzip)
    "remote_deck",
    "deck_path",
    "new_name",
    "deck",
    "rationale",
    "commit_text",
    "force_overwrite",
}
CREATE_DECK_FIELDS = {"deck"}  # CreateDeckReq (gzip)


# ── Helpers ───────────────────────────────────────────────────────────

TOKEN = "test_token_abc123"


@pytest.fixture(autouse=True)
def auth_token():
    """Make the real AuthManager return a valid token for every test here."""
    with patch.object(auth_manager, "get_token", return_value=TOKEN):
        yield TOKEN


def _decode_gzip_body(raw_body: str) -> dict:
    """Reverse the base64 → gunzip → JSON pipeline used by post_gzip."""
    return json.loads(gzip.decompress(base64.b64decode(raw_body)))


def _make_deck_repr() -> Deck:
    deck = Deck(lambda *a, **kw: None, {"name": "My Deck", "id": 1})
    # Deck.serialization_dict() reads metadata.models / metadata.deck_configs
    deck.metadata = MagicMock()
    deck.metadata.models = {}
    deck.metadata.deck_configs = {}
    return deck


class _RunOpQueryOp:
    """Fake QueryOp that executes ``op`` synchronously (no Qt, no threading).

    Used to drive production functions that submit their payload through a
    ``QueryOp`` — we still exercise the real payload-building closure ``op``.
    """

    def __init__(self, parent, op, success=None):
        self._op = op

    def with_progress(self, *a, **k):
        return self

    def run_in_background(self):
        self._op(None)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Contract tests — JSON endpoints (real payload builders)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━


class TestAddSubscription:
    """POST /AddSubscription — AuthenticatedUser + Json<SubscriptionRequest>
    Payload built by identifier.subscribe_to_deck()."""

    def test_payload_and_headers_match_backend_struct(self, auth_token):
        with rmock.Mocker() as m:
            m.post(rmock.ANY, json="ok", status_code=200)
            assert subscribe_to_deck("abc123") is True
            assert m.last_request.url.endswith("/AddSubscription")
            assert m.last_request.method == "POST"
            assert m.last_request.headers["Authorization"] == f"Bearer {TOKEN}"
            sent = m.last_request.json()
            assert set(sent.keys()) == SUBSCRIPTION_FIELDS
            assert sent["deck_hash"] == "abc123"


class TestRemoveSubscription:
    """POST /RemoveSubscription — payload built by unsubscribe_from_deck()."""

    def test_payload_matches_backend_struct(self, auth_token):
        with rmock.Mocker() as m:
            m.post(rmock.ANY, json="ok", status_code=200)
            assert unsubscribe_from_deck("xyz") is True
            assert m.last_request.url.endswith("/RemoveSubscription")
            assert set(m.last_request.json().keys()) == SUBSCRIPTION_FIELDS


class TestSubmitChangelog:
    """POST /submitChangelog — payload built by AddChangelogDialog.publish()."""

    def _publish(self, changelog):
        dialog = AddChangelogDialog(deck_hash="h", parent=None)
        dialog.changelog_input.toPlainText.return_value = changelog
        dialog.publish()
        return dialog

    def test_payload_matches_backend_struct(self, auth_token):
        with rmock.Mocker() as m:
            m.post(rmock.ANY, json="ok", status_code=200)
            self._publish("Fixed typo")
            assert m.last_request.url.endswith("/submitChangelog")
            sent = m.last_request.json()
            assert set(sent.keys()) == SUBMIT_CHANGELOG_FIELDS
            assert sent["deck_hash"] == "h"
            assert sent["changelog"] == "Fixed typo"


class TestCreateDeckLink:
    """POST /CreateDeckLink — payload built by the closure in
    gear_menu_setup.on_deck_browser_will_show_options_menu -> create_deck_link."""

    def _capture_create_deck_link(self):
        callbacks = []
        with (
            patch("gear_menu_setup.qconnect", lambda signal, fn: callbacks.append(fn)),
            patch("gear_menu_setup.auth_manager.is_logged_in", return_value=True),
        ):
            on_deck_browser_will_show_options_menu(MagicMock(), 1)
        # Wiring order in the menu setup: export, download, reset, upload, create_link
        assert callbacks, "no menu callbacks captured"
        return callbacks[-1]

    def _run(self, auth_token):
        create_deck_link = self._capture_create_deck_link()
        with (
            patch("gear_menu_setup.get_deck_hash_from_did", return_value="sub_hash"),
            patch(
                "gear_menu_setup.QInputDialog.getText", return_value=("base_hash", True)
            ),
            patch("gear_menu_setup.QueryOp", _RunOpQueryOp),
        ):
            create_deck_link()

    def test_payload_matches_backend_struct(self, auth_token):
        with rmock.Mocker() as m:
            m.post(rmock.ANY, text="Success", status_code=200)
            self._run(auth_token)
            assert m.last_request.url.endswith("/CreateDeckLink")
            sent = m.last_request.json()
            assert set(sent.keys()) == CREATE_DECK_LINK_FIELDS
            assert sent["subscriber_deck_hash"] == "sub_hash"
            assert sent["base_deck_hash"] == "base_hash"


class TestCreateNewNoteLink:
    """POST /CreateNewNoteLink — payload built by
    hooks.create_note_links_handler()."""

    def _link(self, mw_mock, nids, guids):
        mw_mock.col.get_note.side_effect = lambda nid: MagicMock(
            cards=MagicMock(return_value=[])
        )
        with (
            patch("hooks.auth_manager.is_logged_in", return_value=True),
            patch("hooks.get_guids_from_noteids", return_value=guids),
            patch("hooks.QueryOp", _RunOpQueryOp),
        ):
            create_note_links_handler(
                MagicMock(), nids, subscriber_hash="sub_hash", base_hash="base_hash"
            )

    def test_payload_matches_backend_struct(self, mw_mock, auth_token):
        with rmock.Mocker() as m:
            m.post(rmock.ANY, json="ok", status_code=200)
            self._link(mw_mock, [101, 102], ["g1", "g2"])
            assert m.last_request.url.endswith("/CreateNewNoteLink")
            sent = m.last_request.json()
            assert set(sent.keys()) == CREATE_NOTE_LINK_FIELDS
            assert sent["subscriber_deck_hash"] == "sub_hash"
            assert sent["base_deck_hash"] == "base_hash"
            assert sent["note_guids"] == ["g1", "g2"]


class TestRequestRemoval:
    """POST /requestRemoval — payload built by hooks.remove_notes()."""

    @pytest.fixture
    def ready(self, mw_mock):
        mw_mock.col.get_note.side_effect = lambda nid: MagicMock(
            cards=MagicMock(return_value=[MagicMock()])
        )
        with (
            patch("hooks.auth_manager.is_logged_in", return_value=True),
            patch("hooks.get_deck_hash_from_card", return_value=("target_hash", None)),
            patch("hooks.get_guids_from_noteids", return_value=["g1"]),
            patch("hooks.get_commit_info", return_value=(11, "removing", False)),
            patch("hooks.askUser", return_value=False),
        ):
            yield

    def test_payload_matches_backend_struct(self, mw_mock, auth_token, ready):
        with rmock.Mocker() as m:
            m.post(rmock.ANY, json="ok", status_code=200)
            remove_notes([101])
            assert m.last_request.url.endswith("/requestRemoval")
            sent = m.last_request.json()
            assert set(sent.keys()) == NOTE_REMOVAL_FIELDS
            assert sent["remote_deck"] == "target_hash"
            assert sent["note_guids"] == ["g1"]
            assert sent["force_overwrite"] is False


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Contract tests — gzip endpoints (real payload builders)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━


class TestUploadDeckStats:
    """POST /UploadDeckStats — payload built by stats.upload_review_history()."""

    def _upload(self, mw_mock):
        config = {
            "settings": {},
            "hash_up": {"deckId": 1, "timestamp": "2025-01-01 00:00:00"},
        }
        config_manager.write_config(config)
        mw_mock.col.decks.children.return_value = []
        mw_mock.col.db.execute.return_value = [(100, 5, 1, "guid", 1, 0)]
        mw_mock.col.decks.name.return_value = "Deck"
        mw_mock.col.db.first.return_value = (0, 10, 0, 10)  # 100% retention
        with patch("stats.consent.has_granted_consent", return_value=True):
            ReviewHistory("hash_up").upload_review_history(0)

    def test_decompressed_payload_matches_backend_struct(self, mw_mock, auth_token):
        with rmock.Mocker() as m:
            m.post(rmock.ANY, text="ok")
            self._upload(mw_mock)
            assert m.last_request.url.endswith("/UploadDeckStats")
            assert m.last_request.headers["Content-Type"] == "text/plain"
            body = _decode_gzip_body(m.last_request.text)
            assert set(body.keys()) == STATS_INFO_FIELDS
            assert body["deck_hash"] == "hash_up"
            assert body["consent_version"] == consent.CURRENT_WORDING_VERSION

    def test_nothing_is_sent_without_consent(self, mw_mock, auth_token):
        config = {
            "settings": {},
            "hash_up": {"deckId": 1, "timestamp": "2025-01-01 00:00:00"},
        }
        config_manager.write_config(config)
        mw_mock.col.decks.children.return_value = []
        mw_mock.col.db.execute.return_value = [(100, 5, 1, "guid", 1, 0)]
        mw_mock.col.decks.name.return_value = "Deck"
        mw_mock.col.db.first.return_value = (0, 10, 0, 10)

        with rmock.Mocker() as m:
            m.post(rmock.ANY, text="ok")
            ReviewHistory("hash_up").upload_review_history(0)
            assert m.last_request is None


class TestDeleteDeckStats:
    """POST /DeleteDeckStats — the withdrawal path consent.request_erasure()."""

    @pytest.mark.parametrize(
        ("status_code", "payload", "expected"),
        [
            (202, {"status": "scheduled"}, True),
            (200, {"status": "nothing_to_delete"}, True),
            (500, None, False),
            (404, None, False),
        ],
    )
    def test_request_shape_and_statuses(
        self, mw_mock, auth_token, status_code, payload, expected
    ):
        with rmock.Mocker() as m:
            kwargs = {"json": payload} if payload is not None else {}
            m.post(rmock.ANY, status_code=status_code, **kwargs)
            assert consent.request_erasure("hash_up") is expected
            assert m.last_request.url.endswith("/DeleteDeckStats")
            assert m.last_request.json() == {"deck_hash": "hash_up"}
            assert m.last_request.headers["Authorization"].startswith("Bearer ")


class TestSubmitCard:
    """POST /submitCard — payload built by export_manager._submit_deck_op()."""

    def _submit(self, mw_mock):
        mw_mock.col.decks.name.return_value = "Parent::Child"
        with (
            patch("export_manager.get_deck_hash_from_did", return_value="hash"),
            patch("export_manager.get_local_deck_from_hash", return_value="Child"),
            patch("export_manager.get_maintainer_data", return_value=("token", False)),
            patch("export_manager.get_personal_tags", return_value=[]),
        ):
            _submit_deck_op(
                deck=_make_deck_repr(),
                did=1,
                rationale=11,
                commit_text="update",
                media_files_info=[],
                media_file_paths={},
            )

    def test_decompressed_payload_matches_backend_struct(self, mw_mock, auth_token):
        with rmock.Mocker() as m:
            m.post(rmock.ANY, text="ok")
            self._submit(mw_mock)
            assert m.last_request.url.endswith("/submitCard")
            body = _decode_gzip_body(m.last_request.text)
            assert set(body.keys()) == SUBMIT_CARD_FIELDS
            assert body["remote_deck"] == "hash"
            assert body["deck_path"] == "Parent::Child"
            assert body["new_name"] == "Child"
            assert body["rationale"] == 11
            assert body["commit_text"] == "update"
            assert body["force_overwrite"] is False
            # deck is a serialized JSON string
            assert json.loads(body["deck"])["name"] == "My Deck"


class TestCreateDeck:
    """POST /createDeck — payload built by export_manager._create_deck_op()."""

    def _create(self):
        with patch("export_manager.get_personal_tags", return_value=[]):
            _create_deck_op(_make_deck_repr())

    def test_decompressed_payload_matches_backend_struct(self, mw_mock, auth_token):
        with rmock.Mocker() as m:
            m.post(rmock.ANY, json={"id": "deck_id"})
            self._create()
            assert m.last_request.url.endswith("/createDeck")
            body = _decode_gzip_body(m.last_request.text)
            assert set(body.keys()) == CREATE_DECK_FIELDS
            assert json.loads(body["deck"])["name"] == "My Deck"


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Contract tests — empty-body / GET / auth endpoints (real builders)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━


class TestCheckUserToken:
    """POST /CheckUserToken — Option<AuthenticatedUser> (no body needed).
    Called by export_manager.get_maintainer_data()."""

    def test_sends_bearer_no_body(self, auth_token):
        from export_manager import get_maintainer_data

        with rmock.Mocker() as m:
            m.post(rmock.ANY, text="true", status_code=200)
            token, _auto = get_maintainer_data("hash")
            assert m.last_request.url.endswith("/CheckUserToken")
            assert m.last_request.headers["Authorization"] == f"Bearer {TOKEN}"
            assert m.last_request.body is None or m.last_request.body == b""
            assert token == TOKEN


class TestGetUserHashFromToken:
    """POST /GetUserHashFromToken — payload built by identifier.get_user_hash()."""

    def test_sends_bearer_no_body(self, auth_token):
        with rmock.Mocker() as m:
            m.post(rmock.ANY, json="abc123hash", status_code=200)
            assert get_user_hash() == "abc123hash"
            assert m.last_request.url.endswith("/GetUserHashFromToken")
            assert m.last_request.headers["Authorization"] == f"Bearer {TOKEN}"


class TestGetMissingMedia:
    """GET /media/missing/{deck_hash} — built by get_server_missing_media()."""

    def test_sends_bearer_auth(self, auth_token):
        with rmock.Mocker() as m:
            m.get(rmock.ANY, json=["a.png"], status_code=200)
            deck_hash, missing = get_server_missing_media("abc123")
            assert deck_hash == "abc123"
            assert missing == ["a.png"]
            assert m.last_request.headers["Authorization"] == f"Bearer {TOKEN}"

    def test_deck_hash_in_url_path(self, auth_token):
        with rmock.Mocker() as m:
            m.get(rmock.ANY, json=[], status_code=200)
            get_server_missing_media("my_deck_hash_42")
            assert "/media/missing/my_deck_hash_42" in m.last_request.url


class TestRemoveToken:
    """POST /removeToken — built by auth_manager.logout()."""

    def test_uses_post_and_bearer_without_token_in_url(self):
        with rmock.Mocker() as m:
            m.post(rmock.ANY, text="ok")
            auth_manager.auth_data = {"token": TOKEN}
            try:
                auth_manager.logout()
            finally:
                auth_manager.auth_data = {}
            assert m.last_request.method == "POST"
            assert m.last_request.url.endswith("/removeToken")
            assert TOKEN not in m.last_request.path
            assert m.last_request.headers["Authorization"] == f"Bearer {TOKEN}"
