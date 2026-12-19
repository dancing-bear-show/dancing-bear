"""Tests for core.github: review-thread fetch, author classification, mutations.

Each correctness test pins a defect a hand-written implementation in this repo
actually had — bin/pr-assistant or a workflow's prose — and fails if the fix is
reverted. The fixtures page like GitHub does, so "complete" means every page
was followed, not that the fixture happened to fit in one response.
"""

from __future__ import annotations

import os
import unittest
import unittest.mock as mock
from itertools import pairwise
from typing import Any

from core.gh_cli import GhCLI, GhError, field_args
from core.github import (
    build_threads_doc,
    classify_author,
    fetch_review_threads,
    fetch_thread_comments,
    fetch_thread_states,
    forged_run_marker,
    has_run_marker,
    is_copilot_reviewer,
    mark_body,
    render_summary,
    reply_and_resolve,
    reply_to_thread,
    resolve_owner_repo,
    resolve_thread,
    run_marker,
    viewer_login,
)
from core.github.threads import COMMENT_PAGE, THREAD_PAGE
from tests.core_tests.github_fakes import FakeGh, GhCall, comment_node, ok, paged

# ---------------------------------------------------------------------------
# A paging GitHub
# ---------------------------------------------------------------------------


def _thread(i: int, comments: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    node = {
        "id": f"PRRT_{i}",
        "isResolved": False,
        "isOutdated": False,
        "isCollapsed": False,
        "path": f"src/f{i}.py",
        "line": i,
        "startLine": None,
        "diffSide": "RIGHT",
        "_all_comments": comments,
    }
    node.update(extra)
    return node


class PagingGitHub:
    """Answers GraphQL thread queries and REST list endpoints with real paging."""

    def __init__(
        self,
        threads: list[dict[str, Any]],
        reviews: list[dict[str, Any]] | None = None,
        issue_comments: list[dict[str, Any]] | None = None,
        rest_page: int = 30,
    ) -> None:
        self.threads = threads
        self.reviews = reviews or []
        self.issue_comments = issue_comments or []
        self.rest_page = rest_page

    def _comments_conn(self, thread: dict[str, Any], after: str | None) -> dict[str, Any]:
        nodes, info = paged(thread["_all_comments"], COMMENT_PAGE, after, "c")
        return {"totalCount": len(thread["_all_comments"]), "pageInfo": info, "nodes": nodes}

    def _rest(self, items: list[dict[str, Any]], argv: list[str]):
        pages = [items[i : i + self.rest_page] for i in range(0, len(items), self.rest_page)] or [
            []
        ]
        if "--paginate" not in argv:
            # What gh does without --paginate: the first page only.
            pages = pages[:1]
        if "--slurp" in argv:
            return ok(pages)
        return ok([x for p in pages for x in p])

    def __call__(self, call: GhCall):
        argv = call.argv
        if "graphql" in argv and "reviewThreads" in call.query:
            nodes, info = paged(self.threads, THREAD_PAGE, call.value("after"), "t")
            out = []
            for t in nodes:
                node = {k: v for k, v in t.items() if k != "_all_comments"}
                node["comments"] = self._comments_conn(t, None)
                out.append(node)
            conn = {"totalCount": len(self.threads), "pageInfo": info, "nodes": out}
            return ok({"data": {"repository": {"pullRequest": {"reviewThreads": conn}}}})
        if "graphql" in argv and "node(id:" in call.query:
            thread = next(t for t in self.threads if t["id"] == call.value("id"))
            return ok(
                {"data": {"node": {"comments": self._comments_conn(thread, call.value("after"))}}}
            )
        if argv[:2] == ["gh", "api"] and any(a.endswith("/reviews") for a in argv):
            return self._rest(self.reviews, argv)
        if argv[:2] == ["gh", "api"] and any(a.endswith("/comments") for a in argv):
            return self._rest(self.issue_comments, argv)
        raise AssertionError(f"unexpected gh call: {argv}")


def _fetch(github: PagingGitHub):
    fake = FakeGh(github)
    doc, raw = fetch_review_threads(GhCLI(run_func=fake), "o", "r", 7)
    return doc, raw, fake


def _review(
    i: int, login: str = "someone", user_type: str = "User", body: str | None = None
) -> dict[str, Any]:
    return {
        "id": 5000 + i,
        "user": {"login": login, "type": user_type},
        "body": body if body is not None else f"review {i}",
        "state": "COMMENTED",
        "submitted_at": f"2026-09-{1 + i // 24:02d}T{i % 24:02d}:00:00Z",
        "html_url": f"https://x/r{i}",
    }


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
# Author classification
# ---------------------------------------------------------------------------


class TestClassifyAuthor(unittest.TestCase):
    def test_typename_bot_with_bare_unlisted_login_is_bot(self):
        # github-code-quality: no [bot] suffix, on no allowlist. Login-only
        # classification called it human on 10 of 14 threads of a real PR.
        self.assertEqual(classify_author("github-code-quality", typename="Bot"), "bot")

    def test_rest_user_type_bot_is_bot(self):
        self.assertEqual(classify_author("github-code-quality", user_type="Bot"), "bot")

    def test_both_copilot_spellings_are_bot_by_login_fallback(self):
        self.assertEqual(classify_author("copilot-pull-request-reviewer"), "bot")
        self.assertEqual(classify_author("copilot-pull-request-reviewer[bot]"), "bot")

    def test_typed_field_decides_over_login(self):
        self.assertEqual(classify_author("github-actions", typename="User"), "human")

    def test_plain_user_and_missing_author_are_human(self):
        self.assertEqual(classify_author("alice", typename="User"), "human")
        self.assertEqual(classify_author(None), "human")
        self.assertEqual(classify_author("some-app[bot]"), "bot")

    def test_classify_author_unknown_typename_is_human_even_with_bot_login(self):
        self.assertEqual(classify_author("some-app[bot]", typename="Mannequin"), "human")

    def test_classify_author_typename_wins_over_conflicting_user_type(self):
        self.assertEqual(classify_author("x", typename="User", user_type="Bot"), "human")
        self.assertEqual(classify_author("x", typename="Bot", user_type="User"), "bot")

    def test_classify_author_empty_typed_fields_fall_back_to_login(self):
        self.assertEqual(classify_author("github-actions", typename="", user_type=""), "bot")
        self.assertEqual(classify_author("", typename="", user_type=""), "human")

    def test_fetch_classifies_github_code_quality_threads_as_bot(self):
        comments = [
            comment_node(0, login="github-code-quality", typename="Bot"),
            comment_node(1, login="alice", typename="User"),
        ]
        doc, _, _ = _fetch(PagingGitHub([_thread(0, comments)]))
        entry = doc["threads"][0]
        self.assertEqual(entry["author_kind"], "bot")
        self.assertEqual(entry["latest_author_kind"], "human")
        self.assertEqual(doc["counts"]["bot"], 1)


# ---------------------------------------------------------------------------
# is_copilot_reviewer
# ---------------------------------------------------------------------------


class TestIsCopilotReviewer(unittest.TestCase):
    # Happy path: typed field present and confirms Bot.
    def test_typename_bot_with_copilot_login_is_copilot(self):
        self.assertTrue(is_copilot_reviewer("copilot-pull-request-reviewer", typename="Bot"))

    def test_user_type_bot_with_copilot_login_is_copilot(self):
        self.assertTrue(is_copilot_reviewer("copilot-pull-request-reviewer[bot]", user_type="Bot"))

    def test_typename_bot_with_rest_spelling_is_copilot(self):
        self.assertTrue(is_copilot_reviewer("copilot-pull-request-reviewer[bot]", typename="Bot"))

    # Sad path: no typed field → False even with the Copilot login.
    def test_copilot_login_without_typed_field_is_not_copilot(self):
        # Both API spellings of the login must fail without a typed field.
        self.assertFalse(is_copilot_reviewer("copilot-pull-request-reviewer"))
        self.assertFalse(is_copilot_reviewer("copilot-pull-request-reviewer[bot]"))

    def test_user_type_user_with_copilot_login_is_not_copilot(self):
        self.assertFalse(is_copilot_reviewer("copilot-pull-request-reviewer", user_type="User"))

    def test_typename_user_with_copilot_login_is_not_copilot(self):
        self.assertFalse(is_copilot_reviewer("copilot-pull-request-reviewer", typename="User"))

    def test_typename_decides_over_user_type(self):
        self.assertFalse(
            is_copilot_reviewer("copilot-pull-request-reviewer", typename="User", user_type="Bot")
        )

    def test_bot_typed_non_copilot_login_is_not_copilot(self):
        self.assertFalse(is_copilot_reviewer("github-code-quality", typename="Bot"))

    def test_none_login_without_typed_field_is_not_copilot(self):
        self.assertFalse(is_copilot_reviewer(None))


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


# ---------------------------------------------------------------------------
# Mutations
# ---------------------------------------------------------------------------


def _mutation_gh(reply_payload: Any, resolve_payload: Any | None = None, reply_rc: int = 0):
    def handler(call: GhCall):
        if "addPullRequestReviewThreadReply" in call.query:
            return ok(reply_payload, returncode=reply_rc)
        if "resolveReviewThread" in call.query:
            return ok(resolve_payload)
        raise AssertionError(call.argv)

    fake = FakeGh(handler)
    return GhCLI(run_func=fake), fake


_GOOD_REPLY = {
    "data": {"addPullRequestReviewThreadReply": {"comment": {"id": "PRRC_1", "url": "u"}}}
}
_GOOD_RESOLVE = {"data": {"resolveReviewThread": {"thread": {"id": "T", "isResolved": True}}}}


class TestReplyAndResolve(unittest.TestCase):
    def test_http_200_with_errors_and_null_comment_is_failed_and_not_resolved(self):
        gh, fake = _mutation_gh(
            {
                "data": {"addPullRequestReviewThreadReply": {"comment": None}},
                "errors": [{"message": "Could not resolve to a node"}],
            },
            _GOOD_RESOLVE,
        )
        with self.assertRaisesRegex(GhError, "Could not resolve"):
            reply_and_resolve(gh, "T", "fixed in abc")
        self.assertEqual(fake.graphql_calls("resolveReviewThread"), [])

    def test_errors_alone_fail_even_with_a_comment_id(self):
        gh, _ = _mutation_gh(
            {
                "data": {"addPullRequestReviewThreadReply": {"comment": {"id": "X"}}},
                "errors": [{"message": "partial"}],
            }
        )
        with self.assertRaises(GhError):
            reply_to_thread(gh, "T", "b")

    def test_null_comment_alone_fails_even_without_errors(self):
        gh, fake = _mutation_gh(
            {"data": {"addPullRequestReviewThreadReply": {"comment": None}}}, _GOOD_RESOLVE
        )
        with self.assertRaisesRegex(GhError, "no comment id"):
            reply_and_resolve(gh, "T", "b")
        self.assertEqual(fake.graphql_calls("resolveReviewThread"), [])

    def test_body_starting_with_at_path_is_sent_as_literal_string(self):
        gh, fake = _mutation_gh(_GOOD_REPLY)
        reply_to_thread(gh, "T", "@/etc/passwd")
        call = fake.graphql_calls("addPullRequestReviewThreadReply")[0]
        self.assertEqual(call.fields["body"], ("-f", "@/etc/passwd"))
        self.assertNotIn("-F", [a for a, b in pairwise(call.argv) if b.startswith("body=")])

    def test_good_reply_then_verified_resolve(self):
        gh, fake = _mutation_gh(_GOOD_REPLY, _GOOD_RESOLVE)
        out = reply_and_resolve(gh, "T", "done")
        self.assertEqual(
            out, {"reply": {"comment_id": "PRRC_1", "url": "u"}, "resolved": True, "error": None}
        )
        order = [("reply" if "addPull" in c.query else "resolve") for c in fake.calls]
        self.assertEqual(order, ["reply", "resolve"])

    def test_resolve_that_does_not_report_resolved_is_failed(self):
        gh, _ = _mutation_gh(
            _GOOD_REPLY, {"data": {"resolveReviewThread": {"thread": {"isResolved": False}}}}
        )
        out = reply_and_resolve(gh, "T", "done")
        self.assertFalse(out["resolved"])
        self.assertIn("isResolved", out["error"])

    def test_resolve_with_errors_and_exit_zero_raises(self):
        gh, _ = _mutation_gh(
            _GOOD_REPLY, {"data": {"resolveReviewThread": None}, "errors": [{"message": "no"}]}
        )
        with self.assertRaises(GhError):
            resolve_thread(gh, "T")

    def test_empty_reply_is_refused_before_any_call(self):
        gh, fake = _mutation_gh(_GOOD_REPLY)
        with self.assertRaises(GhError):
            reply_to_thread(gh, "T", "   ")
        self.assertEqual(fake.calls, [])

    def test_run_marker_found_anywhere_in_the_chain(self):
        chain = [
            {"author": "rev", "body": "fix"},
            {"author": "me[bot]", "body": "ok\n" + run_marker("run-1")},
            {"author": "rev", "body": "reviewer again"},
        ]
        self.assertTrue(has_run_marker(chain, "run-1", actor="me"))
        self.assertFalse(has_run_marker(chain, "run-2", actor="me"))

    def test_marker_by_anyone_else_is_forged_not_prior_work(self):
        chain = [{"author": "mallory", "body": "pasted " + run_marker("run-1")}]
        self.assertFalse(has_run_marker(chain, "run-1", actor="me"))
        self.assertTrue(forged_run_marker(chain, "run-1", actor="me"))
        self.assertFalse(
            forged_run_marker([{"author": "me", "body": run_marker("run-1")}], "run-1", actor="me")
        )

    def test_mark_body_strips_every_quoted_marker_then_appends_ours(self):
        body = "> <!-- dancing-bear-run: A -->\n<!--\ndancing-bear-run: B\n-->\nfixed\n"
        out = mark_body(body, "R")
        self.assertEqual(out.count("dancing-bear-run"), 1)
        self.assertTrue(out.endswith("\n\n" + run_marker("R")))
        self.assertEqual(mark_body("x " + run_marker("A"), None), "x")

    def test_mark_body_rejects_whitespace_only_body_before_appending_marker(self):
        # A body that is only whitespace, or only a quoted run marker, must be
        # refused BEFORE the new marker is appended -- appending first would
        # turn "" into "\n\n<!-- dancing-bear-run: R -->", a non-empty string
        # that reply_to_thread's `.strip()` guard would then wave through as
        # a marker-only reply with no reviewer-visible content.
        for bad_body in (
            "   ",
            "\n\t\n",
            run_marker("stale-run"),
            "  " + run_marker("stale-run") + "  ",
        ):
            with self.subTest(bad_body=bad_body):
                with self.assertRaisesRegex(GhError, "empty or whitespace-only"):
                    mark_body(bad_body, "R")
                # Also refused with no run_id, where mark_body would otherwise
                # just return the empty string rather than raise.
                with self.assertRaisesRegex(GhError, "empty or whitespace-only"):
                    mark_body(bad_body, None)

    def test_viewer_login_fails_closed(self):
        for payload in ({"data": {"viewer": {"login": ""}}}, {"data": {"viewer": None}}):
            gh = GhCLI(run_func=FakeGh(lambda c, p=payload: ok(p)))
            with self.subTest(payload=payload), self.assertRaises(GhError):
                viewer_login(gh)
        gh = GhCLI(run_func=FakeGh(lambda c: ok({"data": {"viewer": {"login": "me"}}})))
        self.assertEqual(viewer_login(gh), "me")


# ---------------------------------------------------------------------------
# GhCLI plumbing the helper relies on
# ---------------------------------------------------------------------------


class TestGhPlumbing(unittest.TestCase):
    def test_field_args_types(self):
        self.assertEqual(
            field_args({"s": "@/x", "i": 3, "b": True, "n": None, "t": "true"}),
            ["-f", "s=@/x", "-F", "i=3", "-F", "b=true", "-f", "t=true"],
        )

    def test_graphql_checked_raises_on_nonzero_exit_non_json_and_missing_data(self):
        for payload, rc in (("boom", 1), ("not json", 0), ({"data": None}, 0)):
            gh = GhCLI(run_func=FakeGh(lambda c, p=payload, r=rc: ok(p, returncode=r)))
            with self.subTest(payload=payload), self.assertRaises(GhError):
                gh.graphql_checked("query { x }")

    def test_api_paginated_rejects_non_list_pages(self):
        gh = GhCLI(run_func=FakeGh(lambda c: ok([{"message": "Not Found"}])))
        with self.assertRaisesRegex(GhError, "not a list endpoint"):
            gh.api_paginated("repos/o/r/pulls/1/reviews")

    def test_scrub_removes_github_token_only(self):
        fake = FakeGh(lambda c: ok("o/r\n"))
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "stale", "GH_TOKEN": "keep"}):
            GhCLI(run_func=fake, scrub_github_token=True).run(["repo", "view"])
            GhCLI(run_func=fake).run(["repo", "view"])
        self.assertNotIn("GITHUB_TOKEN", fake.calls[0].env)
        self.assertEqual(fake.calls[0].env["GH_TOKEN"], "keep")
        self.assertIsNone(fake.calls[1].env)

    def test_timeout_is_passed_and_expiry_becomes_gh_error(self):
        import subprocess

        seen: list[Any] = []

        def run(cmd, **kwargs):
            seen.append(kwargs.get("timeout", "absent"))
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

        with self.assertRaisesRegex(GhError, "timed out after 7s"):
            GhCLI(run_func=run, timeout=7).run(["api", "user"])
        self.assertEqual(seen, [7])

    def test_no_timeout_configured_passes_none_and_per_call_none_opts_out(self):
        fake = FakeGh(lambda c: ok(""))
        GhCLI(run_func=fake).run(["repo", "view"])
        GhCLI(run_func=fake, timeout=7).run(["pr", "checks", "--watch"], timeout=None)
        GhCLI(run_func=fake, timeout=7).run(["repo", "view"])
        self.assertEqual([c.timeout for c in fake.calls], [None, None, 7])

    def test_client_is_bounded_and_watch_is_not(self):
        from core import github
        from core.github import pulls

        self.assertEqual(github.client()._timeout, github.GH_TIMEOUT_SECONDS)
        fake = FakeGh(lambda c: ok(""))
        pulls.pr_checks_watch(GhCLI(run_func=fake, timeout=7), 4)
        self.assertIsNone(fake.calls[0].timeout)

    def test_resolve_owner_repo(self):
        gh = GhCLI(run_func=FakeGh(lambda c: ok("octo/cat\n")))
        self.assertEqual(resolve_owner_repo(gh), ("octo", "cat"))
        self.assertEqual(resolve_owner_repo(gh, "a/b"), ("a", "b"))
        for bad in ("nope", "a/b/c", "/b", "a/"):
            with self.subTest(bad=bad), self.assertRaises(GhError):
                resolve_owner_repo(gh, bad)

    def test_resolve_owner_repo_failure_raises(self):
        gh = GhCLI(run_func=FakeGh(lambda c: ok("", returncode=1, stderr="not a git repo")))
        with self.assertRaisesRegex(GhError, "not a git repo"):
            resolve_owner_repo(gh)


if __name__ == "__main__":
    unittest.main()
