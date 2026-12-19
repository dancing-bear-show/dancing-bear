"""Tests for core/cli_args.py helper functions extracted during refactoring."""

from __future__ import annotations

import argparse
import unittest

from core.cli_args import (
    OutlookAuthConfig,
    _add_argument_with_help,
    add_format_argument,
    add_outlook_auth_args,
)


class TestAddArgumentWithHelp(unittest.TestCase):
    """Test _add_argument_with_help helper function."""

    def test_adds_argument_without_help(self):
        """Test adding argument without help text."""
        parser = argparse.ArgumentParser()
        _add_argument_with_help(parser, "--test", None)

        args = parser.parse_args(["--test", "value"])
        self.assertEqual(args.test, "value")

    def test_adds_argument_with_help(self):
        """Test adding argument with help text."""
        parser = argparse.ArgumentParser()
        _add_argument_with_help(parser, "--test", "Test argument")

        # Verify help text is included
        help_text = parser.format_help()
        self.assertIn("Test argument", help_text)

    def test_passes_through_kwargs(self):
        """Test that additional kwargs are passed through."""
        parser = argparse.ArgumentParser()
        _add_argument_with_help(
            parser, "--test", "Help text", default="default_val", required=False
        )

        args = parser.parse_args([])
        self.assertEqual(args.test, "default_val")

    def test_with_default_value(self):
        """Test argument with default value."""
        parser = argparse.ArgumentParser()
        _add_argument_with_help(parser, "--port", "Port number", default=8080)

        args = parser.parse_args([])
        self.assertEqual(args.port, 8080)

    def test_with_action(self):
        """Test argument with action parameter."""
        parser = argparse.ArgumentParser()
        _add_argument_with_help(parser, "--verbose", "Enable verbose", action="store_true")

        args = parser.parse_args(["--verbose"])
        self.assertTrue(args.verbose)

    def test_empty_help_text_is_passed_through_not_treated_as_none(self):
        """help_text="" takes the help= branch; only None omits help."""
        parser = argparse.ArgumentParser()
        _add_argument_with_help(parser, "--empty", "")
        _add_argument_with_help(parser, "--absent", None)

        actions = {a.dest: a for a in parser._actions}
        self.assertEqual(actions["empty"].help, "")
        self.assertIsNone(actions["absent"].help)

    def test_kwargs_forwarded_when_help_text_is_none(self):
        """The None branch still forwards extra kwargs and sets no help."""
        parser = argparse.ArgumentParser()
        _add_argument_with_help(parser, "--port", None, default=8080, type=int)

        action = next(a for a in parser._actions if a.dest == "port")
        self.assertIsNone(action.help)
        self.assertEqual(parser.parse_args([]).port, 8080)
        self.assertEqual(parser.parse_args(["--port", "9"]).port, 9)


class TestAddOutlookAuthArgsHelpers(unittest.TestCase):
    """Test add_outlook_auth_args uses helper functions correctly."""

    def test_creates_arguments_without_help(self):
        """Test arguments are created even without help text."""
        parser = argparse.ArgumentParser()
        config = OutlookAuthConfig(client_id_help=None, tenant_help=None, token_help=None)
        add_outlook_auth_args(parser, config)

        args = parser.parse_args(
            ["--client-id", "test-id", "--tenant", "common", "--token", "token.json"]
        )
        self.assertEqual(args.client_id, "test-id")
        self.assertEqual(args.tenant, "common")
        self.assertEqual(args.token, "token.json")

    def test_creates_arguments_with_help(self):
        """Test arguments include help text when provided."""
        parser = argparse.ArgumentParser()
        config = OutlookAuthConfig(
            client_id_help="Client ID help",
            tenant_help="Tenant help",
            token_help="Token help",  # nosec B106 - test help string
        )
        add_outlook_auth_args(parser, config)

        help_text = parser.format_help()
        self.assertIn("Client ID help", help_text)
        self.assertIn("Tenant help", help_text)
        self.assertIn("Token help", help_text)

    def test_tenant_default_applied(self):
        """Test tenant default value is applied."""
        parser = argparse.ArgumentParser()
        config = OutlookAuthConfig(tenant_default="consumers")
        add_outlook_auth_args(parser, config)

        args = parser.parse_args(["--client-id", "test-id", "--token", "token.json"])
        self.assertEqual(args.tenant, "consumers")

    def test_profile_argument_optional(self):
        """Test profile argument is only added when requested."""
        parser = argparse.ArgumentParser()
        config = OutlookAuthConfig(include_profile=False)
        add_outlook_auth_args(parser, config)

        # Should not have --profile argument
        with self.assertRaises(SystemExit):
            parser.parse_args(["--profile", "test"])

    def test_profile_argument_included(self):
        """Test profile argument is added when requested."""
        parser = argparse.ArgumentParser()
        config = OutlookAuthConfig(include_profile=True, profile_help="Profile name")
        add_outlook_auth_args(parser, config)

        args = parser.parse_args(
            ["--profile", "work", "--client-id", "id", "--token", "token.json"]
        )
        self.assertEqual(args.profile, "work")

    def test_uses_defaults_when_config_not_provided(self):
        """Test default config is used when not provided."""
        parser = argparse.ArgumentParser()
        add_outlook_auth_args(parser)

        help_text = parser.format_help()
        # Should have default help text for client-id
        self.assertIn("Azure app", help_text)

    def test_explicit_none_removes_help(self):
        """Test explicit None removes help text."""
        parser = argparse.ArgumentParser()
        config = OutlookAuthConfig(client_id_help=None)
        add_outlook_auth_args(parser, config)

        args = parser.parse_args(["--client-id", "test"])
        self.assertEqual(args.client_id, "test")


class TestAddOutlookAuthArgsIntegration(unittest.TestCase):
    """Integration tests for add_outlook_auth_args with all helpers."""

    def test_full_argument_set_with_defaults(self):
        """Test full set of arguments with default values."""
        parser = argparse.ArgumentParser()
        config = OutlookAuthConfig(
            include_profile=True,
            profile_help="Select profile",
            client_id_help="App client ID",
            tenant_help="Azure tenant",
            tenant_default="common",
            token_help="Token cache path",  # nosec B106 - test help string
        )
        add_outlook_auth_args(parser, config)

        args = parser.parse_args(
            ["--profile", "work", "--client-id", "abc123", "--token", "/path/to/token.json"]
        )

        self.assertEqual(args.profile, "work")
        self.assertEqual(args.client_id, "abc123")
        self.assertEqual(args.tenant, "common")  # default
        self.assertEqual(args.token, "/path/to/token.json")

    def test_minimal_argument_set(self):
        """Test minimal required arguments."""
        parser = argparse.ArgumentParser()
        config = OutlookAuthConfig(include_profile=False)
        add_outlook_auth_args(parser, config)

        args = parser.parse_args(["--client-id", "test-id", "--token", "token.json"])

        self.assertEqual(args.client_id, "test-id")
        self.assertEqual(args.token, "token.json")

    def test_override_all_defaults(self):
        """Test overriding all default values."""
        parser = argparse.ArgumentParser()
        config = OutlookAuthConfig(include_profile=True, tenant_default="organizations")
        add_outlook_auth_args(parser, config)

        args = parser.parse_args(
            [
                "--profile",
                "personal",
                "--client-id",
                "xyz789",
                "--tenant",
                "custom-tenant",
                "--token",
                "cache.json",
            ]
        )

        self.assertEqual(args.profile, "personal")
        self.assertEqual(args.client_id, "xyz789")
        self.assertEqual(args.tenant, "custom-tenant")
        self.assertEqual(args.token, "cache.json")


class TestAddFormatArgument(unittest.TestCase):
    def _action(self, parser: argparse.ArgumentParser) -> argparse.Action:
        return next(a for a in parser._actions if a.dest == "format")

    def test_default_choices(self):
        parser = argparse.ArgumentParser()
        add_format_argument(parser)
        self.assertEqual(parser.parse_args([]).format, "table")
        self.assertEqual(self._action(parser).choices, ["table", "json"])

    def test_custom_choices_and_default(self):
        parser = argparse.ArgumentParser()
        add_format_argument(parser, formats=["text", "json"], default="text")
        self.assertEqual(parser.parse_args([]).format, "text")
        self.assertEqual(parser.parse_args(["--format", "json"]).format, "json")

    def test_rejects_unlisted_choice(self):
        parser = argparse.ArgumentParser()
        add_format_argument(parser)
        with self.assertRaises(SystemExit):
            parser.parse_args(["--format", "xml"])

    def test_help_describes_default(self):
        parser = argparse.ArgumentParser()
        add_format_argument(parser, default="json")
        self.assertEqual(self._action(parser).help, "Output format (default: json)")

    def test_describe_false_omits_help(self):
        parser = argparse.ArgumentParser()
        add_format_argument(parser, ["md", "json"], "md", describe=False)
        self.assertIsNone(self._action(parser).help)


if __name__ == "__main__":
    unittest.main()
