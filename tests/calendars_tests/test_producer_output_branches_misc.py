"""Tests for uncovered helper-function branches in the calendars domain.

Targets:
- calendars/selection.py 110->105 (filter_events_by_day_time with no start time)
- calendars/context.py 48-59 (OutlookContext.ensure_client fallback branches)
- calendars/model.py 97 (normalize_event edge case)
- calendars/location_sync.py 179 (LocationSync._resolve_event_location None branch)
- calendars/scan_common.py 96-97 (infer_meta_from_text with unparseable date range)
- calendars/pipeline_base.py 63 (GmailServiceBuilder.build with explicit service_cls)
"""

from __future__ import annotations

import unittest
from typing import Any, cast
from unittest.mock import MagicMock, patch


class TestFilterEventsByDayTimeNoStartTime(unittest.TestCase):
    """Tests for filter_events_by_day_time with no start_time (covers line 110->105 branch)."""

    def _make_event(self, dt_str: str, end_str: str = "") -> dict:
        return {
            "start": {"dateTime": dt_str},
            "end": {"dateTime": end_str or dt_str},
        }

    def test_no_filters_returns_all_with_start(self):
        from calendars.selection import filter_events_by_day_time

        events = [
            self._make_event("2025-01-06T09:00:00"),  # Monday
            self._make_event("2025-01-07T10:00:00"),  # Tuesday
        ]
        result = filter_events_by_day_time(events)
        self.assertEqual(len(result), 2)

    def test_events_without_start_are_skipped(self):
        from calendars.selection import filter_events_by_day_time

        events = [
            {"start": {}, "end": {}},
            {
                "start": {"dateTime": "2025-01-06T09:00:00"},
                "end": {"dateTime": "2025-01-06T10:00:00"},
            },
        ]
        result = filter_events_by_day_time(events)
        self.assertEqual(len(result), 1)

    def test_byday_filter_with_no_start_time(self):
        from calendars.selection import filter_events_by_day_time

        events = [
            self._make_event("2025-01-06T09:00:00"),  # Monday
            self._make_event("2025-01-07T09:00:00"),  # Tuesday
        ]
        # Filter by Monday (MO) only - no start_time filter
        result = filter_events_by_day_time(events, byday=["MO"])
        self.assertEqual(len(result), 1)
        self.assertIn("2025-01-06", result[0]["start"]["dateTime"])

    def test_start_time_filter(self):
        from calendars.selection import filter_events_by_day_time

        events = [
            self._make_event("2025-01-06T09:00:00", "2025-01-06T10:00:00"),
            self._make_event("2025-01-06T11:00:00", "2025-01-06T12:00:00"),
        ]
        result = filter_events_by_day_time(events, start_time="09:00")
        self.assertEqual(len(result), 1)


class TestOutlookContextEnsureClient(unittest.TestCase):
    """Tests for OutlookContext.ensure_client fallback branches."""

    def test_ensure_client_raises_when_no_client_id(self):
        from calendars.context import OutlookContext

        ctx = OutlookContext(client_id=None, tenant="consumers", token_path=None)
        fake_client_cls = MagicMock()
        with patch(
            "calendars.context.resolve_outlook_credentials", return_value=(None, "consumers", None)
        ):
            with patch("core.outlook.OutlookClient", fake_client_cls):
                with self.assertRaises(RuntimeError) as cm:
                    ctx.ensure_client()
        self.assertIn("client-id", str(cm.exception))

    def test_ensure_client_authenticates_when_client_id_present(self):
        from calendars.context import OutlookContext

        ctx = OutlookContext(client_id="fake-id", tenant="consumers", token_path="/tmp/token.json")  # nosec B106 B108 - test string only
        fake_client = MagicMock()
        fake_client_cls = MagicMock(return_value=fake_client)
        with patch("calendars.context.resolve_outlook_credentials", return_value=("fake-id", "consumers", "/tmp/token.json")):  # nosec B108 - test string only  # fmt: skip
            with patch("core.outlook.OutlookClient", fake_client_cls):
                result = ctx.ensure_client()
        fake_client.authenticate.assert_called_once()
        self.assertEqual(result, fake_client)

    def test_resolve_returns_consumers_when_tenant_none(self):
        from calendars.context import OutlookContext

        ctx = OutlookContext(client_id="some-id", tenant=None)
        with patch(
            "calendars.context.resolve_outlook_credentials", return_value=("some-id", None, None)
        ):
            _, tenant, _ = ctx.resolve()
        self.assertEqual(tenant, "consumers")


class TestNormalizeEventEdgeCases(unittest.TestCase):
    """Tests for calendars.model.normalize_event edge cases."""

    def test_normalize_event_with_bool_like_flag(self):
        """Covers bool/truthy coercion path in normalize_event."""
        from calendars.model import normalize_event

        ev = {
            "subject": "Meeting",
            "all_day": "off",  # should normalize to False via _normalize_bool
        }
        result = normalize_event(ev)
        self.assertEqual(result["subject"], "Meeting")

    def test_normalize_event_bool_normalize_on(self):
        from calendars.model import normalize_event

        # The _normalize_bool helper inside model
        ev = {"subject": "Test", "all_day": "true"}
        result = normalize_event(ev)
        self.assertEqual(result["subject"], "Test")

    def test_normalize_event_reminder_on_values(self):
        """is_reminder_on: known spellings map to bool ('none' is False), others to None."""
        from calendars.model import normalize_event

        cases = {"off": False, "none": False, "yes": True, "maybe": None, "unknown": None}
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                ev = {"subject": "T", "is_reminder_on": raw}
                self.assertIs(normalize_event(ev).get("is_reminder_on"), expected)


class TestLocationSyncResolveEventLocationNone(unittest.TestCase):
    """Tests for LocationSync._resolve_event_location returning None."""

    def test_returns_none_for_non_dict(self):
        from calendars.location_sync import LocationSync

        sync = LocationSync(svc=MagicMock())
        # cast exercises the isinstance(ev, dict) guard — intentional wrong type.
        result = sync._resolve_event_location(cast(Any, "not a dict"), calendar=None)
        self.assertIsNone(result)

    def test_returns_none_when_no_location(self):
        from calendars.location_sync import LocationSync

        sync = LocationSync(svc=MagicMock())
        # Event has subject but no location
        result = sync._resolve_event_location({"subject": "Meeting"}, calendar=None)
        self.assertIsNone(result)

    def test_returns_none_when_no_subject(self):
        from calendars.location_sync import LocationSync

        sync = LocationSync(svc=MagicMock())
        result = sync._resolve_event_location({"location": "Room 1"}, calendar=None)
        self.assertIsNone(result)

    def test_returns_tuple_when_both_present(self):
        from calendars.location_sync import LocationSync

        sync = LocationSync(svc=MagicMock())
        result = sync._resolve_event_location(
            {"subject": "Meeting", "location": "Room 1"},
            calendar=None,
        )
        self.assertIsNotNone(result)
        _, yaml_loc, _ = result
        self.assertEqual(yaml_loc, "Room 1")


class TestInferMetaFromTextFallback(unittest.TestCase):
    """Tests for scan_common.infer_meta_from_text with unparseable date range (lines 96-97)."""

    def test_no_date_range_in_text(self):
        from calendars.scan_common import infer_meta_from_text

        result = infer_meta_from_text("No dates here")
        self.assertNotIn("range", result)

    def test_unparseable_month_in_date_range(self):
        """Trigger the except branch in _infer_date_range."""
        import re

        from calendars.scan_common import MetaParserConfig, infer_meta_from_text

        # Use a date_range_pat that matches but produces month keys not in MONTH_MAP
        bad_pat = re.compile(
            r"(xxx)\s+(\d{1,2})(,\s*\d{4})?\s*-\s*(yyy)\s+(\d{1,2})(,\s*\d{4})?",
            re.I,
        )
        cfg = MetaParserConfig(date_range_pat=bad_pat)
        # This matches but xxx/yyy are not in MONTH_MAP, causing KeyError -> except
        result = infer_meta_from_text("xxx 01 - yyy 31", config=cfg)
        self.assertNotIn("range", result)

    def test_with_valid_date_range(self):
        from calendars.scan_common import MetaParserConfig, infer_meta_from_text

        cfg = MetaParserConfig(default_year=2025)
        result = infer_meta_from_text("January 10 - March 20", config=cfg)
        self.assertIn("range", result)
        self.assertEqual(result["range"]["start_date"], "2025-01-10")


class TestGmailServiceBuilderWithExplicitClass(unittest.TestCase):
    """Tests for GmailServiceBuilder.build with an explicit service_cls (line 63+)."""

    def test_build_passes_custom_service_cls(self):
        from calendars.pipeline_base import GmailAuth, GmailServiceBuilder

        custom_svc = MagicMock()
        auth = GmailAuth(profile=None, credentials=None, token=None, cache_dir=None)
        with patch(
            "calendars.pipeline_base._build_gmail_service", return_value="fake_svc"
        ) as mock_build:
            result = GmailServiceBuilder.build(auth, service_cls=custom_svc)
        mock_build.assert_called_once_with(
            profile=None,
            cache_dir=None,
            credentials_path=None,
            token_path=None,
            service_cls=custom_svc,
        )
        self.assertEqual(result, "fake_svc")

    def test_build_uses_default_gmail_service_when_no_cls(self):
        from calendars.gmail_service import GmailService
        from calendars.pipeline_base import GmailAuth, GmailServiceBuilder

        auth = GmailAuth(profile=None, credentials=None, token=None, cache_dir=None)
        with patch(
            "calendars.pipeline_base._build_gmail_service", return_value="svc"
        ) as mock_build:
            GmailServiceBuilder.build(auth)
        _, kwargs = mock_build.call_args
        self.assertEqual(kwargs["service_cls"], GmailService)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
