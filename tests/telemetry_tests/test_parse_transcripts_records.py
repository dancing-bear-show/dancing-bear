"""Tests for transcript record parsing: tool previews, content blocks and per-record processing.

Tests for telemetry/parse_transcripts.py.
"""

from __future__ import annotations

import unittest

from telemetry._transcript_record_parser import (
    _append_bash_command,
    _extract_tool_preview,
    _parse_content_blocks,
    _process_one_record,
    _process_tool_use_blocks,
    _process_user_role_record,
)

# ---------------------------------------------------------------------------
# _extract_tool_preview
# ---------------------------------------------------------------------------


class TestExtractToolPreview(unittest.TestCase):
    def test_dict_serialized_to_json(self):
        result = _extract_tool_preview({"command": "ls"})
        self.assertIn("command", result)
        self.assertIn("ls", result)

    def test_non_dict_converted_to_str(self):
        result = _extract_tool_preview("some string")
        self.assertEqual(result, "some string")

    def test_truncated_at_200(self):
        long_input = {"key": "x" * 300}
        result = _extract_tool_preview(long_input)
        self.assertLessEqual(len(result), 200)

    def test_empty_dict(self):
        result = _extract_tool_preview({})
        self.assertEqual(result, "{}")

    def test_none_value(self):
        result = _extract_tool_preview(None)
        self.assertEqual(result, "None")


# ---------------------------------------------------------------------------
# _append_bash_command
# ---------------------------------------------------------------------------


class TestAppendBashCommand(unittest.TestCase):
    def _make_index(self) -> dict:
        return {"bash_commands": [], "tool_calls": [], "prompts": []}

    def test_non_bash_returns_0(self):
        idx = self._make_index()
        result = _append_bash_command("Read", {"path": "file.py"}, idx)
        self.assertEqual(result, 0)
        self.assertEqual(idx["bash_commands"], [])

    def test_bash_with_command_returns_1(self):
        idx = self._make_index()
        result = _append_bash_command("Bash", {"command": "ls -la"}, idx)
        self.assertEqual(result, 1)
        self.assertEqual(idx["bash_commands"], ["ls -la"])

    def test_bash_without_command_returns_0(self):
        idx = self._make_index()
        result = _append_bash_command("Bash", {}, idx)
        self.assertEqual(result, 0)
        self.assertEqual(idx["bash_commands"], [])

    def test_bash_with_non_dict_input_returns_0(self):
        idx = self._make_index()
        result = _append_bash_command("Bash", "not a dict", idx)
        self.assertEqual(result, 0)

    def test_bash_with_empty_command_returns_0(self):
        idx = self._make_index()
        result = _append_bash_command("Bash", {"command": ""}, idx)
        self.assertEqual(result, 0)


# ---------------------------------------------------------------------------
# _process_tool_use_blocks
# ---------------------------------------------------------------------------


class TestProcessToolUseBlocks(unittest.TestCase):
    def _make_index(self) -> dict:
        return {"bash_commands": [], "tool_calls": [], "prompts": []}

    def test_empty_blocks_returns_0(self):
        idx = self._make_index()
        result = _process_tool_use_blocks([], idx)
        self.assertEqual(result, 0)

    def test_non_tool_use_type_skipped(self):
        idx = self._make_index()
        blocks = [{"type": "text", "text": "hello"}]
        result = _process_tool_use_blocks(blocks, idx)
        self.assertEqual(result, 0)
        self.assertEqual(idx["tool_calls"], [])

    def test_tool_use_block_added_to_tool_calls(self):
        idx = self._make_index()
        blocks = [{"type": "tool_use", "name": "Read", "input": {"path": "x.py"}}]
        _process_tool_use_blocks(blocks, idx)
        self.assertEqual(len(idx["tool_calls"]), 1)
        self.assertEqual(idx["tool_calls"][0]["name"], "Read")

    def test_bash_block_counted(self):
        idx = self._make_index()
        blocks = [{"type": "tool_use", "name": "Bash", "input": {"command": "echo hi"}}]
        result = _process_tool_use_blocks(blocks, idx)
        self.assertEqual(result, 1)
        self.assertIn("echo hi", idx["bash_commands"])

    def test_non_dict_block_skipped(self):
        idx = self._make_index()
        result = _process_tool_use_blocks(["not-a-dict"], idx)
        self.assertEqual(result, 0)
        self.assertEqual(idx["tool_calls"], [])

    def test_multiple_blocks_mixed(self):
        idx = self._make_index()
        blocks = [
            {"type": "tool_use", "name": "Read", "input": {}},
            {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}},
            {"type": "text", "text": "ignore me"},
        ]
        result = _process_tool_use_blocks(blocks, idx)
        self.assertEqual(result, 1)
        self.assertEqual(len(idx["tool_calls"]), 2)

    def test_tool_use_input_preview_stored(self):
        idx = self._make_index()
        blocks = [{"type": "tool_use", "name": "Edit", "input": {"path": "main.py"}}]
        _process_tool_use_blocks(blocks, idx)
        self.assertIn("input_preview", idx["tool_calls"][0])


# ---------------------------------------------------------------------------
# _process_user_role_record
# ---------------------------------------------------------------------------


class TestProcessUserRoleRecord(unittest.TestCase):
    def _make_index(self) -> dict:
        return {"bash_commands": [], "tool_calls": [], "prompts": []}

    def test_plain_string_content_adds_prompt(self):
        idx = self._make_index()
        record = {"message": {"content": "Hello assistant"}}
        result = _process_user_role_record(record, idx, 0, 0)
        self.assertEqual(result, 1)
        self.assertEqual(len(idx["prompts"]), 1)
        self.assertEqual(idx["prompts"][0]["text"], "Hello assistant")

    def test_empty_string_content_returns_0(self):
        idx = self._make_index()
        record = {"message": {"content": "   "}}
        result = _process_user_role_record(record, idx, 0, 0)
        self.assertEqual(result, 0)
        self.assertEqual(idx["prompts"], [])

    def test_list_content_with_text_block_adds_prompt(self):
        idx = self._make_index()
        record = {"message": {"content": [{"type": "text", "text": "Hello from block"}]}}
        result = _process_user_role_record(record, idx, 0, 0)
        self.assertEqual(result, 1)
        self.assertEqual(idx["prompts"][0]["text"], "Hello from block")

    def test_list_content_with_tool_result_block_skipped(self):
        idx = self._make_index()
        record = {"message": {"content": [{"type": "tool_result", "tool_use_id": "t1"}]}}
        result = _process_user_role_record(record, idx, 0, 0)
        self.assertEqual(result, 0)
        self.assertEqual(idx["prompts"], [])

    def test_non_dict_message_uses_record_content(self):
        idx = self._make_index()
        record = {"message": "not a dict", "content": "top-level content"}
        result = _process_user_role_record(record, idx, 0, 0)
        self.assertEqual(result, 1)

    def test_prompt_index_increments_correctly(self):
        idx = self._make_index()
        record = {"message": {"content": "First"}}
        _process_user_role_record(record, idx, 5, 0)
        self.assertEqual(idx["prompts"][0]["prompt_index"], 5)

    def test_none_content_returns_0(self):
        idx = self._make_index()
        record = {"message": {"content": None}}
        result = _process_user_role_record(record, idx, 0, 0)
        self.assertEqual(result, 0)

    def test_token_estimate_set(self):
        idx = self._make_index()
        text = "a" * 40
        record = {"message": {"content": text}}
        _process_user_role_record(record, idx, 0, 0)
        self.assertEqual(idx["prompts"][0]["token_estimate"], 10)

    def test_multiple_text_blocks_in_list(self):
        idx = self._make_index()
        record = {
            "message": {
                "content": [
                    {"type": "text", "text": "First block"},
                    {"type": "text", "text": "Second block"},
                ]
            }
        }
        result = _process_user_role_record(record, idx, 0, 0)
        self.assertEqual(result, 2)
        self.assertEqual(len(idx["prompts"]), 2)

    def test_empty_text_in_text_block_skipped(self):
        idx = self._make_index()
        record = {"message": {"content": [{"type": "text", "text": "   "}]}}
        result = _process_user_role_record(record, idx, 0, 0)
        self.assertEqual(result, 0)

    def test_non_dict_block_in_list_skipped(self):
        idx = self._make_index()
        record = {"message": {"content": ["not a dict"]}}
        result = _process_user_role_record(record, idx, 0, 0)
        self.assertEqual(result, 0)


# ---------------------------------------------------------------------------
# _parse_content_blocks
# ---------------------------------------------------------------------------


class TestParseContentBlocks(unittest.TestCase):
    def test_returns_list_from_msg(self):
        record = {}
        msg = {"content": [{"type": "tool_use"}]}
        result = _parse_content_blocks(record, msg)
        self.assertEqual(len(result), 1)

    def test_non_list_content_returns_empty(self):
        record = {}
        msg = {"content": "plain string"}
        result = _parse_content_blocks(record, msg)
        self.assertEqual(result, [])

    def test_empty_msg_falls_back_to_record(self):
        record = {"content": [{"type": "tool_use"}]}
        msg = {}
        result = _parse_content_blocks(record, msg)
        self.assertEqual(len(result), 1)

    def test_none_msg_uses_record_content(self):
        record = {"content": [{"type": "tool_use"}]}
        result = _parse_content_blocks(record, {})
        self.assertEqual(len(result), 1)


# ---------------------------------------------------------------------------
# _process_one_record
# ---------------------------------------------------------------------------


class TestProcessOneRecord(unittest.TestCase):
    def _make_index(self) -> dict:
        return {"bash_commands": [], "tool_calls": [], "prompts": []}

    def test_no_role_returns_zeros(self):
        idx = self._make_index()
        record = {"message": {}}
        result = _process_one_record(record, idx, 0, 0)
        self.assertEqual(result, (0, 0))

    def test_user_role_processes_prompt(self):
        idx = self._make_index()
        record = {"message": {"role": "user", "content": "Hello"}}
        p_delta, b_delta = _process_one_record(record, idx, 0, 0)
        self.assertEqual(p_delta, 1)
        self.assertEqual(b_delta, 0)

    def test_assistant_role_processes_tool_use(self):
        idx = self._make_index()
        record = {
            "message": {
                "role": "assistant",
                "content": [{"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}],
            }
        }
        p_delta, b_delta = _process_one_record(record, idx, 0, 0)
        self.assertEqual(p_delta, 0)
        self.assertEqual(b_delta, 1)

    def test_non_dict_message_falls_back_to_record_role(self):
        idx = self._make_index()
        # role in top-level record, content is none
        record = {"message": "bad", "role": "user"}
        # No crash — role from fallback, content empty
        _, b_delta = _process_one_record(record, idx, 0, 0)
        self.assertEqual(b_delta, 0)

    def test_both_user_prompt_and_no_tool_blocks_counted(self):
        idx = self._make_index()
        record = {
            "message": {
                "role": "user",
                "content": "write tests for me",
            }
        }
        p_delta, b_delta = _process_one_record(record, idx, 0, 0)
        self.assertEqual(p_delta, 1)
        self.assertEqual(b_delta, 0)


if __name__ == "__main__":
    unittest.main()
