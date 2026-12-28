"""Round-trip contract tests for resume/schema.py: tolerance of bad values, contacts, spellings and hostile strings.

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

from resume.schema import Resume
from tests.resume_tests.model.schema_roundtrip_helpers import WARN_LOGGER, RoundTripMixin


class TestAdvisoryValueValidationStillWarns(unittest.TestCase):
    """The advisory policy for malformed *values* survives the argument guard.

    ``Resume.from_dict`` now raises on a wrong-typed argument, which narrows
    the schema's "validation is advisory" policy in exactly one place. This
    class is the guard that it was narrowed and not abandoned: every case here
    is malformed candidate data inside a genuine dict, and every one must still
    warn via ``logging``, still return a usable ``Resume``, and never raise.

    A resume that renders with a warning beats one that will not render at all
    -- that was the original human gate decision, and it still holds for
    values. Only the argument type is exempt.
    """

    def _assert_warns_without_raising(self, data: dict) -> Resume:
        """Build from malformed data, asserting it warns and does not raise."""
        with self.assertLogs(WARN_LOGGER, level="WARNING"):
            return Resume.from_dict(data)

    def test_wrong_typed_section_warns_and_defaults(self):
        resume = self._assert_warns_without_raising({"experience": "not a list"})
        self.assertEqual(resume.experience, [])

    def test_null_section_does_not_raise(self):
        # A null typed section is normalized to [] without a warning; the
        # point here is only that it does not raise.
        resume = Resume.from_dict({"experience": None})
        self.assertEqual(resume.experience, [])

    def test_malformed_item_warns_and_defaults(self):
        resume = self._assert_warns_without_raising({"experience": [42]})
        self.assertEqual(resume.experience[0].title, "")

    def test_wrong_typed_nested_field_warns_and_defaults(self):
        resume = self._assert_warns_without_raising(
            {"experience": [{"title": "Dev", "bullets": 7}]}
        )
        self.assertEqual(resume.experience[0].bullets, [])
        self.assertEqual(resume.experience[0].title, "Dev")

    def test_wrong_typed_contact_warns_and_is_preserved(self):
        resume = self._assert_warns_without_raising({"contact": "not a dict"})
        self.assertEqual(resume.contact, "not a dict")

    def test_bare_string_item_is_still_accepted_by_from_scalar(self):
        """``_Item.from_dict``'s non-dict path is deliberate and unchanged.

        Only ``Resume.from_dict`` -- the top-level document entry -- rejects a
        non-dict. An item type still coerces a bare string onto its primary
        field, which is the legacy ``bullets: list[str]`` path.
        """
        resume = Resume.from_dict({"summary": ["just text"]})
        self.assertEqual(resume.summary[0].text, "just text")


class TestRejectsBadContact(unittest.TestCase):
    """``contact`` of the wrong type warns but is preserved verbatim."""

    def test_rejects_string_contact(self):
        with self.assertLogs(WARN_LOGGER, level="WARNING") as ctx:
            resume = Resume.from_dict({"contact": "not-a-dict"})
        self.assertIn("Resume.contact: expected dict", "".join(ctx.output))
        self.assertEqual(resume.to_dict(), {"contact": "not-a-dict"})

    def test_rejects_list_contact_without_promoting_anything(self):
        with self.assertLogs(WARN_LOGGER, level="WARNING"):
            resume = Resume.from_dict({"contact": [{"name": "N"}]})
        self.assertEqual(resume.name, "")
        self.assertEqual(resume.to_dict(), {"contact": [{"name": "N"}]})

    def test_rejects_contact_with_non_list_links(self):
        resume = Resume.from_dict({"contact": {"links": "https://one"}})
        self.assertEqual(resume.links, [])
        self.assertEqual(resume.to_dict(), {"contact": {"links": "https://one"}})


class TestRejectsAmbiguousSpellings(RoundTripMixin, unittest.TestCase):
    """A key present under two observed spellings at once."""

    def test_rejects_priority_item_carrying_both_text_and_name(self):
        """``_ALIASES`` order wins: ``text`` before ``line`` before ``name``."""
        data = {"summary": [{"text": "Canonical", "name": "Alias"}]}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.summary[0].text, "Canonical")
        self.assertEqual(resume.summary[0].extra, {"name": "Alias"})

    def test_rejects_priority_item_carrying_both_line_and_name(self):
        data = {"summary": [{"line": "FromLine", "name": "FromName"}]}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.summary[0].text, "FromLine")
        self.assertEqual(resume.summary[0].extra, {"name": "FromName"})

    def test_rejects_skill_item_carrying_name_title_and_label(self):
        data = {
            "skills_groups": [{"title": "G", "items": [{"name": "N", "title": "T", "label": "L"}]}]
        }
        resume = self.assert_round_trips(data)
        item = resume.skills_groups[0].items[0]
        self.assertEqual(item.name, "N")
        self.assertEqual(item.extra, {"title": "T", "label": "L"})

    def test_invalid_duplicate_spellings_still_round_trip_exactly(self):
        """The losing spellings are kept in ``extra``, so nothing is lost."""
        data = {"interests": [{"line": "A", "name": "B", "text": "C"}]}
        self.assert_round_trips(data)


class TestRejectsNestedNullAndEmpty(RoundTripMixin, unittest.TestCase):
    """``null`` and empty containers below the top level."""

    def test_rejects_null_skills_group_items(self):
        resume = self.assert_tolerates({"skills_groups": [{"title": "G", "items": None}]})
        self.assertEqual(resume.skills_groups[0].items, [])
        self.assertEqual(resume.skills_groups[0].title, "G")

    def test_rejects_null_bullets(self):
        resume = self.assert_tolerates({"experience": [{"bullets": None}]})
        self.assertEqual(resume.experience[0].bullets, [])

    def test_rejects_null_nested_containers_without_warning(self):
        logger = logging.getLogger(WARN_LOGGER)
        with self.assertNoLogs(logger, level="WARNING"):
            Resume.from_dict({"experience": [{"bullets": None}]})

    def test_invalid_empty_item_dict_round_trips_as_empty(self):
        self.assert_round_trips({"experience": [{}]})

    def test_invalid_deeply_nested_empty_dicts_round_trip(self):
        self.assert_round_trips({"skills_groups": [{"items": [{}]}]})

    def test_invalid_empty_list_sections_round_trip(self):
        self.assert_round_trips({"experience": [], "summary": []})

    def test_rejects_none_item_mixed_with_a_valid_item(self):
        resume = self.assert_tolerates(
            {"skills_groups": [{"title": "G", "items": [None, {"name": "OK"}]}]}
        )
        items = resume.skills_groups[0].items
        self.assertEqual(items[0].name, "")
        self.assertEqual(items[1].name, "OK")


class TestRejectsBareStringItems(unittest.TestCase):
    """A bare string in a typed list maps onto that type's primary field."""

    def test_rejects_bare_string_presentation(self):
        resume = Resume.from_dict({"presentations": ["bare title"]})
        self.assertEqual(resume.presentations[0].title, "bare title")
        self.assertEqual(resume.to_dict(), {"presentations": [{"title": "bare title"}]})

    def test_rejects_bare_string_language(self):
        resume = Resume.from_dict({"languages": ["French"]})
        self.assertEqual(resume.languages[0].name, "French")

    def test_rejects_bare_string_education_entry(self):
        """``Education``'s primary field is ``degree``, its first declared field."""
        resume = Resume.from_dict({"education": ["MIT"]})
        self.assertEqual(resume.education[0].degree, "MIT")

    def test_rejects_bare_string_skills_group(self):
        resume = Resume.from_dict({"skills_groups": ["Languages"]})
        self.assertEqual(resume.skills_groups[0].title, "Languages")

    def test_invalid_bare_string_emits_only_the_primary_field(self):
        resume = Resume.from_dict({"languages": ["French"]})
        self.assertEqual(resume.to_dict(), {"languages": [{"name": "French"}]})


class TestRejectsMoreWrongSectionTypes(unittest.TestCase):
    """Section types beyond str/int/dict."""

    def test_rejects_boolean_experience_section(self):
        with self.assertLogs(WARN_LOGGER, level="WARNING") as ctx:
            resume = Resume.from_dict({"experience": True})
        self.assertEqual(resume.experience, [])
        self.assertIn("bool", "".join(ctx.output))

    def test_rejects_float_summary_section(self):
        with self.assertLogs(WARN_LOGGER, level="WARNING"):
            resume = Resume.from_dict({"summary": 1.5})
        self.assertEqual(resume.summary, [])

    def test_rejects_nested_list_as_a_bullet_item(self):
        with self.assertLogs(WARN_LOGGER, level="WARNING") as ctx:
            resume = Resume.from_dict({"experience": [{"bullets": [["a"]]}]})
        self.assertEqual(resume.experience[0].bullets[0].text, "")
        self.assertIn("expected dict", "".join(ctx.output))

    def test_invalid_bullet_of_only_unknown_keys_round_trips(self):
        data = {"experience": [{"bullets": [{"nested": {"a": 1}}]}]}
        resume = Resume.from_dict(data)
        self.assertEqual(resume.to_dict(), data)


class TestRejectsHostileStrings(RoundTripMixin, unittest.TestCase):
    """Unicode, RTL, emoji, control characters, and very long values."""

    def test_rejects_unicode_and_emoji_in_identity_fields(self):
        data = {"name": "Zoë 中文 \U0001f680", "headline": "Engineer ✨"}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.name, "Zoë 中文 \U0001f680")

    def test_rejects_rtl_text_in_company_field(self):
        data = {"experience": [{"company": "مرحبا", "title": "שלום"}]}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.experience[0].company, "مرحبا")

    def test_rejects_null_bytes_and_control_characters(self):
        data = {"name": "a\x00b\x01c\x1fd"}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.name, "a\x00b\x01c\x1fd")

    def test_rejects_control_characters_in_bullet_text(self):
        data = {"experience": [{"bullets": [{"text": "line\x00one\ttab\nnewline"}]}]}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.experience[0].bullets[0].text, "line\x00one\ttab\nnewline")

    def test_rejects_very_long_bullet_string(self):
        long_text = "x" * 10000
        data = {"experience": [{"bullets": [{"text": long_text}]}]}
        resume = self.assert_round_trips(data)
        self.assertEqual(len(resume.experience[0].bullets[0].text), 10000)

    def test_rejects_unicode_in_unknown_keys(self):
        data = {"中文键": "\U0001f680", "name": "N"}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.extra["中文键"], "\U0001f680")


class TestRejectsWrongScalarTypes(RoundTripMixin, unittest.TestCase):
    """Numbers and booleans where strings are declared."""

    def test_rejects_integer_name_without_coercing_it(self):
        resume = self.assert_round_trips({"name": 42})
        self.assertIsInstance(resume.name, int)
        self.assertEqual(resume.name, 42)

    def test_rejects_boolean_headline_without_warning(self):
        """Scalar type mismatches are stored as-is; only shapes are checked."""
        logger = logging.getLogger(WARN_LOGGER)
        with self.assertNoLogs(logger, level="WARNING"):
            resume = Resume.from_dict({"headline": True})
        self.assertIs(resume.headline, True)

    def test_rejects_string_priority_on_experience(self):
        data = {"experience": [{"title": "T", "priority": "high"}]}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.experience[0].priority, "high")

    def test_rejects_numeric_bullet_text(self):
        data = {"experience": [{"bullets": [{"text": 7}]}]}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.experience[0].bullets[0].text, 7)

    def test_invalid_scalar_types_survive_round_trip_unchanged(self):
        data = {"name": 1, "phone": 5551234, "location": False, "email": None}
        self.assert_round_trips(data)


if __name__ == "__main__":
    unittest.main()
