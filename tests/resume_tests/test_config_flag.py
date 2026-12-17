"""config_flag: on/off template settings honour quoted YAML strings."""

from __future__ import annotations

import unittest

from resume.render_config import HeaderLineConfig, config_flag
from tests.resume_tests.fixtures import make_fake_renderer


class TestConfigFlag(unittest.TestCase):
    def test_false_strings_are_false(self):
        for value in ("false", "False", "FALSE", " no ", "off", "0"):
            with self.subTest(value=value):
                self.assertIs(config_flag({"k": value}, "k", True), False)

    def test_true_strings_are_true(self):
        for value in ("true", "Yes", "on", "1"):
            with self.subTest(value=value):
                self.assertIs(config_flag({"k": value}, "k", False), True)

    def test_unrecognised_string_uses_default(self):
        self.assertIs(config_flag({"k": "maybe"}, "k", True), True)
        self.assertIs(config_flag({"k": "maybe"}, "k", False), False)
        self.assertIs(config_flag({"k": ""}, "k", True), True)

    def test_non_strings_keep_plain_truthiness(self):
        self.assertIs(config_flag({"k": True}, "k", False), True)
        self.assertIs(config_flag({"k": False}, "k", True), False)
        self.assertIs(config_flag({"k": None}, "k", True), False)
        self.assertIs(config_flag({"k": 0}, "k", True), False)
        self.assertIs(config_flag({"k": 2}, "k", False), True)

    def test_missing_key_uses_default(self):
        self.assertIs(config_flag({}, "k", True), True)
        self.assertIs(config_flag({}, "k", False), False)


class TestQuotedFalseReachesRenderers(unittest.TestCase):
    """A quoted "false" used to read as True through bool()."""

    def _header_runs(self, sec: dict) -> list[str]:
        from resume.docx_header import HeaderRenderer

        renderer, doc = make_fake_renderer(HeaderRenderer)
        renderer.add_header_line(HeaderLineConfig(title_text="Engineer", loc_text="NYC"), sec=sec)
        return [r.text for r in doc.paragraphs[0].runs]

    def test_location_brackets_quoted_false_drops_brackets(self):
        texts = self._header_runs({"location_brackets": "false"})
        self.assertNotIn("[", texts)
        self.assertNotIn("]", texts)

    def test_location_brackets_quoted_true_keeps_brackets(self):
        texts = self._header_runs({"location_brackets": "true"})
        self.assertIn("[", texts)
        self.assertIn("]", texts)

    def test_experience_opts_quoted_false(self):
        from resume.docx_sections_exp import _ExperienceRenderOpts

        opts = _ExperienceRenderOpts.from_cfg(
            {"abbreviate_months": "false", "bullet_hanging_indent": "no"}
        )
        self.assertIs(opts.abbreviate_months, False)
        self.assertIs(opts.bullet_hanging_indent, False)
        on = _ExperienceRenderOpts.from_cfg(
            {"abbreviate_months": "true", "bullet_hanging_indent": "on"}
        )
        self.assertIs(on.abbreviate_months, True)
        self.assertIs(on.bullet_hanging_indent, True)


if __name__ == "__main__":
    unittest.main()
