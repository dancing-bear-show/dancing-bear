"""Tests for slides constants: YAML field names, default values, __dir__.

This module verifies that the slides constants module exports the expected constants
and that they have sensible, valid values for PowerPoint slide generation.

Tests cover:
- YAML field names (string types, lowercase convention)
- Default values (non-empty, reasonable ranges)
- The module's lazy-constant __dir__ hook
"""

import unittest

from pptx.dml.color import RGBColor

from slides.constants import (
    DEFAULT_BULLET_LEVEL,
    DEFAULT_SECTION_HEADER_MAX_LENGTH,
    DEFAULT_TEMPLATE_SLIDE_INDEX,
    DEFAULT_TITLE,
    LINK_BLUE,
    VERTICAL_ANCHOR_MIDDLE,
    YAML_AUTHOR,
    YAML_BULLETS,
    YAML_DATE,
    YAML_FIRST_COL_WIDTH,
    YAML_HEADERS,
    YAML_HIGHLIGHT,
    YAML_LAYOUT,
    YAML_LEVEL,
    YAML_NOTES,
    YAML_ROWS,
    YAML_SLIDES,
    YAML_TEMPLATE_PATH,
    YAML_TEMPLATE_SLIDE_INDEX,
    YAML_TEXT,
    YAML_THEME_COLOR,
    YAML_TITLE,
    YAML_URL,
)
from slides.constants import (
    __dir__ as constants_dir,
)


class TestYamlFieldNames(unittest.TestCase):
    """Test YAML field name constants."""

    def test_yaml_field_names_are_strings(self):
        """Test that all YAML field names are strings.

        Setup:
            - Import YAML field name constants

        Execute:
            - Check type of each constant

        Assert:
            - All YAML field names are strings
        """
        yaml_fields = [
            YAML_TITLE,
            YAML_AUTHOR,
            YAML_DATE,
            YAML_TEMPLATE_SLIDE_INDEX,
            YAML_THEME_COLOR,
            YAML_SLIDES,
            YAML_TEMPLATE_PATH,
            YAML_BULLETS,
            YAML_LAYOUT,
            YAML_NOTES,
            YAML_HEADERS,
            YAML_ROWS,
            YAML_FIRST_COL_WIDTH,
            YAML_TEXT,
            YAML_LEVEL,
            YAML_HIGHLIGHT,
            YAML_URL,
        ]
        for field in yaml_fields:
            with self.subTest(field=field):
                self.assertIsInstance(field, str)

    def test_yaml_field_names_lowercase(self):
        """Test that all YAML field names are lowercase (convention).

        Setup:
            - Import YAML field name constants

        Execute:
            - Check that each field equals its lowercase version

        Assert:
            - All YAML field names follow lowercase convention
        """
        yaml_fields = [
            YAML_TITLE,
            YAML_AUTHOR,
            YAML_DATE,
            YAML_TEMPLATE_SLIDE_INDEX,
            YAML_THEME_COLOR,
            YAML_SLIDES,
            YAML_TEMPLATE_PATH,
            YAML_BULLETS,
            YAML_LAYOUT,
            YAML_NOTES,
            YAML_HEADERS,
            YAML_ROWS,
            YAML_FIRST_COL_WIDTH,
            YAML_TEXT,
            YAML_LEVEL,
            YAML_HIGHLIGHT,
            YAML_URL,
        ]
        for field in yaml_fields:
            with self.subTest(field=field):
                self.assertEqual(field, field.lower())

    def test_yaml_field_names_not_empty(self):
        """Test that no YAML field name is empty.

        Setup:
            - Import YAML field name constants

        Execute:
            - Check that each field has length > 0

        Assert:
            - All YAML field names are non-empty
        """
        yaml_fields = [
            YAML_TITLE,
            YAML_AUTHOR,
            YAML_DATE,
            YAML_TEMPLATE_SLIDE_INDEX,
            YAML_THEME_COLOR,
            YAML_SLIDES,
            YAML_TEMPLATE_PATH,
            YAML_BULLETS,
            YAML_LAYOUT,
            YAML_NOTES,
            YAML_HEADERS,
            YAML_ROWS,
            YAML_FIRST_COL_WIDTH,
            YAML_TEXT,
            YAML_LEVEL,
            YAML_HIGHLIGHT,
            YAML_URL,
        ]
        for field in yaml_fields:
            with self.subTest(field=field):
                self.assertGreater(len(field), 0)


class TestDefaultValues(unittest.TestCase):
    """Test default value constants."""

    def test_default_title_not_empty(self):
        """Test that DEFAULT_TITLE is not empty.

        Setup:
            - Import DEFAULT_TITLE constant

        Execute:
            - Check that DEFAULT_TITLE has content

        Assert:
            - DEFAULT_TITLE is a non-empty string
        """
        self.assertIsInstance(DEFAULT_TITLE, str)
        self.assertGreater(len(DEFAULT_TITLE), 0)

    def test_default_template_slide_index_reasonable(self):
        """Test that DEFAULT_TEMPLATE_SLIDE_INDEX is a reasonable value.

        Setup:
            - Import DEFAULT_TEMPLATE_SLIDE_INDEX constant

        Execute:
            - Check value is non-negative and within reasonable range

        Assert:
            - DEFAULT_TEMPLATE_SLIDE_INDEX is >= 0 and < 50
        """
        self.assertIsInstance(DEFAULT_TEMPLATE_SLIDE_INDEX, int)
        self.assertGreaterEqual(DEFAULT_TEMPLATE_SLIDE_INDEX, 0)
        self.assertLess(DEFAULT_TEMPLATE_SLIDE_INDEX, 50)

    def test_default_bullet_level_is_zero(self):
        """Test that DEFAULT_BULLET_LEVEL is zero.

        Setup:
            - Import DEFAULT_BULLET_LEVEL constant

        Execute:
            - Check value is zero

        Assert:
            - DEFAULT_BULLET_LEVEL equals 0
        """
        self.assertEqual(DEFAULT_BULLET_LEVEL, 0)

    def test_default_section_header_max_length_reasonable(self):
        """Test that DEFAULT_SECTION_HEADER_MAX_LENGTH is reasonable.

        Setup:
            - Import DEFAULT_SECTION_HEADER_MAX_LENGTH constant

        Execute:
            - Check value is within reasonable range

        Assert:
            - DEFAULT_SECTION_HEADER_MAX_LENGTH is between 20 and 100 chars
        """
        self.assertIsInstance(DEFAULT_SECTION_HEADER_MAX_LENGTH, int)
        self.assertGreaterEqual(DEFAULT_SECTION_HEADER_MAX_LENGTH, 20)
        self.assertLessEqual(DEFAULT_SECTION_HEADER_MAX_LENGTH, 100)

    def test_vertical_anchor_middle_value(self):
        """Test that VERTICAL_ANCHOR_MIDDLE has expected value.

        Setup:
            - Import VERTICAL_ANCHOR_MIDDLE constant

        Execute:
            - Check value equals MSO_ANCHOR.MIDDLE enum

        Assert:
            - VERTICAL_ANCHOR_MIDDLE is the MSO_ANCHOR.MIDDLE enum value
        """
        from pptx.enum.text import MSO_ANCHOR

        self.assertEqual(VERTICAL_ANCHOR_MIDDLE, MSO_ANCHOR.MIDDLE)

    def test_link_blue_is_rgb(self):
        """LINK_BLUE should be an RGBColor instance with Google link-blue value."""
        self.assertIsInstance(LINK_BLUE, RGBColor)
        self.assertEqual(LINK_BLUE, RGBColor(0x1A, 0x73, 0xE8))

    def test_yaml_url_field(self):
        """YAML_URL should be the string 'url'."""
        self.assertEqual(YAML_URL, "url")
        self.assertIsInstance(YAML_URL, str)


# ---------------------------------------------------------------------------
# __dir__: includes lazily-resolved constant names (line 274)
# ---------------------------------------------------------------------------


class TestConstantsDir(unittest.TestCase):
    """Tests for the __dir__ hook that exposes lazy constant names."""

    def test_dir_includes_lazy_constant_names(self):
        """__dir__ includes the names of lazy constants."""
        names = constants_dir()
        # These names live in _LAZY_CONSTANTS and must appear in dir()
        self.assertIn("TABLE_HEADER_BG", names)
        self.assertIn("THEME_COLOR_MAP", names)
        self.assertIn("HIGHLIGHT_THEME_COLOR", names)

    def test_dir_includes_regular_constants(self):
        """__dir__ also includes ordinary module-level names."""
        names = constants_dir()
        self.assertIn("LAYOUT_BULLET", names)
        self.assertIn("LAYOUT_TABLE", names)

    def test_dir_returns_sorted_list(self):
        """__dir__ returns a sorted list of strings."""
        names = constants_dir()
        self.assertEqual(names, sorted(names))
        self.assertTrue(all(isinstance(n, str) for n in names))


if __name__ == "__main__":
    unittest.main()
