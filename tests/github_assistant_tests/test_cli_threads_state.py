"""End-to-end CLI wiring for ``./bin/github``: threads fetch/resolve/state and the run log.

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

from tests.github_assistant_tests.gh_cli_helpers import (
    FakeGhRunner,
    _install_client,
    _resolve_success_response,
    _run_cli,
    _threads_page,
)


class TestThreadsFetchFailsClosed(unittest.TestCase):
    """A truncated fetch must not exit 0: every consumer acts on this file."""

    def _fetch(self, total: int, ids: list[str]):
        fake = FakeGhRunner()
        fake.add(["reviewThreads"], stdout=_threads_page(total, ids))
        fake.add(["--paginate"], stdout="[[]]")
        with TemporaryDirectory() as td:
            out_path = Path(td) / "threads.json"
            with _install_client(fake):
                rc, _out, err = _run_cli(
                    [
                        "threads",
                        "fetch",
                        "--repo",
                        "acme/widgets",
                        "--pr",
                        "7",
                        "--out",
                        str(out_path),
                    ]
                )
            doc = json.loads(out_path.read_text(encoding="utf-8"))
        return rc, err, doc

    def test_complete_fetch_exits_zero(self):
        rc, err, doc = self._fetch(2, ["T1", "T2"])
        self.assertEqual(rc, 0)
        self.assertFalse(doc["truncated"])
        self.assertEqual(err, "")

    def test_truncated_fetch_exits_nonzero_but_still_writes_the_file(self):
        rc, err, doc = self._fetch(3, ["T1", "T2"])  # GitHub reports 3, 2 came back
        self.assertEqual(rc, 1)
        self.assertIn("incomplete", err)
        # Written anyway, so the partial result can be inspected.
        self.assertTrue(doc["truncated"])
        self.assertEqual([t["thread_id"] for t in doc["threads"]], ["T1", "T2"])


class TestThreadsResolveStandalone(unittest.TestCase):
    def test_resolve_verifies_and_prints_json(self):
        fake = FakeGhRunner()
        fake.add(["resolveReviewThread"], **_resolve_success_response("PRT_1").__dict__)
        with _install_client(fake):
            rc, out, _err = _run_cli(["threads", "resolve", "--thread", "PRT_1"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), {"thread_id": "PRT_1", "resolved": True})


class TestThreadsState(unittest.TestCase):
    def test_state_summarises_unresolved(self):
        fake = FakeGhRunner()
        threads_payload = {
            "data": {
                "repository": {
                    "pullRequest": {
                        "reviewThreads": {
                            "totalCount": 2,
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                            "nodes": [
                                {
                                    "id": "T1",
                                    "isResolved": False,
                                    "isOutdated": False,
                                    "isCollapsed": False,
                                    "path": "a.py",
                                    "line": 1,
                                    "startLine": None,
                                    "diffSide": "RIGHT",
                                    "comments": {
                                        "totalCount": 0,
                                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                                        "nodes": [],
                                    },
                                },
                                {
                                    "id": "T2",
                                    "isResolved": True,
                                    "isOutdated": False,
                                    "isCollapsed": False,
                                    "path": "b.py",
                                    "line": 2,
                                    "startLine": None,
                                    "diffSide": "RIGHT",
                                    "comments": {
                                        "totalCount": 0,
                                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                                        "nodes": [],
                                    },
                                },
                            ],
                        }
                    }
                }
            }
        }
        fake.add(["reviewThreads"], returncode=0, stdout=json.dumps(threads_payload))
        with _install_client(fake):
            rc, out, _err = _run_cli(["threads", "state", "--repo", "acme/widgets", "--pr", "10"])
        self.assertEqual(rc, 0)
        self.assertEqual(
            json.loads(out),
            {
                "total": 2,
                "unresolved": 1,
                "unresolved_ids": ["T1"],
                "truncated": False,
            },
        )

    def test_truncated_refetch_reports_null_not_a_partial_count(self):
        # GitHub reports 3 threads, 1 comes back: any count would be unverified.
        fake = FakeGhRunner()
        payload = {
            "data": {
                "repository": {
                    "pullRequest": {
                        "reviewThreads": {
                            "totalCount": 3,
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                            "nodes": [
                                {
                                    "id": "T1",
                                    "isResolved": False,
                                    "comments": {
                                        "totalCount": 0,
                                        "pageInfo": {"hasNextPage": False},
                                        "nodes": [],
                                    },
                                }
                            ],
                        }
                    }
                }
            }
        }
        fake.add(["reviewThreads"], stdout=json.dumps(payload))
        with _install_client(fake):
            rc, out, _err = _run_cli(["threads", "state", "--repo", "acme/widgets", "--pr", "10"])
        self.assertEqual(rc, 1)
        got = json.loads(out)
        self.assertTrue(got["truncated"])
        self.assertIsNone(got["unresolved"])
        self.assertIsNone(got["total"])


class TestRunLog(unittest.TestCase):
    def test_failed_only_by_default(self):
        fake = FakeGhRunner()
        fake.add(["run", "view"], stdout="log text")
        with _install_client(fake):
            rc, out, _err = _run_cli(["run", "log", "--run", "12345"])
        self.assertEqual(rc, 0)
        self.assertIn("log text", out)
        self.assertIn("--log-failed", fake.calls[0].argv)

    def test_all_flag_switches_flag(self):
        fake = FakeGhRunner()
        fake.add(["run", "view"], stdout="full log")
        with _install_client(fake):
            rc, _out, _err = _run_cli(["run", "log", "--run", "12345", "--all"])
        self.assertEqual(rc, 0)
        self.assertIn("--log", fake.calls[0].argv)
        self.assertNotIn("--log-failed", fake.calls[0].argv)
