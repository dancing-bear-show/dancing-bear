"""Tests for SlideGenerator init and generate()/generate_pptx/generate_from_yaml entry points."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from pptx.enum.shapes import MSO_SHAPE_TYPE

from slides.generator import SlideGenerator, generate_from_yaml, generate_pptx
from slides.schema import DeckMetadata, SlideContent, SlideDeck, TableSlide


class TestSlideGeneratorInit(unittest.TestCase):
    """Tests for SlideGenerator initialization."""

    def test_init_with_template_path(self):
        """SlideGenerator initializes with template path."""
        generator = SlideGenerator(template_path="/path/to/template.pptx")
        self.assertEqual(generator.template_path, "/path/to/template.pptx")

    def test_init_none_template_path(self):
        """SlideGenerator accepts None template_path."""
        generator = SlideGenerator(template_path=None)
        self.assertIsNone(generator.template_path)


class TestSlideGeneratorGenerateFromYaml(unittest.TestCase):
    """Tests for SlideGenerator.generate_from_yaml instance method."""

    @patch.object(SlideGenerator, "generate")
    @patch("slides.generator.load_deck_from_yaml")
    def test_generate_from_yaml_instance_method(self, mock_load, mock_generate):
        """Test the instance method generate_from_yaml."""
        mock_deck = MagicMock()
        mock_load.return_value = mock_deck
        mock_generate.return_value = "/output/slides.pptx"

        generator = SlideGenerator(template_path="/template.pptx")
        result = generator.generate_from_yaml("/input/deck.yaml", "/output/slides.pptx")

        mock_load.assert_called_once_with("/input/deck.yaml")
        mock_generate.assert_called_once_with(mock_deck, "/output/slides.pptx")
        self.assertEqual(result, "/output/slides.pptx")


class TestSlideGeneratorGenerate(unittest.TestCase):
    """Tests for SlideGenerator.generate method."""

    def test_raises_without_template(self):
        """Raises ValueError when no template path provided."""
        # Create generator with None template path
        generator = SlideGenerator(template_path=None)

        deck = SlideDeck(
            metadata=DeckMetadata(title="Test"),
            slides=[],
            template_path=None,
        )

        with self.assertRaises(ValueError) as ctx:
            generator.generate(deck, "/tmp/output.pptx")  # nosec B108 - mock path arg, Presentation is patched

        self.assertIn("No template path provided", str(ctx.exception))

    @patch("slides.generator.Presentation")
    def test_generates_file(self, mock_presentation_class):
        """Generates PPTX file with mocked Presentation."""
        mock_prs = MagicMock()
        mock_presentation_class.return_value = mock_prs

        # Setup mock slides
        mock_slide = MagicMock()
        mock_slides_list = MagicMock()
        mock_slides_list.__len__ = MagicMock(return_value=1)
        mock_slides_list.__getitem__ = MagicMock(return_value=mock_slide)
        mock_slides_list._sldIdLst = [MagicMock(rId="rId1")]
        mock_prs.slides = mock_slides_list
        mock_prs.part = MagicMock()

        # Setup mock shapes
        mock_shape = MagicMock()
        mock_shape.is_placeholder = True
        mock_shape.has_text_frame = True
        mock_shape.text_frame = MagicMock()
        mock_shape.text_frame.paragraphs = [MagicMock()]
        mock_shape.text_frame.paragraphs[0].runs = []
        mock_slide.shapes = [mock_shape]
        mock_slide.slide_layout = MagicMock()

        generator = SlideGenerator(template_path="/path/to/template.pptx")
        deck = SlideDeck(
            metadata=DeckMetadata(title="Test Deck", template_slide_index=0),
            slides=[],
            template_path=None,  # Use generator's template
        )

        with tempfile.NamedTemporaryFile(suffix=".pptx", delete=False) as f:
            output_path = f.name

        result = generator.generate(deck, output_path)

        self.assertEqual(result, output_path)
        mock_presentation_class.assert_called_once_with("/path/to/template.pptx")
        mock_prs.save.assert_called_once_with(output_path)

        Path(output_path).unlink(missing_ok=True)

    @patch("slides.generator.Presentation")
    def test_bullet_slide_generation(self, mock_presentation_class):
        """Generates slide with bullet content."""
        mock_prs = MagicMock()
        mock_presentation_class.return_value = mock_prs

        # Create mock slide with proper structure
        mock_slide = MagicMock()
        mock_text_box = MagicMock()
        mock_text_box.is_placeholder = False
        mock_text_box.shape_type = MSO_SHAPE_TYPE.TEXT_BOX
        mock_text_box.has_text_frame = True
        mock_text_frame = MagicMock()
        mock_text_box.text_frame = mock_text_frame

        mock_title = MagicMock()
        mock_title.is_placeholder = True
        mock_title.has_text_frame = True
        mock_title.placeholder_format.idx = 0
        mock_title.text_frame = MagicMock()
        mock_title_para = MagicMock()
        mock_title_para.text = ""
        mock_title.text_frame.paragraphs = [mock_title_para]
        mock_title_para.runs = []

        mock_slide.shapes = [mock_title, mock_text_box]
        mock_slide.slide_layout = MagicMock()

        mock_slides_list = MagicMock()
        mock_slides_list.__len__ = MagicMock(return_value=12)
        mock_slides_list.__getitem__ = MagicMock(return_value=mock_slide)
        mock_slides_list._sldIdLst = [MagicMock(rId=f"rId{i}") for i in range(12)]
        mock_prs.slides = mock_slides_list
        mock_prs.part = MagicMock()

        generator = SlideGenerator(template_path="/path/to/template.pptx")
        deck = SlideDeck(
            metadata=DeckMetadata(title="Bullet Deck"),
            slides=[
                SlideContent(
                    title="Test Slide",
                    bullets=["First bullet", "Second bullet"],
                )
            ],
        )

        with tempfile.NamedTemporaryFile(suffix=".pptx", delete=False) as f:
            output_path = f.name

        generator.generate(deck, output_path)

        # Verify template was loaded and file was saved
        mock_presentation_class.assert_called_once()
        mock_prs.save.assert_called_once()

        Path(output_path).unlink(missing_ok=True)

    @patch("slides.generator.Presentation")
    def test_table_slide_generation(self, mock_presentation_class):
        """Generates slide with table content."""
        mock_prs = MagicMock()
        mock_presentation_class.return_value = mock_prs

        # Create mock slide
        mock_slide = MagicMock()
        mock_title = MagicMock()
        mock_title.is_placeholder = True
        mock_title.has_text_frame = True
        mock_title.placeholder_format.idx = 0
        mock_title.text_frame = MagicMock()
        mock_title_para = MagicMock()
        mock_title_para.text = ""
        mock_title.text_frame.paragraphs = [mock_title_para]
        mock_title_para.runs = []

        mock_text_box = MagicMock()
        mock_text_box.is_placeholder = False
        mock_text_box.shape_type = MSO_SHAPE_TYPE.TEXT_BOX
        mock_text_box._element = MagicMock()

        mock_slide.shapes = MagicMock()
        mock_slide.shapes.__iter__ = MagicMock(return_value=iter([mock_title, mock_text_box]))
        mock_slide.shapes.add_table = MagicMock()
        mock_table_shape = MagicMock()
        mock_table = MagicMock()
        mock_table_shape.table = mock_table
        mock_slide.shapes.add_table.return_value = mock_table_shape
        mock_slide.slide_layout = MagicMock()

        # Mock table cells
        mock_cell = MagicMock()
        mock_cell.text_frame = MagicMock()
        mock_cell.text_frame.paragraphs = [MagicMock()]
        mock_table.cell = MagicMock(return_value=mock_cell)
        mock_table.columns = [MagicMock() for _ in range(3)]

        mock_slides_list = MagicMock()
        mock_slides_list.__len__ = MagicMock(return_value=12)
        mock_slides_list.__getitem__ = MagicMock(return_value=mock_slide)
        mock_slides_list._sldIdLst = [MagicMock(rId=f"rId{i}") for i in range(12)]
        mock_prs.slides = mock_slides_list
        mock_prs.part = MagicMock()

        generator = SlideGenerator(template_path="/path/to/template.pptx")
        deck = SlideDeck(
            metadata=DeckMetadata(title="Table Deck"),
            slides=[
                TableSlide(
                    title="Data Table",
                    headers=["Col1", "Col2", "Col3"],
                    rows=[["A", "B", "C"], ["D", "E", "F"]],
                )
            ],
        )

        with tempfile.NamedTemporaryFile(suffix=".pptx", delete=False) as f:
            output_path = f.name

        generator.generate(deck, output_path)

        mock_presentation_class.assert_called_once()
        mock_prs.save.assert_called_once()

        Path(output_path).unlink(missing_ok=True)


class TestGeneratePptx(unittest.TestCase):
    """Tests for backward-compatible generate_pptx function."""

    def test_raises_without_template(self):
        """Raises ValueError when no template path provided."""
        deck = SlideDeck(
            metadata=DeckMetadata(title="Test"),
            slides=[],
            template_path=None,
        )

        with self.assertRaises(ValueError) as ctx:
            generate_pptx(deck, "/tmp/output.pptx")  # nosec B108 - mock path arg, no file created

        self.assertIn("No template path provided", str(ctx.exception))

    def test_template_path_override(self):
        """Template path parameter overrides deck template_path."""
        deck = SlideDeck(
            metadata=DeckMetadata(title="Test"),
            slides=[],
            template_path="/original/template.pptx",
        )

        with patch("slides.generator.SlideGenerator") as mock_gen_class:
            mock_gen = MagicMock()
            mock_gen_class.return_value = mock_gen
            mock_gen.generate.return_value = "/tmp/output.pptx"  # nosec B108 - mock return value, no file created

            with tempfile.NamedTemporaryFile(suffix=".pptx", delete=False) as f:
                generate_pptx(deck, f.name, template_path="/override/template.pptx")

            # Check that SlideGenerator was created with override template
            mock_gen_class.assert_called_once()
            call_kwargs = mock_gen_class.call_args
            self.assertEqual(call_kwargs[1]["template_path"], "/override/template.pptx")

            Path(f.name).unlink(missing_ok=True)


class TestGenerateFromYaml(unittest.TestCase):
    """Tests for generate_from_yaml convenience function."""

    @patch("slides.generator.SlideGenerator")
    @patch("slides.generator.load_deck_from_yaml")
    def test_loads_yaml_and_generates(self, mock_load, mock_gen_class):
        """Loads YAML and calls generate."""
        mock_deck = MagicMock()
        mock_deck.template_path = "/template.pptx"
        mock_deck.metadata = MagicMock()
        mock_deck.metadata.theme_color = "LIGHT_2"
        mock_load.return_value = mock_deck

        mock_gen = MagicMock()
        mock_gen_class.return_value = mock_gen
        mock_gen.generate.return_value = "/output/file.pptx"

        result = generate_from_yaml(
            "/input/deck.yaml",
            "/output/file.pptx",
        )

        mock_load.assert_called_once_with("/input/deck.yaml")
        mock_gen.generate.assert_called_once_with(mock_deck, "/output/file.pptx")
        self.assertEqual(result, "/output/file.pptx")

    def test_raises_without_template(self):
        """Raises ValueError when no template available."""
        yaml_content = """
title: No Template
slides: []
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
            f.write(yaml_content)
            f.flush()

            with self.assertRaises(ValueError) as ctx:
                generate_from_yaml(f.name, "/output.pptx")

            self.assertIn("No template path provided", str(ctx.exception))

            Path(f.name).unlink()
