"""Tests for TranscriptProvider.get_billed_sessions and tool-cost attribution.

Claude Code writes one assistant record per content block, each repeating the
call's ``usage``. ``make_assistant_record`` puts every tool block in a single
record, which hides the per-block layout, so ``block_turn_records`` here builds
the real one-record-per-block layout explicitly.
"""

from __future__ import annotations

import os
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from telemetry.insights import compare_rows
from telemetry.providers.transcript import TranscriptProvider
from telemetry.providers.transcript_billing import BilledSession
from tests.telemetry_tests.shared_fixtures import (
    TempProjectsDirMixin,
    _write_jsonl,
    make_assistant_record,
    make_tool_use_block,
)

# One fixed "now" per test run. Fixture timestamps are offsets from it; file
# mtimes are the real clock, which is never earlier than this.
NOW = datetime.now(UTC).replace(microsecond=0)
DAYS = 7
PROJECT = "-Users-me-project"


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def block_turn_records(
    *,
    session_id: str,
    at: datetime,
    message_id: str,
    request_id: str,
    blocks: list[dict],
    input_tokens: int = 100,
    output_tokens: int = 40,
) -> list[dict]:
    """One assistant record per tool block, all repeating the same usage."""
    return [
        make_assistant_record(
            session_id=session_id,
            timestamp=iso(at),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            tool_blocks=[block],
            message_id=message_id,
            request_id=request_id,
        )
        for block in blocks
    ]


def three_tool_blocks() -> list[dict]:
    return [
        make_tool_use_block("Bash", "t1", {"command": "grep -r foo ."}),
        make_tool_use_block("Read", "t2", {"file_path": "/a"}),
        make_tool_use_block("Edit", "t3", {"file_path": "/a"}),
    ]


def _billed(session: BilledSession, event_type: str) -> list:
    return [e for e in session.billed_events if e.event_type == event_type]


class TestGetBilledSessions(TempProjectsDirMixin, unittest.TestCase):
    def _write_turn(self, name: str = "sess-a", at: datetime | None = None, project: str = PROJECT):
        records = block_turn_records(
            session_id=name,
            at=at or NOW - timedelta(hours=1),
            message_id="msg-1",
            request_id="req-1",
            blocks=three_tool_blocks(),
        )
        _write_jsonl(self.project_dir(project), f"{name}.jsonl", records)

    def test_project_path_decoded_and_billed_events_are_subset_of_events(self):
        self._write_turn()
        [session] = self.provider.get_billed_sessions()
        self.assertEqual(session.session_id, "sess-a")
        self.assertEqual(session.project_path, "/Users/me/project")
        event_ids = {id(e) for e in session.events}
        self.assertTrue(session.billed_events)
        self.assertLessEqual({id(e) for e in session.billed_events}, event_ids)

    def test_events_hold_full_list_while_billed_events_hold_one_api_call(self):
        self._write_turn()
        [session] = self.provider.get_billed_sessions()
        self.assertEqual(len(_billed(session, "api_request")), 1)
        self.assertEqual(len([e for e in session.events if e.event_type == "tool_use"]), 3)

    def test_tool_use_events_carry_message_request_and_tool_use_ids(self):
        self._write_turn()
        [session] = self.provider.get_billed_sessions()
        tools = [e for e in session.events if e.event_type == "tool_use"]
        self.assertEqual({(e.message_id, e.request_id) for e in tools}, {("msg-1", "req-1")})
        self.assertEqual({e.tool_use_id for e in tools}, {"t1", "t2", "t3"})

    def test_billed_tool_costs_sum_to_call_cost_once(self):
        self._write_turn()
        [session] = self.provider.get_billed_sessions()
        [api] = _billed(session, "api_request")
        tools = _billed(session, "tool_use")
        self.assertEqual(len(tools), 3)
        self.assertGreater(api.cost_usd, 0.0)
        self.assertAlmostEqual(sum(e.cost_usd for e in tools), api.cost_usd)
        for e in tools:
            self.assertAlmostEqual(e.cost_usd, api.cost_usd / 3)

    def test_resumed_copy_of_turn_is_counted_once(self):
        self._write_turn("sess-a")
        self._write_turn("sess-b")
        sessions = self.provider.get_billed_sessions()
        self.assertEqual(len(sessions), 2)
        self.assertEqual(sum(len(_billed(s, "api_request")) for s in sessions), 1)
        self.assertEqual(sum(len(_billed(s, "tool_use")) for s in sessions), 3)
        # The copy keeps its parsed events; it just is not billed.
        for s in sessions:
            self.assertEqual(len([e for e in s.events if e.event_type == "tool_use"]), 3)

    def test_tool_use_without_message_key_is_kept_and_not_deduplicated(self):
        for name in ("sess-a", "sess-b"):
            record = make_assistant_record(
                session_id=name,
                timestamp=iso(NOW - timedelta(hours=1)),
                tool_blocks=[make_tool_use_block("Read", "t9", {"file_path": "/a"})],
            )
            _write_jsonl(self.project_dir(), f"{name}.jsonl", [record])
        sessions = self.provider.get_billed_sessions()
        tools = [e for s in sessions for e in _billed(s, "tool_use")]
        self.assertEqual(len(tools), 2)
        apis = [e for s in sessions for e in _billed(s, "api_request")]
        self.assertEqual(sorted(e.cost_usd for e in tools), sorted(e.cost_usd for e in apis))

    def test_id_less_tool_uses_in_one_call_are_each_counted(self):
        records = block_turn_records(
            session_id="sess-a",
            at=NOW - timedelta(hours=1),
            message_id="msg-1",
            request_id="req-1",
            blocks=[
                make_tool_use_block("Read", "", {"file_path": "/a"}),
                make_tool_use_block("Grep", "", {"pattern": "x"}),
                make_tool_use_block("Edit", "t3", {"file_path": "/a"}),
            ],
        )
        _write_jsonl(self.project_dir(PROJECT), "sess-a.jsonl", records)
        [session] = self.provider.get_billed_sessions()
        [api] = _billed(session, "api_request")
        tools = _billed(session, "tool_use")
        self.assertEqual(sorted(e.tool_name for e in tools), ["Edit", "Grep", "Read"])
        for e in tools:
            self.assertAlmostEqual(e.cost_usd, api.cost_usd / 3)

    def test_repeated_tool_use_id_in_one_call_is_still_deduplicated(self):
        block = make_tool_use_block("Read", "dup", {"file_path": "/a"})
        records = block_turn_records(
            session_id="sess-a",
            at=NOW - timedelta(hours=1),
            message_id="msg-1",
            request_id="req-1",
            blocks=[block, block],
        )
        _write_jsonl(self.project_dir(PROJECT), "sess-a.jsonl", records)
        [session] = self.provider.get_billed_sessions()
        self.assertEqual(len(_billed(session, "tool_use")), 1)

    def test_session_started_before_window_with_in_window_events_is_kept(self):
        since = NOW - timedelta(days=3)
        records = block_turn_records(
            session_id="sess-a",
            at=NOW - timedelta(days=10),
            message_id="msg-old",
            request_id="req-old",
            blocks=[make_tool_use_block("Read", "o1", {"file_path": "/a"})],
        ) + block_turn_records(
            session_id="sess-a",
            at=NOW - timedelta(days=1),
            message_id="msg-new",
            request_id="req-new",
            blocks=[make_tool_use_block("Read", "n1", {"file_path": "/b"})],
        )
        _write_jsonl(self.project_dir(), "sess-a.jsonl", records)
        [session] = self.provider.get_billed_sessions(since=since)
        in_window = [e for e in session.billed_events if e.timestamp >= since]
        self.assertEqual({e.message_id for e in in_window}, {"msg-new"})
        # get_sessions applies a session-start filter and drops the same session.
        self.assertEqual(self.provider.get_sessions(since=since), [])

    def test_file_last_modified_before_since_is_skipped(self):
        self._write_turn()
        path = self.project_dir() / "sess-a.jsonl"
        old = (NOW - timedelta(days=30)).timestamp()
        os.utime(path, (old, old))
        self.assertEqual(self.provider.get_billed_sessions(since=NOW - timedelta(days=3)), [])
        self.assertEqual(len(self.provider.get_billed_sessions()), 1)

    def test_missing_projects_dir_returns_empty_list(self):
        with TemporaryDirectory() as td:
            provider = TranscriptProvider(projects_dir=Path(td) / "does-not-exist")
            self.assertEqual(provider.get_billed_sessions(), [])

    def test_get_sessions_cost_matches_billed_api_cost(self):
        self._write_turn("sess-a")
        self._write_turn("sess-b")
        billed_cost = sum(
            e.cost_usd
            for s in self.provider.get_billed_sessions()
            for e in _billed(s, "api_request")
        )
        summary_cost = sum(s.total_cost for s in self.provider.get_sessions())
        self.assertAlmostEqual(summary_cost, billed_cost)


class TestWindowedParity(TempProjectsDirMixin, unittest.TestCase):
    def test_current_period_cost_equals_windowed_totals_with_resumed_copy(self):
        recent = block_turn_records(
            session_id="sess-a",
            at=NOW - timedelta(days=1),
            message_id="msg-1",
            request_id="req-1",
            blocks=three_tool_blocks(),
        )
        earlier = block_turn_records(
            session_id="sess-a",
            at=NOW - timedelta(days=2),
            message_id="msg-2",
            request_id="req-2",
            blocks=[make_tool_use_block("Read", "r1", {"file_path": "/a"})],
            output_tokens=90,
        )
        previous_period = block_turn_records(
            session_id="sess-a",
            at=NOW - timedelta(days=10),
            message_id="msg-3",
            request_id="req-3",
            blocks=[make_tool_use_block("Read", "p1", {"file_path": "/a"})],
        )
        _write_jsonl(self.project_dir(), "sess-a.jsonl", previous_period + earlier + recent)
        # Resumed session: an identical copy of the recent turn in a new file.
        _write_jsonl(self.project_dir(), "sess-b.jsonl", recent)

        sessions = self.provider.get_billed_sessions(since=NOW - timedelta(days=2 * DAYS))
        rows = {r.key: r for r in compare_rows(sessions, "period", NOW, DAYS)}
        totals = self.provider.get_windowed_totals(NOW - timedelta(days=DAYS))

        self.assertGreater(rows["current"].cost, 0.0)
        self.assertEqual(rows["current"].calls, 2)
        self.assertAlmostEqual(rows["current"].cost, totals["cost"])
        self.assertEqual(rows["previous"].calls, 1)

    def test_parity_fails_if_copy_were_double_counted(self):
        # Guards the assertion above: the copy file really does hold a duplicate.
        recent = block_turn_records(
            session_id="sess-a",
            at=NOW - timedelta(days=1),
            message_id="msg-1",
            request_id="req-1",
            blocks=three_tool_blocks(),
        )
        _write_jsonl(self.project_dir(), "sess-a.jsonl", recent)
        _write_jsonl(self.project_dir(), "sess-b.jsonl", recent)
        sessions = self.provider.get_billed_sessions(since=NOW - timedelta(days=DAYS))
        naive = sum(e.cost_usd for s in sessions for e in s.events if e.event_type == "api_request")
        billed = {r.key: r for r in compare_rows(sessions, "period", NOW, DAYS)}["current"].cost
        self.assertAlmostEqual(naive, 2 * billed)


if __name__ == "__main__":
    unittest.main()
