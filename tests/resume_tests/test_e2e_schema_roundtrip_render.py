"""End-to-end pipeline test for the consolidated resume schema: DOCX render round trip.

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

import unittest

from tests.resume_tests.e2e_schema_roundtrip_helpers import (
    BULLET_PRIOR,
    BULLET_RECENT,
    CERTIFICATION,
    CERTIFICATION_YEAR,
    COMPANY,
    CONTACT_WEBSITE,
    COURSE,
    COURSE_DESC,
    DEGREE,
    EMAIL,
    HEADLINE,
    INSTITUTION,
    INTEREST,
    LANGUAGE,
    LANGUAGE_LEVEL,
    LOCATION,
    NAME,
    PHONE,
    PRESENTATION,
    PRESENTATION_EVENT,
    SKILL_GROUP_ITEM,
    SUMMARY_TEXT,
    TEACHING_ENTRY,
    TECHNOLOGY,
    TITLE_PRIOR,
    TITLE_RECENT,
    E2EPipelineTestBase,
    make_full_candidate,
    make_template,
    render_text,
)


class RenderRoundTripTests(E2EPipelineTestBase):
    """Step 6: every section that went in comes back out as prose.

    The load-bearing assertions. A section that types cleanly but renders to
    nothing fails here and nowhere else.
    """

    def setUp(self) -> None:  # NOSONAR - required unittest lifecycle method name
        super().setUp()
        filtered, _ = self.run_pipeline(make_full_candidate())
        self.resume_under_test = filtered
        self.paragraphs = render_text(filtered, make_template(), self.out_dir)

    def test_identity_header_round_trips(self) -> None:
        self.assertProseIn(NAME, self.paragraphs)
        self.assertProseIn(HEADLINE, self.paragraphs)
        self.assertProseIn(EMAIL, self.paragraphs)
        self.assertProseIn(PHONE, self.paragraphs)
        self.assertProseIn(LOCATION, self.paragraphs)

    def test_nested_contact_website_reaches_the_header(self) -> None:
        """The website lives only under ``contact`` and still renders.

        Nothing promotes it: ``Resume.website`` stays ``""`` because
        ``_promote_contact`` fills the identity scalars (name/email/phone/
        location) and not the link fields. The header gets it because
        ``_collect_link_extra_items`` resolves each link field through
        ``get_contact_field``, which falls back to the nested dict.

        That fallback is the whole mechanism, and it is a single lookup away
        from silently returning nothing. Contact handling has already produced
        two bugs in this migration -- a missing ``name`` fallback and a
        non-dict ``contact`` crashing the render -- so the untested path is
        pinned here rather than assumed.
        """
        self.assertEqual("", self.resume_under_test.website)
        self.assertEqual({"website": CONTACT_WEBSITE}, self.resume_under_test.contact)
        self.assertProseIn(CONTACT_WEBSITE, self.paragraphs)

    def test_contact_website_shares_the_contact_line(self) -> None:
        """It is a link extra on the contact line, not a stray paragraph.

        Pins placement as well as presence: a regression that rendered the
        website into its own orphan paragraph would still satisfy a bare
        ``assertProseIn`` while visibly breaking the header.
        """
        lines = [p for p in self.paragraphs if CONTACT_WEBSITE in p]
        self.assertEqual(1, len(lines))
        self.assertIn(EMAIL, lines[0])

    def test_every_section_body_round_trips(self) -> None:
        """The prose of each section, not merely its heading.

        Each string is a value from the fixture. A renderer that emits the
        heading and drops the body fails here -- which is exactly the shape of
        every bug this stage exists to catch.
        """
        expected = {
            "summary": SUMMARY_TEXT.rstrip("."),
            "skills_groups": SKILL_GROUP_ITEM,
            "technologies": TECHNOLOGY,
            "experience_recent_title": TITLE_RECENT,
            "experience_prior_title": TITLE_PRIOR,
            "experience_company": COMPANY,
            "experience_recent_bullet": BULLET_RECENT.rstrip("."),
            "experience_prior_bullet": BULLET_PRIOR.rstrip("."),
            "education_degree": DEGREE,
            "education_institution": INSTITUTION,
            "presentations": PRESENTATION,
            "presentations_event": PRESENTATION_EVENT,
            "languages": LANGUAGE,
            "languages_level": LANGUAGE_LEVEL,
            "coursework": COURSE,
            "coursework_desc": COURSE_DESC,
            "certifications": CERTIFICATION,
            "certifications_year": CERTIFICATION_YEAR,
            "interests": INTEREST,
            "teaching": TEACHING_ENTRY,
        }
        for section, prose in expected.items():
            with self.subTest(section=section):
                self.assertProseIn(prose, self.paragraphs)

    def test_both_roles_at_one_company_render_separately(self) -> None:
        """Two flat entries produce two distinct headers, not one merged line."""
        recent = [p for p in self.paragraphs if TITLE_RECENT in p]
        prior = [p for p in self.paragraphs if TITLE_PRIOR in p]
        self.assertEqual(1, len(recent))
        self.assertEqual(1, len(prior))
        self.assertNotEqual(recent[0], prior[0])

    def test_date_spans_round_trip(self) -> None:
        joined = "\n".join(self.paragraphs)
        for year in ("2021", "2025", "2019"):
            with self.subTest(year=year):
                self.assertIn(year, joined)

    def test_section_headings_render(self) -> None:
        for heading in ("Summary", "Skills", "Experience", "Education", "Certifications"):
            with self.subTest(heading=heading):
                self.assertProseIn(heading, self.paragraphs)


if __name__ == "__main__":
    unittest.main()
