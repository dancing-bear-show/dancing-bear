"""Tests for the Outlook verify, add, dedup, remove, reminders, and settings pipeline processors and producers."""

import datetime as _dt
import io
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock

from calendars.outlook_pipelines.add import (
    OutlookAddProcessor,
    OutlookAddProducer,
    OutlookAddRequest,
    OutlookAddRequestConsumer,
)
from calendars.outlook_pipelines.dedup import (
    OutlookDedupProcessor,
    OutlookDedupProducer,
    OutlookDedupRequest,
    OutlookDedupRequestConsumer,
)
from calendars.outlook_pipelines.reminders import (
    OutlookRemindersProcessor,
    OutlookRemindersProducer,
    OutlookRemindersRequest,
    OutlookRemindersRequestConsumer,
)
from calendars.outlook_pipelines.remove import (
    OutlookRemoveProcessor,
    OutlookRemoveProducer,
    OutlookRemoveRequest,
    OutlookRemoveRequestConsumer,
)
from calendars.outlook_pipelines.settings import (
    OutlookSettingsProcessor,
    OutlookSettingsProducer,
    OutlookSettingsRequest,
    OutlookSettingsRequestConsumer,
)
from calendars.outlook_pipelines.verify import (
    OutlookVerifyProcessor,
    OutlookVerifyProducer,
    OutlookVerifyRequest,
    OutlookVerifyRequestConsumer,
    OutlookVerifyResult,
)
from core.pipeline import ResultEnvelope
from tests.calendars_tests.fixtures import make_occurrence as _make_occurrence  # noqa: E402
from tests.fixtures import write_yaml


class CalendarPipelineTests(TestCase):
    def test_outlook_verify_processor(self):
        cfg = {
            "events": [
                {
                    "subject": "Swim",
                    "repeat": "weekly",
                    "byday": ["MO"],
                    "start_time": "17:00",
                    "end_time": "17:30",
                    "range": {"start_date": "2025-01-01", "until": "2025-03-01"},
                }
            ]
        }
        with tempfile.NamedTemporaryFile("w+", delete=False, suffix=".yaml") as tf:
            import yaml

            yaml.safe_dump(cfg, tf)
            tf_path = Path(tf.name)
        svc = MagicMock()
        svc.list_events_in_range.return_value = [
            {
                "subject": "Swim",
                "start": {"dateTime": "2025-01-06T17:00:00"},
                "end": {"dateTime": "2025-01-06T17:30:00"},
                "type": "singleInstance",
            }
        ]
        request = OutlookVerifyRequest(config_path=tf_path, calendar=None, service=svc)
        env = OutlookVerifyProcessor().process(OutlookVerifyRequestConsumer(request).consume())
        self.assertTrue(env.ok())
        self.assertEqual(env.payload.duplicates, 1)

    def test_outlook_verify_producer_prints_logs(self):
        buf = io.StringIO()
        payload = OutlookVerifyResult(logs=["log1"], total=1, duplicates=1, missing=0)
        env = ResultEnvelope(status="success", payload=payload)
        with redirect_stdout(buf):
            OutlookVerifyProducer().produce(env)
        self.assertIn("log1", buf.getvalue())

    def test_outlook_add_processor_and_producer(self):
        cfg = {
            "events": [
                {"subject": "Meet", "start": "2025-01-01T10:00:00", "end": "2025-01-01T11:00:00"},
                {
                    "subject": "Series",
                    "repeat": "weekly",
                    "byday": ["MO"],
                    "start_time": "10:00",
                    "end_time": "11:00",
                    "range": {"start_date": "2025-01-01", "until": "2025-02-01"},
                },
            ]
        }
        with tempfile.NamedTemporaryFile("w+", delete=False, suffix=".yaml") as tf:
            import yaml

            yaml.safe_dump(cfg, tf)
            tf_path = Path(tf.name)
        svc = MagicMock()
        svc.create_event.return_value = {"id": "1"}
        svc.create_recurring_event.return_value = {"id": "2"}
        request = OutlookAddRequest(
            config_path=tf_path,
            dry_run=False,
            force_no_reminder=False,
            service=svc,
        )
        env = OutlookAddProcessor().process(OutlookAddRequestConsumer(request).consume())
        self.assertTrue(env.ok())
        self.assertEqual(env.payload.created, 2)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookAddProducer().produce(env)
        self.assertIn("Planned 2 events", buf.getvalue())

    def _run_outlook_add(self, events: list[dict]) -> tuple[object, MagicMock]:
        """Run OutlookAddProcessor over events with dry_run off and a mock service."""
        import yaml

        with tempfile.NamedTemporaryFile("w+", delete=False, suffix=".yaml") as tf:
            yaml.safe_dump({"events": events}, tf)
            tf_path = Path(tf.name)
        svc = MagicMock()
        svc.create_event.return_value = {"id": "1"}
        svc.create_recurring_event.return_value = {"id": "2"}
        request = OutlookAddRequest(
            config_path=tf_path,
            dry_run=False,
            force_no_reminder=False,
            service=svc,
        )
        env = OutlookAddProcessor().process(OutlookAddRequestConsumer(request).consume())
        return env, svc

    def test_outlook_add_skips_recurring_with_missing_time_fields(self):
        """A recurring event missing start_time or end_time never reaches the service.

        normalize_event runs every field through _coerce_str first, so by the time
        the guard sees them they are `str` or `None` -- never another type. What the
        guard actually defends against is `None`, which is what an absent or empty
        value normalizes to.
        """
        base = {
            "subject": "Series",
            "repeat": "weekly",
            "byday": ["MO"],
            "start_time": "10:00",
            "end_time": "11:00",
            "range": {"start_date": "2025-01-01", "until": "2025-02-01"},
        }
        cases = [
            ("missing start_time", "start_time"),
            ("missing end_time", "end_time"),
            ("empty start_time", "start_time"),
            ("empty end_time", "end_time"),
        ]
        for label, field in cases:
            with self.subTest(case=label):
                ev = {**base}
                if label.startswith("missing"):
                    ev.pop(field)
                else:
                    ev[field] = ""
                env, svc = self._run_outlook_add([ev])
                self.assertTrue(env.ok())
                self.assertEqual(env.payload.created, 0)
                svc.create_recurring_event.assert_not_called()
                joined = " ".join(env.payload.logs)
                self.assertIn("must be non-empty strings", joined)

    def test_outlook_add_creates_recurring_with_valid_time_fields(self):
        """The same path with valid values still reaches the service."""
        ev = {
            "subject": "Series",
            "repeat": "weekly",
            "byday": ["MO"],
            "start_time": "10:00",
            "end_time": "11:00",
            "range": {"start_date": "2025-01-01", "until": "2025-02-01"},
        }
        env, svc = self._run_outlook_add([ev])
        self.assertTrue(env.ok())
        self.assertEqual(env.payload.created, 1)
        svc.create_recurring_event.assert_called_once()

    def test_outlook_dedup_processor_plan_and_producer(self):
        svc = MagicMock()
        svc.find_calendar_id.return_value = "cal-1"
        svc.list_calendar_view.return_value = [
            _make_occurrence(
                "Soccer",
                "A",
                "2025-01-06T17:00:00+00:00",
                "2025-01-06T17:30:00+00:00",
                "2024-01-01T00:00:00Z",
            ),
            _make_occurrence(
                "Soccer",
                "B",
                "2025-01-13T17:00:00+00:00",
                "2025-01-13T17:30:00+00:00",
                "2024-06-01T00:00:00Z",
            ),
        ]
        request = OutlookDedupRequest(
            service=svc,
            calendar="Family",
            from_date="2025-01-01",
            to_date="2025-02-01",
        )
        env = OutlookDedupProcessor().process(OutlookDedupRequestConsumer(request).consume())
        self.assertTrue(env.ok())
        self.assertEqual(len(env.payload.duplicates), 1)
        dup = env.payload.duplicates[0]
        self.assertEqual(dup.keep, "A")
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookDedupProducer().produce(env)
        text = buf.getvalue()
        self.assertIn("Found 1 duplicate groups", text)
        self.assertIn("Dry plan only", text)

    def test_outlook_dedup_processor_apply(self):
        svc = MagicMock()
        svc.list_calendar_view.return_value = [
            _make_occurrence(
                "Swim",
                "S1",
                "2025-02-03T18:00:00+00:00",
                "2025-02-03T18:30:00+00:00",
                "2024-01-01T00:00:00Z",
            ),
            _make_occurrence(
                "Swim",
                "S2",
                "2025-02-10T18:00:00+00:00",
                "2025-02-10T18:30:00+00:00",
                "2024-03-01T00:00:00Z",
            ),
        ]
        svc.delete_event_by_id.return_value = True
        request = OutlookDedupRequest(
            service=svc,
            apply=True,
            from_date="2025-02-01",
            to_date="2025-02-28",
        )
        env = OutlookDedupProcessor().process(OutlookDedupRequestConsumer(request).consume())
        self.assertTrue(env.ok())
        self.assertTrue(env.payload.apply)
        self.assertEqual(env.payload.deleted, 1)
        svc.delete_event_by_id.assert_called_once_with("S2")
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookDedupProducer().produce(env)
        text = buf.getvalue()
        self.assertIn("Deleted series master S2", text)
        self.assertIn("Deleted 1 duplicate series", text)

    def test_outlook_dedup_processor_handles_graph_error(self):
        svc = MagicMock()
        svc.list_calendar_view.side_effect = RuntimeError("boom")
        request = OutlookDedupRequest(service=svc)
        env = OutlookDedupProcessor().process(OutlookDedupRequestConsumer(request).consume())
        self.assertFalse(env.ok())

    def test_outlook_remove_processor_plan_and_producer(self):
        cfg = {
            "events": [
                {
                    "subject": "Series",
                    "repeat": "weekly",
                    "byday": ["MO"],
                    "start_time": "10:00",
                    "end_time": "11:00",
                    "range": {"start_date": "2025-01-01", "until": "2025-01-31"},
                },
                {"subject": "OneOff", "start": "2025-02-01T12:00:00", "end": "2025-02-01T13:00:00"},
            ]
        }
        cfg_path = write_yaml(cfg)
        svc = MagicMock()
        svc.list_events_in_range.side_effect = [
            [
                {
                    "seriesMasterId": "S1",
                    "start": {"dateTime": "2025-01-06T10:00:00"},
                    "end": {"dateTime": "2025-01-06T11:00:00"},
                },
            ],
            [
                {
                    "id": "E1",
                    "start": {"dateTime": "2025-02-01T12:00:00"},
                    "end": {"dateTime": "2025-02-01T13:00:00"},
                },
            ],
        ]
        request = OutlookRemoveRequest(
            config_path=cfg_path,
            calendar=None,
            subject_only=False,
            apply=False,
            service=svc,
        )
        env = OutlookRemoveProcessor().process(OutlookRemoveRequestConsumer(request).consume())
        self.assertTrue(env.ok())
        self.assertEqual(len(env.payload.plan), 2)
        first = env.payload.plan[0]
        self.assertEqual(first.series_ids, ["S1"])
        second = env.payload.plan[1]
        self.assertEqual(second.event_ids, ["E1"])
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookRemoveProducer().produce(env)
        text = buf.getvalue()
        self.assertIn("Planned deletions:", text)
        self.assertIn("Re-run with --apply", text)

    def test_outlook_remove_processor_apply(self):
        cfg = {
            "events": [
                {
                    "subject": "Series",
                    "repeat": "weekly",
                    "byday": ["MO"],
                    "start_time": "10:00",
                    "end_time": "11:00",
                    "range": {"start_date": "2025-01-01", "until": "2025-01-31"},
                },
            ]
        }
        cfg_path = write_yaml(cfg)
        svc = MagicMock()
        svc.list_events_in_range.return_value = [
            {
                "seriesMasterId": "S1",
                "start": {"dateTime": "2025-01-06T10:00:00"},
                "end": {"dateTime": "2025-01-06T11:00:00"},
            },
        ]
        svc.delete_event_by_id.return_value = True
        request = OutlookRemoveRequest(
            config_path=cfg_path,
            calendar=None,
            subject_only=False,
            apply=True,
            service=svc,
        )
        env = OutlookRemoveProcessor().process(OutlookRemoveRequestConsumer(request).consume())
        self.assertTrue(env.ok())
        self.assertEqual(env.payload.deleted, 1)
        svc.delete_event_by_id.assert_called_once_with("S1")
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookRemoveProducer().produce(env)
        text = buf.getvalue()
        self.assertIn("Deleted series master: S1", text)
        self.assertIn("Deleted 1 items", text)

    def test_outlook_remove_processor_handles_bad_config(self):
        cfg_path = write_yaml({"foo": "bar"})
        svc = MagicMock()
        request = OutlookRemoveRequest(
            config_path=cfg_path,
            calendar=None,
            subject_only=False,
            apply=False,
            service=svc,
        )
        env = OutlookRemoveProcessor().process(OutlookRemoveRequestConsumer(request).consume())
        self.assertFalse(env.ok())

    def test_outlook_reminders_processor_dry_run(self):
        svc = MagicMock()
        svc.get_calendar_id_by_name.return_value = "cal-123"
        svc.list_events_in_range.return_value = [
            {"type": "seriesMaster", "id": "S1"},
            {"type": "occurrence", "id": "O1", "seriesMasterId": "S1"},
            {"type": "singleInstance", "id": "E1"},
        ]
        request = OutlookRemindersRequest(
            service=svc,
            calendar="Family",
            from_date="2025-01-01",
            to_date="2025-02-01",
            dry_run=True,
            all_occurrences=True,
            set_off=True,
            minutes=None,
        )
        env = OutlookRemindersProcessor(today_factory=lambda: _dt.date(2025, 1, 5)).process(
            OutlookRemindersRequestConsumer(request).consume()
        )
        self.assertTrue(env.ok())
        self.assertTrue(env.payload.dry_run)
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookRemindersProducer().produce(env)
        out = buf.getvalue()
        self.assertIn("dry-run", out)
        self.assertIn("Preview complete.", out)
        svc.update_event_reminder.assert_not_called()

    def test_outlook_reminders_processor_apply(self):
        svc = MagicMock()
        svc.get_calendar_id_by_name.return_value = None
        svc.list_events_in_range.return_value = [
            {"type": "seriesMaster", "id": "S1"},
            {"type": "singleInstance", "id": "E1"},
        ]
        request = OutlookRemindersRequest(
            service=svc,
            calendar=None,
            from_date=None,
            to_date=None,
            dry_run=False,
            all_occurrences=False,
            set_off=True,
            minutes=None,
        )
        env = OutlookRemindersProcessor(today_factory=lambda: _dt.date(2025, 1, 5)).process(
            OutlookRemindersRequestConsumer(request).consume()
        )
        self.assertTrue(env.ok())
        self.assertFalse(env.payload.dry_run)
        self.assertEqual(env.payload.updated, 2)
        from calendars.outlook_service import UpdateEventReminderRequest

        svc.update_event_reminder.assert_any_call(
            UpdateEventReminderRequest(
                event_id="S1", calendar_id=None, calendar_name=None, is_on=False
            )
        )
        svc.update_event_reminder.assert_any_call(
            UpdateEventReminderRequest(
                event_id="E1", calendar_id=None, calendar_name=None, is_on=False
            )
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookRemindersProducer().produce(env)
        self.assertIn("Disabled reminders on 2 item(s).", buf.getvalue())

    def test_outlook_reminders_processor_calendar_not_found(self):
        svc = MagicMock()
        svc.get_calendar_id_by_name.return_value = None
        request = OutlookRemindersRequest(
            service=svc,
            calendar="Unknown",
            from_date=None,
            to_date=None,
            dry_run=False,
            all_occurrences=False,
            set_off=True,
            minutes=None,
        )
        env = OutlookRemindersProcessor().process(
            OutlookRemindersRequestConsumer(request).consume()
        )
        self.assertFalse(env.ok())

    def test_outlook_reminders_processor_set_minutes(self):
        svc = MagicMock()
        svc.get_calendar_id_by_name.return_value = "cal-1"
        svc.list_events_in_range.return_value = [
            {"type": "seriesMaster", "id": "S1"},
        ]
        request = OutlookRemindersRequest(
            service=svc,
            calendar="Family",
            from_date="2025-01-01",
            to_date="2025-01-31",
            dry_run=False,
            all_occurrences=False,
            set_off=False,
            minutes=15,
        )
        env = OutlookRemindersProcessor().process(
            OutlookRemindersRequestConsumer(request).consume()
        )
        self.assertTrue(env.ok())
        from calendars.outlook_service import UpdateEventReminderRequest

        svc.update_event_reminder.assert_called_once_with(
            UpdateEventReminderRequest(
                event_id="S1",
                calendar_id="cal-1",
                calendar_name="Family",
                is_on=True,
                minutes_before_start=15,
            )
        )

    def test_outlook_settings_processor_dry_run(self):
        cfg = {
            "settings": {
                "defaults": {"show_as": "busy"},
                "rules": [
                    {
                        "match": {"subject_contains": ["Swim"]},
                        "set": {"categories": ["Kids"], "reminder_minutes": 10},
                    }
                ],
            }
        }
        cfg_path = write_yaml(cfg)
        svc = MagicMock()
        svc.list_events_in_range.return_value = [
            {"id": "E1", "subject": "Swim Practice", "location": {"displayName": "Pool"}},
        ]
        request = OutlookSettingsRequest(
            config_path=cfg_path,
            calendar="Family",
            from_date="2025-01-01",
            to_date="2025-01-31",
            dry_run=True,
            service=svc,
        )
        env = OutlookSettingsProcessor().process(OutlookSettingsRequestConsumer(request).consume())
        self.assertTrue(env.ok())
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookSettingsProducer().produce(env)
        out = buf.getvalue()
        self.assertIn("[dry-run] would update", out)
        self.assertIn("Preview complete. 1 item(s) matched.", out)
        svc.update_event_settings.assert_not_called()

    def test_outlook_settings_processor_apply(self):
        cfg = {
            "defaults": {"categories": ["Default"]},
            "rules": [
                {
                    "match": {"location_contains": ["Arena"]},
                    "set": {"sensitivity": "private", "is_reminder_on": "true"},
                }
            ],
        }
        cfg_path = write_yaml(cfg)
        svc = MagicMock()
        svc.list_events_in_range.return_value = [
            {"id": "E2", "subject": "Hockey", "location": {"displayName": "Community Arena"}},
        ]
        request = OutlookSettingsRequest(
            config_path=cfg_path,
            calendar=None,
            from_date=None,
            to_date=None,
            dry_run=False,
            service=svc,
        )
        env = OutlookSettingsProcessor().process(OutlookSettingsRequestConsumer(request).consume())
        self.assertTrue(env.ok())
        from calendars.outlook_service import EventSettingsPatch

        svc.update_event_settings.assert_called_once_with(
            EventSettingsPatch(
                event_id="E2",
                calendar_name=None,
                categories=["Default"],
                show_as=None,
                sensitivity="private",
                is_reminder_on=True,
                reminder_minutes=None,
            )
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            OutlookSettingsProducer().produce(env)
        self.assertIn("Applied settings to 1 item(s).", buf.getvalue())

    def test_outlook_settings_processor_bad_config(self):
        cfg_path = write_yaml({"settings": {"rules": "nope"}})
        svc = MagicMock()
        request = OutlookSettingsRequest(
            config_path=cfg_path,
            calendar=None,
            from_date=None,
            to_date=None,
            dry_run=False,
            service=svc,
        )
        env = OutlookSettingsProcessor().process(OutlookSettingsRequestConsumer(request).consume())
        self.assertFalse(env.ok())
