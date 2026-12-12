"""Tests for downloading and unpacking a deck's cache archive.

``import_manager._subscription_from_manifest`` is the resumable downloader that
turns a manifest plus an archive into a subscription payload.  It runs on the
user's connection, so the failures worth testing are the ones that could
silently produce a truncated or corrupt deck: a partial transfer that is
treated as complete, a retry storm, an archive that grows past the size cap, a
cancellation that is ignored, or a temp file left behind.

Everything here asserts transfer and unpacking behaviour — never log text or
progress wording.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import zipfile
from unittest.mock import MagicMock, patch

import pytest
import requests

import import_manager
from import_manager import (
    MAX_DOWNLOAD_ATTEMPTS,
    CacheArchiveRefreshError,
    CacheBootstrapError,
    _resolve_cache_bootstrap_entries,
    _subscription_from_manifest,
)
from utils import OperationAbortedError

# ──────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────


class _FakeResponse:
    """Minimal stand-in for a streamed ``requests`` response."""

    def __init__(self, body=b"", status_code=200, headers=None):
        self.body = body
        self.status_code = status_code
        self.headers = dict(headers or {})
        self.closed = False

    def iter_content(self, chunk_size=1):
        for start in range(0, len(self.body), chunk_size):
            yield self.body[start : start + chunk_size]

    def close(self):
        self.closed = True

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"HTTP {self.status_code}")


def _make_zip(deck_payload=None, media=None, compression=None, target_size=None):
    if deck_payload is None:
        deck_payload = {"deck": {"name": "Remote"}, "meta": 1}
    deck_bytes = json.dumps(deck_payload).encode("utf-8")
    if compression == "gzip":
        deck_bytes = gzip.compress(deck_bytes)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("deck.json", deck_bytes)
        for name, payload in (media or {}).items():
            zf.writestr(name, payload)

    base = buf.getvalue()
    if target_size and target_size > len(base):
        with zipfile.ZipFile(buf, "a") as zf:
            zf.comment = b"p" * (target_size - len(base))
        assert len(buf.getvalue()) == target_size
    return buf.getvalue()


def _manifest(path="deck.json", compression=None, media=None, updated="2025-05-05"):
    return {
        "deck_data": {"path": path, "compression": compression},
        "media": media if media is not None else {},
        "source_last_update": updated,
    }


def _run_manifest(mw_mock, responses, manifest=None, archive_url="http://x/a"):
    """Drive ``_subscription_from_manifest`` with a mocked session."""
    session = MagicMock(name="session")
    if isinstance(responses, list):
        session.get.side_effect = responses
    else:
        session.get.return_value = responses

    created = []
    real_named = import_manager.tempfile.NamedTemporaryFile

    def _factory(*args, **kwargs):
        handle = real_named(*args, **kwargs)
        created.append(handle.name)
        return handle

    with (
        patch.object(
            import_manager.api_client, "session_with_retries", return_value=session
        ),
        patch("import_manager.tempfile.NamedTemporaryFile", side_effect=_factory),
    ):
        result = _subscription_from_manifest(
            "deck-hash", manifest if manifest is not None else _manifest(), archive_url
        )
    return result, session, created


def _ok(body, status_code=200):
    return _FakeResponse(
        body, status_code=status_code, headers={"Content-Length": str(len(body))}
    )


# ──────────────────────────────────────────────────────────────────────
# Validation
# ──────────────────────────────────────────────────────────────────────


class TestManifestValidation:
    @pytest.mark.parametrize("archive_url", [None, ""])
    def test_a_manifest_without_an_archive_url_is_rejected(self, mw_mock, archive_url):
        with pytest.raises(CacheBootstrapError):
            _subscription_from_manifest("h", _manifest(), archive_url)

    def test_a_manifest_without_a_deck_path_is_rejected(self, mw_mock):
        body = _make_zip()
        with pytest.raises(CacheBootstrapError):
            _run_manifest(mw_mock, _ok(body), manifest=_manifest(path=None))

    def test_a_deck_path_missing_from_the_archive_is_rejected(self, mw_mock):
        body = _make_zip()
        with pytest.raises(CacheBootstrapError):
            _run_manifest(mw_mock, _ok(body), manifest=_manifest(path="other.json"))

    def test_an_unsupported_compression_is_rejected(self, mw_mock):
        body = _make_zip()
        with pytest.raises(CacheBootstrapError):
            _run_manifest(mw_mock, _ok(body), manifest=_manifest(compression="lzma"))

    def test_a_corrupt_compressed_deck_is_rejected(self, mw_mock):
        body = _make_zip()  # not actually gzip
        with pytest.raises(CacheBootstrapError):
            _run_manifest(mw_mock, _ok(body), manifest=_manifest(compression="gzip"))

    def test_a_deck_that_is_not_json_is_rejected(self, mw_mock):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("deck.json", b"\xff\xfe not json")
        body = buf.getvalue()
        with pytest.raises(CacheBootstrapError):
            _run_manifest(mw_mock, _ok(body))

    def test_a_deck_payload_without_the_deck_field_is_rejected(self, mw_mock):
        body = _make_zip(deck_payload={"other": 1})
        with pytest.raises(CacheBootstrapError):
            _run_manifest(mw_mock, _ok(body))


# ──────────────────────────────────────────────────────────────────────
# Successful unpacking
# ──────────────────────────────────────────────────────────────────────


class TestManifestUnpacking:
    def test_a_plain_deck_is_returned_with_its_modification_time(self, mw_mock):
        payload = {"deck": {"name": "Remote"}, "meta": 1}
        body = _make_zip(deck_payload=payload)

        result, _session, created = _run_manifest(mw_mock, _ok(body))

        assert result["deck"] == {"name": "Remote"}
        assert result["meta"] == 1
        assert result["deck_last_modified"] == "2025-05-05"
        # The temporary download file never survives the call.
        assert created and not os.path.exists(created[0])

    def test_a_missing_modification_time_is_not_invented(self, mw_mock):
        body = _make_zip()
        result, _s, _c = _run_manifest(
            mw_mock, _ok(body), manifest=_manifest(updated=None)
        )
        assert "deck_last_modified" not in result

    @pytest.mark.parametrize("compression", ["gzip", "gz", "GZIP", "Gz"])
    def test_a_compressed_deck_is_decompressed(self, mw_mock, compression):
        body = _make_zip(deck_payload={"deck": {"name": "Zipped"}}, compression="gzip")
        result, _s, _c = _run_manifest(
            mw_mock, _ok(body), manifest=_manifest(compression=compression)
        )
        assert result["deck"] == {"name": "Zipped"}

    @pytest.mark.parametrize("compression", ["", "none", None])
    def test_an_uncompressed_deck_is_accepted(self, mw_mock, compression):
        body = _make_zip()
        result, _s, _c = _run_manifest(
            mw_mock, _ok(body), manifest=_manifest(compression=compression)
        )
        assert result["deck"] == {"name": "Remote"}

    def test_the_archive_is_streamed_and_closed(self, mw_mock):
        body = _make_zip()
        resp = _ok(body)
        _result, session, _created = _run_manifest(mw_mock, resp)

        assert session.get.call_args.args[0] == "http://x/a"
        assert session.get.call_args.kwargs["stream"] is True
        assert session.get.call_args.kwargs["headers"] == {}
        assert resp.closed is True

    def test_media_files_land_in_the_media_folder(self, mw_mock, tmp_path):
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        mw_mock.col.media.dir.return_value = str(media_dir)
        body = _make_zip(media={"media/img.png": b"png"})

        _run_manifest(
            mw_mock, _ok(body), manifest=_manifest(media={"path_prefix": "media/"})
        )

        assert (media_dir / "img.png").read_bytes() == b"png"

    @pytest.mark.parametrize("prefix", ["media/", "/media", "/media/"])
    def test_a_media_prefix_is_normalised(self, mw_mock, tmp_path, prefix):
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        mw_mock.col.media.dir.return_value = str(media_dir)
        body = _make_zip(media={"media/img.png": b"png", "other/skip.png": b"png"})

        _run_manifest(
            mw_mock, _ok(body), manifest=_manifest(media={"path_prefix": prefix})
        )

        assert (media_dir / "img.png").exists()
        assert not (media_dir / "skip.png").exists()

    def test_a_root_prefix_keeps_the_archive_layout(self, mw_mock, tmp_path):
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        mw_mock.col.media.dir.return_value = str(media_dir)
        body = _make_zip(
            media={"a.png": b"a", "__MACOSX/._a.png": b"junk", "sub/b.png": b"b"}
        )

        _run_manifest(
            mw_mock, _ok(body), manifest=_manifest(media={"path_prefix": "/"})
        )

        assert (media_dir / "a.png").exists()
        assert (media_dir / "sub" / "b.png").exists()
        # macOS resource forks are not media.
        assert not (media_dir / "__MACOSX").exists()

    def test_missing_media_metadata_skips_extraction(self, mw_mock, tmp_path):
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        mw_mock.col.media.dir.return_value = str(media_dir)
        body = _make_zip(media={"a.png": b"a"})
        manifest = _manifest()
        del manifest["media"]

        _run_manifest(mw_mock, _ok(body), manifest=manifest)

        assert not (media_dir / "a.png").exists()


# ──────────────────────────────────────────────────────────────────────
# The download state machine
# ──────────────────────────────────────────────────────────────────────


class TestDownloadFailures:
    def test_rejected_credentials_ask_for_a_fresh_archive_url(self, mw_mock):
        for status in (401, 403):
            with pytest.raises(CacheArchiveRefreshError):
                _run_manifest(mw_mock, _FakeResponse(b"", status_code=status))

    def test_a_server_error_is_not_treated_as_an_expired_url(self, mw_mock):
        with pytest.raises(CacheBootstrapError):
            _run_manifest(mw_mock, _FakeResponse(b"", status_code=500))

    def test_retries_are_exhausted_before_giving_up(self, mw_mock):
        full = _make_zip()
        truncated = _FakeResponse(
            full[:5], status_code=206, headers={"Content-Length": str(len(full))}
        )

        with pytest.raises(CacheBootstrapError):
            _run_manifest(mw_mock, [truncated] * MAX_DOWNLOAD_ATTEMPTS)

    def test_a_short_transfer_is_never_reported_as_complete(self, mw_mock):
        """A body shorter than Content-Length must not be unpacked."""
        full = _make_zip()
        truncated = _FakeResponse(
            full[:5], status_code=206, headers={"Content-Length": str(len(full))}
        )
        with pytest.raises(CacheBootstrapError):
            _run_manifest(mw_mock, truncated)

    def test_a_total_from_content_range_is_enforced(self, mw_mock):
        body = _make_zip()
        size = len(body)
        resp = _FakeResponse(
            body,
            status_code=206,
            headers={
                "Content-Length": str(size),
                "Content-Range": f"bytes 0-{size - 1}/{size * 5}",
            },
        )
        with pytest.raises(CacheBootstrapError):
            _run_manifest(mw_mock, [resp] * MAX_DOWNLOAD_ATTEMPTS)

    def test_a_declared_oversized_archive_is_rejected_up_front(self, mw_mock):
        body = _make_zip()
        resp = _FakeResponse(
            body,
            headers={"Content-Length": str(import_manager.MAX_ARCHIVE_BYTES + 1)},
        )
        with pytest.raises(CacheBootstrapError):
            _run_manifest(mw_mock, resp)

    def test_an_undeclared_oversized_stream_is_rejected(self, mw_mock):
        body = _make_zip()
        resp = _FakeResponse(body)  # no Content-Length at all
        with patch("import_manager.MAX_ARCHIVE_BYTES", 10):
            with pytest.raises(CacheBootstrapError):
                _run_manifest(mw_mock, resp)

    def test_a_nonsense_content_length_is_ignored(self, mw_mock):
        body = _make_zip()
        resp = _FakeResponse(body, headers={"Content-Length": "not-a-number"})
        result, _s, _c = _run_manifest(mw_mock, resp)
        assert result["deck"] == {"name": "Remote"}

    def test_a_failed_download_leaves_no_temp_file_behind(self, mw_mock):
        resp = _FakeResponse(b"", status_code=500)
        created = []
        real_named = import_manager.tempfile.NamedTemporaryFile

        def _factory(*args, **kwargs):
            handle = real_named(*args, **kwargs)
            created.append(handle.name)
            return handle

        session = MagicMock()
        session.get.return_value = resp
        with (
            patch.object(
                import_manager.api_client, "session_with_retries", return_value=session
            ),
            patch("import_manager.tempfile.NamedTemporaryFile", side_effect=_factory),
        ):
            with pytest.raises(CacheBootstrapError):
                _subscription_from_manifest("h", _manifest(), "http://x/a")

        assert created and not os.path.exists(created[0])

    def test_cancellation_aborts_the_download(self, mw_mock):
        body = _make_zip()
        mw_mock.progress.want_cancel.return_value = True
        with pytest.raises(OperationAbortedError):
            _run_manifest(mw_mock, _ok(body))

    def test_a_missing_progress_object_does_not_break_the_download(self, mw_mock):
        body = _make_zip()
        with patch.object(
            import_manager.aqt, "mw", MagicMock(progress=None, taskman=mw_mock.taskman)
        ):
            result, _s, _c = _run_manifest(mw_mock, _ok(body))
        assert result["deck"] == {"name": "Remote"}

    def test_download_enforces_tls_verification(self, mw_mock):
        body = _make_zip()
        _result, session, _created = _run_manifest(
            mw_mock, _ok(body), archive_url="https://example.com/a.zip"
        )
        assert session.get.call_args.kwargs.get("verify") is True

    def test_exact_max_archive_bytes_succeeds_while_plus_one_fails(
        self, mw_mock, monkeypatch
    ):
        body = _make_zip()
        monkeypatch.setattr(import_manager, "MAX_ARCHIVE_BYTES", len(body))
        res, _s, _c = _run_manifest(
            mw_mock,
            _FakeResponse(body, status_code=200, headers={}),
        )
        assert res["deck"] == {"name": "Remote"}

        monkeypatch.setattr(import_manager, "MAX_ARCHIVE_BYTES", len(body) - 1)
        with pytest.raises(CacheBootstrapError):
            _run_manifest(
                mw_mock,
                _FakeResponse(body, status_code=200, headers={}),
            )

    def test_corrupt_zip_archive_raises_cache_bootstrap_error(self, mw_mock):
        with pytest.raises(CacheBootstrapError):
            _run_manifest(mw_mock, _ok(b"not-a-valid-zip-file"))


class TestDownloadResume:
    def test_an_expired_range_is_retried_from_scratch(self, mw_mock):
        body = _make_zip()
        rejected = _FakeResponse(b"", status_code=416)
        retry = _ok(body)

        result, session, _created = _run_manifest(mw_mock, [rejected, retry])

        assert result["deck"] == {"name": "Remote"}
        assert session.get.call_count == 2
        assert session.get.call_args_list[0].kwargs["headers"] == {}

    def test_a_truncated_transfer_is_resumed_with_a_range_request(self, mw_mock):
        full = _make_zip()
        half = len(full) // 2
        first = _FakeResponse(
            full[:half], status_code=206, headers={"Content-Length": str(len(full))}
        )
        second = _FakeResponse(
            full[half:],
            status_code=206,
            headers={
                "Content-Length": str(len(full)),
                "Content-Range": f"bytes {half}-{len(full) - 1}/{len(full)}",
            },
        )

        result, session, _created = _run_manifest(mw_mock, [first, second])

        assert result["deck"] == {"name": "Remote"}
        assert session.get.call_args_list[1].kwargs["headers"] == {
            "Range": f"bytes={half}-"
        }

    def test_a_server_that_ignores_ranges_still_completes(self, mw_mock):
        full = _make_zip()
        half = len(full) // 2
        first = _FakeResponse(
            full[:half], status_code=206, headers={"Content-Length": str(len(full))}
        )
        ignored = _FakeResponse(full, status_code=200)

        result, session, _created = _run_manifest(mw_mock, [first, ignored])

        assert result["deck"] == {"name": "Remote"}
        assert session.get.call_count == 2

    def test_a_server_that_always_ignores_ranges_is_abandoned(self, mw_mock):
        full = _make_zip()
        truncated = _FakeResponse(
            full[:5], status_code=200, headers={"Content-Length": str(len(full))}
        )
        with pytest.raises(CacheBootstrapError):
            _run_manifest(mw_mock, [truncated] * MAX_DOWNLOAD_ATTEMPTS)

    def test_cache_archive_refresh_is_not_retried(self, mw_mock):
        session = MagicMock()
        session.get.side_effect = [
            requests.RequestException("transient"),
            _FakeResponse(status_code=401),
        ]
        with patch.object(
            import_manager.api_client, "session_with_retries", return_value=session
        ):
            with pytest.raises(CacheArchiveRefreshError):
                _subscription_from_manifest(
                    "h1", {"deck_data": {}, "media": {}}, "http://x/a.zip"
                )
        assert session.get.call_count == 2

    def test_transient_failure_then_success(self, mw_mock):
        body = _make_zip({"deck": {"name": "Recovered"}, "meta": 1})
        session = MagicMock()
        session.get.side_effect = [
            requests.RequestException("transient"),
            _ok(body),
        ]
        with patch.object(
            import_manager.api_client, "session_with_retries", return_value=session
        ):
            sub = _subscription_from_manifest("h1", _manifest(), "http://x/a.zip")
        assert sub["deck"]["name"] == "Recovered"
        assert session.get.call_count == 2

    def test_repeated_416_across_all_attempts_fails(self, mw_mock):
        body = _make_zip(target_size=400)
        partial = _FakeResponse(
            body[:100],
            status_code=200,
            headers={"Content-Length": str(len(body))},
        )
        range_416 = _FakeResponse(b"", status_code=416, headers={})
        responses = [partial] + [range_416] * (MAX_DOWNLOAD_ATTEMPTS + 1)
        with pytest.raises(CacheBootstrapError):
            _run_manifest(mw_mock, responses)

    def test_206_misaligned_content_range_raises(self, mw_mock):
        body = _make_zip(target_size=400)
        partial = _FakeResponse(
            body[:100],
            status_code=200,
            headers={"Content-Length": str(len(body))},
        )
        misaligned = _FakeResponse(
            body[50:],
            status_code=206,
            headers={"Content-Range": f"bytes 50-{len(body) - 1}/{len(body)}"},
        )
        with pytest.raises(CacheBootstrapError):
            _run_manifest(mw_mock, [partial, misaligned])

    def test_ignored_range_header_limit_boundary(self, mw_mock):
        body = _make_zip(target_size=400)
        partial1 = _FakeResponse(
            body[:100],
            status_code=200,
            headers={"Content-Length": str(len(body))},
        )
        partial2 = _FakeResponse(
            body[:100],
            status_code=200,
            headers={"Content-Length": str(len(body))},
        )
        full_200 = _ok(body)
        sub, _s, _c = _run_manifest(mw_mock, [partial1, partial2, full_200])
        assert sub["deck"] == {"name": "Remote"}

        partial3 = _FakeResponse(
            body[:100],
            status_code=200,
            headers={"Content-Length": str(len(body))},
        )
        with pytest.raises(CacheBootstrapError):
            _run_manifest(mw_mock, [partial1, partial2, partial3, full_200])


class _RangeAwareSession:
    """Fake requests.Session that honors Range headers and can break mid-body."""

    def __init__(self, content: bytes, break_on=None, honor_range=None):
        self.content = content
        self.break_on = dict(break_on or {})
        self.honor_range = dict(honor_range or {})
        self.attempt = 0
        self.range_headers = []

    def get(self, url, headers=None, **kwargs):
        self.attempt += 1
        req_headers = dict(headers or {})
        range_val = req_headers.get("Range")
        self.range_headers.append(range_val)

        start = 0
        if range_val and range_val.startswith("bytes="):
            start = int(range_val[len("bytes=") :].split("-")[0])

        honors = self.honor_range.get(self.attempt, True)
        if honors and start > 0:
            body = self.content[start:]
            resp = _FakeResponse(
                body,
                status_code=206,
                headers={
                    "Content-Range": f"bytes {start}-{len(self.content) - 1}/{len(self.content)}"
                },
            )
        else:
            body = self.content
            resp = _FakeResponse(
                body,
                status_code=200,
                headers={"Content-Length": str(len(self.content))},
            )

        yield_amount = self.break_on.get(self.attempt)
        if yield_amount is not None and 0 < yield_amount < len(body):
            inner = resp

            class _Interruptible(_FakeResponse):
                def __init__(self):
                    super().__init__(
                        b"", status_code=inner.status_code, headers=inner.headers
                    )

                def iter_content(self, chunk_size=1024):
                    yielded = 0
                    for chunk in inner.iter_content(chunk_size=chunk_size):
                        remaining = yield_amount - yielded
                        if len(chunk) >= remaining:
                            if remaining > 0:
                                yield chunk[:remaining]
                            raise requests.ConnectionError("simulated interruption")
                        yield chunk
                        yielded += len(chunk)
                    raise requests.ConnectionError("simulated interruption")

            resp = _Interruptible()
        return resp


class TestResumeOnInterruption:
    def test_reassembled_file_is_valid_zip(self, mw_mock):
        deck_payload = {
            "deck": {"name": "Integrity", "crowdanki_uuid": "abc123"},
            "meta": {"notes": ["x" * 200, "y" * 200]},
        }
        archive = _make_zip(deck_payload)
        cut1 = len(archive) // 4
        cut2 = len(archive) // 2
        session = _RangeAwareSession(archive, break_on={1: cut1, 2: cut2 - cut1})
        with patch(
            "import_manager.api_client.session_with_retries", return_value=session
        ):
            sub = _subscription_from_manifest("h1", _manifest(), "http://x/a.zip")
        assert sub["deck"]["name"] == "Integrity"
        assert session.range_headers == [None, f"bytes={cut1}-", f"bytes={cut2}-"]

    def test_resume_does_not_retruncate_file(self, mw_mock):
        archive = _make_zip({"deck": {"name": "Cumulative"}})
        cut1, cut2 = 40, 80
        session = _RangeAwareSession(archive, break_on={1: cut1, 2: cut2 - cut1})
        with patch(
            "import_manager.api_client.session_with_retries", return_value=session
        ):
            _subscription_from_manifest("h1", _manifest(), "http://x/a.zip")
        assert session.range_headers[2] == f"bytes={cut2}-"

    def test_server_ignoring_range_resets_downloaded(self, mw_mock):
        archive = _make_zip({"deck": {"name": "IgnoredRange"}})
        cut1, cut2 = 100, 50
        session = _RangeAwareSession(
            archive, break_on={1: cut1, 2: cut2}, honor_range={2: False}
        )
        with patch(
            "import_manager.api_client.session_with_retries", return_value=session
        ):
            sub = _subscription_from_manifest("h1", _manifest(), "http://x/a.zip")
        assert sub["deck"]["name"] == "IgnoredRange"
        assert session.range_headers == [None, f"bytes={cut1}-", f"bytes={cut2}-"]

    def test_gzip_deck_resumes_across_compression(self, mw_mock):
        deck_payload = {"deck": {"name": "GZResumed"}, "meta": {"padding": "z" * 500}}
        archive = _make_zip(deck_payload, compression="gzip")
        session = _RangeAwareSession(archive, break_on={1: len(archive) // 2})
        with patch(
            "import_manager.api_client.session_with_retries", return_value=session
        ):
            sub = _subscription_from_manifest(
                "h1", _manifest(compression="gzip"), "http://x/a.zip"
            )
        assert sub["deck"]["name"] == "GZResumed"
        assert session.range_headers[0] is None
        assert session.range_headers[1] is not None


class TestResolveCacheBootstrapEntries:
    def test_non_list_returns_as_is(self):
        assert _resolve_cache_bootstrap_entries("not-a-list") == "not-a-list"

    def test_non_bootstrap_entries_passthrough(self):
        entries = [{"mode": "normal", "deck": {}}, "plain"]
        assert _resolve_cache_bootstrap_entries(entries) == entries

    def test_malformed_entry_raises(self):
        with pytest.raises(CacheBootstrapError, match="Malformed cache bootstrap"):
            _resolve_cache_bootstrap_entries(
                [{"mode": "cache-bootstrap", "deck_hash": "h1"}]
            )

    def test_missing_deck_hash_raises(self):
        entries = [
            {
                "mode": "cache-bootstrap",
                "manifest": {"manifest_presigned_url": "http://x/m.json"},
            }
        ]
        with pytest.raises(CacheBootstrapError, match="Malformed cache bootstrap"):
            _resolve_cache_bootstrap_entries(entries)

    def test_valid_entry_resolved_with_archive_url(self):
        entry = {
            "mode": "cache-bootstrap",
            "deck_hash": "h1",
            "manifest": {
                "manifest_presigned_url": "http://x/manifest.json",
                "archive_presigned_url": "http://x/a.zip",
            },
        }
        with (
            patch(
                "import_manager._fetch_manifest", return_value={"deck_data": {}}
            ) as m_fetch,
            patch(
                "import_manager._subscription_from_manifest",
                return_value={"deck": {"name": "Resolved"}},
            ) as m_sub,
        ):
            result = _resolve_cache_bootstrap_entries([entry])
        assert result == [{"deck": {"name": "Resolved"}}]
        m_fetch.assert_called_once_with("http://x/manifest.json")
        assert m_sub.call_args[0][2] == "http://x/a.zip"

    def test_bootstrap_and_refresh_errors_propagate(self):
        entry = {
            "mode": "cache-bootstrap",
            "deck_hash": "h1",
            "manifest": {"manifest_presigned_url": "http://x/manifest.json"},
        }
        for exc in (CacheBootstrapError("broken"), CacheArchiveRefreshError("expired")):
            with patch("import_manager._fetch_manifest", side_effect=exc):
                with pytest.raises(type(exc)):
                    _resolve_cache_bootstrap_entries([entry])
