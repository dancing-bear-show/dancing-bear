"""Coverage tests for resume/docx_sidebar_sections.py item text, summary normalisation and header rendering.

Targets the 129 uncovered lines+branches in the module, with emphasis on
sad paths (empty/None inputs, missing optional fields, invalid colours).

Functions tested (module-level):
  _add_colored_bullet_run
  _render_exp_entry
  _render_pres_entry

Methods tested (SidebarResumeWriter):
  _normalize_summary_items  (staticmethod)
  _render_centered_header_line
  _render_page_header
  _render_sidebar_summary
  _render_sidebar_skills
  _render_sidebar_content
  _render_main_content
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from resume.schema import Resume
from resume.schema_items import PriorityItem
from tests.resume_tests.docx_sidebar_helpers import _make_writer


class TestItemText(unittest.TestCase):
    """Tests for the _item_text helper.

    Alias-keyed entries render the prose behind the alias rather than the
    concatenated key names the pre-migration replay produced. Canonical
    spellings and genuinely empty items must be unaffected by that widening.
    """

    def setUp(self):
        from resume.docx_sidebar_main import _item_text

        self._fn = _item_text

    def test_alias_keyed_summary_entry_renders_prose(self):
        """``{"line", "priority"}`` renders its prose, not the joined keys ("linepriority")."""
        item = PriorityItem.from_dict({"line": "Real prose here", "priority": 2})
        self.assertEqual(self._fn(item), "Real prose here")

    def test_alias_keyed_bullet_renders_prose(self):
        """An experience bullet keyed by ``line`` renders its prose."""
        item = PriorityItem.from_dict({"line": "Alias bullet without priority."})
        self.assertEqual(self._fn(item), "Alias bullet without priority.")

    def test_label_keyed_skill_item_renders_prose(self):
        """``{"label", "desc"}`` on a skill item renders its prose, not the joined keys ("labeldesc")."""
        from resume.schema_items import SkillGroupItem

        item = SkillGroupItem.from_dict({"label": "Cloud", "desc": "detail"})
        self.assertEqual(self._fn(item), "Cloud")

    def test_title_keyed_skill_item_renders_prose(self):
        """``title`` is the skill item's other alias and resolves the same way."""
        from resume.schema_items import SkillGroupItem

        item = SkillGroupItem.from_dict({"title": "Platform"})
        self.assertEqual(self._fn(item), "Platform")

    def test_canonical_text_key_unchanged(self):
        """Regression guard: canonical ``text`` renders exactly as it always did."""
        item = PriorityItem.from_dict({"text": "Canonical"})
        self.assertEqual(self._fn(item), "Canonical")

    def test_canonical_name_key_unchanged(self):
        """Regression guard: canonical ``name`` on a skill item is unaffected."""
        from resume.schema_items import SkillGroupItem

        item = SkillGroupItem.from_dict({"name": "Canonical Skill"})
        self.assertEqual(self._fn(item), "Canonical Skill")

    def test_empty_item_yields_empty_string(self):
        """Regression guard: an item with no text yields "", never a repr."""
        self.assertEqual(self._fn(PriorityItem.from_dict({})), "")

    def test_blank_text_yields_empty_string(self):
        """An explicitly blank ``text`` also yields "" rather than falling back."""
        self.assertEqual(self._fn(PriorityItem.from_dict({"text": ""})), "")

    def test_canonical_key_preferred_over_alias(self):
        """An item carrying both spellings resolves to the canonical one.

        The schema consumes ``text`` first and files the losing ``line`` in
        ``extra``, so widening the read must not start preferring the alias.
        """
        item = PriorityItem.from_dict({"text": "Canon", "line": "Alias"})
        self.assertEqual(self._fn(item), "Canon")

    def test_canonical_name_preferred_over_label_alias(self):
        """Same precedence guard on the skill item's ``name``/``label`` pair."""
        from resume.schema_items import SkillGroupItem

        item = SkillGroupItem.from_dict({"name": "Canon", "label": "Alias"})
        self.assertEqual(self._fn(item), "Canon")


class TestNormalizeSummaryItems(unittest.TestCase):
    """Tests for the _normalize_summary_items staticmethod."""

    def setUp(self):
        from resume.docx_sidebar_sections import SidebarResumeWriter

        self._fn = SidebarResumeWriter._normalize_summary_items

    def test_empty_list_returns_empty_list(self):
        """An empty list of PriorityItem returns []."""
        self.assertEqual(self._fn([]), [])

    def test_text_keyed_items_return_prose(self):
        """Items whose text arrived under the canonical 'text' key return their prose."""
        items = [
            PriorityItem.from_dict({"text": "hello"}),
            PriorityItem.from_dict({"text": "world"}),
        ]
        self.assertEqual(self._fn(items), ["hello", "world"])

    def test_alias_keyed_item_returns_its_prose(self):
        """An item whose text arrived under the ``line`` alias returns the prose.

        This used to assert ``["line"]`` -- the alias KEY, not its value --
        because the renderer replayed the pre-migration ``x.get("text", x)``
        fallback and python-docx stringified the leftover mapping by iterating
        it. The schema resolves ``line`` onto ``text`` correctly; reading the
        resolved field is the deliberate rendering fix.
        """
        item = PriorityItem.from_dict({"line": "my prose"})
        self.assertEqual(self._fn([item]), ["my prose"])

    def test_multiple_text_keyed_items_all_returned(self):
        """All items in the list are returned, not just the first."""
        items = [PriorityItem.from_dict({"text": str(i)}) for i in range(4)]
        self.assertEqual(self._fn(items), ["0", "1", "2", "3"])

    def test_empty_scalar_summary_returns_empty_list(self):
        """A summary that arrived as an empty *string* suppresses the section.

        Normalization stores ``summary: ""`` as ``[PriorityItem(text='')]``, so
        the naive read returns ``['']`` -- truthy -- and the caller renders a
        heading above a blank bullet. Pre-migration the scalar branch returned
        ``[]`` here, so the section drew nothing.
        """

        resume = Resume.from_dict({"summary": ""})
        self.assertTrue(resume.summary_is_scalar)
        self.assertEqual(self._fn(resume.summary, resume.summary_is_scalar), [])

    def test_non_empty_scalar_summary_still_renders(self):
        """A non-empty scalar is unaffected -- only the blank one is suppressed."""

        resume = Resume.from_dict({"summary": "Real prose."})
        self.assertTrue(resume.summary_is_scalar)
        self.assertEqual(self._fn(resume.summary, resume.summary_is_scalar), ["Real prose."])

    def test_list_form_empty_summary_still_returns_blank_item(self):
        """Scope guard: the list form keeps its pre-migration behaviour.

        ``[{"text": ""}]`` returned ``['']`` before the migration and rendered a
        blank bullet. Suppressing it as well would be a new behaviour change,
        not a restoration, so this pins that the fix does not reach it.
        """

        resume = Resume.from_dict({"summary": [{"text": ""}]})
        self.assertFalse(resume.summary_is_scalar)
        self.assertEqual(self._fn(resume.summary, resume.summary_is_scalar), [""])

    def test_defaults_to_list_behaviour_when_origin_not_passed(self):
        """Omitting ``is_scalar`` keeps the plain list reading."""
        self.assertEqual(self._fn([PriorityItem.from_dict({"text": ""})]), [""])


class TestRenderCenteredHeaderLine(unittest.TestCase):
    """Tests for _render_centered_header_line method."""

    def _make_style(self, bg_rgb=None):
        from resume.render_config import CenteredHeaderLineStyle

        return CenteredHeaderLineStyle(
            size_pt=20, color="#1A365D", bold=True, after_pt=0, bg_rgb=bg_rgb
        )

    def test_shading_applied_when_bg_rgb_provided(self):
        writer = _make_writer()
        p = MagicMock()
        p.add_run.return_value = MagicMock()
        style = self._make_style(bg_rgb=(247, 249, 252))

        with (
            patch("resume.docx_sidebar_sections._parse_hex_color", return_value=(26, 54, 93)),
            patch("resume.docx_sidebar_sections._tight_paragraph"),
            patch("resume.docx_sidebar_sections._apply_paragraph_shading") as mock_shade,
            patch.object(writer, "_center_paragraph"),
        ):
            writer._render_centered_header_line(p, "Name", style)
            mock_shade.assert_called_once_with(p, (247, 249, 252))

    def test_shading_not_applied_when_bg_rgb_is_none(self):
        writer = _make_writer()
        p = MagicMock()
        p.add_run.return_value = MagicMock()
        style = self._make_style(bg_rgb=None)

        with (
            patch("resume.docx_sidebar_sections._parse_hex_color", return_value=(26, 54, 93)),
            patch("resume.docx_sidebar_sections._tight_paragraph"),
            patch("resume.docx_sidebar_sections._apply_paragraph_shading") as mock_shade,
            patch.object(writer, "_center_paragraph"),
        ):
            writer._render_centered_header_line(p, "Name", style)
            mock_shade.assert_not_called()

    def test_invalid_color_skips_rgb_assignment(self):
        """If _parse_hex_color returns None, font.color.rgb is not set."""
        writer = _make_writer()
        p = MagicMock()
        run = MagicMock()
        run.font = MagicMock()
        p.add_run.return_value = run
        style = self._make_style(bg_rgb=None)
        original_rgb = run.font.color.rgb

        with (
            patch("resume.docx_sidebar_sections._parse_hex_color", return_value=None),
            patch("resume.docx_sidebar_sections._tight_paragraph"),
            patch.object(writer, "_center_paragraph"),
        ):
            writer._render_centered_header_line(p, "Name", style)
        self.assertEqual(run.font.color.rgb, original_rgb)

    def test_run_text_and_bold_are_set(self):
        writer = _make_writer()
        p = MagicMock()
        run = MagicMock()
        run.font = MagicMock()
        p.add_run.return_value = run
        style = self._make_style()

        with (
            patch("resume.docx_sidebar_sections._parse_hex_color", return_value=None),
            patch("resume.docx_sidebar_sections._tight_paragraph"),
            patch.object(writer, "_center_paragraph"),
        ):
            writer._render_centered_header_line(p, "Hello", style)

        p.add_run.assert_called_once_with("Hello")
        self.assertTrue(run.bold)


class TestRenderPageHeader(unittest.TestCase):
    """Tests for _render_page_header method."""

    def _setup_header(self, writer):
        """Attach a mock header to writer.doc.sections[0]."""
        header = MagicMock()
        para = MagicMock()
        para.add_run.return_value = MagicMock()
        header.paragraphs = [para]
        header.add_paragraph.return_value = MagicMock()
        writer.doc.sections = [MagicMock()]
        writer.doc.sections[0].header = header
        return header

    def test_name_always_rendered(self):
        writer = _make_writer(data={"name": "Jane"})
        self._setup_header(writer)
        with patch.object(writer, "_render_centered_header_line") as mock_chl:
            writer._render_page_header()
        texts = [c[0][1] for c in mock_chl.call_args_list]
        self.assertIn("Jane", texts)

    def test_headline_rendered_when_present(self):
        writer = _make_writer(data={"name": "Jane", "headline": "Engineer"})
        self._setup_header(writer)
        with patch.object(writer, "_render_centered_header_line") as mock_chl:
            writer._render_page_header()
        texts = [c[0][1] for c in mock_chl.call_args_list]
        self.assertIn("Engineer", texts)

    def test_headline_absent_only_two_calls_with_contact(self):
        """No headline + single contact field = 2 header lines (name + contact)."""
        writer = _make_writer(data={"name": "Jane", "email": "j@j.com"})
        self._setup_header(writer)
        with patch.object(writer, "_render_centered_header_line") as mock_chl:
            writer._render_page_header()

        # Assert WHICH lines were rendered, not merely how many — a bare count
        # passes even when the wrong two lines are emitted.
        texts = [c.args[1] for c in mock_chl.call_args_list]
        self.assertEqual(texts, ["Jane", "j@j.com"])

    def test_no_contact_parts_skips_contact_line(self):
        """When phone, email, and location are all empty, contact line is skipped."""
        writer = _make_writer(data={"name": "Jane", "headline": "Engineer"})
        self._setup_header(writer)
        with patch.object(writer, "_render_centered_header_line") as mock_chl:
            writer._render_page_header()

        texts = [c.args[1] for c in mock_chl.call_args_list]
        self.assertEqual(texts, ["Jane", "Engineer"])
        self.assertNotIn("", texts)

    def test_contact_line_joins_non_empty_parts(self):
        """phone, email, location are joined with ' | '."""
        writer = _make_writer(
            data={"name": "Jane", "phone": "555", "email": "j@j.com", "location": "NY"}
        )
        self._setup_header(writer)
        with patch.object(writer, "_render_centered_header_line") as mock_chl:
            writer._render_page_header()
        texts = [c[0][1] for c in mock_chl.call_args_list]
        contact_text = texts[-1]
        self.assertIn("555", contact_text)
        self.assertIn("j@j.com", contact_text)
        self.assertIn("NY", contact_text)
        self.assertIn("|", contact_text)

    def test_all_three_sections_rendered_when_all_present(self):
        data = {
            "name": "Jane",
            "headline": "Eng",
            "email": "j@j.com",
            "phone": "555",
            "location": "NY",
        }
        writer = _make_writer(data=data)
        self._setup_header(writer)
        with patch.object(writer, "_render_centered_header_line") as mock_chl:
            writer._render_page_header()
        self.assertEqual(mock_chl.call_count, 3)

    def test_header_paragraph_cleared_when_existing(self):
        """Existing header paragraph is cleared (not a new one added for name)."""
        writer = _make_writer(data={"name": "Jane"})
        header = self._setup_header(writer)
        existing_para = header.paragraphs[0]
        with patch.object(writer, "_render_centered_header_line"):
            writer._render_page_header()
        existing_para.clear.assert_called_once()

    def test_header_add_paragraph_called_when_no_existing(self):
        """If header has no paragraphs, a new one is added for name."""
        writer = _make_writer(data={"name": "Jane"})
        header = MagicMock()
        header.paragraphs = []
        new_para = MagicMock()
        new_para.add_run.return_value = MagicMock()
        header.add_paragraph.return_value = new_para
        writer.doc.sections = [MagicMock()]
        writer.doc.sections[0].header = header

        with patch.object(writer, "_render_centered_header_line"):
            writer._render_page_header()

        header.add_paragraph.assert_called()
