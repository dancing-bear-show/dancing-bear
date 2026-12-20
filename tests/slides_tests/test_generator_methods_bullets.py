"""Tests for SlideGenerator bullet helpers: add bullets below and native bullets.

These classes use names that conflict with the per-module mixin test files
(test__table.py, test__styling.py, test__shape_utils.py), which test the same
underlying methods via their mixin interfaces. These tests exercise the same
methods as exposed through SlideGenerator.
"""

import unittest
from unittest.mock import MagicMock, patch

from lxml import etree
from pptx.enum.dml import MSO_THEME_COLOR
from pptx.util import Pt

from slides.constants import FONT_SIZE_HEADER, SPACING_AFTER_BULLET, SPACING_BEFORE_BULLET
from slides.generator import SlideGenerator
from slides.schema import BulletItem


class TestAddBulletsBelow(unittest.TestCase):
    """Cover _add_bullets_below method fully (lines 564-591)."""

    def setUp(self) -> None:
        self.generator = SlideGenerator(template_path="/fake/template.pptx")

    def _make_mock_slide(self) -> tuple:
        """Return (mock_slide, mock_text_frame) with paragraph tracking."""
        mock_slide = MagicMock()
        mock_tf = MagicMock()
        mock_tf.paragraphs = [MagicMock()]

        mock_textbox = MagicMock()
        mock_textbox.text_frame = mock_tf
        mock_slide.shapes.add_textbox = MagicMock(return_value=mock_textbox)

        return mock_slide, mock_tf

    def test_adds_string_bullets(self) -> None:
        """String bullets are formatted as level-0 bullets."""
        mock_slide, mock_tf = self._make_mock_slide()

        self.generator._add_bullets_below(
            mock_slide,
            ["First note", "Second note"],
            MSO_THEME_COLOR.LIGHT_2,
            top_inches=3.0,
        )

        # Textbox should be added to slide
        mock_slide.shapes.add_textbox.assert_called_once()
        # Should have word_wrap enabled
        self.assertTrue(mock_tf.word_wrap)

    def test_adds_bullet_item_objects(self) -> None:
        """BulletItem objects are formatted with their level and highlights."""
        mock_slide, _ = self._make_mock_slide()

        bullets = [
            BulletItem(text="Highlighted item", level=1, highlight=["Highlighted"]),
        ]

        with patch.object(self.generator, "_add_text_to_paragraph") as mock_add_text:
            self.generator._add_bullets_below(
                mock_slide,
                bullets,
                MSO_THEME_COLOR.LIGHT_2,
                top_inches=2.5,
            )
            mock_add_text.assert_called_once()
            style = mock_add_text.call_args.args[2]
            # Check highlights were passed through
            self.assertFalse(style.bold)
            self.assertEqual(style.highlights, ["Highlighted"])

    def test_section_header_bullet_gets_header_font_size(self) -> None:
        """A bullet ending with ':' is treated as a section header."""
        mock_slide, _ = self._make_mock_slide()

        bullets = [BulletItem(text="Details:", level=0)]

        with patch.object(self.generator, "_add_text_to_paragraph") as mock_add_text:
            self.generator._add_bullets_below(
                mock_slide,
                bullets,
                MSO_THEME_COLOR.LIGHT_2,
                top_inches=2.0,
            )
            mock_add_text.assert_called_once()
            style = mock_add_text.call_args.args[2]
            # Font size should be header size
            self.assertEqual(style.font_size, Pt(FONT_SIZE_HEADER))
            # bold should be True
            self.assertTrue(style.bold)

    def test_mixed_string_and_bullet_items(self) -> None:
        """Mix of strings and BulletItem objects processes correctly."""
        mock_slide, _ = self._make_mock_slide()

        bullets = [
            "Plain string",
            BulletItem(text="Level 2 item", level=2),
        ]

        with patch.object(self.generator, "_add_text_to_paragraph") as mock_add_text:
            self.generator._add_bullets_below(
                mock_slide,
                bullets,
                MSO_THEME_COLOR.LIGHT_2,
                top_inches=3.5,
            )
            self.assertEqual(mock_add_text.call_count, 2)

    def test_remaining_height_minimum(self) -> None:
        """When top_inches is very high, remaining height is clamped to 0.5."""
        mock_slide, _ = self._make_mock_slide()

        self.generator._add_bullets_below(
            mock_slide,
            ["A note"],
            MSO_THEME_COLOR.LIGHT_2,
            top_inches=6.0,  # > 5.0, so remaining = max(5.0 - 6.0, 0.5) = 0.5
        )

        mock_slide.shapes.add_textbox.assert_called_once()

    def test_spacing_set_on_paragraphs(self) -> None:
        """Space before/after is set for each bullet paragraph."""
        mock_slide, mock_tf = self._make_mock_slide()
        mock_para = mock_tf.paragraphs[0]

        self.generator._add_bullets_below(
            mock_slide,
            ["Single bullet"],
            MSO_THEME_COLOR.LIGHT_2,
            top_inches=2.0,
        )

        self.assertEqual(mock_para.space_before, Pt(SPACING_BEFORE_BULLET))
        self.assertEqual(mock_para.space_after, Pt(SPACING_AFTER_BULLET))


class TestApplyNativeBullet(unittest.TestCase):
    """Cover _apply_native_bullet method (lines 369-396)."""

    def setUp(self) -> None:
        self.generator = SlideGenerator(template_path="/fake/template.pptx")
        self.nsmap = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
        self.ns = self.nsmap["a"]

    def test_creates_ppr_and_applies_level0_bullet(self) -> None:
        """Creates pPr when missing and applies level-0 bullet character."""
        p_elem = etree.Element(f"{{{self.ns}}}p")
        etree.SubElement(p_elem, f"{{{self.ns}}}r")

        paragraph = MagicMock()
        paragraph._p = p_elem

        self.generator._apply_native_bullet(paragraph, level=0)

        p_pr = p_elem.find("a:pPr", self.nsmap)
        self.assertIsNotNone(p_pr)
        # pPr should be inserted as first child
        self.assertEqual(next(iter(p_elem)).tag, f"{{{self.ns}}}pPr")
        # Level attribute
        self.assertEqual(p_pr.get("lvl"), "0")
        # Indent and margin
        self.assertEqual(p_pr.get("indent"), str(-457200))
        self.assertEqual(p_pr.get("marL"), str(457200))
        # Bullet character
        bu_char = p_pr.find("a:buChar", self.nsmap)
        self.assertIsNotNone(bu_char)
        self.assertEqual(bu_char.get("char"), "•")  # •

    def test_applies_level1_bullet(self) -> None:
        """Level-1 bullet uses open circle and correct margin."""
        p_elem = etree.Element(f"{{{self.ns}}}p")
        paragraph = MagicMock()
        paragraph._p = p_elem

        self.generator._apply_native_bullet(paragraph, level=1)

        p_pr = p_elem.find("a:pPr", self.nsmap)
        self.assertEqual(p_pr.get("lvl"), "1")
        self.assertEqual(p_pr.get("marL"), str(914400))
        bu_char = p_pr.find("a:buChar", self.nsmap)
        self.assertEqual(bu_char.get("char"), "◦")  # ◦

    def test_applies_level2_bullet(self) -> None:
        """Level-2 bullet uses small square and correct margin."""
        p_elem = etree.Element(f"{{{self.ns}}}p")
        paragraph = MagicMock()
        paragraph._p = p_elem

        self.generator._apply_native_bullet(paragraph, level=2)

        p_pr = p_elem.find("a:pPr", self.nsmap)
        self.assertEqual(p_pr.get("lvl"), "2")
        self.assertEqual(p_pr.get("marL"), str(1371600))
        bu_char = p_pr.find("a:buChar", self.nsmap)
        self.assertEqual(bu_char.get("char"), "▪")  # ▪

    def test_uses_existing_ppr(self) -> None:
        """When pPr already exists, reuses it instead of creating new one."""
        p_elem = etree.Element(f"{{{self.ns}}}p")
        existing_ppr = etree.SubElement(p_elem, f"{{{self.ns}}}pPr")

        paragraph = MagicMock()
        paragraph._p = p_elem

        self.generator._apply_native_bullet(paragraph, level=0)

        # Should still be only one pPr
        pprs = p_elem.findall("a:pPr", self.nsmap)
        self.assertEqual(len(pprs), 1)
        self.assertIs(pprs[0], existing_ppr)

    def test_removes_existing_bunone_before_adding_buchar(self) -> None:
        """Existing buNone is removed before adding buChar."""
        p_elem = etree.Element(f"{{{self.ns}}}p")
        p_pr = etree.SubElement(p_elem, f"{{{self.ns}}}pPr")
        etree.SubElement(p_pr, f"{{{self.ns}}}buNone")

        paragraph = MagicMock()
        paragraph._p = p_elem

        self.generator._apply_native_bullet(paragraph, level=0)

        bu_none = p_pr.find("a:buNone", self.nsmap)
        self.assertIsNone(bu_none)
        bu_char = p_pr.find("a:buChar", self.nsmap)
        self.assertIsNotNone(bu_char)

    def test_replaces_existing_buchar(self) -> None:
        """Existing buChar is removed and replaced with new one."""
        p_elem = etree.Element(f"{{{self.ns}}}p")
        p_pr = etree.SubElement(p_elem, f"{{{self.ns}}}pPr")
        old_bu = etree.SubElement(p_pr, f"{{{self.ns}}}buChar")
        old_bu.set("char", "X")

        paragraph = MagicMock()
        paragraph._p = p_elem

        self.generator._apply_native_bullet(paragraph, level=1)

        bu_chars = p_pr.findall("a:buChar", self.nsmap)
        self.assertEqual(len(bu_chars), 1)
        self.assertEqual(bu_chars[0].get("char"), "◦")

    def test_fallback_bullet_for_unknown_level(self) -> None:
        """Unknown level falls back to default bullet and indent."""
        p_elem = etree.Element(f"{{{self.ns}}}p")
        paragraph = MagicMock()
        paragraph._p = p_elem

        self.generator._apply_native_bullet(paragraph, level=5)

        p_pr = p_elem.find("a:pPr", self.nsmap)
        self.assertEqual(p_pr.get("lvl"), "5")
        # Falls back to default 457200
        self.assertEqual(p_pr.get("indent"), str(-457200))
        self.assertEqual(p_pr.get("marL"), str(457200))
        bu_char = p_pr.find("a:buChar", self.nsmap)
        self.assertEqual(bu_char.get("char"), "•")  # default •
