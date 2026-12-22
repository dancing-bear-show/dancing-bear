"""Tests for slides constants: table colors, theme color map, layouts.

This module verifies that the slides constants module exports the expected constants
and that they have sensible, valid values for PowerPoint slide generation.

Tests cover:
- Table colors (RGB instances, contrast)
- Theme color mapping (completeness, defaults)
- Layout constants (valid layouts, string types)
"""

import unittest

from pptx.dml.color import RGBColor
from pptx.enum.dml import MSO_THEME_COLOR

from slides.constants import (
    DEFAULT_THEME_COLOR,
    HIGHLIGHT_THEME_COLOR,
    LAYOUT_BULLET,
    LAYOUT_SECTION,
    LAYOUT_TABLE,
    LAYOUT_TITLE_ONLY,
    TABLE_HEADER_BG,
    TABLE_ROW_EVEN_BG,
    TABLE_ROW_ODD_BG,
    THEME_COLOR_MAP,
    VALID_LAYOUTS,
)


class TestTableColorConstants(unittest.TestCase):
    """Test table color constants."""

    def test_colors_are_rgb_color_instances(self):
        """Test that all table colors are RGBColor instances.

        Setup:
            - Import table color constants

        Execute:
            - Check type of each color constant

        Assert:
            - All colors are RGBColor instances
        """
        self.assertIsInstance(TABLE_HEADER_BG, RGBColor)
        self.assertIsInstance(TABLE_ROW_EVEN_BG, RGBColor)
        self.assertIsInstance(TABLE_ROW_ODD_BG, RGBColor)

    def test_header_distinct_from_rows(self):
        """Test that header background is visually distinct from row backgrounds.

        Setup:
            - Import table color constants

        Execute:
            - Calculate brightness of each color (sum of RGB components)

        Assert:
            - Header brightness differs from row brightness (visual distinction)
            - Header is lighter than rows (stands out in dark theme)
        """

        # Calculate simple brightness as sum of RGB components
        def brightness(color):
            return color[0] + color[1] + color[2]

        header_brightness = brightness(TABLE_HEADER_BG)
        even_brightness = brightness(TABLE_ROW_EVEN_BG)
        odd_brightness = brightness(TABLE_ROW_ODD_BG)

        # Header should be lighter than rows (stands out in dark theme)
        # Higher brightness value = lighter color
        self.assertGreater(header_brightness, max(even_brightness, odd_brightness))

    def test_alternating_row_colors_different(self):
        """Test that even and odd row colors are different.

        Setup:
            - Import row color constants

        Execute:
            - Compare even and odd row colors

        Assert:
            - Even and odd row colors are not equal
        """
        self.assertNotEqual(TABLE_ROW_EVEN_BG, TABLE_ROW_ODD_BG)

    def test_colors_have_valid_rgb_values(self):
        """Test that all color components are valid (0-255).

        Setup:
            - Import table color constants

        Execute:
            - Check each RGB component is in valid range

        Assert:
            - All RGB values are between 0 and 255
        """
        colors = [TABLE_HEADER_BG, TABLE_ROW_EVEN_BG, TABLE_ROW_ODD_BG]
        for color in colors:
            with self.subTest(color=color):
                for component in [color[0], color[1], color[2]]:
                    self.assertGreaterEqual(component, 0)
                    self.assertLessEqual(component, 255)


class TestThemeColorMap(unittest.TestCase):
    """Test theme color mapping constants."""

    def test_all_theme_colors_present(self):
        """Test that all expected theme colors are present in the map.

        Setup:
            - Import THEME_COLOR_MAP constant

        Execute:
            - Check for presence of all expected theme color keys

        Assert:
            - All LIGHT, DARK, and ACCENT colors are present
        """
        expected_keys = [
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
        for key in expected_keys:
            with self.subTest(key=key):
                self.assertIn(key, THEME_COLOR_MAP)

    def test_default_theme_color_in_map(self):
        """Test that DEFAULT_THEME_COLOR is a valid key in THEME_COLOR_MAP.

        Setup:
            - Import DEFAULT_THEME_COLOR and THEME_COLOR_MAP

        Execute:
            - Check if DEFAULT_THEME_COLOR is in THEME_COLOR_MAP keys

        Assert:
            - DEFAULT_THEME_COLOR is a valid theme color key
        """
        self.assertIn(DEFAULT_THEME_COLOR, THEME_COLOR_MAP)

    def test_highlight_theme_color_is_accent(self):
        """Test that HIGHLIGHT_THEME_COLOR is an accent color.

        Setup:
            - Import HIGHLIGHT_THEME_COLOR constant

        Execute:
            - Check if HIGHLIGHT_THEME_COLOR is an MSO_THEME_COLOR accent

        Assert:
            - HIGHLIGHT_THEME_COLOR is one of the ACCENT colors
        """
        accent_colors = [
            MSO_THEME_COLOR.ACCENT_1,
            MSO_THEME_COLOR.ACCENT_2,
            MSO_THEME_COLOR.ACCENT_3,
            MSO_THEME_COLOR.ACCENT_4,
            MSO_THEME_COLOR.ACCENT_5,
            MSO_THEME_COLOR.ACCENT_6,
        ]
        self.assertIn(HIGHLIGHT_THEME_COLOR, accent_colors)

    def test_theme_color_map_values_are_mso_theme_color(self):
        """Test that all THEME_COLOR_MAP values are MSO_THEME_COLOR enum values.

        Setup:
            - Import THEME_COLOR_MAP constant

        Execute:
            - Check type of each value in the map

        Assert:
            - All values are MSO_THEME_COLOR enum members
        """
        for key, value in THEME_COLOR_MAP.items():
            with self.subTest(key=key):
                self.assertIsInstance(value, type(MSO_THEME_COLOR.LIGHT_1))


class TestLayoutConstants(unittest.TestCase):
    """Test layout type constants."""

    def test_valid_layouts_list(self):
        """Test that VALID_LAYOUTS contains all expected layout types.

        Setup:
            - Import layout constants

        Execute:
            - Check VALID_LAYOUTS contains all individual layout constants

        Assert:
            - All layout type constants are in VALID_LAYOUTS
        """
        self.assertIn(LAYOUT_BULLET, VALID_LAYOUTS)
        self.assertIn(LAYOUT_TABLE, VALID_LAYOUTS)
        self.assertIn(LAYOUT_TITLE_ONLY, VALID_LAYOUTS)
        self.assertIn(LAYOUT_SECTION, VALID_LAYOUTS)

    def test_layout_values_are_strings(self):
        """Test that all layout values are strings.

        Setup:
            - Import layout constants

        Execute:
            - Check type of each layout constant

        Assert:
            - All layout constants are strings
        """
        layouts = [LAYOUT_BULLET, LAYOUT_TABLE, LAYOUT_TITLE_ONLY, LAYOUT_SECTION]
        for layout in layouts:
            with self.subTest(layout=layout):
                self.assertIsInstance(layout, str)

    def test_valid_layouts_no_duplicates(self):
        """Test that VALID_LAYOUTS has no duplicate entries.

        Setup:
            - Import VALID_LAYOUTS constant

        Execute:
            - Compare list length to set length

        Assert:
            - No duplicate layout values
        """
        self.assertEqual(len(VALID_LAYOUTS), len(set(VALID_LAYOUTS)))

    def test_layout_values_are_lowercase(self):
        """Test that all layout values are lowercase.

        Setup:
            - Import layout constants

        Execute:
            - Check that each layout value equals its lowercase version

        Assert:
            - All layout values are lowercase
        """
        for layout in VALID_LAYOUTS:
            with self.subTest(layout=layout):
                self.assertEqual(layout, layout.lower())


if __name__ == "__main__":
    unittest.main()
