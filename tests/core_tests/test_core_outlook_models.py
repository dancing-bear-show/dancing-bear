"""Unit tests for core.outlook.models dataclasses."""

from typing import Any
from unittest import TestCase
from unittest import main as unittest_main

from core.outlook.models import (
    CalendarRef,
    DateRange,
    EventCreationParams,
    EventSettingsPatch,
    ListCalendarViewRequest,
    ListEventsRequest,
    RecurringEventCreationParams,
    ReminderSettings,
    UpdateEventReminderRequest,
)


class TestListEventsRequest(TestCase):
    """Tests for ListEventsRequest dataclass."""

    def test_required_fields(self):
        req = ListEventsRequest(start_iso="2025-01-01T00:00:00", end_iso="2025-01-31T23:59:59")
        self.assertEqual(req.start_iso, "2025-01-01T00:00:00")
        self.assertEqual(req.end_iso, "2025-01-31T23:59:59")

    def test_default_values(self):
        req = ListEventsRequest(start_iso="2025-01-01T00:00:00", end_iso="2025-01-31T23:59:59")
        self.assertIsNone(req.calendar_id)
        self.assertIsNone(req.calendar_name)
        self.assertIsNone(req.subject_filter)
        self.assertEqual(req.top, 50)

    def test_optional_fields(self):
        req = ListEventsRequest(
            start_iso="2025-01-01T00:00:00",
            end_iso="2025-01-31T23:59:59",
            calendar_id="cal-123",
            calendar_name="Work",
            subject_filter="Meeting",
            top=100,
        )
        self.assertEqual(req.calendar_id, "cal-123")
        self.assertEqual(req.calendar_name, "Work")
        self.assertEqual(req.subject_filter, "Meeting")
        self.assertEqual(req.top, 100)


class TestUpdateEventReminderRequest(TestCase):
    """Tests for UpdateEventReminderRequest dataclass."""

    def test_required_fields(self):
        req = UpdateEventReminderRequest(event_id="evt-123", is_on=True)
        self.assertEqual(req.event_id, "evt-123")
        self.assertTrue(req.is_on)

    def test_default_values(self):
        req = UpdateEventReminderRequest(event_id="evt-123", is_on=False)
        self.assertIsNone(req.calendar_id)
        self.assertIsNone(req.calendar_name)
        self.assertIsNone(req.minutes_before_start)

    def test_optional_fields(self):
        req = UpdateEventReminderRequest(
            event_id="evt-123",
            is_on=True,
            calendar_id="cal-456",
            calendar_name="Personal",
            minutes_before_start=15,
        )
        self.assertEqual(req.calendar_id, "cal-456")
        self.assertEqual(req.calendar_name, "Personal")
        self.assertEqual(req.minutes_before_start, 15)

    def test_reminder_off_without_minutes(self):
        req = UpdateEventReminderRequest(event_id="evt-123", is_on=False)
        self.assertFalse(req.is_on)
        self.assertIsNone(req.minutes_before_start)


class TestListCalendarViewRequest(TestCase):
    """Tests for ListCalendarViewRequest dataclass."""

    def test_required_fields(self):
        req = ListCalendarViewRequest(
            start_iso="2025-01-01T00:00:00", end_iso="2025-01-31T23:59:59"
        )
        self.assertEqual(req.start_iso, "2025-01-01T00:00:00")
        self.assertEqual(req.end_iso, "2025-01-31T23:59:59")

    def test_default_values(self):
        req = ListCalendarViewRequest(
            start_iso="2025-01-01T00:00:00", end_iso="2025-01-31T23:59:59"
        )
        self.assertIsNone(req.calendar_id)
        self.assertEqual(
            req.select, "subject,start,end,seriesMasterId,type,createdDateTime,location"
        )
        self.assertEqual(req.top, 200)

    def test_optional_fields(self):
        req = ListCalendarViewRequest(
            start_iso="2025-01-01T00:00:00",
            end_iso="2025-01-31T23:59:59",
            calendar_id="cal-789",
            select="subject,start",
            top=50,
        )
        self.assertEqual(req.calendar_id, "cal-789")
        self.assertEqual(req.select, "subject,start")
        self.assertEqual(req.top, 50)

    def test_larger_page_size_than_list_events(self):
        """ListCalendarViewRequest should have larger default page size for bulk operations."""
        view_req = ListCalendarViewRequest(
            start_iso="2025-01-01T00:00:00", end_iso="2025-01-31T23:59:59"
        )
        events_req = ListEventsRequest(
            start_iso="2025-01-01T00:00:00", end_iso="2025-01-31T23:59:59"
        )
        self.assertGreater(view_req.top, events_req.top)


class TestEventCreationParams(TestCase):
    """Tests for EventCreationParams dataclass."""

    def test_required_fields(self):
        params = EventCreationParams(
            subject="Meeting",
            start_iso="2025-01-15T10:00:00",
            end_iso="2025-01-15T11:00:00",
        )
        self.assertEqual(params.subject, "Meeting")
        self.assertEqual(params.start_iso, "2025-01-15T10:00:00")
        self.assertEqual(params.end_iso, "2025-01-15T11:00:00")

    def test_default_values(self):
        params = EventCreationParams(
            subject="Meeting",
            start_iso="2025-01-15T10:00:00",
            end_iso="2025-01-15T11:00:00",
        )
        self.assertIsNone(params.calendar_id)
        self.assertIsNone(params.calendar_name)
        self.assertIsNone(params.tz)
        self.assertIsNone(params.body_html)
        self.assertFalse(params.all_day)
        self.assertIsNone(params.location)
        self.assertFalse(params.no_reminder)
        self.assertIsNone(params.reminder_minutes)


class TestRecurringEventCreationParams(TestCase):
    """Tests for RecurringEventCreationParams dataclass."""

    def test_required_fields(self):
        params = RecurringEventCreationParams(
            subject="Weekly Standup",
            start_time="09:00",
            end_time="09:30",
            repeat="weekly",
        )
        self.assertEqual(params.subject, "Weekly Standup")
        self.assertEqual(params.start_time, "09:00")
        self.assertEqual(params.end_time, "09:30")
        self.assertEqual(params.repeat, "weekly")

    def test_default_interval(self):
        params = RecurringEventCreationParams(
            subject="Daily Sync",
            start_time="10:00",
            end_time="10:15",
            repeat="daily",
        )
        self.assertEqual(params.interval, 1)


class TestEventSettingsPatch(TestCase):
    """Tests for EventSettingsPatch dataclass."""

    def test_required_fields(self):
        patch = EventSettingsPatch(event_id="evt-999")
        self.assertEqual(patch.event_id, "evt-999")

    def test_all_fields_optional_except_event_id(self):
        patch = EventSettingsPatch(event_id="evt-999")
        self.assertIsNone(patch.calendar_id)
        self.assertIsNone(patch.calendar_name)
        self.assertIsNone(patch.categories)
        self.assertIsNone(patch.show_as)
        self.assertIsNone(patch.sensitivity)
        self.assertIsNone(patch.is_reminder_on)
        self.assertIsNone(patch.reminder_minutes)

    def test_patch_with_reminder_settings(self):
        patch = EventSettingsPatch(
            event_id="evt-999",
            is_reminder_on=True,
            reminder_minutes=30,
        )
        self.assertTrue(patch.is_reminder_on)
        self.assertEqual(patch.reminder_minutes, 30)


class TestListEventsRequestLegacyEdges(TestCase):
    """Edge branches of ListEventsRequest.__post_init__ legacy conversion."""

    def test_only_start_iso_leaves_date_range_unset(self):
        partial = ListEventsRequest(start_iso="2025-01-01T00:00:00")
        full = ListEventsRequest(start_iso="2025-01-01T00:00:00", end_iso="2025-01-31T00:00:00")
        self.assertIsNone(partial.date_range)
        self.assertEqual(
            full.date_range,
            DateRange(start_iso="2025-01-01T00:00:00", end_iso="2025-01-31T00:00:00"),
        )

    def test_only_end_iso_leaves_date_range_unset(self):
        req = ListEventsRequest(end_iso="2025-01-31T00:00:00")
        self.assertIsNone(req.date_range)

    def test_explicit_date_range_not_overwritten_by_legacy(self):
        explicit = DateRange(start_iso="2025-02-01T00:00:00", end_iso="2025-02-28T00:00:00")
        req = ListEventsRequest(
            date_range=explicit, start_iso="2025-01-01T00:00:00", end_iso="2025-01-31T00:00:00"
        )
        self.assertIs(req.date_range, explicit)

    def test_explicit_calendar_ref_not_overwritten_by_legacy(self):
        ref = CalendarRef(calendar_id="new")
        req = ListEventsRequest(calendar_ref=ref, calendar_id="old", calendar_name="Old")
        self.assertIs(req.calendar_ref, ref)

    def test_no_calendar_fields_leaves_calendar_ref_unset(self):
        self.assertIsNone(ListEventsRequest().calendar_ref)
        self.assertEqual(
            ListEventsRequest(calendar_name="Work").calendar_ref,
            CalendarRef(calendar_id=None, calendar_name="Work"),
        )


class TestUpdateEventReminderRequestLegacyEdges(TestCase):
    """Edge branches of UpdateEventReminderRequest.__post_init__."""

    def test_no_calendar_fields_leaves_calendar_ref_unset(self):
        self.assertIsNone(UpdateEventReminderRequest(event_id="e", is_on=True).calendar_ref)
        self.assertEqual(
            UpdateEventReminderRequest(event_id="e", is_on=True, calendar_id="c").calendar_ref,
            CalendarRef(calendar_id="c"),
        )

    def test_explicit_calendar_ref_not_overwritten_by_legacy(self):
        ref = CalendarRef(calendar_id="new")
        req = UpdateEventReminderRequest(
            event_id="e", is_on=True, calendar_ref=ref, calendar_id="old"
        )
        self.assertIs(req.calendar_ref, ref)


class TestListCalendarViewRequestLegacyEdges(TestCase):
    """Edge branches of ListCalendarViewRequest.__post_init__."""

    def test_only_start_iso_leaves_date_range_unset(self):
        partial = ListCalendarViewRequest(start_iso="2025-01-01T00:00:00")
        full = ListCalendarViewRequest(
            start_iso="2025-01-01T00:00:00", end_iso="2025-01-31T00:00:00"
        )
        self.assertIsNone(partial.date_range)
        self.assertEqual(
            full.date_range,
            DateRange(start_iso="2025-01-01T00:00:00", end_iso="2025-01-31T00:00:00"),
        )

    def test_explicit_date_range_not_overwritten_by_legacy(self):
        explicit = DateRange(start_iso="2025-02-01T00:00:00", end_iso="2025-02-28T00:00:00")
        req = ListCalendarViewRequest(
            date_range=explicit, start_iso="2025-01-01T00:00:00", end_iso="2025-01-31T00:00:00"
        )
        self.assertIs(req.date_range, explicit)

    def test_calendar_id_builds_ref_and_absent_leaves_unset(self):
        self.assertIsNone(ListCalendarViewRequest().calendar_ref)
        self.assertEqual(
            ListCalendarViewRequest(calendar_id="c").calendar_ref, CalendarRef(calendar_id="c")
        )

    def test_explicit_calendar_ref_not_overwritten_by_legacy(self):
        ref = CalendarRef(calendar_id="new")
        req = ListCalendarViewRequest(calendar_ref=ref, calendar_id="old")
        self.assertIs(req.calendar_ref, ref)


class TestEventCreationParamsLegacyEdges(TestCase):
    """Edge branches of EventCreationParams.__post_init__."""

    ARGS: dict[str, Any] = {
        "subject": "M",
        "start_iso": "2025-01-15T10:00:00",
        "end_iso": "2025-01-15T11:00:00",
    }

    def test_no_legacy_fields_leaves_ref_and_reminder_unset(self):
        params = EventCreationParams(**self.ARGS)
        self.assertIsNone(params.calendar_ref)
        self.assertIsNone(params.reminder)

    def test_legacy_fields_build_ref_and_reminder(self):
        params = EventCreationParams(
            **self.ARGS, calendar_name="Work", no_reminder=True, reminder_minutes=10
        )
        self.assertEqual(params.calendar_ref, CalendarRef(calendar_id=None, calendar_name="Work"))
        self.assertEqual(params.reminder, ReminderSettings(no_reminder=True, reminder_minutes=10))

    def test_explicit_ref_and_reminder_not_overwritten_by_legacy(self):
        ref = CalendarRef(calendar_id="new")
        reminder = ReminderSettings(reminder_minutes=5)
        params = EventCreationParams(
            **self.ARGS,
            calendar_ref=ref,
            reminder=reminder,
            calendar_id="old",
            reminder_minutes=99,
        )
        self.assertIs(params.calendar_ref, ref)
        self.assertIs(params.reminder, reminder)


class TestRecurringEventCreationParamsLegacyEdges(TestCase):
    """Edge branches of RecurringEventCreationParams.__post_init__."""

    ARGS: dict[str, Any] = {
        "subject": "S",
        "start_time": "09:00",
        "end_time": "09:30",
        "repeat": "daily",
    }

    def test_no_legacy_fields_leaves_ref_and_reminder_unset(self):
        params = RecurringEventCreationParams(**self.ARGS)
        self.assertIsNone(params.calendar_ref)
        self.assertIsNone(params.reminder)

    def test_legacy_fields_build_ref_and_reminder(self):
        params = RecurringEventCreationParams(**self.ARGS, calendar_id="c", reminder_minutes=15)
        self.assertEqual(params.calendar_ref, CalendarRef(calendar_id="c"))
        self.assertEqual(params.reminder, ReminderSettings(no_reminder=False, reminder_minutes=15))

    def test_explicit_ref_and_reminder_not_overwritten_by_legacy(self):
        ref = CalendarRef(calendar_id="new")
        reminder = ReminderSettings(no_reminder=True)
        params = RecurringEventCreationParams(
            **self.ARGS, calendar_ref=ref, reminder=reminder, calendar_id="old", reminder_minutes=99
        )
        self.assertIs(params.calendar_ref, ref)
        self.assertIs(params.reminder, reminder)


class TestEventSettingsPatchLegacyEdges(TestCase):
    """Edge branches of EventSettingsPatch.__post_init__."""

    def test_no_calendar_fields_leaves_calendar_ref_unset(self):
        self.assertIsNone(EventSettingsPatch(event_id="e").calendar_ref)
        self.assertEqual(
            EventSettingsPatch(event_id="e", calendar_name="Work").calendar_ref,
            CalendarRef(calendar_id=None, calendar_name="Work"),
        )

    def test_explicit_calendar_ref_not_overwritten_by_legacy(self):
        ref = CalendarRef(calendar_id="new")
        patch = EventSettingsPatch(event_id="e", calendar_ref=ref, calendar_id="old")
        self.assertIs(patch.calendar_ref, ref)


if __name__ == "__main__":
    unittest_main()
