"""Tests for impact.py: the formatting helpers, the never-raise fetch contract and the nudge gate."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

import config_manager
import impact


def make_stats(**overrides):
    """A minimal API payload shaped like GET /GetMyImpactStats."""
    stats = {
        "generated_at": "2026-10-08T21:15:00+00:00",
        "tracking_since": None,
        "totals": {
            "submitted": 42,
            "accepted": 30,
            "declined": 7,
            "pending": 3,
            "unrecorded": 2,
            "reviewed": 37,
            "acceptance_rate": 0.81,
            "reach": 2310,
            "decks_contributed_to": 3,
        },
        "milestone": {
            "accepted": 30,
            "current": {"threshold": 25, "name": "Core Contributor"},
            "next": {"threshold": 50, "name": "Deck Steward"},
            "progress_to_next": 0.2,
            "remaining_to_next": 20,
        },
        "latest_accepted": {
            "deck_name": "Anatomy",
            "commit_id": 12345,
            "accepted_at": "2026-10-06T09:12:00+00:00",
            "accepted_by": "maintainer_name",
        },
        "decks": [
            {
                "deck_hash": "abc",
                "deck_name": "Anatomy",
                "subscribed_at": "2026-06-06T10:00:00+00:00",
                "subscribed_days": 124,
                "community": {
                    "subscribers": 210,
                    "net_subscribers_30d": 12,
                    "accepted_30d": 37,
                    "tracking_since": "2026-10-08",
                },
                "mine": {
                    "submitted": 12,
                    "accepted": 9,
                    "declined": 2,
                    "pending": 1,
                    "unrecorded": 0,
                    "reviewed": 11,
                    "acceptance_rate": 0.818,
                    "reach": 1890,
                },
            }
        ],
    }
    stats.update(overrides)
    return stats


class TestShouldShowNudge:
    NOW = datetime(2026, 10, 8, 21, 0, tzinfo=timezone.utc)

    def test_disabled_never_shows(self):
        assert impact.should_show_nudge(False, self.NOW, None) is False

    def test_first_time_shows(self):
        assert impact.should_show_nudge(True, self.NOW, None) is True

    def test_not_twice_in_one_day(self):
        an_hour_ago = (self.NOW - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
        assert impact.should_show_nudge(True, self.NOW, an_hour_ago) is False

    def test_shows_again_after_a_day(self):
        two_days_ago = (self.NOW - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S")
        assert impact.should_show_nudge(True, self.NOW, two_days_ago) is True

    def test_exactly_one_day_counts_as_due(self):
        a_day_ago = (self.NOW - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
        assert impact.should_show_nudge(True, self.NOW, a_day_ago) is True

    def test_an_iso_timestamp_is_understood(self):
        two_days_ago = (self.NOW - timedelta(days=2)).isoformat()
        assert impact.should_show_nudge(True, self.NOW, two_days_ago) is True

    def test_an_unreadable_timestamp_does_not_silence_the_feature_forever(self):
        assert impact.should_show_nudge(True, self.NOW, "not a timestamp") is True


class TestFetchImpact:
    @staticmethod
    def _response(status_code, payload=None, json_error=None):
        response = MagicMock()
        response.status_code = status_code
        if json_error is not None:
            response.json.side_effect = json_error
        else:
            response.json.return_value = payload
        return response

    def test_returns_the_payload_on_success(self):
        payload = make_stats()
        with patch.object(
            impact.api_client, "get", return_value=self._response(200, payload)
        ) as get:
            assert impact.fetch_impact() == payload
        assert get.call_args.kwargs["auth"] is True

    def test_a_missing_endpoint_is_not_an_error(self):
        with patch.object(impact.api_client, "get", return_value=self._response(404)):
            assert impact.fetch_impact() is None

    def test_other_error_statuses_return_none(self):
        with patch.object(impact.api_client, "get", return_value=self._response(500)):
            assert impact.fetch_impact() is None

    def test_invalid_json_returns_none(self):
        with patch.object(
            impact.api_client,
            "get",
            return_value=self._response(200, json_error=ValueError("bad json")),
        ):
            assert impact.fetch_impact() is None

    def test_unexpected_shapes_return_none(self):
        with patch.object(
            impact.api_client,
            "get",
            return_value=self._response(200, ["not", "a", "dict"]),
        ):
            assert impact.fetch_impact() is None

    def test_a_network_failure_never_raises(self):
        with patch.object(
            impact.api_client, "get", side_effect=RuntimeError("offline")
        ):
            assert impact.fetch_impact() is None


class TestMaybeShowNudge:
    def _config(self, **settings):
        config_manager.write_config({"settings": dict(settings)})

    def test_nothing_happens_when_logged_out(self):
        self._config(impact_nudge_enabled=True, last_impact_nudge="")
        with (
            patch.object(impact.auth_manager, "is_logged_in", return_value=False),
            patch.object(impact, "tooltip") as tooltip,
            patch.object(impact, "_fetch_in_background") as fetch,
        ):
            impact.maybe_show_nudge()
        tooltip.assert_not_called()
        fetch.assert_not_called()

    def test_disabled_by_config(self):
        self._config(impact_nudge_enabled=False, last_impact_nudge="")
        with (
            patch.object(impact.auth_manager, "is_logged_in", return_value=True),
            patch.object(impact, "tooltip") as tooltip,
            patch.object(impact, "_fetch_in_background") as fetch,
        ):
            impact.maybe_show_nudge()
        tooltip.assert_not_called()
        fetch.assert_not_called()

    def test_shows_once_after_a_delay_and_stays_quiet_afterwards(self):
        self._config(impact_nudge_enabled=True, last_impact_nudge="")
        with (
            patch.object(impact.auth_manager, "is_logged_in", return_value=True),
            patch.object(
                impact,
                "_fetch_in_background",
                side_effect=lambda on_done: on_done(make_stats()),
            ),
            patch.object(impact, "tooltip") as tooltip,
            patch.object(impact.QTimer, "singleShot") as single_shot,
        ):
            impact.maybe_show_nudge()

            single_shot.assert_called_once()
            delay, callback = single_shot.call_args.args
            assert delay == impact.NUDGE_DELAY_MS
            tooltip.assert_not_called()

            # The callback is what shows the tooltip, so it must run inside this patch context.
            callback()
            tooltip.assert_called_once()
            assert "2,310" in tooltip.call_args.args[0]

        with (
            patch.object(impact.auth_manager, "is_logged_in", return_value=True),
            patch.object(impact, "tooltip") as tooltip2,
            patch.object(impact, "_fetch_in_background") as fetch2,
            patch.object(impact.QTimer, "singleShot") as single_shot2,
        ):
            impact.maybe_show_nudge()
        tooltip2.assert_not_called()
        single_shot2.assert_not_called()
        fetch2.assert_not_called()

    def test_the_timestamp_is_written_without_baking_in_shipped_defaults(self):
        # The stored config must be written back, not the merged view.
        config_manager.write_config({"settings": {"pull_on_startup": True}})
        with (
            patch.object(impact.auth_manager, "is_logged_in", return_value=True),
            patch.object(impact, "_fetch_in_background"),
            patch.object(impact.QTimer, "singleShot"),
            patch.object(impact.config_manager, "set_value") as set_value,
            patch.object(impact.config_manager, "write_config") as write_config,
        ):
            impact.maybe_show_nudge()

        write_config.assert_not_called()
        set_value.assert_called_once()
        key, value = set_value.call_args.args
        assert key == "settings"
        # The user's own stored setting survives, and the timestamp was added.
        assert value["pull_on_startup"] is True
        assert value[impact.NUDGE_TIMESTAMP_KEY]
        assert set(value) == {"pull_on_startup", impact.NUDGE_TIMESTAMP_KEY}

    def test_the_sync_path_never_fetches_on_the_main_thread(self):
        # `maybe_show_nudge` runs inside a finished sync's callback, on the UI thread. A direct
        # `fetch_impact()` there froze Anki for up to the request timeout, on every sync, for
        # anyone with no reach yet (the nudge produces no line, so the daily gate never closed).
        self._config(impact_nudge_enabled=True, last_impact_nudge="")
        with (
            patch.object(impact.auth_manager, "is_logged_in", return_value=True),
            patch.object(impact, "fetch_impact") as blocking,
            patch.object(impact, "_fetch_in_background") as background,
        ):
            impact.maybe_show_nudge()

        blocking.assert_not_called()
        background.assert_called_once()

    def test_the_gate_closes_even_when_there_is_nothing_to_say(self):
        # Otherwise a user with no reach pays a fetch on every single sync, forever.
        self._config(impact_nudge_enabled=True, last_impact_nudge="")
        stats = make_stats()
        stats["totals"]["reach"] = 0
        with (
            patch.object(impact.auth_manager, "is_logged_in", return_value=True),
            patch.object(
                impact,
                "_fetch_in_background",
                side_effect=lambda on_done: on_done(stats),
            ),
            patch.object(impact, "tooltip") as tooltip,
            patch.object(impact.config_manager, "set_value") as set_value,
        ):
            impact.maybe_show_nudge()
        tooltip.assert_not_called()
        assert set_value.call_args.args[1][impact.NUDGE_TIMESTAMP_KEY]

    def test_a_failing_fetch_is_silent(self):
        self._config(impact_nudge_enabled=True, last_impact_nudge="")
        with (
            patch.object(impact.auth_manager, "is_logged_in", return_value=True),
            patch.object(
                impact,
                "_fetch_in_background",
                side_effect=lambda on_done: on_done(None),
            ),
            patch.object(impact, "tooltip") as tooltip,
        ):
            impact.maybe_show_nudge()
        tooltip.assert_not_called()

    def test_it_never_raises_even_if_config_explodes(self):
        with (
            patch.object(
                impact.config_manager, "get_config", side_effect=RuntimeError("boom")
            ),
            patch.object(impact, "tooltip") as tooltip,
        ):
            impact.maybe_show_nudge()
        tooltip.assert_not_called()


class TestBackgroundNudgeFetch:
    def test_a_failed_background_fetch_does_not_show_an_error_dialog(self):
        with (
            patch("aqt.operations.QueryOp") as query_op,
            patch("anki.utils.point_version", return_value=250000),
        ):
            impact._fetch_in_background(lambda stats: None)

            failure = query_op.return_value.failure.call_args.args[0]
            # Must not raise (QueryOp would otherwise show the exception popup).
            failure(RuntimeError("network down"))

        started = (
            query_op.return_value.failure.return_value.without_collection.return_value
        )
        started.run_in_background.assert_called_once()
