"""Tests for SlideGenerator table helpers: add table, normalize rows, column widths, header/data styling.

These classes use names that conflict with the per-module mixin test files
(test__table.py, test__styling.py, test__shape_utils.py), which test the same
underlying methods via their mixin interfaces. These tests exercise the same
methods as exposed through SlideGenerator.
"""

import unittest
from unittest.mock import MagicMock, patch

from pptx.enum.dml import MSO_THEME_COLOR
from pptx.util import Inches

from slides.constants import (
    TABLE_HEADER_BG,
    TABLE_ROW_EVEN_BG,
    TABLE_ROW_ODD_BG,
    VERTICAL_ANCHOR_MIDDLE,
)
from slides.generator import SlideGenerator


class TestSlideGeneratorAddTableToSlide(unittest.TestCase):
    """Tests for _add_table_to_slide method."""

    def test_add_table_empty_headers(self):
        """Test _add_table_to_slide returns early with empty headers."""
        generator = SlideGenerator(template_path="/template.pptx")

        mock_slide = MagicMock()

        # Should return early and not add any table
        generator._add_table_to_slide(
            mock_slide,
            headers=[],  # Empty headers
            rows=[["A", "B"]],
            theme_color=MSO_THEME_COLOR.LIGHT_2,
        )

        mock_slide.shapes.add_table.assert_not_called()

    def test_add_table_empty_rows(self):
        """Test _add_table_to_slide returns early with empty rows."""
        generator = SlideGenerator(template_path="/template.pptx")

        mock_slide = MagicMock()

        # Should return early and not add any table
        generator._add_table_to_slide(
            mock_slide,
            headers=["Col1", "Col2"],
            rows=[],  # Empty rows
            theme_color=MSO_THEME_COLOR.LIGHT_2,
        )

        mock_slide.shapes.add_table.assert_not_called()

    def test_add_table_with_first_col_width(self):
        """Test _add_table_to_slide applies first column width when specified."""
        generator = SlideGenerator(template_path="/template.pptx")

        mock_slide = MagicMock()
        mock_table_shape = MagicMock()
        mock_table = MagicMock()
        mock_table_shape.table = mock_table
        mock_slide.shapes.add_table.return_value = mock_table_shape

        # Set up column mocks
        mock_col0 = MagicMock()
        mock_col1 = MagicMock()
        mock_col2 = MagicMock()
        mock_table.columns = [mock_col0, mock_col1, mock_col2]

        # Set up cell mocks
        mock_cell = MagicMock()
        mock_cell.text_frame = MagicMock()
        mock_cell.text_frame.paragraphs = [MagicMock(runs=[])]
        mock_table.cell = MagicMock(return_value=mock_cell)

        generator._add_table_to_slide(
            mock_slide,
            headers=["Name", "Value", "Status"],
            rows=[["A", "B", "C"]],
            theme_color=MSO_THEME_COLOR.LIGHT_2,
            first_col_width=2.5,  # Specify first column width
        )

        # Verify first column width was set
        self.assertEqual(mock_col0.width, int(Inches(2.5)))

    def test_add_table_styles_header_runs(self):
        """Test _add_table_to_slide styles header cell runs."""
        generator = SlideGenerator(template_path="/template.pptx")

        mock_slide = MagicMock()
        mock_table_shape = MagicMock()
        mock_table = MagicMock()
        mock_table_shape.table = mock_table
        mock_slide.shapes.add_table.return_value = mock_table_shape

        # Set up column mocks
        mock_table.columns = [MagicMock(), MagicMock()]

        # Set up cell with runs
        mock_run = MagicMock()
        mock_para = MagicMock()
        mock_para.runs = [mock_run]
        mock_cell = MagicMock()
        mock_cell.text_frame = MagicMock()
        mock_cell.text_frame.paragraphs = [mock_para]
        mock_table.cell = MagicMock(return_value=mock_cell)

        generator._add_table_to_slide(
            mock_slide,
            headers=["Col1", "Col2"],
            rows=[["A", "B"]],
            theme_color=MSO_THEME_COLOR.LIGHT_2,
        )

        # Verify _style_run was called on header runs (bold=True)
        self.assertTrue(mock_run.font.bold)


class TestNormalizeTableRows(unittest.TestCase):
    """Tests for SlideGenerator._normalize_table_rows method."""

    def test_empty_rows_skipped(self):
        """Empty rows (None-ish / []) are skipped."""
        generator = SlideGenerator(template_path="/template.pptx")
        rows = [[], ["a", "b"], [], ["c", "d"]]
        result = generator._normalize_table_rows(rows, num_cols=2)
        self.assertEqual(result, [["a", "b"], ["c", "d"]])

    def test_short_rows_padded(self):
        """Rows shorter than num_cols are padded with empty strings."""
        generator = SlideGenerator(template_path="/template.pptx")
        rows = [["a"], ["b", "c"]]
        result = generator._normalize_table_rows(rows, num_cols=3)
        self.assertEqual(result, [["a", "", ""], ["b", "c", ""]])

    def test_long_rows_truncated(self):
        """Rows longer than num_cols are truncated."""
        generator = SlideGenerator(template_path="/template.pptx")
        rows = [["a", "b", "c", "d"]]
        result = generator._normalize_table_rows(rows, num_cols=2)
        self.assertEqual(result, [["a", "b"]])

    def test_all_empty_returns_empty(self):
        """All empty rows returns an empty list."""
        generator = SlideGenerator(template_path="/template.pptx")
        rows = [[], [], []]
        result = generator._normalize_table_rows(rows, num_cols=3)
        self.assertEqual(result, [])

    def test_no_rows_returns_empty(self):
        """An empty input list returns an empty list."""
        generator = SlideGenerator(template_path="/template.pptx")
        result = generator._normalize_table_rows([], num_cols=2)
        self.assertEqual(result, [])

    def test_exact_length_rows_unchanged(self):
        """Rows with exactly num_cols columns pass through unchanged."""
        generator = SlideGenerator(template_path="/template.pptx")
        rows = [["a", "b", "c"], ["d", "e", "f"]]
        result = generator._normalize_table_rows(rows, num_cols=3)
        self.assertEqual(result, [["a", "b", "c"], ["d", "e", "f"]])

    def test_mixed_lengths(self):
        """Mix of short, exact, and long rows are all normalized."""
        generator = SlideGenerator(template_path="/template.pptx")
        rows = [["short"], ["a", "b"], ["a", "b", "c", "extra"]]
        result = generator._normalize_table_rows(rows, num_cols=2)
        self.assertEqual(result, [["short", ""], ["a", "b"], ["a", "b"]])


class TestSetTableColumnWidths(unittest.TestCase):
    """Tests for SlideGenerator._set_table_column_widths method."""

    def test_equal_widths_without_first_col_width(self):
        """Without first_col_width, all columns get equal width."""
        generator = SlideGenerator(template_path="/template.pptx")
        num_cols = 3
        total_width = 9000000  # EMU

        mock_columns = [MagicMock() for _ in range(num_cols)]
        mock_table = MagicMock()
        mock_table.columns.__getitem__ = lambda self, i: mock_columns[i]

        generator._set_table_column_widths(mock_table, num_cols, total_width, first_col_width=None)

        expected_width = int(total_width / num_cols)
        for col in mock_columns:
            self.assertEqual(col.width, expected_width)

    def test_first_col_width_set(self):
        """With first_col_width, first column gets specified width, rest share remainder."""
        generator = SlideGenerator(template_path="/template.pptx")
        num_cols = 3
        total_width = 9144000  # EMU (approximately 10 inches)
        first_col_inches = 2.0

        mock_columns = [MagicMock() for _ in range(num_cols)]
        mock_table = MagicMock()
        mock_table.columns.__getitem__ = lambda self, i: mock_columns[i]

        generator._set_table_column_widths(
            mock_table, num_cols, total_width, first_col_width=first_col_inches
        )

        first_width = Inches(first_col_inches)
        other_width = int((total_width - first_width) / (num_cols - 1))
        self.assertEqual(mock_columns[0].width, int(first_width))
        for col in mock_columns[1:]:
            self.assertEqual(col.width, other_width)

    def test_single_column_with_first_col_width(self):
        """With num_cols=1, first_col_width is ignored (falls to equal-width branch)."""
        generator = SlideGenerator(template_path="/template.pptx")
        num_cols = 1
        total_width = 9000000

        mock_columns = [MagicMock()]
        mock_table = MagicMock()
        mock_table.columns.__getitem__ = lambda self, i: mock_columns[i]

        generator._set_table_column_widths(mock_table, num_cols, total_width, first_col_width=3.0)

        # num_cols <= 1 so falls to else branch: equal widths
        self.assertEqual(mock_columns[0].width, int(total_width / num_cols))

    def test_equal_widths_when_first_col_zero(self):
        """first_col_width=0 means no override, so equal widths are used."""
        generator = SlideGenerator(template_path="/template.pptx")
        num_cols = 2
        total_width = 8000000

        mock_columns = [MagicMock() for _ in range(num_cols)]
        mock_table = MagicMock()
        mock_table.columns.__getitem__ = lambda self, i: mock_columns[i]

        generator._set_table_column_widths(mock_table, num_cols, total_width, first_col_width=0)

        expected_width = int(total_width / num_cols)
        for col in mock_columns:
            self.assertEqual(col.width, expected_width)


class TestStyleTableHeader(unittest.TestCase):
    """Tests for SlideGenerator._style_table_header method."""

    def _make_cell(self, num_runs=1):
        """Create a mock table cell with text_frame, paragraphs, and runs."""
        cell = MagicMock()
        runs = [MagicMock() for _ in range(num_runs)]
        paragraph = MagicMock()
        paragraph.runs = runs
        cell.text_frame.paragraphs = [paragraph]
        return cell

    def test_sets_header_text_and_fill(self):
        """Verify header text, background fill, and vertical anchor are set."""
        generator = SlideGenerator(template_path="/template.pptx")
        headers = ["Name", "Value", "Status"]
        cells = [self._make_cell() for _ in headers]
        mock_table = MagicMock()
        mock_table.cell = lambda row, col: cells[col]

        theme_color = MagicMock()

        with patch.object(generator, "_style_run"):
            generator._style_table_header(mock_table, headers, theme_color)

        for j, header in enumerate(headers):
            cell = cells[j]
            self.assertEqual(cell.text, header)
            cell.fill.solid.assert_called_once()
            self.assertEqual(cell.fill.fore_color.rgb, TABLE_HEADER_BG)
            self.assertEqual(cell.vertical_anchor, VERTICAL_ANCHOR_MIDDLE)

    def test_first_column_left_aligned(self):
        """First column paragraph is LEFT aligned."""
        from pptx.enum.text import PP_ALIGN

        generator = SlideGenerator(template_path="/template.pptx")
        headers = ["Name", "Value"]
        cells = [self._make_cell() for _ in headers]
        mock_table = MagicMock()
        mock_table.cell = lambda row, col: cells[col]

        with patch.object(generator, "_style_run"):
            generator._style_table_header(mock_table, headers, MagicMock())

        first_paragraph = cells[0].text_frame.paragraphs[0]
        self.assertEqual(first_paragraph.alignment, PP_ALIGN.LEFT)

    def test_non_first_columns_center_aligned(self):
        """Non-first column paragraphs are CENTER aligned."""
        from pptx.enum.text import PP_ALIGN

        generator = SlideGenerator(template_path="/template.pptx")
        headers = ["Name", "Value", "Status"]
        cells = [self._make_cell() for _ in headers]
        mock_table = MagicMock()
        mock_table.cell = lambda row, col: cells[col]

        with patch.object(generator, "_style_run"):
            generator._style_table_header(mock_table, headers, MagicMock())

        for j in range(1, len(headers)):
            paragraph = cells[j].text_frame.paragraphs[0]
            self.assertEqual(paragraph.alignment, PP_ALIGN.CENTER)

    def test_style_run_called_with_bold(self):
        """_style_run is called with bold=True for each header run."""
        generator = SlideGenerator(template_path="/template.pptx")
        headers = ["Col1"]
        cells = [self._make_cell(num_runs=1)]
        mock_table = MagicMock()
        mock_table.cell = lambda row, col: cells[col]
        theme_color = MagicMock()

        with patch.object(generator, "_style_run") as mock_style_run:
            generator._style_table_header(mock_table, headers, theme_color)

        self.assertTrue(mock_style_run.called)
        call_kwargs = mock_style_run.call_args
        self.assertTrue(call_kwargs[1].get("bold") or call_kwargs.kwargs.get("bold"))


class TestStyleTableDataRows(unittest.TestCase):
    """Tests for SlideGenerator._style_table_data_rows method."""

    def _make_cell(self):
        """Create a mock table cell with text_frame and a paragraph with add_run."""
        cell = MagicMock()
        mock_run = MagicMock()
        paragraph = MagicMock()
        paragraph.add_run.return_value = mock_run
        cell.text_frame.paragraphs = [paragraph]
        return cell, mock_run

    def test_alternating_row_backgrounds(self):
        """Even rows get TABLE_ROW_EVEN_BG, odd rows get TABLE_ROW_ODD_BG."""
        generator = SlideGenerator(template_path="/template.pptx")
        rows = [["a", "b"], ["c", "d"], ["e", "f"]]

        cells = {}
        for i in range(len(rows)):
            for j in range(2):
                cell, _ = self._make_cell()
                cells[(i + 1, j)] = cell

        mock_table = MagicMock()
        mock_table.cell = lambda row, col: cells[(row, col)]

        with patch.object(generator, "_style_run"):
            generator._style_table_data_rows(mock_table, rows, MagicMock())

        # Row 0 (even): TABLE_ROW_EVEN_BG
        self.assertEqual(cells[(1, 0)].fill.fore_color.rgb, TABLE_ROW_EVEN_BG)
        self.assertEqual(cells[(1, 1)].fill.fore_color.rgb, TABLE_ROW_EVEN_BG)
        # Row 1 (odd): TABLE_ROW_ODD_BG
        self.assertEqual(cells[(2, 0)].fill.fore_color.rgb, TABLE_ROW_ODD_BG)
        self.assertEqual(cells[(2, 1)].fill.fore_color.rgb, TABLE_ROW_ODD_BG)
        # Row 2 (even): TABLE_ROW_EVEN_BG
        self.assertEqual(cells[(3, 0)].fill.fore_color.rgb, TABLE_ROW_EVEN_BG)
        self.assertEqual(cells[(3, 1)].fill.fore_color.rgb, TABLE_ROW_EVEN_BG)

    def test_vertical_anchor_set(self):
        """All data cells get VERTICAL_ANCHOR_MIDDLE."""
        generator = SlideGenerator(template_path="/template.pptx")
        rows = [["a"]]

        cell, _ = self._make_cell()
        mock_table = MagicMock()
        mock_table.cell = lambda row, col: cell

        with patch.object(generator, "_style_run"):
            generator._style_table_data_rows(mock_table, rows, MagicMock())

        self.assertEqual(cell.vertical_anchor, VERTICAL_ANCHOR_MIDDLE)

    def test_first_column_left_aligned(self):
        """First column (j=0) is LEFT aligned."""
        from pptx.enum.text import PP_ALIGN

        generator = SlideGenerator(template_path="/template.pptx")
        rows = [["a", "b"]]

        cells = {}
        for j in range(2):
            cell, _ = self._make_cell()
            cells[(1, j)] = cell

        mock_table = MagicMock()
        mock_table.cell = lambda row, col: cells[(row, col)]

        with patch.object(generator, "_style_run"):
            generator._style_table_data_rows(mock_table, rows, MagicMock())

        p0 = cells[(1, 0)].text_frame.paragraphs[0]
        self.assertEqual(p0.alignment, PP_ALIGN.LEFT)

    def test_non_first_column_center_aligned(self):
        """Non-first columns (j>0) are CENTER aligned."""
        from pptx.enum.text import PP_ALIGN

        generator = SlideGenerator(template_path="/template.pptx")
        rows = [["a", "b", "c"]]

        cells = {}
        for j in range(3):
            cell, _ = self._make_cell()
            cells[(1, j)] = cell

        mock_table = MagicMock()
        mock_table.cell = lambda row, col: cells[(row, col)]

        with patch.object(generator, "_style_run"):
            generator._style_table_data_rows(mock_table, rows, MagicMock())

        for j in range(1, 3):
            p = cells[(1, j)].text_frame.paragraphs[0]
            self.assertEqual(p.alignment, PP_ALIGN.CENTER)

    def test_run_text_set_to_string_value(self):
        """Run text is set to str(value) for each cell."""
        generator = SlideGenerator(template_path="/template.pptx")
        rows = [["hello", 42]]

        cells = {}
        runs = {}
        for j in range(2):
            cell, run = self._make_cell()
            cells[(1, j)] = cell
            runs[(1, j)] = run

        mock_table = MagicMock()
        mock_table.cell = lambda row, col: cells[(row, col)]

        with patch.object(generator, "_style_run"):
            generator._style_table_data_rows(mock_table, rows, MagicMock())

        self.assertEqual(runs[(1, 0)].text, "hello")
        self.assertEqual(runs[(1, 1)].text, "42")

    def test_style_run_called_for_each_cell(self):
        """_style_run is called once per data cell."""
        generator = SlideGenerator(template_path="/template.pptx")
        rows = [["a", "b"], ["c", "d"]]

        cells = {}
        for i in range(2):
            for j in range(2):
                cell, _ = self._make_cell()
                cells[(i + 1, j)] = cell

        mock_table = MagicMock()
        mock_table.cell = lambda row, col: cells[(row, col)]

        with patch.object(generator, "_style_run") as mock_style_run:
            generator._style_table_data_rows(mock_table, rows, MagicMock())

        # 2 rows * 2 cols = 4 calls
        self.assertEqual(mock_style_run.call_count, 4)

    def test_empty_rows_no_cells_styled(self):
        """Empty rows list results in no cells being styled."""
        generator = SlideGenerator(template_path="/template.pptx")
        mock_table = MagicMock()

        with patch.object(generator, "_style_run") as mock_style_run:
            generator._style_table_data_rows(mock_table, [], MagicMock())

        mock_style_run.assert_not_called()


class TestSadPathStyleRunAndTableHeader(unittest.TestCase):
    """Edge branches of _style_run, _set_slide_title and _style_table_header."""

    def setUp(self) -> None:
        self.generator = SlideGenerator(template_path="/fake/template.pptx")

    def test_style_run_all_none_leaves_font_untouched(self) -> None:
        """No keyword given -> font attributes keep their sentinel values."""
        run = MagicMock()
        run.font.size = "SIZE0"
        run.font.bold = "BOLD0"
        run.font.color.theme_color = "COLOR0"

        self.generator._style_run(run)

        self.assertEqual(run.font.size, "SIZE0")
        self.assertEqual(run.font.bold, "BOLD0")
        self.assertEqual(run.font.color.theme_color, "COLOR0")

    def test_style_run_bold_false_is_applied_not_skipped(self) -> None:
        """Positive control: bold=False is not None, so it overwrites the font."""
        run = MagicMock()
        run.font.bold = "BOLD0"

        self.generator._style_run(run, bold=False)

        self.assertIs(run.font.bold, False)

    def test_style_table_header_empty_headers_touches_no_cell(self) -> None:
        """An empty header list never indexes the table."""
        table = MagicMock()

        with patch.object(self.generator, "_style_run") as style_run:
            self.generator._style_table_header(table, [], MagicMock())

        table.cell.assert_not_called()
        style_run.assert_not_called()

    def test_style_table_header_cell_without_runs_skips_style_run(self) -> None:
        """A cell whose paragraph has no runs is filled but not run-styled."""
        cell = MagicMock()
        cell.text_frame.paragraphs = [MagicMock(runs=[])]
        table = MagicMock()
        table.cell = lambda row, col: cell

        with patch.object(self.generator, "_style_run") as style_run:
            self.generator._style_table_header(table, ["H"], MagicMock())

        self.assertEqual(cell.text, "H")
        cell.fill.solid.assert_called_once()
        style_run.assert_not_called()

    def test_style_table_header_cell_with_run_calls_style_run(self) -> None:
        """Positive control: a paragraph with a run triggers _style_run once."""
        cell = MagicMock()
        cell.text_frame.paragraphs = [MagicMock(runs=[MagicMock()])]
        table = MagicMock()
        table.cell = lambda row, col: cell

        with patch.object(self.generator, "_style_run") as style_run:
            self.generator._style_table_header(table, ["H"], MagicMock())

        style_run.assert_called_once()
