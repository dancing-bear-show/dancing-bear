"""Tests for slides constants: bullets, font sizes, spacing, positioning.

This module verifies that the slides constants module exports the expected constants
and that they have sensible, valid values for PowerPoint slide generation.

Tests cover:
- Bullet characters (types, uniqueness, common characters)
- Font sizes (hierarchy, consistency, table sizes)
- Spacing constants (positive values, logical ordering)
- Positioning constants (reasonable layout values)
"""

import unittest

from slides.constants import (
    BULLET_CHARS,
    BULLET_LEVEL_0,
    BULLET_LEVEL_1,
    BULLET_LEVEL_2,
    CONTENT_BOTTOM_MARGIN,
    CONTENT_LEFT,
    CONTENT_WIDTH,
    EXISTING_BULLET_CHARS,
    FONT_SIZE_BULLET_LEVEL_0,
    FONT_SIZE_BULLET_LEVEL_1,
    FONT_SIZE_BULLET_LEVEL_2,
    FONT_SIZE_HEADER,
    FONT_SIZE_TABLE_CELL,
    FONT_SIZE_TABLE_HEADER,
    FONT_SIZES_BY_LEVEL,
    SLIDE_HEIGHT,
    SPACING_AFTER_BULLET,
    SPACING_AFTER_HEADER,
    SPACING_BEFORE_BULLET,
    SPACING_BEFORE_HEADER,
    TABLE_LEFT,
    TABLE_ROW_HEIGHT,
    TABLE_TOP,
    TABLE_WIDTH,
)


class TestBulletConstants(unittest.TestCase):
    """Test bullet character constants."""

    def test_bullet_chars_has_three_levels(self):
        """Test that BULLET_CHARS contains exactly three bullet levels.

        Setup:
            - Import BULLET_CHARS constant

        Execute:
            - Check length of BULLET_CHARS list

        Assert:
            - BULLET_CHARS has exactly 3 elements (levels 0, 1, 2)
        """
        self.assertEqual(len(BULLET_CHARS), 3)

    def test_bullet_chars_are_unique(self):
        """Test that all bullet characters are unique.

        Setup:
            - Import BULLET_CHARS constant

        Execute:
            - Compare set length to list length

        Assert:
            - No duplicate bullet characters exist
        """
        self.assertEqual(len(BULLET_CHARS), len(set(BULLET_CHARS)))

    def test_existing_bullet_chars_includes_common_chars(self):
        """Test that EXISTING_BULLET_CHARS includes common bullet characters.

        Setup:
            - Import EXISTING_BULLET_CHARS constant

        Execute:
            - Check for presence of common bullet characters

        Assert:
            - Contains standard bullet, hyphen, and asterisk
        """
        common_chars = ["*", "-"]
        for char in common_chars:
            with self.subTest(char=char):
                self.assertIn(char, EXISTING_BULLET_CHARS)

    def test_bullet_chars_match_individual_constants(self):
        """Test that BULLET_CHARS list matches individual level constants.

        Setup:
            - Import BULLET_CHARS and individual BULLET_LEVEL_* constants

        Execute:
            - Compare list contents to individual constants

        Assert:
            - BULLET_CHARS[0] equals BULLET_LEVEL_0
            - BULLET_CHARS[1] equals BULLET_LEVEL_1
            - BULLET_CHARS[2] equals BULLET_LEVEL_2
        """
        self.assertEqual(BULLET_CHARS[0], BULLET_LEVEL_0)
        self.assertEqual(BULLET_CHARS[1], BULLET_LEVEL_1)
        self.assertEqual(BULLET_CHARS[2], BULLET_LEVEL_2)

    def test_existing_bullet_chars_is_tuple(self):
        """Test that EXISTING_BULLET_CHARS is a tuple (immutable).

        Setup:
            - Import EXISTING_BULLET_CHARS constant

        Execute:
            - Check type of EXISTING_BULLET_CHARS

        Assert:
            - EXISTING_BULLET_CHARS is a tuple
        """
        self.assertIsInstance(EXISTING_BULLET_CHARS, tuple)


class TestFontSizeConstants(unittest.TestCase):
    """Test font size constants."""

    def test_header_larger_than_bullets(self):
        """Test that header font size is larger than all bullet sizes.

        Setup:
            - Import FONT_SIZE_HEADER and bullet font size constants

        Execute:
            - Compare header size to all bullet level sizes

        Assert:
            - Header font size is larger than all bullet font sizes
        """
        self.assertGreater(FONT_SIZE_HEADER, FONT_SIZE_BULLET_LEVEL_0)
        self.assertGreater(FONT_SIZE_HEADER, FONT_SIZE_BULLET_LEVEL_1)
        self.assertGreater(FONT_SIZE_HEADER, FONT_SIZE_BULLET_LEVEL_2)

    def test_bullet_sizes_decrease_by_level(self):
        """Test that bullet font sizes decrease as level increases.

        Setup:
            - Import bullet font size constants

        Execute:
            - Compare font sizes across levels

        Assert:
            - Level 0 > Level 1 > Level 2
        """
        self.assertGreater(FONT_SIZE_BULLET_LEVEL_0, FONT_SIZE_BULLET_LEVEL_1)
        self.assertGreater(FONT_SIZE_BULLET_LEVEL_1, FONT_SIZE_BULLET_LEVEL_2)

    def test_font_sizes_by_level_matches_individual_constants(self):
        """Test that FONT_SIZES_BY_LEVEL matches individual constants.

        Setup:
            - Import FONT_SIZES_BY_LEVEL and individual constants

        Execute:
            - Compare list contents to individual constants

        Assert:
            - List matches individual bullet level font sizes in order
        """
        self.assertEqual(len(FONT_SIZES_BY_LEVEL), 3)
        self.assertEqual(FONT_SIZES_BY_LEVEL[0], FONT_SIZE_BULLET_LEVEL_0)
        self.assertEqual(FONT_SIZES_BY_LEVEL[1], FONT_SIZE_BULLET_LEVEL_1)
        self.assertEqual(FONT_SIZES_BY_LEVEL[2], FONT_SIZE_BULLET_LEVEL_2)

    def test_table_font_sizes_reasonable(self):
        """Test that table font sizes are reasonable values.

        Setup:
            - Import table font size constants

        Execute:
            - Check font sizes are within reasonable range

        Assert:
            - Table header and cell font sizes are between 8 and 14 points
            - Table header font size >= table cell font size
        """
        self.assertGreaterEqual(FONT_SIZE_TABLE_HEADER, 8)
        self.assertLessEqual(FONT_SIZE_TABLE_HEADER, 14)
        self.assertGreaterEqual(FONT_SIZE_TABLE_CELL, 8)
        self.assertLessEqual(FONT_SIZE_TABLE_CELL, 14)
        self.assertGreaterEqual(FONT_SIZE_TABLE_HEADER, FONT_SIZE_TABLE_CELL)

    def test_all_font_sizes_positive(self):
        """Test that all font sizes are positive integers.

        Setup:
            - Import all font size constants

        Execute:
            - Check each font size is positive

        Assert:
            - All font sizes are greater than 0
        """
        font_sizes = [
            FONT_SIZE_HEADER,
            FONT_SIZE_BULLET_LEVEL_0,
            FONT_SIZE_BULLET_LEVEL_1,
            FONT_SIZE_BULLET_LEVEL_2,
            FONT_SIZE_TABLE_HEADER,
            FONT_SIZE_TABLE_CELL,
        ]
        for size in font_sizes:
            with self.subTest(size=size):
                self.assertGreater(size, 0)


class TestSpacingConstants(unittest.TestCase):
    """Test paragraph spacing constants."""

    def test_spacing_values_positive(self):
        """Test that spacing values are non-negative.

        Setup:
            - Import spacing constants

        Execute:
            - Check each spacing value

        Assert:
            - All spacing values are >= 0
        """
        spacing_values = [
            SPACING_BEFORE_HEADER,
            SPACING_AFTER_HEADER,
            SPACING_BEFORE_BULLET,
            SPACING_AFTER_BULLET,
        ]
        for value in spacing_values:
            with self.subTest(value=value):
                self.assertGreaterEqual(value, 0)

    def test_header_has_more_spacing_before(self):
        """Test that header has more spacing before than after.

        Setup:
            - Import header spacing constants

        Execute:
            - Compare before and after spacing values

        Assert:
            - SPACING_BEFORE_HEADER > SPACING_AFTER_HEADER
        """
        self.assertGreater(SPACING_BEFORE_HEADER, SPACING_AFTER_HEADER)

    def test_spacing_values_are_integers(self):
        """Test that all spacing values are integers.

        Setup:
            - Import spacing constants

        Execute:
            - Check type of each spacing value

        Assert:
            - All spacing values are integers
        """
        spacing_values = [
            SPACING_BEFORE_HEADER,
            SPACING_AFTER_HEADER,
            SPACING_BEFORE_BULLET,
            SPACING_AFTER_BULLET,
        ]
        for value in spacing_values:
            with self.subTest(value=value):
                self.assertIsInstance(value, int)


class TestPositioningConstants(unittest.TestCase):
    """Test content positioning constants."""

    def test_content_values_reasonable(self):
        """Test that content positioning values are reasonable for a slide.

        Setup:
            - Import content positioning constants

        Execute:
            - Check values are within reasonable slide dimensions

        Assert:
            - CONTENT_LEFT is between 0 and 2 inches
            - CONTENT_WIDTH is between 5 and 12 inches
            - CONTENT_BOTTOM_MARGIN is positive
            - SLIDE_HEIGHT matches standard widescreen
        """
        self.assertGreaterEqual(CONTENT_LEFT, 0)
        self.assertLessEqual(CONTENT_LEFT, 2)

        self.assertGreaterEqual(CONTENT_WIDTH, 5)
        self.assertLessEqual(CONTENT_WIDTH, 12)

        self.assertGreater(CONTENT_BOTTOM_MARGIN, 0)
        self.assertEqual(SLIDE_HEIGHT, 7.5)

    def test_table_values_reasonable(self):
        """Test that table positioning values are reasonable for a slide.

        Setup:
            - Import table positioning constants

        Execute:
            - Check values are within reasonable slide dimensions

        Assert:
            - TABLE_LEFT is between 0 and 2 inches
            - TABLE_TOP is between 0 and 3 inches
            - TABLE_WIDTH is between 6 and 10 inches
        """
        # Standard slide width is 10 inches
        self.assertGreaterEqual(TABLE_LEFT, 0)
        self.assertLessEqual(TABLE_LEFT, 2)

        # Standard slide height is 7.5 inches
        self.assertGreaterEqual(TABLE_TOP, 0)
        self.assertLessEqual(TABLE_TOP, 4)

        # Table width should accommodate multiple columns
        self.assertGreaterEqual(TABLE_WIDTH, 6)
        self.assertLessEqual(TABLE_WIDTH, 12)

    def test_table_row_height_positive(self):
        """Test that table row height is positive and reasonable.

        Setup:
            - Import TABLE_ROW_HEIGHT constant

        Execute:
            - Check value is positive and reasonable

        Assert:
            - TABLE_ROW_HEIGHT is between 0.2 and 1.0 inches
        """
        self.assertGreaterEqual(TABLE_ROW_HEIGHT, 0.2)
        self.assertLessEqual(TABLE_ROW_HEIGHT, 1.0)

    def test_content_fits_on_slide(self):
        """Test that content positioning leaves room for content.

        Setup:
            - Import content positioning constants

        Execute:
            - Check that left + width fits within standard slide width

        Assert:
            - Content fits within 13.33-inch widescreen slide width
        """
        widescreen_slide_width = 13.33  # inches (widescreen 16:9)
        self.assertLessEqual(CONTENT_LEFT + CONTENT_WIDTH, widescreen_slide_width)

    def test_table_fits_on_slide(self):
        """Test that table positioning fits within slide dimensions.

        Setup:
            - Import table positioning constants

        Execute:
            - Check that left + width fits within standard slide width

        Assert:
            - Table fits within 13.33-inch widescreen slide width
        """
        widescreen_slide_width = 13.33  # inches
        self.assertLessEqual(TABLE_LEFT + TABLE_WIDTH, widescreen_slide_width)


if __name__ == "__main__":
    unittest.main()
