"""Tests for notifications_center.py — polling, badge text, mark-read,
dialog payload rendering, and URL-scheme navigation interception.
"""

import pytest
from unittest.mock import MagicMock, patch

from notifications_center import (
    NotificationCenterManager,
    NotificationCenterDialog,
    _UnreadFetchThread,
    _CenterFetchThread,
    _NotificationPage,
)

# ──────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────


def _make_unread_payload(count=3, groups=None):
    """Build a minimal unread payload dict."""
    if groups is None:
        groups = [
            {
                "deck": "TestDeck",
                "notifications": [
                    {"id": i, "commit_id": 100 + i, "event_type": "field_updated"}
                    for i in range(1, count + 1)
                ],
            }
        ]
    return {"ok": True, "unread_count": count, "groups": groups}


def _make_history_payload(items=None):
    """Build a minimal history payload dict."""
    if items is None:
        items = []
    return {"total": len(items), "offset": 0, "limit": 200, "items": items}


# ──────────────────────────────────────────────────────────────────────
# schedule_refresh — guards and thread spawning
# ──────────────────────────────────────────────────────────────────────


class TestScheduleRefresh:
    @pytest.fixture
    def manager(self):
        mgr = NotificationCenterManager()
        mgr._action = MagicMock()
        return mgr

    @patch("notifications_center.auth_manager")
    def test_skips_when_not_logged_in(self, mock_auth, manager):
        mock_auth.is_logged_in.return_value = False
        manager.schedule_refresh()
        assert manager._fetch_thread is None
        manager._action.setText.assert_called_with("Notifications")

    @patch("notifications_center._UnreadFetchThread")
    @patch("notifications_center.auth_manager")
    def test_spawns_thread_when_logged_in(self, mock_auth, MockThread, manager):
        mock_auth.is_logged_in.return_value = True
        thread_instance = MagicMock()
        MockThread.return_value = thread_instance

        manager.schedule_refresh()

        MockThread.assert_called_once()
        thread_instance.fetched.connect.assert_called_once_with(
            manager._on_unread_fetched
        )
        thread_instance.start.assert_called_once()

    @patch("notifications_center.auth_manager")
    def test_does_not_spawn_second_thread_while_running(self, mock_auth, manager):
        mock_auth.is_logged_in.return_value = True
        running_thread = MagicMock()
        running_thread.isRunning.return_value = True
        manager._fetch_thread = running_thread

        manager.schedule_refresh()
        # The existing thread should not be replaced
        assert manager._fetch_thread is running_thread


# ──────────────────────────────────────────────────────────────────────
# _on_unread_fetched callback
# ──────────────────────────────────────────────────────────────────────


class TestOnUnreadFetched:
    def test_stores_payload_and_updates_badge(self):
        mgr = NotificationCenterManager()
        mgr._action = MagicMock()
        payload = _make_unread_payload(count=7)

        mgr._on_unread_fetched(payload)

        assert mgr._unread_payload is payload
        mgr._action.setText.assert_called_with("Notifications (7)")


# ──────────────────────────────────────────────────────────────────────
# _mark_as_read — collects IDs and POSTs
# ──────────────────────────────────────────────────────────────────────


class TestMarkAsRead:
    @patch("notifications_center.api_client")
    def test_posts_all_notification_ids(self, mock_api):
        mgr = NotificationCenterManager()
        payload = {
            "unread": {
                "groups": [
                    {"notifications": [{"id": 10}, {"id": 20}]},
                    {"notifications": [{"id": 30}]},
                ]
            }
        }

        mgr._mark_as_read(payload)

        mock_api.post_json.assert_called_once_with(
            "/MarkNotificationsRead",
            {"ids": [10, 20, 30]},
            timeout=10,
            auth=True,
        )

    @patch("notifications_center.api_client")
    def test_skips_post_when_no_ids(self, mock_api):
        mgr = NotificationCenterManager()
        mgr._mark_as_read({"unread": {"groups": []}})
        mock_api.post_json.assert_not_called()

    @patch("notifications_center.api_client")
    def test_skips_non_int_bool_and_non_positive_ids(self, mock_api):
        mgr = NotificationCenterManager()
        payload = {
            "unread": {
                "groups": [
                    {
                        "notifications": [
                            {"id": "bad"},
                            {"id": None},
                            {"id": True},
                            {"id": False},
                            {"id": 0},
                            {"id": -5},
                            {"id": 42},
                        ]
                    },
                ]
            }
        }
        mgr._mark_as_read(payload)
        mock_api.post_json.assert_called_once_with(
            "/MarkNotificationsRead",
            {"ids": [42]},
            timeout=10,
            auth=True,
        )

    @patch("notifications_center.api_client")
    def test_handles_non_dict_payload_gracefully(self, mock_api):
        mgr = NotificationCenterManager()
        mgr._mark_as_read(None)
        mock_api.post_json.assert_not_called()

    @patch("notifications_center.api_client")
    def test_swallows_api_exception(self, mock_api):
        mock_api.post_json.side_effect = ConnectionError("offline")
        mgr = NotificationCenterManager()
        payload = {"unread": {"groups": [{"notifications": [{"id": 1}]}]}}
        mgr._mark_as_read(payload)  # should not raise


# ──────────────────────────────────────────────────────────────────────
# NotificationCenterDialog — payload rendering
# ──────────────────────────────────────────────────────────────────────


class TestDialogPayload:
    @pytest.fixture
    def dialog(self, mw_mock):
        """Create a dialog with a mock web view, simulating load completion."""
        d = NotificationCenterDialog(
            unread_payload={"unread_count": 0, "groups": []},
            history_payload=_make_history_payload(),
            commit_snapshots={},
            parent=None,
            loading=False,
        )
        # Simulate web load completion
        d._web = MagicMock()
        d._web.page.return_value = MagicMock()
        d._web_loaded = True
        return d

    def test_render_escapes_line_separators(self, dialog, mw_mock):
        dialog._payload["unread"] = {"text": "a\u2028b\u2029c"}
        dialog._render_payload()

        page = dialog._web.page()
        script = page.runJavaScript.call_args[0][0]
        assert "\u2028" not in script
        assert "\u2029" not in script
        assert "\\u2028" in script
        assert "\\u2029" in script

    def test_update_payload_merges_and_renders(self, dialog, mw_mock):
        new_data = {
            "unread": {"unread_count": 5, "groups": []},
            "history": {"total": 1, "offset": 0, "limit": 200, "items": [{"id": 1}]},
            "commit_snapshots": {"999": {"events": []}},
        }
        dialog.update_payload(new_data, loading=False)

        assert dialog._payload["unread"]["unread_count"] == 5
        assert dialog._payload["history"]["items"] == [{"id": 1}]
        assert "999" in dialog._payload["commit_snapshots"]
        assert dialog._payload["loading"] is False


# ──────────────────────────────────────────────────────────────────────
# NotificationCenterDialog — _handle_open_guid
# ──────────────────────────────────────────────────────────────────────


class TestDialogOpenGuid:
    @pytest.fixture
    def dialog(self, mw_mock):
        d = NotificationCenterDialog(
            unread_payload={},
            history_payload={},
            commit_snapshots={},
        )
        d.accept = MagicMock()
        return d

    def test_resolves_guid_and_opens_browser(self, dialog, mw_mock):
        mw_mock.col.db.scalar.return_value = 42

        url = MagicMock()
        url.query.return_value = "guid=abc123"

        dialog._handle_open_guid(url)

        mw_mock.col.db.scalar.assert_called_once_with(
            "SELECT id FROM notes WHERE guid = ?", "abc123"
        )
        dialog.accept.assert_called_once()

    def test_returns_early_when_no_collection(self, dialog, mw_no_col):
        url = MagicMock()
        url.query.return_value = "guid=abc123"

        dialog._handle_open_guid(url)
        # Should bail out early — accept never called
        dialog.accept.assert_not_called()

    def test_returns_early_when_guid_empty(self, dialog, mw_mock):
        url = MagicMock()
        url.query.return_value = "guid="

        dialog._handle_open_guid(url)
        mw_mock.col.db.scalar.assert_not_called()

    def test_returns_early_when_nid_not_found(self, dialog, mw_mock):
        mw_mock.col.db.scalar.return_value = None
        url = MagicMock()
        url.query.return_value = "guid=nonexistent"

        dialog._handle_open_guid(url)
        dialog.accept.assert_not_called()

    def test_swallows_db_exception(self, dialog, mw_mock):
        mw_mock.col.db.scalar.side_effect = Exception("db locked")
        url = MagicMock()
        url.query.return_value = "guid=abc123"

        dialog._handle_open_guid(url)  # should not raise
        dialog.accept.assert_not_called()


# ──────────────────────────────────────────────────────────────────────
# _NotificationPage — URL interception
# ──────────────────────────────────────────────────────────────────────


class TestNotificationPage:
    @pytest.fixture
    def page(self):
        if _NotificationPage is None:
            pytest.skip("QWebEnginePage not available")
        dialog = MagicMock()
        return _NotificationPage(dialog), dialog

    def test_intercepts_refresh_scheme(self, page):
        p, dialog = page
        url = MagicMock()
        url.scheme.return_value = "ankicollab-refresh"

        result = p.acceptNavigationRequest(url, None, True)

        assert result is False
        dialog._handle_refresh.assert_called_once()

    def test_intercepts_open_guid_scheme(self, page):
        p, dialog = page
        url = MagicMock()
        url.scheme.return_value = "ankicollab-open-guid"

        result = p.acceptNavigationRequest(url, None, True)

        assert result is False
        dialog._handle_open_guid.assert_called_once_with(url)

    def test_allows_normal_navigation(self, page):
        p, dialog = page
        url = MagicMock()
        url.scheme.return_value = "https"

        # MagicMock parent's acceptNavigationRequest returns a MagicMock,
        # just verify it doesn't call our handlers
        p.acceptNavigationRequest(url, None, True)
        dialog._handle_refresh.assert_not_called()
        dialog._handle_open_guid.assert_not_called()


# ──────────────────────────────────────────────────────────────────────
# _UnreadFetchThread.run
# ──────────────────────────────────────────────────────────────────────


class TestUnreadFetchThread:
    @patch("notifications_center.api_client")
    def test_successful_fetch(self, mock_api):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "unread_count": 3,
            "groups": [{"deck": "A", "notifications": []}],
        }
        mock_api.get.return_value = mock_resp

        thread = _UnreadFetchThread()
        thread.fetched = MagicMock()
        thread.run()

        mock_api.get.assert_called_once_with("/GetNotifications", auth=True, timeout=12)
        payload = thread.fetched.emit.call_args[0][0]
        assert payload["ok"] is True
        assert payload["unread_count"] == 3
        assert len(payload["groups"]) == 1

    @patch("notifications_center.api_client")
    def test_non_200_sets_ok_false(self, mock_api):
        mock_resp = MagicMock()
        mock_resp.status_code = 500
        mock_api.get.return_value = mock_resp

        thread = _UnreadFetchThread()
        thread.fetched = MagicMock()
        thread.run()

        payload = thread.fetched.emit.call_args[0][0]
        assert payload["ok"] is False
        assert payload["unread_count"] == 0

    @patch("notifications_center.api_client")
    def test_exception_emits_default_payload(self, mock_api):
        mock_api.get.side_effect = ConnectionError("offline")

        thread = _UnreadFetchThread()
        thread.fetched = MagicMock()
        thread.run()

        payload = thread.fetched.emit.call_args[0][0]
        assert payload["ok"] is False
        assert payload["unread_count"] == 0
        assert payload["groups"] == []


# ──────────────────────────────────────────────────────────────────────
# _CenterFetchThread.run
# ──────────────────────────────────────────────────────────────────────


class TestCenterFetchThread:
    @patch("notifications_center.api_client")
    def test_fetches_all_endpoints(self, mock_api):
        unread_resp = MagicMock(status_code=200)
        unread_resp.json.return_value = {"unread_count": 1, "groups": []}

        history_resp = MagicMock(status_code=200)
        history_resp.json.return_value = {
            "total": 2,
            "offset": 0,
            "limit": 200,
            "items": [
                {"commit_id": 10, "event": "x"},
                {"commit_id": 20, "event": "y"},
            ],
        }

        snap_10 = MagicMock(status_code=200)
        snap_10.json.return_value = {"events": ["a"]}
        snap_20 = MagicMock(status_code=200)
        snap_20.json.return_value = {"events": ["b"]}

        def get_side_effect(path, **kw):
            if path == "/GetNotifications":
                return unread_resp
            if path.startswith("/GetNotificationsHistory"):
                return history_resp
            if path == "/GetCommitSnapshot/10":
                return snap_10
            if path == "/GetCommitSnapshot/20":
                return snap_20
            return MagicMock(status_code=404)

        mock_api.get.side_effect = get_side_effect

        thread = _CenterFetchThread()
        thread.fetched = MagicMock()
        thread.run()

        payload = thread.fetched.emit.call_args[0][0]
        assert payload["unread"]["unread_count"] == 1
        assert len(payload["history"]["items"]) == 2
        assert "10" in payload["commit_snapshots"]
        assert "20" in payload["commit_snapshots"]

    @patch("notifications_center.api_client")
    def test_deduplicates_commit_ids(self, mock_api):
        history_resp = MagicMock(status_code=200)
        history_resp.json.return_value = {
            "total": 3,
            "offset": 0,
            "limit": 200,
            "items": [
                {"commit_id": 10},
                {"commit_id": 10},
                {"commit_id": 10},
            ],
        }

        snapshot_resp = MagicMock(status_code=200)
        snapshot_resp.json.return_value = {"events": []}

        def get_side_effect(path, **kw):
            if path.startswith("/GetNotificationsHistory"):
                return history_resp
            if path.startswith("/GetCommitSnapshot"):
                return snapshot_resp
            return MagicMock(status_code=500)

        mock_api.get.side_effect = get_side_effect

        thread = _CenterFetchThread()
        thread.fetched = MagicMock()
        thread.run()

        # Should only fetch commit 10 once
        snapshot_calls = [
            c
            for c in mock_api.get.call_args_list
            if c[0][0].startswith("/GetCommitSnapshot")
        ]
        assert len(snapshot_calls) == 1

    @patch("notifications_center.api_client")
    def test_uses_unread_cache_when_provided(self, mock_api):
        cached = {"unread_count": 5, "groups": [{"deck": "cached"}]}

        # Make the fresh unread fetch fail
        def get_side_effect(path, **kw):
            if path == "/GetNotifications":
                return MagicMock(status_code=500)
            if path.startswith("/GetNotificationsHistory"):
                return MagicMock(
                    status_code=200,
                    json=MagicMock(return_value={"total": 0, "items": []}),
                )
            return MagicMock(status_code=404)

        mock_api.get.side_effect = get_side_effect

        thread = _CenterFetchThread(unread_cache=cached)
        thread.fetched = MagicMock()
        thread.run()

        # Despite the 500, unread data should be from the fresh fetch attempt
        # (which failed), but the initial cache is used as the starting value
        # and only overwritten on success.  Since the 500 does NOT overwrite,
        # the cache should still be present.
        payload = thread.fetched.emit.call_args[0][0]
        assert payload["unread"]["unread_count"] == 5


class TestNotificationPageNavigationSecurity:
    def test_center_fetch_ignores_bool_and_non_positive_commit_ids(self):
        history_resp = MagicMock(status_code=200)
        history_resp.json.return_value = {
            "total": 4,
            "offset": 0,
            "limit": 200,
            "items": [
                {"commit_id": True},
                {"commit_id": 0},
                {"commit_id": -3},
                {"commit_id": 15},
            ],
        }
        snapshot_resp = MagicMock(status_code=200)
        snapshot_resp.json.return_value = {"events": []}

        def _get(path, **_kw):
            if path.startswith("/GetNotificationsHistory"):
                return history_resp
            if path.startswith("/GetCommitSnapshot"):
                return snapshot_resp
            return MagicMock(status_code=500)

        with patch("notifications_center.api_client") as mock_api:
            mock_api.get.side_effect = _get
            thread = _CenterFetchThread()
            thread.fetched = MagicMock()
            thread.run()

        snaps = [
            c[0][0]
            for c in mock_api.get.call_args_list
            if c[0][0].startswith("/GetCommitSnapshot")
        ]
        assert snaps == ["/GetCommitSnapshot/15"]

    def test_notification_page_blocks_external_and_arbitrary_file_urls(self, mw_mock):
        import notifications_center

        if _NotificationPage is None:
            pytest.skip("QWebEnginePage unavailable in headless Qt")

        dialog = MagicMock()
        page = _NotificationPage(dialog)

        # Custom schemes dispatch internally and block navigation
        refresh_url = MagicMock()
        refresh_url.scheme.return_value = "ankicollab-refresh"
        assert page.acceptNavigationRequest(refresh_url, 0, True) is False
        dialog._handle_refresh.assert_called_once_with()

        guid_url = MagicMock()
        guid_url.scheme.return_value = "ankicollab-open-guid"
        assert page.acceptNavigationRequest(guid_url, 0, True) is False
        dialog._handle_open_guid.assert_called_once_with(guid_url)

        # External HTTP/HTTPS/javascript blocked
        for bad_scheme in ("https", "http", "javascript"):
            bad = MagicMock()
            bad.scheme.return_value = bad_scheme
            assert page.acceptNavigationRequest(bad, 0, True) is False

        # Arbitrary local file blocked; only exact _INDEX_HTML_PATH passes to super()
        other_file = MagicMock()
        other_file.scheme.return_value = "file"
        other_file.toLocalFile.return_value = (
            notifications_center._INDEX_HTML_PATH + ".evil.html"
        )
        assert page.acceptNavigationRequest(other_file, 0, True) is False

        index_file = MagicMock()
        index_file.scheme.return_value = "file"
        index_file.toLocalFile.return_value = notifications_center._INDEX_HTML_PATH
        with patch.object(
            notifications_center.QWebEnginePage,
            "acceptNavigationRequest",
            return_value=True,
        ) as super_req:
            assert page.acceptNavigationRequest(index_file, 0, True) is True
        super_req.assert_called_once_with(index_file, 0, True)
