"""Tests for SlideGenerator shape and slide helpers: find shape, run style, title, textbox, content.

These classes use names that conflict with the per-module mixin test files
(test__table.py, test__styling.py, test__shape_utils.py), which test the same
underlying methods via their mixin interfaces. These tests exercise the same
methods as exposed through SlideGenerator.
"""

import unittest
from unittest.mock import MagicMock, patch

from pptx.enum.dml import MSO_THEME_COLOR
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.util import Inches, Pt

from slides.constants import SPACING_AFTER_HEADER, SPACING_BEFORE_HEADER
from slides.generator import SlideGenerator
from slides.schema import BulletItem


class TestSlideGeneratorFindShape(unittest.TestCase):
    """Tests for _find_shape helper method."""

    def test_find_placeholder_shape(self):
        """Test finding a placeholder shape."""
        generator = SlideGenerator(template_path="/template.pptx")

        mock_slide = MagicMock()
        mock_shape1 = MagicMock()
        mock_shape1.is_placeholder = False
        mock_shape2 = MagicMock()
        mock_shape2.is_placeholder = True
        mock_shape2.has_text_frame = True
        mock_slide.shapes = [mock_shape1, mock_shape2]

        result = generator._find_shape(mock_slide, placeholder=True, has_text_frame=True)
        self.assertEqual(result, mock_shape2)

    def test_find_non_placeholder_shape(self):
        """Test finding a non-placeholder shape."""
        generator = SlideGenerator(template_path="/template.pptx")

        mock_slide = MagicMock()
        mock_shape1 = MagicMock()
        mock_shape1.is_placeholder = True
        mock_shape2 = MagicMock()
        mock_shape2.is_placeholder = False
        mock_shape2.shape_type = MSO_SHAPE_TYPE.TEXT_BOX
        mock_slide.shapes = [mock_shape1, mock_shape2]

        result = generator._find_shape(
            mock_slide, placeholder=False, shape_type=MSO_SHAPE_TYPE.TEXT_BOX
        )
        self.assertEqual(result, mock_shape2)

    def test_find_shape_returns_none_when_not_found(self):
        """Test that _find_shape returns None when no match."""
        generator = SlideGenerator(template_path="/template.pptx")

        mock_slide = MagicMock()
        mock_shape = MagicMock()
        mock_shape.is_placeholder = False
        mock_shape.has_text_frame = False
        mock_slide.shapes = [mock_shape]

        result = generator._find_shape(mock_slide, placeholder=True, has_text_frame=True)
        self.assertIsNone(result)

    def test_find_shape_skips_wrong_shape_type(self):
        """Test that _find_shape skips shapes with wrong shape_type."""
        generator = SlideGenerator(template_path="/template.pptx")

        mock_slide = MagicMock()
        mock_shape = MagicMock()
        mock_shape.is_placeholder = False
        mock_shape.shape_type = MSO_SHAPE_TYPE.PICTURE  # Not TEXT_BOX
        mock_slide.shapes = [mock_shape]

        result = generator._find_shape(
            mock_slide, placeholder=False, shape_type=MSO_SHAPE_TYPE.TEXT_BOX
        )
        self.assertIsNone(result)

    def test_find_shape_skips_no_text_frame(self):
        """Test that _find_shape skips shapes without text frame when required."""
        generator = SlideGenerator(template_path="/template.pptx")

        mock_slide = MagicMock()
        mock_shape = MagicMock()
        mock_shape.is_placeholder = False
        mock_shape.shape_type = MSO_SHAPE_TYPE.TEXT_BOX
        mock_shape.has_text_frame = False  # No text frame
        mock_slide.shapes = [mock_shape]

        result = generator._find_shape(
            mock_slide,
            placeholder=False,
            shape_type=MSO_SHAPE_TYPE.TEXT_BOX,
            has_text_frame=True,
        )
        self.assertIsNone(result)


class TestSlideGeneratorStyleRun(unittest.TestCase):
    """Tests for _style_run helper method."""

    def test_style_run_sets_all_properties(self):
        """Test that _style_run sets font size, color, and bold."""
        generator = SlideGenerator(template_path="/template.pptx")
        mock_run = MagicMock()

        generator._style_run(
            mock_run,
            font_size=Pt(14),
            theme_color=MSO_THEME_COLOR.ACCENT_1,
            bold=True,
        )

        self.assertEqual(mock_run.font.size, Pt(14))
        self.assertEqual(mock_run.font.color.theme_color, MSO_THEME_COLOR.ACCENT_1)
        self.assertTrue(mock_run.font.bold)

    def test_style_run_skips_none_values(self):
        """Test that _style_run skips properties set to None."""
        generator = SlideGenerator(template_path="/template.pptx")
        mock_run = MagicMock()

        # Only set theme_color, leave others as None
        generator._style_run(mock_run, theme_color=MSO_THEME_COLOR.LIGHT_2)

        self.assertEqual(mock_run.font.color.theme_color, MSO_THEME_COLOR.LIGHT_2)
        # font.size and font.bold should not have been set
        # (MagicMock will create them on access, but we didn't explicitly set them)

    def test_style_run_handles_partial_styling(self):
        """Test styling with only font_size."""
        generator = SlideGenerator(template_path="/template.pptx")
        mock_run = MagicMock()

        generator._style_run(mock_run, font_size=Pt(18))

        self.assertEqual(mock_run.font.size, Pt(18))


class TestSlideGeneratorSetSlideTitle(unittest.TestCase):
    """Tests for _set_slide_title method."""

    def test_set_slide_title_applies_theme_color(self):
        """Test that _set_slide_title applies theme color to runs."""
        generator = SlideGenerator(template_path="/template.pptx")

        mock_slide = MagicMock()
        mock_shape = MagicMock()
        mock_shape.is_placeholder = True
        mock_shape.has_text_frame = True
        mock_paragraph = MagicMock()
        mock_run = MagicMock()
        mock_paragraph.runs = [mock_run]
        mock_shape.text_frame.paragraphs = [mock_paragraph]
        mock_slide.shapes = [mock_shape]

        generator._set_slide_title(mock_slide, "Test Title", MSO_THEME_COLOR.LIGHT_2)

        self.assertEqual(mock_paragraph.text, "Test Title")
        # Verify theme_color was set on the run's font color
        self.assertEqual(mock_run.font.color.theme_color, MSO_THEME_COLOR.LIGHT_2)


class TestSlideGeneratorRepositionTextbox(unittest.TestCase):
    """Tests for _reposition_textbox method."""

    def test_reposition_textbox_finds_and_moves_textbox(self):
        """Test that _reposition_textbox repositions non-placeholder text boxes."""
        generator = SlideGenerator(template_path="/template.pptx")

        mock_slide = MagicMock()
        mock_shape = MagicMock()
        mock_shape.is_placeholder = False
        mock_shape.shape_type = MSO_SHAPE_TYPE.TEXT_BOX
        mock_slide.shapes = [mock_shape]

        mock_shape.top = 914400 * 3.54  # 3.54" in EMU (template position)
        generator._reposition_textbox(mock_slide, 1.0, 7.0)

        # Verify position was set (left and width only; top preserved from template)
        self.assertEqual(mock_shape.left, Inches(1.0))
        self.assertEqual(mock_shape.width, Inches(7.0))

    def test_reposition_textbox_no_textbox_found(self):
        """Test that _reposition_textbox handles missing text box gracefully."""
        generator = SlideGenerator(template_path="/template.pptx")

        mock_slide = MagicMock()
        mock_shape = MagicMock()
        mock_shape.is_placeholder = True  # Only placeholder, no text box
        mock_slide.shapes = [mock_shape]

        # Should not raise an error
        generator._reposition_textbox(mock_slide, 1.0, 7.0)


class TestSlideGeneratorSetSlideContent(unittest.TestCase):
    """Tests for _set_slide_content method."""

    def test_set_slide_content_no_textbox_found(self):
        """Test _set_slide_content returns early when no text box shape found."""
        generator = SlideGenerator(template_path="/template.pptx")

        mock_slide = MagicMock()
        # Only placeholder shape, no text box
        mock_placeholder = MagicMock()
        mock_placeholder.is_placeholder = True
        mock_placeholder.has_text_frame = True
        mock_placeholder.text_frame = MagicMock()
        mock_placeholder.text_frame.paragraphs = [MagicMock(runs=[])]
        mock_slide.shapes = [mock_placeholder]

        # Should not raise, just return early
        generator._set_slide_content(
            mock_slide,
            "Title",
            ["Bullet 1"],
            MSO_THEME_COLOR.LIGHT_2,
        )

    def test_set_slide_content_with_bullet_items(self):
        """Test _set_slide_content handles BulletItem objects."""
        generator = SlideGenerator(template_path="/template.pptx")

        # Create mock slide with title and text box
        mock_slide = MagicMock()

        mock_title = MagicMock()
        mock_title.is_placeholder = True
        mock_title.has_text_frame = True
        mock_title.placeholder_format.idx = 0
        mock_title.text_frame = MagicMock()
        mock_title_para = MagicMock()
        mock_title_para.text = ""
        mock_title_para.runs = []
        mock_title.text_frame.paragraphs = [mock_title_para]

        mock_textbox = MagicMock()
        mock_textbox.is_placeholder = False
        mock_textbox.shape_type = MSO_SHAPE_TYPE.TEXT_BOX
        mock_textbox.has_text_frame = True

        mock_tf = MagicMock()
        mock_para = MagicMock()
        mock_tf.paragraphs = [mock_para]
        mock_tf.add_paragraph = MagicMock(return_value=MagicMock())
        mock_textbox.text_frame = mock_tf

        mock_slide.shapes = [mock_title, mock_textbox]

        # Use BulletItem objects
        bullets = [
            BulletItem(text="First bullet", level=0, highlight=["First"]),
            BulletItem(text="Second bullet", level=1),
        ]

        # Patch _apply_native_bullet since it requires real lxml elements
        with patch.object(generator, "_apply_native_bullet"):
            generator._set_slide_content(
                mock_slide,
                "Test Title",
                bullets,
                MSO_THEME_COLOR.LIGHT_2,
            )

        # Verify text frame was cleared
        mock_tf.clear.assert_called_once()

    def test_set_slide_content_with_section_header(self):
        """Test _set_slide_content applies header formatting for section headers."""
        generator = SlideGenerator(template_path="/template.pptx")

        mock_slide = MagicMock()

        mock_title = MagicMock()
        mock_title.is_placeholder = True
        mock_title.has_text_frame = True
        mock_title.text_frame = MagicMock()
        mock_title.text_frame.paragraphs = [MagicMock(runs=[])]

        mock_textbox = MagicMock()
        mock_textbox.is_placeholder = False
        mock_textbox.shape_type = MSO_SHAPE_TYPE.TEXT_BOX
        mock_textbox.has_text_frame = True

        mock_tf = MagicMock()
        mock_para = MagicMock()
        mock_tf.paragraphs = [mock_para]
        mock_textbox.text_frame = mock_tf

        mock_slide.shapes = [mock_title, mock_textbox]

        # Section header ends with colon and is short
        bullets = ["Overview:"]

        generator._set_slide_content(
            mock_slide,
            "Test Title",
            bullets,
            MSO_THEME_COLOR.LIGHT_2,
        )

        # Verify header spacing was applied
        self.assertEqual(mock_para.space_before, Pt(SPACING_BEFORE_HEADER))
        self.assertEqual(mock_para.space_after, Pt(SPACING_AFTER_HEADER))


class TestSetSlideTitleInheritStyle(unittest.TestCase):
    """Cover _set_slide_title with inherit_style=True (lines 271-273, 276-317)."""

    def setUp(self) -> None:
        self.generator = SlideGenerator(template_path="/fake/template.pptx")

    def _make_title_shape(self) -> MagicMock:
        """Return a mock title placeholder with paragraphs and runs."""
        shape = MagicMock()
        shape.is_placeholder = True
        shape.has_text_frame = True
        shape.placeholder_format.idx = 0
        shape.top = "SENTINEL_TOP"
        shape.left = "SENTINEL_LEFT"
        shape.width = "SENTINEL_WIDTH"
        shape.height = "SENTINEL_HEIGHT"

        para = MagicMock()
        para.text = ""
        para.runs = [MagicMock()]
        shape.text_frame.paragraphs = [para]
        return shape

    def test_inherit_style_skips_alignment_and_positioning(self) -> None:
        """inherit_style=True skips alignment override and does not reposition."""
        title_shape = self._make_title_shape()
        shapes = [title_shape]
        mock_slide = MagicMock()
        mock_slide.shapes.__iter__ = MagicMock(side_effect=lambda: iter(shapes))

        self.generator._set_slide_title(
            mock_slide, "Title", MSO_THEME_COLOR.LIGHT_2, inherit_style=True
        )

        # Title text is set
        self.assertEqual(title_shape.text_frame.paragraphs[0].text, "Title")
        # Positioning sentinel values are NOT overwritten
        self.assertEqual(title_shape.top, "SENTINEL_TOP")
        self.assertEqual(title_shape.left, "SENTINEL_LEFT")

    def test_inherit_style_false_does_reposition(self) -> None:
        """inherit_style=False (default) overwrites positioning."""
        title_shape = self._make_title_shape()
        shapes = [title_shape]
        mock_slide = MagicMock()
        mock_slide.shapes.__iter__ = MagicMock(side_effect=lambda: iter(shapes))

        self.generator._set_slide_title(
            mock_slide, "Title", MSO_THEME_COLOR.LIGHT_2, inherit_style=False
        )

        # Positioning was overwritten
        self.assertNotEqual(title_shape.top, "SENTINEL_TOP")


if __name__ == "__main__":
    unittest.main()
