"""Tests for whatsapp agentic module."""

from __future__ import annotations

import re
import shlex
import unittest
from typing import Any, cast
from unittest.mock import patch

from tests.agentic_builder_contract import AgenticBuilderContractMixin
from tests.fixtures import capture_stderr
from whatsapp import agentic


def _clear_parser_cache() -> None:
    """Reset the lru_cache-style memo on agentic._get_parser (not in its Callable type)."""
    cast(Any, agentic._get_parser).cache_clear()


class TestWhatsappAgenticContract(AgenticBuilderContractMixin, unittest.TestCase):
    """The shared agentic builder contract."""

    MODULE_PATH = "whatsapp.agentic"
    APP_ID = "whatsapp"


class TestGetParser(unittest.TestCase):
    """Tests for _get_parser function."""

    def test_returns_parser_or_none(self):
        """Test returns parser object or None."""
        # Clear the cache to test fresh
        agentic._get_parser.cache_clear()
        result = agentic._get_parser()
        # Should return a parser object (ArgumentParser) or None
        self.assertTrue(result is None or hasattr(result, "parse_args"))

    def test_caches_result(self):
        """Test parser is cached."""
        agentic._get_parser.cache_clear()
        result1 = agentic._get_parser()
        result2 = agentic._get_parser()
        self.assertIs(result1, result2)


class TestCliTree(unittest.TestCase):
    """Tests for _cli_tree function."""

    def test_returns_string(self):
        """Test returns a string."""
        result = agentic._cli_tree()
        self.assertIsInstance(result, str)


class TestFlowMap(unittest.TestCase):
    """Tests for _flow_map function."""

    def test_returns_string(self):
        """Test returns a string."""
        result = agentic._flow_map()
        self.assertIsInstance(result, str)

    def test_contains_search_flow_when_available(self):
        """Test contains search flow when available."""
        result = agentic._flow_map()
        # If search command exists, should have flow info
        if result:
            self.assertIn("search", result.lower())


NEW_COMMANDS = ("threads", "export", "attachments", "summarize")
_INVOCATION = re.compile(r"\./bin/whatsapp\s+(.+)$")


def _whatsapp_invocations(text: str) -> list[list[str]]:
    """argv of every ``./bin/whatsapp <args>`` line in text (the flow-map/capsule form)."""
    found = []
    for line in text.splitlines():
        match = _INVOCATION.search(line)
        if match:
            found.append(shlex.split(match.group(1)))
    return found


class TestFlowMapNewCommands(unittest.TestCase):
    """The flow map advertises each registered command, and only those."""

    def test_every_new_command_has_a_flow_line(self):
        flows = agentic._flow_map()
        for command in NEW_COMMANDS:
            with self.subTest(command=command):
                self.assertIn(f"./bin/whatsapp {command}", flows)

    def test_search_flow_kept(self):
        self.assertIn("./bin/whatsapp search", agentic._flow_map())

    def test_flow_line_omitted_for_a_command_missing_from_the_parser(self):
        """The _cli_path_exists guard: a flow for an unregistered command must not be emitted."""
        real = agentic._cli_path_exists

        def without_export(parser, path):
            return False if path == ["export"] else real(parser, path)

        with patch.object(agentic, "_cli_path_exists", side_effect=without_export):
            flows = agentic._flow_map()
        self.assertNotIn("./bin/whatsapp export", flows)
        self.assertIn("./bin/whatsapp threads", flows)
        self.assertIn("./bin/whatsapp search", flows)

    def test_no_flows_when_parser_has_no_commands(self):
        with patch.object(agentic, "_cli_path_exists", return_value=False):
            self.assertEqual(agentic._flow_map(), "")


class TestCapsuleExamplesParse(unittest.TestCase):
    """Every advertised example must parse against the real parser (drift contract)."""

    def setUp(self) -> None:
        _clear_parser_cache()
        self.addCleanup(_clear_parser_cache)
        parser = agentic._get_parser()
        if parser is None:
            self.fail("whatsapp CLI parser failed to load")
        self.parser = parser

    def _assert_all_parse(self, text: str) -> set[str]:
        invocations = _whatsapp_invocations(text)
        self.assertTrue(invocations, "no ./bin/whatsapp examples found")
        commands = set()
        for argv in invocations:
            if argv and argv[0].startswith("-"):  # e.g. --help
                continue
            with self.subTest(argv=argv):
                self.parser.parse_args(argv)  # SystemExit(2) on a bad flag fails the subTest
                commands.add(argv[0])
        return commands

    def test_capsule_examples_parse_and_cover_new_commands(self):
        commands = self._assert_all_parse(agentic.build_agentic_capsule())
        self.assertLessEqual(set(NEW_COMMANDS), commands)

    def test_flow_map_examples_parse(self):
        commands = self._assert_all_parse(agentic._flow_map())
        self.assertLessEqual(set(NEW_COMMANDS), commands)

    def test_a_wrong_example_would_be_caught(self):
        """Counterpart: the parser rejects an unknown flag, so the checks above have teeth."""
        with capture_stderr(), self.assertRaises(SystemExit):
            self.parser.parse_args(["export", "--chat", "x", "--no-such-flag"])

    def test_capsule_does_not_advertise_apply_by_default(self):
        """Safe by default: no example performs a write without an explicit opt-in."""
        capsule = agentic.build_agentic_capsule()
        self.assertNotIn("--apply", capsule)
        self.assertNotIn("--overwrite", capsule)


class TestWhatsappDomainMapContent(unittest.TestCase):
    """whatsapp-specific domain map content."""

    def test_contains_search_module(self):
        """Test mentions search module."""
        result = agentic.build_domain_map()
        self.assertIn("search", result.lower())

    def test_lists_every_new_module(self):
        result = agentic.build_domain_map()
        for module in (
            "threads.py",
            "timewindow.py",
            "export.py",
            "attachments.py",
            "summarize.py",
        ):
            with self.subTest(module=module):
                self.assertIn(module, result)


if __name__ == "__main__":
    unittest.main()
