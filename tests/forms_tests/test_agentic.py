"""agentic.py / --agentic: the generated schema tracks the real parser."""

from __future__ import annotations

import contextlib
import io
import json
import unittest

from forms.cli import main
from forms.meta import META
from tests.agentic_builder_contract import AgenticBuilderContractMixin
from tests.agentic_cli_contract import AgenticCLIContractMixin


def schema(*extra: str) -> dict:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = main(["--agentic", "--agentic-format", "json", *extra])
    if rc != 0:
        raise AssertionError(f"agentic schema exited {rc}")
    return json.loads(out.getvalue())


def subcommands(data: dict) -> dict[str, dict]:
    """name -> subcommand blob, whether the schema nests them as a list or a mapping."""
    raw = data["subcommands"]
    if isinstance(raw, dict):
        return dict(raw)
    return {blob["name"]: blob for blob in raw}


class TestSchemaMatchesTheParser(unittest.TestCase):
    def test_exactly_the_four_commands(self):
        self.assertEqual(set(subcommands(schema())), {"inspect", "preflight", "validate", "build"})

    def test_each_command_lists_its_own_flags(self):
        cmds = {name: json.dumps(blob) for name, blob in subcommands(schema()).items()}
        expectations = {
            "inspect": ["--starter-spec", "--out-dir", "--force", "--format"],
            "preflight": ["--strict", "--format"],
            "validate": ["--spec", "--strict", "--format"],
            "build": ["--out", "--spec", "--strict", "--flatten", "--render-dir", "--format"],
        }
        for name, flags in expectations.items():
            for flag in flags:
                with self.subTest(command=name, flag=flag):
                    self.assertIn(flag, cmds[name])

    def test_flags_are_not_advertised_on_the_wrong_command(self):
        cmds = {name: json.dumps(blob) for name, blob in subcommands(schema()).items()}
        for name, flags in {
            "preflight": ["--flatten", "--render-dir", "--out-dir", "--starter-spec", "--force"],
            "validate": ["--flatten", "--render-dir", "--out-dir", "--starter-spec", "--force"],
            "build": ["--out-dir", "--starter-spec", "--force"],
            "inspect": ["--strict", "--flatten", "--spec"],
        }.items():
            for flag in flags:
                with self.subTest(command=name, flag=flag):
                    self.assertNotIn(f'"{flag}"', cmds[name])

    def test_yaml_format_is_advertised_for_inspect_only(self):
        cmds = {name: json.dumps(blob) for name, blob in subcommands(schema()).items()}
        self.assertIn("yaml", cmds["inspect"])
        for name in ("preflight", "validate", "build"):
            self.assertNotIn("yaml", cmds[name])

    def test_compact_is_smaller(self):
        self.assertLess(len(json.dumps(schema("--agentic-compact"))), len(json.dumps(schema())))

    def test_domain_filter_narrows_to_one_command(self):
        narrowed = subcommands(schema("--agentic-domain", "build"))
        self.assertEqual(set(narrowed), {"build"})

    def test_meta_matches_the_registered_names(self):
        self.assertEqual(META.app_id, "forms")
        self.assertEqual(META.bin_name, "./bin/forms")
        self.assertIn("preflight", META.example_cmd)


class TestCapsule(unittest.TestCase):
    def test_capsule_mentions_every_command(self):
        from forms import agentic

        capsule = agentic.build_agentic_capsule()
        for command in ("inspect", "preflight", "validate", "build"):
            self.assertIn(command, capsule)

    def test_emit_returns_zero(self):
        from forms import agentic

        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(agentic.emit_agentic_context(), 0)


class TestFormsAgenticBuilder(AgenticBuilderContractMixin, unittest.TestCase):
    MODULE_PATH = "forms.agentic"
    APP_ID = "forms"


class TestFormsAgenticCLI(AgenticCLIContractMixin, unittest.TestCase):
    MODULE_PATH = "forms.cli"
    APP_ID = "forms"


if __name__ == "__main__":
    unittest.main()
