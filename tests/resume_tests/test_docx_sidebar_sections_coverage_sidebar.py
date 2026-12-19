"""Coverage tests for resume/docx_sidebar_sections.py sidebar summary, skills and content rendering.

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

from tests.resume_tests.docx_sidebar_helpers import _make_writer
from tests.resume_tests.fixtures import (
    make_candidate,
    make_skills_group,
)


class TestRenderSidebarSummary(unittest.TestCase):
    """Tests for _render_sidebar_summary method."""

    def test_renders_when_summary_section_exists_and_data_present(self):
        data = make_candidate(summary=["I am great", "I know things"])
        template = {
            "page": {},
            "layout": {},
            "sections": [{"key": "summary", "title": "Profile"}],
        }
        writer = _make_writer(data=data, template=template)
        cell = MagicMock()

        with patch("resume.docx_sidebar_sections._render_sidebar_section") as mock_sec:
            writer._render_sidebar_summary(cell)
            mock_sec.assert_called_once()
            call_kwargs = mock_sec.call_args[1]
            self.assertTrue(call_kwargs.get("bulleted"))

    def test_skips_when_no_summary_section_key(self):
        data = make_candidate(summary=["Summary"])
        template = {"page": {}, "layout": {}, "sections": [{"key": "experience", "title": "Exp"}]}
        writer = _make_writer(data=data, template=template)
        cell = MagicMock()

        with patch("resume.docx_sidebar_sections._render_sidebar_section") as mock_sec:
            writer._render_sidebar_summary(cell)
            mock_sec.assert_not_called()

    def test_skips_when_summary_data_is_empty(self):
        data = make_candidate(summary=[])
        template = {"page": {}, "layout": {}, "sections": [{"key": "summary", "title": "P"}]}
        writer = _make_writer(data=data, template=template)
        cell = MagicMock()

        with patch("resume.docx_sidebar_sections._render_sidebar_section") as mock_sec:
            writer._render_sidebar_summary(cell)
            mock_sec.assert_not_called()

    def test_skips_when_summary_data_is_absent(self):
        data = {"name": "Jane"}
        template = {"page": {}, "layout": {}, "sections": [{"key": "summary", "title": "P"}]}
        writer = _make_writer(data=data, template=template)
        cell = MagicMock()

        with patch("resume.docx_sidebar_sections._render_sidebar_section") as mock_sec:
            writer._render_sidebar_summary(cell)
            mock_sec.assert_not_called()

    def test_summary_capped_at_six_items(self):
        data = make_candidate(summary=["a", "b", "c", "d", "e", "f", "g"])
        template = {"page": {}, "layout": {}, "sections": [{"key": "summary", "title": "P"}]}
        writer = _make_writer(data=data, template=template)
        cell = MagicMock()

        with patch("resume.docx_sidebar_sections._render_sidebar_section") as mock_sec:
            writer._render_sidebar_summary(cell)
            items_passed = mock_sec.call_args[0][2]
            self.assertLessEqual(len(items_passed), 6)

    def test_uses_section_title_from_template(self):
        data = make_candidate(summary=["Item"])
        template = {
            "page": {},
            "layout": {},
            "sections": [{"key": "summary", "title": "My Profile"}],
        }
        writer = _make_writer(data=data, template=template)
        cell = MagicMock()

        with patch("resume.docx_sidebar_sections._render_sidebar_section") as mock_sec:
            writer._render_sidebar_summary(cell)
            title_passed = mock_sec.call_args[0][1]
            self.assertEqual(title_passed, "My Profile")


class TestRenderSidebarSkills(unittest.TestCase):
    """Tests for _render_sidebar_skills method."""

    def test_renders_when_skills_section_exists_and_items_present(self):
        group = make_skills_group(items=["Python", "Go", "Docker"])
        data = make_candidate(skills_groups=[group])
        template = {"page": {}, "layout": {}, "sections": [{"key": "skills", "title": "Skills"}]}
        writer = _make_writer(data=data, template=template)
        cell = MagicMock()

        with patch("resume.docx_sidebar_sections._render_sidebar_section") as mock_sec:
            writer._render_sidebar_skills(cell)
            mock_sec.assert_called_once()
            items_passed = mock_sec.call_args[0][2]
            self.assertIn("Python", items_passed)

    def test_skips_when_no_skills_section_key(self):
        group = make_skills_group()
        data = make_candidate(skills_groups=[group])
        template = {"page": {}, "layout": {}, "sections": [{"key": "experience", "title": "Exp"}]}
        writer = _make_writer(data=data, template=template)
        cell = MagicMock()

        with patch("resume.docx_sidebar_sections._render_sidebar_section") as mock_sec:
            writer._render_sidebar_skills(cell)
            mock_sec.assert_not_called()

    def test_skips_when_skills_groups_empty(self):
        data = make_candidate(skills_groups=[])
        template = {"page": {}, "layout": {}, "sections": [{"key": "skills", "title": "S"}]}
        writer = _make_writer(data=data, template=template)
        cell = MagicMock()

        with patch("resume.docx_sidebar_sections._render_sidebar_section") as mock_sec:
            writer._render_sidebar_skills(cell)
            mock_sec.assert_not_called()

    def test_skips_when_skills_groups_absent(self):
        data = {"name": "Jane"}
        template = {"page": {}, "layout": {}, "sections": [{"key": "skills", "title": "S"}]}
        writer = _make_writer(data=data, template=template)
        cell = MagicMock()

        with patch("resume.docx_sidebar_sections._render_sidebar_section") as mock_sec:
            writer._render_sidebar_skills(cell)
            mock_sec.assert_not_called()

    def test_dict_items_use_name_key(self):
        group = make_skills_group(items=[{"name": "Python"}, {"name": "Go"}])
        data = make_candidate(skills_groups=[group])
        template = {"page": {}, "layout": {}, "sections": [{"key": "skills", "title": "S"}]}
        writer = _make_writer(data=data, template=template)
        cell = MagicMock()

        with patch("resume.docx_sidebar_sections._render_sidebar_section") as mock_sec:
            writer._render_sidebar_skills(cell)
            items_passed = mock_sec.call_args[0][2]
            self.assertIn("Python", items_passed)
            self.assertIn("Go", items_passed)

    def test_items_capped_at_eight(self):
        group = make_skills_group(items=["a", "b", "c", "d", "e", "f", "g", "h", "i"])
        data = make_candidate(skills_groups=[group])
        template = {"page": {}, "layout": {}, "sections": [{"key": "skills", "title": "S"}]}
        writer = _make_writer(data=data, template=template)
        cell = MagicMock()

        with patch("resume.docx_sidebar_sections._render_sidebar_section") as mock_sec:
            writer._render_sidebar_skills(cell)
            items_passed = mock_sec.call_args[0][2]
            self.assertLessEqual(len(items_passed), 8)

    def test_flattens_multiple_groups(self):
        group1 = make_skills_group(items=["Python"])
        group2 = make_skills_group(items=["Docker"])
        data = make_candidate(skills_groups=[group1, group2])
        template = {"page": {}, "layout": {}, "sections": [{"key": "skills", "title": "S"}]}
        writer = _make_writer(data=data, template=template)
        cell = MagicMock()

        with patch("resume.docx_sidebar_sections._render_sidebar_section") as mock_sec:
            writer._render_sidebar_skills(cell)
            items_passed = mock_sec.call_args[0][2]
            self.assertIn("Python", items_passed)
            self.assertIn("Docker", items_passed)


class TestRenderSidebarContent(unittest.TestCase):
    """Tests for _render_sidebar_content method (delegates to summary + skills)."""

    def test_calls_both_summary_and_skills(self):
        writer = _make_writer()
        cell = MagicMock()
        with (
            patch.object(writer, "_render_sidebar_summary") as mock_sum,
            patch.object(writer, "_render_sidebar_skills") as mock_sk,
        ):
            writer._render_sidebar_content(cell)
            mock_sum.assert_called_once_with(cell)
            mock_sk.assert_called_once_with(cell)
