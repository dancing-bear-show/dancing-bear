"""Coverage tests for resume/docx_sidebar_sections.py main-column content rendering.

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
from tests.resume_tests.docx_sidebar_helpers import _make_cell, _make_writer
from tests.resume_tests.fixtures import (
    make_candidate,
    make_education_entry,
    make_experience_entry,
)


class TestRenderMainContent(unittest.TestCase):
    """Tests for _render_main_content method."""

    def test_dispatches_known_section_keys(self):
        """Heading is rendered and renderer is called for each known section."""
        from resume.docx_sidebar_sections import SidebarResumeWriter

        data = make_candidate(
            experience=[make_experience_entry()],
            education=[make_education_entry()],
        )
        template = {
            "page": {},
            "layout": {},
            "sections": [
                {"key": "education", "title": "Education"},
                {"key": "experience", "title": "Experience"},
            ],
        }
        writer = _make_writer(data=data, template=template)
        cell = MagicMock()

        mock_edu = MagicMock()
        mock_exp = MagicMock()
        original = SidebarResumeWriter._MAIN_SECTION_RENDERERS.copy()
        SidebarResumeWriter._MAIN_SECTION_RENDERERS["education"] = mock_edu
        SidebarResumeWriter._MAIN_SECTION_RENDERERS["experience"] = mock_exp

        try:
            with patch("resume.docx_sidebar_sections._render_main_section_heading") as mock_heading:
                writer._render_main_content(cell)
                self.assertEqual(mock_heading.call_count, 2)
                self.assertTrue(mock_edu.called)
                self.assertTrue(mock_exp.called)
        finally:
            SidebarResumeWriter._MAIN_SECTION_RENDERERS.update(original)

    def test_unknown_section_key_is_skipped(self):
        """Sections with unrecognised keys are skipped without error."""
        template = {
            "page": {},
            "layout": {},
            "sections": [{"key": "unknown_key", "title": "Whatever"}],
        }
        writer = _make_writer(template=template)
        cell = MagicMock()

        with patch("resume.docx_sidebar_sections._render_main_section_heading") as mock_heading:
            writer._render_main_content(cell)
            mock_heading.assert_not_called()

    def test_empty_sections_produces_no_headings(self):
        template = {"page": {}, "layout": {}, "sections": []}
        writer = _make_writer(template=template)
        cell = MagicMock()

        with patch("resume.docx_sidebar_sections._render_main_section_heading") as mock_heading:
            writer._render_main_content(cell)
            mock_heading.assert_not_called()

    def test_no_sections_key_in_template(self):
        """If template has no 'sections' key, no sections are iterated."""
        writer = _make_writer(template={"page": {}, "layout": {}})
        cell = MagicMock()

        with patch("resume.docx_sidebar_sections._render_main_section_heading") as mock_heading:
            writer._render_main_content(cell)
            mock_heading.assert_not_called()


class TestRenderMainEducation(unittest.TestCase):
    """Tests for module-level _render_main_education."""

    def setUp(self):
        from resume.docx_sidebar_main import _render_main_education

        self._fn = _render_main_education

    def test_empty_education_list_produces_no_paragraphs(self):
        cell, paras = _make_cell()
        self._fn(cell, Resume.from_dict({"education": []}), {"body_pt": 10})
        self.assertEqual(len(paras), 0)

    def test_missing_education_key_produces_no_paragraphs(self):
        cell, paras = _make_cell()
        self._fn(cell, Resume.from_dict({}), {"body_pt": 10})
        self.assertEqual(len(paras), 0)

    def test_single_entry_produces_paragraphs(self):
        cell, paras = _make_cell()
        self._fn(
            cell,
            Resume.from_dict({"education": [make_education_entry()]}),
            {"body_pt": 10, "meta_pt": 9},
        )
        # At minimum: degree paragraph + edu meta paragraph
        self.assertGreaterEqual(len(paras), 2)

    def test_degree_run_is_bold(self):
        cell, paras = _make_cell()
        self._fn(
            cell,
            Resume.from_dict({"education": [make_education_entry(degree="B.S. CS")]}),
            {"body_pt": 10},
        )
        degree_para = paras[0]
        # Second run (after bullet run) is the degree
        degree_run = degree_para.runs[1]
        self.assertTrue(degree_run.bold)


class TestRenderMainTeaching(unittest.TestCase):
    """Tests for module-level _render_main_teaching."""

    def setUp(self):
        from resume.docx_sidebar_main import _render_main_teaching

        self._fn = _render_main_teaching

    def test_empty_teaching_produces_no_paragraphs(self):
        cell, paras = _make_cell()
        self._fn(cell, Resume.from_dict({"teaching": []}), {"body_pt": 10})
        self.assertEqual(len(paras), 0)

    def test_missing_teaching_key_produces_no_paragraphs(self):
        cell, paras = _make_cell()
        self._fn(cell, Resume.from_dict({}), {"body_pt": 10})
        self.assertEqual(len(paras), 0)

    def test_plain_string_without_parens_produces_one_paragraph(self):
        cell, paras = _make_cell()
        self._fn(cell, Resume.from_dict({"teaching": ["Workshop"]}), {"body_pt": 10})
        self.assertEqual(len(paras), 1)

    def test_string_with_parens_produces_title_and_institution(self):
        cell, paras = _make_cell()
        self._fn(
            cell, Resume.from_dict({"teaching": ["Python (MIT)"]}), {"body_pt": 10, "meta_pt": 9}
        )
        self.assertEqual(len(paras), 2)

    def test_dict_item_with_parens(self):
        """teaching is deliberately untyped; dict items with 'text' key are preserved."""
        cell, paras = _make_cell()
        self._fn(
            cell,
            Resume.from_dict({"teaching": [{"text": "DB (Stanford)"}]}),
            {"body_pt": 10, "meta_pt": 9},
        )
        self.assertEqual(len(paras), 2)

    def test_title_run_is_uppercase(self):
        cell, paras = _make_cell()
        self._fn(cell, Resume.from_dict({"teaching": ["Python Workshop"]}), {"body_pt": 10})
        run_texts = [r.text for r in paras[0].runs]
        self.assertIn("PYTHON WORKSHOP", run_texts)


class TestRenderMainExperience(unittest.TestCase):
    """Tests for module-level _render_main_experience."""

    def setUp(self):
        from resume.docx_sidebar_main import _render_main_experience

        self._fn = _render_main_experience

    def test_empty_experience_produces_no_paragraphs(self):
        cell, paras = _make_cell()
        sec = {"recent_max_bullets": 3}
        self._fn(cell, Resume.from_dict({"experience": []}), {"body_pt": 10}, sec)
        self.assertEqual(len(paras), 0)

    def test_missing_experience_key_produces_no_paragraphs(self):
        cell, paras = _make_cell()
        self._fn(cell, Resume.from_dict({}), {"body_pt": 10}, {"recent_max_bullets": 3})
        self.assertEqual(len(paras), 0)

    def test_renders_all_experience_entries(self):
        cell, paras = _make_cell()
        resume = Resume.from_dict(
            {
                "experience": [
                    make_experience_entry(bullets=[]),
                    make_experience_entry(bullets=[]),
                ],
            }
        )
        self._fn(cell, resume, {"body_pt": 10, "meta_pt": 9}, {"recent_max_bullets": 3})
        # Each entry: title + company = 2 paras; 2 entries = 4
        self.assertEqual(len(paras), 4)

    def test_uses_recent_max_bullets_from_sec(self):
        """max_bullets is read from sec dict."""
        cell, paras = _make_cell()
        resume = Resume.from_dict(
            {"experience": [make_experience_entry(bullets=["a", "b", "c", "d"])]}
        )
        self._fn(cell, resume, {"body_pt": 10, "meta_pt": 9}, {"recent_max_bullets": 2})
        # title + company + 2 bullets = 4
        self.assertEqual(len(paras), 4)


class TestRenderMainPresentations(unittest.TestCase):
    """Tests for module-level _render_main_presentations."""

    def setUp(self):
        from resume.docx_sidebar_main import _render_main_presentations

        self._fn = _render_main_presentations

    def test_empty_presentations_produces_no_paragraphs(self):
        cell, paras = _make_cell()
        self._fn(cell, Resume.from_dict({"presentations": []}), {"body_pt": 10})
        self.assertEqual(len(paras), 0)

    def test_missing_presentations_key_produces_no_paragraphs(self):
        cell, paras = _make_cell()
        self._fn(cell, Resume.from_dict({}), {"body_pt": 10})
        self.assertEqual(len(paras), 0)

    def test_renders_full_entry(self):
        cell, paras = _make_cell()
        resume = Resume.from_dict(
            {
                "presentations": [
                    {"title": "My Talk", "authors": "A. B.", "event": "PyCon", "note": "Best"}
                ],
            }
        )
        self._fn(cell, resume, {"body_pt": 10})
        # One paragraph each for title, authors, event and note.
        self.assertEqual(len(paras), 4)

    def test_renders_multiple_entries(self):
        cell, paras = _make_cell()
        resume = Resume.from_dict(
            {
                "presentations": [
                    {"title": "Talk 1", "note": ""},
                    {"title": "Talk 2", "note": ""},
                ],
            }
        )
        self._fn(cell, resume, {"body_pt": 10})
        # Each minimal entry = 1 para; 2 entries = 2
        self.assertEqual(len(paras), 2)
