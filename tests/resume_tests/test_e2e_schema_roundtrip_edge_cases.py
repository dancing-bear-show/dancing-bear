"""End-to-end pipeline test for the consolidated resume schema: empty, invalid and corrupted input, fixture integrity.

Walks the real production path a ``resume render`` invocation takes::

    fixture dict
      -> Resume.from_dict            (schema.py)
      -> align_candidate_to_job      (aligner.py)
      -> FilterPipeline              (pipeline.py: overlays, skills, experience, priority)
      -> write_resume_docx           (docx_writer.py)
      -> re-extract text from the .docx
      -> assert every section that went in comes out

Why the re-extraction step carries the weight
---------------------------------------------
Unit tests assert that a section *types* correctly. They cannot see a section
that types cleanly and then renders to nothing, because nothing in the typed
domain is wrong -- the loss happens in the renderer, one layer down. That exact
bug class appeared repeatedly during this migration: ``label``-keyed entries
rendering blank, alias-keyed items vanishing, an empty scalar summary emitting a
bare heading, ``line``/``priority`` key-salad. Every one of those shipped past a
green unit suite.

So the assertions here compare *rendered prose* against the fixture's own
strings. Asserting the document is non-empty, or that it has the right paragraph
count, would not catch any of the five. Asserting that "Certified Fictional
Operator" appears as text does.

Entry point
-----------
Rendering goes through ``write_resume_docx``, because that is what
``resume.cli.main.cmd_render`` calls and what the golden harness renders with.
``create_resume_writer``/``StandardResumeWriter`` is a second, *differently
behaved* entry point -- it suppresses headings for empty sections and
``write_resume_docx`` does not -- so the empty-section expectations below are
pinned per entry point rather than assumed common. See
``test_empty_section_renders_without_body_through_writer_factory``.

Fixture data
------------
Entirely synthetic. Names, hosts and phone numbers use reserved/example forms
(``example.com``, ``.invalid``, the 555-01xx block), matching the convention in
``golden/golden_fixtures.py``. This file is committed, so a fixture seeded from
real candidate data would publish PII permanently.

Experience entries are **flat**. Multi-role promotion (``roles`` nesting,
``group_id``) is not a shape this schema models -- it was deferred at the design
gate. Two positions at one company are two independent flat entries, which is
what ``two_roles_same_company`` below exercises.

No external binaries. DOCX rendering is pure python-docx; only PDF conversion
would need ``soffice``, and this test never converts.
"""

from __future__ import annotations

import json
import logging
import unittest
from pathlib import Path
from typing import Any

from resume.docx_base import create_resume_writer
from resume.io_utils import read_yaml_or_json
from resume.schema import Resume
from resume.schema_items import Education
from tests.resume_tests.e2e_schema_roundtrip_helpers import (
    BULLET_RECENT,
    CERTIFICATION,
    COMPANY,
    DEGREE,
    INSTITUTION,
    NAME,
    SKILL_GROUP_ITEM,
    SUMMARY_TEXT,
    TECHNOLOGY,
    E2EPipelineTestBase,
    extract_paragraphs,
    make_full_candidate,
    make_template,
    render_text,
)

from .fixtures import make_education_entry, make_keyword_spec


def render_text_via_factory(resume: Resume, template: dict[str, Any], out_dir: str) -> list[str]:
    """Render through ``create_resume_writer``, the empty-section-aware path."""
    path = str(Path(out_dir) / "factory.docx")
    create_resume_writer(resume, template).write(path)
    return extract_paragraphs(path)


class EmptyAndMissingSectionTests(E2EPipelineTestBase):
    """Sad paths: degradation, not exceptions. Validation is advisory."""

    def test_empty_section_renders_without_crashing(self) -> None:
        """An empty section must not break the render."""
        candidate = {"name": "Empty Placeholder", "summary": SUMMARY_TEXT, "interests": []}
        resume = Resume.from_dict(candidate)
        paragraphs = render_text(resume, make_template(), self.out_dir)
        self.assertProseIn("Empty Placeholder", paragraphs)
        self.assertProseIn(SUMMARY_TEXT.rstrip("."), paragraphs)

    def test_empty_section_renders_without_body_through_writer_factory(self) -> None:
        """``create_resume_writer`` suppresses the heading of an empty section.

        Pinned against this entry point specifically. ``write_resume_docx``
        emits the heading unconditionally -- the two paths differ, and this
        asserts the guard where the guard actually lives
        (``docx_standard._section_has_data``).
        """
        candidate = {"name": "Empty Placeholder", "summary": SUMMARY_TEXT, "interests": []}
        resume = Resume.from_dict(candidate)
        paragraphs = render_text_via_factory(resume, make_template(), self.out_dir)
        self.assertProseIn(SUMMARY_TEXT.rstrip("."), paragraphs)
        self.assertProseNotIn("Interests", paragraphs)

    def test_empty_scalar_summary_emits_no_summary_heading(self) -> None:
        """The regression that shipped once: a bare heading over no body.

        An empty scalar ``summary`` normalizes to ``[PriorityItem(text="")]``,
        which is truthy where ``""`` was falsy. ``_data_key_is_truthy``
        special-cases the scalar origin so the section stays suppressed.
        """
        resume = Resume.from_dict({"name": "Empty Placeholder", "summary": "", "headline": ""})
        paragraphs = render_text_via_factory(resume, make_template(), self.out_dir)
        self.assertProseIn("Empty Placeholder", paragraphs)
        self.assertProseNotIn("Summary", paragraphs)

    def test_all_optional_sections_absent_renders_minimal_document(self) -> None:
        """Name only: a minimal document, no crash."""
        resume = Resume.from_dict({"name": "Minimal Placeholder"})
        paragraphs = render_text_via_factory(resume, make_template(), self.out_dir)
        self.assertEqual(["Minimal Placeholder"], paragraphs)

    def test_all_optional_sections_absent_survives_the_full_pipeline(self) -> None:
        """The same minimal input through align + filter + render."""
        filtered, alignment = self.run_pipeline({"name": "Minimal Placeholder"})
        self.assertEqual([], alignment["matched_keywords"])
        paragraphs = render_text(filtered, make_template(), self.out_dir)
        self.assertProseIn("Minimal Placeholder", paragraphs)

    def test_experience_entry_missing_title_still_renders_via_company(self) -> None:
        """Documented fallback: the header renders on company alone.

        ``ExperienceSectionRenderer._render_experience_entry`` gates the header
        on ``title or company``, so a title-less entry keeps its company, span
        and bullets rather than disappearing.
        """
        candidate = {
            "name": "Untitled Placeholder",
            "experience": [
                {
                    "company": COMPANY,
                    "start": "2020",
                    "end": "2024",
                    "bullets": [{"text": BULLET_RECENT, "priority": 1.0}],
                }
            ],
        }
        resume = Resume.from_dict(candidate)
        self.assertEqual("", resume.experience[0].title)

        paragraphs = render_text(resume, make_template(), self.out_dir)
        self.assertProseIn(COMPANY, paragraphs)
        self.assertProseIn(BULLET_RECENT.rstrip("."), paragraphs)


class InvalidShapeTests(E2EPipelineTestBase):
    """Wrong-shaped input degrades with a warning; it never raises."""

    def test_invalid_section_shape_falls_back_and_warns_naming_the_key(self) -> None:
        """A wrong-typed section becomes ``[]`` and names itself in the warning."""
        candidate = {
            "name": "Malformed Placeholder",
            "summary": SUMMARY_TEXT,
            "experience": "not-a-list",
            "interests": {"unexpected": "mapping"},
        }
        with self.assertLogs("resume.schema", level=logging.WARNING) as captured:
            resume = Resume.from_dict(candidate)

        self.assertEqual([], resume.experience)
        self.assertEqual([], resume.interests)

        messages = "\n".join(captured.output)
        self.assertIn("Resume.experience", messages)
        self.assertIn("Resume.interests", messages)

    def test_invalid_section_shape_still_renders_the_rest(self) -> None:
        """The offending section is lost; every other section still renders."""
        candidate = {
            "name": "Malformed Placeholder",
            "summary": SUMMARY_TEXT,
            "experience": "not-a-list",
            "education": [make_education_entry(degree=DEGREE, institution=INSTITUTION)],
        }
        with self.assertLogs("resume.schema", level=logging.WARNING):
            resume = Resume.from_dict(candidate)

        paragraphs = render_text(resume, make_template(), self.out_dir)
        self.assertProseIn("Malformed Placeholder", paragraphs)
        self.assertProseIn(SUMMARY_TEXT.rstrip("."), paragraphs)
        self.assertProseIn(DEGREE, paragraphs)

    def test_rejects_invalid_top_level_document(self) -> None:
        """A non-dict *document* raises rather than falling back.

        This is the one carve-out from the advisory policy the tests above
        exercise. A wrong-typed argument is a programming error at an API
        boundary, not malformed candidate data: there is no document to
        salvage. It previously returned an empty ``Resume``, which rendered a
        blank document with nothing reporting a failure.
        """
        with self.assertRaises(TypeError) as ctx:
            Resume.from_dict(["not", "a", "dict"])

        self.assertIn("list", str(ctx.exception))
        self.assertIn("dict", str(ctx.exception))

    def test_invalid_list_item_shape_degrades_to_defaults(self) -> None:
        """A non-dict item inside a typed list becomes a default item."""
        with self.assertLogs("resume.schema", level=logging.WARNING):
            resume = Resume.from_dict({"name": "Malformed Placeholder", "education": [42]})

        self.assertEqual(1, len(resume.education))
        self.assertIsInstance(resume.education[0], Education)
        self.assertEqual("", resume.education[0].degree)

    def test_valid_section_shape_emits_no_warning(self) -> None:
        """Happy-path pair: clean input must stay silent.

        Without this, a change that warned on *everything* would still pass
        every assertion above.
        """
        logger = logging.getLogger("resume.schema")
        with self.assertNoLogs(logger, level=logging.WARNING):
            resume = Resume.from_dict(make_full_candidate())
        self.assertEqual(2, len(resume.experience))


class CorruptedCandidateJsonTests(E2EPipelineTestBase):
    """The one genuine error path: the JSON parser, not schema validation.

    Schema validation is advisory and never raises. A truncated file is a
    different failure entirely -- it never reaches the schema, because
    ``json.loads`` cannot produce a document at all. Conflating the two would
    assert that malformed *content* raises, which it must not.
    """

    def _write(self, name: str, text: str) -> str:
        path = Path(self.out_dir) / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    def test_rejects_truncated_candidate_json_with_a_clear_error(self) -> None:
        path = self._write("truncated.json", f'{{"name": "{NAME}", "experience": [{{"title": "Eng"')

        with self.assertRaises(json.JSONDecodeError) as ctx:
            read_yaml_or_json(path)

        error = ctx.exception
        self.assertIsInstance(error, ValueError)
        # A clear error locates the fault, so the file can actually be fixed.
        # Only the structured attributes are asserted: the message text itself
        # is a CPython implementation detail and varies across versions.
        self.assertGreater(error.pos, 0)
        self.assertEqual(1, error.lineno)
        self.assertGreater(error.colno, 0)

    def test_rejects_empty_candidate_json(self) -> None:
        path = self._write("empty.json", "")
        with self.assertRaises(json.JSONDecodeError):
            read_yaml_or_json(path)

    def test_rejects_missing_candidate_file(self) -> None:
        with self.assertRaises(FileNotFoundError):
            read_yaml_or_json(str(Path(self.out_dir) / "absent.json"))

    def test_reads_well_formed_candidate_json(self) -> None:
        """Happy-path pair: the reader loads a good file end to end."""
        candidate = make_full_candidate()
        path = self._write("good.json", json.dumps(candidate))

        loaded = read_yaml_or_json(path)
        self.assertEqual(candidate, loaded)

        resume = Resume.from_dict(loaded)
        paragraphs = render_text(resume, make_template(), self.out_dir)
        self.assertProseIn(NAME, paragraphs)
        self.assertProseIn(CERTIFICATION, paragraphs)


class FixtureIntegrityTests(unittest.TestCase):
    """The fixture itself must keep exercising what it claims to."""

    def test_fixture_covers_every_typed_section_the_schema_models(self) -> None:
        """Guards against a section being added to the schema and missed here."""
        candidate = make_full_candidate()
        typed_sections = {
            "summary",
            "skills_groups",
            "experience",
            "interests",
            "presentations",
            "technologies",
            "languages",
            "coursework",
            "certifications",
            "education",
        }
        missing = typed_sections - set(candidate)
        self.assertEqual(set(), missing, f"fixture is missing sections: {missing}")

    def test_fixture_covers_the_untyped_sections(self) -> None:
        candidate = make_full_candidate()
        for section in ("skills", "teaching", "contact"):
            with self.subTest(section=section):
                self.assertIn(section, candidate)

    def test_template_lists_every_renderable_section(self) -> None:
        """Every registered renderer key appears in the fixture template."""
        from resume.docx_standard import SECTION_RENDERERS

        template_keys = {section["key"] for section in make_template()["sections"]}
        self.assertEqual(set(SECTION_RENDERERS), template_keys)

    def test_keyword_spec_helper_builds_the_expected_shape(self) -> None:
        """Reuses the suite's own spec factory rather than hand-rolling one."""
        spec = make_keyword_spec(required=[SKILL_GROUP_ITEM], preferred=[TECHNOLOGY])
        self.assertEqual([SKILL_GROUP_ITEM], spec["required"])
        self.assertEqual([TECHNOLOGY], spec["preferred"])


if __name__ == "__main__":
    unittest.main()
