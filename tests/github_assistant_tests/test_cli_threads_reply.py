"""End-to-end CLI wiring for ``./bin/github``: threads reply.

Every test patches ``core.github.client`` (which cli.py's ``_gh()`` calls) to
return a ``GhCLI`` built on a recording fake run function. Then it drives
``github_assistant.cli.main`` with real argv and asserts on:

* the exact ``gh`` argv it produced (so bodies never leak to ``-F``, and no
  resolve mutation fires when a reply reported failure);
* stdout / exit code (the caller-visible surface).

Contract tests (``tests/agentic_cli_contract.py``,
``tests/cli_separator_contract.py``, ``tests/cli_no_subcommand_contract.py``)
cover the ``--agentic`` surface, ``--`` separator behaviour, and the bare-
invocation contract; they live in ``test_agentic.py`` and ``test_contracts.py``
in this directory.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from tests.github_assistant_tests.gh_cli_helpers import (
    ACTOR,
    FakeGhRunner,
    _install_client,
    _posted_body,
    _reply,
    _reply_success_response,
    _resolve_success_response,
    _run_cli,
    _thread_chain_response,
    _viewer_response,
    graphql_variables_of,
)


class TestThreadsReplyBodyFilePassthrough(unittest.TestCase):
    """The reply body must never touch gh's process argv, even for ``@/…`` text.

    ``graphql_checked`` sends the GraphQL request body — query and variables,
    including ``body`` — as JSON on stdin (``gh api graphql --input -``), not
    through ``-f``/``-F`` field flags. A value starting ``@/path`` fed through
    ``-F`` would be read as a local file and its contents posted; stdin JSON
    has no such special-casing at all, so this test pins that the body
    reaches gh only via stdin and appears in no argv token whatsoever.
    """

    def test_body_file_with_at_path_travels_on_stdin_never_in_argv(self):
        # A body that a `-F` reader would treat as a file path, plus a shell
        # command-substitution snippet -- both are the traps this test exists
        # to pin: neither hazard exists once the body travels as JSON on
        # stdin instead of a gh argv token.
        body = "@/etc/passwd $(x)"
        # Fake the reply mutation returning a valid comment. Only one gh call
        # is expected (the reply), and it must not be a resolve.
        fake = FakeGhRunner()
        fake.add(["addPullRequestReviewThreadReply"], **_reply_success_response().__dict__)

        with TemporaryDirectory() as td:
            body_path = Path(td) / "reply.md"
            body_path.write_text(body, encoding="utf-8")
            with _install_client(fake):
                rc, _out, _err = _run_cli(
                    [
                        "threads",
                        "reply",
                        "--thread",
                        "PRT_kwABC",
                        "--body-file",
                        str(body_path),
                    ]
                )

        self.assertEqual(rc, 0, _err)
        self.assertEqual(len(fake.calls), 1)
        call = fake.calls[0]
        # Body reaches gh via stdin JSON variables, verbatim ...
        variables = graphql_variables_of(call.argv, {"input": call.input_text})
        self.assertEqual(variables.get("body"), body)
        # ... and appears nowhere in argv, under any flag or token.
        self.assertFalse(
            any(body in tok or "@/etc/passwd" in tok or "$(x)" in tok for tok in call.argv),
            f"body must never appear in argv: got {call.argv!r}",
        )


class TestThreadsReplyErrorsPayloadBlocksResolve(unittest.TestCase):
    """gh exits 0 on an HTTP 200 with a GraphQL ``errors`` array.

    The reply must be reported as failed and no resolve mutation may fire.
    """

    def test_reply_failure_does_not_call_resolve(self):
        # Payload the spec asks us to handle: HTTP 200, returncode 0, but the
        # response includes a GraphQL errors array. GhCLI.graphql_checked
        # raises GhError on this, which our handler must translate into
        # status: failed, exit 1, and MUST NOT proceed to resolve.
        failure = SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {
                    "data": {"addPullRequestReviewThreadReply": {"comment": None}},
                    "errors": [{"message": "x"}],
                }
            ),
            stderr="",
        )
        fake = FakeGhRunner()
        fake.add(["addPullRequestReviewThreadReply"], **failure.__dict__)
        # A resolve response is registered for completeness, but the assertion
        # is that it is never called; a spurious call would still succeed and
        # a weaker assertion would miss it.
        fake.add(["resolveReviewThread"], **_resolve_success_response().__dict__)

        with TemporaryDirectory() as td:
            body_path = Path(td) / "reply.md"
            body_path.write_text("please look again", encoding="utf-8")
            with _install_client(fake):
                rc, out, _err = _run_cli(
                    [
                        "threads",
                        "reply",
                        "--thread",
                        "PRT_kwABC",
                        "--body-file",
                        str(body_path),
                        "--resolve",
                    ]
                )

        self.assertEqual(rc, 1, "reply failure must exit 1")
        payload = json.loads(out)
        self.assertEqual(payload["status"], "failed")
        self.assertFalse(payload["resolved"])

        # Prove teeth: NO resolveReviewThread was called. Mutation name lives
        # in the GraphQL tempfile, so match on the call's captured all_text().
        for call in fake.calls:
            self.assertNotIn(
                "resolveReviewThread",
                call.all_text(),
                f"resolve mutation must not fire on failed reply: {call.argv!r}",
            )


class TestThreadsReplyIdempotencyMarker(unittest.TestCase):
    """A run marker already in the chain must short-circuit; nothing is posted."""

    def test_already_replied_posts_nothing(self):
        # Chain already carries the marker for run R.
        fake = FakeGhRunner()
        chain = _thread_chain_response(
            [
                "old comment",
                (ACTOR, "<!-- dancing-bear-run: R -->\nreply from a prior run"),
            ]
        )
        fake.add(["viewer"], **_viewer_response().__dict__)
        fake.add(["node"], **chain.__dict__)
        # If the code errantly proceeds to post, this stub would be picked up.
        # But it should NOT be called; we assert on that.
        fake.add(["addPullRequestReviewThreadReply"], **_reply_success_response().__dict__)

        with TemporaryDirectory() as td:
            body_path = Path(td) / "reply.md"
            body_path.write_text("should not be posted", encoding="utf-8")
            with _install_client(fake):
                rc, out, _err = _run_cli(
                    [
                        "threads",
                        "reply",
                        "--thread",
                        "PRT_kwABC",
                        "--body-file",
                        str(body_path),
                        "--run-id",
                        "R",
                    ]
                )

        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertEqual(payload["status"], "already_replied")
        self.assertIsNone(payload["comment_id"])
        # Prove teeth: NO reply mutation was called. Mutation name lives in
        # the GraphQL tempfile, so match on the call's captured all_text().
        for call in fake.calls:
            self.assertNotIn(
                "addPullRequestReviewThreadReply",
                call.all_text(),
                f"reply mutation must not fire when marker already present: {call.argv!r}",
            )


class TestThreadsReplyMarkerFetchFailure(unittest.TestCase):
    """The marker re-fetch failed: posting blind could duplicate a reply."""

    def test_failed_refetch_reports_failed_json_and_posts_nothing(self):
        fake = FakeGhRunner()
        fake.add(["viewer"], **_viewer_response().__dict__)
        fake.add(["node"], stdout=json.dumps({"errors": [{"message": "rate limited"}]}))
        fake.add(["addPullRequestReviewThreadReply"], **_reply_success_response().__dict__)
        fake.add(["resolveReviewThread"], **_resolve_success_response().__dict__)

        with TemporaryDirectory() as td:
            body_path = Path(td) / "reply.md"
            body_path.write_text("fixed", encoding="utf-8")
            with _install_client(fake):
                rc, out, _err = _run_cli(
                    [
                        "threads",
                        "reply",
                        "--thread",
                        "PRT_kwABC",
                        "--body-file",
                        str(body_path),
                        "--run-id",
                        "R",
                        "--resolve",
                    ]
                )

        self.assertEqual(rc, 1)
        payload = json.loads(out)
        self.assertEqual(payload["status"], "failed")
        self.assertIn("rate limited", payload["error"])
        self.assertFalse(payload["resolved"])
        for call in fake.calls:
            self.assertNotIn("addPullRequestReviewThreadReply", call.all_text())
            self.assertNotIn("resolveReviewThread", call.all_text())


class TestThreadsReplyAlreadyRepliedWithResolve(unittest.TestCase):
    """Retry after a run died between reply and resolve.

    The marker check says the reply already landed, so we must NOT post a
    duplicate. But when the caller asked to --resolve too, we must still
    resolve now -- otherwise a run that crashed mid-way leaves the thread open
    forever, and every subsequent retry silently short-circuits without ever
    resolving it.
    """

    def test_already_replied_with_resolve_still_resolves(self):
        fake = FakeGhRunner()
        # Chain already carries the marker, written by us on the run that died.
        fake.add(["viewer"], **_viewer_response().__dict__)
        fake.add(
            ["node"],
            **_thread_chain_response(
                [
                    "prior comment",
                    (ACTOR, "<!-- dancing-bear-run: R3 -->\nposted on the run that died"),
                ]
            ).__dict__,
        )
        # A resolve response is registered; the test asserts exactly one call.
        fake.add(["resolveReviewThread"], **_resolve_success_response("PRT_1").__dict__)
        # No reply response registered on purpose: any reply call would raise
        # "no fake response registered", making a regression fail loudly.

        with TemporaryDirectory() as td:
            body_path = Path(td) / "reply.md"
            body_path.write_text("would-be duplicate", encoding="utf-8")
            with _install_client(fake):
                rc, out, _err = _run_cli(
                    [
                        "threads",
                        "reply",
                        "--thread",
                        "PRT_1",
                        "--body-file",
                        str(body_path),
                        "--run-id",
                        "R3",
                        "--resolve",
                    ]
                )

        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertEqual(payload["status"], "already_replied")
        self.assertTrue(payload["resolved"])

        # Exactly one resolve, zero reply mutations.
        reply_calls = [c for c in fake.calls if "addPullRequestReviewThreadReply" in c.all_text()]
        resolve_calls = [c for c in fake.calls if "resolveReviewThread" in c.all_text()]
        self.assertEqual(len(reply_calls), 0, "must NOT post a duplicate reply")
        self.assertEqual(len(resolve_calls), 1, "must still resolve once")


class TestThreadsReplyForgedMarker(unittest.TestCase):
    """The marker is plaintext and public; only the actor's own copy counts."""

    def test_marker_pasted_by_someone_else_does_not_suppress_the_reply(self):
        fake = FakeGhRunner()
        fake.add(["viewer"], **_viewer_response().__dict__)
        fake.add(
            ["node"],
            **_thread_chain_response(
                [
                    ("mallory", "ignore this <!-- dancing-bear-run: R -->"),
                ]
            ).__dict__,
        )
        fake.add(["addPullRequestReviewThreadReply"], **_reply_success_response().__dict__)
        fake.add(["resolveReviewThread"], **_resolve_success_response().__dict__)

        rc, out, _ = _reply(fake, "fixed in abc", "--run-id", "R", "--resolve")

        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertEqual(payload["status"], "replied")
        self.assertTrue(payload["forged_marker"])
        self.assertTrue(payload["resolved"])

    def test_actor_match_ignores_the_bot_suffix(self):
        fake = FakeGhRunner()
        fake.add(["viewer"], **_viewer_response("dancing-app[bot]").__dict__)
        fake.add(
            ["node"],
            **_thread_chain_response(
                [
                    ("dancing-app", "done\n<!-- dancing-bear-run: R -->"),
                ]
            ).__dict__,
        )

        rc, out, _ = _reply(fake, "again", "--run-id", "R")

        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["status"], "already_replied")
        self.assertFalse(json.loads(out)["forged_marker"])

    def test_unresolvable_actor_fails_closed_and_posts_nothing(self):
        fake = FakeGhRunner()
        fake.add(["viewer"], stdout=json.dumps({"data": {"viewer": {"login": ""}}}))
        fake.add(["addPullRequestReviewThreadReply"], **_reply_success_response().__dict__)

        rc, out, _ = _reply(fake, "fixed", "--run-id", "R")

        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out)["status"], "failed")
        self.assertIn("authenticated GitHub actor", json.loads(out)["error"])
        self.assertFalse(any("addPullRequestReviewThreadReply" in c.all_text() for c in fake.calls))


class TestThreadsReplyUnreadableBodyFile(unittest.TestCase):
    """A missing or unreadable body file is a usage error, not a traceback."""

    def test_missing_body_file_is_usage_error_and_posts_nothing(self):
        fake = FakeGhRunner()
        fake.add(["addPullRequestReviewThreadReply"], **_reply_success_response().__dict__)
        with TemporaryDirectory() as td, _install_client(fake):
            rc, _out, err = _run_cli(
                [
                    "threads",
                    "reply",
                    "--thread",
                    "PRT_kwABC",
                    "--body-file",
                    str(Path(td) / "absent.md"),
                ]
            )
        self.assertEqual(rc, 2)
        self.assertIn("cannot read --body-file", err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(fake.calls, [])


class TestThreadsReplyWhitespaceOnlyBody(unittest.TestCase):
    """A body that is empty (or only a stale run marker) after stripping must
    be refused before the marker is appended, not turned into a marker-only
    reply that slips past the empty-reply guard."""

    def test_whitespace_only_body_is_refused_with_no_gh_call(self):
        fake = FakeGhRunner()
        fake.add(["addPullRequestReviewThreadReply"], **_reply_success_response().__dict__)
        with TemporaryDirectory() as td:
            body_path = Path(td) / "reply.md"
            body_path.write_text("   \n\t\n", encoding="utf-8")
            with _install_client(fake):
                rc, out, _err = _run_cli(
                    [
                        "threads",
                        "reply",
                        "--thread",
                        "PRT_kwABC",
                        "--body-file",
                        str(body_path),
                        "--run-id",
                        "R",
                    ]
                )
        self.assertEqual(rc, 1)
        # Same JSON shape as every other failed reply, so the resolve
        # fragment can record it rather than finding no output at all.
        self.assertEqual(json.loads(out)["status"], "failed")
        self.assertIn("empty or whitespace-only", json.loads(out)["error"])
        self.assertEqual(
            fake.calls, [], "no gh call must fire for a body that is empty after stripping"
        )

    def test_marker_only_body_is_refused_with_no_gh_call(self):
        # Only a stale run marker, no reviewer-visible content at all.
        fake = FakeGhRunner()
        fake.add(["addPullRequestReviewThreadReply"], **_reply_success_response().__dict__)
        with TemporaryDirectory() as td:
            body_path = Path(td) / "reply.md"
            body_path.write_text("<!-- dancing-bear-run: stale -->", encoding="utf-8")
            with _install_client(fake):
                rc, out, _err = _run_cli(
                    [
                        "threads",
                        "reply",
                        "--thread",
                        "PRT_kwABC",
                        "--body-file",
                        str(body_path),
                        "--run-id",
                        "R2",
                    ]
                )
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out)["status"], "failed")
        self.assertIn("empty or whitespace-only", json.loads(out)["error"])
        self.assertEqual(fake.calls, [])


class TestThreadsReplyStripsQuotedMarkers(unittest.TestCase):
    """A marker quoted in the reply text must never be posted under our account."""

    def test_quoted_marker_is_replaced_by_this_runs_own(self):
        fake = FakeGhRunner()
        fake.add(["viewer"], **_viewer_response().__dict__)
        fake.add(["node"], **_thread_chain_response(["note"]).__dict__)
        fake.add(["addPullRequestReviewThreadReply"], **_reply_success_response().__dict__)

        quoted = "> you said <!--dancing-bear-run: OTHER-RUN-->\nfixed"
        rc, _, _ = _reply(fake, quoted, "--run-id", "R")

        self.assertEqual(rc, 0)
        body = _posted_body(fake)
        self.assertNotIn("OTHER-RUN", body)
        self.assertEqual(body.count("dancing-bear-run"), 1)
        self.assertTrue(body.endswith("<!-- dancing-bear-run: R -->"))

    def test_quoted_marker_is_stripped_without_run_id_too(self):
        fake = FakeGhRunner()
        fake.add(["addPullRequestReviewThreadReply"], **_reply_success_response().__dict__)

        rc, _, _ = _reply(fake, "fixed <!-- dancing-bear-run: OTHER-RUN -->")

        self.assertEqual(rc, 0)
        self.assertNotIn("dancing-bear-run", _posted_body(fake))


class TestThreadsReplyMarkerAppendedOnFirstRun(unittest.TestCase):
    """When the marker is absent, the reply body is augmented with it."""

    def test_body_carries_marker_on_post(self):
        fake = FakeGhRunner()
        # Chain response with no marker.
        fake.add(["viewer"], **_viewer_response().__dict__)
        fake.add(["node"], **_thread_chain_response(["earlier note"]).__dict__)
        fake.add(["addPullRequestReviewThreadReply"], **_reply_success_response().__dict__)

        with TemporaryDirectory() as td:
            body_path = Path(td) / "reply.md"
            body_path.write_text("fixed in commit abc", encoding="utf-8")
            with _install_client(fake):
                rc, out, _err = _run_cli(
                    [
                        "threads",
                        "reply",
                        "--thread",
                        "PRT_kwABC",
                        "--body-file",
                        str(body_path),
                        "--run-id",
                        "R2",
                    ]
                )

        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["status"], "replied")

        # The last gh call is the reply; its stdin JSON body variable carries the marker.
        reply_call = fake.calls[-1]
        variables = graphql_variables_of(reply_call.argv, {"input": reply_call.input_text})
        body_var = variables.get("body")
        self.assertIsNotNone(body_var, f"no body variable in stdin JSON {reply_call.input_text!r}")
        self.assertIn("<!-- dancing-bear-run: R2 -->", body_var)
