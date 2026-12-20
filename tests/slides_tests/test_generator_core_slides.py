"""Tests for SlideGenerator multi-slide, first-slide, table and bullet slide generation."""

import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from pptx.enum.shapes import MSO_SHAPE_TYPE

from slides.generator import SlideGenerator
from slides.schema import DeckMetadata, SlideContent, SlideDeck, TableSlide


class TestSlideGeneratorMultipleSlides(unittest.TestCase):
    """Tests for generating decks with multiple slides."""

    @patch("slides.generator.Presentation")
    @patch("slides.generator.copy.deepcopy")
    def test_generate_multiple_bullet_slides(self, mock_deepcopy, mock_prs_class):
        """Test generating deck with multiple bullet slides."""
        # Set up mock presentation
        mock_prs = MagicMock()
        mock_prs_class.return_value = mock_prs

        mock_layout = MagicMock()
        mock_prs.slides.__getitem__.return_value.slide_layout = mock_layout

        # First slide mock
        mock_first_slide = MagicMock()
        mock_first_shape = MagicMock()
        mock_first_shape.is_placeholder = False

        mock_first_shape.shape_type = MSO_SHAPE_TYPE.TEXT_BOX
        mock_first_shape.element = MagicMock()
        mock_first_slide.shapes = [mock_first_shape]

        # New slide mock
        mock_new_slide = MagicMock()
        mock_new_slide.shapes._spTree = MagicMock()
        mock_new_slide.shapes = []

        mock_prs.slides.add_slide.return_value = mock_new_slide

        # Setup slides with proper len - needed for template_slide_index validation
        mock_prs.slides.__len__ = MagicMock(return_value=1)
        mock_prs.slides.__iter__.return_value = iter([mock_first_slide])

        # Mock deepcopy to return an element
        mock_deepcopy.return_value = MagicMock()

        generator = SlideGenerator(template_path="/template.pptx")

        deck = SlideDeck(
            metadata=DeckMetadata(title="Multi-Slide", template_slide_index=0),
            slides=[
                SlideContent(title="Slide 1", bullets=["Bullet 1"]),
                SlideContent(title="Slide 2", bullets=["Bullet 2"]),
            ],
        )

        with patch.object(generator, "_set_slide_content"):
            with patch.object(generator, "_set_slide_title"):
                with patch.object(generator, "_reposition_textbox"):
                    generator.generate(deck, "/output.pptx")

        # Verify add_slide was called for second slide
        mock_prs.slides.add_slide.assert_called()
        mock_prs.save.assert_called_once_with("/output.pptx")

    @patch("slides.generator.Presentation")
    def test_generate_table_slide(self, mock_prs_class):
        """Test generating a table slide."""
        mock_prs = MagicMock()
        mock_prs_class.return_value = mock_prs

        mock_first_slide = MagicMock()
        mock_layout = MagicMock()
        mock_first_slide.slide_layout = mock_layout

        # Setup mock slides list with proper len - needed for template_slide_index validation
        mock_slides_list = MagicMock()
        mock_slides_list.__len__ = MagicMock(return_value=1)
        mock_slides_list.__getitem__ = MagicMock(return_value=mock_first_slide)
        mock_slides_list.__iter__ = MagicMock(return_value=iter([mock_first_slide]))
        mock_slides_list._sldIdLst = [MagicMock(rId="rId1")]
        mock_prs.slides = mock_slides_list
        mock_prs.part = MagicMock()

        mock_new_slide = MagicMock()
        mock_prs.slides.add_slide.return_value = mock_new_slide

        generator = SlideGenerator(template_path="/template.pptx")

        deck = SlideDeck(
            metadata=DeckMetadata(title="Table Deck", template_slide_index=0),
            slides=[
                SlideContent(title="First Slide", bullets=["Intro"]),
                TableSlide(
                    title="Data Table",
                    headers=["Col A", "Col B"],
                    rows=[["1", "2"], ["3", "4"]],
                    first_col_width=2.5,
                ),
            ],
        )

        with patch.object(generator, "_set_slide_content"):
            with patch.object(generator, "_set_slide_title"):
                with patch.object(generator, "_add_table_to_slide") as mock_add_table:
                    generator.generate(deck, "/output.pptx")

        # Verify _add_table_to_slide was called
        mock_add_table.assert_called_once()
        call_args = mock_add_table.call_args
        self.assertEqual(call_args[0][1], ["Col A", "Col B"])  # headers
        self.assertEqual(call_args[0][2], [["1", "2"], ["3", "4"]])  # rows

    @patch("slides.generator.Presentation")
    @patch("slides.generator.copy.deepcopy")
    def test_generate_clones_textbox_for_bullet_slides(self, mock_deepcopy, mock_prs_class):
        """Test that generating multiple bullet slides clones the text box."""
        mock_prs = MagicMock()
        mock_prs_class.return_value = mock_prs

        # First slide with text box shape and title placeholder
        mock_first_slide = MagicMock()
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
        mock_textbox_element = MagicMock()
        mock_textbox.element = mock_textbox_element
        mock_textbox.text_frame = MagicMock()
        mock_textbox.text_frame.paragraphs = [MagicMock()]

        mock_first_slide.shapes = [mock_title, mock_textbox]
        mock_first_slide.slide_layout = MagicMock()

        # Setup slides collection
        mock_prs.slides.__getitem__.return_value = mock_first_slide
        mock_prs.slides.__len__ = MagicMock(return_value=1)
        mock_prs.slides._sldIdLst = [MagicMock(rId="rId1")]

        # New slide mock - shapes is MagicMock with _spTree attribute
        mock_new_slide = MagicMock()
        mock_sp_tree = MagicMock()
        mock_new_slide.shapes._spTree = mock_sp_tree
        # Make shapes iterable (returns empty for _find_shape)
        mock_new_slide.shapes.__iter__ = MagicMock(return_value=iter([]))
        mock_prs.slides.add_slide.return_value = mock_new_slide

        # Set up deepcopy to return an element
        mock_cloned_element = MagicMock()
        mock_deepcopy.return_value = mock_cloned_element

        generator = SlideGenerator(template_path="/template.pptx")

        deck = SlideDeck(
            metadata=DeckMetadata(title="Multi-Bullet", template_slide_index=0),
            slides=[
                SlideContent(title="Slide 1", bullets=["Bullet 1"]),
                SlideContent(title="Slide 2", bullets=["Bullet 2"]),  # Second bullet slide
            ],
        )

        # Generate without patching internal methods to trigger cloning logic
        generator.generate(deck, "/output.pptx")

        # Verify deepcopy was called: first to save template, then to clone per slide
        # First call saves the text box element as template
        calls = mock_deepcopy.call_args_list
        assert any(  # nosec B101 - real test assertion
            c.args == (mock_textbox_element,) for c in calls
        ), f"Expected deepcopy to be called with text box element. Calls: {calls}"
        # Verify insert_element_before was called on the new slide
        mock_sp_tree.insert_element_before.assert_called_with(mock_cloned_element, "p:extLst")


class TestSlideGeneratorFirstSlideHandling(unittest.TestCase):
    """Tests for first slide handling in generate method."""

    @patch("slides.generator.Presentation")
    def test_first_table_slide_removes_textbox(self, mock_prs_class):
        """Test that first table slide removes the text box shape."""
        mock_prs = MagicMock()
        mock_prs_class.return_value = mock_prs

        # First slide mock with text box that should be removed
        mock_first_slide = MagicMock()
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
        mock_textbox._element = MagicMock()

        # Setup list() iteration - return fresh iterator each time
        mock_first_slide.shapes.__iter__ = lambda self: iter([mock_title, mock_textbox])

        mock_prs.slides.__getitem__.return_value = mock_first_slide
        mock_prs.slides.__len__ = MagicMock(return_value=1)
        mock_prs.slides._sldIdLst = [MagicMock(rId="rId1")]
        mock_first_slide.slide_layout = MagicMock()

        generator = SlideGenerator(template_path="/template.pptx")

        deck = SlideDeck(
            metadata=DeckMetadata(title="Table First", template_slide_index=0),
            slides=[
                TableSlide(
                    title="Data Table",
                    headers=["Col1", "Col2"],
                    rows=[["A", "B"]],
                ),
            ],
        )

        with patch.object(generator, "_set_slide_title"):
            with patch.object(generator, "_add_table_to_slide"):
                generator.generate(deck, "/output.pptx")

        # Verify the text box element was removed
        mock_textbox._element.getparent().remove.assert_called_with(mock_textbox._element)


class TestPopulateSlideTableRejection(unittest.TestCase):
    """Tests for _populate_slide rejecting TableSlide with rows but no headers."""

    def setUp(self):
        self.generator = SlideGenerator(template_path=None)

    def test_table_slide_no_headers_raises(self):
        """_populate_slide raises ValueError for a TableSlide with rows but no headers."""
        slide = MagicMock()
        content = TableSlide(
            title="Missing Headers",
            headers=[],
            rows=[["cell1", "cell2"]],
        )
        theme_color = MagicMock()
        with self.assertRaises(ValueError) as ctx:
            self.generator._populate_slide(slide, content, theme_color)
        msg = str(ctx.exception)
        self.assertIn("Missing Headers", msg)
        self.assertIn("no headers", msg)

    def test_table_slide_with_headers_does_not_raise(self):
        """_populate_slide does not raise when a TableSlide has both headers and rows."""
        slide = MagicMock()
        content = TableSlide(
            title="Good Table",
            headers=["Col A", "Col B"],
            rows=[["a", "b"]],
        )
        theme_color = MagicMock()
        with patch.object(self.generator, "_populate_table_slide") as mock_table:
            with patch.object(self.generator, "_apply_notes"):
                self.generator._populate_slide(slide, content, theme_color)
        mock_table.assert_called_once()

    def test_table_slide_no_rows_no_headers_does_not_raise(self):
        """An empty TableSlide (no rows, no headers) is not an error — no data is lost."""
        slide = MagicMock()
        content = TableSlide(title="Empty Table", headers=[], rows=[])
        theme_color = MagicMock()
        # No rows → no data loss → falls through to bullet renderer without raising
        with patch.object(self.generator, "_populate_bullet_slide") as mock_bullet:
            with patch.object(self.generator, "_apply_notes"):
                self.generator._populate_slide(slide, content, theme_color)
        mock_bullet.assert_called_once()


# ---------------------------------------------------------------------------
# Coverage-targeted tests (from test_generator_coverage.py)
# ---------------------------------------------------------------------------


class TestGenerateMultipleSlidesWithTableAndBullets(unittest.TestCase):
    """Cover generate() path where second slide is a TableSlide (no textbox clone)."""

    @patch("slides.generator.Presentation")
    def test_second_slide_table_skips_textbox_clone(self, mock_prs_class: MagicMock) -> None:
        """When second slide is a TableSlide with headers, textbox is not cloned."""
        mock_prs = MagicMock()
        mock_prs_class.return_value = mock_prs

        # First slide
        mock_first_slide = MagicMock()
        mock_title = MagicMock()
        mock_title.is_placeholder = True
        mock_title.has_text_frame = True
        mock_title.placeholder_format.idx = 0
        mock_title.text_frame = MagicMock()
        mock_title_para = MagicMock()
        mock_title_para.text = ""
        mock_title_para.runs = []
        mock_title.text_frame.paragraphs = [mock_title_para]

        mock_text_box = MagicMock()
        mock_text_box.is_placeholder = False
        mock_text_box.shape_type = MSO_SHAPE_TYPE.TEXT_BOX
        mock_text_box.has_text_frame = True
        mock_text_box.text_frame = MagicMock()
        mock_text_box.element = MagicMock()

        mock_first_slide.shapes = [mock_title, mock_text_box]
        mock_first_slide.slide_layout = MagicMock()

        # Second slide (new slide added)
        mock_new_slide = MagicMock()
        mock_new_slide.shapes = MagicMock()
        mock_new_slide.shapes.__iter__ = MagicMock(
            return_value=iter([MagicMock(is_placeholder=True)])
        )
        mock_table_shape = MagicMock()
        mock_table = MagicMock()
        mock_table_shape.table = mock_table
        mock_new_slide.shapes.add_table = MagicMock(return_value=mock_table_shape)
        mock_cell = MagicMock()
        mock_cell.text_frame = MagicMock()
        mock_cell.text_frame.paragraphs = [MagicMock()]
        mock_table.cell = MagicMock(return_value=mock_cell)
        mock_table.columns = [MagicMock(), MagicMock()]

        mock_slides = MagicMock()
        mock_slides.__len__ = MagicMock(return_value=12)
        mock_slides.__getitem__ = MagicMock(return_value=mock_first_slide)
        mock_slides._sldIdLst = [MagicMock(rId=f"rId{i}") for i in range(12)]
        mock_slides.add_slide = MagicMock(return_value=mock_new_slide)
        mock_prs.slides = mock_slides
        mock_prs.part = MagicMock()

        generator = SlideGenerator(template_path="/fake/template.pptx")
        deck = SlideDeck(
            metadata=DeckMetadata(title="Multi Slide", template_slide_index=0),
            slides=[
                SlideContent(title="Slide 1", bullets=["Bullet 1"]),
                TableSlide(
                    title="Table Slide",
                    headers=["A", "B"],
                    rows=[["x", "y"]],
                ),
            ],
            template_path=None,
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "output.pptx")
            result = generator.generate(deck, out_path)

        self.assertEqual(result, out_path)
        # The new slide should NOT have insert_element_before called (no textbox clone)
        mock_new_slide.shapes._spTree.insert_element_before.assert_not_called()
