"""Round-trip contract tests for resume/schema.py: tolerance of null, wrong-typed and malformed sections.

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

import logging
import unittest
from collections import OrderedDict
from types import MappingProxyType

from resume.schema import Resume
from resume.schema_items import ExperienceEntry, SkillGroup
from tests.resume_tests.model.schema_roundtrip_helpers import WARN_LOGGER, RoundTripMixin

# ---------------------------------------------------------------------------
# Sad path: advisory tolerance. Nothing below may assert an exception.
# ---------------------------------------------------------------------------


class TestRejectsNullSections(RoundTripMixin, unittest.TestCase):
    """A section set to ``null`` degrades to an empty list, silently."""

    def test_rejects_null_experience_section(self):
        resume = self.assert_tolerates({"experience": None})
        self.assertEqual(resume.experience, [])
        self.assertEqual(resume.to_dict(), {"experience": []})

    def test_rejects_null_summary_section(self):
        resume = self.assert_tolerates({"summary": None})
        self.assertEqual(resume.summary, [])

    def test_rejects_null_education_section(self):
        resume = self.assert_tolerates({"education": None})
        self.assertEqual(resume.education, [])

    def test_rejects_null_section_without_emitting_a_warning(self):
        """``None`` is an expected empty marker, so it is tolerated quietly."""
        logger = logging.getLogger(WARN_LOGGER)
        with self.assertNoLogs(logger, level="WARNING"):
            Resume.from_dict({"experience": None, "summary": None})

    def test_rejects_null_contact_without_warning(self):
        logger = logging.getLogger(WARN_LOGGER)
        with self.assertNoLogs(logger, level="WARNING"):
            resume = Resume.from_dict({"contact": None})
        self.assertIsNone(resume.contact)


class TestRejectsWrongSectionTypes(RoundTripMixin, unittest.TestCase):
    """A section of the wrong type is ignored, with a warning."""

    def assert_warns_and_empties(self, data: dict, attr: str) -> None:
        with self.assertLogs(WARN_LOGGER, level="WARNING") as ctx:
            resume = Resume.from_dict(data)
        self.assertEqual(getattr(resume, attr), [])
        self.assertIn("expected list", "".join(ctx.output))

    def test_rejects_string_experience_section(self):
        self.assert_warns_and_empties({"experience": "not-a-list"}, "experience")

    def test_rejects_integer_summary_section(self):
        self.assert_warns_and_empties({"summary": 12345}, "summary")

    def test_rejects_dict_skills_groups_section(self):
        self.assert_warns_and_empties({"skills_groups": {}}, "skills_groups")

    def test_invalid_section_type_names_the_section_in_the_warning(self):
        with self.assertLogs(WARN_LOGGER, level="WARNING") as ctx:
            Resume.from_dict({"experience": "nope"})
        self.assertIn("Resume.experience", "".join(ctx.output))
        self.assertIn("str", "".join(ctx.output))

    def test_rejects_wrong_type_section_but_keeps_sibling_sections(self):
        data = {"name": "Kept", "experience": "bad", "skills": ["Python"]}
        with self.assertLogs(WARN_LOGGER, level="WARNING"):
            resume = Resume.from_dict(data)
        self.assertEqual(resume.name, "Kept")
        self.assertEqual(resume.skills, ["Python"])


class TestRejectsBadListItems(RoundTripMixin, unittest.TestCase):
    """Wrong-typed and ``None`` items inside an otherwise valid list."""

    def test_rejects_none_items_in_skills_groups(self):
        resume = self.assert_tolerates({"skills_groups": [None]})
        self.assertEqual(len(resume.skills_groups), 1)
        self.assertIsInstance(resume.skills_groups[0], SkillGroup)
        self.assertEqual(resume.skills_groups[0].title, "")

    def test_rejects_none_items_silently(self):
        logger = logging.getLogger(WARN_LOGGER)
        with self.assertNoLogs(logger, level="WARNING"):
            Resume.from_dict({"skills_groups": [None]})

    def test_rejects_wrong_typed_items_with_a_warning_each(self):
        with self.assertLogs(WARN_LOGGER, level="WARNING") as ctx:
            resume = Resume.from_dict({"skills_groups": [123, True]})
        self.assertEqual(len(resume.skills_groups), 2)
        self.assertEqual(len(ctx.output), 2)
        self.assertIn("expected dict", ctx.output[0])

    def test_rejects_wrong_typed_items_by_falling_back_to_defaults(self):
        with self.assertLogs(WARN_LOGGER, level="WARNING"):
            resume = Resume.from_dict({"experience": [42]})
        self.assertIsInstance(resume.experience[0], ExperienceEntry)
        self.assertEqual(resume.experience[0].title, "")
        self.assertEqual(resume.experience[0].to_dict(), {})

    def test_rejects_mixed_valid_and_invalid_items_keeping_the_valid_one(self):
        with self.assertLogs(WARN_LOGGER, level="WARNING"):
            resume = Resume.from_dict({"experience": [{"title": "Good"}, 99]})
        self.assertEqual(resume.experience[0].title, "Good")
        self.assertEqual(resume.experience[1].title, "")

    def test_invalid_bare_string_item_upgrades_to_primary_field(self):
        """A bare string is read as the item's primary field, not discarded."""
        resume = Resume.from_dict({"interests": ["Cycling"]})
        self.assertEqual(resume.interests[0].text, "Cycling")


class TestRejectsDeeplyNestedWrongShapes(RoundTripMixin, unittest.TestCase):
    """Wrong shape below the top level."""

    def test_rejects_dict_valued_bullets(self):
        with self.assertLogs(WARN_LOGGER, level="WARNING") as ctx:
            resume = Resume.from_dict({"experience": [{"bullets": {"x": 1}}]})
        self.assertEqual(resume.experience[0].bullets, [])
        self.assertIn("ExperienceEntry.bullets", "".join(ctx.output))

    def test_rejects_integer_valued_bullets(self):
        with self.assertLogs(WARN_LOGGER, level="WARNING"):
            resume = Resume.from_dict({"experience": [{"bullets": 5}]})
        self.assertEqual(resume.experience[0].bullets, [])

    def test_rejects_wrong_shaped_bullets_but_keeps_the_entry(self):
        with self.assertLogs(WARN_LOGGER, level="WARNING"):
            resume = Resume.from_dict(
                {"experience": [{"title": "Dev", "company": "Co", "bullets": 5}]}
            )
        self.assertEqual(resume.experience[0].title, "Dev")
        self.assertEqual(resume.experience[0].company, "Co")

    def test_rejects_string_valued_skills_group_items(self):
        with self.assertLogs(WARN_LOGGER, level="WARNING"):
            resume = Resume.from_dict({"skills_groups": [{"title": "G", "items": "x"}]})
        self.assertEqual(resume.skills_groups[0].items, [])
        self.assertEqual(resume.skills_groups[0].title, "G")


class TestRejectsNonDictInput(unittest.TestCase):
    """A non-dict *argument* raises; an empty or wholly unknown dict does not.

    This is the one place the schema's advisory-validation policy does not
    apply. A wrong-typed argument is a programming error at an API boundary,
    not candidate data: there is no document to salvage and no section to
    default to. Malformed *values* inside a real dict stay advisory --
    :class:`TestAdvisoryValueValidationStillWarns` is the guard for that.
    """

    def test_rejects_string_document(self):
        with self.assertRaises(TypeError) as ctx:
            Resume.from_dict("not a resume")
        self.assertIn("str", str(ctx.exception))
        self.assertIn("dict", str(ctx.exception))

    def test_rejects_none_document(self):
        with self.assertRaises(TypeError) as ctx:
            Resume.from_dict(None)
        self.assertIn("NoneType", str(ctx.exception))

    def test_rejects_int_document(self):
        with self.assertRaises(TypeError) as ctx:
            Resume.from_dict(42)
        self.assertIn("int", str(ctx.exception))

    def test_rejects_list_document(self):
        with self.assertRaises(TypeError) as ctx:
            Resume.from_dict([{"name": "N"}])
        self.assertIn("list", str(ctx.exception))

    def test_rejects_empty_list_document(self):
        with self.assertRaises(TypeError) as ctx:
            Resume.from_dict([])
        self.assertIn("list", str(ctx.exception))

    def test_rejects_non_dict_mapping_document(self):
        """A genuine ``Mapping`` that is not a ``dict`` is still rejected.

        The contract is ``dict``, not :class:`collections.abc.Mapping`, and the
        message says so. Broadening only this guard would not work: the generic
        ``from_dict`` it delegates to gates on ``isinstance(data, dict)`` as
        well and sends anything else to ``_from_scalar``, so a ``mappingproxy``
        admitted here would silently default every section -- the blank
        document the guard exists to prevent.
        """
        with self.assertRaises(TypeError) as ctx:
            Resume.from_dict(MappingProxyType({"name": "Ada Example"}))
        msg = str(ctx.exception)
        self.assertIn("mappingproxy", msg)
        self.assertIn("dict", msg)

    def test_dict_subclass_document_is_accepted(self):
        """A ``dict`` subclass satisfies the guard and round-trips normally.

        Pins the accepting half of the same boundary, so the reworded message
        cannot be read as narrowing the contract to exactly ``dict``.
        """
        resume = Resume.from_dict(OrderedDict(name="Ada Example"))
        self.assertEqual(resume.name, "Ada Example")
        self.assertEqual(resume.to_dict(), {"name": "Ada Example"})

    def test_invalid_empty_document_round_trips_as_empty(self):
        resume = Resume.from_dict({})
        self.assertEqual(resume.to_dict(), {})

    def test_invalid_document_of_only_unknown_keys_round_trips(self):
        data = {"alpha": 1, "beta": {"gamma": [2]}}
        resume = Resume.from_dict(data)
        self.assertEqual(resume.to_dict(), data)
        self.assertEqual(resume.extra, data)


if __name__ == "__main__":
    unittest.main()
