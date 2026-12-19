"""Tests for workflow.review_rounds helpers and build_pr_rounds round assignment.

Tests for workflow.review_rounds and the ./bin/workflow review-rounds subcommand.

Covers:
- Round assignment from Copilot review commit OIDs (other bots never open a round)
- line and original_line kept separate
- Stale summary.json / pr<N>.json removed before a run
- CLI: --prs parsing/dedupe, --recent bounds and count check, --min-threads defaults
- Null round for threads whose commit is not in any bot review
- Bot vs human classification by __typename (not login)
- Thread pagination (truncated -> exit 1)
- Reviews pagination and count-check (truncated -> exit 1)
- Comment count-check per thread (truncated -> exit 1)
- Commit pagination via REST
- --min-threads filter in summary.json
- Body truncation at 1500 chars
- unplaced_threads count in summary (not in round0 or later)
- review_bodies count in summary (bot reviews with non-empty body)
- Sad paths: API failure, truncated pagination
"""

from __future__ import annotations

import unittest
from typing import Any

from tests.fixtures import TempDirMixin
from tests.workflow_tests.helpers.review_rounds import (
    FakeGhTransport,
    _bot_review,
    _commit_page,
    _new_gh,
    _other_bot_review,
    _reviews_response,
    _setup_pr,
    _thread_node,
    _threads_response,
)
from workflow.review_rounds import _author_kind, _is_bot, _truncate, build_pr_rounds


def _human_review(oid: str, *, submitted_at: str = "2024-01-01T01:00:00Z") -> dict[str, Any]:
    return {
        "author": {"login": "alice", "__typename": "User"},
        "state": "APPROVED",
        "submittedAt": submitted_at,
        "commit": {"oid": oid},
        "body": "",
    }


# ---------------------------------------------------------------------------
# Unit tests: helper functions
# ---------------------------------------------------------------------------


class TestHelpers(unittest.TestCase):
    def test_is_bot_true(self) -> None:
        self.assertTrue(_is_bot({"__typename": "Bot", "login": "github-code-quality"}))

    def test_is_bot_false_for_user(self) -> None:
        self.assertFalse(_is_bot({"__typename": "User", "login": "alice"}))

    def test_is_bot_false_for_none(self) -> None:
        self.assertFalse(_is_bot(None))

    def test_is_bot_false_for_bot_in_login_but_user_typename(self) -> None:
        # Classification MUST use __typename, not login suffix.
        self.assertFalse(_is_bot({"__typename": "User", "login": "notabot[bot]"}))

    def test_author_kind_bot(self) -> None:
        comments = [{"author": {"__typename": "Bot", "login": "copilot[bot]"}}]
        self.assertEqual(_author_kind(comments), "bot")

    def test_author_kind_human(self) -> None:
        comments = [{"author": {"__typename": "User", "login": "alice"}}]
        self.assertEqual(_author_kind(comments), "human")

    def test_author_kind_empty(self) -> None:
        self.assertEqual(_author_kind([]), "human")

    def test_truncate_short(self) -> None:
        self.assertEqual(_truncate("hello", 10), "hello")

    def test_truncate_long(self) -> None:
        result = _truncate("a" * 1600, 1500)
        self.assertEqual(len(result), 1501)  # 1500 + ellipsis char
        self.assertTrue(result.endswith("…"))


# ---------------------------------------------------------------------------
# Integration tests: build_pr_rounds
# ---------------------------------------------------------------------------


class TestBuildPRRounds(TempDirMixin, unittest.TestCase):
    def test_basic_round_assignment(self) -> None:
        """Threads are assigned round by their first comment's originalCommit.oid."""
        oid0 = "aaaa0000" * 5
        oid1 = "bbbb1111" * 5
        fake = FakeGhTransport()
        _setup_pr(
            fake,
            reviews=[
                _bot_review(oid0, submitted_at="2024-01-01T00:00:00Z"),
                _bot_review(oid1, submitted_at="2024-01-02T00:00:00Z"),
            ],
            threads=[
                _thread_node("T1", oid=oid0),
                _thread_node("T2", oid=oid1),
                _thread_node("T3", oid="unknown"),
            ],
            commits=[(oid0, "fix: r0"), (oid1, "fix: r1")],
            title="My PR",
        )

        gh = _new_gh(fake)
        result = build_pr_rounds(gh, "owner", "repo", 42)

        self.assertEqual(result.pr, 42)
        self.assertEqual(result.title, "My PR")
        self.assertFalse(result.truncated)
        self.assertEqual(len(result.rounds), 2)
        self.assertEqual(result.rounds[0].round, 0)
        self.assertEqual(result.rounds[0].commit, oid0)
        self.assertEqual(result.rounds[1].round, 1)
        self.assertEqual(result.rounds[1].commit, oid1)

        by_id = {t.thread_id: t for t in result.threads}
        self.assertEqual(by_id["T1"].round, 0)
        self.assertEqual(by_id["T2"].round, 1)
        self.assertIsNone(by_id["T3"].round)

    def test_null_round_for_unreviewed_commit(self) -> None:
        """A thread whose oid isn't in any bot review round gets round=None."""
        oid_known = "cccc2222" * 5
        fake = FakeGhTransport()
        _setup_pr(
            fake,
            reviews=[_bot_review(oid_known)],
            threads=[_thread_node("T_unmatched", oid="dddd3333" * 5)],
            commits=[(oid_known, "fix")],
        )
        gh = _new_gh(fake)
        result = build_pr_rounds(gh, "owner", "repo", 1)
        self.assertIsNone(result.threads[0].round)

    def test_no_bot_reviews(self) -> None:
        """A PR with only human reviews has no rounds; threads get round=None."""
        oid = "eeee4444" * 5
        fake = FakeGhTransport()
        _setup_pr(
            fake,
            reviews=[_human_review(oid)],
            threads=[_thread_node("T_human", oid=oid)],
            commits=[(oid, "feat: stuff")],
        )
        gh = _new_gh(fake)
        result = build_pr_rounds(gh, "owner", "repo", 1)
        self.assertEqual(len(result.rounds), 0)
        self.assertIsNone(result.threads[0].round)

    def test_code_quality_only_push_opens_no_round(self) -> None:
        """A non-Copilot bot is a bot by __typename, but its review opens no round."""
        oid = "ffff5555" * 5
        fake = FakeGhTransport()
        _setup_pr(
            fake,
            reviews=[_other_bot_review(oid)],
            threads=[_thread_node("T_gcp", oid=oid, author_typename="Bot")],
            commits=[(oid, "fix: something")],
        )
        gh = _new_gh(fake)
        result = build_pr_rounds(gh, "owner", "repo", 7)
        self.assertEqual(result.rounds, [])
        self.assertIsNone(result.threads[0].round)
        self.assertEqual(result.threads[0].author_kind, "bot")
        self.assertEqual(result.other_bot_reviews, 1)

    def test_copilot_and_code_quality_on_one_commit_make_one_round(self) -> None:
        """Only Copilot opens the round; the other bot is counted, not a second round."""
        oid0 = "abab0000" * 5
        oid1 = "cdcd1111" * 5
        fake = FakeGhTransport()
        _setup_pr(
            fake,
            reviews=[
                _other_bot_review(oid0, submitted_at="2024-01-01T00:00:00Z"),
                _bot_review(oid0, submitted_at="2024-01-01T00:05:00Z"),
                # A later code-quality-only push: still no round.
                _other_bot_review(
                    oid1, login="github-actions", submitted_at="2024-01-02T00:00:00Z"
                ),
            ],
            threads=[_thread_node("T1", oid=oid0), _thread_node("T2", oid=oid1)],
            commits=[(oid0, "feat"), (oid1, "fix")],
        )
        gh = _new_gh(fake)
        result = build_pr_rounds(gh, "owner", "repo", 8)
        self.assertEqual([r.commit for r in result.rounds], [oid0])
        self.assertEqual(result.threads[0].round, 0)
        self.assertIsNone(result.threads[1].round)
        self.assertEqual(result.other_bot_reviews, 2)

    def test_user_with_copilot_login_opens_no_round(self) -> None:
        """Copilot is identified by __typename AND login, never by login alone."""
        oid = "efef2222" * 5
        impostor = {
            "author": {"login": "copilot-pull-request-reviewer", "__typename": "User"},
            "state": "COMMENTED",
            "submittedAt": "2024-01-01T00:00:00Z",
            "commit": {"oid": oid},
            "body": "",
        }
        fake = FakeGhTransport()
        _setup_pr(fake, reviews=[impostor], threads=[], commits=[(oid, "x")])
        result = build_pr_rounds(_new_gh(fake), "owner", "repo", 9)
        self.assertEqual(result.rounds, [])
        self.assertEqual(result.other_bot_reviews, 0)

    def test_outdated_thread_keeps_line_and_original_line_separate(self) -> None:
        """A null current line is never back-filled from originalLine."""
        oid = "1a1a3333" * 5
        fake = FakeGhTransport()
        _setup_pr(
            fake,
            reviews=[_bot_review(oid)],
            threads=[
                _thread_node("T_old", oid=oid, line=None, original_line=7, outdated=True),
                _thread_node("T_cur", oid=oid, line=12, original_line=10),
            ],
            commits=[(oid, "fix")],
        )
        result = build_pr_rounds(_new_gh(fake), "owner", "repo", 10)
        old, cur = result.threads
        self.assertIsNone(old.line)
        self.assertEqual(old.original_line, 7)
        self.assertTrue(old.outdated)
        self.assertEqual((cur.line, cur.original_line), (12, 10))

    def test_commit_count_mismatch_sets_truncated(self) -> None:
        """REST commits disagreeing with GraphQL's commit count -> truncated (commits)."""
        oid = "2b2b4444" * 5
        fake = FakeGhTransport()
        fake.push_graphql(_reviews_response([_bot_review(oid)], commit_count=300))
        fake.push_graphql(_threads_response([]))
        fake.push_api([_commit_page([(oid, "fix")])])
        result = build_pr_rounds(_new_gh(fake), "owner", "repo", 11)
        self.assertEqual(len(result.truncated_parts), 1)
        self.assertIn("commits", result.truncated_parts[0])
        self.assertIn("250", result.truncated_parts[0])

    def test_user_with_bot_in_login_is_human(self) -> None:
        """A reviewer with __typename=='User' is NOT a bot even if login has [bot]."""
        oid = "aaaa1234" * 5
        user_review = {
            "author": {"login": "notabot[bot]", "__typename": "User"},
            "state": "APPROVED",
            "submittedAt": "2024-01-01T00:00:00Z",
            "commit": {"oid": oid},
            "body": "",
        }
        fake = FakeGhTransport()
        _setup_pr(fake, reviews=[user_review], threads=[], commits=[])
        gh = _new_gh(fake)
        result = build_pr_rounds(gh, "owner", "repo", 2)
        self.assertEqual(len(result.rounds), 0)

    def test_body_truncation(self) -> None:
        """Thread body is truncated to 1500 chars."""
        oid = "bbbb6666" * 5
        long_body = "x" * 2000
        fake = FakeGhTransport()
        _setup_pr(
            fake,
            reviews=[_bot_review(oid)],
            threads=[_thread_node("T_long", oid=oid, body=long_body)],
            commits=[(oid, "fix")],
        )
        gh = _new_gh(fake)
        result = build_pr_rounds(gh, "owner", "repo", 3)
        self.assertLessEqual(len(result.threads[0].body), 1501)
        self.assertTrue(result.threads[0].body.endswith("…"))

    def test_replies_limited_to_three(self) -> None:
        """Only the first 3 replies (comments[1:4]) are captured."""
        oid = "cccc7777" * 5
        fake = FakeGhTransport()
        # Build a thread with 6 comments (1 body + 5 replies)
        thread = {
            "id": "T_replies",
            "isResolved": False,
            "isOutdated": False,
            "path": "src/a.py",
            "line": 1,
            # originalLine is not a thread-level field; it lives on the comment node.
            "comments": {
                "totalCount": 6,
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [
                    {
                        "author": {"login": "bot", "__typename": "Bot"},
                        "body": f"comment {i}",
                        "databaseId": i + 1,
                        "createdAt": "2024-01-01T00:00:00Z",
                        "url": "https://example.com",
                        "originalLine": 1,
                        "originalCommit": {"oid": oid},
                    }
                    for i in range(6)
                ],
            },
        }
        fake.push_graphql(_reviews_response([_bot_review(oid)], commit_count=1))
        fake.push_graphql(_threads_response([thread]))
        fake.push_api([_commit_page([(oid, "fix")])])

        gh = _new_gh(fake)
        result = build_pr_rounds(gh, "owner", "repo", 4)
        self.assertEqual(len(result.threads[0].replies), 3)

    def test_thread_pagination(self) -> None:
        """Two pages of threads are merged correctly."""
        oid = "dddd8888" * 5
        fake = FakeGhTransport()
        fake.push_graphql(_reviews_response([_bot_review(oid)], commit_count=1))
        # Page 1 of threads: has_next=True
        fake.push_graphql(
            _threads_response(
                [_thread_node("T_p1", oid=oid)],
                total=2,
                has_next=True,
                cursor="cursor1",
            )
        )
        # Page 2 of threads: no more pages
        fake.push_graphql(
            _threads_response(
                [_thread_node("T_p2", oid=oid)],
                total=2,
                has_next=False,
            )
        )
        fake.push_api([_commit_page([(oid, "fix")])])

        gh = _new_gh(fake)
        result = build_pr_rounds(gh, "owner", "repo", 5)
        thread_ids = [t.thread_id for t in result.threads]
        self.assertIn("T_p1", thread_ids)
        self.assertIn("T_p2", thread_ids)
        self.assertFalse(result.truncated)

    def test_reviews_count_mismatch_sets_truncated(self) -> None:
        """reviews totalCount mismatch -> truncated=True."""
        oid = "eeee9999" * 5
        fake = FakeGhTransport()
        # Claims 200 but only returns 1 node with no next page -> count mismatch
        fake.push_graphql(
            _reviews_response(
                [_bot_review(oid)],
                total=200,
                has_next=False,
                commit_count=0,
            )
        )
        fake.push_graphql(_threads_response([]))
        fake.push_api([_commit_page([])])

        gh = _new_gh(fake)
        result = build_pr_rounds(gh, "owner", "repo", 6)
        self.assertEqual(result.truncated_parts, ["reviews"])

    def test_threads_count_mismatch_sets_truncated(self) -> None:
        """reviewThreads totalCount mismatch -> truncated=True."""
        oid = "ffff0000" * 5
        fake = FakeGhTransport()
        fake.push_graphql(_reviews_response([_bot_review(oid)], commit_count=1))
        # Threads: claims 10 but only returns 1 with no next page
        fake.push_graphql(
            _threads_response(
                [_thread_node("T1", oid=oid)],
                total=10,
                has_next=False,
            )
        )
        fake.push_api([_commit_page([(oid, "fix")])])

        gh = _new_gh(fake)
        result = build_pr_rounds(gh, "owner", "repo", 7)
        self.assertEqual(result.truncated_parts, ["threads"])

    def test_thread_comments_count_mismatch_sets_truncated(self) -> None:
        """Per-thread comments totalCount mismatch -> truncated=True."""
        oid = "aaaa1111" * 5
        fake = FakeGhTransport()
        fake.push_graphql(_reviews_response([_bot_review(oid)], commit_count=1))
        # Thread claims 5 comments but only has 1 in nodes, no next page
        thread = _thread_node("T_short_comments", oid=oid, comment_total=5)
        fake.push_graphql(_threads_response([thread]))
        fake.push_api([_commit_page([(oid, "fix")])])

        gh = _new_gh(fake)
        result = build_pr_rounds(gh, "owner", "repo", 8)
        self.assertEqual(result.truncated_parts, ["threads"])

    def test_api_failure_raises(self) -> None:
        """A graphql error from the API raises GhError."""
        from core.gh_cli import GhError

        fake = FakeGhTransport()
        fake.push_graphql_error("API rate limit exceeded")

        gh = _new_gh(fake)
        with self.assertRaises(GhError):
            build_pr_rounds(gh, "owner", "repo", 99)

    def test_review_bodies_counted(self) -> None:
        """Bot reviews with non-empty body are counted as review_bodies."""
        oid = "bbbb2222" * 5
        fake = FakeGhTransport()
        _setup_pr(
            fake,
            reviews=[
                _bot_review(oid, body="This is a summary"),  # has body
                _bot_review(oid, body=""),  # no body
                _human_review(oid),  # human, ignored
            ],
            threads=[],
            commits=[],
        )
        gh = _new_gh(fake)
        result = build_pr_rounds(gh, "owner", "repo", 9)
        self.assertEqual(result.review_bodies_count, 1)
