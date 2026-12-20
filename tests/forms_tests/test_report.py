"""report.py: message registry, exit codes, strict handling and renderers."""

from __future__ import annotations

import unittest

from forms.report import MESSAGES, STRICT_EXEMPT, Finding, Level, Report

ALL_CODES = {
    "E_SPEC",
    "E_FILL",
    "E_SPEC_NOT_FOUND",
    "E_FORM_MISMATCH",
    "E_INTERNAL",
    "E_TEMPLATE",
    "E_NO_WIDGETS",
    "E_INJECT_TARGET",
    "E_UNRESOLVED",
    "E_KIND_MISMATCH",
    "E_OVERFLOW",
    "W_UNMAPPED",
    "W_NO_LABEL",
    "E_LABEL_NOT_FOUND",
    "E_LABEL_AMBIGUOUS",
    "W_NO_MAX_LEN",
    "E_TEMPLATE_HASH",
    "I_LABEL_MAP",
    "W_XFA",
    "W_UNKNOWN_KEY",
    "W_UNQUOTED_VALUE",
    "E_MISSING_REQUIRED",
    "E_BAD_VALUE",
    "E_TOO_MANY_ROWS",
    "E_RULE",
    "E_ATTACHMENT_MISSING",
    "E_XREF_DRIFT",
    "E_READBACK",
    "E_CHECKBOX_STATE",
    "E_STALE_VALUE",
    "E_TRUNCATED",
    "E_PAGE_COUNT",
    "E_ATTACHMENT_ORDER",
    "E_SIDECAR",
    "I_POST_FLATTENED",
    "W_XFA_DROPPED",
    "W_RENDER",
    "E_WRITE",
}


def _paramless(code: str) -> Report:
    """A report holding one finding of ``code`` with params filled from the template's own fields."""
    import string

    fields = [f for _, f, _, _ in string.Formatter().parse(MESSAGES[code]) if f]
    report = Report("validate")
    report.add(_level(code), code, "some_field", **dict.fromkeys(fields, 1))
    return report


def _level(code: str) -> Level:
    levels: dict[str, Level] = {"E": "error", "W": "warn", "I": "info"}
    return levels[code[0]]


class TestRegistry(unittest.TestCase):
    def test_registry_holds_exactly_the_documented_codes(self):
        self.assertEqual(set(MESSAGES), ALL_CODES)

    def test_prefix_matches_level_for_every_code(self):
        for code in ALL_CODES:
            with self.subTest(code=code):
                self.assertIn(code[:2], ("E_", "W_", "I_"))

    def test_add_renders_the_registered_template_with_params(self):
        report = _paramless("E_UNRESOLVED")
        finding = report.findings[0]
        params = dict(finding.params)
        self.assertEqual(finding.message, MESSAGES["E_UNRESOLVED"].format(**params))
        self.assertEqual(finding.code, "E_UNRESOLVED")
        self.assertEqual(finding.field, "some_field")

    def test_add_rejects_an_unregistered_code(self):
        with self.assertRaises(KeyError):
            Report("validate").add("error", "E_NOT_A_CODE", "x")

    def test_findings_are_immutable(self):
        finding = _paramless("W_XFA").findings[0]
        with self.assertRaises(AttributeError):
            finding.code = "E_SPEC"


class TestExitCodes(unittest.TestCase):
    def test_empty_report_exits_zero(self):
        self.assertEqual(Report("validate").exit_code(), 0)

    def test_error_exits_one(self):
        self.assertEqual(_paramless("E_SPEC").exit_code(), 1)

    def test_internal_error_exits_three_and_beats_other_errors(self):
        report = _paramless("E_SPEC")
        report.extend(_paramless("E_INTERNAL"))
        self.assertEqual(report.exit_code(), 3)

    def test_warning_exits_zero_unless_strict(self):
        report = _paramless("W_UNMAPPED")
        self.assertEqual(report.exit_code(), 0)
        self.assertEqual(report.exit_code(strict=True), 1)

    def test_strict_exempt_warnings_stay_warnings(self):
        self.assertEqual(STRICT_EXEMPT, frozenset({"W_XFA", "W_XFA_DROPPED", "W_RENDER"}))
        for code in STRICT_EXEMPT:
            with self.subTest(code=code):
                report = _paramless(code)
                self.assertEqual(report.exit_code(strict=True), 0)
                self.assertEqual(report.errors(strict=True), [])

    def test_info_never_affects_exit_even_under_strict(self):
        report = _paramless("I_LABEL_MAP")
        report.extend(_paramless("I_POST_FLATTENED"))
        self.assertEqual(report.exit_code(strict=True), 0)
        self.assertEqual(len(report.infos()), 2)

    def test_errors_include_nonexempt_warnings_only_when_strict(self):
        report = _paramless("W_NO_LABEL")
        self.assertEqual(report.errors(), [])
        self.assertEqual([f.code for f in report.errors(strict=True)], ["W_NO_LABEL"])
        self.assertEqual([f.code for f in report.warnings()], ["W_NO_LABEL"])


class TestRenderers(unittest.TestCase):
    def test_text_lines_and_summary(self):
        report = _paramless("E_MISSING_REQUIRED")
        report.extend(_paramless("W_NO_LABEL"))
        lines = report.render_text().splitlines()
        self.assertTrue(lines[0].startswith("ERROR E_MISSING_REQUIRED some_field: "), lines[0])
        self.assertTrue(lines[1].startswith("WARN W_NO_LABEL some_field: "), lines[1])
        self.assertEqual(lines[-1], "forms validate: 1 error, 1 warn")

    def test_text_under_strict_prints_nonexempt_warning_as_error(self):
        report = _paramless("W_NO_LABEL")
        self.assertTrue(report.render_text(strict=True).startswith("ERROR W_NO_LABEL"))
        self.assertTrue(report.render_text().startswith("WARN W_NO_LABEL"))

    def test_text_info_line_prefix(self):
        self.assertTrue(_paramless("I_LABEL_MAP").render_text().startswith("INFO I_LABEL_MAP"))

    def test_to_dict_shape_and_counts(self):
        report = _paramless("E_SPEC")
        report.extend(_paramless("W_XFA"))
        report.checked = 7
        data = report.to_dict()
        self.assertEqual(data["command"], "validate")
        self.assertIs(data["ok"], False)
        self.assertEqual(
            (data["errors"], data["warnings"], data["infos"], data["checked"]), (1, 1, 0, 7)
        )
        first = data["findings"][0]
        self.assertEqual(set(first), {"level", "code", "field", "message"})
        self.assertEqual(first["level"], "error")

    def test_to_dict_ok_is_true_for_warnings_only(self):
        self.assertIs(_paramless("W_XFA").to_dict()["ok"], True)
        self.assertIs(_paramless("W_NO_LABEL").to_dict(strict=True)["ok"], False)

    def test_finding_is_a_plain_dataclass_of_typed_params(self):
        finding = Finding("warn", "W_XFA", "", MESSAGES["W_XFA"], ())
        self.assertEqual(finding.params, ())


if __name__ == "__main__":
    unittest.main()
