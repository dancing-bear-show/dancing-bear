"""Tests for filters pipeline — sweep, prune, add-forward, add-token, rm-token processors."""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from core.cli_output import OutputConfig, OutputWriter
from mail.context import MailContext
from mail.filters.consumers import (
    FiltersAddForwardConsumer,
    FiltersAddTokenConsumer,
    FiltersPruneConsumer,
    FiltersRemoveTokenConsumer,
    FiltersSweepConsumer,
    FiltersSweepRangeConsumer,
)
from mail.filters.processors_sweep import (
    FiltersAddForwardProcessor,
    FiltersAddTokenProcessor,
    FiltersPruneProcessor,
    FiltersRemoveTokenProcessor,
    FiltersSweepProcessor,
    FiltersSweepRangeProcessor,
)
from mail.filters.producers import (
    FiltersAddForwardProducer,
    FiltersAddTokenProducer,
    FiltersPruneProducer,
    FiltersRemoveTokenProducer,
    FiltersSweepProducer,
    FiltersSweepRangeProducer,
)
from tests.mail_tests.fixtures import FakeGmailClient, make_pipeline_client


class FiltersSweepProcessorTests(unittest.TestCase):
    def _make_context(self, data: str, **flags):
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        cfg_path = Path(tmpdir.name) / "filters.yaml"
        cfg_path.write_text(data)
        args = SimpleNamespace(config=str(cfg_path), **flags)
        ctx = MailContext.from_args(args)
        ctx.gmail_client = make_pipeline_client()
        return ctx

    def test_sweep_pipeline_modifies_messages(self):
        ctx = self._make_context(
            """
filters:
  - match:
      from: foo@example.com
    action:
      add:
        - VIP
""",
            days=7,
            only_inbox=True,
            pages=1,
            max_msgs=3,
            batch_size=2,
            dry_run=False,
        )
        consumer = FiltersSweepConsumer(ctx)
        payload = consumer.consume()
        processor = FiltersSweepProcessor()
        envelope = processor.process(payload)
        producer = FiltersSweepProducer(payload.client, payload.producer_config)
        buf = io.StringIO()
        with redirect_stdout(buf):
            producer.produce(envelope)
        self.assertTrue(ctx.gmail_client.modified_batches)
        self.assertIn("Sweep complete. Modified", buf.getvalue())

    def test_sweep_pipeline_dry_run_outputs_summary(self):
        ctx = self._make_context(
            """
filters:
  - match:
      subject: Bar Report
    action:
      remove:
        - VIP
""",
            days=None,
            only_inbox=False,
            pages=2,
            max_msgs=None,
            batch_size=10,
            dry_run=True,
        )
        consumer = FiltersSweepConsumer(ctx)
        payload = consumer.consume()
        processor = FiltersSweepProcessor()
        envelope = processor.process(payload)
        producer = FiltersSweepProducer(payload.client, payload.producer_config)
        buf = io.StringIO()
        with redirect_stdout(buf):
            producer.produce(envelope)
        self.assertFalse(ctx.gmail_client.modified_batches)
        out = buf.getvalue()
        self.assertIn("Query:", out)
        self.assertIn("Sweep complete. Modified", out)

    def test_sweep_range_pipeline_dry_run(self):
        ctx = self._make_context(
            """
filters:
  - match:
      from: foo@example.com
""",
            from_days=0,
            to_days=20,
            step_days=10,
            pages=1,
            max_msgs=5,
            batch_size=2,
            dry_run=True,
        )
        consumer = FiltersSweepRangeConsumer(ctx)
        payload = consumer.consume()
        processor = FiltersSweepRangeProcessor()
        envelope = processor.process(payload)
        producer = FiltersSweepRangeProducer(payload.client, payload.producer_config)
        buf = io.StringIO()
        with redirect_stdout(buf):
            producer.produce(envelope)
        out = buf.getvalue()
        self.assertIn("Window: newer_than:10d older_than:0d", out)
        self.assertIn("Total modified across windows", out)

    def test_sweep_range_pipeline_applies_batches(self):
        ctx = self._make_context(
            """
filters:
  - match:
      from: foo@example.com
""",
            from_days=0,
            to_days=15,
            step_days=5,
            pages=1,
            max_msgs=4,
            batch_size=2,
            dry_run=False,
        )
        consumer = FiltersSweepRangeConsumer(ctx)
        payload = consumer.consume()
        processor = FiltersSweepRangeProcessor()
        envelope = processor.process(payload)
        producer = FiltersSweepRangeProducer(payload.client, payload.producer_config)
        buf = io.StringIO()
        with redirect_stdout(buf):
            producer.produce(envelope)
        self.assertTrue(ctx.gmail_client.modified_batches)
        self.assertIn("Total modified across windows", buf.getvalue())


class FiltersPruneProcessorTests(unittest.TestCase):
    def _make_context(self, *, dry_run: bool):
        args = SimpleNamespace(pages=2, days=None, only_inbox=False, dry_run=dry_run)
        ctx = MailContext.from_args(args)
        ctx.gmail_client = make_pipeline_client()
        return ctx

    def test_prune_dry_run_outputs_plan(self):
        ctx = self._make_context(dry_run=True)
        consumer = FiltersPruneConsumer(ctx)
        payload = consumer.consume()
        processor = FiltersPruneProcessor()
        envelope = processor.process(payload)
        producer = FiltersPruneProducer(payload.client, dry_run=True)
        buf = io.StringIO()
        with redirect_stdout(buf):
            producer.produce(envelope)
        out = buf.getvalue()
        self.assertIn("[dry-run] delete filter id=EXTRA", out)
        self.assertIn("Prune complete. Examined:", out)

    def test_prune_executes_deletions(self):
        ctx = self._make_context(dry_run=False)
        consumer = FiltersPruneConsumer(ctx)
        payload = consumer.consume()
        processor = FiltersPruneProcessor()
        envelope = processor.process(payload)
        producer = FiltersPruneProducer(payload.client, dry_run=False)
        buf = io.StringIO()
        with redirect_stdout(buf):
            producer.produce(envelope)
        out = buf.getvalue()
        self.assertIn("Deleted filter id=EXTRA", out)
        self.assertIn("Prune complete. Examined:", out)
        self.assertIn("EXTRA", ctx.gmail_client.deleted_ids)


class FiltersAddForwardProcessorTests(unittest.TestCase):
    def _make_context(
        self, *, dry_run: bool, require_verified: bool = False, label_prefix: str = "Other"
    ):
        args = SimpleNamespace(
            email="dest@example.com",
            label_prefix=label_prefix,
            dry_run=dry_run,
            require_forward_verified=require_verified,
        )
        ctx = MailContext.from_args(args)
        ctx.gmail_client = make_pipeline_client()
        return ctx

    def test_add_forward_dry_run(self):
        ctx = self._make_context(dry_run=True)
        consumer = FiltersAddForwardConsumer(ctx)
        payload = consumer.consume()
        processor = FiltersAddForwardProcessor()
        envelope = processor.process(payload)
        buf = io.StringIO()
        producer = FiltersAddForwardProducer(
            payload.client, dry_run=True, writer=OutputWriter(OutputConfig(file=buf))
        )
        producer.produce(envelope)
        out = buf.getvalue()
        self.assertIn("[dry-run] update filter id=", out)

    def test_add_forward_requires_verified(self):
        ctx = self._make_context(dry_run=False, require_verified=True)
        consumer = FiltersAddForwardConsumer(ctx)
        payload = consumer.consume()
        processor = FiltersAddForwardProcessor()
        envelope = processor.process(payload)
        self.assertFalse(envelope.ok())
        self.assertEqual(envelope.diagnostics.get("code"), 2)

    def test_add_forward_executes(self):
        ctx = self._make_context(dry_run=False)
        consumer = FiltersAddForwardConsumer(ctx)
        payload = consumer.consume()
        processor = FiltersAddForwardProcessor()
        envelope = processor.process(payload)
        producer = FiltersAddForwardProducer(payload.client, dry_run=False)
        buf = io.StringIO()
        with redirect_stdout(buf):
            producer.produce(envelope)
        out = buf.getvalue()
        self.assertIn("Updated filter id", out)


class FiltersAddTokenProcessorTests(unittest.TestCase):
    def _make_context(self, *, dry_run: bool, tokens: list[str]):
        args = SimpleNamespace(
            label_prefix="Other",
            needle="someone",
            add=tokens,
            dry_run=dry_run,
        )
        ctx = MailContext.from_args(args)
        ctx.gmail_client = make_pipeline_client()
        return ctx

    def test_add_token_dry_run(self):
        ctx = self._make_context(dry_run=True, tokens=["new@example.com"])
        payload = FiltersAddTokenConsumer(ctx).consume()
        envelope = FiltersAddTokenProcessor().process(payload)
        producer = FiltersAddTokenProducer(payload.client, dry_run=True)
        buf = io.StringIO()
        with redirect_stdout(buf):
            producer.produce(envelope)
        self.assertIn("[dry-run] update filter id=", buf.getvalue())

    def test_add_token_executes(self):
        ctx = self._make_context(dry_run=False, tokens=["new@example.com"])
        payload = FiltersAddTokenConsumer(ctx).consume()
        envelope = FiltersAddTokenProcessor().process(payload)
        producer = FiltersAddTokenProducer(payload.client, dry_run=False)
        buf = io.StringIO()
        with redirect_stdout(buf):
            producer.produce(envelope)
        self.assertIn("Updated filter id", buf.getvalue())


class FiltersRemoveTokenProcessorTests(unittest.TestCase):
    def _make_context(self, *, dry_run: bool, tokens: list[str]):
        args = SimpleNamespace(
            label_prefix="Other",
            needle="someone",
            remove=tokens,
            dry_run=dry_run,
        )
        ctx = MailContext.from_args(args)
        ctx.gmail_client = FakeGmailClient(
            labels=[
                {"id": "LBL_VIP", "name": "VIP"},
                {"id": "LBL_OTHER", "name": "Other"},
            ],
            filters=[
                {
                    "id": "EXTRA",
                    "criteria": {"from": "someone@example.com OR hello@example.com"},
                    "action": {"addLabelIds": ["LBL_OTHER"]},
                }
            ],
            verified_forward_addresses={"verified@example.com"},
        )
        return ctx

    def test_remove_token_dry_run(self):
        ctx = self._make_context(dry_run=True, tokens=["someone@example.com"])
        payload = FiltersRemoveTokenConsumer(ctx).consume()
        envelope = FiltersRemoveTokenProcessor().process(payload)
        producer = FiltersRemoveTokenProducer(payload.client, dry_run=True)
        buf = io.StringIO()
        with redirect_stdout(buf):
            producer.produce(envelope)
        self.assertIn("[dry-run] update filter id=", buf.getvalue())

    def test_remove_token_executes(self):
        ctx = self._make_context(dry_run=False, tokens=["someone@example.com"])
        payload = FiltersRemoveTokenConsumer(ctx).consume()
        envelope = FiltersRemoveTokenProcessor().process(payload)
        producer = FiltersRemoveTokenProducer(payload.client, dry_run=False)
        buf = io.StringIO()
        with redirect_stdout(buf):
            producer.produce(envelope)
        self.assertIn("Updated filter id", buf.getvalue())


class SweepAndTokenProducerSadPathTests(unittest.TestCase):
    """Error-path coverage for the sweep/prune/token producers.

    These five had no sad-path tests at all: the command-level tests mock the
    producer out entirely and assert produce() is never called, so nothing
    exercised what these emit on a failed envelope.
    """

    def _capture(self, producer, envelope) -> str:
        buf = io.StringIO()
        producer._writer = OutputWriter(OutputConfig(file=buf))
        producer.produce(envelope)
        return buf.getvalue()

    def _client(self):
        return make_pipeline_client()

    def _sweep_config(self):
        from mail.filters.producers_sweep import SweepProducerConfig

        return SweepProducerConfig(pages=1, batch_size=10, max_msgs=None, dry_run=True)

    def _cases(self):
        cfg = self._sweep_config()
        client = self._client()
        return [
            (FiltersSweepProducer(client, cfg), "filters sweep failed."),
            (FiltersSweepRangeProducer(client, cfg), "filters sweep-range failed."),
            (FiltersPruneProducer(client, dry_run=True), "filters prune failed."),
            (FiltersAddTokenProducer(client, dry_run=True), "filters add-from-token failed."),
            (FiltersRemoveTokenProducer(client, dry_run=True), "filters rm-from-token failed."),
        ]

    def test_fallback_message_on_error_without_diagnostics(self):
        from core.pipeline import ResultEnvelope

        for producer, expected in self._cases():
            with self.subTest(producer=type(producer).__name__):
                out = self._capture(producer, ResultEnvelope(status="error", diagnostics={}))
                self.assertIn(expected, out.lower())

    def test_fallback_message_when_ok_but_payload_missing(self):
        from core.pipeline import ResultEnvelope

        for producer, expected in self._cases():
            with self.subTest(producer=type(producer).__name__):
                out = self._capture(producer, ResultEnvelope(status="success", payload=None))
                self.assertIn(expected, out.lower())

    def test_diagnostics_message_wins_over_fallback(self):
        from core.pipeline import ResultEnvelope

        for producer, fallback in self._cases():
            with self.subTest(producer=type(producer).__name__):
                out = self._capture(
                    producer,
                    ResultEnvelope(status="error", diagnostics={"message": "quota exceeded"}),
                )
                self.assertIn("quota exceeded", out)
                self.assertNotIn(fallback, out.lower())

    def test_error_key_diagnostics_also_win(self):
        """Several mail processors write "error" rather than "message"."""
        from core.pipeline import ResultEnvelope

        for producer, fallback in self._cases():
            with self.subTest(producer=type(producer).__name__):
                out = self._capture(
                    producer,
                    ResultEnvelope(status="error", diagnostics={"error": "token revoked"}),
                )
                self.assertIn("token revoked", out)
                self.assertNotIn(fallback, out.lower())


def _token_payload(cls, filters, tokens, *, needle="someone", prefix="Other"):
    from mail.filters.consumers import FiltersAddTokenPayload, FiltersRemoveTokenPayload

    assert cls in (FiltersAddTokenPayload, FiltersRemoveTokenPayload)
    return cls(
        filters=filters,
        id_to_name={"LBL_OTHER": "Other", "LBL_VIP": "VIP"},
        label_prefix=prefix,
        needle=needle,
        tokens=tokens,
        dry_run=False,
        client=FakeGmailClient(),
    )


def _token_filter(from_clause: str, label_id: str = "LBL_OTHER") -> dict:
    return {
        "id": "F1",
        "criteria": {"from": from_clause},
        "action": {"addLabelIds": [label_id]},
    }


class TokenProcessorEdgeTests(unittest.TestCase):
    def test_add_token_already_present_case_insensitive_yields_no_update(self):
        from mail.filters.consumers import FiltersAddTokenPayload

        flt = [_token_filter("Someone@Example.com OR b@example.com")]
        skipped = FiltersAddTokenProcessor().process(
            _token_payload(FiltersAddTokenPayload, flt, ["SOMEONE@example.com"])
        )
        self.assertTrue(skipped.ok())
        self.assertEqual(skipped.payload.updates, [])
        added = FiltersAddTokenProcessor().process(
            _token_payload(FiltersAddTokenPayload, flt, ["new@example.com"])
        )
        self.assertEqual(
            added.payload.updates[0].new_from,
            "Someone@Example.com OR b@example.com OR new@example.com",
        )

    def test_add_token_skips_filters_outside_label_prefix_or_needle(self):
        from mail.filters.consumers import FiltersAddTokenPayload

        flts = [
            _token_filter("someone@example.com", label_id="LBL_VIP"),
            _token_filter("other@example.com"),
            _token_filter("someone@example.com"),
        ]
        envelope = FiltersAddTokenProcessor().process(
            _token_payload(FiltersAddTokenPayload, flts, ["new@example.com"])
        )
        self.assertEqual(len(envelope.payload.updates), 1)
        self.assertIs(envelope.payload.updates[0].filter_obj, flts[2])

    def test_remove_token_leaving_nothing_yields_no_update(self):
        from mail.filters.consumers import FiltersRemoveTokenPayload

        sole = [_token_filter("someone@example.com")]
        skipped = FiltersRemoveTokenProcessor().process(
            _token_payload(FiltersRemoveTokenPayload, sole, ["someone@example.com"])
        )
        self.assertEqual(skipped.payload.updates, [])
        two = [_token_filter("someone@example.com OR b@example.com")]
        kept = FiltersRemoveTokenProcessor().process(
            _token_payload(FiltersRemoveTokenPayload, two, ["someone@example.com"])
        )
        self.assertEqual(kept.payload.updates[0].new_from, "b@example.com")

    def test_remove_token_absent_from_clause_yields_no_update(self):
        from mail.filters.consumers import FiltersRemoveTokenPayload

        flt = [_token_filter("someone@example.com OR b@example.com")]
        skipped = FiltersRemoveTokenProcessor().process(
            _token_payload(FiltersRemoveTokenPayload, flt, ["zzz@example.com"])
        )
        self.assertEqual(skipped.payload.updates, [])

    def test_remove_token_skips_filters_outside_label_prefix(self):
        from mail.filters.consumers import FiltersRemoveTokenPayload

        flts = [
            _token_filter("someone@example.com OR b@example.com", label_id="LBL_VIP"),
            _token_filter("someone@example.com OR b@example.com"),
        ]
        envelope = FiltersRemoveTokenProcessor().process(
            _token_payload(FiltersRemoveTokenPayload, flts, ["someone@example.com"])
        )
        self.assertEqual(len(envelope.payload.updates), 1)
        self.assertIs(envelope.payload.updates[0].filter_obj, flts[1])


class SweepRangeAndPruneProcessorEdgeTests(unittest.TestCase):
    def _range_payload(self, from_days: int, to_days: int, step_days: int):
        from mail.filters.consumers import FiltersSweepRangePayload
        from mail.filters.producers_sweep import SweepProducerConfig

        return FiltersSweepRangePayload(
            filters=[{"match": {"from": "foo@example.com"}}],
            from_days=from_days,
            to_days=to_days,
            step_days=step_days,
            producer_config=SweepProducerConfig(pages=1, batch_size=1, max_msgs=None),
            client=make_pipeline_client(),
        )

    def test_sweep_range_with_from_not_below_to_yields_no_windows(self):
        empty = FiltersSweepRangeProcessor().process(self._range_payload(20, 20, 5))
        self.assertTrue(empty.ok())
        self.assertEqual(empty.payload.windows, [])
        full = FiltersSweepRangeProcessor().process(self._range_payload(0, 20, 5))
        self.assertEqual(len(full.payload.windows), 4)

    def test_sweep_range_last_window_is_clamped_to_to_days(self):
        envelope = FiltersSweepRangeProcessor().process(self._range_payload(0, 15, 10))
        labels = [w.label for w in envelope.payload.windows]
        self.assertEqual(
            labels,
            ["newer_than:10d older_than:0d", "newer_than:15d older_than:10d"],
        )

    def test_sweep_processor_spec_without_match_or_action_uses_empty_query(self):
        from mail.filters.consumers import FiltersSweepPayload
        from mail.filters.processors_sweep import SweepConfig
        from mail.filters.producers_sweep import SweepProducerConfig

        payload = FiltersSweepPayload(
            filters=[{}],
            sweep_config=SweepConfig(),
            producer_config=SweepProducerConfig(pages=1, batch_size=1, max_msgs=None),
            client=make_pipeline_client(),
        )
        envelope = FiltersSweepProcessor().process(payload)
        instr = envelope.payload.instructions[0]
        self.assertEqual((instr.query, instr.add_label_ids, instr.remove_label_ids), ("", [], []))

    def test_prune_marks_only_zero_match_filters_empty(self):
        from mail.filters.consumers import FiltersPrunePayload

        payload = FiltersPrunePayload(
            filters=[
                {"id": "HIT", "criteria": {"from": "foo@example.com"}},
                {"id": "MISS", "criteria": {"from": "nobody@example.com"}},
                {"id": "NOCRIT"},
            ],
            days=None,
            only_inbox=False,
            pages=1,
            dry_run=False,
            client=make_pipeline_client(),
        )
        envelope = FiltersPruneProcessor().process(payload)
        flags = {c.filter_obj["id"]: c.is_empty for c in envelope.payload.candidates}
        self.assertEqual(flags, {"HIT": False, "MISS": True, "NOCRIT": True})


class ProducerFailureHandlingTests(unittest.TestCase):
    def _writer(self):
        buf = io.StringIO()
        return buf, OutputWriter(OutputConfig(file=buf))

    def _token_envelope(self, fid):
        from core.pipeline import ResultEnvelope
        from mail.filters.processors_sweep import FiltersAddTokenResult, FilterTokenUpdate

        filter_obj = {"id": fid} if fid else {}
        update = FilterTokenUpdate(
            filter_obj=filter_obj,
            criteria={"from": "a@example.com OR b@example.com"},
            action={"addLabelIds": ["LBL_OTHER"]},
            new_from="a@example.com OR b@example.com",
            old_from="a@example.com",
        )
        return ResultEnvelope(status="success", payload=FiltersAddTokenResult(updates=[update]))

    def test_token_producer_reports_create_failure_and_keeps_original_filter(self):
        client = FakeGmailClient()
        buf, writer = self._writer()
        with mock.patch.object(client, "create_filter", side_effect=RuntimeError("boom")):
            FiltersAddTokenProducer(client, writer=writer).produce(self._token_envelope("F1"))
        out = buf.getvalue()
        self.assertIn("Error: Failed to update filter id=F1: boom", out)
        self.assertIn("Updated 0 filters.", out)
        self.assertEqual(client.deleted_filter_ids, [])
        ok_buf, ok_writer = self._writer()
        FiltersAddTokenProducer(client, writer=ok_writer).produce(self._token_envelope("F1"))
        self.assertIn("Updated 1 filters.", ok_buf.getvalue())
        self.assertEqual(client.deleted_filter_ids, ["F1"])

    def test_token_producer_without_filter_id_creates_but_does_not_delete(self):
        client = FakeGmailClient()
        buf, writer = self._writer()
        FiltersRemoveTokenProducer(client, writer=writer).produce(self._token_envelope(None))
        self.assertEqual(len(client.created_filters), 1)
        self.assertEqual(client.deleted_filter_ids, [])
        self.assertIn("Updated 1 filters.", buf.getvalue())

    def test_prune_producer_warns_when_delete_keeps_failing(self):
        from core.pipeline import ResultEnvelope
        from mail.filters.processors_sweep import FilterPruneCandidate, FiltersPruneResult

        client = FakeGmailClient()
        buf, writer = self._writer()
        cand = FilterPruneCandidate(filter_obj={"id": "F9"}, query="q", is_empty=True)
        envelope = ResultEnvelope(status="success", payload=FiltersPruneResult(candidates=[cand]))
        with (
            mock.patch.object(client, "delete_filter", side_effect=RuntimeError("denied")) as dele,
            mock.patch("mail.utils.batch.time.sleep"),
        ):
            FiltersPruneProducer(client, writer=writer).produce(envelope)
        out = buf.getvalue()
        self.assertEqual(dele.call_count, 3)
        self.assertIn("Warning: failed to delete filter id=F9: denied", out)
        self.assertIn("Prune complete. Examined: 1 Deleted: 0", out)
        self.assertNotIn("Deleted filter id=F9", out)

    def test_prune_producer_skips_nonempty_and_idless_candidates(self):
        from core.pipeline import ResultEnvelope
        from mail.filters.processors_sweep import FilterPruneCandidate, FiltersPruneResult

        client = FakeGmailClient()
        buf, writer = self._writer()
        cands = [
            FilterPruneCandidate(filter_obj={"id": "KEEP"}, query="q", is_empty=False),
            FilterPruneCandidate(filter_obj={}, query="q", is_empty=True),
            FilterPruneCandidate(filter_obj={"id": "GONE"}, query="q", is_empty=True),
        ]
        envelope = ResultEnvelope(status="success", payload=FiltersPruneResult(candidates=cands))
        FiltersPruneProducer(client, writer=writer).produce(envelope)
        self.assertEqual(client.deleted_filter_ids, ["GONE"])
        self.assertIn("Prune complete. Examined: 3 Deleted: 1", buf.getvalue())

    def test_sweep_producers_dry_run_show_empty_marker_for_blank_query(self):
        from core.pipeline import ResultEnvelope
        from mail.filters.processors_sweep import (
            FiltersSweepInstruction,
            FiltersSweepRangeResult,
            FiltersSweepResult,
            FiltersSweepWindowResult,
        )
        from mail.filters.producers_sweep import SweepProducerConfig

        cfg = SweepProducerConfig(pages=1, batch_size=1, max_msgs=None, dry_run=True)
        blank = FiltersSweepInstruction(query="", add_label_ids=[], remove_label_ids=[])
        named = FiltersSweepInstruction(
            query="foo@example.com", add_label_ids=[], remove_label_ids=[]
        )
        buf, writer = self._writer()
        FiltersSweepProducer(make_pipeline_client(), cfg, writer=writer).produce(
            ResultEnvelope(status="success", payload=FiltersSweepResult([blank, named]))
        )
        out = buf.getvalue()
        self.assertIn("Query: (empty) => 0 messages", out)
        self.assertIn("Query: foo@example.com => 5 messages", out)
        rbuf, rwriter = self._writer()
        window = FiltersSweepWindowResult(label="w", instructions=[blank])
        FiltersSweepRangeProducer(make_pipeline_client(), cfg, writer=rwriter).produce(
            ResultEnvelope(status="success", payload=FiltersSweepRangeResult([window]))
        )
        self.assertIn("| (empty)", rbuf.getvalue())

    def test_add_forward_producer_failed_envelope_prints_fallback_message(self):
        from core.pipeline import ResultEnvelope

        buf, writer = self._writer()
        FiltersAddForwardProducer(FakeGmailClient(), writer=writer).produce(
            ResultEnvelope(status="error", diagnostics={})
        )
        self.assertIn("Filters add-forward failed.", buf.getvalue())

    def test_add_forward_producer_reports_create_failure_and_empty_updates(self):
        from core.pipeline import ResultEnvelope
        from mail.filters.processors_sweep import FilterForwardUpdate, FiltersAddForwardResult

        client = FakeGmailClient()
        update = FilterForwardUpdate(
            filter_obj={"id": "F1"},
            criteria={"from": "a@example.com"},
            action={},
            label_prefix="Other",
        )
        buf, writer = self._writer()
        with mock.patch.object(client, "create_filter", side_effect=RuntimeError("boom")):
            FiltersAddForwardProducer(client, writer=writer).produce(
                ResultEnvelope(
                    status="success",
                    payload=FiltersAddForwardResult(updates=[update], destination="d@example.com"),
                )
            )
        self.assertIn("Error: Failed to update filter id=F1: boom", buf.getvalue())
        self.assertIn("Updated 0 filters.", buf.getvalue())
        self.assertEqual(client.deleted_filter_ids, [])
        ebuf, ewriter = self._writer()
        FiltersAddForwardProducer(client, writer=ewriter).produce(
            ResultEnvelope(
                status="success",
                payload=FiltersAddForwardResult(updates=[], destination="d@example.com"),
            )
        )
        self.assertIn("No matching filters found for given label prefix.", ebuf.getvalue())


if __name__ == "__main__":
    unittest.main()
