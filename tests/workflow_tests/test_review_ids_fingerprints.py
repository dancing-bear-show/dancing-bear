"""Tests for body/thread fingerprints and the fix-index check.

Tests for workflow.review_ids and its three ``./bin/workflow`` subcommands.

These checks were Python snippets embedded in review-fix-threads.yaml that no
test ever ran. Every rule here records a real failure on PR #391: shifted and
fabricated thread ids, swapped ids on a shared (path, line), and result keys
that collide or are unsafe as filenames. The fix-index and aggregate checks key
on PR #400's ``id`` / ``file_id`` scheme (core.copilot_overview).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
import unittest
from collections.abc import Sequence
from typing import Any

from core.overview_paths import file_id as parser_file_id
from tests.workflow_tests.helpers.review_ids import (
    _ABSENT,
    KNOWN_BODY,
    KNOWN_FINGERPRINT,
    REAL_ID_A,
    REAL_ID_TRAILING_DASH,
    UNLINKED_A,
    UNLINKED_B,
    _call,
    _entry,
    _fetched,
    _ids,
    _index,
    _JsonFiles,
)
from workflow.cli_dispatch_review import _cmd_check_fix_index, _cmd_thread_fingerprints
from workflow.review_ids import (
    FixIndexResult,
    body_fingerprint,
    check_fix_index,
    thread_fingerprints,
)

UNSAFE_FILE_IDS = ("../x", "a/b", ".hidden", "..", "a$(id)b", "body 0", "a;rm", "a'b", "-x", "a:b")


# ---------------------------------------------------------------------------
# Fingerprint
# ---------------------------------------------------------------------------


class TestBodyFingerprint(unittest.TestCase):
    def test_known_answer(self) -> None:
        """Pinned value: any change to the algorithm fails here first."""
        self.assertEqual(body_fingerprint(KNOWN_BODY), KNOWN_FINGERPRINT)

    def test_keeps_line_structure(self) -> None:
        """Newlines are NOT collapsed -- the paraphrase that did so was wrong."""
        self.assertNotEqual(body_fingerprint("a\nb"), body_fingerprint("a b"))

    def test_crlf_equals_lf(self) -> None:
        self.assertEqual(body_fingerprint("a\r\nb"), body_fingerprint("a\nb"))

    def test_intra_line_whitespace_collapses(self) -> None:
        self.assertEqual(body_fingerprint("  a \t  b  "), body_fingerprint("a b"))

    def test_is_lowercase_sha256_hex(self) -> None:
        self.assertRegex(body_fingerprint("x"), r"\A[0-9a-f]{64}\Z")

    def test_empty_and_whitespace_only_bodies_equal_sha256_of_empty(self) -> None:
        empty = hashlib.sha256(b"").hexdigest()
        self.assertEqual(body_fingerprint(""), empty)
        self.assertEqual(body_fingerprint(" \t\r\n \n  "), empty)
        self.assertNotEqual(body_fingerprint("x"), empty)

    def test_leading_and_trailing_blank_lines_are_stripped(self) -> None:
        self.assertEqual(body_fingerprint("\n\n a\nb \n\n"), body_fingerprint("a\nb"))
        self.assertNotEqual(body_fingerprint("a\nb"), body_fingerprint("a\nc"))

    def test_interior_blank_line_is_kept(self) -> None:
        self.assertNotEqual(body_fingerprint("a\n\nb"), body_fingerprint("a\nb"))

    def test_zero_width_space_is_not_stripped(self) -> None:
        """U+200B is not whitespace to str.split, so it changes the fingerprint."""
        self.assertNotEqual(body_fingerprint("a\u200bb"), body_fingerprint("ab"))
        self.assertNotEqual(body_fingerprint("a\u200b"), body_fingerprint("a"))
        self.assertEqual(body_fingerprint("a\u200b b"), body_fingerprint("a\u200b  b"))

    def test_non_ascii_body_is_hashed_as_utf8(self) -> None:
        expected = hashlib.sha256("café".encode()).hexdigest()
        self.assertEqual(body_fingerprint("café"), expected)
        self.assertNotEqual(body_fingerprint("café"), body_fingerprint("cafe"))


class TestThreadFingerprints(_JsonFiles):
    def test_rows_by_position(self) -> None:
        path = self.write(
            "threads.json",
            {
                "threads": [
                    _fetched(REAL_ID_A, "a.py", 1, db_id=11, body=KNOWN_BODY),
                    {"thread_id": None, "path": None, "line": None, "comments": []},
                ]
            },
        )
        rows = thread_fingerprints(path)
        self.assertEqual([r.index for r in rows], [0, 1])
        self.assertEqual(rows[0].thread_id, REAL_ID_A)
        self.assertEqual(rows[0].database_id, 11)
        self.assertEqual(rows[0].body_fingerprint, KNOWN_FINGERPRINT)
        self.assertIsNone(rows[1].body_fingerprint)
        self.assertIsNone(rows[1].database_id)

    def test_missing_threads_list_raises(self) -> None:
        with self.assertRaises(ValueError):
            thread_fingerprints(self.write("threads.json", {"threads": {}}))

    def test_non_object_entry_raises(self) -> None:
        with self.assertRaises(ValueError):
            thread_fingerprints(self.write("threads.json", {"threads": ["x"]}))

    def test_handler_emits_json(self) -> None:
        path = self.write(
            "threads.json",
            {
                "threads": [
                    _fetched(REAL_ID_A, "a.py", 1, db_id=11, body=KNOWN_BODY),
                ]
            },
        )
        code, out, _ = _call(_cmd_thread_fingerprints, argparse.Namespace(file=path))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)[0]["body_fingerprint"], KNOWN_FINGERPRINT)

    def test_handler_unreadable_file_exits_one(self) -> None:
        missing = str(self.root / "absent.json")
        code, out, _ = _call(_cmd_thread_fingerprints, argparse.Namespace(file=missing))
        self.assertEqual((code, out), (1, ""))


# ---------------------------------------------------------------------------
# fix-index gate: id and file_id
# ---------------------------------------------------------------------------


class TestCheckFixIndex(_JsonFiles):
    def check(self, *groups: Sequence[dict[str, Any]]) -> FixIndexResult:
        return check_fix_index(self.write("fix-index.json", _index(*groups)))

    def test_real_ids_and_their_file_ids_pass(self) -> None:
        result = self.check(
            _ids(REAL_ID_TRAILING_DASH, UNLINKED_A),
            _ids("comment:123456789", REAL_ID_A, UNLINKED_B),
        )
        self.assertTrue(result.ok, result.failures)
        self.assertEqual(result.checked, 5)

    def test_parser_file_id_with_dot_passes(self) -> None:
        """PR #400's file_ids keep '.', e.g. unlinked-src-a-b.py-10-<hash>."""
        self.assertIn(".", parser_file_id(UNLINKED_A))
        self.assertTrue(self.check(_ids(UNLINKED_A)).ok)

    def test_id_is_not_pattern_checked(self) -> None:
        """An id is identity, not a filename: ':' and '/' are legitimate."""
        self.assertTrue(self.check([_entry("unlinked:a/b.py:1", "safe-name")]).ok)

    def test_empty_index_passes(self) -> None:
        self.assertTrue(check_fix_index(self.write("fix-index.json", {"total": 0, "items": []})).ok)

    def test_duplicate_id_across_items_fails(self) -> None:
        result = self.check([_entry(REAL_ID_A, "f-one")], [_entry(REAL_ID_A, "f-two")])
        self.assertEqual(
            result.failures,
            ("items[1].data.threads[0]: id duplicates items[0].data.threads[0]",),
        )

    def test_duplicate_file_id_fails(self) -> None:
        """Two findings writing one result file: the second overwrites the first."""
        result = self.check([_entry(UNLINKED_A, "same"), _entry(UNLINKED_B, "same")])
        self.assertEqual(
            result.failures,
            ("items[0].data.threads[1]: file_id duplicates items[0].data.threads[0]",),
        )

    def test_several_missing_report_as_missing_not_duplicate(self) -> None:
        result = self.check(
            [
                _entry(_ABSENT, "f1"),
                _entry(None, "f2"),
                _entry("", "f3"),
                _entry("x1", None),
                _entry("x2", ""),
            ]
        )
        self.assertEqual(len(result.failures), 5)
        for failure in result.failures:
            with self.subTest(failure=failure):
                self.assertIn("is missing", failure)
                self.assertNotIn("duplicate", failure)

    def test_each_unsafe_file_id_fails(self) -> None:
        for fid in UNSAFE_FILE_IDS:
            with self.subTest(file_id=fid):
                result = self.check([_entry("x", fid)])
                self.assertFalse(result.ok)
                self.assertIn("file_id is not [A-Za-z0-9]", result.failures[0])

    def test_leading_dash_or_dot_is_rejected(self) -> None:
        """A leading '-' reads as an option and a leading '.' as hidden or
        '..'; the verdict, not just the message, must reject both."""
        for fid in ("-x", "-", ".x", ".", "..", "--help"):
            with self.subTest(file_id=fid):
                self.assertFalse(self.check([_entry("x", fid)]).ok)

    def test_non_string_values_fail(self) -> None:
        self.assertIn("id is not a string", self.check([_entry(123, "f")]).failures[0])
        self.assertIn("file_id is not a string", self.check([_entry("x", 123)]).failures[0])

    def test_length_boundary(self) -> None:
        self.assertTrue(self.check([_entry("x", "a" * 200)]).ok)
        self.assertFalse(self.check([_entry("x", "a" * 201)]).ok)

    def test_trailing_newline_is_rejected(self) -> None:
        """fullmatch, not match-with-$: '$' would accept a trailing newline."""
        self.assertFalse(self.check([_entry("x", "abc\n")]).ok)

    def test_rejected_values_never_echoed(self) -> None:
        entries = [_entry(f"id-{n}", f) for n, f in enumerate(UNSAFE_FILE_IDS)]
        entries += [
            _entry("dup-id", "f-a"),
            _entry("dup-id", "f-b"),
            _entry("i-a", "dup-file"),
            _entry("i-b", "dup-file"),
        ]
        text = "\n".join(self.check(entries).failures)
        for value in (*UNSAFE_FILE_IDS, "dup-id", "dup-file"):
            with self.subTest(value=value):
                self.assertNotIn(value, text)

    def test_malformed_index_raises(self) -> None:
        malformed: tuple[dict[str, object], ...] = (
            {"items": {}},
            {"items": [{"data": {}}]},
            {"items": ["x"]},
        )
        for doc in malformed:
            with self.subTest(doc=doc), self.assertRaises(ValueError):
                check_fix_index(self.write("fix-index.json", doc))


class TestCheckFixIndexOwnership(_JsonFiles):
    """Each file is owned by one item: items fan out to concurrent fixers,
    and two editing one file lose an update. extra_paths must not reopen it."""

    def check(self, *datas: dict[str, Any]) -> FixIndexResult:
        items = [
            {"index": str(i), "data": {"threads": _ids(f"id-{i}"), **d}}
            for i, d in enumerate(datas)
        ]
        return check_fix_index(self.write("fix-index.json", {"total": len(items), "items": items}))

    def test_disjoint_extra_paths_pass(self) -> None:
        result = self.check({"path": "src/a.py", "extra_paths": ["src/c.py"]}, {"path": "src/b.py"})
        self.assertTrue(result.ok, result.failures)

    def test_two_items_on_one_path_fail(self) -> None:
        result = self.check({"path": "src/a.py"}, {"path": "src/a.py"})
        self.assertEqual(
            result.failures, ("items[1].data: owns a file items[0].data already owns",)
        )

    def test_extra_path_owned_by_another_item_fails(self) -> None:
        """The PR 604 shape: a sweep finding in a file another group owns."""
        result = self.check({"path": "src/a.py"}, {"path": "src/b.py", "extra_paths": ["src/a.py"]})
        self.assertEqual(
            result.failures, ("items[1].data: owns a file items[0].data already owns",)
        )
        self.assertNotIn("src/a.py", "\n".join(result.failures))

    def test_repeat_within_one_item_is_not_a_collision(self) -> None:
        self.assertTrue(self.check({"path": "src/a.py", "extra_paths": ["src/a.py"]}).ok)

    def test_null_paths_never_collide(self) -> None:
        """PR-level groups have no file; several may exist."""
        self.assertTrue(self.check({"path": None}, {"path": None}).ok)

    def test_unsafe_extra_paths_fail_without_echo(self) -> None:
        for bad in ("../outside.py", "/etc/passwd", "src/$(id).py", "-rf", "a b.py"):
            with self.subTest(extra_path=bad):
                result = self.check({"path": "src/a.py", "extra_paths": ["src/ok.py", bad]})
                self.assertEqual(
                    result.failures, ("items[0].data.extra_paths[1]: is not a safe repo path",)
                )

    def test_protected_extra_paths_fail_at_dispatch(self) -> None:
        """check-paths refuses these at commit; the gate must refuse them first."""
        for bad in (".github/workflows/ci.yml", ".claude/settings.json", ".envrc", "src/.git/x"):
            with self.subTest(extra_path=bad):
                result = self.check({"path": "src/a.py", "extra_paths": [bad]})
                self.assertEqual(
                    result.failures, ("items[0].data.extra_paths[0]: is a protected path",)
                )

    def test_dotfile_that_is_not_protected_passes(self) -> None:
        self.assertTrue(self.check({"path": "src/a.py", "extra_paths": ["src/.hidden.py"]}).ok)

    def test_null_extra_paths_means_none(self) -> None:
        """The refix-dispatch prompt says omit when none; null must not abort the gate."""
        self.assertTrue(self.check({"path": "src/a.py", "extra_paths": None}).ok)

    def test_malformed_extra_paths_raise(self) -> None:
        for bad in ("src/a.py", [1], {"x": 1}):
            with self.subTest(extra_paths=bad), self.assertRaises(ValueError):
                self.check({"path": "src/a.py", "extra_paths": bad})


class TestCheckFixIndexSymlinks(_JsonFiles):
    """Ownership and the protected-path rule follow symlinks, not spellings."""

    def setUp(self) -> None:
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = os.path.realpath(tmp.name)
        self.repo = os.path.join(base, "repo")
        self.outside = os.path.join(base, "outside")
        for d in ("src", "bin", ".claude", self.outside):
            os.makedirs(os.path.join(self.repo, d) if d != self.outside else d)
        for f in ("bin/_router.py", "src/a.py"):
            open(os.path.join(self.repo, f), "w").close()
        open(os.path.join(self.outside, "x.py"), "w").close()
        self.link("bin/mail", "_router.py")
        self.link("bin/calendar", "_router.py")
        self.link("alias", ".claude")
        self.link("escape", self.outside)
        self.link("src/ok.py", "a.py")

    def link(self, name: str, target: str) -> None:
        os.symlink(target, os.path.join(self.repo, name))

    def check(self, *datas: dict[str, Any]) -> FixIndexResult:
        items = [
            {"index": str(i), "data": {"threads": _ids(f"id-{i}"), **d}}
            for i, d in enumerate(datas)
        ]
        index = self.write("fix-index.json", {"total": len(items), "items": items})
        return check_fix_index(index, repo_root=self.repo)

    def test_plain_file_and_in_repo_symlink_pass(self) -> None:
        result = self.check({"path": "bin/mail", "extra_paths": ["src/ok.py"]})
        self.assertTrue(result.ok, result.failures)

    def test_symlink_into_protected_dir_is_refused(self) -> None:
        result = self.check({"path": "src/a.py", "extra_paths": ["alias/settings.json"]})
        self.assertEqual(
            result.failures, ("items[0].data.extra_paths[0]: resolves to a protected path",)
        )

    def test_symlink_out_of_checkout_is_refused_without_echo(self) -> None:
        result = self.check({"path": "src/a.py", "extra_paths": ["escape/x.py"]})
        self.assertEqual(
            result.failures, ("items[0].data.extra_paths[0]: resolves outside the checkout",)
        )
        self.assertNotIn("escape", "\n".join(result.failures))

    def test_two_symlinks_to_one_file_have_one_owner(self) -> None:
        result = self.check({"path": "bin/mail"}, {"path": "bin/calendar"})
        self.assertEqual(
            result.failures, ("items[1].data: owns a file items[0].data already owns",)
        )

    def test_symlink_and_its_target_have_one_owner(self) -> None:
        result = self.check(
            {"path": "bin/_router.py"}, {"path": "src/x.py", "extra_paths": ["bin/mail"]}
        )
        self.assertEqual(
            result.failures, ("items[1].data: owns a file items[0].data already owns",)
        )

    def test_case_only_spellings_have_one_owner(self) -> None:
        result = self.check({"path": "src/A.py"}, {"path": "src/a.py"})
        self.assertEqual(
            result.failures, ("items[1].data: owns a file items[0].data already owns",)
        )

    def test_two_spellings_inside_one_item_are_not_a_collision(self) -> None:
        self.assertTrue(self.check({"path": "bin/mail", "extra_paths": ["bin/calendar"]}).ok)

    def test_primary_path_through_protected_symlink_is_refused(self) -> None:
        result = self.check({"path": "alias/settings.json"})
        self.assertEqual(result.failures, ("items[0].data.path: resolves to a protected path",))

    def test_primary_path_out_of_checkout_is_refused_without_echo(self) -> None:
        result = self.check({"path": "escape/x.py"})
        self.assertEqual(result.failures, ("items[0].data.path: resolves outside the checkout",))
        self.assertNotIn("escape", "\n".join(result.failures))

    def test_null_primary_path_is_skipped(self) -> None:
        self.assertTrue(self.check({"path": None, "extra_paths": ["src/a.py"]}).ok)


class TestCheckFixIndexDefaultRoot(_JsonFiles):
    """With no repo_root the gate uses this checkout, not the process cwd."""

    def check_from_foreign_cwd(self, *paths: str) -> FixIndexResult:
        items = [
            {"index": str(i), "data": {"path": p, "threads": _ids(f"id-{i}")}}
            for i, p in enumerate(paths)
        ]
        index = self.write("fix-index.json", {"total": len(items), "items": items})
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        os.symlink(".claude", os.path.join(tmp.name, "alias"))
        original = os.getcwd()
        self.addCleanup(os.chdir, original)
        os.chdir(tmp.name)
        return check_fix_index(index)

    def test_repo_symlink_collision_is_found_from_a_foreign_cwd(self) -> None:
        result = self.check_from_foreign_cwd("bin/mail", "bin/calendar")
        self.assertEqual(
            result.failures, ("items[1].data: owns a file items[0].data already owns",)
        )

    def test_cwd_symlink_is_not_judged_against_the_cwd(self) -> None:
        """``alias`` links into .claude only in the cwd; this checkout has no such path."""
        self.assertTrue(self.check_from_foreign_cwd("alias/settings.json").ok)


class TestCheckFixIndexHandler(_JsonFiles):
    def run_handler(self, doc: object) -> tuple[int, str, str]:
        path = self.write("fix-index.json", doc)
        return _call(_cmd_check_fix_index, argparse.Namespace(file=path))

    def test_pass_exits_zero(self) -> None:
        code, out, err = self.run_handler(_index(_ids(UNLINKED_A, REAL_ID_A)))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("ok checked=2 failed=0", out)

    def test_fail_exits_one_without_echo(self) -> None:
        entries = [_entry(f"id-{n}", f) for n, f in enumerate(UNSAFE_FILE_IDS)]
        code, out, err = self.run_handler(_index(entries))
        self.assertEqual(code, 1)
        self.assertIn(f"failed={len(UNSAFE_FILE_IDS)}", out)
        for value in UNSAFE_FILE_IDS:
            with self.subTest(value=value):
                self.assertNotIn(value, out + err)

    def test_malformed_file_exits_one(self) -> None:
        path = self.write("fix-index.json", {"items": 3})
        code, _, err = _call(_cmd_check_fix_index, argparse.Namespace(file=path))
        self.assertEqual(code, 1)
        self.assertIn("check-fix-index:", err)
