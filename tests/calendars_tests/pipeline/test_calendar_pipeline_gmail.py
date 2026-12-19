"""Tests for the Gmail scan, mail-list, receipts, and sweep-top pipeline processors and producers."""

import io
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock

from calendars.gmail_pipeline_mail_list import (
    GmailMailListProcessor,
    GmailMailListProducer,
    GmailMailListRequest,
    GmailMailListRequestConsumer,
)
from calendars.gmail_pipeline_receipts import (
    GmailReceiptsProcessor,
    GmailReceiptsRequest,
    GmailReceiptsRequestConsumer,
    GmailScanProducer,
    GmailScanResult,
)
from calendars.gmail_pipeline_scan_classes import (
    GmailScanClassesProcessor,
    GmailScanClassesProducer,
    GmailScanClassesRequest,
    GmailScanClassesRequestConsumer,
)
from calendars.gmail_pipeline_sweep_top import (
    GmailSweepTopProcessor,
    GmailSweepTopProducer,
    GmailSweepTopRequest,
    GmailSweepTopRequestConsumer,
)
from calendars.pipeline_base import GmailAuth
from core.pipeline import ResultEnvelope


class CalendarPipelineTests(TestCase):
    def _make_service(self, texts):
        svc = MagicMock()
        svc.list_message_ids.return_value = list(texts.keys())
        svc.query_and_list_ids.return_value = list(texts.keys())
        svc.get_message_text.side_effect = lambda mid: texts[mid]
        return svc

    def test_receipts_processor_success(self):
        sample = {
            "m1": """Enrollment in Swim Kids 3
Meeting Dates: From January 1, 2025 to March 1, 2025
Each Monday from 5:00 pm to 5:30 pm
Location: Elgin West""",
        }
        svc = self._make_service(sample)
        request = GmailReceiptsRequest(
            auth=GmailAuth(None, None, None, None),
            query=None,
            from_text="richmondhill.ca",
            days=365,
            pages=1,
            page_size=10,
            calendar="Activities",
            out_path=Path("plan.yaml"),
        )
        processor = GmailReceiptsProcessor(service_builder=lambda _auth: svc)
        env = processor.process(GmailReceiptsRequestConsumer(request).consume())
        self.assertTrue(env.ok())
        self.assertEqual(len(env.payload.document["events"]), 1)

    def test_scan_classes_processor_and_producer(self):
        text = """Student: Bruce Sherwin
Schedule: lesson
Location: Elgin West
Monday from 5:00 pm to 5:30 pm"""
        svc = self._make_service({"m1": text})
        auth = GmailAuth(None, None, None, None)
        request = GmailScanClassesRequest(
            auth=auth,
            query=None,
            from_text="active rh",
            days=60,
            pages=1,
            page_size=10,
            inbox_only=False,
            calendar="Activities",
            out_path=None,
        )
        processor = GmailScanClassesProcessor(service_builder=lambda _auth: svc)
        env = processor.process(GmailScanClassesRequestConsumer(request).consume())
        self.assertTrue(env.ok())
        self.assertEqual(len(env.payload.events), 1)
        buf = io.StringIO()
        with redirect_stdout(buf):
            GmailScanClassesProducer().produce(env)
        self.assertIn("Found 1", buf.getvalue())

    def test_scan_classes_producer_writes_yaml(self):
        text = """Student: Bruce Sherwin
Schedule: lesson
Location: Elgin West
Tuesday from 6:00 pm to 6:30 pm"""
        svc = self._make_service({"m1": text})
        auth = GmailAuth(None, None, None, None)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "plan.yaml"
            request = GmailScanClassesRequest(
                auth=auth,
                query=None,
                from_text=None,
                days=30,
                pages=1,
                page_size=10,
                inbox_only=True,
                calendar=None,
                out_path=out,
            )
            processor = GmailScanClassesProcessor(service_builder=lambda _auth: svc)
            env = processor.process(GmailScanClassesRequestConsumer(request).consume())
            self.assertTrue(env.ok())
            buf = io.StringIO()
            with redirect_stdout(buf):
                GmailScanClassesProducer().produce(env)
            self.assertTrue(out.exists())

    def test_scan_classes_handles_auth_error(self):
        request = GmailScanClassesRequest(
            auth=GmailAuth(None, None, None, None),
            query=None,
            from_text=None,
            days=30,
            pages=1,
            page_size=10,
            inbox_only=False,
            calendar=None,
            out_path=None,
        )
        processor = GmailScanClassesProcessor(
            service_builder=lambda _auth: (_ for _ in ()).throw(RuntimeError("boom"))
        )
        env = processor.process(GmailScanClassesRequestConsumer(request).consume())
        self.assertFalse(env.ok())

    def test_mail_list_processor_and_producer(self):
        svc = MagicMock()
        svc.query_and_list_ids.return_value = ["m1"]
        svc.get_message_text.return_value = "Hello\nSecond line"
        request = GmailMailListRequest(
            auth=GmailAuth(None, None, None, None),
            query=None,
            from_text="alerts",
            days=7,
            pages=1,
            page_size=5,
            inbox_only=True,
        )
        processor = GmailMailListProcessor(service_builder=lambda _auth: svc)
        env = processor.process(GmailMailListRequestConsumer(request).consume())
        self.assertTrue(env.ok())
        buf = io.StringIO()
        with redirect_stdout(buf):
            GmailMailListProducer().produce(env)
        self.assertIn("Listed 1 Gmail message", buf.getvalue())

    def test_mail_list_handles_list_error(self):
        request = GmailMailListRequest(
            auth=GmailAuth(None, None, None, None),
            query=None,
            from_text=None,
            days=7,
            pages=1,
            page_size=5,
            inbox_only=False,
        )
        svc = MagicMock()
        svc.query_and_list_ids.side_effect = RuntimeError("boom")
        processor = GmailMailListProcessor(service_builder=lambda _auth: svc)
        env = processor.process(GmailMailListRequestConsumer(request).consume())
        self.assertFalse(env.ok())

    def test_sweep_top_processor_and_producer(self):
        svc = MagicMock()
        svc.query_and_list_ids.return_value = ["m1", "m2"]
        svc.get_message.side_effect = [
            {"payload": {"headers": [{"name": "From", "value": "User <u@example.com>"}]}},
            {"from": "foo@example.com"},
        ]
        request = GmailSweepTopRequest(
            auth=GmailAuth(None, None, None, None),
            query=None,
            from_text="",
            days=10,
            pages=1,
            page_size=10,
            inbox_only=True,
            top=5,
            out_path=None,
        )
        processor = GmailSweepTopProcessor(service_builder=lambda _auth: svc)
        env = processor.process(GmailSweepTopRequestConsumer(request).consume())
        self.assertTrue(env.ok())
        buf = io.StringIO()
        with redirect_stdout(buf):
            GmailSweepTopProducer().produce(env)
        self.assertIn("Top 2 sender", buf.getvalue())

    def test_sweep_top_handles_list_error(self):
        request = GmailSweepTopRequest(
            auth=GmailAuth(None, None, None, None),
            query=None,
            from_text=None,
            days=10,
            pages=1,
            page_size=10,
            inbox_only=False,
            top=5,
            out_path=None,
        )
        svc = MagicMock()
        svc.query_and_list_ids.side_effect = RuntimeError("boom")
        processor = GmailSweepTopProcessor(service_builder=lambda _auth: svc)
        env = processor.process(GmailSweepTopRequestConsumer(request).consume())
        self.assertFalse(env.ok())

    def test_receipts_processor_handles_auth_error(self):
        request = GmailReceiptsRequest(
            auth=GmailAuth(None, None, None, None),
            query=None,
            from_text=None,
            days=30,
            pages=1,
            page_size=10,
            calendar=None,
            out_path=Path("plan.yaml"),
        )
        processor = GmailReceiptsProcessor(
            service_builder=lambda _auth: (_ for _ in ()).throw(RuntimeError("boom"))
        )
        env = processor.process(GmailReceiptsRequestConsumer(request).consume())
        self.assertFalse(env.ok())
        self.assertIn("boom", env.diagnostics["message"])

    def test_plan_producer_writes_yaml(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "plan.yaml"
            payload = GmailScanResult(document={"events": []}, out_path=out_path)
            env = ResultEnvelope(status="success", payload=payload)
            buf = io.StringIO()
            with redirect_stdout(buf):
                GmailScanProducer().produce(env)
            self.assertTrue(out_path.exists())
            self.assertIn("Wrote 0 events", buf.getvalue())
