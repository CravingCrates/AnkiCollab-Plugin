"""Tests for the media glue files: media_exporter and media_import.

These modules sit between the export pipeline and the media manager.  The
pure extraction functions (CSS/template media references) are exercised directly;
``copy_content`` runs against a real temp filesystem.
"""

from unittest.mock import MagicMock, patch

from media_exporter import (
    MediaExporter,
    gather_media_from_css,
    gather_media_from_template,
    gather_media_from_template_side,
    get_notetype_media,
)
from media_import import copy_content


class TestGatherMediaFromCss:
    def test_import_quoted_underscore_css(self):
        css = '@import "_myfile.css";'
        assert gather_media_from_css(css) == ["_myfile.css"]

    def test_url_quoted_and_unquoted(self):
        css = (
            'body { background: url("_img.png"); } .a { background: url(_other.png); }'
        )
        assert gather_media_from_css(css) == ["_img.png", "_other.png"]

    def test_ignores_non_underscore_files(self):
        css = 'url("normal.png") url("_kept.png")'
        assert gather_media_from_css(css) == ["_kept.png"]

    def test_multiple_unquoted_urls_on_single_line(self):
        css = ".a { background: url(_a.png) url(_b.png); }"
        assert gather_media_from_css(css) == ["_a.png", "_b.png"]

    def test_no_media(self):
        assert gather_media_from_css("body { color: red; }") == []


class TestGatherMediaFromTemplateSide:
    def test_sound_tag(self):
        assert gather_media_from_template_side("[sound:_audio.mp3]") == ["_audio.mp3"]

    def test_quoted_and_src(self):
        tmpl = '<img src="_pic.png"><source src="_clip.mp4">'
        result = gather_media_from_template_side(tmpl)
        assert "_pic.png" in result and "_clip.mp4" in result

    def test_ignores_non_underscore(self):
        assert gather_media_from_template_side('<img src="pic.png">') == []

    def test_no_media(self):
        assert gather_media_from_template_side("{{Front}}") == []


class TestGatherMediaFromTemplate:
    def test_combines_question_and_answer(self):
        tmpl = {"qfmt": "[sound:_q.mp3]", "afmt": '<img src="_a.png">'}
        result = gather_media_from_template(tmpl)
        assert result == ["_q.mp3", "_a.png"]


class TestGetNotetypeMedia:
    def test_css_plus_templates(self):
        notetype = {
            "css": 'url("_bg.css.png")',
            "tmpls": [
                {"qfmt": "[sound:_one.mp3]", "afmt": ""},
                {"qfmt": "", "afmt": "[sound:_two.mp3]"},
            ],
        }
        result = get_notetype_media(notetype)
        assert "_bg.css.png" in result
        assert "_one.mp3" in result
        assert "_two.mp3" in result


class TestCopyContent:
    def test_copies_files_to_media_dir(self, mw_mock, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        (src / "a.mp3").write_bytes(b"audio")
        sub = src / "nested"
        sub.mkdir()
        (sub / "b.png").write_bytes(b"img")

        media_dir = tmp_path / "media"
        media_dir.mkdir()
        mw_mock.col.media.dir.return_value = str(media_dir)

        with patch("media_import.mw", mw_mock):
            count = copy_content(str(src))

        assert count == 2
        assert (media_dir / "a.mp3").read_bytes() == b"audio"
        assert (media_dir / "b.png").read_bytes() == b"img"

    def test_returns_zero_for_missing_path(self, mw_mock, tmp_path):
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        mw_mock.col.media.dir.return_value = str(media_dir)
        with patch("media_import.mw", mw_mock):
            assert copy_content(str(tmp_path / "nope")) == 0


class TestMediaExporterSafety:
    def test_export_enforces_containment_extension_filter_and_symlink_blocks(
        self, tmp_path
    ):
        media_dir = tmp_path / "media"
        dest_dir = tmp_path / "dest"
        outside_dir = tmp_path / "outside"
        media_dir.mkdir()
        dest_dir.mkdir()
        outside_dir.mkdir()

        (media_dir / "keep.png").write_bytes(b"png-bytes")
        (media_dir / "skip.mp3").write_bytes(b"mp3-bytes")
        (media_dir / "subdir.png").mkdir()
        (outside_dir / "secret.png").write_bytes(b"secret")

        col = MagicMock()
        col.media.dir.return_value = str(media_dir)

        class _StubExporter(MediaExporter):
            def __init__(self, c, exts, lists):
                self.col = c
                self.field = None
                self.exts = exts
                self._lists = lists

            def file_lists(self):
                yield from self._lists

        exporter = _StubExporter(
            col,
            {"png"},
            [
                [
                    "keep.png",
                    "keep.png",
                    "skip.mp3",
                    "subdir.png",
                    "../outside/secret.png",
                    "a/b.png",
                    "a\\b.png",
                    "bad\x00.png",
                    ".",
                    "..",
                ]
            ],
        )
        steps = list(exporter.export(dest_dir))
        assert len(steps) == 1
        assert steps[0][0] == 1
        assert (dest_dir / "keep.png").read_bytes() == b"png-bytes"
        assert not (dest_dir / "skip.mp3").exists()
        assert not (dest_dir / "secret.png").exists()

        # Symlink inside media_dir must not be exported
        link = media_dir / "link.png"
        dest_sym = tmp_path / "dest_sym"
        dest_sym.mkdir()
        exporter_sym = _StubExporter(col, None, [["link.png"]])
        try:
            link.symlink_to(outside_dir / "secret.png")
            steps_sym = list(exporter_sym.export(dest_sym))
            assert steps_sym == [(0, ["link.png"])]
        except OSError:
            from pathlib import Path

            (media_dir / "link.png").write_bytes(b"dummy")
            with patch.object(
                Path,
                "is_symlink",
                autospec=True,
                side_effect=lambda self: self.name == "link.png",
            ):
                steps_sym = list(exporter_sym.export(dest_sym))
            assert steps_sym == [(0, ["link.png"])]
        assert not (dest_sym / "link.png").exists()
