"""Round-trip contract tests for resume/schema.py: per-section round trip, unknown keys, key order, value fidelity.

The contract under test is stated in the schema module docstring:
``Resume.from_dict(d).to_dict() == d`` key-for-key, modulo two documented
one-directional legacy upgrades. These tests exercise the ``extra``,
``_present``, and ``_order`` mechanisms that make that exact rather than
approximate.

Validation is advisory by design (gate decision 3): ``from_dict`` warns and
returns a usable object, it never raises. Tests named ``test_rejects_*`` /
``test_invalid_*`` therefore assert graceful tolerance and the specific
documented fallback -- not an exception.
"""

from __future__ import annotations

import unittest

from resume.schema import Resume
from resume.schema_items import ExperienceEntry, SkillGroup, SkillGroupItem
from tests.resume_tests.fixtures import (
    SAMPLE_CANDIDATE_WITH_GROUPS,
    make_candidate,
    make_experience_entry,
    make_skills_group,
)
from tests.resume_tests.model.schema_roundtrip_helpers import RoundTripMixin


class TestSectionRoundTrip(RoundTripMixin, unittest.TestCase):
    """Each section survives dict -> dataclass -> dict unchanged."""

    def test_experience_section_round_trips(self):
        data = make_candidate(experience=[make_experience_entry(bullets=[{"text": "Shipped it"}])])
        resume = self.assert_round_trips(data)
        self.assertIsInstance(resume.experience[0], ExperienceEntry)
        self.assertEqual(resume.experience[0].company, "TechCorp")

    def test_skills_groups_section_round_trips(self):
        data = make_candidate(skills_groups=[make_skills_group(items=[{"name": "Python"}])])
        resume = self.assert_round_trips(data)
        self.assertIsInstance(resume.skills_groups[0], SkillGroup)
        self.assertIsInstance(resume.skills_groups[0].items[0], SkillGroupItem)

    def test_sample_candidate_with_groups_round_trips_except_string_bullets(self):
        """The shared fixture uses legacy ``list[str]`` bullets, which upgrade.

        Everything else in it must survive untouched, so this asserts the
        upgrade is the *only* difference.
        """
        data = dict(SAMPLE_CANDIDATE_WITH_GROUPS)
        out = Resume.from_dict(data).to_dict()
        self.assertEqual(out["name"], data["name"])
        self.assertEqual(out["skills_groups"], data["skills_groups"])
        for emitted, source in zip(out["experience"], data["experience"], strict=True):
            self.assertEqual(emitted["bullets"], [{"text": b} for b in source["bullets"]])
            self.assertEqual(
                {k: v for k, v in emitted.items() if k != "bullets"},
                {k: v for k, v in source.items() if k != "bullets"},
            )

    def test_education_section_round_trips(self):
        data = make_candidate(
            education=[{"degree": "B.S.", "institution": "State", "year": "2016"}]
        )
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.education[0].institution, "State")

    def test_presentations_section_round_trips(self):
        data = {
            "presentations": [{"title": "A Talk", "event": "ConfX", "authors": "A, B", "link": "u"}]
        }
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.presentations[0].event, "ConfX")

    def test_languages_and_coursework_round_trip(self):
        data = {
            "languages": [{"name": "French", "level": "fluent"}],
            "coursework": [{"name": "Algorithms", "desc": "graduate"}],
            "certifications": [{"name": "CKA"}],
        }
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.languages[0].level, "fluent")
        self.assertEqual(resume.coursework[0].desc, "graduate")

    def test_untyped_sections_round_trip_verbatim(self):
        """skills/teaching/contact are untyped by design and pass through."""
        data = {
            "skills": ["Python", "Go"],
            "teaching": [{"anything": [1, 2]}],
            "contact": {"email": "x@example.com"},
        }
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.skills, ["Python", "Go"])
        self.assertEqual(resume.teaching, [{"anything": [1, 2]}])


class TestUnknownKeyPreservation(RoundTripMixin, unittest.TestCase):
    """Unknown keys survive at every nesting depth."""

    def test_unknown_top_level_key_survives(self):
        data = {"name": "Test", "custom_field": {"nested": [1, 2]}}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.extra["custom_field"], {"nested": [1, 2]})

    def test_unknown_experience_key_survives(self):
        data = {"experience": [{"title": "Dev", "internal_id": 77}]}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.experience[0].extra["internal_id"], 77)

    def test_unknown_bullet_key_survives(self):
        data = {"experience": [{"bullets": [{"text": "Shipped it", "tags": ["a"]}]}]}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.experience[0].bullets[0].extra["tags"], ["a"])

    def test_unknown_skills_group_item_key_survives(self):
        data = {"skills_groups": [{"title": "T", "items": [{"name": "P", "lvl": 3}]}]}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.skills_groups[0].items[0].extra["lvl"], 3)

    def test_unknown_keys_survive_at_all_depths_simultaneously(self):
        data = {
            "top_unknown": 1,
            "experience": [
                {
                    "title": "Dev",
                    "entry_unknown": 2,
                    "bullets": [{"text": "b", "bullet_unknown": 3}],
                }
            ],
            "skills_groups": [{"title": "G", "items": [{"name": "P", "item_unknown": 4}]}],
        }
        self.assert_round_trips(data)


class TestKeyOrderAndPresence(RoundTripMixin, unittest.TestCase):
    """``_order`` replay and ``_present`` semantics."""

    def test_input_key_order_is_preserved(self):
        data = {"email": "e@x.com", "name": "N", "headline": "H", "phone": "p"}
        resume = Resume.from_dict(data)
        self.assertEqual(list(resume.to_dict()), ["email", "name", "headline", "phone"])

    def test_key_order_preserved_with_unknown_keys_interleaved(self):
        data = {"zzz_unknown": 1, "name": "N", "aaa_unknown": 2, "email": "e"}
        resume = Resume.from_dict(data)
        self.assertEqual(list(resume.to_dict()), list(data))

    def test_absent_field_is_not_invented_from_default(self):
        resume = Resume.from_dict({"name": "N"})
        out = resume.to_dict()
        self.assertEqual(out, {"name": "N"})
        self.assertNotIn("email", out)
        self.assertNotIn("experience", out)

    def test_absent_priority_stays_absent_on_skills_item(self):
        """Real skills_groups items vary in carrying ``priority``."""
        data = {
            "skills_groups": [
                {"title": "G", "items": [{"name": "With", "priority": 2.0}, {"name": "Without"}]}
            ]
        }
        resume = self.assert_round_trips(data)
        items = resume.skills_groups[0].items
        self.assertEqual(items[0].priority, 2.0)
        self.assertEqual(items[1].priority, 1.0)
        self.assertNotIn("priority", items[1].to_dict())

    def test_field_set_after_construction_is_appended(self):
        resume = Resume.from_dict({"name": "N"})
        resume.headline = "Added"
        resume._present.add("headline")
        self.assertEqual(list(resume.to_dict()), ["name", "headline"])


class TestValueFidelity(RoundTripMixin, unittest.TestCase):
    """Values are stored exactly as given, never coerced."""

    def test_presentation_year_stays_an_int(self):
        data = {"presentations": [{"title": "T", "year": 2020}]}
        resume = self.assert_round_trips(data)
        self.assertIsInstance(resume.presentations[0].year, int)
        self.assertEqual(resume.presentations[0].year, 2020)

    def test_priority_float_is_not_rounded(self):
        data = {"experience": [{"title": "T", "priority": 0.25}]}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.experience[0].priority, 0.25)

    def test_empty_string_value_is_preserved_as_present(self):
        """An explicit empty string differs from an absent field."""
        resume = self.assert_round_trips({"name": ""})
        self.assertIn("name", resume.to_dict())


if __name__ == "__main__":
    unittest.main()
