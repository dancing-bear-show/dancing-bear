"""Tests for core/auth.py credential resolution."""

import os
import unittest
from unittest.mock import patch

from core.auth import resolve_gmail_credentials, resolve_outlook_credentials


class TestResolveGmailCredentials(unittest.TestCase):
    """Tests for resolve_gmail_credentials."""

    def test_explicit_args_take_priority(self):
        creds, token = resolve_gmail_credentials(
            profile=None,
            credentials_path="/explicit/creds.json",
            token_path="/explicit/token.json",  # noqa: S106  # nosec B106 - test file path
        )
        self.assertEqual(creds, "/explicit/creds.json")
        self.assertEqual(token, "/explicit/token.json")

    def test_returns_resolved_paths_when_no_args(self):
        # When no explicit args, resolve_gmail_credentials delegates to
        # resolve_paths_profile which checks INI files and defaults
        creds, token = resolve_gmail_credentials(
            profile=None,
            credentials_path=None,
            token_path=None,
        )
        # Should return some paths (from INI, env, or defaults)
        self.assertIsNotNone(creds)
        self.assertIsNotNone(token)
        self.assertTrue(creds.endswith(".json"))
        self.assertTrue(token.endswith(".json"))


class TestResolveOutlookCredentials(unittest.TestCase):
    """Tests for resolve_outlook_credentials."""

    def test_explicit_args_take_priority(self):
        client_id, tenant, token = resolve_outlook_credentials(
            profile=None,
            client_id="explicit-client-id",
            tenant="explicit-tenant",
            token_path="/explicit/outlook_token.json",  # noqa: S106  # nosec B106 - test file path
        )
        self.assertEqual(client_id, "explicit-client-id")
        self.assertEqual(tenant, "explicit-tenant")
        self.assertEqual(token, "/explicit/outlook_token.json")

    @patch.dict(
        os.environ,
        {
            "MAIL_ASSISTANT_OUTLOOK_CLIENT_ID": "env-client-id",
            "MAIL_ASSISTANT_OUTLOOK_TENANT": "env-tenant",
        },
    )
    def test_env_vars_used_when_no_args(self):
        client_id, tenant, _token = resolve_outlook_credentials(
            profile=None,
            client_id=None,
            tenant=None,
            token_path=None,
        )
        self.assertEqual(client_id, "env-client-id")
        self.assertEqual(tenant, "env-tenant")

    def test_tenant_defaults_to_consumers(self):
        with patch.dict(os.environ, {}, clear=True):
            _, tenant, _ = resolve_outlook_credentials(
                profile=None,
                client_id="test-id",
                tenant=None,
                token_path=None,
            )
            self.assertEqual(tenant, "consumers")


class TestResolveGmailCredentialsEdges(unittest.TestCase):
    """Edge cases for resolve_gmail_credentials env fallbacks."""

    def _resolve_with_defaults(self, env, credentials_path=None, token_path=None):
        from mail import config_resolver as cr

        with (
            patch.dict(os.environ, env, clear=True),
            patch(
                "mail.config_resolver.resolve_paths_profile",
                return_value=(cr.DEFAULT_GMAIL_CREDENTIALS, cr.DEFAULT_GMAIL_TOKEN),
            ),
        ):
            return resolve_gmail_credentials(None, credentials_path, token_path)

    def test_resolve_gmail_credentials_env_used_when_resolver_returns_defaults(self):
        env = {
            "MAIL_ASSISTANT_GMAIL_CREDENTIALS": "/env/creds.json",
            "MAIL_ASSISTANT_GMAIL_TOKEN": "/env/token.json",
        }
        creds, token = self._resolve_with_defaults(env)
        self.assertEqual(creds, "/env/creds.json")
        self.assertEqual(token, "/env/token.json")

    def test_resolve_gmail_credentials_explicit_args_beat_env(self):
        env = {
            "MAIL_ASSISTANT_GMAIL_CREDENTIALS": "/env/creds.json",
            "MAIL_ASSISTANT_GMAIL_TOKEN": "/env/token.json",
        }
        with patch.dict(os.environ, env):
            creds, token = resolve_gmail_credentials(
                None,
                "/explicit/creds.json",
                "/explicit/token.json",  # noqa: S106  # nosec B106 - test file path
            )
        self.assertEqual(creds, "/explicit/creds.json")
        self.assertEqual(token, "/explicit/token.json")

    def test_resolve_gmail_credentials_empty_env_keeps_defaults(self):
        from mail import config_resolver as cr

        creds, token = self._resolve_with_defaults(
            {"MAIL_ASSISTANT_GMAIL_CREDENTIALS": "", "MAIL_ASSISTANT_GMAIL_TOKEN": ""}
        )
        self.assertEqual(creds, cr.DEFAULT_GMAIL_CREDENTIALS)
        self.assertEqual(token, cr.DEFAULT_GMAIL_TOKEN)


class TestResolveOutlookCredentialsEdges(unittest.TestCase):
    """Edge cases for resolve_outlook_credentials when nothing is configured."""

    def _resolve(self, env, args=(None, None, None), profile_client=None):
        with (
            patch.dict(os.environ, env, clear=True),
            patch("mail.config_resolver.get_outlook_client_id", return_value=profile_client),
            patch("mail.config_resolver.get_outlook_tenant", return_value=None),
            patch("mail.config_resolver.get_outlook_token_path", return_value=None),
        ):
            return resolve_outlook_credentials(None, *args)

    def test_resolve_outlook_credentials_nothing_configured_returns_no_client_or_token(self):
        client_id, tenant, token = self._resolve({})
        self.assertIsNone(client_id)
        self.assertEqual(tenant, "consumers")
        self.assertIsNone(token)

    def test_resolve_outlook_credentials_env_client_fills_the_gap(self):
        client_id, _tenant, _token = self._resolve(
            {"MAIL_ASSISTANT_OUTLOOK_CLIENT_ID": "env-client-id"}
        )
        self.assertEqual(client_id, "env-client-id")

    def test_resolve_outlook_credentials_empty_args_fall_through_to_env(self):
        client_id, tenant, _token = self._resolve(
            {
                "MAIL_ASSISTANT_OUTLOOK_CLIENT_ID": "env-client-id",
                "MAIL_ASSISTANT_OUTLOOK_TENANT": "env-tenant",
            },
            args=("", "", None),
        )
        self.assertEqual(client_id, "env-client-id")
        self.assertEqual(tenant, "env-tenant")


if __name__ == "__main__":
    unittest.main()
