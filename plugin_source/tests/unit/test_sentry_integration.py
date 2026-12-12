"""Tests for sentry_integration.py — privacy-relevant opt-in/opt-out behavior.

The add-on promises users that error reporting is opt-in and disabled by
default.  That is a user-facing privacy guarantee, so it gets a direct test:
with ``error_reporting_enabled`` unset/false, ``init_sentry()`` must make no
network call and must not invoke ``sentry_sdk.init()`` at all.
"""

import logging
import os
from unittest.mock import MagicMock, patch

import pytest
import sentry_sdk

import config_manager
import sentry_integration
from sentry_integration import (
    SENTRY_DATA_COLLECTION,
    _parse_version_tuple,
    capture_media_exception,
    capture_media_message,
    get_sentry_status,
    init_sentry,
    is_sentry_enabled,
    obsolete_version_of_sentry_sdk,
)


class TestParseVersionTuple:
    def test_parses_full_version(self):
        assert _parse_version_tuple("1.5.5") == (1, 5, 5)
        assert _parse_version_tuple("1.18.0") == (1, 18, 0)

    def test_pads_short_versions(self):
        assert _parse_version_tuple("1.5") == (1, 5, 0)
        assert _parse_version_tuple("2") == (2, 0, 0)

    def test_malformed_returns_zeros(self):
        assert _parse_version_tuple("") == (0, 0, 0)
        assert _parse_version_tuple("not.a.version") == (0, 0, 0)
        # Non-digit segments are skipped: only digits are kept.
        assert _parse_version_tuple("1.alpha.2") == (1, 2, 0)


class TestObsoleteVersion:
    @pytest.mark.parametrize(
        "ver,expected",
        [
            ("1.5.5", False),  # boundary: not obsolete
            ("1.6.0", False),
            ("2.0.0", False),
            ("3.0.0", False),
            ("1.5.4", True),  # boundary: obsolete
            ("1.4.0", True),
            ("0.10.0", True),
        ],
    )
    def test_version_threshold(self, ver, expected):
        with patch.object(sentry_sdk, "__version__", ver, create=True):
            assert obsolete_version_of_sentry_sdk() is expected

    def test_malformed_version_treated_as_obsolete(self):
        """Malformed versions parse as (0,0,0) → obsolete → telemetry stays off.

        This is the fail-closed design: if we cannot verify the SDK version we
        do not risk sending telemetry through an unknown/old SDK.
        """
        with patch.object(sentry_sdk, "__version__", "garbage", create=True):
            assert obsolete_version_of_sentry_sdk() is True


class TestInitSentryPrivacy:
    @pytest.fixture
    def sentry_config(self, mw_mock):
        def _apply(config):
            config_manager.write_config(config)
            return config

        return _apply

    def test_disabled_by_default_no_init(self, mw_mock, sentry_config):
        """No error_reporting_enabled → Sentry must not initialize."""
        sentry_config({"settings": {}})
        with patch.object(sentry_sdk, "init") as mock_init:
            init_sentry()
        mock_init.assert_not_called()

    def test_explicit_false_no_init(self, mw_mock, sentry_config):
        sentry_config({"settings": {"error_reporting_enabled": False}})
        with patch.object(sentry_sdk, "init") as mock_init:
            init_sentry()
        mock_init.assert_not_called()

    def test_enabled_calls_init_with_dsn(self, mw_mock, sentry_config):
        """When the user opts in, Sentry is configured with 3.0 privacy & logging options."""
        from var_defs import SENTRY_DSN

        sentry_config({"settings": {"error_reporting_enabled": True}})
        mock_global_scope = MagicMock()
        mock_logging_integ = MagicMock()
        with (
            patch.object(sentry_sdk, "init") as mock_init,
            patch.object(
                sentry_sdk,
                "get_global_scope",
                return_value=mock_global_scope,
                create=True,
            ),
            patch.object(
                sentry_sdk, "configure_scope", create=True
            ) as mock_configure_scope,
            patch.object(
                sentry_integration,
                "LoggingIntegration",
                return_value=mock_logging_integ,
            ) as mock_logging_cls,
        ):
            init_sentry()

        mock_init.assert_called_once()
        kwargs = mock_init.call_args.kwargs
        assert kwargs["dsn"] == SENTRY_DSN
        # Removed 2.x options must not be passed in 3.0
        assert "send_default_pii" not in kwargs
        assert "include_local_variables" not in kwargs
        # Privacy-preserving 3.0 flags that must always be set
        assert kwargs["data_collection"] == SENTRY_DATA_COLLECTION
        assert kwargs["data_collection"]["user_info"] is False
        assert kwargs["data_collection"]["stack_frame_variables"] is False
        assert kwargs["data_collection"]["http_bodies"] == []
        assert kwargs["data_collection"]["cookies"] == {"mode": "off"}
        assert kwargs["data_collection"]["http_headers"] == {"request": {"mode": "off"}}
        assert kwargs["data_collection"]["url_query_params"] == {"mode": "off"}
        assert kwargs["max_request_body_size"] == "never"
        assert kwargs["traces_sample_rate"] == 0
        # Explicit LoggingIntegration for breadcrumbs without Sentry Logs or log events
        mock_logging_cls.assert_called_once_with(
            level=None,
            breadcrumb_level=logging.INFO,
            event_level=None,
        )
        assert kwargs["integrations"] == [mock_logging_integ]
        # Global scope tags set without deprecated configure_scope
        mock_configure_scope.assert_not_called()
        mock_global_scope.set_tag.assert_any_call("addon", "ankicollab")

    def test_missing_config_no_init(self, mw_mock, sentry_config):
        sentry_config(None)
        with patch.object(sentry_sdk, "init") as mock_init:
            init_sentry()
        mock_init.assert_not_called()


class TestIsSentryEnabled:
    def test_false_when_config_disabled(self, mw_mock):
        config_manager.write_config({"settings": {"error_reporting_enabled": False}})
        assert is_sentry_enabled() is False

    def test_false_when_not_initialized(self, mw_mock):
        config_manager.write_config({"settings": {"error_reporting_enabled": True}})
        with patch.object(
            sentry_sdk, "is_initialized", return_value=False, create=True
        ):
            assert is_sentry_enabled() is False

    def test_true_when_enabled_and_initialized(self, mw_mock):
        config_manager.write_config({"settings": {"error_reporting_enabled": True}})
        with patch.object(sentry_sdk, "is_initialized", return_value=True, create=True):
            assert is_sentry_enabled() is True


class TestGetSentryStatus:
    def test_opt_out_via_settings(self, mw_mock):
        config_manager.write_config({"settings": {"error_reporting_enabled": False}})
        assert get_sentry_status() == (False, "Opt-out via settings")

    def test_not_initialized(self, mw_mock):
        config_manager.write_config({"settings": {"error_reporting_enabled": True}})
        with patch.object(
            sentry_sdk, "is_initialized", return_value=False, create=True
        ):
            assert get_sentry_status() == (False, "Not initialized")

    def test_enabled(self, mw_mock):
        config_manager.write_config({"settings": {"error_reporting_enabled": True}})
        with patch.object(sentry_sdk, "is_initialized", return_value=True, create=True):
            assert get_sentry_status() == (True, "Enabled")


class TestMediaCaptureHelpers:
    def test_capture_media_exception_noop_when_disabled(self, mw_mock):
        config_manager.write_config({"settings": {"error_reporting_enabled": False}})
        with patch.object(sentry_sdk, "capture_exception") as mock_cap:
            capture_media_exception(RuntimeError("boom"))
        mock_cap.assert_not_called()

    def test_capture_media_exception_uses_new_scope(self, mw_mock):
        config_manager.write_config({"settings": {"error_reporting_enabled": True}})
        mock_scope = MagicMock()
        scope_cm = MagicMock()
        scope_cm.__enter__.return_value = mock_scope
        scope_cm.__exit__.return_value = False
        err = RuntimeError("boom")
        with (
            patch.object(sentry_sdk, "is_initialized", return_value=True, create=True),
            patch.object(
                sentry_sdk, "new_scope", return_value=scope_cm, create=True
            ) as mock_new_scope,
            patch.object(sentry_sdk, "push_scope", create=True) as mock_push_scope,
            patch.object(sentry_sdk, "capture_exception") as mock_cap,
        ):
            capture_media_exception(err, context={"filename": "secret.jpg"})

        mock_new_scope.assert_called_once_with()
        mock_push_scope.assert_not_called()
        mock_scope.set_tag.assert_any_call("component", "media")
        mock_cap.assert_called_once_with(err)

    def test_capture_media_message_noop_when_disabled(self, mw_mock):
        config_manager.write_config({"settings": {"error_reporting_enabled": False}})
        with patch.object(sentry_sdk, "capture_message") as mock_cap:
            capture_media_message("hello")
        mock_cap.assert_not_called()

    def test_capture_media_message_uses_new_scope(self, mw_mock):
        config_manager.write_config({"settings": {"error_reporting_enabled": True}})
        mock_scope = MagicMock()
        scope_cm = MagicMock()
        scope_cm.__enter__.return_value = mock_scope
        scope_cm.__exit__.return_value = False
        with (
            patch.object(sentry_sdk, "is_initialized", return_value=True, create=True),
            patch.object(
                sentry_sdk, "new_scope", return_value=scope_cm, create=True
            ) as mock_new_scope,
            patch.object(sentry_sdk, "push_scope", create=True) as mock_push_scope,
            patch.object(sentry_sdk, "capture_message") as mock_cap,
        ):
            capture_media_message("hello", level="warning")

        mock_new_scope.assert_called_once_with()
        mock_push_scope.assert_not_called()
        mock_scope.set_level.assert_called_once_with("warning")
        mock_cap.assert_called_once_with("hello", level="warning")


class TestSentryScrubbingAndFiltering:
    def test_scrub_redacts_bearer_url_creds_home_paths_and_sensitive_keys(self):
        payload = {
            "authorization": "secret-tok",
            "msg": (
                "Authorization: Bearer abc.def.ghi "
                "https://user:pass@example.com/p "
                "C:\\Users\\Alice\\AppData\\Local "
                "/home/bob/notes "
                "/Users/carol/Library"
            ),
            "nested": ("Bearer topsecret", "safe"),
        }
        scrubbed = sentry_integration._scrub(payload)
        assert scrubbed["authorization"] == "[redacted]"
        assert "abc.def.ghi" not in scrubbed["msg"]
        assert "Bearer [redacted]" in scrubbed["msg"]
        assert "user:pass" not in scrubbed["msg"]
        assert "[redacted]@example.com" in scrubbed["msg"]
        assert "Alice" not in scrubbed["msg"]
        assert "bob" not in scrubbed["msg"]
        assert "carol" not in scrubbed["msg"]
        assert "[user]" in scrubbed["msg"]
        assert scrubbed["nested"][0] == "Bearer [redacted]"
        assert scrubbed["nested"][1] == "safe"

    def test_sanitize_media_value_hashes_paths_and_strips_url_details(self):
        fn_res = sentry_integration._sanitize_media_value("filename", "secret.png")
        assert (
            isinstance(fn_res, str)
            and fn_res.startswith("hash:")
            and "secret" not in fn_res
        )
        list_res = sentry_integration._sanitize_media_value("filenames", ["a.png", 123])
        assert list_res[0].startswith("hash:") and list_res[1] == "[filtered]"
        hash_res = sentry_integration._sanitize_media_value("deck_hash", "abc123")
        assert hash_res.startswith("hash:") and "abc123" not in hash_res
        url_res = sentry_integration._sanitize_media_value(
            "download_url", "https://cdn.example.com:8443/private/img.png?sig=secret"
        )
        assert url_res["scheme"] == "https"
        assert url_res["host"] == "cdn.example.com"
        assert url_res["port"] == 8443
        assert url_res["path_hash"].startswith("hash:")
        assert "sig" not in str(url_res)

    def test_event_has_our_frame_enforces_root_boundary_against_sibling_prefix(self):
        addon_root = os.path.normpath("/addons/ankicollab")
        sibling_event = {
            "exception": {
                "values": [
                    {
                        "stacktrace": {
                            "frames": [
                                {
                                    "abs_path": os.path.normpath(
                                        "/addons/ankicollab_other/mod.py"
                                    ),
                                    "module": "other",
                                }
                            ]
                        }
                    }
                ]
            }
        }
        our_event = {
            "threads": {
                "values": [
                    {
                        "stacktrace": {
                            "frames": [
                                {
                                    "abs_path": os.path.normpath(
                                        "/addons/ankicollab/hooks.py"
                                    ),
                                    "module": "hooks",
                                }
                            ]
                        }
                    }
                ]
            }
        }
        assert (
            sentry_integration._event_has_our_frame(sibling_event, addon_root) is False
        )
        assert sentry_integration._event_has_our_frame(our_event, addon_root) is True

    def test_before_send_drops_foreign_events_and_strips_pii(self):
        addon_root = os.path.normpath("/addons/ankicollab")
        before_send = sentry_integration._before_send_factory(addon_root)

        foreign = {
            "exception": {
                "values": [{"stacktrace": {"frames": [{"abs_path": "/other/a.py"}]}}]
            }
        }
        assert before_send(foreign, {}) is None

        ours = {
            "exception": {
                "values": [
                    {
                        "stacktrace": {
                            "frames": [
                                {
                                    "abs_path": os.path.normpath(
                                        "/addons/ankicollab/menu.py"
                                    )
                                }
                            ]
                        }
                    }
                ]
            },
            "modules": {"a": "1"},
            "user": {"id": "1"},
            "request": {"url": "x"},
            "server_name": "my-laptop",
            "contexts": {
                "device": {"name": "pc"},
                "os": {
                    "ip_address": "1.2.3.4",
                    "REMOTE_ADDR": "1.2.3.4",
                    "name": "Win",
                },
            },
            "message": "Bearer secret_tok",
        }
        cleaned = before_send(ours, {})
        assert cleaned is not None
        assert "modules" not in cleaned
        assert "user" not in cleaned
        assert "request" not in cleaned
        assert "server_name" not in cleaned
        assert "device" not in cleaned["contexts"]
        assert "ip_address" not in cleaned["contexts"]["os"]
        assert "REMOTE_ADDR" not in cleaned["contexts"]["os"]
        assert cleaned["contexts"]["os"]["name"] == "Win"
        assert cleaned["message"] == "Bearer [redacted]"

    def test_before_breadcrumb_filters_origin_and_scrubs_message_and_data(self):
        addon_root = os.path.normpath("/addons/ankicollab")
        before_crumb = sentry_integration._before_breadcrumb_factory(addon_root)

        assert before_crumb({"category": "http", "message": "x"}, {}) is None

        foreign_rec = logging.LogRecord(
            "x", logging.INFO, "/other_addon/x.py", 1, "m", (), None
        )
        assert before_crumb({"message": "m"}, {"log_record": foreign_rec}) is None

        our_rec = logging.LogRecord(
            "x",
            logging.INFO,
            os.path.normpath("/addons/ankicollab/import_manager.py"),
            10,
            "m",
            (),
            None,
        )
        crumb = {
            "message": "Authorization: Bearer mytok C:\\Users\\Alice\\file",
            "data": {"token": "abc", "url": "https://u:p@host/x"},
        }
        res = before_crumb(crumb, {"log_record": our_rec})
        assert res is not None
        assert "mytok" not in res["message"]
        assert "Alice" not in res["message"]
        assert res["data"]["token"] == "[redacted]"
        assert "u:p" not in res["data"]["url"]
