"""Tests for SlideGenerator text helpers: section headers, bullet formatting, theme colors, paragraph text.

These classes use names that conflict with the per-module mixin test files
(test__table.py, test__styling.py, test__shape_utils.py), which test the same
underlying methods via their mixin interfaces. These tests exercise the same
methods as exposed through SlideGenerator.
"""

import unittest
from unittest.mock import MagicMock

from pptx.enum.dml import MSO_THEME_COLOR
from pptx.util import Pt

from slides._styling import TextStyle
from slides.constants import DEFAULT_SECTION_HEADER_MAX_LENGTH, HIGHLIGHT_THEME_COLOR, LINK_BLUE
from slides.generator import SlideGenerator


class TestSlideGeneratorIsSectionHeader(unittest.TestCase):
    """Tests for SlideGenerator._is_section_header method."""

    def setUp(self):
        """Create a SlideGenerator instance for testing."""
        self.generator = SlideGenerator(template_path="/fake/template.pptx")

    def test_ends_with_colon_is_header(self):
        """Text ending with colon and under 40 chars is a header."""
        self.assertTrue(self.generator._is_section_header("Overview:"))
        self.assertTrue(self.generator._is_section_header("Key Findings:"))
        self.assertTrue(self.generator._is_section_header("Action Items:"))

    def test_no_colon_not_header(self):
        """Text without colon is not a header."""
        self.assertFalse(self.generator._is_section_header("Overview"))
        self.assertFalse(self.generator._is_section_header("This is a regular bullet point"))

    def test_long_text_with_colon_not_header(self):
        """Text over 40 chars with colon is not a header (sentence with colon)."""
        long_text = "This is a very long sentence that contains a colon here:"
        self.assertFalse(self.generator._is_section_header(long_text))
        self.assertGreater(len(long_text), DEFAULT_SECTION_HEADER_MAX_LENGTH)

    def test_empty_string_not_header(self):
        """Empty string is not a header."""
        self.assertFalse(self.generator._is_section_header(""))

    def test_whitespace_only_not_header(self):
        """Whitespace-only string is not a header."""
        self.assertFalse(self.generator._is_section_header("   "))
        self.assertFalse(self.generator._is_section_header("\t\n"))

    def test_colon_in_middle_not_header(self):
        """Colon in middle of text is not a header."""
        self.assertFalse(self.generator._is_section_header("Time: 10:30 AM"))

    def test_exactly_at_limit_with_colon_is_header(self):
        """Text exactly at boundary is still a header (< 40 check)."""
        # 38 chars + colon = 39 total, should pass < 40 check
        text = "A" * 38 + ":"  # 39 chars total
        self.assertTrue(self.generator._is_section_header(text))

    def test_at_limit_with_colon_not_header(self):
        """Text at 40 chars is not a header (must be < 40)."""
        text = "A" * 39 + ":"  # 40 chars total
        self.assertFalse(self.generator._is_section_header(text))

    def test_none_not_header(self):
        """None value returns False (if applicable)."""
        # The method should handle falsy values
        self.assertFalse(self.generator._is_section_header(None))


class TestSlideGeneratorFormatBulletText(unittest.TestCase):
    """Tests for SlideGenerator._format_bullet_text method.

    Note: _format_bullet_text strips existing bullet characters from text
    because native PowerPoint bullets are applied via XML, not text characters.
    """

    def setUp(self):
        """Create a SlideGenerator instance for testing."""
        self.generator = SlideGenerator(template_path="/fake/template.pptx")

    def test_plain_text_returned_as_is(self):
        """Plain text without bullet chars is returned cleaned (stripped)."""
        result = self.generator._format_bullet_text("Plain text", 0)
        self.assertEqual(result, "Plain text")

    def test_level_0_returns_clean_text(self):
        """Level 0 returns text without bullet characters."""
        result = self.generator._format_bullet_text("Level zero", 0)
        self.assertEqual(result, "Level zero")

    def test_level_1_returns_clean_text(self):
        """Level 1 returns text without bullet characters."""
        result = self.generator._format_bullet_text("Level one", 1)
        self.assertEqual(result, "Level one")

    def test_level_2_returns_clean_text(self):
        """Level 2 returns text without bullet characters."""
        result = self.generator._format_bullet_text("Level two", 2)
        self.assertEqual(result, "Level two")

    def test_level_beyond_max_returns_clean_text(self):
        """Levels beyond defined return clean text."""
        result = self.generator._format_bullet_text("Deep level", 5)
        self.assertEqual(result, "Deep level")

    def test_existing_bullet_chars_are_stripped(self):
        """Text with existing bullet characters gets them stripped."""
        test_cases = [
            ("• Already has bullet", "Already has bullet"),
            ("◦ Open circle bullet", "Open circle bullet"),
            ("▪ Square bullet", "Square bullet"),
            ("‣ Triangle bullet", "Triangle bullet"),
            ("- Dash bullet", "Dash bullet"),
            ("* Asterisk bullet", "Asterisk bullet"),
        ]
        for text, expected in test_cases:
            result = self.generator._format_bullet_text(text, 0)
            self.assertEqual(result, expected, f"Failed for: {text}")

    def test_section_header_returned_as_is(self):
        """Section headers (ending with :) are returned as-is."""
        result = self.generator._format_bullet_text("Overview:", 0)
        self.assertEqual(result, "Overview:")

    def test_empty_string_unchanged(self):
        """Empty string is returned as-is."""
        result = self.generator._format_bullet_text("", 0)
        self.assertEqual(result, "")

    def test_whitespace_only_unchanged(self):
        """Whitespace-only text is returned as-is."""
        result = self.generator._format_bullet_text("   ", 0)
        self.assertEqual(result, "   ")

    def test_text_with_leading_whitespace(self):
        """Text with leading whitespace gets trimmed."""
        result = self.generator._format_bullet_text("  Indented text  ", 0)
        self.assertEqual(result, "Indented text")


class TestSlideGeneratorGetThemeColor(unittest.TestCase):
    """Tests for SlideGenerator._get_theme_color method."""

    def setUp(self):
        """Create a SlideGenerator instance for testing."""
        self.generator = SlideGenerator(template_path="/fake/template.pptx")

    def test_valid_color_names(self):
        """Valid color names return corresponding MSO_THEME_COLOR."""
        self.assertEqual(self.generator._get_theme_color("LIGHT_1"), MSO_THEME_COLOR.LIGHT_1)
        self.assertEqual(self.generator._get_theme_color("LIGHT_2"), MSO_THEME_COLOR.LIGHT_2)
        self.assertEqual(self.generator._get_theme_color("DARK_1"), MSO_THEME_COLOR.DARK_1)
        self.assertEqual(self.generator._get_theme_color("DARK_2"), MSO_THEME_COLOR.DARK_2)
        self.assertEqual(self.generator._get_theme_color("ACCENT_1"), MSO_THEME_COLOR.ACCENT_1)
        self.assertEqual(self.generator._get_theme_color("ACCENT_2"), MSO_THEME_COLOR.ACCENT_2)
        self.assertEqual(self.generator._get_theme_color("ACCENT_3"), MSO_THEME_COLOR.ACCENT_3)
        self.assertEqual(self.generator._get_theme_color("ACCENT_4"), MSO_THEME_COLOR.ACCENT_4)
        self.assertEqual(self.generator._get_theme_color("ACCENT_5"), MSO_THEME_COLOR.ACCENT_5)
        self.assertEqual(self.generator._get_theme_color("ACCENT_6"), MSO_THEME_COLOR.ACCENT_6)

    def test_invalid_color_returns_default(self):
        """Invalid color name returns default LIGHT_2."""
        self.assertEqual(self.generator._get_theme_color("INVALID"), MSO_THEME_COLOR.LIGHT_2)
        self.assertEqual(self.generator._get_theme_color(""), MSO_THEME_COLOR.LIGHT_2)
        # Case sensitive - lowercase should return default
        self.assertEqual(self.generator._get_theme_color("light_1"), MSO_THEME_COLOR.LIGHT_2)

    def test_all_theme_colors_mapped(self):
        """All expected theme colors have mappings."""
        expected_colors = [
            "LIGHT_1",
            "LIGHT_2",
            "DARK_1",
            "DARK_2",
            "ACCENT_1",
            "ACCENT_2",
            "ACCENT_3",
            "ACCENT_4",
            "ACCENT_5",
            "ACCENT_6",
        ]
        for color_name in expected_colors:
            result = self.generator._get_theme_color(color_name)
            self.assertIsNotNone(result)
            self.assertIsInstance(result, MSO_THEME_COLOR)


class TestSlideGeneratorAddTextToParagraph(unittest.TestCase):
    """Tests for SlideGenerator._add_text_to_paragraph method."""

    def setUp(self):
        """Create a SlideGenerator instance for testing."""
        self.generator = SlideGenerator(template_path="/fake/template.pptx")

    def _create_mock_paragraph(self):
        """Create a mock paragraph with run tracking."""
        mock_para = MagicMock()
        mock_runs = []

        def add_run():
            mock_run = MagicMock()
            mock_run.text = ""
            mock_run.font = MagicMock()
            mock_run.font.size = None
            mock_run.font.color = MagicMock()
            mock_run.font.color.theme_color = None
            mock_run.font.bold = None
            mock_runs.append(mock_run)
            return mock_run

        mock_para.add_run = add_run
        mock_para._runs = mock_runs
        return mock_para, mock_runs

    def test_simple_text_no_highlights(self):
        """Simple text without highlights creates single run."""
        mock_para, runs = self._create_mock_paragraph()

        self.generator._add_text_to_paragraph(
            mock_para,
            "Simple text",
            TextStyle(
                theme_color=MSO_THEME_COLOR.LIGHT_2,
                font_size=Pt(15),
                bold=False,
                highlights=None,
            ),
        )

        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0].text, "Simple text")
        self.assertEqual(runs[0].font.color.theme_color, MSO_THEME_COLOR.LIGHT_2)
        self.assertIsNone(runs[0].font.bold)  # Inherits template default

    def test_text_with_single_highlight(self):
        """Text with single highlight creates multiple runs."""
        mock_para, runs = self._create_mock_paragraph()

        self.generator._add_text_to_paragraph(
            mock_para,
            "This has one highlight word here",
            TextStyle(
                theme_color=MSO_THEME_COLOR.LIGHT_2,
                font_size=Pt(15),
                bold=False,
                highlights=["highlight"],
            ),
        )

        # Should have 3 runs: "This has one " + "highlight" + " word here"
        self.assertEqual(len(runs), 3)

        # Regular text
        self.assertEqual(runs[0].text, "This has one ")
        self.assertEqual(runs[0].font.color.theme_color, MSO_THEME_COLOR.LIGHT_2)

        # Highlighted text
        self.assertEqual(runs[1].text, "highlight")
        self.assertEqual(runs[1].font.color.theme_color, HIGHLIGHT_THEME_COLOR)
        self.assertTrue(runs[1].font.bold)

        # Regular text
        self.assertEqual(runs[2].text, " word here")

    def test_text_with_multiple_highlights(self):
        """Text with multiple highlights creates correct runs."""
        mock_para, runs = self._create_mock_paragraph()

        self.generator._add_text_to_paragraph(
            mock_para,
            "First word and second word",
            TextStyle(
                theme_color=MSO_THEME_COLOR.LIGHT_2,
                font_size=Pt(15),
                bold=False,
                highlights=["First", "second"],
            ),
        )

        # Should have runs for: "First" + " word and " + "second" + " word"
        self.assertGreaterEqual(len(runs), 4)

        # Check highlighted runs are bold and accent colored
        highlighted_runs = [r for r in runs if r.text in ["First", "second"]]
        for run in highlighted_runs:
            self.assertTrue(run.font.bold)
            self.assertEqual(run.font.color.theme_color, HIGHLIGHT_THEME_COLOR)

    def test_header_is_bold(self):
        """Header text without highlights is bold."""
        mock_para, runs = self._create_mock_paragraph()

        self.generator._add_text_to_paragraph(
            mock_para,
            "Header Text:",
            TextStyle(
                theme_color=MSO_THEME_COLOR.LIGHT_2,
                font_size=Pt(18),
                bold=True,
                highlights=None,
            ),
        )

        self.assertEqual(len(runs), 1)
        self.assertTrue(runs[0].font.bold)

    def test_highlight_is_bold_and_accent(self):
        """Highlighted text is both bold and accent colored."""
        mock_para, runs = self._create_mock_paragraph()

        self.generator._add_text_to_paragraph(
            mock_para,
            "Check this important item",
            TextStyle(
                theme_color=MSO_THEME_COLOR.LIGHT_2,
                font_size=Pt(15),
                bold=False,
                highlights=["important"],
            ),
        )

        # Find the highlighted run
        important_run = next(r for r in runs if r.text == "important")
        self.assertTrue(important_run.font.bold)
        self.assertEqual(important_run.font.color.theme_color, HIGHLIGHT_THEME_COLOR)

    def test_empty_highlights_list(self):
        """Empty highlights list treated same as None."""
        mock_para, runs = self._create_mock_paragraph()

        self.generator._add_text_to_paragraph(
            mock_para,
            "Regular text",
            TextStyle(
                theme_color=MSO_THEME_COLOR.LIGHT_2,
                font_size=Pt(15),
                bold=False,
                highlights=[],
            ),
        )

        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0].text, "Regular text")

    def test_url_sets_hyperlink_on_simple_run(self):
        """When url is provided, the run gets hyperlink address, blue color, and underline."""
        mock_para, runs = self._create_mock_paragraph()

        self.generator._add_text_to_paragraph(
            mock_para,
            "Click here",
            TextStyle(
                theme_color=MSO_THEME_COLOR.LIGHT_2,
                font_size=Pt(15),
                bold=False,
                highlights=None,
                url="https://example.com",
            ),
        )

        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0].text, "Click here")
        self.assertEqual(runs[0].hyperlink.address, "https://example.com")
        self.assertTrue(runs[0].font.underline)
        self.assertEqual(runs[0].font.color.rgb, LINK_BLUE)

    def test_url_with_highlights_sets_hyperlink_on_all_runs(self):
        """When url is provided with highlights, all runs get hyperlink; highlighted runs keep their color."""
        mock_para, runs = self._create_mock_paragraph()

        self.generator._add_text_to_paragraph(
            mock_para,
            "Visit dashboard now",
            TextStyle(
                theme_color=MSO_THEME_COLOR.LIGHT_2,
                font_size=Pt(15),
                bold=False,
                highlights=["dashboard"],
                url="https://grafana.example.com",
            ),
        )

        # 3 runs: "Visit " + "dashboard" + " now"
        self.assertEqual(len(runs), 3)
        for run in runs:
            self.assertEqual(run.hyperlink.address, "https://grafana.example.com")
            self.assertTrue(run.font.underline)

    def test_no_url_does_not_set_hyperlink(self):
        """When url is None, hyperlink is not set on the run."""
        mock_para, runs = self._create_mock_paragraph()

        self.generator._add_text_to_paragraph(
            mock_para,
            "Plain text",
            TextStyle(
                theme_color=MSO_THEME_COLOR.LIGHT_2,
                font_size=Pt(15),
                bold=False,
                highlights=None,
                url=None,
            ),
        )

        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0].text, "Plain text")
        # _apply_hyperlink should not have been called — verify address was never set
        # (MagicMock auto-creates attributes, so we check it wasn't assigned a real URL)
        for run in runs:
            if hasattr(run.hyperlink.address, "_mock_name"):
                pass  # Mock attribute, never explicitly set — correct
            else:
                self.assertIsNone(run.hyperlink.address)
