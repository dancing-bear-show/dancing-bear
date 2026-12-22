"""Synthetic fixtures, render helpers and base TestCase for the e2e schema round-trip tests."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from resume.aligner import align_candidate_to_job
from resume.docx_writer import write_resume_docx
from resume.job import build_keyword_spec
from resume.pipeline import FilterPipeline
from resume.schema import Resume

from .fixtures import make_education_entry

__all__ = [
    "BULLET_PRIOR",
    "BULLET_RECENT",
    "CERTIFICATION",
    "CERTIFICATION_YEAR",
    "COMPANY",
    "CONTACT_WEBSITE",
    "COURSE",
    "COURSE_DESC",
    "DEGREE",
    "E2EPipelineTestBase",
    "EMAIL",
    "HEADLINE",
    "INSTITUTION",
    "INTEREST",
    "LANGUAGE",
    "LANGUAGE_LEVEL",
    "LOCATION",
    "NAME",
    "PHONE",
    "PRESENTATION",
    "PRESENTATION_EVENT",
    "SKILL_GROUP_ITEM",
    "SKILL_GROUP_TITLE",
    "SUMMARY_TEXT",
    "TEACHING_ENTRY",
    "TECHNOLOGY",
    "TITLE_PRIOR",
    "TITLE_RECENT",
    "UNTYPED_SKILL",
    "extract_paragraphs",
    "make_full_candidate",
    "make_template",
    "render_text",
]


# --- fixture strings -------------------------------------------------------
# Declared as constants so a round-trip assertion and the fixture that feeds it
# cannot drift apart: asserting a literal that no longer appears in the fixture
# would silently stop testing anything.

SUMMARY_TEXT = "Runs invented systems at an invented scale."


BULLET_RECENT = "Reduced imaginary Kubernetes latency by a fictional margin."


BULLET_PRIOR = "Built a make-believe Terraform deployment pipeline."


COMPANY = "Nonexistent Systems"


TITLE_RECENT = "Staff Engineer"


TITLE_PRIOR = "Senior Engineer"


DEGREE = "BSc Imaginary Computing"


INSTITUTION = "Invented University"


INTEREST = "Fictional cartography"


PRESENTATION = "Scaling Nothing In Particular"


PRESENTATION_EVENT = "MadeUpCon"


LANGUAGE = "Esperanto"


LANGUAGE_LEVEL = "Fluent"


COURSE = "Invented Algorithms"


COURSE_DESC = "Graduate seminar"


CERTIFICATION = "Certified Fictional Operator"


CERTIFICATION_YEAR = "2022"


TECHNOLOGY = "Terraform"


SKILL_GROUP_TITLE = "Platform"


SKILL_GROUP_ITEM = "Kubernetes"


TEACHING_ENTRY = "Intro to Nothing"


UNTYPED_SKILL = "Python"


NAME = "Ada Placeholder"


HEADLINE = "Staff Platform Engineer"


EMAIL = "ada@example.com"


PHONE = "+1-555-0142"


LOCATION = "Fictional City, ZZ"


# Nested under ``contact``; never promoted to ``Resume.website`` -- the
# renderer reads it live from the dict via ``_get_contact_field``.
CONTACT_WEBSITE = "ada.example.invalid"


def make_full_candidate() -> dict[str, Any]:
    """Every section the schema models, in the shapes real data uses.

    Deliberately mixes shapes the way production data does: ``summary`` as a
    list of priority items, ``skills_groups`` items carrying ``priority``, and
    the three untyped sections (``skills``, ``teaching``, ``contact``) in their
    raw form.
    """
    return {
        "name": NAME,
        "headline": HEADLINE,
        "email": EMAIL,
        "phone": PHONE,
        "location": LOCATION,
        "summary": [{"text": SUMMARY_TEXT, "priority": 1.0}],
        "skills_groups": [
            {
                "title": SKILL_GROUP_TITLE,
                "items": [{"name": SKILL_GROUP_ITEM, "priority": 1.0}],
            }
        ],
        "experience": two_roles_same_company(),
        "education": [make_education_entry(degree=DEGREE, institution=INSTITUTION, year="2015")],
        "interests": [{"text": INTEREST, "priority": 1.0}],
        "presentations": [
            {
                "title": PRESENTATION,
                "event": PRESENTATION_EVENT,
                "year": "2024",
                "priority": 1.0,
            }
        ],
        "languages": [{"name": LANGUAGE, "level": LANGUAGE_LEVEL}],
        "coursework": [{"name": COURSE, "desc": COURSE_DESC}],
        "certifications": [{"name": CERTIFICATION, "year": CERTIFICATION_YEAR}],
        "technologies": [{"name": TECHNOLOGY, "priority": 1.0}],
        # Deliberately untyped sections (schema-design.md §1).
        "skills": [UNTYPED_SKILL, "Go"],
        "teaching": [{"name": TEACHING_ENTRY, "desc": "Guest lecture"}],
        "contact": {"website": CONTACT_WEBSITE},
    }


def two_roles_same_company() -> list[dict[str, Any]]:
    """Two positions at one employer, as two FLAT entries.

    This is the closest real data comes to a promotion. There is no ``roles``
    nesting and no ``group_id``: that shape does not exist in this schema, and
    a fixture inventing one would test a contract nobody implements.
    """
    return [
        {
            "title": TITLE_RECENT,
            "company": COMPANY,
            "start": "2021",
            "end": "2025",
            "location": LOCATION,
            "bullets": [{"text": BULLET_RECENT, "priority": 1.0}],
        },
        {
            "title": TITLE_PRIOR,
            "company": COMPANY,
            "start": "2019",
            "end": "2021",
            "location": LOCATION,
            "bullets": [{"text": BULLET_PRIOR, "priority": 1.0}],
        },
    ]


def make_template() -> dict[str, Any]:
    """Single-column template listing every renderable section key."""
    return {
        "page": {"compact": True, "body_pt": 10, "meta_pt": 9},
        "sections": [
            {"key": "summary", "title": "Summary"},
            {"key": "skills", "title": "Skills"},
            {"key": "technologies", "title": "Technologies"},
            {"key": "experience", "title": "Experience"},
            {"key": "education", "title": "Education"},
            {"key": "presentations", "title": "Presentations"},
            {"key": "projects", "title": "Projects"},
            {"key": "languages", "title": "Languages"},
            {"key": "coursework", "title": "Coursework"},
            {"key": "certifications", "title": "Certifications"},
            {"key": "interests", "title": "Interests"},
            {"key": "teaching", "title": "Teaching"},
        ],
    }


def make_job_config() -> dict[str, Any]:
    """A job spec whose keywords the fixture genuinely matches.

    The keywords appear in the fixture's *bullets* and untyped ``skills`` list
    on purpose. ``KeywordMatcher.collect_matches_from_candidate`` reads
    ``summary``, ``skills`` and experience bullets -- it does not read
    ``skills_groups`` -- so seeding the keywords only inside the groups would
    match nothing, the skills filter would drop every group, and the pipeline
    assertions would pass vacuously against an empty document.
    """
    return {
        "keywords": {
            "required": [SKILL_GROUP_ITEM],
            "preferred": [TECHNOLOGY],
            "nice": [UNTYPED_SKILL, "Go"],
            "tech_skills": [SKILL_GROUP_ITEM, TECHNOLOGY],
        }
    }


def extract_paragraphs(path: str) -> list[str]:
    """Read the non-blank prose back out of a rendered .docx.

    The round-trip half of the test: what a reader of the finished document
    would actually see, as opposed to what the typed domain believed it held.
    """
    from docx import Document

    return [p.text for p in Document(path).paragraphs if p.text.strip()]


def render_text(
    resume: Resume, template: dict[str, Any], out_dir: str, tag: str = "resume"
) -> list[str]:
    """Render through ``write_resume_docx`` -- the path the CLI takes."""
    path = str(Path(out_dir) / f"{tag}.docx")
    write_resume_docx(resume=resume, template=template, out_path=path)
    return extract_paragraphs(path)


class E2EPipelineTestBase(unittest.TestCase):
    """Shared temp-dir lifecycle and prose assertion helper."""

    def setUp(self) -> None:  # NOSONAR - required unittest lifecycle method name
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out_dir = self._tmp.name

    def assertProseIn(self, needle: str, paragraphs: list[str]) -> None:
        """Assert ``needle`` appears in some rendered paragraph.

        Substring rather than equality because renderers legitimately decorate
        a value -- an experience header composes title, company and span into
        one line, and the bullet path strips a terminal period. Equality would
        fail on formatting that is not the thing under test; a bare
        ``assertTrue(any(...))`` would report only "False is not true" and
        leave the reader to guess which section vanished.
        """
        if not any(needle in text for text in paragraphs):
            self.fail(
                f"{needle!r} did not survive the pipeline into the rendered DOCX.\n"
                f"Rendered paragraphs were: {paragraphs}"
            )

    def assertProseNotIn(self, needle: str, paragraphs: list[str]) -> None:
        """Assert no rendered paragraph contains ``needle``."""
        matches = [text for text in paragraphs if needle in text]
        self.assertEqual([], matches, f"{needle!r} unexpectedly rendered")

    def run_pipeline(
        self,
        candidate: dict[str, Any],
        job_cfg: dict[str, Any] | None = None,
        min_priority: float | None = 0.5,
    ) -> tuple[Resume, dict[str, Any]]:
        """Load, align, and filter -- the whole pre-render half of the path.

        Returns the filtered ``Resume`` and the alignment report, so callers
        can assert against either.
        """
        resume = Resume.from_dict(candidate)
        spec, synonyms = build_keyword_spec(job_cfg or make_job_config())
        alignment = align_candidate_to_job(resume.to_dict(), spec, synonyms)

        alignment_path = Path(self.out_dir) / "alignment.json"
        alignment_path.write_text(json.dumps(alignment), encoding="utf-8")

        filtered = (
            FilterPipeline(resume)
            .with_skill_filter(str(alignment_path))
            .with_experience_filter(str(alignment_path))
            .with_priority_filter(min_priority)
            .execute()
        )
        return filtered, alignment
