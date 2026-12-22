"""Tests for fill-drafter Write redaction in the transcript parser and index."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, cast

from telemetry.parse_transcripts_io import _process_jsonl_file
from telemetry.providers.transcript import TranscriptProvider
from telemetry.redaction import agent_type_for_transcript, redact_tool_input
from tests.telemetry_tests.shared_fixtures import (
    _write_jsonl,
    make_assistant_record,
    make_tool_use_block,
)

SECRET = "SSN-123-45-6789"  # nosec B105 - fake sentinel value, not a secret
FILL_PATH = "/home/u/forms/fill.yaml"
FILL_CONTENT = f'form: f1\nvalues:\n  ssn: "{SECRET}"\n'


def _write_input(content: object = FILL_CONTENT) -> dict:
    return {"file_path": FILL_PATH, "content": content}


class TestRedactToolInput(unittest.TestCase):
    def test_fill_drafter_write_is_redacted_keeping_path_and_size(self):
        out = redact_tool_input("Write", _write_input(), "fill-drafter")
        self.assertIsInstance(out, dict)
        out = cast(dict, out)
        self.assertEqual(out["file_path"], FILL_PATH)
        self.assertIn(f"{len(FILL_CONTENT.encode())} bytes", str(out["content"]))
        self.assertNotIn(SECRET, json.dumps(out))

    def test_other_agent_write_untouched(self):
        raw = _write_input()
        self.assertIs(redact_tool_input("Write", raw, "code-writer"), raw)
        self.assertIs(redact_tool_input("Write", raw, ""), raw)

    def test_safe_fields_of_fill_drafter_read_preserved(self):
        raw = {"file_path": FILL_PATH}
        self.assertEqual(redact_tool_input("Read", raw, "fill-drafter"), raw)

    def test_fill_drafter_grep_pattern_is_redacted_keeping_path_fields(self):
        raw = {"pattern": SECRET, "path": "/home/u/src", "glob": "*.txt", "-i": True}
        out = cast(dict, redact_tool_input("Grep", raw, "fill-drafter"))
        self.assertNotIn(SECRET, json.dumps(out))
        self.assertEqual(out["path"], "/home/u/src")
        self.assertEqual(out["glob"], "*.txt")
        self.assertIn("redacted", out["pattern"])
        self.assertIn("redacted", out["-i"])

    def test_unknown_tool_of_fill_drafter_fails_closed(self):
        out = redact_tool_input("NewTool", {"query": SECRET}, "fill-drafter")
        self.assertNotIn(SECRET, json.dumps(out))

    def test_non_fill_drafter_grep_untouched(self):
        raw = {"pattern": SECRET}
        self.assertIs(redact_tool_input("Grep", raw, "code-writer"), raw)
        self.assertIs(redact_tool_input("Grep", raw, ""), raw)

    def test_malformed_input_does_not_crash_or_leak(self):
        for bad in (None, FILL_CONTENT, [FILL_CONTENT], 42):
            out = redact_tool_input("Write", bad, "fill-drafter")
            self.assertNotIn(SECRET, json.dumps(out))

    def test_non_string_fields_do_not_crash_or_leak(self):
        out = redact_tool_input(
            "Write", {"file_path": {"x": SECRET}, "content": {"y": SECRET}}, "fill-drafter"
        )
        self.assertNotIn(SECRET, json.dumps(out))


class TestAgentTypeForTranscript(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.dir = Path(self._td.name)

    def test_reads_agent_type_from_meta(self):
        (self.dir / "agent-a1.meta.json").write_text('{"agentType": "fill-drafter"}')
        self.assertEqual(agent_type_for_transcript(self.dir / "agent-a1.jsonl"), "fill-drafter")

    def test_missing_malformed_or_wrong_type_meta_gives_empty(self):
        self.assertEqual(agent_type_for_transcript(self.dir / "agent-none.jsonl"), "")
        (self.dir / "agent-bad.meta.json").write_text("{not json")
        self.assertEqual(agent_type_for_transcript(self.dir / "agent-bad.jsonl"), "")
        (self.dir / "agent-list.meta.json").write_text("[1]")
        self.assertEqual(agent_type_for_transcript(self.dir / "agent-list.jsonl"), "")
        (self.dir / "agent-int.meta.json").write_text('{"agentType": 5}')
        self.assertEqual(agent_type_for_transcript(self.dir / "agent-int.jsonl"), "")


class _TranscriptCase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.dir = Path(self._td.name)

    def _transcript(self, name: str, agent_type: str | None) -> Path:
        record = make_assistant_record(
            tool_blocks=[make_tool_use_block("Write", "t1", _write_input())]
        )
        message = record["message"]
        message = cast(dict, message)
        message["role"] = "assistant"  # the index keys on message.role
        path = _write_jsonl(self.dir / "sess" / "subagents", name, [record])
        if agent_type is not None:
            meta = path.with_name(path.stem + ".meta.json")
            meta.write_text(json.dumps({"agentType": agent_type}))
        return path


class TestParserRedaction(_TranscriptCase):
    def _tool_inputs(self, path: Path) -> list[object]:
        events = TranscriptProvider(self.dir).parse_session(path)
        return [e.tool_input for e in events if e.event_type == "tool_use"]

    def test_fill_drafter_write_redacted_in_events(self):
        inputs = self._tool_inputs(self._transcript("agent-a1.jsonl", "fill-drafter"))
        self.assertEqual(len(inputs), 1)
        self.assertNotIn(SECRET, json.dumps(inputs))
        self.assertEqual(cast(dict, inputs[0])["file_path"], FILL_PATH)

    def test_ordinary_write_keeps_input(self):
        inputs = self._tool_inputs(self._transcript("agent-a2.jsonl", "code-writer"))
        self.assertEqual(inputs, [_write_input()])

    def test_no_meta_keeps_input(self):
        inputs = self._tool_inputs(self._transcript("agent-a3.jsonl", None))
        self.assertEqual(inputs, [_write_input()])


class TestIndexRedaction(_TranscriptCase):
    def _previews(self, path: Path) -> list[str]:
        idx: dict[str, Any] = {
            "prompts": [],
            "bash_commands": [],
            "tool_calls": [],
        }
        _process_jsonl_file(path, 0, idx, str(path.parent))
        calls = idx["tool_calls"]
        self.assertIsInstance(calls, list)
        return [c["input_preview"] for c in calls]

    def test_fill_drafter_write_redacted_in_index_preview(self):
        previews = self._previews(self._transcript("agent-b1.jsonl", "fill-drafter"))
        self.assertEqual(len(previews), 1)
        self.assertNotIn(SECRET, previews[0])
        self.assertIn("redacted", previews[0])

    def test_ordinary_write_preview_keeps_input(self):
        previews = self._previews(self._transcript("agent-b2.jsonl", "code-writer"))
        self.assertIn(SECRET, previews[0])


if __name__ == "__main__":
    unittest.main()
