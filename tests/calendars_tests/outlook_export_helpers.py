"""Shared fake-service builders and fixtures for the Outlook export-plan tests."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

# ---------------------------------------------------------------------------
# Fake service helpers
# ---------------------------------------------------------------------------


def _make_singleinstance(subject: str, start_dt: str, end_dt: str, tz: str) -> dict[str, Any]:
    return {
        "type": "singleInstance",
        "subject": subject,
        "start": {"dateTime": start_dt, "timeZone": tz},
        "end": {"dateTime": end_dt, "timeZone": tz},
        "location": {},
    }


def _make_allday(subject: str, date: str) -> dict[str, Any]:
    return {
        "type": "singleInstance",
        "subject": subject,
        "start": {"date": date},
        "end": {"date": date},
        "location": {},
    }


def _make_occurrence(subject: str, master_id: str) -> dict[str, Any]:
    return {
        "type": "occurrence",
        "subject": subject,
        "seriesMasterId": master_id,
        "start": {"dateTime": "2026-01-06T18:00:00", "timeZone": "America/Toronto"},
        "end": {"dateTime": "2026-01-06T19:00:00", "timeZone": "America/Toronto"},
        "location": {},
    }


def _make_weekly_master(
    subject: str,
    days_of_week: list[str],
    interval: int,
    start_date: str,
    end_date: str,
    tz: str,
) -> dict[str, Any]:
    return {
        "type": "seriesMaster",
        "subject": subject,
        "start": {"dateTime": f"{start_date}T18:00:00", "timeZone": tz},
        "end": {"dateTime": f"{start_date}T19:00:00", "timeZone": tz},
        "location": {},
        "recurrence": {
            "pattern": {
                "type": "weekly",
                "daysOfWeek": days_of_week,
                "interval": interval,
            },
            "range": {
                "type": "endDate",
                "startDate": start_date,
                "endDate": end_date,
            },
        },
    }


def _make_unsupported_master(subject: str, pattern_type: str) -> dict[str, Any]:
    return {
        "type": "seriesMaster",
        "subject": subject,
        "start": {"dateTime": "2026-01-06T10:00:00", "timeZone": "America/Toronto"},
        "end": {"dateTime": "2026-01-06T11:00:00", "timeZone": "America/Toronto"},
        "location": {},
        "recurrence": {
            "pattern": {
                "type": pattern_type,
                "interval": 1,
            },
            "range": {
                "type": "noEnd",
                "startDate": "2026-01-06",
            },
        },
    }


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

DOCTOR_ONEOFF = _make_singleinstance(
    subject="Doctor",
    start_dt="2026-03-10T09:00:00",
    end_dt="2026-03-10T10:00:00",
    tz="America/Toronto",
)

SWIM_OCCURRENCE = _make_occurrence("Swim", "master-weekly-1")

HOLIDAY_ALLDAY = _make_allday("Holiday", "2026-05-18")

UNSUPPORTED_OCCURRENCE = {
    "type": "occurrence",
    "subject": "Monthly standup",
    "seriesMasterId": "master-monthly-1",
    "start": {"dateTime": "2026-01-06T10:00:00", "timeZone": "America/Toronto"},
    "end": {"dateTime": "2026-01-06T11:00:00", "timeZone": "America/Toronto"},
    "location": {},
}

SWIM_MASTER = _make_weekly_master(
    subject="Swim",
    days_of_week=["monday", "wednesday"],
    interval=1,
    start_date="2026-01-06",
    end_date="2026-06-30",
    tz="America/Toronto",
)

MONTHLY_MASTER = _make_unsupported_master("Monthly standup", "relativeMonthly")

# Map master IDs to master objects
_MASTERS = {
    "master-weekly-1": SWIM_MASTER,
    "master-monthly-1": MONTHLY_MASTER,
}


def _make_fake_service(events: list[dict[str, Any]]) -> MagicMock:
    """Build a fake Outlook service that returns the given events and mocked masters."""
    svc = MagicMock()
    svc.list_events_in_range.return_value = events
    svc.get_mailbox_timezone.return_value = "America/Toronto"

    def _get_event(event_id: str):
        return _MASTERS.get(event_id)

    svc.get_event.side_effect = _get_event
    return svc
