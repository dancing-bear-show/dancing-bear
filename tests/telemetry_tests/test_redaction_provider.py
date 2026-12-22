"""TranscriptProvider._parse_assistant_record threads agent_type into redaction."""

from __future__ import annotations

import unittest

from tests.telemetry_tests.shared_fixtures import (
    TempProjectsDirMixin,
    make_assistant_record,
    make_tool_use_block,
)

SECRET = "SIN 123-456-789"  # nosec B105 - test fixture, not a secret
FILL_PATH = "/tmp/fill.yaml"  # nosec B108 - fixture path, never written


class TestParseAssistantRecordRedaction(TempProjectsDirMixin, unittest.TestCase):
    def _write_inputs(self, **kwargs):
        block = make_tool_use_block("Write", "w1", {"file_path": FILL_PATH, "content": SECRET})
        record = make_assistant_record(tool_blocks=[block])
        events, _ = self.provider._parse_assistant_record(record, {}, 0, **kwargs)
        return [e.tool_input for e in events if e.event_type == "tool_use"]

    def test_fill_drafter_write_content_is_redacted(self):
        inputs = self._write_inputs(agent_type="fill-drafter")
        self.assertEqual(len(inputs), 1)
        self.assertNotIn(SECRET, repr(inputs[0]))

    def test_default_agent_type_passes_through(self):
        inputs = self._write_inputs()
        self.assertEqual(inputs[0]["content"], SECRET)


if __name__ == "__main__":
    unittest.main()
