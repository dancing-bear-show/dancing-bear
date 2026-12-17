"""Opt-in ``dates_right`` experience header layout, hanging bullets, role spacing.

Renders through a real python-docx ``Document`` and asserts on the generated
paragraphs. Every opt-in behaviour is paired with a default-config assertion so
a leak into existing templates fails here.
"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

HAVE_DOCX = importlib.util.find_spec("docx") is not None

if HAVE_DOCX:
    from docx import Document
    from docx.enum.text import WD_TAB_ALIGNMENT
    from docx.shared import Inches, Pt

    from resume.docx_sections_exp import ExperienceSectionRenderer, abbreviate_month
    from resume.schema import Resume

_TEMPLATES = Path(__file__).resolve().parents[3] / "src" / "resume" / "config"

_ROLES = {
    "experience": [
        {
            "title": "Staff Engineer",
            "company": "Example Corp",
            "location": "Nowhere, ZZ",
            "start": "November 2020",
            "end": "May 2025",
            "bullets": ["First bullet.", "Second bullet."],
        },
        {
            "title": "Network Operations, Example Inc. and Sample Stores",
            "company": "",
            "start": "2015",
            "end": "present",
            "bullets": ["Older bullet."],
        },
    ]
}

_DATES_RIGHT = {
    "header_layout": "dates_right",
    "abbreviate_months": True,
    "bullet_hanging_indent": True,
    "role_space_before_pt": 5,
    "item_color": "#2E5090",
    "duration_color": "#5A5A5A",
    "meta_pt": 9.5,
}


def _render(sec: dict) -> list:
    doc = Document()
    s = doc.sections[0]
    s.left_margin = s.right_margin = Inches(0.5)
    ExperienceSectionRenderer(doc, {}).render(Resume.from_dict(_ROLES), sec)
    return list(doc.paragraphs)


def _headers(paras: list) -> list:
    return [p for p in paras if p.text and not p.text.lstrip().startswith("•")]


@unittest.skipUnless(HAVE_DOCX, "python-docx not installed")
class TestDatesRightHeader(unittest.TestCase):
    def test_header_text_and_tab_stop(self):
        h = _headers(_render(_DATES_RIGHT))[0]
        self.assertEqual(h.text, "Staff Engineer, Example Corp\tNov 2020 – May 2025")
        for bad in (" at ", "[", "(", "Nowhere"):
            self.assertNotIn(bad, h.text)
        stops = list(h.paragraph_format.tab_stops)
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0].alignment, WD_TAB_ALIGNMENT.RIGHT)
        self.assertEqual(stops[0].position, Inches(7.5))  # 8.5in page - 2 x 0.5in

    def test_title_and_company_bold_dates_not(self):
        h = _headers(_render(_DATES_RIGHT))[0]
        runs = {r.text: r for r in h.runs}
        self.assertTrue(runs["Staff Engineer"].bold)
        self.assertTrue(runs["Example Corp"].bold)
        dates = runs["Nov 2020 – May 2025"]
        self.assertFalse(dates.bold)
        self.assertEqual(dates.font.size, Pt(9.5))

    def test_empty_company_is_title_only(self):
        h = _headers(_render(_DATES_RIGHT))[1]
        self.assertEqual(
            h.text, "Network Operations, Example Inc. and Sample Stores\t2015 – Present"
        )
        self.assertNotIn(", \t", h.text)

    def test_default_layout_unchanged(self):
        h = _headers(_render({}))[0]
        self.assertIn(" at ", h.text)
        self.assertIn("[Nowhere, ZZ]", h.text)
        self.assertIn("(November 2020 – May 2025)", h.text)
        self.assertNotIn("\t", h.text)
        self.assertEqual(len(list(h.paragraph_format.tab_stops)), 0)

    def test_unknown_layout_falls_back_to_inline(self):
        with self.assertLogs("resume.docx_sections_exp", level="WARNING"):
            h = _headers(_render({"header_layout": "sideways"}))[0]
        self.assertIn(" at ", h.text)


@unittest.skipUnless(HAVE_DOCX, "python-docx not installed")
class TestAbbreviateMonths(unittest.TestCase):
    def test_abbreviation(self):
        self.assertEqual(abbreviate_month("November 2020"), "Nov 2020")
        self.assertEqual(abbreviate_month("May 2025"), "May 2025")
        self.assertEqual(abbreviate_month("Present"), "Present")

    def test_non_month_strings_untouched(self):
        cases = ("2020", "Q3 2020", "Nov 2020", "Summer 2020", "November", "")
        for text in cases + ("november 2020", "Sept 2020", "Nov. 2020"):
            self.assertEqual(abbreviate_month(text), text)

    def test_span_abbreviated_only_when_enabled(self):
        renderer = ExperienceSectionRenderer(Document(), {})
        e = Resume.from_dict(_ROLES).experience[0]
        self.assertEqual(renderer._format_date_span(e, abbreviate=True), "Nov 2020 – May 2025")
        self.assertEqual(renderer._format_date_span(e), "November 2020 – May 2025")


@unittest.skipUnless(HAVE_DOCX, "python-docx not installed")
class TestHangingBulletsAndSpacing(unittest.TestCase):
    def _bullets(self, sec: dict) -> list:
        return [p for p in _render(sec) if p.text.lstrip().startswith("•")]

    def test_hanging_indent_enabled(self):
        bullets = self._bullets(_DATES_RIGHT)
        self.assertEqual(len(bullets), 3)
        for p in bullets:
            self.assertGreater(p.paragraph_format.left_indent, 0)
            self.assertLess(p.paragraph_format.first_line_indent, 0)
            self.assertEqual(p.paragraph_format.left_indent, -p.paragraph_format.first_line_indent)
        self.assertEqual(bullets[0].text, "•\tFirst bullet")

    def test_hanging_indent_disabled_is_flush_left(self):
        for p in self._bullets({"header_layout": "dates_right"}):
            self.assertEqual(p.paragraph_format.left_indent, 0)
            self.assertEqual(p.paragraph_format.first_line_indent, 0)
            self.assertTrue(p.text.startswith("• "))

    def test_role_spacing_after_first_only(self):
        h = _headers(_render(_DATES_RIGHT))
        self.assertEqual(h[0].paragraph_format.space_before, Pt(0))
        self.assertEqual(h[1].paragraph_format.space_before, Pt(5))

    def test_role_spacing_skips_first_printed_header(self):
        roles = {"experience": [{"title": "", "company": "", "bullets": ["Orphan."]}]}
        roles["experience"] += _ROLES["experience"]
        doc = Document()
        ExperienceSectionRenderer(doc, {}).render(Resume.from_dict(roles), _DATES_RIGHT)
        h = _headers(list(doc.paragraphs))
        self.assertEqual(h[0].text.split("\t")[0], "Staff Engineer, Example Corp")
        self.assertEqual(h[0].paragraph_format.space_before, Pt(0))
        self.assertEqual(h[1].paragraph_format.space_before, Pt(5))

    def test_no_role_spacing_by_default(self):
        h = _headers(_render({}))
        self.assertEqual(h[1].paragraph_format.space_before, Pt(0))


class TestDatesRightTemplate(unittest.TestCase):
    def _load(self, name: str) -> dict:
        import yaml

        return yaml.safe_load((_TEMPLATES / name).read_text(encoding="utf-8"))

    def test_only_differences_from_dark_friendly(self):
        base = self._load("template.dark-friendly.yaml")
        new = self._load("template.dates-right.yaml")
        self.assertEqual(new["page"], base["page"])
        base_secs = {s["key"]: s for s in base["sections"]}
        new_secs = {s["key"]: s for s in new["sections"]}
        self.assertNotIn("technologies", new_secs)
        self.assertEqual(set(base_secs) - set(new_secs), {"technologies"})
        for key, sec in new_secs.items():
            if key != "experience":
                self.assertEqual(sec, base_secs[key], key)
        exp_new = dict(new_secs["experience"])
        for k in (
            "header_layout",
            "abbreviate_months",
            "bullet_hanging_indent",
            "role_space_before_pt",
        ):
            exp_new.pop(k)
        # Keys the inline layout reads and dates_right does not.
        inert = {"inline_dates", "location_color", "location_brackets", "duration_brackets"}
        exp_base = {k: v for k, v in base_secs["experience"].items() if k not in inert}
        self.assertEqual(exp_new, exp_base)
        self.assertFalse(inert & set(new_secs["experience"]))
        e = new_secs["experience"]
        self.assertEqual(e["header_layout"], "dates_right")
        self.assertIs(e["abbreviate_months"], True)
        self.assertIs(e["bullet_hanging_indent"], True)
        self.assertEqual(e["role_space_before_pt"], 5)


if __name__ == "__main__":
    unittest.main()
