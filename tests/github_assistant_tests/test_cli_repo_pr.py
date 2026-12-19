"""End-to-end CLI wiring for ``./bin/github``: repo and pr subcommands.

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

import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tests.github_assistant_tests.gh_cli_helpers import (
    FakeGhRunner,
    _install_client,
    _run_cli,
)


class TestRepo(unittest.TestCase):
    def test_repo_text(self):
        fake = FakeGhRunner()
        fake.add(["repo", "view"], stdout="acme/widgets\n")
        with _install_client(fake):
            rc, out, _ = _run_cli(["repo"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), "acme/widgets")

    def test_repo_explicit_and_json(self):
        # An explicit --repo avoids the gh call entirely.
        fake = FakeGhRunner()
        with _install_client(fake):
            rc, out, _ = _run_cli(["repo", "--repo", "acme/widgets", "--format", "json"])
        self.assertEqual(rc, 0)
        self.assertEqual(
            json.loads(out),
            {
                "owner": "acme",
                "name": "widgets",
                "nameWithOwner": "acme/widgets",
            },
        )
        self.assertEqual(fake.calls, [])


class TestPrView(unittest.TestCase):
    def test_value_prints_bare_scalar(self):
        # --value returns one field as a bare scalar suitable for $(...).
        fake = FakeGhRunner()
        fake.add(
            ["pr", "view"],
            stdout=json.dumps({"headRefOid": "abc123def"}),
        )
        with _install_client(fake):
            rc, out, _err = _run_cli(["pr", "view", "--pr", "123", "--value", "headRefOid"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), "abc123def")

    def test_fields_prints_json(self):
        fake = FakeGhRunner()
        fake.add(
            ["pr", "view"],
            stdout=json.dumps({"number": 123, "title": "hi"}),
        )
        with _install_client(fake):
            rc, out, _err = _run_cli(
                [
                    "pr",
                    "view",
                    "--pr",
                    "123",
                    "--fields",
                    "number,title",
                ]
            )
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), {"number": 123, "title": "hi"})

    def test_value_prints_object_as_compact_json(self):
        # `--value author` must yield valid JSON that a downstream `jq .login`
        # can consume; Python's dict repr is not valid JSON, and pretty JSON on
        # multiple lines would break shell $(...) usage.
        fake = FakeGhRunner()
        fake.add(
            ["pr", "view"],
            stdout=json.dumps({"author": {"login": "octocat", "id": 1}}),
        )
        with _install_client(fake):
            rc, out, _err = _run_cli(["pr", "view", "--pr", "42", "--value", "author"])
        self.assertEqual(rc, 0)
        text = out.rstrip("\n")
        # Exactly one line (compact); parses back to the object.
        self.assertNotIn("\n", text)
        self.assertEqual(json.loads(text), {"login": "octocat", "id": 1})

    def test_value_prints_number_bare(self):
        fake = FakeGhRunner()
        fake.add(["pr", "view"], stdout=json.dumps({"number": 42}))
        with _install_client(fake):
            rc, out, _err = _run_cli(["pr", "view", "--pr", "42", "--value", "number"])
        self.assertEqual(rc, 0)
        # No JSON quoting, no brackets.
        self.assertEqual(out.strip(), "42")

    def test_value_prints_booleans_as_json_literals(self):
        # Python would print `True`; JSON and shell tests expect `true`.
        for raw, expected in ((True, "true"), (False, "false")):
            fake = FakeGhRunner()
            fake.add(["pr", "view"], stdout=json.dumps({"isDraft": raw}))
            with self.subTest(raw=raw), _install_client(fake):
                rc, out, _err = _run_cli(["pr", "view", "--pr", "4", "--value", "isDraft"])
                self.assertEqual(rc, 0)
                self.assertEqual(out.strip(), expected)

    def test_value_prints_strings_bare_not_json_quoted(self):
        fake = FakeGhRunner()
        fake.add(["pr", "view"], stdout=json.dumps({"headRefOid": "abc123"}))
        with _install_client(fake):
            _rc, out, _err = _run_cli(["pr", "view", "--pr", "4", "--value", "headRefOid"])
        self.assertEqual(out.strip(), "abc123")

    def test_no_fields_or_value_is_a_usage_error(self):
        fake = FakeGhRunner()
        with _install_client(fake):
            rc, _out, err = _run_cli(["pr", "view", "--pr", "123"])
        self.assertNotEqual(rc, 0)
        self.assertIn("needs --fields or --value", err)


class TestPrEditVerifiesReadback(unittest.TestCase):
    """``pr edit`` reads the PR back and exits 1 when GitHub did not accept it.

    Prevents the failure mode where ``gh pr edit`` exits 0 but the body on the
    server is different (rate-limited, formatting stripped, or partial write).
    """

    def test_edit_readback_mismatch_exits_one(self):
        # Edit succeeds at the gh level, but the read-back returns a different body.
        fake = FakeGhRunner()
        # gh pr edit
        fake.add(["pr", "edit"], returncode=0, stdout="")
        # gh pr view -- returns the WRONG body
        fake.add(["pr", "view"], stdout=json.dumps({"title": None, "body": "not what we sent"}))

        with TemporaryDirectory() as td:
            body_path = Path(td) / "body.md"
            body_path.write_text("what we sent", encoding="utf-8")
            with _install_client(fake):
                rc, _out, err = _run_cli(
                    [
                        "pr",
                        "edit",
                        "--pr",
                        "123",
                        "--body-file",
                        str(body_path),
                    ]
                )

        self.assertEqual(rc, 1)
        self.assertIn("body did not update", err.lower() + err)

    def test_edit_readback_match_exits_zero(self):
        fake = FakeGhRunner()
        fake.add(["pr", "edit"], returncode=0, stdout="")
        fake.add(["pr", "view"], stdout=json.dumps({"title": None, "body": "what we sent"}))

        with TemporaryDirectory() as td:
            body_path = Path(td) / "body.md"
            body_path.write_text("what we sent", encoding="utf-8")
            with _install_client(fake):
                rc, _out, _err = _run_cli(
                    [
                        "pr",
                        "edit",
                        "--pr",
                        "123",
                        "--body-file",
                        str(body_path),
                    ]
                )

        self.assertEqual(rc, 0)


class TestPrTitleFile(unittest.TestCase):
    """--title-file keeps a composed title out of the shell command that sends it."""

    HOSTILE = 'fix: "$(touch /tmp/pwned)" `id` title'

    def _create(self, *title_args: str, title_text: str | None = None):
        fake = FakeGhRunner()
        fake.add(["pr", "create"], stdout="https://github.com/acme/widgets/pull/9\n")
        fake.add(["pr", "view"], stdout=json.dumps({"number": 9, "url": "u"}))
        with TemporaryDirectory() as td:
            body_path = Path(td) / "pr.md"
            body_path.write_text("body", encoding="utf-8")
            title_path = Path(td) / "title.txt"
            if title_text is not None:
                title_path.write_text(title_text, encoding="utf-8")
            args = [a.replace("TITLE_FILE", str(title_path)) for a in title_args]
            with _install_client(fake):
                rc, _out, err = _run_cli(
                    ["pr", "create", "--base", "main", "--body-file", str(body_path), *args]
                )
        return rc, err, fake

    def test_title_file_is_passed_verbatim_as_one_argv_element(self):
        rc, _err, fake = self._create("--title-file", "TITLE_FILE", title_text=self.HOSTILE + "\n")
        self.assertEqual(rc, 0)
        argv = fake.calls[0].argv
        self.assertEqual(argv[argv.index("--title") + 1], self.HOSTILE)

    def test_exactly_one_trailing_line_ending_is_accepted(self):
        for text in ("t\n", "t\r\n", "t\r", "t"):
            rc, _err, fake = self._create("--title-file", "TITLE_FILE", title_text=text)
            with self.subTest(text=repr(text)):
                self.assertEqual(rc, 0)
                argv = fake.calls[0].argv
                self.assertEqual(argv[argv.index("--title") + 1], "t")

    def test_both_from_stdin_is_refused_before_anything_is_read(self):
        # One stdin cannot carry two values; pr edit would otherwise read the
        # title, hit EOF for the body, and blank the PR body.
        for argv in (
            ["pr", "create", "--base", "main", "--title-file", "-", "--body-file", "-"],
            ["pr", "edit", "--pr", "3", "--title-file", "-", "--body-file", "-"],
        ):
            fake = FakeGhRunner()
            with (
                self.subTest(cmd=argv[1]),
                _install_client(fake),
                patch("sys.stdin", io.StringIO("title\nbody text\n")) as stdin,
            ):
                rc, _out, err = _run_cli(argv)
                self.assertEqual(rc, 2)
                self.assertIn("cannot both be -", err)
                self.assertEqual(fake.calls, [])
                self.assertEqual(stdin.tell(), 0, "stdin must not be consumed")

    def test_unreadable_title_file_names_the_title_option(self):
        with TemporaryDirectory() as td:
            body_path = Path(td) / "pr.md"
            body_path.write_text("body", encoding="utf-8")
            with _install_client(FakeGhRunner()):
                rc, _out, err = _run_cli(
                    [
                        "pr",
                        "create",
                        "--base",
                        "main",
                        "--title-file",
                        str(Path(td) / "absent.txt"),
                        "--body-file",
                        str(body_path),
                    ]
                )
        self.assertEqual(rc, 2)
        self.assertIn("cannot read --title-file", err)
        self.assertNotIn("--body-file", err)

    def test_title_and_title_file_together_are_refused(self):
        rc, err, fake = self._create("--title", "t", "--title-file", "TITLE_FILE", title_text="t")
        self.assertEqual(rc, 2)
        self.assertIn("not both", err)
        self.assertEqual(fake.calls, [])

    def test_missing_title_is_refused(self):
        rc, err, fake = self._create()
        self.assertEqual(rc, 2)
        self.assertIn("--title or --title-file", err)
        self.assertEqual(fake.calls, [])

    def test_empty_or_multiline_title_file_is_refused(self):
        for text, needle in (
            ("  \n", "is empty"),
            ("line one\nline two\n", "more than one line"),
            ("title\n\n", "more than one line"),
            ("title\r\n\r\n", "more than one line"),
        ):
            rc, err, fake = self._create("--title-file", "TITLE_FILE", title_text=text)
            with self.subTest(text=text):
                self.assertEqual(rc, 2)
                self.assertIn(needle, err)
                self.assertEqual(fake.calls, [])

    def test_edit_accepts_title_file(self):
        fake = FakeGhRunner()
        fake.add(["pr", "edit"], stdout="")
        fake.add(["pr", "view"], stdout=json.dumps({"title": self.HOSTILE, "body": ""}))
        with TemporaryDirectory() as td:
            title_path = Path(td) / "title.txt"
            title_path.write_text(self.HOSTILE, encoding="utf-8")
            with _install_client(fake):
                rc, _out, _err = _run_cli(
                    ["pr", "edit", "--pr", "3", "--title-file", str(title_path)]
                )
        self.assertEqual(rc, 0)
        argv = fake.calls[0].argv
        self.assertEqual(argv[argv.index("--title") + 1], self.HOSTILE)


class TestPrCreate(unittest.TestCase):
    def test_create_returns_number_and_url(self):
        fake = FakeGhRunner()
        # gh pr create prints the URL of the new PR on stdout.
        fake.add(["pr", "create"], returncode=0, stdout="https://github.com/acme/widgets/pull/9\n")
        # gh pr view read-back returns {number, url}.
        fake.add(
            ["pr", "view"],
            stdout=json.dumps({"number": 9, "url": "https://github.com/acme/widgets/pull/9"}),
        )

        with TemporaryDirectory() as td:
            body_path = Path(td) / "pr.md"
            body_path.write_text("PR body", encoding="utf-8")
            with _install_client(fake):
                rc, out, _err = _run_cli(
                    [
                        "pr",
                        "create",
                        "--base",
                        "main",
                        "--title",
                        "Add feature X",
                        "--body-file",
                        str(body_path),
                        "--draft",
                    ]
                )

        self.assertEqual(rc, 0)
        self.assertEqual(
            json.loads(out),
            {
                "number": 9,
                "url": "https://github.com/acme/widgets/pull/9",
            },
        )
        # Draft flag reached gh; body went on stdin, not argv.
        create_call = fake.calls[0]
        self.assertIn("--draft", create_call.argv)
        self.assertEqual(create_call.input_text, "PR body")


class TestPrList(unittest.TestCase):
    def test_list_prints_json_rows(self):
        fake = FakeGhRunner()
        rows = [{"number": 1, "title": "one"}, {"number": 2, "title": "two"}]
        fake.add(["pr", "list"], stdout=json.dumps(rows))
        with _install_client(fake):
            rc, out, _err = _run_cli(
                [
                    "pr",
                    "list",
                    "--fields",
                    "number,title",
                    "--limit",
                    "5",
                    "--state",
                    "open",
                ]
            )
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), rows)


class TestPrDiff(unittest.TestCase):
    def test_name_only_flag_forwards(self):
        fake = FakeGhRunner()
        fake.add(["pr", "diff"], stdout="src/a.py\nsrc/b.py\n")
        with _install_client(fake):
            rc, out, _err = _run_cli(["pr", "diff", "--pr", "10", "--name-only"])
        self.assertEqual(rc, 0)
        self.assertIn("src/a.py", out)
        self.assertIn("--name-only", fake.calls[0].argv)


class TestPrChecks(unittest.TestCase):
    def test_checks_prints_bucket_json(self):
        fake = FakeGhRunner()
        rows = [{"name": "test", "state": "SUCCESS", "bucket": "pass"}]
        fake.add(["pr", "checks"], stdout=json.dumps(rows))
        with _install_client(fake):
            rc, out, _err = _run_cli(["pr", "checks", "--pr", "5"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), rows)


class TestPrComment(unittest.TestCase):
    def test_comment_reads_body_and_prints_url(self):
        fake = FakeGhRunner()
        fake.add(
            ["pr", "comment"], stdout="https://github.com/acme/widgets/pull/1#issuecomment-5\n"
        )
        with TemporaryDirectory() as td:
            body_path = Path(td) / "note.md"
            body_path.write_text("thanks!", encoding="utf-8")
            with _install_client(fake):
                rc, out, _err = _run_cli(
                    [
                        "pr",
                        "comment",
                        "--pr",
                        "1",
                        "--body-file",
                        str(body_path),
                    ]
                )
        self.assertEqual(rc, 0)
        self.assertIn("#issuecomment-5", out.strip())
        # Body went on stdin, not argv.
        self.assertEqual(fake.calls[0].input_text, "thanks!")


class TestPrReviewComment(unittest.TestCase):
    def test_posts_anchored_comment_from_body_file(self):
        fake = FakeGhRunner()
        fake.add(["pr", "view"], stdout=json.dumps({"headRefOid": "headsha"}))
        fake.add(["--method", "POST"], stdout=json.dumps({"id": 5, "html_url": "https://x/r5"}))
        body_text = "`$(rm -rf /)` finding summary"
        with TemporaryDirectory() as td:
            body_path = Path(td) / "summary.md"
            body_path.write_text(body_text, encoding="utf-8")
            with _install_client(fake):
                rc, out, _err = _run_cli(
                    [
                        "pr",
                        "review-comment",
                        "--repo",
                        "acme/widgets",
                        "--pr",
                        "3",
                        "--path",
                        "src/a.py",
                        "--line",
                        "10",
                        "--body-file",
                        str(body_path),
                    ]
                )
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), {"id": "5", "url": "https://x/r5"})
        post = fake.calls[-1]
        self.assertIn("repos/acme/widgets/pulls/3/comments", post.argv)
        self.assertIn("--input", post.argv)
        # The body (and its shell metacharacters) never touch argv.
        for tok in post.argv:
            self.assertNotIn(body_text, tok)
            self.assertNotIn("$(rm -rf /)", tok)
        payload = json.loads(post.input_text)
        self.assertEqual(payload["body"], body_text)
        self.assertEqual(payload["line"], 10)
        self.assertIsInstance(payload["line"], int)
        self.assertEqual(payload["commit_id"], "headsha")


class TestPrComments(unittest.TestCase):
    def test_review_kind_paginated_call(self):
        fake = FakeGhRunner()
        # explicit --repo skips repo resolve; only the paginated api call runs.
        fake.add(["api", "--paginate"], stdout=json.dumps([[{"id": 1}]]))
        with _install_client(fake):
            rc, out, _err = _run_cli(
                [
                    "pr",
                    "comments",
                    "--repo",
                    "acme/widgets",
                    "--pr",
                    "3",
                    "--kind",
                    "review",
                ]
            )
        self.assertEqual(rc, 0)
        # Flattened across pages.
        self.assertEqual(json.loads(out), [{"id": 1}])
