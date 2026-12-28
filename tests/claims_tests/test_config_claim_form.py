"""claims.config: the optional claim_form: section and per-person form_row."""

from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path
from typing import Any

from claims.config import load_config
from claims.config_types import DEFAULT_FILES, ClaimForm
from core.cli_errors import ConfigError
from tests.claims_tests.fixtures import base_config, write_config
from tests.claims_tests.form_fixtures import CLAIM_FORM, FORM_PEOPLE


def config(**claim_form: Any) -> dict[str, Any]:
    cf = copy.deepcopy(CLAIM_FORM)
    for key, value in claim_form.items():
        if value is None:
            cf.pop(key, None)
        else:
            cf[key] = value
    return base_config(people=copy.deepcopy(FORM_PEOPLE), claim_form=cf)


class ClaimFormCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def load(self, raw: dict[str, Any]):
        return load_config(str(write_config(self.root, raw)))

    def claim_form(self, raw: dict[str, Any]) -> ClaimForm:
        cf = self.load(raw).claim_form
        if cf is None:
            self.fail("claim_form not loaded")
        return cf

    def assert_error(self, raw: dict[str, Any], fragment: str) -> None:
        with self.assertRaises(ConfigError) as ctx:
            self.load(raw)
        self.assertIn(fragment, str(ctx.exception))


class TestValid(ClaimFormCase):
    def test_defaults_and_resolution(self) -> None:
        cf = self.claim_form(config())
        self.assertEqual(cf.spec, self.root / "forms/example-claim.yaml")
        self.assertIsNone(cf.form)
        self.assertEqual(
            (cf.table, cf.amount, cf.total, cf.signed), ("claimants", "amount", "total", "signed")
        )
        self.assertEqual(cf.forms, {"pat_sam": ("Pat", "Sam"), "lee": ("Lee",)})
        self.assertEqual(cf.files.claim, DEFAULT_FILES["claim"])
        self.assertEqual((cf.export.dir, cf.export.prefix), (None, "s{round}_"))
        self.assertEqual(cf.values, {"member_id": "A123"})

    def test_form_rows_loaded(self) -> None:
        cfg = self.load(config())
        self.assertEqual(cfg.people["Sam"].form_row["dob"], "1982-03-04")

    def test_absent_claim_form_is_none(self) -> None:
        cfg = self.load(base_config())
        self.assertIsNone(cfg.claim_form)
        self.assertEqual(cfg.people["Pat"].form_row, {})

    def test_example_config_loads_with_claim_form(self) -> None:
        example = Path(__file__).resolve().parents[2] / "config" / "claims.example.yaml"
        cfg = load_config(str(example))
        self.assertEqual(cfg.claim_form.form if cfg.claim_form else None, "example-claim")
        self.assertEqual(set(cfg.claim_form.forms if cfg.claim_form else ()), {"pat_sam", "kit"})
        self.assertEqual(cfg.people["Kit"].form_row["relationship"], "Child")

    def test_export_dir_resolves_against_config(self) -> None:
        cf = self.claim_form(config(export={"dir": "exports", "prefix": "r{round}-{year}_"}))
        self.assertEqual(cf.export.dir, self.root / "exports")


class TestErrors(ClaimFormCase):
    def test_cases(self) -> None:
        cases = [
            (config(form="example-claim"), "set exactly one of form"),
            (config(spec=None), "set exactly one of form"),
            (config(spec=None, form="Bad Id"), "spec id must be lowercase"),
            (config(extra=1), "claim_form: unknown key(s): extra"),
            (config(forms={"a": ["Nobody"]}), "claim_form.forms.a[0]: unknown person"),
            (
                config(forms={"a": ["Pat"], "b": ["Sam", "Pat"]}),
                "claim_form.forms.b[1]: person already on form 'a'",
            ),
            (config(forms={"a b": ["Pat"]}), "form key must be"),
            (config(forms={"a": []}), "non-empty list"),
            (
                config(files={"claim": "claim_{who}.pdf"}),
                "claim_form.files.claim: unknown placeholder",
            ),
            (
                config(files={"claim": "claim_{year}.pdf"}),
                "claim_form.files.claim: must contain {form}",
            ),
            (
                config(files={"packet": "packet.pdf"}),
                "claim_form.files.packet: must contain {form}",
            ),
            (
                config(files={"summary": "s_{form}.xlsx"}),
                "claim_form.files.summary: is one file per round",
            ),
            (config(files={"claim": "out/{form}.pdf"}), "must not contain a path separator"),
            (config(files={"claim": "{form}.txt"}), "file name ending in .pdf"),
            (config(files={"claim": "{form!r}.pdf"}), "unknown placeholder"),
            (config(files={"claim": "{form.pdf"}), "bad placeholder"),
            (
                config(files={"claim": "x_{form}.pdf", "packet": "x_{form}.pdf"}),
                "claim and packet must differ",
            ),
            (config(export={"prefix": "{form}_"}), "unknown placeholder; allowed: {round}, {year}"),
            (config(export={"prefix": "a/b_"}), "must not contain a path separator"),
            (
                config(values={"member_id": 123}),
                "claim_form.values.member_id: expected a non-empty string (quote it",
            ),
        ]
        for raw, fragment in cases:
            with self.subTest(fragment=fragment):
                self.assert_error(raw, fragment)

    def test_form_row_value_must_be_a_string(self) -> None:
        raw = config()
        raw["people"]["Pat"]["form_row"] = {"dob": 19800102}
        self.assert_error(raw, "people.Pat.form_row.dob: expected a non-empty string (quote it")

    def test_form_row_must_be_a_mapping(self) -> None:
        raw = config()
        raw["people"]["Pat"]["form_row"] = ["x"]
        self.assert_error(raw, "people.Pat.form_row: expected a mapping")

    def test_values_may_not_set_total_or_signed(self) -> None:
        for key in ("total", "signed"):
            with self.subTest(key=key):
                raw = config(values={"member_id": "A123", key: "x"})
                self.assert_error(raw, f"claim_form.values.{key}: set by the build")

    def test_values_checked_against_renamed_total_field(self) -> None:
        raw = config(total="grand", values={"grand": "x"})
        self.assert_error(raw, "claim_form.values.grand: set by the build")

    def test_form_row_may_not_set_amount_column(self) -> None:
        raw = config()
        raw["people"]["Pat"]["form_row"]["amount"] = "5.00"
        self.assert_error(raw, "people.Pat.form_row.amount: set by the build")


if __name__ == "__main__":
    unittest.main()
