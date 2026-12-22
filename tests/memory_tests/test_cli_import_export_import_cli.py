"""Coverage for memory.commands.import_cmd and memory.commands.export_cmd (import helpers and CLI):
error paths (missing selector, no stores, blocking redactions, bad bundle path),
--on-conflict skip/rename/overwrite dispositions, native-file overwrite guard,
--dry-run, and export's confirmation/--yes/--output paths.

Patches discover_stores where it is USED in each command module, not
where it is defined, per project convention.
"""

from __future__ import annotations

import json
import ntpath
import unittest
from pathlib import Path
from unittest.mock import patch

from memory.bundle import IMPORT_MARKER_KEY
from memory.commands import import_cmd
from memory.models import MemoryBundle
from tests.memory_tests.cli_import_export_helpers import (
    _requires_symlinks,
    _store_from_slug,
    _store_with_index,
    _write_bundle_file,
)
from tests.memory_tests.fixtures import (
    MemoryTestCase,
    make_projects_root,
    run_memory_cli,
    sample_bundle,
)

# ---------------------------------------------------------------------------
# import_cmd — helper unit coverage
# ---------------------------------------------------------------------------


class TestImportHelpers(MemoryTestCase):
    """Unit coverage for import_cmd helper functions."""

    def test_slugify_lowercases_and_underscores(self) -> None:
        self.assertEqual(import_cmd._slugify("My Cool Memory!"), "my_cool_memory")

    def test_slugify_empty_result_falls_back_to_memory(self) -> None:
        self.assertEqual(import_cmd._slugify("!!!"), "memory")

    def test_derive_slug_uses_name_when_present(self) -> None:
        bundle = sample_bundle()
        em = bundle.memories[0]
        self.assertEqual(import_cmd._derive_slug(em, counter=7), "test_memory")

    def test_derive_slug_falls_back_to_counter_when_no_name(self) -> None:
        import dataclasses

        bundle = sample_bundle()
        em = bundle.memories[0]
        fm_no_name = dataclasses.replace(em.frontmatter, name=None)
        em_no_name = dataclasses.replace(em, frontmatter=fm_no_name)

        self.assertEqual(import_cmd._derive_slug(em_no_name, counter=7), "memory_0007")

    def test_is_native_file_true_when_marker_absent(self) -> None:
        native = self.tmp / "native.md"
        native.write_text("---\nname: native\n---\n\nnative body\n", encoding="utf-8")

        self.assertTrue(import_cmd._is_native_file(native))

    def test_is_native_file_false_when_marker_present(self) -> None:
        imported = self.tmp / "imported.md"
        imported.write_text(
            f"---\nmetadata:\n  {IMPORT_MARKER_KEY}:\n    origin_repo: null\n---\n\nbody\n",
            encoding="utf-8",
        )

        self.assertFalse(import_cmd._is_native_file(imported))

    def test_is_native_file_unreadable_treated_as_native(self) -> None:
        missing = self.tmp / "does-not-exist.md"

        self.assertTrue(import_cmd._is_native_file(missing))

    def test_is_native_file_true_when_marker_word_only_in_body(self) -> None:
        native = self.tmp / "mentions.md"
        native.write_text(
            f"---\nname: native\ndescription: about {IMPORT_MARKER_KEY}\n---\n\n"
            f"discusses {IMPORT_MARKER_KEY} in prose\n",
            encoding="utf-8",
        )

        self.assertTrue(import_cmd._is_native_file(native))


# ---------------------------------------------------------------------------
# import_cmd — CLI coverage
# ---------------------------------------------------------------------------


class TestImportMainCli(MemoryTestCase):
    """End-to-end coverage of import via memory.cli.main argv handling, dispositions, and exit codes."""

    def setUp(self) -> None:
        super().setUp()
        self.projects_root = make_projects_root(self.tmp)
        # These tests exercise dispositions, not store targeting: pin the
        # strict cwd resolver to the single patched store (targeting is
        # covered by TestImportStoreTargeting).
        patcher = patch(
            "memory.commands._common.resolve_current_store",
            side_effect=lambda stores, strict=False: stores[0] if stores else None,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_bad_bundle_path_returns_validation_error(self) -> None:
        rc, _, _ = run_memory_cli(["import", str(self.tmp / "does-not-exist.yaml")])

        self.assertEqual(rc, 1)

    def test_malformed_bundle_content_returns_validation_error(self) -> None:
        bad_path = self.tmp / "bad.yaml"
        bad_path.write_text("not: a, valid: [bundle", encoding="utf-8")

        rc, _, _ = run_memory_cli(["import", str(bad_path)])

        self.assertEqual(rc, 1)

    def test_blocking_redaction_in_bundle_body_rejected(self) -> None:
        import dataclasses

        bundle = sample_bundle()
        em = bundle.memories[0]
        dirty_em = dataclasses.replace(em, body=em.body + "\nAKIA" + "0123456789ABCDEF\n")
        dirty_bundle = MemoryBundle(
            bundle_version=bundle.bundle_version,
            created_at=bundle.created_at,
            memories=(dirty_em,),
            notes=bundle.notes,
        )
        bundle_path = _write_bundle_file(self.tmp, dirty_bundle)

        rc, _, _ = run_memory_cli(["import", str(bundle_path)])

        self.assertEqual(rc, 1)

    def test_no_stores_found_prints_error_and_returns_1(self) -> None:
        bundle = sample_bundle()
        bundle_path = _write_bundle_file(self.tmp, bundle)

        with patch("memory.commands._common.discover_stores", return_value=()):
            rc, _, err = run_memory_cli(["import", str(bundle_path)])

        self.assertEqual(rc, 1)
        self.assertIn("No memory stores found", err)

    def test_import_new_memory_writes_file_and_reports_imported(self) -> None:
        store = _store_from_slug(self.projects_root)
        bundle = sample_bundle()
        bundle_path = _write_bundle_file(self.tmp, bundle)

        with patch("memory.commands._common.discover_stores", return_value=(store,)):
            rc, out, _ = run_memory_cli(["import", str(bundle_path), "--format", "json"])

        self.assertEqual(rc, 0)
        rows = json.loads(out)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action"], "imported")
        written = Path(store.root) / "memory" / "imported_test_memory.md"
        self.assertTrue(written.exists())

    def test_dry_run_does_not_write_file(self) -> None:
        store = _store_from_slug(self.projects_root)
        bundle = sample_bundle()
        bundle_path = _write_bundle_file(self.tmp, bundle)

        with patch("memory.commands._common.discover_stores", return_value=(store,)):
            rc, _, _ = run_memory_cli(["import", str(bundle_path), "--dry-run"])

        self.assertEqual(rc, 0)
        written = Path(store.root) / "memory" / "imported_test_memory.md"
        self.assertFalse(written.exists())

    def test_on_conflict_skip_reports_skipped_when_file_exists(self) -> None:
        store = _store_from_slug(self.projects_root)
        target = Path(store.root) / "memory" / "imported_test_memory.md"
        original_content = "pre-existing content\n"
        target.write_text(original_content, encoding="utf-8")
        bundle = sample_bundle()
        bundle_path = _write_bundle_file(self.tmp, bundle)

        with patch("memory.commands._common.discover_stores", return_value=(store,)):
            rc, out, _ = run_memory_cli(
                ["import", str(bundle_path), "--on-conflict", "skip", "--format", "json"]
            )

        self.assertEqual(rc, 0)
        rows = json.loads(out)
        self.assertEqual(rows[0]["action"], "skipped")
        self.assertEqual(rows[0]["reason"], "file exists")
        self.assertEqual(target.read_text(encoding="utf-8"), original_content)

    def test_on_conflict_rename_creates_numbered_file(self) -> None:
        store = _store_from_slug(self.projects_root)
        target = Path(store.root) / "memory" / "imported_test_memory.md"
        target.write_text("pre-existing content\n", encoding="utf-8")
        bundle = sample_bundle()
        bundle_path = _write_bundle_file(self.tmp, bundle)

        with patch("memory.commands._common.discover_stores", return_value=(store,)):
            rc, out, _ = run_memory_cli(
                ["import", str(bundle_path), "--on-conflict", "rename", "--format", "json"]
            )

        self.assertEqual(rc, 0)
        rows = json.loads(out)
        self.assertEqual(rows[0]["action"], "renamed")
        renamed = Path(store.root) / "memory" / "imported_test_memory_1.md"
        self.assertTrue(renamed.exists())

    def test_on_conflict_overwrite_native_file_returns_error_row(self) -> None:
        """A native (no bundle_import) file cannot be overwritten — returns an error disposition."""
        store = _store_from_slug(self.projects_root)
        target = Path(store.root) / "memory" / "imported_test_memory.md"
        target.write_text("---\nname: native\n---\n\nnative content\n", encoding="utf-8")
        bundle = sample_bundle()
        bundle_path = _write_bundle_file(self.tmp, bundle)

        with patch("memory.commands._common.discover_stores", return_value=(store,)):
            rc, out, _ = run_memory_cli(
                ["import", str(bundle_path), "--on-conflict", "overwrite", "--format", "json"]
            )

        # emit_rows succeeds even though the row reports an error action
        self.assertEqual(rc, 0)
        rows = json.loads(out)
        self.assertEqual(rows[0]["action"], "error")
        self.assertIn("native memory", rows[0]["reason"])
        self.assertEqual(
            target.read_text(encoding="utf-8"),
            "---\nname: native\n---\n\nnative content\n",
        )

    def test_on_conflict_overwrite_imported_file_writes_bak_and_overwrites(self) -> None:
        store = _store_from_slug(self.projects_root)
        target = Path(store.root) / "memory" / "imported_test_memory.md"
        target.write_text(
            f"---\nmetadata:\n  {IMPORT_MARKER_KEY}:\n    origin_repo: null\n---\n\nold body\n",
            encoding="utf-8",
        )
        bundle = sample_bundle()
        bundle_path = _write_bundle_file(self.tmp, bundle)

        with patch("memory.commands._common.discover_stores", return_value=(store,)):
            rc, out, _ = run_memory_cli(
                ["import", str(bundle_path), "--on-conflict", "overwrite", "--format", "json"]
            )

        self.assertEqual(rc, 0)
        rows = json.loads(out)
        self.assertEqual(rows[0]["action"], "overwrite")
        bak_file = Path(str(target) + ".bak")
        self.assertTrue(bak_file.exists())
        self.assertIn("old body", bak_file.read_text(encoding="utf-8"))
        self.assertNotIn("old body", target.read_text(encoding="utf-8"))

    def test_reindex_appends_entry_on_success(self) -> None:
        store = _store_with_index(self.tmp)
        bundle = sample_bundle()
        bundle_path = _write_bundle_file(self.tmp, bundle)

        with patch("memory.commands._common.discover_stores", return_value=(store,)):
            rc, _, _ = run_memory_cli(["import", str(bundle_path), "--reindex", "--format", "json"])

        self.assertEqual(rc, 0)
        self.assertIsNotNone(store.index_path)
        index_content = Path(str(store.index_path)).read_text(encoding="utf-8")
        self.assertIn("test_memory", index_content)

    def test_reindex_failure_is_warned_not_fatal(self) -> None:
        """If reindexing raises, import still succeeds — the row still reports 'imported'."""
        store = _store_with_index(self.tmp)
        bundle = sample_bundle()
        bundle_path = _write_bundle_file(self.tmp, bundle)

        with (
            patch("memory.commands._common.discover_stores", return_value=(store,)),
            patch("memory.parser.parse_memory_file", side_effect=RuntimeError("boom")),
        ):
            rc, out, err = run_memory_cli(
                ["import", str(bundle_path), "--reindex", "--format", "json"]
            )

        self.assertEqual(rc, 0)
        rows = json.loads(out)
        self.assertEqual(rows[0]["action"], "imported")
        self.assertIn("Warning: reindex failed", err)

    def test_write_atomic_error_returns_error_row(self) -> None:
        store = _store_from_slug(self.projects_root)
        bundle = sample_bundle()
        bundle_path = _write_bundle_file(self.tmp, bundle)

        with (
            patch("memory.commands._common.discover_stores", return_value=(store,)),
            patch(
                "memory.commands.import_cmd._write_atomic",
                side_effect=OSError("disk full"),
            ),
        ):
            rc, out, _ = run_memory_cli(["import", str(bundle_path), "--format", "json"])

        self.assertEqual(rc, 0)
        rows = json.loads(out)
        self.assertEqual(rows[0]["action"], "error")
        self.assertIn("disk full", rows[0]["reason"])

    @_requires_symlinks
    def test_dangling_symlink_target_refused(self) -> None:
        """A dangling link at the target reads as 'new memory' but is not followed."""
        store = _store_from_slug(self.projects_root)
        bundle = sample_bundle()
        bundle_path = _write_bundle_file(self.tmp, bundle)

        with patch("memory.commands._common.discover_stores", return_value=(store,)):
            # First dry-run to discover the target filename
            _, out, _ = run_memory_cli(
                ["import", str(bundle_path), "--dry-run", "--format", "json"]
            )
            target_name = json.loads(out)[0]["target"]
            # Plant a dangling symlink at the target
            escaped = self.tmp / "outside" / "planted.md"
            link = Path(store.root) / "memory" / target_name
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(escaped)

            rc, out, _ = run_memory_cli(["import", str(bundle_path), "--format", "json"])

        self.assertEqual(rc, 0)
        rows = json.loads(out)
        self.assertEqual(rows[0]["action"], "error")
        self.assertIn("refusing to write through symlink", rows[0]["reason"])
        self.assertFalse(escaped.exists())
        self.assertTrue(link.is_symlink())

    def test_custom_prefix_applied_to_target_filename(self) -> None:
        store = _store_from_slug(self.projects_root)
        bundle = sample_bundle()
        bundle_path = _write_bundle_file(self.tmp, bundle)

        with patch("memory.commands._common.discover_stores", return_value=(store,)):
            rc, out, _ = run_memory_cli(
                ["import", str(bundle_path), "--prefix", "custom_", "--format", "json"]
            )

        self.assertEqual(rc, 0)
        rows = json.loads(out)
        self.assertEqual(rows[0]["target"], "custom_test_memory.md")
        self.assertTrue((Path(store.root) / "memory" / "custom_test_memory.md").is_file())

    def test_prefix_with_path_separator_is_rejected_before_any_write(self) -> None:
        """A --prefix that would leave <store>/memory/ fails validation and writes nothing."""
        store = _store_from_slug(self.projects_root)
        bundle = sample_bundle()
        bundle_path = _write_bundle_file(self.tmp, bundle)

        for prefix in ["../escaped_", "../../../escaped_", "sub/escaped_", "/nonexistent/escaped_"]:
            with self.subTest(prefix=prefix):
                before = sorted(p for p in self.tmp.rglob("*") if p.is_file())

                with patch("memory.commands._common.discover_stores", return_value=(store,)):
                    rc, _, err = run_memory_cli(
                        ["import", str(bundle_path), "--prefix", prefix, "--format", "json"]
                    )

                self.assertEqual(rc, 1, f"expected exit 1 for prefix={prefix!r}")
                self.assertIn("--prefix", err)
                self.assertIn("path separators", err)
                self.assertFalse(list(self.tmp.rglob("*escaped_*")))
                self.assertEqual(sorted(p for p in self.tmp.rglob("*") if p.is_file()), before)

    def test_dot_only_prefix_stays_a_filename(self) -> None:
        """'..' without a separator is just part of the filename, not a traversal."""
        store = _store_from_slug(self.projects_root)
        bundle = sample_bundle()
        bundle_path = _write_bundle_file(self.tmp, bundle)

        with patch("memory.commands._common.discover_stores", return_value=(store,)):
            rc, out, _ = run_memory_cli(
                ["import", str(bundle_path), "--prefix", "..", "--format", "json"]
            )

        self.assertEqual(rc, 0)
        rows = json.loads(out)
        self.assertEqual(rows[0]["target"], "..test_memory.md")
        self.assertTrue((Path(store.root) / "memory" / "..test_memory.md").is_file())

    def test_drive_qualified_prefix_is_rejected_bare(self) -> None:
        # splitdrive only recognises drives on Windows; substituting ntpath's
        # implementation exercises the drive-qualified branch on every platform.
        with patch("memory.commands.import_cmd.os.path.splitdrive", ntpath.splitdrive):
            issue = import_cmd._prefix_issue("D:")
        self.assertIsNotNone(issue)
        self.assertIn("drive-qualified", issue or "")

    def test_drive_qualified_prefix_is_rejected_named(self) -> None:
        with patch("memory.commands.import_cmd.os.path.splitdrive", ntpath.splitdrive):
            issue = import_cmd._prefix_issue("c:imported_")
        self.assertIsNotNone(issue)
        self.assertIn("drive-qualified", issue or "")

    def test_plain_prefix_passes_under_windows_drive_rules(self) -> None:
        with patch("memory.commands.import_cmd.os.path.splitdrive", ntpath.splitdrive):
            issue = import_cmd._prefix_issue("imported_")
        self.assertIsNone(issue)

    def test_drive_qualified_prefix_rejected_before_bundle_is_read(self) -> None:
        bundle = sample_bundle()
        bundle_path = _write_bundle_file(self.tmp, bundle)

        with (
            patch("memory.commands.import_cmd.os.path.splitdrive", ntpath.splitdrive),
            patch("memory.commands.import_cmd.load_bundle") as mock_load,
            patch("memory.commands._common.discover_stores") as mock_discover,
        ):
            rc, _, err = run_memory_cli(["import", str(bundle_path), "--prefix", "D:"])

        self.assertEqual(rc, 1)
        self.assertIn("drive-qualified", err)
        mock_load.assert_not_called()
        mock_discover.assert_not_called()


if __name__ == "__main__":
    unittest.main()
