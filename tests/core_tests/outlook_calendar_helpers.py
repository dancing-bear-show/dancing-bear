"""Shared fixtures and fake client for the core/outlook/calendar.py tests."""

from __future__ import annotations

from core.outlook.calendar import OutlookCalendarMixin

CALENDAR_WORK = {"id": "cal1", "name": "Work"}
CALENDAR_PERSONAL = {"id": "cal2", "name": "Personal"}
CALENDARS_DEFAULT = [CALENDAR_WORK]
CALENDARS_MULTIPLE = [CALENDAR_WORK, CALENDAR_PERSONAL]


class FakeClient(OutlookCalendarMixin):
    """Fake client for testing mixin methods."""

    def __init__(self, calendars=None, timezone=None):
        self._calendars = calendars or []
        self._timezone = timezone

    def _headers(self):
        return {"Authorization": "Bearer fake-token"}

    def get_mailbox_timezone(self):
        return self._timezone

    def list_calendars(self):
        """Override to return mock calendars without network calls."""
        return self._calendars
