"""Tests for SlideGenerator layout-map inference, presentation preparation and layout fallbacks."""

import unittest
from unittest.mock import MagicMock, patch

from slides.generator import SlideGenerator
from slides.schema import DeckMetadata, SlideDeck


class TestInferLayoutMapFromTemplate(unittest.TestCase):
    """Tests for SlideGenerator.infer_layout_map_from_template."""

    def _make_mock_slide(self, layout_name: str) -> MagicMock:
        slide = MagicMock()
        slide.slide_layout.name = layout_name
        return slide

    @patch("slides.generator.Presentation")
    def test_breaker_and_object(self, mock_prs_cls):
        prs = MagicMock()
        prs.slides = [
            self._make_mock_slide("Breaker_Denim"),
            self._make_mock_slide("OBJECT"),
        ]
        mock_prs_cls.return_value = prs

        result = SlideGenerator.infer_layout_map_from_template("/fake.pptx")
        # breaker is the canonical key; section is aliased for backward compat
        self.assertEqual(result, {"breaker": 0, "section": 0, "bullet": 1, "table": 1})

    @patch("slides.generator.Presentation")
    def test_first_occurrence_wins(self, mock_prs_cls):
        prs = MagicMock()
        prs.slides = [
            self._make_mock_slide("Breaker_Denim"),
            self._make_mock_slide("OBJECT"),
            self._make_mock_slide("Breaker_Powder"),  # second breaker — ignored
            self._make_mock_slide("TITLE_AND_BODY"),  # second bullet — ignored
        ]
        mock_prs_cls.return_value = prs

        result = SlideGenerator.infer_layout_map_from_template("/fake.pptx")
        self.assertEqual(result["breaker"], 0)
        self.assertEqual(result["section"], 0)  # aliased from breaker
        self.assertEqual(result["bullet"], 1)

    @patch("slides.generator.Presentation")
    def test_section_not_aliased_when_section_header_present(self, mock_prs_cls):
        # slide-index path: SECTION_HEADER at index 2 should win over the breaker alias.
        prs = MagicMock()
        prs.slides = [
            self._make_mock_slide("Breaker_Denim"),
            self._make_mock_slide("OBJECT"),
            self._make_mock_slide("SECTION_HEADER"),
        ]
        mock_prs_cls.return_value = prs

        result = SlideGenerator.infer_layout_map_from_template("/fake.pptx")
        self.assertEqual(result["breaker"], 0)
        self.assertEqual(result["section"], 2)  # SECTION_HEADER wins, not aliased
        self.assertEqual(result["bullet"], 1)

    @patch("slides.generator.Presentation")
    def test_section_alias_applied_for_master_path(self, mock_prs_cls):
        # Master-based inference: alias fires so callers can pass section in layout_map.
        # _resolve_layouts_from_master maps section to the actual breaker layout object
        # at resolution time, so the placeholder index (0) is never used as a real index.
        prs = MagicMock()
        prs.slides = []

        mock_layout_breaker = MagicMock()
        mock_layout_breaker.name = "Breaker_Denim"
        mock_layout_bullet = MagicMock()
        mock_layout_bullet.name = "OBJECT"
        mock_master = MagicMock()
        mock_master.slide_layouts = [mock_layout_breaker, mock_layout_bullet]
        prs.slide_masters = [mock_master]

        mock_prs_cls.return_value = prs

        result = SlideGenerator.infer_layout_map_from_template("/fake.pptx")
        self.assertIn("breaker", result)
        self.assertIn("bullet", result)
        # section alias IS present — resolution uses layout object, not placeholder index
        self.assertIn("section", result)
        self.assertEqual(result["section"], result["breaker"])

    def test_resolve_layouts_aliases_section_to_breaker_object(self):
        # _resolve_layouts_from_master maps section → breaker layout object when
        # SECTION_HEADER is absent, so layout: section decks render with Breaker_*.
        breaker_layout = MagicMock()
        breaker_layout.name = "Breaker_Denim"
        bullet_layout = MagicMock()
        bullet_layout.name = "OBJECT"

        mock_master = MagicMock()
        mock_master.slide_layouts = [breaker_layout, bullet_layout]

        prs = MagicMock()
        prs.slide_masters = [mock_master]
        prs.slides = []

        layout_map = {"breaker": 0, "section": 0, "bullet": 0}
        resolved = SlideGenerator._resolve_layouts_from_master(prs, layout_map)

        # Both section and breaker resolve to the same breaker layout object
        self.assertIs(resolved["section"], breaker_layout)
        self.assertIs(resolved["breaker"], breaker_layout)
        self.assertIs(resolved["bullet"], bullet_layout)

    @patch("slides.generator.Presentation")
    def test_unrecognized_layouts_returns_none(self, mock_prs_cls):
        prs = MagicMock()
        prs.slides = [
            self._make_mock_slide("Some_Custom_Layout"),
            self._make_mock_slide("Another_Unknown"),
        ]
        mock_prs_cls.return_value = prs

        result = SlideGenerator.infer_layout_map_from_template("/fake.pptx")
        self.assertIsNone(result)

    @patch("slides.generator.Presentation")
    def test_table_aliases_bullet(self, mock_prs_cls):
        prs = MagicMock()
        prs.slides = [self._make_mock_slide("OBJECT")]
        mock_prs_cls.return_value = prs

        result = SlideGenerator.infer_layout_map_from_template("/fake.pptx")
        self.assertIn("table", result)
        self.assertEqual(result["table"], result["bullet"])

    @patch("slides.generator.Presentation")
    def test_title_only_mapping(self, mock_prs_cls):
        prs = MagicMock()
        prs.slides = [
            self._make_mock_slide("Title Slide with Streams"),
            self._make_mock_slide("OBJECT"),
        ]
        mock_prs_cls.return_value = prs

        result = SlideGenerator.infer_layout_map_from_template("/fake.pptx")
        self.assertEqual(result["title_only"], 0)

    @patch("slides.generator.Presentation")
    def test_empty_slides(self, mock_prs_cls):
        prs = MagicMock()
        prs.slides = []
        mock_prs_cls.return_value = prs

        result = SlideGenerator.infer_layout_map_from_template("/fake.pptx")
        self.assertIsNone(result)


class TestPreparePresentation(unittest.TestCase):
    """Cover _prepare_presentation error branches."""

    def setUp(self) -> None:
        self.generator = SlideGenerator(template_path="/fake/template.pptx")

    @patch("slides.generator.Presentation")
    def test_template_slide_index_out_of_bounds_plural(self, mock_prs_class: MagicMock) -> None:
        """Out-of-bounds index with multiple slides uses plural 'slides'."""
        mock_prs = MagicMock()
        mock_prs_class.return_value = mock_prs
        mock_slides = MagicMock()
        mock_slides.__len__ = MagicMock(return_value=3)
        mock_prs.slides = mock_slides

        deck = SlideDeck(
            metadata=DeckMetadata(title="Test", template_slide_index=5),
            slides=[],
        )

        with self.assertRaises(ValueError) as ctx:
            self.generator._prepare_presentation(deck)

        self.assertIn("out of bounds", str(ctx.exception))
        self.assertIn("3 slides", str(ctx.exception))

    @patch("slides.generator.Presentation")
    def test_template_slide_index_out_of_bounds_singular(self, mock_prs_class: MagicMock) -> None:
        """Out-of-bounds index with 1 slide uses singular 'slide'."""
        mock_prs = MagicMock()
        mock_prs_class.return_value = mock_prs
        mock_slides = MagicMock()
        mock_slides.__len__ = MagicMock(return_value=1)
        mock_prs.slides = mock_slides

        deck = SlideDeck(
            metadata=DeckMetadata(title="Test", template_slide_index=1),
            slides=[],
        )

        with self.assertRaises(ValueError) as ctx:
            self.generator._prepare_presentation(deck)

        self.assertIn("out of bounds", str(ctx.exception))
        # Singular: "1 slide" not "1 slides"
        self.assertIn("1 slide)", str(ctx.exception))
        self.assertNotIn("1 slides", str(ctx.exception))

    def test_no_template_raises_value_error(self) -> None:
        """Deck and generator both without template raises ValueError."""
        generator = SlideGenerator(template_path=None)
        deck = SlideDeck(
            metadata=DeckMetadata(title="Test"),
            slides=[],
            template_path=None,
        )

        with self.assertRaises(ValueError) as ctx:
            generator._prepare_presentation(deck)

        self.assertIn("No template path provided", str(ctx.exception))

    @patch("slides.generator.Presentation")
    def test_deck_template_path_takes_priority(self, mock_prs_class: MagicMock) -> None:
        """Deck's template_path is used over generator's when both set."""
        mock_prs = MagicMock()
        mock_prs_class.return_value = mock_prs
        mock_slides = MagicMock()
        mock_slides.__len__ = MagicMock(return_value=12)
        # Need to support iteration for the keep-only-template loop
        mock_sld_ids = [MagicMock(rId=f"rId{i}") for i in range(12)]
        mock_slides._sldIdLst = mock_sld_ids
        mock_slides.__getitem__ = MagicMock(return_value=MagicMock())
        mock_prs.slides = mock_slides
        mock_prs.part = MagicMock()

        deck = SlideDeck(
            metadata=DeckMetadata(title="Test"),
            slides=[],
            template_path="/deck/template.pptx",
        )

        self.generator._prepare_presentation(deck)

        mock_prs_class.assert_called_once_with("/deck/template.pptx")


class TestEmptyLayoutMapFallbackError(unittest.TestCase):
    """Cover line 1087: empty layout_map with invalid template_slide_index raises ValueError."""

    def setUp(self) -> None:
        self.generator = SlideGenerator(template_path="/fake/template.pptx")

    @patch("slides.generator.Presentation")
    def test_empty_layout_map_invalid_fallback_raises_value_error(
        self, mock_prs_class: MagicMock
    ) -> None:
        """Empty layout_map with out-of-bounds template_slide_index raises ValueError."""
        mock_prs = MagicMock()
        mock_prs_class.return_value = mock_prs
        mock_prs.slides.__len__ = MagicMock(return_value=2)

        deck = SlideDeck(
            metadata=DeckMetadata(
                title="Test",
                template_slide_index=99,  # out of bounds
                layout_map={},  # empty — no named layouts
            ),
            slides=[],
        )

        with self.assertRaises(ValueError) as ctx:
            self.generator._prepare_presentation(deck)

        msg = str(ctx.exception)
        self.assertIn("layout_map is empty", msg)
        self.assertIn("template_slide_index=99", msg)

    @patch("slides.generator.Presentation")
    def test_empty_layout_map_valid_fallback_does_not_raise(
        self, mock_prs_class: MagicMock
    ) -> None:
        """Empty layout_map with valid template_slide_index uses fallback without raising."""
        mock_prs = MagicMock()
        mock_prs_class.return_value = mock_prs

        # Set up prs.slides with 2 slides
        mock_slide_0 = MagicMock()
        mock_slide_0.slide_layout = MagicMock()
        mock_slides_list = [mock_slide_0, MagicMock()]

        mock_prs.slides.__len__ = MagicMock(return_value=2)
        mock_prs.slides.__getitem__ = MagicMock(side_effect=lambda i: mock_slides_list[i])

        with patch.object(self.generator, "_delete_all_slides"):
            deck = SlideDeck(
                metadata=DeckMetadata(
                    title="Test",
                    template_slide_index=0,  # valid index
                    layout_map={},  # empty but fallback is valid
                ),
                slides=[],
            )

            # Should not raise — fallback_layout comes from template_slide_index=0
            result = self.generator._prepare_presentation(deck)
            self.assertIsNotNone(result)


class TestInferLayoutMapNoBulletLayout(unittest.TestCase):
    """Cover the branch where LAYOUT_BULLET is absent from scan result (branch 183->189)."""

    @patch("slides.generator.Presentation")
    def test_no_bullet_layout_skips_table_alias(self, mock_prs_cls):
        """When scan finds only section-type layouts and no OBJECT, table alias is not added."""
        prs = MagicMock()
        # Only a Title Slide layout — maps to title_only, not bullet
        slide = MagicMock()
        slide.slide_layout.name = "Title Slide with Streams"
        slides_mock = MagicMock()
        slides_mock.__iter__ = MagicMock(return_value=iter([slide]))
        prs.slides = slides_mock
        prs.slide_masters = []
        mock_prs_cls.return_value = prs

        result = SlideGenerator.infer_layout_map_from_template("/fake.pptx")
        # The mock template holds a recognised layout, so inference must produce a
        # mapping — assert unconditionally rather than guarding on None, or the
        # test would silently pass without checking anything.
        self.assertIsNotNone(result)
        self.assertIn("title_only", result)
        # No bullet layout was found, so the table alias must not be added.
        self.assertNotIn("table", result)
