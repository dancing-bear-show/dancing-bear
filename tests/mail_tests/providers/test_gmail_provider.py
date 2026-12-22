"""Tests for mail/providers/gmail.py – GmailProvider delegation layer."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch


def _make_provider():
    """Return a GmailProvider with a fully-mocked GmailClient."""
    from mail.providers.gmail import GmailProvider

    with patch("mail.providers.gmail.GmailClient") as mock_cls:
        mock_client = MagicMock()
        mock_cls.return_value = mock_client
        provider = GmailProvider(
            credentials_path="c.json",  # nosec B106 - test fixture path
            token_path="t.json",  # nosec B106 - test fixture path
        )
    # Attach mock_client so callers can inspect it
    provider._client = mock_client
    return provider, mock_client


class TestGmailProviderInit(unittest.TestCase):
    """Constructor wires GmailClient with the right arguments."""

    def test_client_created_with_credentials_and_token(self):
        from mail.providers.gmail import GmailProvider

        with patch("mail.providers.gmail.GmailClient") as mock_cls:
            mock_cls.return_value = MagicMock()
            GmailProvider(
                credentials_path="/creds.json",  # nosec B106
                token_path="/tok.json",  # nosec B106
            )
        mock_cls.assert_called_once_with(
            credentials_path="/creds.json",  # nosec B106
            token_path="/tok.json",  # nosec B106
            cache_dir=None,
        )

    def test_client_created_with_cache_dir(self):
        from mail.providers.gmail import GmailProvider

        with (
            patch("mail.providers.gmail.GmailClient") as mock_cls,
            patch("mail.providers.base.MailCache"),
        ):
            mock_cls.return_value = MagicMock()
            GmailProvider(
                credentials_path="/creds.json",  # nosec B106
                token_path="/tok.json",  # nosec B106
                cache_dir="/cache",
            )
        mock_cls.assert_called_once_with(
            credentials_path="/creds.json",  # nosec B106
            token_path="/tok.json",  # nosec B106
            cache_dir="/cache",
        )

    def test_provider_name(self):
        from mail.providers.gmail import GmailProvider

        with patch("mail.providers.gmail.GmailClient"):
            p = GmailProvider(credentials_path="c.json", token_path="t.json")  # nosec B106
        self.assertEqual(p._provider_name, "gmail")


class TestGmailProviderLifecycle(unittest.TestCase):
    def test_authenticate_delegates(self):
        provider, client = _make_provider()
        provider.authenticate()
        client.authenticate.assert_called_once_with()

    def test_get_profile_delegates(self):
        provider, client = _make_provider()
        client.get_profile.return_value = {"emailAddress": "user@example.com"}
        result = provider.get_profile()
        client.get_profile.assert_called_once_with()
        self.assertEqual(result, {"emailAddress": "user@example.com"})


class TestGmailProviderLabels(unittest.TestCase):
    def test_list_labels_default_args(self):
        provider, client = _make_provider()
        client.list_labels.return_value = [{"id": "INBOX"}]
        result = provider.list_labels()
        client.list_labels.assert_called_once_with(use_cache=False, ttl=300)
        self.assertEqual(result, [{"id": "INBOX"}])

    def test_list_labels_custom_args(self):
        provider, client = _make_provider()
        client.list_labels.return_value = []
        provider.list_labels(use_cache=True, ttl=60)
        client.list_labels.assert_called_once_with(use_cache=True, ttl=60)

    def test_get_label_id_map_delegates(self):
        provider, client = _make_provider()
        client.get_label_id_map.return_value = {"INBOX": "INBOX"}
        result = provider.get_label_id_map()
        client.get_label_id_map.assert_called_once_with()
        self.assertEqual(result, {"INBOX": "INBOX"})

    def test_create_label_delegates(self):
        provider, client = _make_provider()
        client.create_label.return_value = {"id": "Label_1", "name": "MyLabel"}
        result = provider.create_label(name="MyLabel")
        client.create_label.assert_called_once_with(name="MyLabel")
        self.assertEqual(result["name"], "MyLabel")

    def test_update_label_delegates(self):
        provider, client = _make_provider()
        client.update_label.return_value = {"id": "Label_1", "name": "Updated"}
        result = provider.update_label("Label_1", {"name": "Updated"})
        client.update_label.assert_called_once_with("Label_1", {"name": "Updated"})
        self.assertEqual(result["name"], "Updated")

    def test_ensure_label_delegates(self):
        provider, client = _make_provider()
        client.ensure_label.return_value = "Label_42"
        result = provider.ensure_label("MyLabel", color="blue")
        client.ensure_label.assert_called_once_with("MyLabel", color="blue")
        self.assertEqual(result, "Label_42")

    def test_delete_label_delegates(self):
        provider, client = _make_provider()
        provider.delete_label("Label_1")
        client.delete_label.assert_called_once_with("Label_1")

    def test_delete_label_returns_none(self):
        provider, client = _make_provider()
        client.delete_label.return_value = None
        result = provider.delete_label("Label_1")
        self.assertIsNone(result)


class TestGmailProviderFilters(unittest.TestCase):
    def test_list_filters_default_args(self):
        provider, client = _make_provider()
        client.list_filters.return_value = [{"id": "f1"}]
        result = provider.list_filters()
        client.list_filters.assert_called_once_with(use_cache=False, ttl=300)
        self.assertEqual(result, [{"id": "f1"}])

    def test_list_filters_custom_args(self):
        provider, client = _make_provider()
        client.list_filters.return_value = []
        provider.list_filters(use_cache=True, ttl=120)
        client.list_filters.assert_called_once_with(use_cache=True, ttl=120)

    def test_create_filter_delegates(self):
        provider, client = _make_provider()
        criteria = {"from": "boss@example.com"}
        action = {"addLabelIds": ["IMPORTANT"]}
        client.create_filter.return_value = {"id": "f1"}
        result = provider.create_filter(criteria, action)
        client.create_filter.assert_called_once_with(criteria, action)
        self.assertEqual(result["id"], "f1")

    def test_delete_filter_delegates(self):
        provider, client = _make_provider()
        provider.delete_filter("f1")
        client.delete_filter.assert_called_once_with("f1")

    def test_delete_filter_returns_none(self):
        provider, client = _make_provider()
        client.delete_filter.return_value = None
        result = provider.delete_filter("f1")
        self.assertIsNone(result)


class TestGmailProviderForwarding(unittest.TestCase):
    def test_list_forwarding_addresses_info_delegates(self):
        provider, client = _make_provider()
        client.list_forwarding_addresses_info.return_value = [{"forwardingEmail": "a@b.com"}]
        result = provider.list_forwarding_addresses_info()
        client.list_forwarding_addresses_info.assert_called_once_with()
        self.assertEqual(result[0]["forwardingEmail"], "a@b.com")

    def test_get_verified_forwarding_addresses_delegates(self):
        provider, client = _make_provider()
        client.get_verified_forwarding_addresses.return_value = ["a@b.com"]
        result = provider.get_verified_forwarding_addresses()
        client.get_verified_forwarding_addresses.assert_called_once_with()
        self.assertEqual(result, ["a@b.com"])

    def test_get_auto_forwarding_delegates(self):
        provider, client = _make_provider()
        client.get_auto_forwarding.return_value = {"enabled": True, "emailAddress": "a@b.com"}
        result = provider.get_auto_forwarding()
        client.get_auto_forwarding.assert_called_once_with()
        self.assertTrue(result["enabled"])

    def test_set_auto_forwarding_enabled(self):
        provider, client = _make_provider()
        client.update_auto_forwarding.return_value = {"enabled": True}
        result = provider.set_auto_forwarding(enabled=True, email="a@b.com", disposition="trash")
        client.update_auto_forwarding.assert_called_once_with(
            enabled=True, email="a@b.com", disposition="trash"
        )
        self.assertTrue(result["enabled"])

    def test_set_auto_forwarding_disabled_no_email(self):
        provider, client = _make_provider()
        client.update_auto_forwarding.return_value = {"enabled": False}
        provider.set_auto_forwarding(enabled=False)
        client.update_auto_forwarding.assert_called_once_with(
            enabled=False, email=None, disposition=None
        )


class TestGmailProviderMessages(unittest.TestCase):
    def test_list_message_ids_defaults(self):
        provider, client = _make_provider()
        client.list_message_ids.return_value = ["id1", "id2"]
        result = provider.list_message_ids()
        client.list_message_ids.assert_called_once_with(
            query=None, label_ids=None, max_pages=1, page_size=500
        )
        self.assertEqual(result, ["id1", "id2"])

    def test_list_message_ids_with_query(self):
        provider, client = _make_provider()
        client.list_message_ids.return_value = ["id3"]
        provider.list_message_ids(
            query="is:unread", label_ids=["INBOX"], max_pages=2, page_size=100
        )
        client.list_message_ids.assert_called_once_with(
            query="is:unread", label_ids=["INBOX"], max_pages=2, page_size=100
        )

    def test_batch_modify_messages_delegates(self):
        provider, client = _make_provider()
        provider.batch_modify_messages(
            ["id1", "id2"],
            add_label_ids=["IMPORTANT"],
            remove_label_ids=["UNREAD"],
        )
        client.batch_modify_messages.assert_called_once_with(
            ["id1", "id2"],
            add_label_ids=["IMPORTANT"],
            remove_label_ids=["UNREAD"],
        )

    def test_batch_modify_messages_returns_none(self):
        provider, client = _make_provider()
        client.batch_modify_messages.return_value = None
        result = provider.batch_modify_messages(["id1"])
        self.assertIsNone(result)

    def test_get_message_text_delegates(self):
        provider, client = _make_provider()
        client.get_message_text.return_value = "Hello world"
        result = provider.get_message_text("id1")
        client.get_message_text.assert_called_once_with("id1")
        self.assertEqual(result, "Hello world")

    def test_get_message_default_fmt(self):
        provider, client = _make_provider()
        client.get_message.return_value = {"id": "id1", "payload": {}}
        result = provider.get_message("id1")
        client.get_message.assert_called_once_with("id1", fmt="full")
        self.assertEqual(result["id"], "id1")

    def test_get_message_custom_fmt(self):
        provider, client = _make_provider()
        client.get_message.return_value = {"id": "id1"}
        provider.get_message("id1", fmt="metadata")
        client.get_message.assert_called_once_with("id1", fmt="metadata")

    def test_get_messages_metadata_defaults(self):
        provider, client = _make_provider()
        client.get_messages_metadata.return_value = [{"id": "id1"}]
        result = provider.get_messages_metadata(["id1"])
        client.get_messages_metadata.assert_called_once_with(["id1"], use_cache=True)
        self.assertEqual(len(result), 1)

    def test_get_messages_metadata_no_cache(self):
        provider, client = _make_provider()
        client.get_messages_metadata.return_value = []
        provider.get_messages_metadata(["id1"], use_cache=False)
        client.get_messages_metadata.assert_called_once_with(["id1"], use_cache=False)


class TestGmailProviderSendDraft(unittest.TestCase):
    def test_send_message_raw_delegates(self):
        provider, client = _make_provider()
        raw = b"From: a\r\nTo: b\r\n\r\nHello"
        client.send_message_raw.return_value = {"id": "msg1"}
        result = provider.send_message_raw(raw)
        client.send_message_raw.assert_called_once_with(raw, None)
        self.assertEqual(result["id"], "msg1")

    def test_send_message_raw_with_thread_id(self):
        provider, client = _make_provider()
        raw = b"headers\r\n\r\nbody"
        client.send_message_raw.return_value = {"id": "msg2", "threadId": "t1"}
        result = provider.send_message_raw(raw, thread_id="t1")
        client.send_message_raw.assert_called_once_with(raw, "t1")
        self.assertEqual(result["threadId"], "t1")

    def test_create_draft_raw_delegates(self):
        provider, client = _make_provider()
        raw = b"draft bytes"
        client.create_draft_raw.return_value = {"id": "draft1"}
        result = provider.create_draft_raw(raw)
        client.create_draft_raw.assert_called_once_with(raw, None)
        self.assertEqual(result["id"], "draft1")

    def test_create_draft_raw_with_thread_id(self):
        provider, client = _make_provider()
        raw = b"draft bytes"
        client.create_draft_raw.return_value = {"id": "draft2"}
        provider.create_draft_raw(raw, thread_id="t99")
        client.create_draft_raw.assert_called_once_with(raw, "t99")


class TestGmailProviderSignatures(unittest.TestCase):
    def test_list_signatures_delegates(self):
        provider, client = _make_provider()
        client.list_signatures.return_value = [{"sendAsEmail": "me@example.com"}]
        result = provider.list_signatures()
        client.list_signatures.assert_called_once_with()
        self.assertEqual(result[0]["sendAsEmail"], "me@example.com")

    def test_update_signature_delegates(self):
        provider, client = _make_provider()
        client.update_signature.return_value = {
            "sendAsEmail": "me@example.com",
            "signature": "<b>Hi</b>",
        }
        result = provider.update_signature("me@example.com", "<b>Hi</b>")
        client.update_signature.assert_called_once_with("me@example.com", "<b>Hi</b>")
        self.assertEqual(result["signature"], "<b>Hi</b>")


class TestGmailProviderCapabilities(unittest.TestCase):
    def test_capabilities_returns_expected_set(self):
        provider, _ = _make_provider()
        caps = provider.capabilities()
        self.assertIsInstance(caps, set)
        self.assertEqual(caps, {"labels", "filters", "sweep", "forwarding", "signatures"})

    def test_capabilities_contains_all_five(self):
        provider, _ = _make_provider()
        for cap in ("labels", "filters", "sweep", "forwarding", "signatures"):
            with self.subTest(cap=cap):
                self.assertIn(cap, provider.capabilities())

    def test_capabilities_does_not_contain_unexpected_value(self):
        provider, _ = _make_provider()
        self.assertNotIn("messages", provider.capabilities())


class TestGmailProviderCapabilitiesSad(unittest.TestCase):
    """capabilities() is a static literal; verify it stays independent of client state."""

    def test_capabilities_unaffected_by_client_error(self):
        # capabilities() never touches self._client, so even a client that raises
        # on every call must not prevent capabilities() from returning normally.
        provider, client = _make_provider()
        client.list_labels.side_effect = RuntimeError("boom")
        caps = provider.capabilities()
        self.assertEqual(caps, {"labels", "filters", "sweep", "forwarding", "signatures"})


class TestGmailProviderInitSad(unittest.TestCase):
    """Constructor propagates GmailClient construction failures verbatim."""

    def test_init_propagates_client_construction_error(self):
        from mail.providers.gmail import GmailProvider

        with patch("mail.providers.gmail.GmailClient") as mock_cls:
            mock_cls.side_effect = OSError("cannot init client")
            with self.assertRaises(OSError):
                GmailProvider(
                    credentials_path="/creds.json",  # nosec B106
                    token_path="/tok.json",  # nosec B106
                )

    def test_init_propagates_cache_dir_makedirs_error(self):
        from mail.providers.gmail import GmailProvider

        with (
            patch("mail.providers.gmail.GmailClient") as mock_cls,
            patch("mail.providers.base.MailCache") as mock_cache_cls,
        ):
            mock_cls.return_value = MagicMock()
            mock_cache_cls.side_effect = PermissionError("cannot create cache dir")
            with self.assertRaises(PermissionError):
                GmailProvider(
                    credentials_path="/creds.json",  # nosec B106
                    token_path="/tok.json",  # nosec B106
                    cache_dir="/no/write/access",
                )


class TestGmailProviderResourceSad(unittest.TestCase):
    """Labels and filters propagate client errors identically; table-driven over both resources."""

    RESOURCE_CASES = (
        {
            "resource": "labels",
            "list_attr": "list_labels",
            "delete_attr": "delete_label",
            "list_call": lambda provider: provider.list_labels(),
            "list_cached_call": lambda provider: provider.list_labels(use_cache=True, ttl=60),
            "missing_id": "Label_missing",
            "not_found_message": "label not found",
        },
        {
            "resource": "filters",
            "list_attr": "list_filters",
            "delete_attr": "delete_filter",
            "list_call": lambda provider: provider.list_filters(),
            "list_cached_call": lambda provider: provider.list_filters(use_cache=True, ttl=60),
            "missing_id": "f_missing",
            "not_found_message": "filter not found",
        },
    )

    def test_list_propagates_client_error(self):
        for case in self.RESOURCE_CASES:
            with self.subTest(resource=case["resource"]):
                provider, client = _make_provider()
                getattr(client, case["list_attr"]).side_effect = RuntimeError("not authenticated")
                with self.assertRaisesRegex(RuntimeError, "not authenticated"):
                    case["list_call"](provider)

    def test_list_propagates_http_error(self):
        for case in self.RESOURCE_CASES:
            with self.subTest(resource=case["resource"]):
                provider, client = _make_provider()
                getattr(client, case["list_attr"]).side_effect = TimeoutError("upstream timeout")
                with self.assertRaises(TimeoutError):
                    case["list_cached_call"](provider)

    def test_delete_propagates_client_error(self):
        for case in self.RESOURCE_CASES:
            with self.subTest(resource=case["resource"]):
                provider, client = _make_provider()
                getattr(client, case["delete_attr"]).side_effect = RuntimeError(
                    case["not_found_message"]
                )
                with self.assertRaisesRegex(RuntimeError, case["not_found_message"]):
                    getattr(provider, case["delete_attr"])(case["missing_id"])

    def test_delete_propagates_error_for_empty_id(self):
        for case in self.RESOURCE_CASES:
            with self.subTest(resource=case["resource"]):
                provider, client = _make_provider()
                getattr(client, case["delete_attr"]).side_effect = ValueError("invalid id")
                with self.assertRaises(ValueError):
                    getattr(provider, case["delete_attr"])("")


class TestGmailProviderDelegationSad(unittest.TestCase):
    """Each delegating method surfaces client errors unchanged; paired with a success control."""

    CASES = (
        ("authenticate", lambda p: p.authenticate(), "authenticate"),
        ("get_profile", lambda p: p.get_profile(), "get_profile"),
        ("get_label_id_map", lambda p: p.get_label_id_map(), "get_label_id_map"),
        ("create_label", lambda p: p.create_label(name="X"), "create_label"),
        ("update_label", lambda p: p.update_label("L1", {"name": "Y"}), "update_label"),
        ("ensure_label", lambda p: p.ensure_label("X"), "ensure_label"),
        (
            "create_filter",
            lambda p: p.create_filter({"from": "a"}, {"addLabelIds": []}),
            "create_filter",
        ),
        (
            "list_forwarding_addresses_info",
            lambda p: p.list_forwarding_addresses_info(),
            "list_forwarding_addresses_info",
        ),
        (
            "get_verified_forwarding_addresses",
            lambda p: p.get_verified_forwarding_addresses(),
            "get_verified_forwarding_addresses",
        ),
        ("get_auto_forwarding", lambda p: p.get_auto_forwarding(), "get_auto_forwarding"),
        (
            "set_auto_forwarding",
            lambda p: p.set_auto_forwarding(enabled=True, email="a@b.c"),
            "update_auto_forwarding",
        ),
        ("list_message_ids", lambda p: p.list_message_ids(query="q"), "list_message_ids"),
        (
            "batch_modify_messages",
            lambda p: p.batch_modify_messages(["m1"], add_label_ids=["L"]),
            "batch_modify_messages",
        ),
        ("list_signatures", lambda p: p.list_signatures(), "list_signatures"),
        ("update_signature", lambda p: p.update_signature("a@b.c", "<b>s</b>"), "update_signature"),
        ("get_message_text", lambda p: p.get_message_text("m1"), "get_message_text"),
        ("get_message", lambda p: p.get_message("m1"), "get_message"),
        (
            "get_messages_metadata",
            lambda p: p.get_messages_metadata(["m1"]),
            "get_messages_metadata",
        ),
        ("send_message_raw", lambda p: p.send_message_raw(b"raw"), "send_message_raw"),
        ("create_draft_raw", lambda p: p.create_draft_raw(b"raw"), "create_draft_raw"),
    )

    def test_methods_propagate_client_error(self):
        for name, call, client_attr in self.CASES:
            with self.subTest(method=name):
                provider, client = _make_provider()
                getattr(client, client_attr).side_effect = RuntimeError(f"boom {name}")
                with self.assertRaisesRegex(RuntimeError, f"boom {name}"):
                    call(provider)
                getattr(client, client_attr).assert_called_once()

    def test_methods_return_client_result_without_error(self):
        for name, call, client_attr in self.CASES:
            with self.subTest(method=name):
                provider, client = _make_provider()
                sentinel = object()
                getattr(client, client_attr).return_value = sentinel
                result = call(provider)
                if name == "authenticate" or name == "batch_modify_messages":
                    self.assertIsNone(result)
                else:
                    self.assertIs(result, sentinel)


if __name__ == "__main__":
    unittest.main()
