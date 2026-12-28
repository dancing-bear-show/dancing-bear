"""Round-trip contract tests for resume/schema.py: alternate spellings, legacy upgrades, contact promotion.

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
from resume.schema_items import PriorityItem
from tests.resume_tests.fixtures import make_candidate, make_experience_entry
from tests.resume_tests.model.schema_roundtrip_helpers import RoundTripMixin


class TestAlternateSpellings(RoundTripMixin, unittest.TestCase):
    """``text|line|name`` and ``name|title|label`` reconcile, and replay."""

    def test_priority_item_accepts_line_spelling(self):
        data = {"summary": [{"line": "A summary line"}]}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.summary[0].text, "A summary line")

    def test_priority_item_accepts_name_spelling(self):
        data = {"interests": [{"name": "Cycling"}]}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.interests[0].text, "Cycling")

    def test_skill_group_item_accepts_title_and_label_spellings(self):
        data = {"skills_groups": [{"title": "G", "items": [{"title": "Alpha"}, {"label": "Beta"}]}]}
        resume = self.assert_round_trips(data)
        names = [i.name for i in resume.skills_groups[0].items]
        self.assertEqual(names, ["Alpha", "Beta"])

    def test_to_dict_replays_original_spelling_not_canonical(self):
        resume = Resume.from_dict({"summary": [{"line": "L"}]})
        emitted = resume.to_dict()["summary"][0]
        self.assertIn("line", emitted)
        self.assertNotIn("text", emitted)

    def test_named_desc_item_accepts_label_spelling(self):
        data = {"certifications": [{"label": "CKAD", "desc": "k8s"}]}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.certifications[0].name, "CKAD")


class TestSectionSpecificNameSpellings(RoundTripMixin, unittest.TestCase):
    """Domain name keys the DOCX renderers accept must resolve to ``.name``.

    ``docx_sections_simple.py`` reads languages by ``name|language|title``,
    coursework by ``name|course|title``, and certifications by
    ``name|title|cert``. A spelling the renderer honours but the schema does
    not would resolve to an empty ``name`` and render as nothing -- silent
    data loss for an entry the dict renderer displays correctly.
    """

    def test_language_spelling_resolves_to_name(self):
        data = {"languages": [{"language": "Spanish", "level": "native"}]}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.languages[0].name, "Spanish")

    def test_language_spelling_replays_as_language_not_name(self):
        emitted = Resume.from_dict({"languages": [{"language": "Spanish"}]}).to_dict()["languages"][
            0
        ]
        self.assertIn("language", emitted)
        self.assertNotIn("name", emitted)

    def test_course_spelling_resolves_to_name(self):
        data = {"coursework": [{"course": "Distributed Systems"}]}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.coursework[0].name, "Distributed Systems")

    def test_course_spelling_replays_as_course_not_name(self):
        emitted = Resume.from_dict({"coursework": [{"course": "Compilers"}]}).to_dict()[
            "coursework"
        ][0]
        self.assertIn("course", emitted)
        self.assertNotIn("name", emitted)

    def test_cert_spelling_resolves_to_name(self):
        data = {"certifications": [{"cert": "CKAD", "year": "2024"}]}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.certifications[0].name, "CKAD")

    def test_cert_spelling_replays_as_cert_not_name(self):
        emitted = Resume.from_dict({"certifications": [{"cert": "CKAD"}]}).to_dict()[
            "certifications"
        ][0]
        self.assertIn("cert", emitted)
        self.assertNotIn("name", emitted)

    def test_canonical_name_still_wins_over_domain_spelling(self):
        """``name`` is first in every tuple, so it takes precedence."""
        data = {"languages": [{"name": "Spanish", "language": "ignored"}]}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.languages[0].name, "Spanish")

    def test_domain_spellings_are_scoped_to_their_own_section(self):
        """The new aliases are per-class, not a widening of ``_NAME_KEYS``.

        ``course`` must not name a certification, ``cert`` must not name a
        coursework entry, and ``language`` must not name a skills-group item.
        Each unrecognised key still survives verbatim via ``extra``.
        """
        for section, item in (
            ("certifications", {"course": "Distributed Systems"}),
            ("coursework", {"cert": "CKAD"}),
        ):
            with self.subTest(section=section):
                data = {section: [item]}
                resume = self.assert_round_trips(data)
                self.assertEqual(getattr(resume, section)[0].name, "")

    def test_language_is_not_a_skills_group_item_spelling(self):
        data = {"skills_groups": [{"title": "G", "items": [{"language": "X"}]}]}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.skills_groups[0].items[0].name, "")


class TestLegacyUpgrades(unittest.TestCase):
    """The two documented one-directional upgrades."""

    def test_scalar_summary_reads_as_a_single_item_but_emits_the_scalar(self):
        """A scalar summary is uniform in the typed view and exact on output.

        The typed API always sees a list, so consumers need no special case. But
        ``to_dict`` replays the bare string rather than a one-item list, because
        emitting the list was observably wrong twice over: it rewrote the user's
        file on save, and it rerouted the DOCX renderer from its prose branch to
        its bullet branch, which strips the terminal period.
        """
        resume = Resume.from_dict({"summary": "One line of summary."})
        self.assertEqual(len(resume.summary), 1)
        self.assertIsInstance(resume.summary[0], PriorityItem)
        self.assertEqual(resume.summary[0].text, "One line of summary.")
        self.assertTrue(resume.summary_is_scalar)
        self.assertEqual(resume.to_dict(), {"summary": "One line of summary."})

    def test_single_item_list_summary_stays_a_list(self):
        """A genuine one-item list must not be collapsed into a scalar.

        The counterpart to the test above: both shapes normalize to identical
        typed items, so only the recorded origin distinguishes them. If that
        record were lost, this input would emit a scalar and change how it
        renders.
        """
        resume = Resume.from_dict({"summary": [{"text": "One line of summary."}]})
        self.assertFalse(resume.summary_is_scalar)
        self.assertEqual(resume.to_dict(), {"summary": [{"text": "One line of summary."}]})

    def test_string_bullets_become_priority_items(self):
        data = make_candidate(experience=[make_experience_entry(bullets=["Shipped X", "Fixed Y"])])
        resume = Resume.from_dict(data)
        bullets = resume.experience[0].bullets
        self.assertIsInstance(bullets[0], PriorityItem)
        self.assertEqual([b.text for b in bullets], ["Shipped X", "Fixed Y"])
        self.assertEqual(bullets[0].priority, 1.0)

    def test_upgraded_bullets_emit_text_only(self):
        """The default priority is not invented onto an upgraded bullet."""
        resume = Resume.from_dict({"experience": [{"bullets": ["only text"]}]})
        self.assertEqual(resume.to_dict(), {"experience": [{"bullets": [{"text": "only text"}]}]})


class TestContactPromotion(unittest.TestCase):
    """``contact.*`` promotes to top-level scalars without altering output."""

    def test_contact_promotes_all_four_scalars(self):
        data = {
            "contact": {
                "name": "Promoted Person",
                "email": "p@example.com",
                "phone": "555-0100",
                "location": "Testville",
            }
        }
        resume = Resume.from_dict(data)
        self.assertEqual(resume.name, "Promoted Person")
        self.assertEqual(resume.email, "p@example.com")
        self.assertEqual(resume.phone, "555-0100")
        self.assertEqual(resume.location, "Testville")

    def test_contact_name_is_promoted(self):
        """Guards the audited asymmetry where name was skipped."""
        resume = Resume.from_dict({"contact": {"name": "Only Name"}})
        self.assertEqual(resume.name, "Only Name")

    def test_promotion_does_not_overwrite_existing_top_level_value(self):
        data = {"name": "Top Level", "contact": {"name": "Nested"}}
        resume = Resume.from_dict(data)
        self.assertEqual(resume.name, "Top Level")

    def test_promoted_value_is_not_emitted_as_top_level_key(self):
        data = {"contact": {"name": "N", "email": "e@example.com"}}
        resume = Resume.from_dict(data)
        out = resume.to_dict()
        self.assertEqual(out, data)
        self.assertNotIn("name", out)
        self.assertNotIn("email", out)

    def test_contact_links_promote_when_links_unset(self):
        data = {"contact": {"links": ["https://example.com"]}}
        resume = Resume.from_dict(data)
        self.assertEqual(resume.links, ["https://example.com"])
        self.assertEqual(resume.to_dict(), data)

    def test_existing_links_are_not_overwritten_by_contact(self):
        data = {"links": ["https://kept.example"], "contact": {"links": ["https://x"]}}
        resume = Resume.from_dict(data)
        self.assertEqual(resume.links, ["https://kept.example"])


class TestContactPromotionFalsyTopLevel(RoundTripMixin, unittest.TestCase):
    """A present-but-falsy top-level key blocks promotion.

    Promotion once gated on truthiness, which cannot tell an absent key from
    one that is present and falsy. Both axes were covered in isolation --
    empty-string-vs-absent, and falsy scalars -- but never their intersection
    with a ``contact`` block, which is where the defect lived: the key was
    dropped from the output and its value silently substituted.
    """

    #: (field, falsy top-level value, truthy contact value)
    FALSY_CASES: tuple[tuple[str, object, object], ...] = (
        ("name", "", "Promoted Person"),
        ("email", "", "p@example.com"),
        ("phone", "", "555-0100"),
        ("location", "", "Testville"),
        ("links", [], ["https://example.com"]),
    )

    def test_falsy_top_level_key_survives_alongside_contact(self):
        """The input key is re-emitted rather than discarded by promotion."""
        for field_name, falsy, contact_value in self.FALSY_CASES:
            with self.subTest(field=field_name):
                data = {field_name: falsy, "contact": {field_name: contact_value}}
                resume = self.assert_round_trips(data)
                self.assertIn(field_name, resume.to_dict())

    def test_falsy_top_level_value_is_not_substituted(self):
        """The contact value must not overwrite what the input declared."""
        for field_name, falsy, contact_value in self.FALSY_CASES:
            with self.subTest(field=field_name):
                data = {field_name: falsy, "contact": {field_name: contact_value}}
                resume = Resume.from_dict(data)
                self.assertEqual(getattr(resume, field_name), falsy)

    def test_promotion_still_fires_when_key_is_absent(self):
        """Guards the fix from over-correcting into a no-op."""
        for field_name, _falsy, contact_value in self.FALSY_CASES:
            with self.subTest(field=field_name):
                data = {"contact": {field_name: contact_value}}
                resume = Resume.from_dict(data)
                self.assertEqual(getattr(resume, field_name), contact_value)
                self.assertNotIn(field_name, resume.to_dict())
                self.assertEqual(resume.to_dict(), data)

    def test_falsy_value_inside_contact_round_trips(self):
        """A falsy contact value is skipped, leaving the output untouched."""
        self.assert_round_trips({"contact": {"name": "", "phone": 0}})

    def test_falsy_top_level_and_falsy_contact_round_trip_together(self):
        data = {"name": "", "contact": {"name": ""}}
        resume = self.assert_round_trips(data)
        self.assertEqual(resume.name, "")


if __name__ == "__main__":
    unittest.main()
