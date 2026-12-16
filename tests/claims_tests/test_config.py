"""claims.config: loading, path resolution and strict validation."""

from __future__ import annotations

import copy
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from claims.config import ENV_CONFIG, load_config, resolve_config_path
from core.cli_errors import ConfigError
from tests.claims_tests.fixtures import base_config, write_config


class ConfigTestBase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def load_raw(self, raw):
        return load_config(str(write_config(self.root, raw)))

    def assertConfigError(self, raw, fragment: str) -> None:
        with self.assertRaises(ConfigError) as ctx:
            self.load_raw(raw)
        self.assertIn(fragment, str(ctx.exception))


class TestValidConfig(ConfigTestBase):
    def test_loads_people_plan_groups_rounds(self) -> None:
        cfg = self.load_raw(base_config())
        self.assertEqual(cfg.people["Pat"].statement_name, "PAT EXAMPLE")
        self.assertEqual(cfg.plan.coverage, 0.9)
        self.assertEqual([g.name for g in cfg.groups][:3], ["Speech", "Physio + OT", "Chiro"])
        self.assertIsNone(cfg.group_by_name("Vision").cap)
        self.assertIsNone(cfg.group_by_name("Nope"))
        self.assertEqual(sorted(cfg.rounds), [1, 2, 3])
        self.assertIsNone(cfg.rounds[3].mailed)
        self.assertEqual(cfg.resubmit_after_days, 30)

    def test_relative_paths_resolve_against_config_dir(self) -> None:
        cfg = self.load_raw(base_config())
        self.assertEqual(cfg.data_root, self.root / "data")
        self.assertEqual(cfg.rounds[1].dir, self.root / "data" / "round-1")
        self.assertEqual(cfg.statements_dir, self.root / "statements")

    def test_statements_dir_defaults_under_output(self) -> None:
        raw = base_config()
        del raw["statements_dir"]
        cfg = self.load_raw(raw)
        self.assertEqual(cfg.statements_dir, self.root / "out" / "statements")

    def test_output_defaults_to_data_home(self) -> None:
        raw = base_config()
        del raw["output"]
        with mock.patch.dict(os.environ, {"DANCING_BEAR_DATA_HOME": str(self.root / "dh")}):
            cfg = self.load_raw(raw)
        self.assertEqual(cfg.output, self.root / "dh" / "claims")

    def test_statement_name_mapping(self) -> None:
        cfg = self.load_raw(base_config())
        self.assertEqual(cfg.person_for_statement_name(" PAT EXAMPLE "), "Pat")
        self.assertEqual(cfg.person_for_statement_name("SOMEONE ELSE"), "SOMEONE ELSE")

    def test_claim_number_pattern_decodes(self) -> None:
        raw = base_config()
        raw["plan"]["claim_number_pattern"] = r"(?P<received>\d{6})-(?P<batch>[A-Z]+)-(?P<seq>\d+)"
        cfg = self.load_raw(raw)
        self.assertEqual(cfg.plan.decode_claim_number("261120-AB-7")["batch"], "AB")
        self.assertEqual(cfg.plan.decode_claim_number("garbage"), {})

    def test_no_pattern_decodes_nothing(self) -> None:
        self.assertEqual(self.load_raw(base_config()).plan.decode_claim_number("261120-AB-7"), {})

    def test_note_rules(self) -> None:
        notes = self.load_raw(base_config()).notes
        self.assertEqual(notes.label("X01"), "reasonable limit")
        self.assertEqual(notes.label("Z99"), "Z99")
        self.assertIn("X90", notes.ignore)
        self.assertIn("X03", notes.actionable)

    def test_notes_optional(self) -> None:
        raw = base_config()
        del raw["notes"]
        self.assertEqual(self.load_raw(raw).notes.actionable, frozenset())


class TestResolution(ConfigTestBase):
    def test_flag_beats_env(self) -> None:
        with mock.patch.dict(os.environ, {ENV_CONFIG: "/env/claims.yaml"}):
            self.assertEqual(resolve_config_path("/flag/c.yaml"), Path("/flag/c.yaml"))
            self.assertEqual(resolve_config_path(None), Path("/env/claims.yaml"))

    def test_default_is_config_home(self) -> None:
        env = {"DANCING_BEAR_CONFIG_HOME": str(self.root)}
        with mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop(ENV_CONFIG, None)
            self.assertEqual(resolve_config_path(None), self.root / "claims.yaml")

    def test_missing_file_has_hint(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            load_config(str(self.root / "absent.yaml"))
        self.assertIn("not found", str(ctx.exception))
        self.assertIn("claims.example.yaml", ctx.exception.hint or "")

    def test_invalid_yaml(self) -> None:
        self.assertConfigError("people: [unclosed", "invalid YAML")


def _mutate(path: str, value):
    raw = copy.deepcopy(base_config())
    *parents, last = path.split(".")
    node: Any = raw
    for p in parents:
        # list index, or an int-keyed mapping (rounds) addressed as a string
        node = node[int(p)] if isinstance(node, list) or p not in node else node[p]
    if value is _DELETE:
        del node[last]
    elif isinstance(node, list):
        node[int(last)] = value
    else:
        node[last] = value
    return raw


_DELETE = object()


class TestValidationErrors(ConfigTestBase):
    CASES = [
        ("top level not mapping", None, "expected a mapping"),
        ("unknown top key", ("extra", 1), "unknown key(s): extra"),
        ("missing people", ("people", _DELETE), "missing required key 'people'"),
        ("empty people", ("people", {}), "non-empty mapping"),
        (
            "unknown person key",
            ("people.Pat", {"statement_name": "P", "relationship": "x", "dob": 1}),
            "dob",
        ),
        (
            "duplicate statement name",
            ("people.Sam.statement_name", "PAT EXAMPLE"),
            "duplicate statement_name",
        ),
        ("contract as int", ("plan.contract", 12345), "quote it"),
        ("coverage out of range", ("plan.coverage_pct", 0), "must be in (0, 100]"),
        ("coverage not number", ("plan.coverage_pct", "ninety"), "expected a number"),
        ("bad start date", ("plan.coverage_start", "2026-13-01"), "YYYY-MM-DD"),
        ("missing start date", ("plan.coverage_start", _DELETE), "YYYY-MM-DD"),
        ("claim pattern groups", ("plan.claim_number_pattern", r"(?P<received>\d+)"), "batch, seq"),
        ("claim pattern regex", ("plan.claim_number_pattern", "(?P<received"), "invalid regex"),
        ("groups empty", ("groups", []), "non-empty list"),
        ("group bad regex", ("groups.0.statement_patterns", ["("]), "invalid regex"),
        ("group no patterns", ("groups.0.receipt_patterns", []), "non-empty list of regexes"),
        ("group reserved name", ("groups.0.name", "Other"), "reserved"),
        ("group negative cap", ("groups.0.cap", -1), ">= 0"),
        ("group fallback not bool", ("groups.0.amount_fallback", "yes"), "true or false"),
        ("group fallback base", ("groups.0.fallback_base", "max"), "larger, receipt"),
        ("duplicate group", ("groups.1.name", "Speech"), "duplicate group name"),
        ("round key", ("rounds", {"s1": {"dir": "x"}}), "round keys must be integers"),
        ("round bool key", ("rounds", {True: {"dir": "x"}}), "round keys must be integers"),
        ("rounds not mapping", ("rounds", ["x"]), "mapping of round number"),
        ("round dup", ("rounds", {1: {"dir": "a"}, "1": {"dir": "b"}}), "duplicate round"),
        ("round no dir", ("rounds.1.dir", _DELETE), "rounds.1.dir"),
        ("received without mailed", ("rounds.1.mailed", _DELETE), "without a mailed date"),
        ("resubmit days", ("resubmit_after_days", 0), "must be > 0"),
        ("resubmit fractional", ("resubmit_after_days", 1.5), "whole number"),
        ("notes labels", ("notes.labels", ["X01"]), "code -> short label"),
        ("notes ignore", ("notes.ignore", "X90"), "list of note codes"),
        ("notes unknown", ("notes.meanings", {}), "unknown key(s): meanings"),
    ]

    def test_each_invalid_config_is_rejected(self) -> None:
        for label, change, fragment in self.CASES:
            with self.subTest(label):
                raw = None if change is None else _mutate(*change)
                self.assertConfigError(raw, fragment)

    def test_error_names_the_file(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            self.load_raw(_mutate("plan.contract", 1))
        self.assertIn(str(self.root / "claims.yaml"), str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
