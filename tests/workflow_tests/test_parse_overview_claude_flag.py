"""parse-overview --all-claude-reviews: every finished @claude review, split."""

from __future__ import annotations

import argparse
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from workflow.cli_dispatch_review import _cmd_parse_overview

_REVIEW = "**Claude finished**\n\n### 🟡 First\n`src/a.py:3` is wrong.\n\n### 🟡 Second\nNo cite."


def _thread(cid: int, body: str, at: str) -> dict:
    return {
        "thread_id": None,
        "source": "issue-comment",
        "author": "claude[bot]",
        "author_kind": "bot",
        "comments": [
            {
                "author": "claude[bot]",
                "body": body,
                "created_at": at,
                "url": "u",
                "database_id": cid,
            }
        ],
    }


class TestAllClaudeReviews(unittest.TestCase):
    def _run(self, threads: list[dict]) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "threads.json"
            out = Path(tmp) / "out.json"
            src.write_text(json.dumps({"review_bodies": [], "threads": threads}))
            args = argparse.Namespace(
                threads_json=str(src), pr_number="9", out_path=str(out), all_claude_reviews=True
            )
            with patch("workflow.cli_dispatch_review._tracked_files", return_value=["src/a.py"]):
                self.assertEqual(_cmd_parse_overview(args), 0)
            return json.loads(out.read_text())

    def test_splits_all_finished_reviews_only(self) -> None:
        busy = _thread(3, "**Claude Code is working…**\n\n### 🟡 Busy", "2026-12-03T00:00:00Z")
        result = self._run(
            [
                _thread(1, _REVIEW, "2026-12-01T00:00:00Z"),
                _thread(2, _REVIEW, "2026-12-02T00:00:00Z"),
                busy,
            ]
        )
        ids = [c["comment_id"] for c in result["comments"]]
        self.assertEqual(ids, ["claude:1:1", "claude:1:2", "claude:2:1", "claude:2:2"])
        self.assertEqual(result["total"], 4)
        self.assertEqual(result["pr_number"], "9")
        self.assertNotIn("findings", result)

    def test_path_resolved_or_null_and_no_parent(self) -> None:
        comments = self._run([_thread(1, _REVIEW, "2026-12-01T00:00:00Z")])["comments"]
        self.assertEqual([c["path"] for c in comments], ["src/a.py", None])
        self.assertNotIn("claude:1", [c["comment_id"] for c in comments])


if __name__ == "__main__":
    unittest.main()
