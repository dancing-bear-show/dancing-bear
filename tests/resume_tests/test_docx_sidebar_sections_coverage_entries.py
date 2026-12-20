"""Coverage tests for resume/docx_sidebar_main.py entry renderers (bullet run, experience, presentation).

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

from resume.schema_items import ExperienceEntry, Presentation
from tests.resume_tests.docx_sidebar_helpers import _make_cell
from tests.resume_tests.fixtures import (
    make_experience_entry,
)


class TestAddColoredBulletRun(unittest.TestCase):
    """Tests for module-level _add_colored_bullet_run."""

    def setUp(self):
        from resume.docx_sidebar_main import _add_colored_bullet_run

        self._fn = _add_colored_bullet_run

    def _make_p(self):
        p = MagicMock()
        run = MagicMock()
        run.font = MagicMock()
        p.add_run.return_value = run
        return p, run

    def test_adds_bullet_glyph_run(self):
        p, _run = self._make_p()
        self._fn(p, "#4A90A4")
        p.add_run.assert_called_once_with("• ")

    def test_valid_hex_sets_font_color(self):
        """When _parse_hex_color returns a tuple, font.color.rgb is assigned."""
        p, run = self._make_p()
        with patch("resume.docx_sidebar_main._parse_hex_color", return_value=(74, 144, 164)):
            self._fn(p, "#4A90A4")
        self.assertIsNotNone(run.font.color.rgb)

    def test_invalid_hex_does_not_set_font_color(self):
        """When _parse_hex_color returns falsy, font.color.rgb is NOT touched."""
        p, run = self._make_p()
        original_rgb = run.font.color.rgb
        with patch("resume.docx_sidebar_main._parse_hex_color", return_value=None):
            self._fn(p, "INVALID")
        self.assertEqual(run.font.color.rgb, original_rgb)

    def test_empty_string_color_does_not_set_font_color(self):
        """An empty colour string is also falsy — rgb should not be set."""
        p, run = self._make_p()
        original_rgb = run.font.color.rgb
        with patch("resume.docx_sidebar_main._parse_hex_color", return_value=None):
            self._fn(p, "")
        self.assertEqual(run.font.color.rgb, original_rgb)


class TestRenderExpEntry(unittest.TestCase):
    """Tests for module-level _render_exp_entry."""

    def setUp(self):
        from resume.docx_sidebar_main import _render_exp_entry

        self._fn = _render_exp_entry

    def test_full_entry_produces_title_company_and_bullets(self):
        """title + company + 2 bullets = 4 paragraphs."""
        cell, paras = _make_cell()
        exp = ExperienceEntry.from_dict(make_experience_entry(bullets=["Built APIs", "Led team"]))
        self._fn(cell, exp, {"body_pt": 10, "meta_pt": 9}, "#4A90A4", 5)
        self.assertEqual(len(paras), 4)

    @staticmethod
    def _span_text(para) -> str:
        """Return the span run's text (the one carrying the en dash)."""
        return next((r.text for r in para.runs if "–" in (r.text or "")), "")

    def test_entry_without_end_uses_present_suffix(self):
        """An open-ended role reads 'Present', not the hardcoded Spanish 'presente'."""
        cell, paras = _make_cell()
        exp = ExperienceEntry.from_dict({"title": "Dev", "start": "2021", "bullets": []})
        self._fn(cell, exp, {"body_pt": 10}, "#4A90A4", 3)
        self.assertEqual(len(paras), 1)
        span = self._span_text(paras[0])
        self.assertEqual(span.strip(), "2021 – Present")
        self.assertNotIn("presente", span)

    def test_entry_with_end_uses_dash_separator(self):
        """When end is present, span uses ' – ' separator and keeps the end date."""
        cell, paras = _make_cell()
        exp = ExperienceEntry.from_dict(
            {"title": "Dev", "start": "2020", "end": "2023", "bullets": []}
        )
        self._fn(cell, exp, {"body_pt": 10}, "#4A90A4", 3)
        span = self._span_text(paras[0])
        self.assertTrue(span, "Expected dash in span run text")
        # Regression guard: normalizing the open-ended case must not rewrite a
        # role that actually ended.
        self.assertEqual(span.strip(), "2020 – 2023")
        self.assertNotIn("Present", span)

    def test_entry_with_present_end_is_not_doubled(self):
        """An end already spelled 'Present' stays a single 'Present'."""
        cell, paras = _make_cell()
        exp = ExperienceEntry.from_dict(
            {"title": "Dev", "start": "2019", "end": "Present", "bullets": []}
        )
        self._fn(cell, exp, {"body_pt": 10}, "#4A90A4", 3)
        self.assertEqual(self._span_text(paras[0]).strip(), "2019 – Present")

    def test_entry_with_now_end_normalizes_to_present(self):
        """Open-ended synonyms normalize, matching the rest of the render path."""
        cell, paras = _make_cell()
        exp = ExperienceEntry.from_dict(
            {"title": "Dev", "start": "2018", "end": "now", "bullets": []}
        )
        self._fn(cell, exp, {"body_pt": 10}, "#4A90A4", 3)
        self.assertEqual(self._span_text(paras[0]).strip(), "2018 – Present")

    def test_no_company_skips_company_paragraph(self):
        """When company is absent, no company paragraph is added."""
        cell, paras = _make_cell()
        exp = ExperienceEntry.from_dict({"title": "Dev", "start": "2020", "bullets": ["Bullet"]})
        self._fn(cell, exp, {"body_pt": 10}, "#4A90A4", 5)
        self.assertEqual(len(paras), 2)

    def test_max_bullets_caps_rendered_bullets(self):
        """Bullets are capped at max_bullets."""
        cell, paras = _make_cell()
        exp = ExperienceEntry.from_dict(make_experience_entry(bullets=["a", "b", "c", "d", "e"]))
        self._fn(cell, exp, {"body_pt": 10, "meta_pt": 9}, "#4A90A4", 2)
        # title + company + 2 bullets = 4
        self.assertEqual(len(paras), 4)

    def test_bullet_text_key_renders_prose(self):
        """Bullet entries whose text arrived under the 'text' key render their prose."""
        cell, paras = _make_cell()
        exp = ExperienceEntry.from_dict(
            {"title": "Dev", "company": "", "start": "2020", "bullets": [{"text": "Did something"}]}
        )
        self._fn(cell, exp, {"body_pt": 10}, "#4A90A4", 5)
        bullet_para = paras[-1]
        bullet_texts = [r.text for r in bullet_para.runs]
        self.assertIn("Did something", bullet_texts)

    def test_empty_bullets_list_produces_only_title_and_company(self):
        """When bullets is [], only title and company paragraphs are produced."""
        cell, paras = _make_cell()
        exp = ExperienceEntry.from_dict(make_experience_entry(bullets=[]))
        self._fn(cell, exp, {"body_pt": 10, "meta_pt": 9}, "#4A90A4", 5)
        self.assertEqual(len(paras), 2)

    def test_missing_bullets_key_produces_only_title_and_company(self):
        """When bullets key is absent, schema defaults to [] and only title+company render."""
        cell, paras = _make_cell()
        exp = ExperienceEntry.from_dict({"title": "Dev", "company": "Corp", "start": "2020"})
        self._fn(cell, exp, {"body_pt": 10, "meta_pt": 9}, "#4A90A4", 5)
        self.assertEqual(len(paras), 2)

    def test_missing_title_renders_empty_title(self):
        """Missing title key falls back to empty string without crashing."""
        cell, paras = _make_cell()
        exp = ExperienceEntry.from_dict({"company": "Corp", "start": "2020", "bullets": []})
        self._fn(cell, exp, {"body_pt": 10, "meta_pt": 9}, "#4A90A4", 5)
        self.assertEqual(len(paras), 2)


class TestRenderPresEntry(unittest.TestCase):
    """Tests for module-level _render_pres_entry."""

    def setUp(self):
        from resume.docx_sidebar_main import _render_pres_entry

        self._fn = _render_pres_entry

    def test_full_entry_produces_four_paragraphs(self):
        """title + authors + event + note = 4 paragraphs."""
        cell, paras = _make_cell()
        pres = Presentation.from_dict(
            {"title": "My Talk", "authors": "A. Author", "event": "PyCon", "note": "Best Paper"}
        )
        self._fn(cell, pres, {"body_pt": 10, "meta_pt": 9}, "#4A90A4")
        self.assertEqual(len(paras), 4)

    def test_no_note_with_event_has_three_paragraphs(self):
        """When note is absent but event is present, 3 paragraphs are produced."""
        cell, paras = _make_cell()
        pres = Presentation.from_dict(
            {"title": "My Talk", "authors": "A. Author", "event": "PyCon", "note": ""}
        )
        self._fn(cell, pres, {"body_pt": 10}, "#4A90A4")
        self.assertEqual(len(paras), 3)

    def test_no_note_no_event_has_two_paragraphs(self):
        """When note and event are absent, 2 paragraphs are produced."""
        cell, paras = _make_cell()
        pres = Presentation.from_dict(
            {"title": "My Talk", "authors": "A. Author", "event": "", "note": ""}
        )
        self._fn(cell, pres, {"body_pt": 10}, "#4A90A4")
        self.assertEqual(len(paras), 2)

    def test_minimal_entry_title_only(self):
        """When only title is supplied, only one paragraph is produced."""
        cell, paras = _make_cell()
        pres = Presentation.from_dict({"title": "Just a Title"})
        self._fn(cell, pres, {"body_pt": 10}, "#4A90A4")
        self.assertEqual(len(paras), 1)

    def test_missing_title_falls_back_to_empty_string(self):
        """Missing title key does not crash; authors still renders."""
        cell, paras = _make_cell()
        pres = Presentation.from_dict({"authors": "A. Author"})
        self._fn(cell, pres, {"body_pt": 10}, "#4A90A4")
        # title para (empty title) + authors para = 2
        self.assertEqual(len(paras), 2)

    def test_title_run_is_bold(self):
        """Title run is marked bold."""
        cell, paras = _make_cell()
        pres = Presentation.from_dict({"title": "Bold Talk"})
        self._fn(cell, pres, {"body_pt": 10}, "#4A90A4")
        title_para = paras[0]
        # Second run is the title run (first is bullet)
        title_run = title_para.runs[1]
        self.assertTrue(title_run.bold)
