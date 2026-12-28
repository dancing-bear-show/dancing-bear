"""Tests for whatsapp.timewindow and the Apple-epoch converters in whatsapp.search.

Every parse rule is probed both ways: the accepted form yields the window, and
its look-alike is rejected with a UsageError (exit code 2) rather than being
read as "no filter".
"""

from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta, timezone

from core.cli_errors import ExitCode, UsageError
from tests.whatsapp_tests.fixtures import apple_ts
from whatsapp.search import apple_from_datetime, datetime_from_apple
from whatsapp.timewindow import TimeWindow, parse_time_window

NOW = datetime(2024, 1, 10, 12, 0, 0, tzinfo=UTC)


class TestParseTimeWindowAccepted(unittest.TestCase):
    def test_open_window_has_no_bounds(self):
        window = parse_time_window(None, None, now=NOW)
        self.assertIsInstance(window, TimeWindow)
        self.assertIsNone(window.start)
        self.assertIsNone(window.end)
        self.assertEqual(window.since_iso, "")
        self.assertEqual(window.until_iso, "")

    def test_date_only_since_is_start_of_day_utc(self):
        window = parse_time_window("2024-01-01", None, now=NOW)
        self.assertEqual(window.start, apple_ts(2024, 1, 1))
        self.assertIsNone(window.end)
        self.assertTrue(window.since_iso.startswith("2024-01-01T00:00:00"))

    def test_date_only_until_is_end_of_day_exclusive(self):
        """until=2024-01-31 includes all of Jan 31: the bound is Feb 1 00:00 UTC."""
        window = parse_time_window("2024-01-01", "2024-01-31", now=NOW)
        self.assertEqual(window.end, apple_ts(2024, 2, 1))
        self.assertNotEqual(window.end, apple_ts(2024, 1, 31))

    def test_datetime_until_is_exclusive_bound_as_given(self):
        window = parse_time_window("2024-01-01", "2024-01-31T12:30:00Z", now=NOW)
        self.assertEqual(window.end, apple_ts(2024, 1, 31, 12, 30))

    def test_relative_since_uses_injected_now(self):
        window = parse_time_window("7d", None, now=NOW)
        self.assertEqual(window.start, apple_ts(2024, 1, 3, 12, 0))

    def test_relative_hours_and_weeks(self):
        self.assertEqual(parse_time_window("6h", None, now=NOW).start, apple_ts(2024, 1, 10, 6, 0))
        self.assertEqual(parse_time_window("1w", None, now=NOW).start, apple_ts(2024, 1, 3, 12, 0))

    def test_relative_until_is_now_minus_window(self):
        window = parse_time_window("30d", "1d", now=NOW)
        self.assertEqual(window.start, apple_ts(2023, 12, 11, 12, 0))
        self.assertEqual(window.end, apple_ts(2024, 1, 9, 12, 0))

    def test_fractional_seconds_survive_serialization(self):
        """Fails if the ISO text drops the fraction: the worker would rebuild a different window."""
        window = parse_time_window("2024-01-01T12:00:00.500Z", "2024-01-01T12:00:00.900Z", now=NOW)
        self.assertEqual(window.since_iso, "2024-01-01T12:00:00.500000Z")
        self.assertEqual(window.until_iso, "2024-01-01T12:00:00.900000Z")
        self.assertNotEqual(window.since_iso, window.until_iso)

    def test_whole_second_bounds_stay_in_second_form(self):
        window = parse_time_window("2024-01-01T12:00:00Z", None, now=NOW)
        self.assertEqual(window.since_iso, "2024-01-01T12:00:00Z")

    def test_naive_datetime_treated_as_utc(self):
        naive = parse_time_window("2024-01-01T08:00:00", None, now=NOW)
        explicit = parse_time_window("2024-01-01T08:00:00Z", None, now=NOW)
        self.assertEqual(naive.start, explicit.start)
        self.assertEqual(naive.start, apple_ts(2024, 1, 1, 8, 0))

    def test_offset_datetime_converted_to_utc(self):
        window = parse_time_window("2024-01-01T08:00:00+02:00", None, now=NOW)
        self.assertEqual(window.start, apple_ts(2024, 1, 1, 6, 0))

    def test_require_since_satisfied(self):
        window = parse_time_window("2024-01-01", None, now=NOW, require_since=True)
        self.assertEqual(window.start, apple_ts(2024, 1, 1))


class TestParseTimeWindowRejected(unittest.TestCase):
    def assertUsageError(self, since, until, **kwargs):
        with self.assertRaises(UsageError) as ctx:
            parse_time_window(since, until, now=NOW, **kwargs)
        self.assertEqual(ctx.exception.code, ExitCode.USAGE)
        self.assertEqual(int(ctx.exception.code), 2)
        return ctx.exception

    def test_garbage_since(self):
        self.assertUsageError("not-a-date", None)

    def test_garbage_until(self):
        self.assertUsageError("2024-01-01", "tomorrowish")

    def test_out_of_range_relative_is_usage_error(self):
        err = self.assertUsageError("99999999999d", None)
        self.assertIn("out of range", str(err))

    def test_until_at_max_date_is_usage_error(self):
        err = self.assertUsageError("2024-01-01", "9999-12-31")
        self.assertIn("out of range", str(err))

    def test_offset_at_datetime_minimum_is_usage_error_not_overflow(self):
        """Fails if OverflowError from UTC conversion escapes as a generic error."""
        for since in ("0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59-05:00"):
            with self.subTest(since=since):
                err = self.assertUsageError(since, None)
                self.assertIn("out of range", str(err))

    def test_bare_integer_rejected(self):
        self.assertUsageError("5", None)

    def test_eight_digit_basic_iso_rejected_as_ambiguous(self):
        """20240101 would parse via fromisoformat on 3.11; the all-digit rule wins."""
        self.assertUsageError("20240101", None)

    def test_eight_digit_until_rejected(self):
        self.assertUsageError("2024-01-01", "20240131")

    def test_minutes_unit_rejected(self):
        """3m could mean three months; core.date_utils would read it as minutes."""
        self.assertUsageError("3m", None)

    def test_seconds_unit_rejected(self):
        self.assertUsageError("30s", None)

    def test_inverted_range_rejected(self):
        self.assertUsageError("2024-02-01", "2024-01-01")

    def test_empty_range_rejected(self):
        self.assertUsageError("2024-01-01T00:00:00Z", "2024-01-01T00:00:00Z")

    def test_date_only_until_equal_to_since_day_is_a_valid_day(self):
        """Counterpart of the empty-range case: same date-only day spans 24h."""
        window = parse_time_window("2024-01-01", "2024-01-01", now=NOW)
        self.assertEqual(window.end - window.start, 86400.0)

    def test_require_since_without_since(self):
        self.assertUsageError(None, None, require_since=True)

    def test_require_since_blank_since(self):
        self.assertUsageError("   ", None, require_since=True)

    def test_without_require_since_none_is_fine(self):
        self.assertIsNone(parse_time_window(None, "2024-01-31", now=NOW).start)


class TestTimeWindowSql(unittest.TestCase):
    def test_open_window_has_no_conditions(self):
        self.assertEqual(
            parse_time_window(None, None, now=NOW).sql_conditions("m.ZMESSAGEDATE"), ([], [])
        )

    def test_start_inclusive_end_exclusive(self):
        window = parse_time_window("2024-01-01", "2024-01-31T00:00:00Z", now=NOW)
        conditions, params = window.sql_conditions("m.ZMESSAGEDATE")
        self.assertEqual(params, [apple_ts(2024, 1, 1), apple_ts(2024, 1, 31)])
        self.assertEqual(len(conditions), 2)
        self.assertIn("m.ZMESSAGEDATE >= ?", conditions[0])
        self.assertIn("m.ZMESSAGEDATE < ?", conditions[1])

    def test_only_since_gives_one_condition(self):
        conditions, params = parse_time_window("2024-01-01", None, now=NOW).sql_conditions("c")
        self.assertEqual(len(conditions), 1)
        self.assertEqual(params, [apple_ts(2024, 1, 1)])

    def test_only_until_gives_one_condition(self):
        conditions, params = parse_time_window(None, "2024-01-31", now=NOW).sql_conditions("c")
        self.assertEqual(len(conditions), 1)
        self.assertIn("<", conditions[0])
        self.assertEqual(params, [apple_ts(2024, 2, 1)])


class TestTimeWindowLabel(unittest.TestCase):
    def test_open_window_label(self):
        self.assertEqual(parse_time_window(None, None, now=NOW).label(), "all_all")

    def test_bounded_label_carries_full_utc_instants(self):
        window = parse_time_window("2024-01-01", "2024-02-01T00:00:00Z", now=NOW)
        self.assertEqual(window.label(), "20240101T000000Z_20240201T000000Z")

    def test_half_open_label_uses_all(self):
        self.assertEqual(
            parse_time_window("2024-01-01", None, now=NOW).label(), "20240101T000000Z_all"
        )
        self.assertEqual(
            parse_time_window(None, "2024-02-01T00:00:00Z", now=NOW).label(),
            "all_20240201T000000Z",
        )

    def test_same_dates_different_times_have_different_labels(self):
        """Fails if the label drops time of day: two windows would share an export filename."""
        morning = parse_time_window("2024-01-01T00:00:00Z", "2024-01-02T00:00:00Z", now=NOW)
        evening = parse_time_window("2024-01-01T12:00:00Z", "2024-01-02T12:00:00Z", now=NOW)
        self.assertNotEqual(morning.label(), evening.label())

    def test_relative_bound_label_is_whole_seconds_but_the_bound_is_exact(self):
        """Fails if a relative --since names a new file per microsecond."""
        now = datetime(2024, 3, 5, 14, 30, 15, 123456, tzinfo=UTC)
        window = parse_time_window("7d", None, now=now)
        self.assertEqual(window.label(), "20240227T143015Z_all")
        self.assertEqual(window.since_iso, "2024-02-27T14:30:15.123456Z")
        self.assertEqual(window.start, apple_from_datetime(now - timedelta(days=7)))

    def test_relative_until_label_is_whole_seconds(self):
        now = datetime(2024, 3, 5, 14, 30, 15, 123456, tzinfo=UTC)
        self.assertEqual(
            parse_time_window("2024-01-01", "1h", now=now).label(),
            "20240101T000000Z_20240305T133015Z",
        )

    def test_absolute_fractional_bound_label_keeps_its_fraction(self):
        window = parse_time_window("2024-01-01T00:00:00.5Z", None, now=NOW)
        self.assertEqual(window.label(), "20240101T000000.500000Z_all")

    def test_label_is_filename_safe(self):
        window = parse_time_window("2024-01-01T00:00:00.5+05:00", None, now=NOW)
        label = window.label()
        self.assertRegex(label, r"^[0-9A-Za-z._]+$")


class TestAppleEpochConverters(unittest.TestCase):
    def test_known_instant(self):
        dt = datetime(2001, 1, 1, tzinfo=UTC)
        self.assertEqual(apple_from_datetime(dt), 0.0)
        self.assertEqual(datetime_from_apple(0.0), dt)

    def test_round_trip(self):
        dt = datetime(2024, 3, 5, 14, 30, 15, tzinfo=UTC)
        self.assertEqual(datetime_from_apple(apple_from_datetime(dt)), dt)

    def test_result_is_utc_aware(self):
        converted = datetime_from_apple(apple_ts(2024, 1, 1))
        self.assertEqual(converted.utcoffset(), timedelta(0))

    def test_non_utc_input_converted(self):
        plus_two = datetime(2024, 1, 1, 2, 0, tzinfo=timezone(timedelta(hours=2)))
        self.assertEqual(apple_from_datetime(plus_two), apple_ts(2024, 1, 1, 0, 0))

    def test_agrees_with_fixture_helper(self):
        self.assertEqual(
            apple_from_datetime(datetime(2024, 1, 31, 7, 45, tzinfo=UTC)),
            apple_ts(2024, 1, 31, 7, 45),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
