"""Tests for slides._shape_utils — ShapeUtilsMixin."""

import unittest
import unittest.mock
from unittest.mock import MagicMock

from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.util import Inches

from slides._shape_utils import ShapeUtilsMixin
from slides.generator import SlideGenerator


def _make_shape(
    *,
    is_placeholder=False,
    placeholder_idx=None,
    has_text_frame=False,
    shape_type=None,
    text="",
    top=None,
    left=None,
    width=None,
    height=None,
):
    """Factory for a mock pptx shape."""
    shape = MagicMock()
    shape.is_placeholder = is_placeholder
    shape.has_text_frame = has_text_frame
    shape.shape_type = shape_type
    shape.top = top if top is not None else Inches(1)
    shape.left = left if left is not None else Inches(0)
    shape.width = width if width is not None else Inches(3)
    shape.height = height if height is not None else Inches(1)

    if is_placeholder:
        shape.placeholder_format = MagicMock()
        shape.placeholder_format.idx = placeholder_idx if placeholder_idx is not None else 0

    if has_text_frame:
        para = MagicMock()
        para.text = text
        tf = MagicMock()
        tf.paragraphs = [para]
        shape.text_frame = tf

    return shape


def _make_slide(*shapes):
    """Factory for a mock slide containing given shapes."""
    slide = MagicMock()
    slide.shapes = list(shapes)
    return slide


class _Concrete(ShapeUtilsMixin):
    """Concrete subclass so we can instantiate the mixin."""


class TestFindShape(unittest.TestCase):
    """Tests for ShapeUtilsMixin._find_shape."""

    def setUp(self):
        self.mixin = _Concrete()

    def test_find_placeholder_shape(self):
        """Returns first placeholder when placeholder=True."""
        ph = _make_shape(is_placeholder=True)
        non_ph = _make_shape(is_placeholder=False)
        slide = _make_slide(non_ph, ph)
        result = self.mixin._find_shape(slide, placeholder=True)
        self.assertIs(result, ph)

    def test_find_non_placeholder_shape(self):
        """Returns first non-placeholder when placeholder=False."""
        ph = _make_shape(is_placeholder=True)
        non_ph = _make_shape(is_placeholder=False)
        slide = _make_slide(ph, non_ph)
        result = self.mixin._find_shape(slide, placeholder=False)
        self.assertIs(result, non_ph)

    def test_find_by_shape_type(self):
        """Returns first shape matching the given shape_type."""
        textbox = _make_shape(shape_type=MSO_SHAPE_TYPE.TEXT_BOX)
        auto = _make_shape(shape_type=MSO_SHAPE_TYPE.AUTO_SHAPE)
        slide = _make_slide(auto, textbox)
        result = self.mixin._find_shape(slide, shape_type=MSO_SHAPE_TYPE.TEXT_BOX)
        self.assertIs(result, textbox)

    def test_find_requiring_text_frame(self):
        """Skips shapes without text frame when has_text_frame=True."""
        no_tf = _make_shape(is_placeholder=True, has_text_frame=False)
        with_tf = _make_shape(is_placeholder=True, has_text_frame=True)
        slide = _make_slide(no_tf, with_tf)
        result = self.mixin._find_shape(slide, placeholder=True, has_text_frame=True)
        self.assertIs(result, with_tf)

    def test_returns_none_when_no_match(self):
        """Returns None when no shape matches."""
        non_ph = _make_shape(is_placeholder=False)
        slide = _make_slide(non_ph)
        result = self.mixin._find_shape(slide, placeholder=True)
        self.assertIsNone(result)

    def test_no_filters_returns_first(self):
        """Returns first shape when no filter criteria are given."""
        s1 = _make_shape()
        s2 = _make_shape()
        slide = _make_slide(s1, s2)
        result = self.mixin._find_shape(slide)
        self.assertIs(result, s1)


class TestFindBodyPlaceholder(unittest.TestCase):
    """Tests for ShapeUtilsMixin._find_body_placeholder."""

    def test_finds_body_placeholder_idx_1(self):
        """Returns shape with placeholder idx=1 that has text frame."""
        body = _make_shape(is_placeholder=True, placeholder_idx=1, has_text_frame=True)
        title = _make_shape(is_placeholder=True, placeholder_idx=0, has_text_frame=True)
        slide = _make_slide(title, body)
        result = ShapeUtilsMixin._find_body_placeholder(slide)
        self.assertIs(result, body)

    def test_returns_none_when_no_body(self):
        """Returns None when no body placeholder exists."""
        title = _make_shape(is_placeholder=True, placeholder_idx=0, has_text_frame=True)
        slide = _make_slide(title)
        result = ShapeUtilsMixin._find_body_placeholder(slide)
        self.assertIsNone(result)

    def test_body_placeholder_must_have_text_frame(self):
        """Placeholder idx=1 without text frame is not returned."""
        body_no_tf = _make_shape(is_placeholder=True, placeholder_idx=1, has_text_frame=False)
        slide = _make_slide(body_no_tf)
        result = ShapeUtilsMixin._find_body_placeholder(slide)
        self.assertIsNone(result)


class TestHasBodyPlaceholder(unittest.TestCase):
    """Tests for ShapeUtilsMixin._has_body_placeholder."""

    def setUp(self):
        self.mixin = _Concrete()

    def test_true_when_body_present(self):
        body = _make_shape(is_placeholder=True, placeholder_idx=1, has_text_frame=True)
        slide = _make_slide(body)
        self.assertTrue(self.mixin._has_body_placeholder(slide))

    def test_false_when_no_body(self):
        title = _make_shape(is_placeholder=True, placeholder_idx=0, has_text_frame=True)
        slide = _make_slide(title)
        self.assertFalse(self.mixin._has_body_placeholder(slide))


class TestSlideWidth(unittest.TestCase):
    """Tests for ShapeUtilsMixin._slide_width."""

    def setUp(self):
        self.mixin = _Concrete()

    def test_returns_presentation_slide_width(self):
        """Returns the slide width from the presentation."""
        slide = MagicMock()
        slide.part.package.presentation.slide_width = 9144000  # 10 inches in EMU
        result = self.mixin._slide_width(slide)
        self.assertEqual(result, 9144000)

    def test_falls_back_to_default_on_attribute_error(self):
        """Falls back to 10-inch default when attribute access fails."""
        slide = MagicMock()
        slide.part.package.presentation.slide_width = "not-an-int"
        result = self.mixin._slide_width(slide)
        self.assertEqual(result, Inches(10))


class TestRemoveUnusedPlaceholders(unittest.TestCase):
    """Tests for ShapeUtilsMixin._remove_unused_placeholders."""

    def setUp(self):
        self.mixin = _Concrete()

    def _make_removable_shape(self):
        """Shape with removable XML element."""
        shape = _make_shape(is_placeholder=True, placeholder_idx=2, has_text_frame=True)
        parent = MagicMock()
        shape._element = MagicMock()
        shape._element.getparent.return_value = parent
        return shape, parent

    def test_removes_non_title_placeholders(self):
        """Removes placeholder shapes that are not idx=0."""
        title = _make_shape(is_placeholder=True, placeholder_idx=0, has_text_frame=True)
        other, parent = self._make_removable_shape()
        slide = _make_slide(title, other)

        self.mixin._remove_unused_placeholders(slide)

        parent.remove.assert_called_once_with(other._element)

    def test_keeps_title_placeholder(self):
        """Title placeholder (idx=0) is never removed."""
        title = _make_shape(is_placeholder=True, placeholder_idx=0, has_text_frame=True)
        slide = _make_slide(title)
        title._element = MagicMock()
        parent = MagicMock()
        title._element.getparent.return_value = parent

        self.mixin._remove_unused_placeholders(slide)

        parent.remove.assert_not_called()

    def test_keep_body_when_requested(self):
        """Body placeholder (idx=1) is kept when keep_body=True."""
        body = _make_shape(is_placeholder=True, placeholder_idx=1, has_text_frame=True)
        body._element = MagicMock()
        parent = MagicMock()
        body._element.getparent.return_value = parent
        slide = _make_slide(body)

        self.mixin._remove_unused_placeholders(slide, keep_body=True)

        parent.remove.assert_not_called()

    def test_keeps_page_number_placeholder(self):
        """Placeholder containing only a digit (page number) is kept."""
        page_num = _make_shape(
            is_placeholder=True, placeholder_idx=2, has_text_frame=True, text="3"
        )
        page_num._element = MagicMock()
        parent = MagicMock()
        page_num._element.getparent.return_value = parent
        slide = _make_slide(page_num)

        self.mixin._remove_unused_placeholders(slide)

        parent.remove.assert_not_called()

    def test_non_placeholder_shapes_are_not_removed(self):
        """Non-placeholder shapes (text boxes, images) are left alone."""
        textbox = _make_shape(is_placeholder=False)
        textbox._element = MagicMock()
        parent = MagicMock()
        textbox._element.getparent.return_value = parent
        slide = _make_slide(textbox)

        self.mixin._remove_unused_placeholders(slide)

        parent.remove.assert_not_called()


class TestRepositionTextbox(unittest.TestCase):
    """Tests for ShapeUtilsMixin._reposition_textbox."""

    def setUp(self):
        self.mixin = _Concrete()

    def test_repositions_textbox_shape(self):
        """Sets left, width, and height on the text box."""
        textbox = _make_shape(
            is_placeholder=False,
            shape_type=MSO_SHAPE_TYPE.TEXT_BOX,
            top=(914400 * 2),  # 2 inches in EMU
        )
        slide = _make_slide(textbox)

        self.mixin._reposition_textbox(slide, left=1.0, width=9.0)

        self.assertEqual(textbox.left, Inches(1.0))
        self.assertEqual(textbox.width, Inches(9.0))

    def test_no_op_when_no_textbox(self):
        """Does nothing when no text box exists on the slide."""
        ph = _make_shape(is_placeholder=True, placeholder_idx=0)
        slide = _make_slide(ph)
        # Should not raise
        self.mixin._reposition_textbox(slide, left=1.0, width=9.0)


# ---------------------------------------------------------------------------
# _set_slide_title: subtitle + inherit_style=True skips style application
# (partial branch 142->exit)
# ---------------------------------------------------------------------------


class TestSetSlideTitleInheritStyle(unittest.TestCase):
    """Cover _set_slide_title with subtitle and inherit_style=True (partial branch 142->exit)."""

    def _make_title_slide(self):
        """Build a minimal mock slide with a placeholder title shape."""
        para = MagicMock()
        para.runs = []
        tf = MagicMock()
        tf.paragraphs = [para]
        shape = _make_shape(is_placeholder=True, placeholder_idx=0, has_text_frame=True)
        shape.text_frame = tf
        shape.text_frame.paragraphs = [para]
        return _make_slide(shape)

    def test_subtitle_with_inherit_style_does_not_set_alignment(self):
        """When inherit_style=True, the subtitle paragraph alignment is not set."""
        from pptx.enum.dml import MSO_THEME_COLOR

        mixin = _Concrete()
        # _style_run lives on StyleUtilsMixin (not in ShapeUtilsMixin); stub it
        mixin._style_run = MagicMock()
        slide = self._make_title_slide()
        new_para = MagicMock()
        new_run = MagicMock()
        new_para.add_run.return_value = new_run
        slide.shapes[0].text_frame.add_paragraph.return_value = new_para

        mixin._set_slide_title(
            slide,
            "Title Text",
            MSO_THEME_COLOR.ACCENT_1,
            subtitle="Subtitle Text",
            inherit_style=True,
        )

        # Text is still written to the run...
        self.assertEqual(new_run.text, "Subtitle Text")
        # ...but inherit_style=True must skip the styling block entirely.
        mixin._style_run.assert_not_called()

    def test_subtitle_without_inherit_style_runs_through_style_block(self):
        """Happy path: subtitle with inherit_style=False applies styling."""
        from pptx.enum.dml import MSO_THEME_COLOR

        mixin = _Concrete()
        # _style_run is defined on StyleUtilsMixin (mixed in on SlideGenerator); stub it here
        mixin._style_run = MagicMock()
        slide = self._make_title_slide()
        new_para = MagicMock()
        new_run = MagicMock()
        new_para.add_run.return_value = new_run
        slide.shapes[0].text_frame.add_paragraph.return_value = new_para
        with unittest.mock.patch.object(_Concrete, "_has_body_placeholder", return_value=True):
            mixin._set_slide_title(
                slide,
                "Title",
                MSO_THEME_COLOR.ACCENT_1,
                subtitle="Sub",
                inherit_style=False,
            )
        self.assertEqual(new_run.text, "Sub")
        # _style_run should have been called for the subtitle run
        mixin._style_run.assert_called_once()


# ---------------------------------------------------------------------------
# Tests via SlideGenerator (integration-level; mixin called through unified class)
# ---------------------------------------------------------------------------


class TestSlideWidthFallback(unittest.TestCase):
    """Cover _slide_width fallback paths (lines 201-203)."""

    def test_fallback_when_not_int(self) -> None:
        """When slide_width is not an int, returns Inches(10) fallback."""
        slide = MagicMock()
        slide.part.package.presentation.slide_width = "not_an_int"

        result = SlideGenerator._slide_width(slide)

        self.assertEqual(result, Inches(10))

    def test_fallback_on_attribute_error(self) -> None:
        """When accessing slide_width raises AttributeError, returns Inches(10) fallback."""
        slide = MagicMock(spec=[])

        result = SlideGenerator._slide_width(slide)

        self.assertEqual(result, Inches(10))

    def test_fallback_on_type_error(self) -> None:
        """When accessing slide_width raises TypeError, returns Inches(10) fallback."""
        from unittest.mock import PropertyMock

        slide = MagicMock()
        pres_type = type(slide.part.package.presentation)
        pres_type.slide_width = PropertyMock(side_effect=TypeError("not subscriptable"))
        self.addCleanup(lambda: delattr(pres_type, "slide_width"))

        result = SlideGenerator._slide_width(slide)

        self.assertEqual(result, Inches(10))


class TestRemoveUnusedPlaceholdersNoTextFrame(unittest.TestCase):
    """Cover branch 663->667: placeholder without text_frame is removed."""

    def setUp(self) -> None:
        self.generator = SlideGenerator(template_path="/fake/template.pptx")

    def test_placeholder_without_text_frame_is_removed(self) -> None:
        """Non-title placeholder with has_text_frame=False is removed."""
        mock_title = MagicMock()
        mock_title.is_placeholder = True
        mock_title.placeholder_format.idx = 0

        mock_no_tf = MagicMock()
        mock_no_tf.is_placeholder = True
        mock_no_tf.placeholder_format.idx = 5
        mock_no_tf.has_text_frame = False

        mock_slide = MagicMock()
        mock_slide.shapes = [mock_title, mock_no_tf]

        self.generator._remove_unused_placeholders(mock_slide)

        mock_no_tf._element.getparent().remove.assert_called_once_with(mock_no_tf._element)


class TestRemoveUnusedPlaceholdersDigitKeep(unittest.TestCase):
    """Cover the digit-check continue branch in _remove_unused_placeholders (line 666)."""

    def setUp(self) -> None:
        self.generator = SlideGenerator(template_path="/fake/template.pptx")

    def test_keeps_page_number_placeholder(self) -> None:
        """Placeholder with digit-only text is kept (page number)."""
        mock_title = MagicMock()
        mock_title.is_placeholder = True
        mock_title.placeholder_format.idx = 0

        mock_page_num = MagicMock()
        mock_page_num.is_placeholder = True
        mock_page_num.placeholder_format.idx = 12
        mock_page_num.has_text_frame = True
        mock_para = MagicMock()
        mock_para.text = "3"
        mock_page_num.text_frame.paragraphs = [mock_para]

        mock_other = MagicMock()
        mock_other.is_placeholder = True
        mock_other.placeholder_format.idx = 1
        mock_other.has_text_frame = True
        mock_other_para = MagicMock()
        mock_other_para.text = "Subtitle text"
        mock_other.text_frame.paragraphs = [mock_other_para]

        mock_slide = MagicMock()
        mock_slide.shapes = [mock_title, mock_page_num, mock_other]

        self.generator._remove_unused_placeholders(mock_slide)

        mock_page_num._element.getparent.assert_not_called()
        mock_other._element.getparent().remove.assert_called_once_with(mock_other._element)


class TestRepositionTextboxTypeError(unittest.TestCase):
    """Cover _reposition_textbox TypeError/ValueError (lines 312-313)."""

    def setUp(self) -> None:
        self.generator = SlideGenerator(template_path="/fake/template.pptx")

    def test_type_error_in_top_conversion_is_handled(self) -> None:
        """_reposition_textbox handles TypeError when shape.top is not numeric."""
        mock_shape = MagicMock()
        mock_shape.is_placeholder = False
        mock_shape.shape_type = MSO_SHAPE_TYPE.TEXT_BOX
        type(mock_shape).top = property(
            lambda self: MagicMock(__int__=MagicMock(side_effect=TypeError("not numeric")))
        )

        mock_slide = MagicMock()
        mock_slide.shapes = [mock_shape]

        self.generator._reposition_textbox(mock_slide, 1.0, 10.0)

    def test_value_error_in_top_conversion_is_handled(self) -> None:
        """_reposition_textbox handles ValueError when shape.top cannot be converted."""
        mock_shape = MagicMock()
        mock_shape.is_placeholder = False
        mock_shape.shape_type = MSO_SHAPE_TYPE.TEXT_BOX
        type(mock_shape).top = property(
            lambda self: MagicMock(__int__=MagicMock(side_effect=ValueError("invalid")))
        )

        mock_slide = MagicMock()
        mock_slide.shapes = [mock_shape]

        self.generator._reposition_textbox(mock_slide, 1.0, 10.0)


class TestShapeUtilsSadPaths(unittest.TestCase):
    """Edge/guard paths for _set_slide_title and _remove_unused_placeholders."""

    def setUp(self):
        self.mixin = _Concrete()
        self.mixin._style_run = MagicMock()

    def test__set_slide_title_no_placeholder_with_text_frame_is_noop(self):
        """A slide whose only shape is a non-placeholder gets no title or styling."""
        from pptx.enum.dml import MSO_THEME_COLOR

        textbox = _make_shape(is_placeholder=False, has_text_frame=True, text="orig")
        slide = _make_slide(textbox)

        self.mixin._set_slide_title(slide, "New", MSO_THEME_COLOR.ACCENT_1, subtitle="Sub")

        self.assertEqual(textbox.text_frame.paragraphs[0].text, "orig")
        textbox.text_frame.add_paragraph.assert_not_called()
        self.mixin._style_run.assert_not_called()

    def test__set_slide_title_placeholder_without_text_frame_is_noop(self):
        """A placeholder lacking a text frame is not a valid title target."""
        from pptx.enum.dml import MSO_THEME_COLOR

        picture_ph = _make_shape(is_placeholder=True, placeholder_idx=0, has_text_frame=False)
        slide = _make_slide(picture_ph)
        self.mixin._position_title_shape = MagicMock()

        self.mixin._set_slide_title(slide, "New", MSO_THEME_COLOR.ACCENT_1)

        picture_ph.text_frame.paragraphs.__getitem__.assert_not_called()
        self.mixin._position_title_shape.assert_not_called()
        self.mixin._style_run.assert_not_called()

    def test__set_slide_title_placeholder_with_text_frame_gets_title(self):
        """Positive control: a placeholder with a text frame receives the title."""
        from pptx.enum.dml import MSO_THEME_COLOR

        title_ph = _make_shape(
            is_placeholder=True, placeholder_idx=0, has_text_frame=True, text="orig"
        )
        slide = _make_slide(title_ph)
        self.mixin._position_title_shape = MagicMock()

        self.mixin._set_slide_title(slide, "New", MSO_THEME_COLOR.ACCENT_1)

        self.assertEqual(title_ph.text_frame.paragraphs[0].text, "New")
        self.mixin._position_title_shape.assert_called_once()


class TestRemoveUnusedPlaceholdersEdges(unittest.TestCase):
    """Edge inputs for ShapeUtilsMixin._remove_unused_placeholders."""

    def setUp(self):
        self.mixin = _Concrete()

    @staticmethod
    def _ph(idx, text=None, paragraphs=None):
        shape = _make_shape(
            is_placeholder=True, placeholder_idx=idx, has_text_frame=True, text=text or ""
        )
        if paragraphs is not None:
            paras = []
            for t in paragraphs:
                p = MagicMock()
                p.text = t
                paras.append(p)
            shape.text_frame.paragraphs = paras
        shape._element = MagicMock()
        return shape

    def test_slide_without_shapes_is_noop(self):
        """An empty slide is handled without error."""
        slide = _make_slide()

        self.assertIsNone(self.mixin._remove_unused_placeholders(slide))

    def test_keep_body_does_not_protect_other_placeholders(self):
        """keep_body=True spares idx 1 only; idx 2 is still removed."""
        body = self._ph(1)
        other = self._ph(2)
        slide = _make_slide(body, other)

        self.mixin._remove_unused_placeholders(slide, keep_body=True)

        body._element.getparent.return_value.remove.assert_not_called()
        other._element.getparent.return_value.remove.assert_called_once_with(other._element)

    def test_digit_text_split_across_paragraphs_is_kept(self):
        """Digits spread over paragraphs are joined and still count as a page number."""
        page = self._ph(2, paragraphs=["1", "2"])
        slide = _make_slide(page)

        self.mixin._remove_unused_placeholders(slide)

        page._element.getparent.return_value.remove.assert_not_called()

    def test_digit_text_with_surrounding_whitespace_is_kept(self):
        """Whitespace around digits is stripped before the digit check."""
        page = self._ph(2, text=" 7 ")
        slide = _make_slide(page)

        self.mixin._remove_unused_placeholders(slide)

        page._element.getparent.return_value.remove.assert_not_called()

    def test_digit_and_letter_text_across_paragraphs_is_removed(self):
        """Negative control: joined text with a letter is not a page number."""
        mixed = self._ph(2, paragraphs=["1", "x"])
        slide = _make_slide(mixed)

        self.mixin._remove_unused_placeholders(slide)

        mixed._element.getparent.return_value.remove.assert_called_once_with(mixed._element)

    def test_empty_text_placeholder_is_removed(self):
        """Empty text is not digits, so the placeholder is removed."""
        empty = self._ph(3, text="")
        slide = _make_slide(empty)

        self.mixin._remove_unused_placeholders(slide)

        empty._element.getparent.return_value.remove.assert_called_once_with(empty._element)


if __name__ == "__main__":
    unittest.main()
