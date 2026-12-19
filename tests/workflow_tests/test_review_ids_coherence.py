"""Tests for the thread-id coherence check and its end-to-end wrapper run.

Tests for workflow.review_ids and its three ``./bin/workflow`` subcommands.

These checks were Python snippets embedded in review-fix-threads.yaml that no
test ever ran. Every rule here records a real failure on PR #391: shifted and
fabricated thread ids, swapped ids on a shared (path, line), and result keys
that collide or are unsafe as filenames. The fix-index and aggregate checks key
on PR #400's ``id`` / ``file_id`` scheme (core.copilot_overview).
"""

from __future__ import annotations

import argparse
import json
import subprocess  # nosec B404 - runs the repo's own ./bin/workflow wrapper
from typing import Any

from tests.fixtures import bin_path, repo_root
from tests.workflow_tests.helpers.review_ids import (
    _WRAPPER_TIMEOUT_S,
    KNOWN_BODY,
    KNOWN_FINGERPRINT,
    REAL_ID_A,
    REAL_ID_B,
    REAL_ID_TRAILING_DASH,
    UNLINKED_A,
    _call,
    _entry,
    _fetched,
    _ids,
    _index,
    _JsonFiles,
)
from workflow.cli_dispatch_review import _cmd_check_thread_ids
from workflow.review_ids import body_fingerprint
from workflow.review_thread_coherence import (
    ISSUE_ABSENT,
    ISSUE_BAD_DISCRIMINATOR,
    ISSUE_FETCH_HAS_NO_VALUE,
    ISSUE_MISMATCH,
    ISSUE_NO_RECORDED_VALUE,
    check_thread_ids,
)


def _triage(
    thread_id: str | None,
    path: str | None,
    line: int | None,
    *,
    db_id: int | str | None = None,
    discriminator: str | None = "database_id",
) -> dict[str, Any]:
    return {
        "thread_id": thread_id,
        "path": path,
        "line": line,
        "discriminator": discriminator,
        "comment_database_id": db_id,
        "body_fingerprint": None,
        "id": thread_id or f"comment:{db_id}",
    }


def _triage_fp(thread_id: str, path: str, line: int, fingerprint: str | None) -> dict[str, Any]:
    """A triage entry that names the fingerprint as its discriminator."""
    entry = _triage(thread_id, path, line, discriminator="fingerprint")
    entry["body_fingerprint"] = fingerprint
    return entry


# ---------------------------------------------------------------------------
# Thread-id coherence gate
# ---------------------------------------------------------------------------


def _coherent_triage() -> list[dict[str, Any]]:
    """Triage entries that agree with ``_Coherence``'s threads.json."""
    return [
        _triage(REAL_ID_A, "wf.yaml", 7, db_id=101),
        _triage(REAL_ID_B, "wf.yaml", 7, db_id=102),
        _triage_fp(REAL_ID_TRAILING_DASH, "src/x.py", 40, body_fingerprint("x")),
        _triage(None, "wf.yaml", 289, db_id=900),
    ]


class _Coherence(_JsonFiles):
    """Two live threads anchored to ONE (path, line) -- the shape observed on
    PR #391 -- plus an unrelated one and a review-body finding."""

    BODY_A = "Handle the None case.\r\n\r\nSee   line 12."
    BODY_B = "Handle the None case.\n\nAlso line 12."

    def setUp(self) -> None:
        super().setUp()
        self.threads = self.write(
            "threads.json",
            {
                "threads": [
                    _fetched(REAL_ID_A, "wf.yaml", 7, db_id=101, body=self.BODY_A),
                    _fetched(REAL_ID_B, "wf.yaml", 7, db_id=102, body=self.BODY_B),
                    _fetched(REAL_ID_TRAILING_DASH, "src/x.py", 40, db_id=103, body="x"),
                    _fetched(None, None, None, db_id=900, body="review body"),
                ]
            },
        )

    def triage(self, *entries: dict[str, Any], extra: dict[str, Any] | None = None) -> str:
        return self.write("triage.json", {"threads": list(entries), **(extra or {})})


class TestCheckThreadIds(_Coherence):
    def test_coherent_triage_passes(self) -> None:
        result = check_thread_ids(self.threads, self.triage(*_coherent_triage()))
        self.assertEqual(result.halts(repair=False), ())
        self.assertEqual((result.checked, result.skipped_null), (3, 1))

    def test_null_ids_skipped_even_with_coordinates(self) -> None:
        """A review-body finding quoting a path:line must not halt the run."""
        path = self.triage(
            _triage(None, "wf.yaml", 289, db_id=900),
            _triage(None, "other.py", 3, db_id=None, discriminator=None),
        )
        result = check_thread_ids(self.threads, path)
        self.assertEqual(
            (result.checked, result.skipped_null, result.halts(repair=False)), (0, 2, ())
        )

    def test_fabricated_id_halts(self) -> None:
        entry = _triage(REAL_ID_A + "_missing_defer_case", "wf.yaml", 7, db_id=101)
        result = check_thread_ids(self.threads, self.triage(entry))
        self.assertEqual(result.issues, (f"triage threads[0]: {ISSUE_ABSENT}",))

    def test_swapped_ids_on_shared_coordinates_halt(self) -> None:
        """Coordinates match both ways round; only the discriminator sees it."""
        path = self.triage(
            _triage(REAL_ID_A, "wf.yaml", 7, db_id=102),
            _triage(REAL_ID_B, "wf.yaml", 7, db_id=101),
        )
        result = check_thread_ids(self.threads, path)
        self.assertEqual(
            result.issues,
            (
                f"triage threads[0]: {ISSUE_MISMATCH}",
                f"triage threads[1]: {ISSUE_MISMATCH}",
            ),
        )
        self.assertEqual(result.relabels, ())
        self.assertEqual(result.halts(repair=True), result.issues)

    def test_swapped_fingerprints_halt(self) -> None:
        path = self.triage(
            _triage_fp(REAL_ID_A, "wf.yaml", 7, body_fingerprint(self.BODY_B)),
            _triage_fp(REAL_ID_B, "wf.yaml", 7, body_fingerprint(self.BODY_A)),
        )
        self.assertEqual(len(check_thread_ids(self.threads, path).issues), 2)

    def test_fingerprint_with_newlines_collapsed_halts(self) -> None:
        """The paraphrased algorithm must not pass the gate."""
        wrong = body_fingerprint(" ".join(self.BODY_A.split()))
        path = self.triage(_triage_fp(REAL_ID_A, "wf.yaml", 7, wrong))
        self.assertEqual(len(check_thread_ids(self.threads, path).issues), 1)

    def test_shifted_id_with_other_coordinates_halts_not_relabels(self) -> None:
        """A real id belonging to another thread: discriminator catches it
        before the coordinate difference could be 'repaired'."""
        path = self.triage(_triage(REAL_ID_TRAILING_DASH, "wf.yaml", 7, db_id=101))
        result = check_thread_ids(self.threads, path)
        self.assertEqual(result.issues, (f"triage threads[0]: {ISSUE_MISMATCH}",))
        self.assertEqual(result.relabels, ())

    def test_discriminator_missing_or_unknown_halts(self) -> None:
        for disc in (None, "coordinates", ""):
            with self.subTest(discriminator=disc):
                path = self.triage(_triage(REAL_ID_A, "wf.yaml", 7, db_id=101, discriminator=disc))
                self.assertEqual(
                    check_thread_ids(self.threads, path).issues,
                    (f"triage threads[0]: {ISSUE_BAD_DISCRIMINATOR}",),
                )

    def test_named_discriminator_without_value_halts(self) -> None:
        path = self.triage(
            _triage(REAL_ID_A, "wf.yaml", 7, db_id=None),
            _triage_fp(REAL_ID_B, "wf.yaml", 7, None),
        )
        self.assertEqual(
            check_thread_ids(self.threads, path).issues,
            (
                f"triage threads[0]: {ISSUE_NO_RECORDED_VALUE}",
                f"triage threads[1]: {ISSUE_NO_RECORDED_VALUE}",
            ),
        )

    def test_fetch_without_database_id_halts(self) -> None:
        threads = self.write(
            "threads.json",
            {
                "threads": [
                    _fetched(REAL_ID_A, "wf.yaml", 7, db_id=None, body=self.BODY_A),
                ]
            },
        )
        path = self.triage(_triage(REAL_ID_A, "wf.yaml", 7, db_id=101))
        self.assertEqual(
            check_thread_ids(threads, path).issues,
            (f"triage threads[0]: {ISSUE_FETCH_HAS_NO_VALUE}",),
        )

    def test_database_id_as_digit_string_matches(self) -> None:
        path = self.triage(_triage(REAL_ID_A, "wf.yaml", 7, db_id="101"))
        self.assertEqual(check_thread_ids(self.threads, path).halts(repair=False), ())

    def test_bool_database_id_is_not_a_value(self) -> None:
        path = self.triage(_triage(REAL_ID_A, "wf.yaml", 7, db_id=True))
        self.assertEqual(len(check_thread_ids(self.threads, path).issues), 1)

    def test_coordinate_only_difference_is_a_relabel(self) -> None:
        path = self.triage(_triage(REAL_ID_A, "wf.yaml", 9, db_id=101))
        result = check_thread_ids(self.threads, path)
        self.assertEqual(result.issues, ())
        self.assertEqual(len(result.relabels), 1)
        self.assertEqual(len(result.halts(repair=False)), 1)
        self.assertEqual(result.halts(repair=True), ())

    def test_repeated_id_in_fetch_raises(self) -> None:
        threads = self.write(
            "threads.json",
            {
                "threads": [
                    _fetched(REAL_ID_A, "a", 1, db_id=1, body="a"),
                    _fetched(REAL_ID_A, "b", 2, db_id=2, body="b"),
                ]
            },
        )
        with self.assertRaises(ValueError):
            check_thread_ids(threads, self.triage())

    def test_malformed_triage_raises(self) -> None:
        with self.assertRaises(ValueError):
            check_thread_ids(self.threads, self.write("triage.json", {"threads": None}))


class TestCheckThreadIdsHandler(_Coherence):
    def run_handler(self, triage_path: str, *, repair: bool) -> tuple[int, str, str]:
        args = argparse.Namespace(threads=self.threads, triage=triage_path, repair=repair)
        return _call(_cmd_check_thread_ids, args)

    def test_pass_states_zero_repairs_explicitly(self) -> None:
        code, out, err = self.run_handler(self.triage(*_coherent_triage()), repair=True)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("ok checked=3 repaired=0 skipped_null=1 halted=0", out)

    def test_relabel_without_repair_halts_and_writes_nothing(self) -> None:
        path = self.triage(_triage(REAL_ID_A, "wf.yaml", 9, db_id=101))
        before = self.read("triage.json")
        code, out, _ = self.run_handler(path, repair=False)
        self.assertEqual(code, 1)
        self.assertIn("HALT", out)
        self.assertEqual(self.read("triage.json"), before)

    def test_repair_rewrites_coordinates_and_records_audit(self) -> None:
        path = self.triage(
            _triage(REAL_ID_A, "wf.yaml", 9, db_id=101), extra={"_id_repairs": [{"earlier": True}]}
        )
        code, out, _ = self.run_handler(path, repair=True)
        self.assertEqual(code, 0)
        self.assertIn("repaired=1", out)
        doc = self.read("triage.json")
        self.assertEqual((doc["threads"][0]["path"], doc["threads"][0]["line"]), ("wf.yaml", 7))
        self.assertEqual(
            doc["_id_repairs"],
            [
                {"earlier": True},
                {
                    "thread_id": REAL_ID_A,
                    "from": {"path": "wf.yaml", "line": 9},
                    "to": {"path": "wf.yaml", "line": 7},
                },
            ],
        )
        # Idempotent: a second pass finds nothing left to repair.
        self.assertIn("repaired=0", self.run_handler(path, repair=True)[1])

    def test_repair_writes_nothing_when_anything_halts(self) -> None:
        path = self.triage(
            _triage(REAL_ID_A, "wf.yaml", 9, db_id=101),
            _triage(REAL_ID_B, "wf.yaml", 7, db_id=999),
        )
        before = self.read("triage.json")
        code, _, _ = self.run_handler(path, repair=True)
        self.assertEqual(code, 1)
        self.assertEqual(self.read("triage.json"), before)

    def test_rejected_id_never_echoed(self) -> None:
        hostile = "PRRT_x$(touch pwned)'; rm -rf /"
        code, out, err = self.run_handler(
            self.triage(_triage(hostile, "wf.yaml", 7, db_id=101)), repair=True
        )
        self.assertEqual(code, 1)
        self.assertNotIn("pwned", out + err)
        self.assertIn("triage threads[0]", err)

    def test_unreadable_triage_exits_one(self) -> None:
        code, _, err = self.run_handler(str(self.root / "absent.json"), repair=False)
        self.assertEqual(code, 1)
        self.assertIn("check-thread-ids:", err)


# ---------------------------------------------------------------------------
# End to end through the real wrapper
# ---------------------------------------------------------------------------


class TestReviewIdsEndToEnd(_Coherence):
    """Exit status through ./bin/workflow is the contract the YAML branches on."""

    def workflow(self, *argv: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # nosec B603 - fixed argv, no shell, repo-owned binary
            [str(bin_path("workflow")), *argv],
            capture_output=True,
            text=True,
            cwd=str(repo_root()),
            check=False,
            timeout=_WRAPPER_TIMEOUT_S,
        )

    def test_check_fix_index_pass_and_fail(self) -> None:
        good = self.write("fix-index.json", _index(_ids(REAL_ID_TRAILING_DASH, UNLINKED_A)))
        self.assertEqual(self.workflow("check-fix-index", good).returncode, 0)
        bad = self.write("bad-index.json", _index([_entry("x", "a$(id)b"), *_ids("y", "y")]))
        proc = self.workflow("check-fix-index", bad)
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("$(id)", proc.stdout + proc.stderr)

    def test_thread_fingerprints_known_answer(self) -> None:
        path = self.write(
            "threads.json",
            {
                "threads": [
                    _fetched(REAL_ID_A, "a.py", 1, db_id=1, body=KNOWN_BODY),
                ]
            },
        )
        proc = self.workflow("thread-fingerprints", path)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)[0]["body_fingerprint"], KNOWN_FINGERPRINT)

    def test_check_thread_ids_pass_swap_and_repair(self) -> None:
        self.assertEqual(
            self.workflow(
                "check-thread-ids", self.threads, self.triage(*_coherent_triage())
            ).returncode,
            0,
        )
        swap = self.triage(
            _triage(REAL_ID_A, "wf.yaml", 7, db_id=102), _triage(REAL_ID_B, "wf.yaml", 7, db_id=101)
        )
        self.assertEqual(
            self.workflow("check-thread-ids", self.threads, swap, "--repair").returncode, 1
        )
        relabel = self.triage(_triage(REAL_ID_A, "wf.yaml", 9, db_id=101))
        self.assertEqual(self.workflow("check-thread-ids", self.threads, relabel).returncode, 1)
        self.assertEqual(
            self.workflow("check-thread-ids", self.threads, relabel, "--repair").returncode, 0
        )
        self.assertEqual(self.read("triage.json")["threads"][0]["line"], 7)
