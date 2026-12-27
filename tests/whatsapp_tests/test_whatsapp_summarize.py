"""Tests for whatsapp.summarize: stats, payload contract, prompt, enqueue seams, run_summarize.

Synthetic database only. The Ollama probe and the queue write are exercised
through their definition sites (worker.qwen.ollama.ollama_available and
worker.queue_ops.enqueue), because summarize.py imports them lazily at call
time. No network and no real queue: the queue root is isolated per test.
"""

from __future__ import annotations

import io
import json
import os
import sqlite3
import stat
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

from core.cli_errors import CLIError, NotFoundError
from core.fileutil import file_sha256
from tests.fixtures import TempDirMixin
from tests.whatsapp_tests.fixtures import (
    SAMPLE_ALICE_ID,
    SAMPLE_ALICE_NAME,
    SAMPLE_QUIET_NAME,
    apple_ts,
    build_sample_db,
    create_chat_db,
    insert_message,
    insert_session,
)
from tests.worker_tests.helpers import QueueRootIsolationMixin
from whatsapp.search import open_readonly
from whatsapp.summarize import (
    DEFAULT_MAX_MESSAGES,
    MAX_ACTIVITY_DAYS,
    PROMPT_CHAR_CAP,
    TOP_PARTICIPANTS,
    ChatStats,
    ChatSummarizePayload,
    DayCount,
    ParticipantCount,
    PromptBundle,
    SummarizeOutcome,
    SummarizeRequest,
    build_prompt,
    compute_stats,
    enqueue_summary_job,
    ollama_is_up,
    run_summarize,
    summary_path,
    write_summary,
)
from whatsapp.threads import ChatRef, load_messages, message_where
from whatsapp.timewindow import parse_time_window
from worker import queue_ops
from worker.qwen.contract import DEFAULT_MODEL_TAG, QwenGuardError

NOW = datetime(2024, 1, 20, 12, 0, 0, tzinfo=UTC)
OPEN_WINDOW = parse_time_window(None, None, now=NOW)
ALICE = ChatRef(chat_id=SAMPLE_ALICE_ID, name=SAMPLE_ALICE_NAME)
MESSAGE_TEXTS = ("hello from alice", "reply from me", "see you, bye")
PAYLOAD_KEYS = {
    "db_path",
    "chat_id",
    "since",
    "until",
    "model",
    "max_messages",
    "ollama_endpoint",
}
ENDPOINT = "http://localhost:11434"
OLLAMA_PATH = "worker.qwen.ollama.ollama_available"
ENQUEUE_PATH = "worker.queue_ops.enqueue"


def make_payload(db: str, **overrides) -> ChatSummarizePayload:
    fields: dict[str, Any] = {
        "db_path": db,
        "chat_id": SAMPLE_ALICE_ID,
        "since": "2024-01-01T00:00:00Z",
        "until": "",
        "model": "qwen-test:1b",
        "max_messages": DEFAULT_MAX_MESSAGES,
        "ollama_endpoint": ENDPOINT,
    }
    return ChatSummarizePayload(**{**fields, **overrides})


class SummarizeCase(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.db = os.path.join(self.tmpdir, "ChatStorage.sqlite")
        build_sample_db(self.db)

    def stats(self, chat: ChatRef = ALICE, window=OPEN_WINDOW) -> ChatStats:
        with open_readonly(self.db) as conn:
            return compute_stats(conn, chat, window)


class TestStatsMatchTranscript(SummarizeCase):
    """compute_stats and load_messages share threads.message_where."""

    def _add_media_only_rows(self) -> None:
        conn = sqlite3.connect(self.db)
        try:
            insert_message(conn, 901, SAMPLE_ALICE_ID, None, 0, apple_ts(2024, 1, 2, 9))
            insert_message(conn, 902, SAMPLE_ALICE_ID, None, 1, apple_ts(2024, 1, 5, 9))
            conn.commit()
        finally:
            conn.close()

    def _both(self, window) -> tuple[int, int]:
        with open_readonly(self.db) as conn:
            rows, _ = load_messages(conn, ALICE, window, 1000)
            return compute_stats(conn, ALICE, window).messages, len(rows)

    def test_counts_agree_with_media_only_rows_in_open_window(self):
        self._add_media_only_rows()
        stats_count, transcript_count = self._both(OPEN_WINDOW)
        self.assertEqual(transcript_count, len(MESSAGE_TEXTS))
        self.assertEqual(stats_count, transcript_count)

    def test_counts_agree_in_bounded_window(self):
        self._add_media_only_rows()
        window = parse_time_window("2024-01-02", "2024-01-03", now=NOW)
        stats_count, transcript_count = self._both(window)
        self.assertGreater(transcript_count, 0)
        self.assertLess(transcript_count, len(MESSAGE_TEXTS))
        self.assertEqual(stats_count, transcript_count)

    def test_where_excludes_null_text_and_binds_chat_first(self):
        where, params = message_where(ALICE, OPEN_WINDOW)
        self.assertIn("m.ZTEXT IS NOT NULL", where)
        self.assertEqual(params[0], SAMPLE_ALICE_ID)


class TestConstants(unittest.TestCase):
    def test_caps(self):
        self.assertEqual(DEFAULT_MAX_MESSAGES, 2000)
        self.assertEqual(PROMPT_CHAR_CAP, 40000)
        self.assertEqual(TOP_PARTICIPANTS, 5)
        self.assertEqual(MAX_ACTIVITY_DAYS, 366)


class TestComputeStats(SummarizeCase):
    def test_counts_and_range(self):
        stats = self.stats()
        self.assertIsInstance(stats, ChatStats)
        self.assertEqual(stats.chat_id, SAMPLE_ALICE_ID)
        self.assertEqual(stats.chat, SAMPLE_ALICE_NAME)
        self.assertEqual(stats.messages, 3)
        self.assertEqual(stats.sent_by_me, 1)
        self.assertEqual(stats.received, 2)
        self.assertEqual(stats.first_message, "2024-01-01T10:00:00Z")
        self.assertEqual(stats.last_message, "2024-01-03T10:00:00Z")

    def test_participants_ranked_by_message_count(self):
        stats = self.stats()
        self.assertEqual(
            stats.participants,
            (ParticipantCount(SAMPLE_ALICE_NAME, 2), ParticipantCount("me", 1)),
        )

    def test_activity_by_utc_day(self):
        stats = self.stats()
        self.assertEqual(
            {d.day: d.messages for d in stats.activity_by_day},
            {"2024-01-01": 1, "2024-01-02": 1, "2024-01-03": 1},
        )
        self.assertTrue(all(isinstance(d, DayCount) for d in stats.activity_by_day))
        self.assertEqual(stats.activity_days_omitted, 0)

    def test_day_bucket_is_utc_not_local(self):
        """23:30 UTC and 00:30 UTC fall on different UTC days regardless of local zone."""
        conn = sqlite3.connect(self.db)
        try:
            insert_message(conn, 120, SAMPLE_ALICE_ID, "late", 0, apple_ts(2024, 2, 1, 23, 30))
            insert_message(conn, 121, SAMPLE_ALICE_ID, "early", 0, apple_ts(2024, 2, 2, 0, 30))
            conn.commit()
        finally:
            conn.close()
        days = {d.day: d.messages for d in self.stats().activity_by_day}
        self.assertEqual(days["2024-02-01"], 1)
        self.assertEqual(days["2024-02-02"], 1)

    def test_window_bounds_counts(self):
        window = parse_time_window("2024-01-02", "2024-01-02", now=NOW)
        stats = self.stats(window=window)
        self.assertEqual(stats.messages, 1)
        self.assertEqual(stats.sent_by_me, 1)
        self.assertEqual(stats.received, 0)
        self.assertEqual(stats.since, window.since_iso)
        self.assertEqual(stats.until, window.until_iso)

    def test_empty_chat(self):
        stats = self.stats(ChatRef(2, SAMPLE_QUIET_NAME))
        self.assertEqual(stats.messages, 0)
        self.assertEqual(stats.participants, ())
        self.assertEqual(stats.activity_by_day, ())
        self.assertEqual(stats.first_message, "")
        self.assertEqual(stats.last_message, "")

    def test_activity_days_capped_and_omitted_reported(self):
        db = os.path.join(self.tmpdir, "long.sqlite")
        create_chat_db(db)
        total_days = MAX_ACTIVITY_DAYS + 4
        base = datetime(2023, 1, 1, 12, tzinfo=UTC)
        conn = sqlite3.connect(db)
        try:
            insert_session(conn, 1, SAMPLE_ALICE_NAME)
            for i in range(total_days):
                when = base + timedelta(days=i)
                insert_message(
                    conn, i + 1, 1, f"m{i}", i % 2, apple_ts(when.year, when.month, when.day, 12)
                )
            conn.commit()
        finally:
            conn.close()
        with open_readonly(db) as ro:
            stats = compute_stats(ro, ALICE, OPEN_WINDOW)
        self.assertEqual(stats.messages, total_days)
        self.assertEqual(len(stats.activity_by_day), MAX_ACTIVITY_DAYS)
        self.assertEqual(stats.activity_days_omitted, 4)
        days = {d.day for d in stats.activity_by_day}
        newest = (base + timedelta(days=total_days - 1)).strftime("%Y-%m-%d")
        oldest = base.strftime("%Y-%m-%d")
        self.assertIn(newest, days)
        self.assertNotIn(oldest, days)


class TestChatSummarizePayload(SummarizeCase):
    def test_round_trip(self):
        payload = make_payload(self.db, until="2024-02-01T00:00:00Z")
        data = payload.to_payload()
        self.assertEqual(set(data), PAYLOAD_KEYS)
        self.assertEqual(ChatSummarizePayload.from_payload(data), payload)

    def test_open_until_is_empty_string(self):
        data = make_payload(self.db).to_payload()
        self.assertEqual(data["until"], "")
        self.assertEqual(ChatSummarizePayload.from_payload(data).until, "")

    def test_payload_json_serialisable(self):
        json.dumps(make_payload(self.db).to_payload())

    def test_missing_key_rejected(self):
        for key in PAYLOAD_KEYS:
            with self.subTest(key=key):
                data = make_payload(self.db).to_payload()
                del data[key]
                with self.assertRaises(ValueError):
                    ChatSummarizePayload.from_payload(data)

    def test_ill_typed_values_rejected(self):
        bad = {
            "db_path": 5,
            "chat_id": "1",
            "since": 20240101,
            "until": None,
            "model": ["x"],
            "max_messages": "10",
            "ollama_endpoint": 5,
        }
        for key, value in bad.items():
            with self.subTest(key=key):
                data = make_payload(self.db).to_payload()
                data[key] = value
                with self.assertRaises(ValueError):
                    ChatSummarizePayload.from_payload(data)

    def test_blank_db_path_rejected(self):
        """Fails if an empty db_path is accepted: resolve_db_path('') opens the default chat DB."""
        for blank in ("", "   "):
            with self.subTest(db_path=blank):
                data = make_payload(self.db).to_payload()
                data["db_path"] = blank
                with self.assertRaises(ValueError):
                    ChatSummarizePayload.from_payload(data)

    def test_blank_endpoint_rejected(self):
        data = make_payload(self.db).to_payload()
        data["ollama_endpoint"] = " "
        with self.assertRaises(ValueError):
            ChatSummarizePayload.from_payload(data)

    def test_relative_since_rejected(self):
        data = make_payload(self.db, since="7d").to_payload()
        with self.assertRaises(ValueError):
            ChatSummarizePayload.from_payload(data)

    def test_date_only_since_and_until_rejected(self):
        for key in ("since", "until"):
            with self.subTest(key=key):
                data = make_payload(self.db).to_payload()
                data[key] = "2024-01-31"
                with self.assertRaises(ValueError):
                    ChatSummarizePayload.from_payload(data)

    def test_resolved_instants_accepted(self):
        data = make_payload(self.db, since="2024-01-01T00:00:00Z", until="2024-02-01T00:00:00Z")
        parsed = ChatSummarizePayload.from_payload(data.to_payload())
        self.assertEqual(parsed.since, "2024-01-01T00:00:00Z")
        self.assertEqual(parsed.until, "2024-02-01T00:00:00Z")


class TestBuildPrompt(SummarizeCase):
    def test_contains_all_messages_when_under_caps(self):
        bundle = build_prompt(make_payload(self.db))
        self.assertIsInstance(bundle, PromptBundle)
        self.assertEqual(bundle.messages, 3)
        self.assertFalse(bundle.truncated)
        for text in MESSAGE_TEXTS:
            self.assertIn(text, bundle.prompt)

    def test_max_messages_keeps_newest_and_flags_truncation(self):
        bundle = build_prompt(make_payload(self.db, max_messages=2))
        self.assertTrue(bundle.truncated)
        self.assertEqual(bundle.messages, 2)
        self.assertIn("reply from me", bundle.prompt)
        self.assertIn("see you, bye", bundle.prompt)
        self.assertNotIn("hello from alice", bundle.prompt)

    def test_max_messages_equal_to_total_not_truncated(self):
        bundle = build_prompt(make_payload(self.db, max_messages=3))
        self.assertFalse(bundle.truncated)
        self.assertEqual(bundle.messages, 3)

    def test_char_cap_truncates_and_keeps_newest(self):
        db = os.path.join(self.tmpdir, "big.sqlite")
        create_chat_db(db)
        conn = sqlite3.connect(db)
        try:
            insert_session(conn, 1, SAMPLE_ALICE_NAME)
            for i in range(100):
                insert_message(
                    conn, i + 1, 1, f"{i:03d}-" + "x" * 1000, i % 2, apple_ts(2024, 1, 1, 0, 0) + i
                )
            conn.commit()
        finally:
            conn.close()
        bundle = build_prompt(make_payload(db))
        self.assertTrue(bundle.truncated)
        self.assertLess(bundle.messages, 100)
        self.assertLess(len(bundle.prompt), 100 * 1000)
        self.assertIn("099-", bundle.prompt)
        self.assertNotIn("000-", bundle.prompt)

    def test_single_oversized_message_flags_truncation(self):
        """Fails if a shortened message leaves truncated False (worker would report a full prompt)."""
        db = os.path.join(self.tmpdir, "huge.sqlite")
        create_chat_db(db)
        conn = sqlite3.connect(db)
        try:
            insert_session(conn, 1, SAMPLE_ALICE_NAME)
            insert_message(conn, 1, 1, "y" * (PROMPT_CHAR_CAP + 500), 0, apple_ts(2024, 1, 1, 0, 0))
            conn.commit()
        finally:
            conn.close()
        bundle = build_prompt(make_payload(db))
        self.assertEqual(bundle.messages, 1)
        self.assertTrue(bundle.truncated)

    def test_window_respected(self):
        bundle = build_prompt(
            make_payload(self.db, since="2024-01-02T00:00:00Z", until="2024-01-03T00:00:00Z")
        )
        self.assertEqual(bundle.messages, 1)
        self.assertIn("reply from me", bundle.prompt)
        self.assertNotIn("hello from alice", bundle.prompt)

    def test_missing_database_raises_cli_error(self):
        with self.assertRaises(CLIError):
            build_prompt(make_payload(os.path.join(self.tmpdir, "absent.sqlite")))

    def test_unknown_chat_id_raises_cli_error(self):
        with self.assertRaises(CLIError):
            build_prompt(make_payload(self.db, chat_id=999))


class TestSummaryFiles(TempDirMixin, unittest.TestCase):
    def test_summary_path_under_out_dir_summaries(self):
        path = summary_path("job-1", self.tmpdir)
        self.assertEqual(path, Path(self.tmpdir) / "summaries" / "job-1.md")

    def test_summary_path_default_uses_data_home(self):
        data_home = os.path.join(self.tmpdir, "data-home")
        with patch.dict(os.environ, {"DANCING_BEAR_DATA_HOME": data_home}):
            path = summary_path("job-2")
        self.assertEqual(path, Path(data_home) / "whatsapp" / "summaries" / "job-2.md")

    def test_write_summary_writes_text_with_owner_only_mode(self):
        path = write_summary("job-3", "A short summary.\n", self.tmpdir)
        self.assertEqual(path, summary_path("job-3", self.tmpdir))
        self.assertEqual(path.read_text(encoding="utf-8"), "A short summary.\n")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_write_summary_replaces_previous_content_atomically(self):
        write_summary("job-4", "first", self.tmpdir)
        path = write_summary("job-4", "second", self.tmpdir)
        self.assertEqual(path.read_text(encoding="utf-8"), "second")

    def test_unsafe_job_id_refused_and_nothing_written(self):
        for bad in ("../evil", "a/b", "", ".hidden", "x" * 300):
            with self.subTest(job_id=bad):
                with self.assertRaises(QwenGuardError):
                    write_summary(bad, "text", self.tmpdir)
        self.assertFalse(os.path.exists(os.path.join(self.tmpdir, "evil.md")))
        summaries = Path(self.tmpdir) / "summaries"
        self.assertEqual(os.listdir(summaries) if summaries.exists() else [], [])

    def test_symlink_destination_refused(self):
        summaries = Path(self.tmpdir) / "summaries"
        summaries.mkdir()
        victim = Path(self.tmpdir) / "victim.txt"
        victim.write_text("precious", encoding="utf-8")
        os.symlink(victim, summaries / "job-5.md")
        with self.assertRaises(QwenGuardError):
            write_summary("job-5", "overwrite attempt", self.tmpdir)
        self.assertEqual(victim.read_text(encoding="utf-8"), "precious")


class TestSeams(QueueRootIsolationMixin, SummarizeCase):
    def setUp(self) -> None:
        super().setUp()
        self.setup_queue_root()

    def test_ollama_is_up_delegates_with_model(self):
        with patch(OLLAMA_PATH, autospec=True, return_value=True) as probe:
            self.assertIs(ollama_is_up("qwen-test:1b"), True)
        self.assertEqual(probe.call_count, 1)
        self.assertIn("qwen-test:1b", [*probe.call_args.args, *probe.call_args.kwargs.values()])

    def test_ollama_is_up_false_when_unavailable(self):
        with patch(OLLAMA_PATH, autospec=True, return_value=False) as probe:
            self.assertIs(ollama_is_up("qwen-test:1b"), False)
        self.assertEqual(probe.call_count, 1)

    def test_enqueue_summary_job_writes_pending_job_and_returns_id(self):
        job_id = enqueue_summary_job(make_payload(self.db))
        self.assertIsInstance(job_id, str)
        self.assertNotEqual(job_id, "")
        pending = queue_ops.list_pending()
        self.assertEqual(len(pending), 1)
        data = pending[0][1]
        self.assertEqual(data["id"], job_id)
        self.assertEqual(data["type"], "chat_summarize")
        self.assertEqual(data["payload"], make_payload(self.db).to_payload())

    def test_enqueue_oserror_becomes_cli_error(self):
        with patch(ENQUEUE_PATH, autospec=True, side_effect=OSError("disk full")) as enqueue:
            with self.assertRaises(CLIError) as ctx:
                enqueue_summary_job(make_payload(self.db))
        self.assertEqual(enqueue.call_count, 1)
        self.assertNotIsInstance(ctx.exception, NotFoundError)
        self.assertEqual(queue_ops.list_pending(), [])


class TestRunSummarize(QueueRootIsolationMixin, SummarizeCase):
    def setUp(self) -> None:
        super().setUp()
        self.setup_queue_root()
        self.data_home = os.path.join(self.tmpdir, "data-home")
        env = patch.dict(os.environ, {"DANCING_BEAR_DATA_HOME": self.data_home})
        env.start()
        self.addCleanup(env.stop)

    def request(self, **overrides) -> SummarizeRequest:
        fields: dict[str, Any] = {
            "chat": SAMPLE_ALICE_NAME,
            "window": parse_time_window("2024-01-01", None, now=NOW),
            "db_path": self.db,
        }
        return SummarizeRequest(**{**fields, **overrides})

    def run_with_probes(self, *, available: bool, **overrides):
        with patch(OLLAMA_PATH, autospec=True, return_value=available) as probe:
            with patch(ENQUEUE_PATH, autospec=True, wraps=queue_ops.enqueue) as enqueue:
                outcome = run_summarize(self.request(**overrides))
        return outcome, probe, enqueue

    def test_no_llm_never_probes_or_enqueues(self):
        outcome, probe, enqueue = self.run_with_probes(available=True, no_llm=True)
        self.assertEqual(probe.call_count, 0)
        self.assertEqual(enqueue.call_count, 0)
        self.assertEqual((outcome.mode, outcome.reason), ("stats-only", "no-llm"))
        self.assertEqual(outcome.job_id, "")
        self.assertIsNone(outcome.job_payload)
        self.assertEqual(queue_ops.list_pending(), [])

    def test_outcome_carries_stats(self):
        outcome, _, _ = self.run_with_probes(available=True, no_llm=True)
        self.assertIsInstance(outcome, SummarizeOutcome)
        self.assertEqual(outcome.stats.messages, 3)
        self.assertEqual(outcome.stats.chat, SAMPLE_ALICE_NAME)

    def test_ollama_unavailable_falls_back_to_stats_only(self):
        outcome, probe, enqueue = self.run_with_probes(available=False)
        self.assertEqual(probe.call_count, 1)
        self.assertEqual(enqueue.call_count, 0)
        self.assertEqual((outcome.mode, outcome.reason), ("stats-only", "ollama-unavailable"))
        self.assertEqual(outcome.stats.messages, 3)
        self.assertEqual(queue_ops.list_pending(), [])

    def test_available_enqueues_reference_only_job(self):
        outcome, probe, enqueue = self.run_with_probes(available=True)
        self.assertEqual(probe.call_count, 1)
        self.assertEqual(enqueue.call_count, 1)
        self.assertEqual((outcome.mode, outcome.reason), ("queued", ""))
        self.assertNotEqual(outcome.job_id, "")

        pending = queue_ops.list_pending()
        self.assertEqual(len(pending), 1)
        path, data = pending[0]
        self.assertEqual(data["id"], outcome.job_id)
        self.assertEqual(data["type"], "chat_summarize")
        payload = data["payload"]
        self.assertEqual(set(payload), PAYLOAD_KEYS)
        self.assertEqual(payload["chat_id"], SAMPLE_ALICE_ID)
        self.assertEqual(payload["db_path"], self.db)
        self.assertEqual(payload["model"], DEFAULT_MODEL_TAG)
        self.assertEqual(payload["max_messages"], DEFAULT_MAX_MESSAGES)

        raw = Path(path).read_text(encoding="utf-8")
        for text in (*MESSAGE_TEXTS, SAMPLE_ALICE_NAME):
            self.assertNotIn(text, raw)

    def test_queued_payload_parses_back(self):
        outcome, _, _ = self.run_with_probes(available=True)
        payload = queue_ops.list_pending()[0][1]["payload"]
        parsed = ChatSummarizePayload.from_payload(payload)
        self.assertEqual(parsed.chat_id, SAMPLE_ALICE_ID)
        self.assertEqual(outcome.job_payload, payload)

    def test_payload_since_until_are_resolved_instants_frozen_at_enqueue(self):
        window = parse_time_window("10d", "1d", now=datetime(2024, 1, 10, 12, 0, 0, tzinfo=UTC))
        self.run_with_probes(available=True, window=window)
        payload = queue_ops.list_pending()[0][1]["payload"]
        self.assertEqual(payload["since"], window.since_iso)
        self.assertEqual(payload["until"], window.until_iso)
        for key in ("since", "until"):
            self.assertNotEqual(payload[key], "10d")
            self.assertNotEqual(payload[key], "1d")
        # a resolved instant, so the worker accepts it
        ChatSummarizePayload.from_payload(payload)
        self.assertTrue(payload["since"].startswith("2023-12-31T12:00:00"))

    def test_open_until_is_empty_in_payload(self):
        self.run_with_probes(available=True)
        self.assertEqual(queue_ops.list_pending()[0][1]["payload"]["until"], "")

    def test_model_override_reaches_probe_and_payload(self):
        outcome, probe, _ = self.run_with_probes(
            available=True, model="qwen-test:1b", max_messages=7
        )
        self.assertIn("qwen-test:1b", [*probe.call_args.args, *probe.call_args.kwargs.values()])
        payload = queue_ops.list_pending()[0][1]["payload"]
        self.assertEqual(payload["model"], "qwen-test:1b")
        self.assertEqual(payload["max_messages"], 7)
        self.assertEqual(outcome.job_payload["model"], "qwen-test:1b")

    def test_outcome_does_not_predict_a_result_path(self):
        """The worker owns the output location; the CLI must not guess it from its own env."""
        outcome, _, _ = self.run_with_probes(available=True)
        self.assertFalse(hasattr(outcome, "result_path"))
        self.assertEqual(os.listdir(self.tmpdir).count("data-home"), 0)

    def test_payload_binds_the_probed_endpoint_without_credentials(self):
        env = {"QWEN_OLLAMA_HOST": "http://user:s3cret@Ollama.Example:8080/"}
        with patch.dict(os.environ, env):
            self.run_with_probes(available=True)
        payload = queue_ops.list_pending()[0][1]["payload"]
        self.assertEqual(payload["ollama_endpoint"], "http://ollama.example:8080")
        self.assertNotIn("s3cret", json.dumps(payload))

    def test_unavailable_note_never_prints_credentials(self):
        env = {"QWEN_OLLAMA_HOST": "http://user:s3cret@ollama.example:8080"}
        with patch.dict(os.environ, env), patch("sys.stderr", new_callable=io.StringIO) as err:
            self.run_with_probes(available=False)
        self.assertIn("ollama.example:8080", err.getvalue())
        self.assertNotIn("s3cret", err.getvalue())

    def test_empty_window_is_stats_only_without_probe_or_enqueue(self):
        """Fails if an empty window still queues a job whose result file is never written."""
        window = parse_time_window("2030-01-01", None, now=NOW)
        outcome, probe, enqueue = self.run_with_probes(available=True, window=window)
        self.assertEqual((outcome.mode, outcome.reason), ("stats-only", "no-messages"))
        self.assertEqual(outcome.stats.messages, 0)
        self.assertEqual((probe.call_count, enqueue.call_count), (0, 0))
        self.assertEqual(queue_ops.list_pending(), [])

    def test_dry_run_plans_without_probe_or_enqueue(self):
        outcome, probe, enqueue = self.run_with_probes(available=True, dry_run=True)
        self.assertEqual(probe.call_count, 0)
        self.assertEqual(enqueue.call_count, 0)
        self.assertEqual((outcome.mode, outcome.reason), ("planned", "dry-run"))
        self.assertEqual(set(outcome.job_payload), PAYLOAD_KEYS)
        self.assertEqual(queue_ops.list_pending(), [])

    def test_enqueue_oserror_raises_cli_error_not_fallback(self):
        with patch(OLLAMA_PATH, autospec=True, return_value=True):
            with patch(ENQUEUE_PATH, autospec=True, side_effect=OSError("disk full")) as enqueue:
                with self.assertRaises(CLIError):
                    run_summarize(self.request())
        self.assertEqual(enqueue.call_count, 1)

    def test_unknown_chat_is_not_found_and_touches_nothing(self):
        with patch(OLLAMA_PATH, autospec=True, return_value=True) as probe:
            with patch(ENQUEUE_PATH, autospec=True) as enqueue:
                with self.assertRaises(NotFoundError):
                    run_summarize(self.request(chat="nobody here"))
        self.assertEqual(probe.call_count, 0)
        self.assertEqual(enqueue.call_count, 0)

    def test_missing_database_is_not_found(self):
        with self.assertRaises(NotFoundError):
            run_summarize(self.request(db_path=os.path.join(self.tmpdir, "absent.sqlite")))

    def test_database_unchanged(self):
        before = file_sha256(self.db)
        self.run_with_probes(available=True)
        self.assertEqual(file_sha256(self.db), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
