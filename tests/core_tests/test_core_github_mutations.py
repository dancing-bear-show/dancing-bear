"""Tests for core.github: reply/resolve mutations and the GhCLI plumbing they rely on.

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
    forged_run_marker,
    has_run_marker,
    mark_body,
    reply_and_resolve,
    reply_to_thread,
    resolve_owner_repo,
    resolve_thread,
    run_marker,
    viewer_login,
)
from tests.core_tests.github_fakes import (
    FakeGh,
    GhCall,
    ok,
)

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
