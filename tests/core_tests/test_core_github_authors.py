"""Tests for core.github: author classification and Copilot-reviewer detection.

Each correctness test pins a defect a hand-written implementation in this repo
actually had — bin/pr-assistant or a workflow's prose — and fails if the fix is
reverted. The fixtures page like GitHub does, so "complete" means every page
was followed, not that the fixture happened to fit in one response.
"""

from __future__ import annotations

import unittest

from core.github import (
    classify_author,
    is_copilot_reviewer,
)
from tests.core_tests.github_fakes import (
    PagingGitHub,
    _fetch,
    _thread,
    comment_node,
)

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


if __name__ == "__main__":
    unittest.main()
