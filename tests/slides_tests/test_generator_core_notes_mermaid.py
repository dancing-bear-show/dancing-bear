"""Tests for SlideGenerator slide renaming, notes and mermaid render cleanup."""

import os
import subprocess  # nosec B404 - subprocess imported deliberately; individual call sites carry their own B602/B603 review
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from pptx.enum.dml import MSO_THEME_COLOR

from slides.generator import SlideGenerator
from slides.schema import DeckMetadata, SlideContent, SlideDeck


class TestGenerateCallsRenameSlidesParts(unittest.TestCase):
    """Verify generate() calls prs.part.rename_slide_parts with correct rel_ids."""

    def test_rename_slide_parts_called_with_rel_ids(self) -> None:
        """generate() extracts rel_ids from sldIdLst and passes to rename_slide_parts."""
        generator = SlideGenerator(template_path="/fake/template.pptx")

        # Build mock sldId elements with r:id attributes
        mock_sld_id_1 = MagicMock()
        mock_sld_id_1.get.return_value = "rId2"
        mock_sld_id_2 = MagicMock()
        mock_sld_id_2.get.return_value = "rId3"

        mock_prs = MagicMock()
        mock_prs.slides._sldIdLst = [mock_sld_id_1, mock_sld_id_2]

        deck = SlideDeck(
            metadata=DeckMetadata(title="Test"),
            slides=[SlideContent(title="Slide 1", bullets=["a"])],
        )

        with (
            patch.object(generator, "_prepare_presentation") as mock_prep,
            patch.object(generator, "_generate_legacy_mode"),
        ):
            # layouts="not_a_dict" (non-dict) triggers legacy mode
            mock_prep.return_value = (mock_prs, MagicMock(), "not_a_dict", MagicMock())

            generator.generate(deck, os.path.join(tempfile.gettempdir(), "out.pptx"))

        mock_prs.part.rename_slide_parts.assert_called_once_with(["rId2", "rId3"])


class TestApplyNotes(unittest.TestCase):
    """Cover _apply_notes, including the template-notes leak path.

    Legacy mode reuses the first template slide, so notes already present on
    that slide would survive into a deck that declares none — shipping
    template-only content in the generated .pptx.
    """

    def test_writes_notes_when_present(self) -> None:
        """A deck slide with notes writes them to the notes text frame."""
        slide = MagicMock()

        SlideGenerator._apply_notes(slide, "speaker notes here")

        self.assertEqual(slide.notes_slide.notes_text_frame.text, "speaker notes here")

    def test_clears_inherited_notes_when_deck_has_none(self) -> None:
        """A reused template slide's existing notes are cleared, not inherited."""
        slide = MagicMock()
        slide.has_notes_slide = True

        SlideGenerator._apply_notes(slide, None)

        self.assertEqual(slide.notes_slide.notes_text_frame.text, "")

    def test_does_not_create_notes_part_for_new_slide(self) -> None:
        """A slide with no notes part does not gain an empty one."""
        slide = MagicMock()
        slide.has_notes_slide = False

        SlideGenerator._apply_notes(slide, None)

        # Touching .notes_slide at all would materialise the part in python-pptx.
        self.assertNotIn("notes_slide", slide._mock_children)


class TestGenerateRenameFnAndParent(unittest.TestCase):
    """Cover generate() branches: rename_fn missing and output in current directory."""

    @patch("slides.generator.Presentation")
    def test_generate_no_rename_fn_still_saves(self, mock_prs_cls):
        """When prs.part has no rename_slide_parts, generate() still saves without error."""
        prs = MagicMock()
        prs.slides._sldIdLst = []
        # Ensure rename_slide_parts is NOT present as an attribute
        del prs.part.rename_slide_parts
        mock_prs_cls.return_value = prs

        generator = SlideGenerator(template_path="/fake.pptx")
        deck = SlideDeck(
            metadata=DeckMetadata(title="Test"),
            slides=[],
        )

        with tempfile.NamedTemporaryFile(suffix=".pptx", delete=False) as tf:
            out_path = tf.name
        try:
            with (
                patch.object(generator, "_prepare_presentation") as mock_prep,
                patch.object(generator, "_generate_layout_map_mode"),
                patch.object(generator, "_generate_legacy_mode"),
            ):
                mock_prep.return_value = (prs, None, {}, MSO_THEME_COLOR.LIGHT_2)
                generator.generate(deck, out_path)
            prs.save.assert_called_once_with(out_path)
        finally:
            if os.path.exists(out_path):
                os.unlink(out_path)

    @patch("slides.generator.Presentation")
    def test_generate_basename_only_path_skips_makedirs(self, mock_prs_cls):
        """When output_path has no parent directory, makedirs is not called."""
        prs = MagicMock()
        prs.slides._sldIdLst = []
        mock_prs_cls.return_value = prs

        generator = SlideGenerator(template_path="/fake.pptx")
        deck = SlideDeck(
            metadata=DeckMetadata(title="Test"),
            slides=[],
        )

        with tempfile.TemporaryDirectory() as td:
            # Use just the basename so os.path.dirname returns ""
            basename_only = "out.pptx"
            original_dir = os.getcwd()
            os.chdir(td)
            try:
                with (
                    patch.object(generator, "_prepare_presentation") as mock_prep,
                    patch.object(generator, "_generate_layout_map_mode"),
                    patch.object(generator, "_generate_legacy_mode"),
                    patch("os.makedirs") as mock_makedirs,
                ):
                    mock_prep.return_value = (prs, None, {}, MSO_THEME_COLOR.LIGHT_2)
                    generator.generate(deck, basename_only)
                # makedirs should NOT have been called (no parent directory)
                mock_makedirs.assert_not_called()
            finally:
                os.chdir(original_dir)


class TestRenderMermaidCleanupOnError(unittest.TestCase):
    """Cover os.unlink(png_path) in error handlers when png_path exists (lines 954, 961)."""

    def _make_ntf_mock(self, mmd_name: str) -> MagicMock:
        """Build a NamedTemporaryFile context manager mock with the given .mmd path."""
        mock_file = MagicMock()
        mock_file.name = mmd_name
        mock_ntf = MagicMock()
        mock_ntf.__enter__ = MagicMock(return_value=mock_file)
        mock_ntf.__exit__ = MagicMock(return_value=False)
        return mock_ntf

    def test_file_not_found_cleans_up_existing_png(self) -> None:
        """When mmdc is not found and png_path exists, os.unlink is called on the PNG."""
        mmd_name = os.path.join(tempfile.gettempdir(), "test_fnf.mmd")
        expected_png = mmd_name.replace(".mmd", ".png")

        with (
            patch("slides.generator.subprocess.run") as mock_run,
            patch("slides.generator.tempfile.NamedTemporaryFile") as mock_ntf_cls,
            patch("slides.generator.os.path.exists", return_value=True) as mock_exists,
            patch("slides.generator.os.unlink") as mock_unlink,
        ):
            mock_ntf_cls.return_value = self._make_ntf_mock(mmd_name)
            mock_run.side_effect = FileNotFoundError()

            with self.assertRaises(RuntimeError) as ctx:
                SlideGenerator._render_mermaid("graph TD\n  A --> B")

            self.assertIn("mmdc", str(ctx.exception))
            mock_exists.assert_any_call(expected_png)
            # unlink called for png (cleanup) and mmd (finally block)
            unlink_paths = [call.args[0] for call in mock_unlink.call_args_list]
            self.assertIn(expected_png, unlink_paths)

    def test_called_process_error_cleans_up_existing_png(self) -> None:
        """When mmdc exits non-zero and png_path exists, os.unlink is called on the PNG."""
        mmd_name = os.path.join(tempfile.gettempdir(), "test_cpe.mmd")
        expected_png = mmd_name.replace(".mmd", ".png")

        with (
            patch("slides.generator.subprocess.run") as mock_run,
            patch("slides.generator.tempfile.NamedTemporaryFile") as mock_ntf_cls,
            patch("slides.generator.os.path.exists", return_value=True) as mock_exists,
            patch("slides.generator.os.unlink") as mock_unlink,
        ):
            mock_ntf_cls.return_value = self._make_ntf_mock(mmd_name)
            exc = subprocess.CalledProcessError(1, "mmdc", stderr=b"render error")
            mock_run.side_effect = exc

            with self.assertRaises(RuntimeError) as ctx:
                SlideGenerator._render_mermaid("invalid mermaid")

            self.assertIn("Mermaid render failed", str(ctx.exception))
            mock_exists.assert_any_call(expected_png)
            unlink_paths = [call.args[0] for call in mock_unlink.call_args_list]
            self.assertIn(expected_png, unlink_paths)

    def test_file_not_found_skips_unlink_when_png_missing(self) -> None:
        """When mmdc is not found but png_path does not exist, os.unlink is not called for PNG."""
        mmd_name = os.path.join(tempfile.gettempdir(), "test_fnf_no_png.mmd")
        expected_png = mmd_name.replace(".mmd", ".png")

        with (
            patch("slides.generator.subprocess.run") as mock_run,
            patch("slides.generator.tempfile.NamedTemporaryFile") as mock_ntf_cls,
            patch("slides.generator.os.path.exists", return_value=False),
            patch("slides.generator.os.unlink") as mock_unlink,
        ):
            mock_ntf_cls.return_value = self._make_ntf_mock(mmd_name)
            mock_run.side_effect = FileNotFoundError()

            with self.assertRaises(RuntimeError):
                SlideGenerator._render_mermaid("graph TD\n  A --> B")

            # Only the .mmd file (finally block) should be unlinked, not the png
            unlink_paths = [call.args[0] for call in mock_unlink.call_args_list]
            self.assertNotIn(expected_png, unlink_paths)


if __name__ == "__main__":
    unittest.main()
