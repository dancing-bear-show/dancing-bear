"""Tests for core.github: review-thread and comment pagination.

Each correctness test pins a defect a hand-written implementation in this repo
actually had — bin/pr-assistant or a workflow's prose — and fails if the fix is
reverted. The fixtures page like GitHub does, so "complete" means every page
was followed, not that the fixture happened to fit in one response.
"""

from __future__ import annotations

import unittest

from core.gh_cli import GhCLI, GhError
from core.github import (
    fetch_review_threads,
    fetch_thread_comments,
)
from core.github.threads import COMMENT_PAGE, THREAD_PAGE
from tests.core_tests.github_fakes import (
    FakeGh,
    GhCall,
    PagingGitHub,
    _fetch,
    _review,
    _thread,
    comment_node,
    ok,
)

# ---------------------------------------------------------------------------
# Pagination
# ---------------------------------------------------------------------------


class TestThreadPagination(unittest.TestCase):
    def test_more_than_one_page_of_threads_comes_back_complete(self):
        threads = [_thread(i, [comment_node(i)]) for i in range(THREAD_PAGE + 37)]
        doc, _, fake = _fetch(PagingGitHub(threads))
        ids = [t["thread_id"] for t in doc["threads"]]
        self.assertEqual(ids, [f"PRRT_{i}" for i in range(THREAD_PAGE + 37)])
        self.assertFalse(doc["truncated"])
        self.assertEqual(len(fake.graphql_calls("reviewThreads")), 2)
        self.assertEqual(fake.graphql_calls("reviewThreads")[1].value("after"), f"t{THREAD_PAGE}")

    def test_more_than_one_page_of_comments_in_one_thread_comes_back_complete(self):
        n = COMMENT_PAGE * 2 + 13
        comments = [comment_node(i) for i in range(n)]
        comments[-1] = comment_node(n - 1, login="human-late", typename="User")
        doc, _, fake = _fetch(PagingGitHub([_thread(0, comments)]))
        entry = doc["threads"][0]
        self.assertEqual(len(entry["comments"]), n)
        self.assertEqual(entry["comments"][-1]["body"], f"comment {n - 1}")
        self.assertEqual(
            [c["database_id"] for c in entry["comments"]], [1000 + i for i in range(n)]
        )
        # The follow-up pages start where the inline page ended.
        follow = fake.graphql_calls("node(id:")
        self.assertEqual(
            [c.value("after") for c in follow], [f"c{COMMENT_PAGE}", f"c{COMMENT_PAGE * 2}"]
        )
        self.assertFalse(doc["truncated"])

    def test_more_than_thirty_reviews_returns_the_newest(self):
        reviews = [_review(i) for i in range(47)]
        doc, raw, fake = _fetch(PagingGitHub([], reviews=reviews))
        self.assertEqual(len(raw["reviews"]), 47)
        ids = [b["review_id"] for b in doc["review_bodies"]]
        self.assertIn(5046, ids, "the newest review (on the last page) was dropped")
        rest = [c for c in fake.calls if any(a.endswith("/reviews") for a in c.argv)]
        self.assertIn("--paginate", rest[0].argv)

    def test_issue_comments_are_paginated_too(self):
        comments = [
            {
                "id": i,
                "user": {"login": "h", "type": "User"},
                "body": f"ic {i}",
                "created_at": "2026-09-23T00:00:00Z",
                "html_url": "u",
            }
            for i in range(65)
        ]
        doc, _, _ = _fetch(PagingGitHub([], issue_comments=comments))
        issue = [t for t in doc["threads"] if t["source"] == "issue-comment"]
        self.assertEqual(len(issue), 65)

    def test_stalled_cursor_raises_rather_than_looping_or_stopping_short(self):
        def handler(call: GhCall):
            conn = {
                "totalCount": 200,
                "pageInfo": {"hasNextPage": True, "endCursor": "same"},
                "nodes": [
                    {"id": "PRRT_x", "comments": {"totalCount": 0, "nodes": [], "pageInfo": {}}}
                ],
            }
            return ok({"data": {"repository": {"pullRequest": {"reviewThreads": conn}}}})

        with self.assertRaisesRegex(GhError, "did not advance"):
            fetch_review_threads(GhCLI(run_func=FakeGh(handler)), "o", "r", 1)

    def test_missing_cursor_with_has_next_page_raises(self):
        def handler(call: GhCall):
            conn = {
                "totalCount": 5,
                "pageInfo": {"hasNextPage": True, "endCursor": None},
                "nodes": [],
            }
            return ok({"data": {"repository": {"pullRequest": {"reviewThreads": conn}}}})

        with self.assertRaises(GhError):
            fetch_review_threads(GhCLI(run_func=FakeGh(handler)), "o", "r", 1)

    def test_count_mismatch_is_flagged_truncated_not_reported_clean(self):
        def handler(call: GhCall):
            if "reviewThreads" in call.query:
                conn = {
                    "totalCount": 3,
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "nodes": [
                        {
                            "id": "PRRT_1",
                            "comments": {
                                "totalCount": 1,
                                "pageInfo": {"hasNextPage": False},
                                "nodes": [comment_node(1)],
                            },
                        }
                    ],
                }
                return ok({"data": {"repository": {"pullRequest": {"reviewThreads": conn}}}})
            return ok([[]])

        doc, _ = fetch_review_threads(GhCLI(run_func=FakeGh(handler)), "o", "r", 1)
        self.assertTrue(doc["truncated"])

    def test_explicit_zero_comment_count_with_nodes_present_is_truncated(self):
        # An explicit totalCount: 0 alongside a collected node used to be
        # masked by `or len(nodes)`, which made the comparison vacuous
        # (len(nodes) != len(nodes) is always False). It must fail closed.
        def handler(call: GhCall):
            if "reviewThreads" in call.query:
                conn = {
                    "totalCount": 1,
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "nodes": [
                        {
                            "id": "PRRT_1",
                            "comments": {
                                "totalCount": 0,
                                "pageInfo": {"hasNextPage": False},
                                "nodes": [comment_node(1)],
                            },
                        }
                    ],
                }
                return ok({"data": {"repository": {"pullRequest": {"reviewThreads": conn}}}})
            return ok([[]])

        doc, _ = fetch_review_threads(GhCLI(run_func=FakeGh(handler)), "o", "r", 1)
        self.assertTrue(doc["truncated"])

    def test_missing_per_thread_comment_count_is_truncated(self):
        # A comments connection with no totalCount key at all is a response
        # GitHub did not fully describe, not "trust the nodes we got".
        def handler(call: GhCall):
            if "reviewThreads" in call.query:
                conn = {
                    "totalCount": 1,
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "nodes": [
                        {
                            "id": "PRRT_1",
                            "comments": {
                                "pageInfo": {"hasNextPage": False},
                                "nodes": [comment_node(1)],
                            },
                        }
                    ],
                }
                return ok({"data": {"repository": {"pullRequest": {"reviewThreads": conn}}}})
            return ok([[]])

        doc, _ = fetch_review_threads(GhCLI(run_func=FakeGh(handler)), "o", "r", 1)
        self.assertTrue(doc["truncated"])

    def test_missing_top_level_thread_count_is_truncated(self):
        def handler(call: GhCall):
            if "reviewThreads" in call.query:
                conn = {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []}
                return ok({"data": {"repository": {"pullRequest": {"reviewThreads": conn}}}})
            return ok([[]])

        doc, _ = fetch_review_threads(GhCLI(run_func=FakeGh(handler)), "o", "r", 1)
        self.assertTrue(doc["truncated"])
        self.assertEqual(doc["threads"], [])

    def test_graphql_comment_with_null_database_id_fails_the_fetch(self):
        # threads.json promises every comment a database_id; a null
        # databaseId from GraphQL must not serialize through silently, the
        # same guarantee _rest_entry already enforces for REST items.
        def handler(call: GhCall):
            if "reviewThreads" in call.query:
                bad = {**comment_node(1), "databaseId": None}
                conn = {
                    "totalCount": 1,
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "nodes": [
                        {
                            "id": "PRRT_1",
                            "comments": {
                                "totalCount": 1,
                                "pageInfo": {"hasNextPage": False},
                                "nodes": [bad],
                            },
                        }
                    ],
                }
                return ok({"data": {"repository": {"pullRequest": {"reviewThreads": conn}}}})
            return ok([[]])

        with self.assertRaisesRegex(GhError, "no databaseId"):
            fetch_review_threads(GhCLI(run_func=FakeGh(handler)), "o", "r", 1)

    def test_pr_not_found_is_an_error_not_an_empty_result(self):
        # Structurally valid, semantically empty: a wrong PR number must not
        # read as "this PR has no threads".
        def handler(call: GhCall):
            return ok({"data": {"repository": {"pullRequest": None}}})

        with self.assertRaisesRegex(GhError, "no repository.pullRequest"):
            fetch_review_threads(GhCLI(run_func=FakeGh(handler)), "o", "r", 999)

    def test_zero_threads_is_a_valid_empty_result(self):
        doc, _, _ = _fetch(PagingGitHub([]))
        self.assertEqual(doc["threads"], [])
        self.assertEqual(doc["counts"]["total"], 0)
        self.assertFalse(doc["truncated"])

    def test_fetch_thread_comments_refuses_a_short_chain(self):
        # An incomplete chain can hide this run's earlier reply, and the
        # caller would post a duplicate; a count mismatch must fail.
        def handler(call: GhCall):
            conn = {
                "totalCount": 5,
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [comment_node(0), comment_node(1)],
            }
            return ok({"data": {"node": {"comments": conn}}})

        with self.assertRaisesRegex(GhError, "fetched 2 of 5"):
            fetch_thread_comments(GhCLI(run_func=FakeGh(handler)), "PRRT_0")

    def test_fetch_thread_comments_refuses_a_missing_count(self):
        # No totalCount key at all must not read as "0 reported, 0 fetched,
        # clean" — GitHub not describing the count is itself a failure.
        def handler(call: GhCall):
            conn = {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []}
            return ok({"data": {"node": {"comments": conn}}})

        with self.assertRaisesRegex(GhError, "fetched 0 of None"):
            fetch_thread_comments(GhCLI(run_func=FakeGh(handler)), "PRRT_0")

    def test_fetch_thread_comments_refuses_a_null_database_id(self):
        def handler(call: GhCall):
            bad = {**comment_node(0), "databaseId": None}
            conn = {
                "totalCount": 1,
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [bad],
            }
            return ok({"data": {"node": {"comments": conn}}})

        with self.assertRaisesRegex(GhError, "no databaseId"):
            fetch_thread_comments(GhCLI(run_func=FakeGh(handler)), "PRRT_0")

    def test_fetch_thread_comments_follows_every_page(self):
        n = COMMENT_PAGE + 5
        gh = GhCLI(run_func=FakeGh(PagingGitHub([_thread(0, [comment_node(i) for i in range(n)])])))
        self.assertEqual(len(fetch_thread_comments(gh, "PRRT_0")), n)


if __name__ == "__main__":
    unittest.main()
