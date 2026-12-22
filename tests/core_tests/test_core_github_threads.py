"""Tests for core.github: thread-state query and the threads document.

Each correctness test pins a defect a hand-written implementation in this repo
actually had — bin/pr-assistant or a workflow's prose — and fails if the fix is
reverted. The fixtures page like GitHub does, so "complete" means every page
was followed, not that the fixture happened to fit in one response.
"""

from __future__ import annotations

import unittest

from core.gh_cli import GhCLI, GhError
from core.github import (
    build_threads_doc,
    fetch_thread_states,
    render_summary,
)
from core.github.threads import THREAD_PAGE
from tests.core_tests.github_fakes import (
    FakeGh,
    GhCall,
    _review,
    comment_node,
    ok,
    paged,
)

# ---------------------------------------------------------------------------
# Lightweight thread-state query (id/isResolved only, no comments)
# ---------------------------------------------------------------------------


class TestFetchThreadStates(unittest.TestCase):
    def test_paginates_and_never_requests_comments(self):
        n = THREAD_PAGE + 12
        threads = [{"id": f"PRRT_{i}", "isResolved": i % 2 == 0} for i in range(n)]

        def handler(call: GhCall):
            self.assertNotIn("comments", call.query, "state query must not fetch comments")
            nodes, info = paged(threads, THREAD_PAGE, call.value("after"), "t")
            conn = {"totalCount": len(threads), "pageInfo": info, "nodes": nodes}
            return ok({"data": {"repository": {"pullRequest": {"reviewThreads": conn}}}})

        fake = FakeGh(handler)
        nodes, truncated = fetch_thread_states(GhCLI(run_func=fake), "o", "r", 1)
        self.assertEqual([n["id"] for n in nodes], [t["id"] for t in threads])
        self.assertEqual([n["isResolved"] for n in nodes], [t["isResolved"] for t in threads])
        self.assertFalse(truncated)
        self.assertEqual(len(fake.calls), 2)

    def test_count_mismatch_is_reported_truncated_with_no_partial_claim(self):
        def handler(call: GhCall):
            conn = {
                "totalCount": 3,
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [{"id": "PRRT_1", "isResolved": False}],
            }
            return ok({"data": {"repository": {"pullRequest": {"reviewThreads": conn}}}})

        nodes, truncated = fetch_thread_states(GhCLI(run_func=FakeGh(handler)), "o", "r", 1)
        self.assertTrue(truncated)
        # The mismatched fetch still returns what came back; callers (cmd_threads_state)
        # are the ones that must refuse to report counts when truncated is True.
        self.assertEqual(len(nodes), 1)

    def test_missing_total_count_is_truncated_even_with_zero_threads(self):
        # 0 collected == 0 reported used to read as clean when totalCount was
        # simply absent; the count itself being unreported must fail closed.
        def handler(call: GhCall):
            conn = {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []}
            return ok({"data": {"repository": {"pullRequest": {"reviewThreads": conn}}}})

        nodes, truncated = fetch_thread_states(GhCLI(run_func=FakeGh(handler)), "o", "r", 1)
        self.assertTrue(truncated)
        self.assertEqual(nodes, [])


# ---------------------------------------------------------------------------
# Document shape
# ---------------------------------------------------------------------------


class TestThreadsDoc(unittest.TestCase):
    def test_rest_entries_carry_no_thread_id_and_do_not_count_as_unresolved(self):
        doc = build_threads_doc(
            owner="o",
            repo="r",
            pr=3,
            raw_threads=[
                {
                    "id": "PRRT_a",
                    "isResolved": True,
                    "isOutdated": True,
                    "line": None,
                    "path": "p",
                    "comments": {"nodes": [comment_node(0)]},
                }
            ],
            reviews=[
                _review(0, "copilot-pull-request-reviewer[bot]", "Bot"),
                _review(1, body="  "),
            ],
            issue_comments=[{"id": 9, "user": {"login": "h", "type": "User"}, "body": "hi"}],
        )
        by_source = {t["source"]: t for t in doc["threads"]}
        self.assertIsNone(by_source["review-body"]["thread_id"])
        self.assertIsNone(by_source["issue-comment"]["thread_id"])
        self.assertEqual(doc["counts"]["unresolved"], 0)
        self.assertEqual(doc["counts"]["resolved"], 1)
        self.assertEqual(doc["counts"]["total"], 3)
        # Empty-bodied reviews are not review bodies.
        self.assertEqual([b["review_id"] for b in doc["review_bodies"]], [5000])
        self.assertEqual(doc["repo"], "o/r")
        self.assertEqual(doc["pr_number"], "3")

    def test_every_rest_entry_carries_its_rest_id_as_database_id(self):
        doc = build_threads_doc(
            owner="o",
            repo="r",
            pr=1,
            raw_threads=[],
            reviews=[_review(0)],
            issue_comments=[{"id": 77, "user": {"login": "h", "type": "User"}, "body": "hi"}],
        )
        ids = {t["source"]: t["comments"][0]["database_id"] for t in doc["threads"]}
        self.assertEqual(ids, {"review-body": 5000, "issue-comment": 77})

    def test_rest_item_without_id_fails_instead_of_emitting_a_null_identity(self):
        # review-fix-threads halts at dispatch on a null-id entry with no
        # database_id, so the fetch must refuse it up front.
        for reviews, comments in (
            ([{**_review(0), "id": None}], []),
            ([], [{"user": {"login": "h"}, "body": "no id"}]),
        ):
            with self.subTest(reviews=bool(reviews)), self.assertRaisesRegex(GhError, "has no id"):
                build_threads_doc(
                    owner="o",
                    repo="r",
                    pr=1,
                    raw_threads=[],
                    reviews=reviews,
                    issue_comments=comments,
                )

    def test_outdated_thread_keeps_null_line(self):
        doc = build_threads_doc(
            owner="o",
            repo="r",
            pr=1,
            reviews=[],
            issue_comments=[],
            raw_threads=[
                {
                    "id": "T",
                    "isOutdated": True,
                    "line": None,
                    "comments": {"nodes": [comment_node(0)]},
                }
            ],
        )
        self.assertIsNone(doc["threads"][0]["line"])
        self.assertTrue(doc["threads"][0]["is_outdated"])

    def test_review_body_kept_verbatim(self):
        body = "<!-- ccr-overview-v2 -->\n  <details>​ x  </details>\n"
        doc = build_threads_doc(
            owner="o",
            repo="r",
            pr=1,
            raw_threads=[],
            issue_comments=[],
            reviews=[_review(0, body=body)],
        )
        self.assertEqual(doc["review_bodies"][0]["body"], body)

    def test_summary_lists_every_entry(self):
        doc = build_threads_doc(
            owner="o",
            repo="r",
            pr=1,
            reviews=[_review(0)],
            issue_comments=[],
            raw_threads=[
                {
                    "id": "PRRT_abcdefgh1234",
                    "line": 4,
                    "path": "a.py",
                    "comments": {"nodes": [comment_node(0)]},
                }
            ],
        )
        text = render_summary(doc)
        self.assertIn("`efgh1234`", text)
        self.assertIn("a.py:4", text)
        self.assertIn("review-body", text)

    def test_render_summary_empty_doc_has_zero_counts_and_no_rows(self):
        text = render_summary({"pr_number": 5, "repo": "o/r", "counts": {}, "threads": []})
        self.assertIn("total 0 · unresolved 0", text)
        self.assertNotIn("TRUNCATED", text)
        self.assertNotIn("- `", text)

    def test_render_summary_truncated_flag_and_threadless_row(self):
        doc = {
            "pr_number": 5,
            "repo": "o/r",
            "truncated": True,
            "counts": {"total": 1},
            "threads": [
                {
                    "source": "issue-comment",
                    "author_kind": "human",
                    "is_outdated": True,
                    "opening_body": "a   b\n c",
                }
            ],
        }
        text = render_summary(doc)
        self.assertIn("TRUNCATED", text)
        self.assertIn("- `-` human issue-comment,outdated (PR) — a b c", text)


if __name__ == "__main__":
    unittest.main()
