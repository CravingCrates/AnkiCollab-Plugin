"""Tests for auth_manager.py — per-profile credential storage, refresh, expiration."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest
import requests

import config_manager
from auth_manager import AuthManager


def _auth_file():
    """The active test profile's on-disk auth.json."""
    return config_manager.profile_dir("TestProfile") / "auth.json"


def _saved_auth():
    """What is actually on disk, not the in-memory cache."""
    return json.loads(_auth_file().read_text(encoding="utf-8"))


@pytest.fixture
def am(tmp_path):
    """A fresh AuthManager bound to a sandboxed profile."""
    config_manager.reset_for_tests(tmp_path / "user_files")
    config_manager.activate_for_tests("TestProfile")
    manager = AuthManager()
    manager._loaded = True
    return manager


class TestAuthManagerInit:
    def test_loads_the_profiles_auth_on_first_access(self, tmp_path):
        """A manager built before a profile's auth.json exists still finds it."""
        config_manager.reset_for_tests(tmp_path / "user_files")
        config_manager.activate_for_tests("TestProfile")
        config_manager.write_auth({"token": "abc", "refresh_token": "ref"})

        manager = AuthManager()  # not loaded yet

        assert manager.get_token() == "abc"
        assert manager.auth_data == {"token": "abc", "refresh_token": "ref"}


class TestStoreLoginResult:
    def test_stores_token_and_refresh(self, am):
        result = am.store_login_result({"token": "tok_123", "refresh_token": "ref_456"})

        assert result is True
        assert am.auth_data["token"] == "tok_123"
        assert am.auth_data["refresh_token"] == "ref_456"
        saved = _saved_auth()
        assert saved["token"] == "tok_123"
        assert saved["refresh_token"] == "ref_456"

    def test_returns_false_on_none_or_empty_dict(self, am):
        assert am.store_login_result(None) is False
        assert am.store_login_result({}) is False

    @pytest.mark.parametrize(
        "expires_at", [time.time() + 86400, int(time.time()) + 86400]
    )
    def test_stores_numeric_expires_at(self, am, expires_at):
        am.store_login_result(
            {"token": "t", "refresh_token": "r", "expires_at": expires_at}
        )
        assert am.auth_data["expires_timestamp"] == pytest.approx(float(expires_at))

    def test_stores_iso_string_expires_at(self, am):
        am.store_login_result(
            {
                "token": "t",
                "refresh_token": "r",
                "expires_at": "2099-01-01T00:00:00Z",
            }
        )
        assert am.auth_data["expires_timestamp"] > time.time()

    def test_stores_timezone_aware_iso_string(self, am):
        expires = "2099-01-01T01:00:00+01:00"
        am.store_login_result({"token": "t", "expires_at": expires})
        expected = datetime.fromisoformat(expires).timestamp()
        assert am.auth_data["expires_timestamp"] == pytest.approx(expected)

    @pytest.mark.parametrize(
        "bad_payload",
        [{}, {"token": ""}, {"token": None}, {"token": 123}],
    )
    def test_build_login_data_rejects_missing_or_invalid_token(self, am, bad_payload):
        assert am.store_login_result(bad_payload) is False

    @pytest.mark.parametrize("expires_at", [True, False, "not-an-iso-date"])
    def test_bool_or_invalid_iso_expires_uses_fallback_expiry(self, am, expires_at):
        before = time.time()
        assert am.store_login_result({"token": "t", "expires_at": expires_at}) is True
        assert am.auth_data["expires_timestamp"] >= before + 29 * 86400


class TestShouldRefreshToken:
    @pytest.mark.parametrize(
        ("expires_offset", "expected"),
        [
            (None, False),
            (7 * 86400, False),
            (86400, False),
            (86399, True),
            (3600, True),
            (-100, True),
        ],
    )
    def test_refresh_threshold(self, am, expires_offset, expected):
        if expires_offset is None:
            am.auth_data = {"token": "t"}
            assert am._should_refresh_token() is expected
        else:
            now = 1_700_000_000.0
            am.auth_data = {"expires_timestamp": now + expires_offset}
            with patch("auth_manager.time.time", return_value=now):
                assert am._should_refresh_token() is expected


class TestGetToken:
    def test_returns_token_when_valid(self, am):
        config_manager.write_auth(
            {
                "token": "valid",
                "refresh_token": "r",
                "expires_timestamp": time.time() + 7 * 86400,
            }
        )
        am._loaded = False  # force a read from the profile's auth.json

        assert am.get_token() == "valid"

    def test_returns_empty_when_no_auth(self, am):
        assert am.get_token() == ""

    @patch("auth_manager.requests.post")
    def test_auto_refreshes_near_expiry(self, mock_post, am):
        config_manager.write_auth(
            {
                "token": "old_tok",
                "refresh_token": "ref",
                "expires_timestamp": time.time() + 100,
            }
        )
        am._loaded = False
        response = MagicMock(status_code=200)
        response.json.return_value = {
            "token": "new_tok",
            "refresh_token": "new_ref",
            "expires_at": time.time() + 7 * 86400,
        }
        mock_post.return_value = response

        assert am.get_token() == "new_tok"
        mock_post.assert_called_once()
        assert "/refreshToken" in mock_post.call_args.args[0]

    @pytest.mark.parametrize("status_code", [401, 403])
    @patch("auth_manager.requests.post")
    def test_clears_credentials_if_refresh_fails(
        self, mock_post, am, status_code, mw_mock
    ):
        config_manager.write_auth(
            {
                "token": "old",
                "refresh_token": "bad",
                "expires_timestamp": time.time() + 10,
            }
        )
        am._loaded = False
        mock_post.return_value = MagicMock(status_code=status_code)

        with patch("menu.update_ui_for_login_state") as update_ui:
            assert am.get_token() == ""

        assert am.auth_data == {}
        assert config_manager.get_auth() == {}
        assert _saved_auth() == {}
        update_ui.assert_called_once()

    @pytest.mark.parametrize(
        "exc",
        [
            requests.exceptions.ConnectionError("offline"),
            requests.exceptions.Timeout("timed out"),
        ],
    )
    @patch("auth_manager.requests.post")
    def test_transient_network_error_preserves_unexpired_token_and_disk(
        self, mock_post, am, exc
    ):
        auth_payload = {
            "token": "old",
            "refresh_token": "ref",
            "expires_timestamp": time.time() + 3600,
        }
        config_manager.write_auth(auth_payload)
        am._loaded = False
        mock_post.side_effect = exc

        assert am.get_token() == "old"
        assert am.auth_data == auth_payload
        assert config_manager.get_auth() == auth_payload
        assert _saved_auth() == auth_payload

    @pytest.mark.parametrize(
        "exc",
        [
            requests.exceptions.ConnectionError("offline"),
            requests.exceptions.Timeout("timed out"),
        ],
    )
    @patch("auth_manager.requests.post")
    def test_transient_network_error_returns_empty_without_wiping_expired_disk_auth(
        self, mock_post, am, exc
    ):
        auth_payload = {
            "token": "old",
            "refresh_token": "ref",
            "expires_timestamp": time.time() - 10,
        }
        config_manager.write_auth(auth_payload)
        am._loaded = False
        mock_post.side_effect = exc

        assert am.get_token() == ""
        assert am.auth_data == auth_payload
        assert config_manager.get_auth() == auth_payload
        assert _saved_auth() == auth_payload

        # When back online, preserved refresh_token still allows refresh
        ok_resp = MagicMock(status_code=200)
        ok_resp.json.return_value = {
            "token": "new_tok",
            "refresh_token": "new_ref",
            "expires_at": time.time() + 7 * 86400,
        }
        mock_post.side_effect = None
        mock_post.return_value = ok_resp
        assert am.get_token() == "new_tok"

    @pytest.mark.parametrize("status_code", [408, 429, 503])
    @pytest.mark.parametrize(
        ("expires_offset", "expected_token"),
        [
            (3600, "old"),
            (-10, ""),
        ],
    )
    @patch("auth_manager.requests.post")
    def test_transient_http_status_preserves_auth_data_and_disk(
        self, mock_post, am, status_code, expires_offset, expected_token
    ):
        auth_payload = {
            "token": "old",
            "refresh_token": "ref",
            "expires_timestamp": time.time() + expires_offset,
        }
        config_manager.write_auth(auth_payload)
        am._loaded = False
        mock_post.return_value = MagicMock(status_code=status_code)

        assert am.get_token() == expected_token
        assert am.auth_data == auth_payload
        assert config_manager.get_auth() == auth_payload
        assert _saved_auth() == auth_payload

    @patch("auth_manager.requests.post")
    def test_unexpired_transient_error_cooldown_prevents_repeated_network_calls(
        self, mock_post, am
    ):
        now = 1_700_000_000.0
        auth_payload = {
            "token": "old",
            "refresh_token": "ref",
            "expires_timestamp": now + 3600,
        }
        config_manager.write_auth(auth_payload)
        am._loaded = False
        mock_post.side_effect = requests.exceptions.ConnectionError("offline")

        with patch("auth_manager.time.time", return_value=now):
            assert am.get_token() == "old"
            assert mock_post.call_count == 1

        with patch("auth_manager.time.time", return_value=now + 59):
            assert am.get_token() == "old"
            assert am.get_token() == "old"
            assert mock_post.call_count == 1

        # Token expires while still inside the 60s cooldown -> cooldown cannot extend past expiry
        with patch("auth_manager.time.time", return_value=now + 40):
            am.auth_data["expires_timestamp"] = now + 35
            assert am.get_token() == ""
            assert mock_post.call_count == 2

        # Once the cooldown expires on an unexpired token, refresh retries and succeeds
        am.auth_data = {
            "token": "old",
            "refresh_token": "ref",
            "expires_timestamp": now + 300,
        }
        am._transient_refresh_retry_after = now + 60
        ok_resp = MagicMock(status_code=200)
        ok_resp.json.return_value = {
            "token": "new_tok",
            "refresh_token": "new_ref",
            "expires_at": now + 7 * 86400,
        }
        mock_post.side_effect = None
        mock_post.return_value = ok_resp
        with patch("auth_manager.time.time", return_value=now + 60):
            assert am.get_token() == "new_tok"
            assert mock_post.call_count == 3

    def test_cooldown_reset_on_login_logout_auth_failure_and_profile_change(
        self, tmp_path
    ):
        config_manager.reset_for_tests(tmp_path / "user_files")
        config_manager.activate_for_tests("ProfileA")
        manager = AuthManager()

        manager._transient_refresh_retry_after = time.time() + 60
        manager.store_login_result({"token": "t1", "refresh_token": "r1"})
        assert manager._transient_refresh_retry_after == 0.0

        manager._transient_refresh_retry_after = time.time() + 60
        manager.handle_auth_failure()
        assert manager._transient_refresh_retry_after == 0.0

        manager.store_login_result({"token": "t2", "refresh_token": "r2"})
        manager._transient_refresh_retry_after = time.time() + 60
        with patch(
            "auth_manager.requests.post", return_value=MagicMock(status_code=200)
        ):
            manager.logout()
        assert manager._transient_refresh_retry_after == 0.0

        manager._transient_refresh_retry_after = time.time() + 60
        config_manager.activate_for_tests("ProfileB")
        assert manager._transient_refresh_retry_after == 0.0

    @patch("auth_manager.requests.post")
    def test_concurrent_get_token_serializes_refresh_calls(self, mock_post, am):
        config_manager.write_auth(
            {
                "token": "old",
                "refresh_token": "ref",
                "expires_timestamp": time.time() + 10,
            }
        )
        am._loaded = False

        def slow_refresh(*_args, **_kwargs):
            time.sleep(0.05)
            resp = MagicMock(status_code=200)
            resp.json.return_value = {
                "token": "new_tok",
                "refresh_token": "new_ref",
                "expires_at": time.time() + 7 * 86400,
            }
            return resp

        mock_post.side_effect = slow_refresh
        workers = 5
        barrier = threading.Barrier(workers)

        def call_get_token():
            barrier.wait(timeout=5)
            return am.get_token()

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(lambda _: call_get_token(), range(workers)))

        assert results == ["new_tok"] * workers
        assert mock_post.call_count == 1

    @pytest.mark.parametrize("status_code", [200, 401])
    @patch("auth_manager.requests.post")
    def test_profile_switch_during_refresh_does_not_overwrite_or_wipe_new_profile(
        self, mock_post, tmp_path, status_code
    ):
        config_manager.reset_for_tests(tmp_path / "user_files")
        config_manager.activate_for_tests("ProfileB")
        config_manager.write_auth({"token": "tokB", "refresh_token": "refB"})
        config_manager.activate_for_tests("ProfileA")
        config_manager.write_auth(
            {
                "token": "tokA",
                "refresh_token": "refA",
                "expires_timestamp": time.time() + 10,
            }
        )
        manager = AuthManager()

        def switch_mid_request(*_args, **_kwargs):
            config_manager.activate_for_tests("ProfileB")
            resp = MagicMock(status_code=status_code)
            if status_code == 200:
                resp.json.return_value = {
                    "token": "refreshedA",
                    "refresh_token": "refreshedRefA",
                    "expires_at": time.time() + 7 * 86400,
                }
            return resp

        mock_post.side_effect = switch_mid_request

        assert manager.get_token() == ""
        assert config_manager.current_profile_name() == "ProfileB"
        assert manager.auth_data == {"token": "tokB", "refresh_token": "refB"}
        assert config_manager.get_auth() == {"token": "tokB", "refresh_token": "refB"}

    @patch("auth_manager.requests.post")
    def test_concurrent_relogin_on_same_profile_during_refresh_is_not_clobbered(
        self, mock_post, am
    ):
        am.store_login_result(
            {
                "token": "old_tok",
                "refresh_token": "old_ref",
                "expires_at": time.time() + 10,
            }
        )

        def relogin_mid_refresh(*_args, **_kwargs):
            am.store_login_result(
                {
                    "token": "fresh_login",
                    "refresh_token": "fresh_ref",
                    "expires_at": time.time() + 86400 * 7,
                }
            )
            resp = MagicMock(status_code=200)
            resp.json.return_value = {
                "token": "stale_refreshed",
                "refresh_token": "stale_ref",
            }
            return resp

        mock_post.side_effect = relogin_mid_refresh
        assert am.refresh_token() is False
        assert am.auth_data["token"] == "fresh_login"
        assert am._last_refresh_transient_error is True


class TestHasStoredToken:
    def test_returns_false_when_empty(self, am):
        am._loaded = False
        with patch("auth_manager.requests.post") as mock_post:
            assert am.has_stored_token() is False
        mock_post.assert_not_called()

    def test_returns_false_when_token_is_empty_string(self, am):
        config_manager.write_auth({"token": "", "refresh_token": "ref"})
        am._loaded = False
        with patch("auth_manager.requests.post") as mock_post:
            assert am.has_stored_token() is False
        mock_post.assert_not_called()

    def test_returns_true_when_token_stored(self, am):
        config_manager.write_auth({"token": "tok"})
        am._loaded = False
        with patch("auth_manager.requests.post") as mock_post:
            assert am.has_stored_token() is True
        mock_post.assert_not_called()

    @pytest.mark.parametrize("expires_offset", [10, -3600])
    def test_never_refreshes_or_calls_network_near_or_past_expiry(
        self, am, expires_offset
    ):
        config_manager.write_auth(
            {
                "token": "tok",
                "refresh_token": "ref",
                "expires_timestamp": time.time() + expires_offset,
            }
        )
        am._loaded = False
        with (
            patch("auth_manager.requests.post") as mock_post,
            patch.object(am, "refresh_token") as mock_refresh,
        ):
            assert am.has_stored_token() is True
        mock_post.assert_not_called()
        mock_refresh.assert_not_called()


class TestRefreshToken:
    @pytest.fixture
    def logged_in(self, am):
        am.auth_data = {"token": "old", "refresh_token": "ref_old"}
        return am

    @patch("auth_manager.requests.post")
    def test_refresh_success(self, mock_post, logged_in):
        response = MagicMock(status_code=200)
        response.json.return_value = {
            "token": "new_tok",
            "refresh_token": "new_ref",
        }
        mock_post.return_value = response

        assert logged_in.refresh_token() is True
        assert logged_in.auth_data["token"] == "new_tok"
        assert logged_in.auth_data["refresh_token"] == "new_ref"
        assert "/refreshToken" in mock_post.call_args.args[0]
        assert mock_post.call_args.kwargs["json"] == {"refresh_token": "ref_old"}
        assert mock_post.call_args.kwargs["timeout"] == 15

    @pytest.mark.parametrize("transient_status", [408, 429, 500, 503])
    @patch("auth_manager.requests.post")
    def test_refresh_transient_status_sets_flag_and_4xx_clears_it(
        self, mock_post, logged_in, transient_status
    ):
        mock_post.return_value = MagicMock(status_code=transient_status)
        assert logged_in.refresh_token() is False
        assert logged_in._last_refresh_transient_error is True

        mock_post.return_value = MagicMock(status_code=403)
        assert logged_in.refresh_token() is False
        assert logged_in._last_refresh_transient_error is False

    @patch("auth_manager.requests.post", side_effect=Exception("network error"))
    def test_refresh_exception(self, mock_post, logged_in):
        assert logged_in.refresh_token() is False
        assert logged_in._last_refresh_transient_error is True

    @pytest.mark.parametrize(
        "refresh_payload",
        [
            {},
            {"token": "old", "refresh_token": ""},
            {"token": "old", "refresh_token": None},
        ],
    )
    def test_refresh_no_or_invalid_refresh_token(self, am, refresh_payload):
        am.auth_data = refresh_payload
        with patch("auth_manager.requests.post") as mock_post:
            assert am.refresh_token() is False
        mock_post.assert_not_called()
        assert am._last_refresh_transient_error is False

    @pytest.mark.parametrize("bad_json", [{}, {"token": ""}, {"token": None}])
    @patch("auth_manager.requests.post")
    def test_refresh_malformed_200_response_returns_false(
        self, mock_post, logged_in, bad_json
    ):
        resp = MagicMock(status_code=200)
        resp.json.return_value = bad_json
        mock_post.return_value = resp
        assert logged_in.refresh_token() is False
        assert logged_in.auth_data["token"] == "old"


class TestLogout:
    @pytest.mark.parametrize(
        "post_effect",
        [MagicMock(status_code=200), Exception("network")],
    )
    @patch("auth_manager.requests.post")
    def test_logout_sends_bearer_and_clears_data_even_on_network_error(
        self, mock_post, am, post_effect
    ):
        am.auth_data = {"token": "my_secret_token", "refresh_token": "r"}
        if isinstance(post_effect, Exception):
            mock_post.side_effect = post_effect
        else:
            mock_post.return_value = post_effect

        am.logout()

        mock_post.assert_called_once()
        assert mock_post.call_args.kwargs["headers"]["Authorization"] == (
            "Bearer my_secret_token"
        )
        assert mock_post.call_args.kwargs["timeout"] == 10
        assert "/removeToken" in mock_post.call_args.args[0]
        assert am.auth_data == {}
        assert config_manager.get_auth() == {}
        assert _saved_auth() == {}

    def test_logout_when_already_logged_out_is_noop(self, am):
        am.auth_data = {}
        with (
            patch("auth_manager.requests.post") as mock_post,
            patch.object(am, "_persist_auth_data") as mock_persist,
        ):
            am.logout()
        mock_post.assert_not_called()
        mock_persist.assert_not_called()

    @patch("auth_manager.requests.post")
    def test_profile_switch_during_logout_does_not_wipe_new_profile(
        self, mock_post, tmp_path
    ):
        config_manager.reset_for_tests(tmp_path / "user_files")
        config_manager.activate_for_tests("ProfileB")
        config_manager.write_auth({"token": "tokB", "refresh_token": "refB"})
        config_manager.activate_for_tests("ProfileA")
        config_manager.write_auth({"token": "tokA", "refresh_token": "refA"})
        manager = AuthManager()

        def switch_during_logout(*_args, **_kwargs):
            config_manager.activate_for_tests("ProfileB")
            return MagicMock(status_code=200)

        mock_post.side_effect = switch_during_logout
        manager.logout()

        assert config_manager.current_profile_name() == "ProfileB"
        assert manager.auth_data == {"token": "tokB", "refresh_token": "refB"}
        assert config_manager.get_auth() == {"token": "tokB", "refresh_token": "refB"}

    @patch("auth_manager.requests.post")
    def test_concurrent_refresh_during_logout_still_clears_credentials(
        self, mock_post, am
    ):
        am.auth_data = {"token": "old_tok", "refresh_token": "old_ref"}

        def refresh_during_logout(*_args, **_kwargs):
            am.auth_data = {"token": "new_tok", "refresh_token": "new_ref"}
            return MagicMock(status_code=200)

        mock_post.side_effect = refresh_during_logout
        am.logout()

        assert am.auth_data == {}
        assert config_manager.get_auth() == {}
        assert _saved_auth() == {}


class TestHandleAuthFailure:
    def test_clears_credentials_without_server_request(self, am):
        am.auth_data = {
            "token": "t",
            "refresh_token": "r",
            "expires_timestamp": 123,
        }

        with patch("auth_manager.requests.post") as mock_post:
            am.handle_auth_failure()

        mock_post.assert_not_called()
        assert am.auth_data == {}
        assert config_manager.get_auth() == {}
        assert _saved_auth() == {}

    def test_handle_auth_failure_noop_when_logged_out(self, am):
        am.auth_data = {}
        with patch.object(am, "_persist_auth_data") as mock_persist:
            am.handle_auth_failure()
        mock_persist.assert_not_called()


class TestSaveFailureIsContained:
    """A read-only user_files must not take down a login (spec section 6)."""

    def test_a_write_failure_does_not_escape(self, tmp_path, monkeypatch, mw_mock):
        import auth_manager as auth_manager_module
        import config_manager
        from auth_manager import AuthManager

        config_manager.reset_for_tests(tmp_path / "user_files")
        config_manager.activate_for_tests("TestProfile")

        def boom(*args, **kwargs):
            raise PermissionError(13, "read-only filesystem")

        monkeypatch.setattr(config_manager.tempfile, "mkstemp", boom)

        # Stand in for aqt.utils.showInfo: real Anki has it, the fake aqt
        # module used by the suite does not.
        fake_aqt = MagicMock()
        monkeypatch.setattr(auth_manager_module, "aqt", fake_aqt, raising=False)

        manager = AuthManager()
        manager.auth_data = {"token": "abc"}
        manager._save_auth_data()  # must not raise

        # The failure must still reach the user, dispatched to the main thread.
        mw_mock.taskman.run_on_main.assert_called_once()
        fake_aqt.utils.showInfo.assert_called_once()


class TestProfileSwitchReloadsAuth:
    def test_switching_profiles_swaps_the_token(self, tmp_path, mw_mock):
        import config_manager
        from auth_manager import AuthManager

        config_manager.reset_for_tests(tmp_path / "user_files")
        config_manager.activate_for_tests("Medicine")
        config_manager.write_auth({"token": "medicine-token"})
        config_manager.activate_for_tests("Languages")
        config_manager.write_auth({"token": "languages-token"})

        manager = AuthManager()  # registers the listener
        config_manager.activate_for_tests("Medicine")
        assert manager.get_token() == "medicine-token"

        config_manager.activate_for_tests("Languages")
        assert manager.get_token() == "languages-token"


class TestSaveWithoutProfile:
    def test_saving_without_a_profile_does_not_raise(self, tmp_path):
        config_manager.reset_for_tests(tmp_path / "user_files")
        manager = AuthManager()
        manager.auth_data = {"token": "abc"}
        manager._save_auth_data()  # must log, not raise
        assert config_manager.get_auth() == {}
