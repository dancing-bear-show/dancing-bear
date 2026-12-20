"""Spec-level accept_warnings: strict keeps spec warnings it lists as warnings."""

from __future__ import annotations

from forms.preflight import preflight
from forms.report import Report
from forms.spec import SpecError, dump_spec, parse_spec
from tests.forms_tests.fixtures_build import Fixture
from tests.forms_tests.fixtures_case import ZERO_SHA, FormsCase, mini, swap

NO_MAX_LEN = ("required: true, max_len: 30", "required: true")  # member_name -> W_NO_MAX_LEN
NO_LABEL = (', label: "Agree"}', "}")  # agree -> W_NO_LABEL
ACCEPT_KEY = "accept_warnings: {}\n"


def with_accept(text: str, *codes: str) -> str:
    return text + ACCEPT_KEY.format("[" + ", ".join(codes) + "]")


class AcceptCase(FormsCase):
    def edit(self, fx: Fixture, *edits: tuple[str, str], accept: tuple[str, ...] = ()) -> None:
        text = fx.spec.read_text(encoding="utf-8")
        for old, new in edits:
            text = swap(text, old, new)
        if accept:
            text = with_accept(text, *accept)
        fx.spec.write_text(text, encoding="utf-8")

    def pre(self, fx: Fixture) -> Report:
        from forms.spec import load_spec

        return preflight(load_spec(fx.spec))


class TestPreflightStrict(AcceptCase):
    def test_unaccepted_warning_fails_strict(self):
        fx = self.fixture("flat")
        self.edit(fx, NO_MAX_LEN)
        report = self.pre(fx)
        self.assertEqual(report.exit_code(strict=True), 1)
        self.assertEqual([f.code for f in report.errors(strict=True)], ["W_NO_MAX_LEN"])

    def test_accepted_warning_passes_strict_but_is_still_reported(self):
        fx = self.fixture("flat")
        self.edit(fx, NO_MAX_LEN, accept=("W_NO_MAX_LEN",))
        report = self.pre(fx)
        self.assertEqual(report.exit_code(strict=True), 0)
        self.assertEqual([f.code for f in report.warnings()], ["W_NO_MAX_LEN"])
        self.assertIn("1 warn", report.render_text(strict=True).splitlines()[-1])
        self.assertIn("WARN W_NO_MAX_LEN", report.render_text(strict=True))

    def test_accepted_warning_is_marked_in_json(self):
        fx = self.fixture("flat")
        self.edit(fx, NO_MAX_LEN, accept=("W_NO_MAX_LEN",))
        data = self.pre(fx).to_dict(strict=True)
        (finding,) = [f for f in data["findings"] if f["code"] == "W_NO_MAX_LEN"]
        self.assertEqual((finding["level"], finding.get("accepted")), ("warn", True))
        self.assertEqual((data["ok"], data["errors"], data["warnings"]), (True, 0, 1))

    def test_accepting_one_code_does_not_accept_the_other(self):
        fx = self.fixture("flat")
        self.edit(fx, NO_MAX_LEN, NO_LABEL, accept=("W_NO_MAX_LEN",))
        report = self.pre(fx)
        self.assertEqual([f.code for f in report.errors(strict=True)], ["W_NO_LABEL"])
        self.assertEqual(report.exit_code(strict=True), 1)

    def test_accepting_both_passes_strict(self):
        fx = self.fixture("flat")
        self.edit(fx, NO_MAX_LEN, NO_LABEL, accept=("W_NO_LABEL", "W_NO_MAX_LEN"))
        self.assertEqual(self.pre(fx).exit_code(strict=True), 0)

    def test_other_warnings_still_fail_strict(self):
        fx = self.fixture("flat")
        text = fx.spec.read_text(encoding="utf-8")
        dropped = text[: text.index("ignore:")] + text[text.index("rules:") :]
        fx.spec.write_text(with_accept(dropped, "W_NO_LABEL", "W_NO_MAX_LEN"), encoding="utf-8")
        report = self.pre(fx)
        self.assertEqual({f.code for f in report.errors(strict=True)}, {"W_UNMAPPED"})

    def test_cli_preflight_strict_exit_codes(self):
        from tests.forms_tests.fixtures_case import run_forms

        fx = self.fixture("flat")
        self.edit(fx, NO_MAX_LEN)
        self.assertEqual(run_forms("preflight", str(fx.spec), "--strict").rc, 1)
        self.edit(fx, accept=("W_NO_MAX_LEN",))
        self.assertEqual(run_forms("preflight", str(fx.spec), "--strict").rc, 0)


class TestValidateStrict(AcceptCase):
    def test_validate_pre_strict_honours_accept_and_still_fails_others(self):
        fx = self.fixture("flat", membr_name="typo")  # W_UNKNOWN_KEY: never acceptable
        self.edit(fx, accept=("W_NO_LABEL",))
        result = self.validate(fx, "--strict")
        self.assertEqual(result.rc, 1)
        self.assertIn("W_UNKNOWN_KEY", result.codes())


class TestBuildStrict(AcceptCase):
    def test_unaccepted_warning_blocks_build_under_strict(self):
        fx = self.fixture("flat")
        self.edit(fx, NO_MAX_LEN)
        result = self.build(fx, "--strict")
        self.assertEqual(result.rc, 1, result.out)
        self.assertFalse(fx.out().exists())

    def test_accepted_warning_builds_under_strict(self):
        fx = self.fixture("flat")
        self.edit(fx, NO_MAX_LEN, accept=("W_NO_MAX_LEN",))
        result = self.build(fx, "--strict")
        self.assertEqual(result.rc, 0, result.out)
        self.assertTrue(fx.out().exists())
        self.assertIn("W_NO_MAX_LEN", result.codes())

    def test_other_accepted_code_does_not_unblock_build(self):
        fx = self.fixture("flat")
        self.edit(fx, NO_MAX_LEN, accept=("W_NO_LABEL",))
        result = self.build(fx, "--strict")
        self.assertEqual(result.rc, 1, result.out)
        self.assertFalse(fx.out().exists())


class TestCheckStrict(AcceptCase):
    """build.check() (the no-write dry run) must judge strict the same way build() does."""

    def check(self, fx: Fixture) -> Report:
        from forms.build import check
        from forms.fillfile import load_fill
        from forms.spec import load_spec

        return check(load_spec(fx.spec), load_fill(fx.fill), strict=True)

    def test_accepted_warning_passes_check_under_strict(self):
        fx = self.fixture("flat")
        self.edit(fx, NO_MAX_LEN, accept=("W_NO_MAX_LEN",))
        report = self.check(fx)
        self.assertEqual(report.errors(strict=True), [])
        self.assertIn("W_NO_MAX_LEN", [f.code for f in report.warnings()])

    def test_unaccepted_warning_fails_check_under_strict(self):
        fx = self.fixture("flat")
        self.edit(fx, NO_MAX_LEN, accept=("W_NO_LABEL",))
        self.assertEqual([f.code for f in self.check(fx).errors(strict=True)], ["W_NO_MAX_LEN"])


class TestSpecParsing(AcceptCase):
    BODY = "  a: {pdf: a, kind: text}"

    def parse(self, value: str):
        return parse_spec(mini(self.BODY, f"accept_warnings: {value}"))

    def test_parses_dedupes_and_defaults_empty(self):
        self.assertEqual(parse_spec(mini(self.BODY)).accept_warnings, frozenset())
        spec = self.parse("[W_NO_LABEL, W_NO_MAX_LEN, W_NO_LABEL]")
        self.assertEqual(spec.accept_warnings, frozenset({"W_NO_LABEL", "W_NO_MAX_LEN"}))

    def test_unknown_or_non_acceptable_code_is_a_spec_error(self):
        for bad in ("[W_UNKNOWN_KEY]", "[E_OVERFLOW]", "[W_UNMAPPED]"):
            with self.subTest(bad=bad), self.assertRaises(SpecError) as ctx:
                self.parse(bad)
            self.assertEqual(ctx.exception.code, "E_SPEC")
            self.assertIn("accept_warnings[0]", ctx.exception.path)

    def test_non_list_is_a_spec_error(self):
        for bad in ("W_NO_LABEL", "{a: 1}", "3"):
            with self.subTest(bad=bad), self.assertRaises(SpecError) as ctx:
                self.parse(bad)
            self.assertIn("accept_warnings", ctx.exception.path)

    def test_non_string_entry_is_a_spec_error(self):
        with self.assertRaises(SpecError):
            self.parse("[1]")

    def test_dump_spec_round_trips_the_key(self):
        spec = self.parse("[W_NO_MAX_LEN, W_NO_LABEL]")
        text = dump_spec(spec)
        self.assertIn("accept_warnings", text)
        self.assertEqual(parse_spec(text).accept_warnings, spec.accept_warnings)
        self.assertNotIn("accept_warnings", dump_spec(parse_spec(mini(self.BODY))))
        self.assertIn(ZERO_SHA, text)
