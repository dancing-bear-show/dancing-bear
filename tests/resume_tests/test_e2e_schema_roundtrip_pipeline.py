"""End-to-end pipeline test for the consolidated resume schema: schema load, alignment and filter stages.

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

from resume.schema import Resume
from resume.schema_items import (
    CertificationItem,
    CourseworkItem,
    Education,
    ExperienceEntry,
    NamedLevelItem,
    Presentation,
    PriorityItem,
    SkillGroup,
    SkillGroupItem,
)
from tests.resume_tests.e2e_schema_roundtrip_helpers import (
    BULLET_RECENT,
    COMPANY,
    CONTACT_WEBSITE,
    EMAIL,
    HEADLINE,
    INTEREST,
    LOCATION,
    NAME,
    PHONE,
    SKILL_GROUP_ITEM,
    SKILL_GROUP_TITLE,
    TEACHING_ENTRY,
    TITLE_PRIOR,
    TITLE_RECENT,
    UNTYPED_SKILL,
    E2EPipelineTestBase,
    make_full_candidate,
)


class SchemaLoadTests(E2EPipelineTestBase):
    """Step 2: every section survives ``from_dict`` with the right type."""

    def setUp(self) -> None:  # NOSONAR - required unittest lifecycle method name
        super().setUp()
        self.resume = Resume.from_dict(make_full_candidate())

    def test_scalar_identity_fields_load(self) -> None:
        self.assertEqual(NAME, self.resume.name)
        self.assertEqual(HEADLINE, self.resume.headline)
        self.assertEqual(EMAIL, self.resume.email)
        self.assertEqual(PHONE, self.resume.phone)
        self.assertEqual(LOCATION, self.resume.location)

    def test_typed_list_sections_load_with_element_types(self) -> None:
        """Each typed section is a list of its declared element type."""
        expected: dict[str, type] = {
            "summary": PriorityItem,
            "interests": PriorityItem,
            "skills_groups": SkillGroup,
            "experience": ExperienceEntry,
            "presentations": Presentation,
            "technologies": SkillGroupItem,
            "languages": NamedLevelItem,
            "coursework": CourseworkItem,
            "certifications": CertificationItem,
            "education": Education,
        }
        for section, item_type in expected.items():
            with self.subTest(section=section):
                value = getattr(self.resume, section)
                self.assertIsInstance(value, list)
                self.assertGreater(len(value), 0, f"{section} loaded empty")
                for item in value:
                    self.assertIsInstance(item, item_type)

    def test_nested_items_load_as_typed_items(self) -> None:
        """Nesting is converted too, not left as raw dicts."""
        group = self.resume.skills_groups[0]
        self.assertEqual(SKILL_GROUP_TITLE, group.title)
        self.assertIsInstance(group.items[0], SkillGroupItem)
        self.assertEqual(SKILL_GROUP_ITEM, group.items[0].name)

        bullet = self.resume.experience[0].bullets[0]
        self.assertIsInstance(bullet, PriorityItem)
        self.assertEqual(BULLET_RECENT, bullet.text)

    def test_untyped_sections_pass_through_unconverted(self) -> None:
        """``skills``/``teaching``/``contact`` stay raw by design."""
        self.assertEqual([UNTYPED_SKILL, "Go"], self.resume.skills)
        self.assertEqual([{"name": TEACHING_ENTRY, "desc": "Guest lecture"}], self.resume.teaching)
        self.assertEqual({"website": CONTACT_WEBSITE}, self.resume.contact)

    def test_two_roles_at_one_company_stay_two_flat_entries(self) -> None:
        """No promotion, no nesting: two positions are two entries."""
        self.assertEqual(2, len(self.resume.experience))
        self.assertEqual([TITLE_RECENT, TITLE_PRIOR], [e.title for e in self.resume.experience])
        self.assertEqual([COMPANY, COMPANY], [e.company for e in self.resume.experience])
        for entry in self.resume.experience:
            self.assertFalse(hasattr(entry, "roles"), "flat entries must not gain a roles field")

    def test_roundtrips_key_for_key(self) -> None:
        """``from_dict`` then ``to_dict`` is the identity for canonical input."""
        candidate = make_full_candidate()
        self.assertEqual(candidate, Resume.from_dict(candidate).to_dict())


class AlignmentTests(E2EPipelineTestBase):
    """Step 3: the alignment report is structurally valid."""

    def test_alignment_report_has_expected_structure(self) -> None:
        _, alignment = self.run_pipeline(make_full_candidate())
        self.assertEqual(
            {"matched_keywords", "missing_required", "missing_by_category", "experience_scores"},
            set(alignment),
        )
        self.assertIsInstance(alignment["matched_keywords"], list)
        self.assertIsInstance(alignment["missing_required"], list)
        self.assertIsInstance(alignment["missing_by_category"], dict)
        self.assertIsInstance(alignment["experience_scores"], list)

    def test_matched_keywords_carry_full_metadata(self) -> None:
        _, alignment = self.run_pipeline(make_full_candidate())
        self.assertGreater(len(alignment["matched_keywords"]), 0)
        for match in alignment["matched_keywords"]:
            self.assertEqual({"skill", "count", "weight", "tier", "category"}, set(match))

    def test_alignment_matches_the_fixtures_keywords(self) -> None:
        """The spec's keywords are genuinely found, not vacuously empty."""
        _, alignment = self.run_pipeline(make_full_candidate())
        matched = {m["skill"] for m in alignment["matched_keywords"]}
        self.assertIn(SKILL_GROUP_ITEM, matched)
        self.assertIn(UNTYPED_SKILL, matched)

    def test_experience_scores_cover_every_entry(self) -> None:
        _, alignment = self.run_pipeline(make_full_candidate())
        indices = sorted(index for index, _score in alignment["experience_scores"])
        self.assertEqual([0, 1], indices)


class FilterPipelineTests(E2EPipelineTestBase):
    """Step 4: no section is silently dropped by the filters."""

    def test_no_typed_section_is_dropped_by_the_pipeline(self) -> None:
        filtered, _ = self.run_pipeline(make_full_candidate())
        sections = [
            "summary",
            "skills_groups",
            "experience",
            "education",
            "interests",
            "presentations",
            "languages",
            "coursework",
            "certifications",
            "technologies",
        ]
        for section in sections:
            with self.subTest(section=section):
                self.assertGreater(
                    len(getattr(filtered, section)),
                    0,
                    f"{section} was silently emptied by the filter pipeline",
                )

    def test_untyped_sections_survive_the_pipeline(self) -> None:
        filtered, _ = self.run_pipeline(make_full_candidate())
        self.assertEqual([{"name": TEACHING_ENTRY, "desc": "Guest lecture"}], filtered.teaching)
        self.assertGreater(len(filtered.skills), 0)

    def test_pipeline_preserves_both_roles_at_the_same_company(self) -> None:
        filtered, _ = self.run_pipeline(make_full_candidate())
        self.assertEqual(2, len(filtered.experience))
        self.assertEqual([COMPANY, COMPANY], [e.company for e in filtered.experience])

    def test_pipeline_returns_a_typed_resume(self) -> None:
        filtered, _ = self.run_pipeline(make_full_candidate())
        self.assertIsInstance(filtered, Resume)
        self.assertIsInstance(filtered.experience[0], ExperienceEntry)

    def test_priority_filter_drops_below_threshold_items(self) -> None:
        """The threshold is load-bearing, not a no-op on this fixture."""
        candidate = make_full_candidate()
        candidate["interests"] = [
            {"text": INTEREST, "priority": 1.0},
            {"text": "Low priority pastime", "priority": 0.1},
        ]
        filtered, _ = self.run_pipeline(candidate, min_priority=0.5)
        kept = [item.text for item in filtered.interests]
        self.assertIn(INTEREST, kept)
        self.assertNotIn("Low priority pastime", kept)


if __name__ == "__main__":
    unittest.main()
