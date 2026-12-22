"""Coverage for memory.commands.import_cmd and memory.commands.export_cmd (export selection, CLI and round trip):
error paths (missing selector, no stores, blocking redactions, bad bundle path),
--on-conflict skip/rename/overwrite dispositions, native-file overwrite guard,
--dry-run, and export's confirmation/--yes/--output paths.

Patches discover_stores where it is USED in each command module, not
where it is defined, per project convention.
"""

from __future__ import annotations

import contextlib
import json
import unittest
from collections.abc import Iterator
from unittest.mock import patch

from memory.commands import export_cmd
from memory.discovery import load_store
from memory.models import MemoryStore
from tests.memory_tests.cli_import_export_helpers import _requires_symlinks, _store_from_slug
from tests.memory_tests.fixtures import (
    SLUG_MAIN,
    MemoryTestCase,
    make_projects_root,
    run_memory_cli,
)


@contextlib.contextmanager
def _export_store(store: MemoryStore) -> Iterator[None]:
    """Make export resolve ``store`` as the strict cwd match."""
    with (
        patch("memory.commands._common.discover_stores", return_value=(store,)),
        patch("memory.commands._common.resolve_current_store", return_value=store),
    ):
        yield


# ---------------------------------------------------------------------------
# export_cmd — _select_memories unit coverage
# ---------------------------------------------------------------------------


class TestExportSelectMemories(MemoryTestCase):
    """Unit coverage for _select_memories filter logic."""

    def setUp(self) -> None:
        super().setUp()
        self.projects_root = make_projects_root(self.tmp)

    def test_include_all_returns_every_memory(self) -> None:
        store = _store_from_slug(self.projects_root)

        selected = export_cmd._select_memories(store, slugs=None, types=None, include_all=True)

        self.assertEqual(selected, store.memories)

    def test_slug_filter_returns_only_matching(self) -> None:
        store = _store_from_slug(self.projects_root)

        selected = export_cmd._select_memories(
            store, slugs=["feedback_worktree"], types=None, include_all=False
        )

        self.assertEqual([m.slug for m in selected], ["feedback_worktree"])

    def test_type_filter_returns_only_matching(self) -> None:
        store = _store_from_slug(self.projects_root)

        selected = export_cmd._select_memories(
            store, slugs=None, types=["feedback"], include_all=False
        )

        self.assertTrue(
            all(
                m.frontmatter.type is not None and m.frontmatter.type.value == "feedback"
                for m in selected
            )
        )

    def test_no_selectors_returns_empty(self) -> None:
        store = _store_from_slug(self.projects_root)

        selected = export_cmd._select_memories(store, slugs=None, types=None, include_all=False)

        self.assertEqual(selected, ())


# ---------------------------------------------------------------------------
# export_cmd — CLI coverage
# ---------------------------------------------------------------------------


class TestExportMainCli(MemoryTestCase):
    """End-to-end coverage of export via memory.cli.main argv handling and exit codes."""

    def setUp(self) -> None:
        super().setUp()
        self.projects_root = make_projects_root(self.tmp)

    def test_missing_selector_returns_validation_error(self) -> None:
        rc, _, _ = run_memory_cli(["export"])

        self.assertEqual(rc, 1)

    def test_no_stores_found_prints_error_and_returns_1(self) -> None:
        with patch("memory.commands._common.discover_stores", return_value=()):
            rc, _, err = run_memory_cli(["export", "--all"])

        self.assertEqual(rc, 1)
        self.assertIn("No memory stores found", err)

    def test_no_memories_matched_returns_0_with_message(self) -> None:
        store = _store_from_slug(self.projects_root)

        with _export_store(store):
            rc, _, err = run_memory_cli(["export", "--slug", "does-not-exist"])

        self.assertEqual(rc, 0)
        self.assertIn("No memories matched", err)

    def test_blocking_redaction_aborts_export(self) -> None:
        """A memory body containing a block-severity secret refuses export."""
        projects_dir = self.tmp / "projects"
        slug = "-Users-alice-code-dirty-project"
        memory_dir = projects_dir / slug / "memory"
        memory_dir.mkdir(parents=True)
        (memory_dir / "leaky.md").write_text(
            "---\nname: leaky\ndescription: has a secret\nmetadata:\n  type: feedback\n"
            "  node_type: memory\n---\n\n**Why:** leak.\n\n**How to apply:** n/a.\n\n"
            "AKIA" + "0123456789ABCDEF\n",
            encoding="utf-8",
        )
        store = load_store(slug, projects_root=projects_dir)

        with _export_store(store):
            rc, _, err = run_memory_cli(["export", "--all", "--yes"])

        self.assertEqual(rc, 1)
        self.assertIn("Export blocked", err)

    def test_dry_run_prints_would_export_count_and_returns_0(self) -> None:
        store = _store_from_slug(self.projects_root)

        with _export_store(store):
            rc, _, err = run_memory_cli(["export", "--all", "--dry-run"])

        self.assertEqual(rc, 0)
        self.assertIn("Dry-run", err)

    def test_confirmation_declined_returns_1(self) -> None:
        store = _store_from_slug(self.projects_root)

        with (
            _export_store(store),
            patch("builtins.input", return_value="n"),
        ):
            rc, _, err = run_memory_cli(["export", "--all"])

        self.assertEqual(rc, 1)
        self.assertIn("Export cancelled", err)

    def test_confirmation_eof_returns_1(self) -> None:
        store = _store_from_slug(self.projects_root)

        def _raise_eof(_prompt: str) -> str:
            raise EOFError

        with (
            _export_store(store),
            patch("builtins.input", side_effect=_raise_eof),
        ):
            rc, _, err = run_memory_cli(["export", "--all"])

        self.assertEqual(rc, 1)
        self.assertIn("EOF", err)

    def test_yes_flag_skips_confirmation_and_prints_to_stdout(self) -> None:
        store = _store_from_slug(self.projects_root)

        with _export_store(store):
            rc, out, _ = run_memory_cli(["export", "--all", "--yes", "--format", "json"])

        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertEqual(payload["bundle_version"], 1)

    def test_output_file_writes_bundle_and_reports_path(self) -> None:
        store = _store_from_slug(self.projects_root)
        out_path = self.tmp / "out" / "bundle.yaml"

        with _export_store(store):
            rc, _, err = run_memory_cli(["export", "--all", "--yes", "--output", str(out_path)])

        self.assertEqual(rc, 0)
        self.assertTrue(out_path.exists())
        self.assertIn("Bundle written to", err)

    def test_output_write_error_returns_1(self) -> None:
        store = _store_from_slug(self.projects_root)
        out_path = self.tmp / "out" / "bundle.yaml"

        with (
            _export_store(store),
            patch(
                "memory.commands.export_cmd.atomic_write_text",
                side_effect=OSError("disk full"),
            ),
        ):
            rc, _, err = run_memory_cli(["export", "--all", "--yes", "--output", str(out_path)])

        self.assertEqual(rc, 1)
        self.assertIn("Error writing", err)

    @_requires_symlinks
    def test_output_symlink_destination_refused(self) -> None:
        """A symlink at --output is refused and the link target is not modified."""
        store = _store_from_slug(self.projects_root)
        victim = self.tmp / "victim.txt"
        victim.write_text("original\n", encoding="utf-8")
        out_path = self.tmp / "bundle.yaml"
        out_path.symlink_to(victim)

        with _export_store(store):
            rc, _, err = run_memory_cli(["export", "--all", "--yes", "--output", str(out_path)])

        self.assertEqual(rc, 1)
        self.assertEqual(victim.read_text(encoding="utf-8"), "original\n")
        self.assertTrue(out_path.is_symlink())
        self.assertIn("refusing to write through symlink", err)

    def test_allow_warn_does_not_bypass_block_severity(self) -> None:
        """--allow-warn only affects warn severity; block-severity still refuses."""
        projects_dir = self.tmp / "projects2"
        slug = "-Users-alice-code-dirty-project2"
        memory_dir = projects_dir / slug / "memory"
        memory_dir.mkdir(parents=True)
        (memory_dir / "leaky.md").write_text(
            "---\nname: leaky\ndescription: has a secret\nmetadata:\n  type: feedback\n"
            "  node_type: memory\n---\n\n**Why:** leak.\n\n**How to apply:** n/a.\n\n"
            "AKIA" + "0123456789ABCDEF\n",
            encoding="utf-8",
        )
        store = load_store(slug, projects_root=projects_dir)

        with _export_store(store):
            rc, _, _ = run_memory_cli(["export", "--all", "--yes", "--allow-warn"])

        self.assertEqual(rc, 1)


# ---------------------------------------------------------------------------
# Round-trip: export then import
# ---------------------------------------------------------------------------


class TestExportImportRoundTrip(MemoryTestCase):
    """Composes export and import: exported bundle imports cleanly."""

    def test_export_then_import_round_trip(self) -> None:
        projects_root = make_projects_root(self.tmp)
        export_store = _store_from_slug(projects_root)
        out_path = self.tmp / "roundtrip.yaml"

        with _export_store(export_store):
            export_rc, _, _ = run_memory_cli(
                ["export", "--all", "--yes", "--output", str(out_path)]
            )
        self.assertEqual(export_rc, 0)
        self.assertTrue(out_path.exists())

        # Import into a second, separate empty store.
        import_projects_dir = self.tmp / "import_projects"
        import_slug = "-Users-alice-code-import-target"
        import_memory_dir = import_projects_dir / import_slug / "memory"
        import_memory_dir.mkdir(parents=True)
        import_store = load_store(import_slug, projects_root=import_projects_dir)

        with (
            patch("memory.commands._common.discover_stores", return_value=(import_store,)),
            patch("memory.commands._common.resolve_current_store", return_value=import_store),
        ):
            import_rc, out, _ = run_memory_cli(["import", str(out_path), "--format", "json"])

        self.assertEqual(import_rc, 0)
        rows = json.loads(out)
        self.assertEqual(len(rows), len(export_store.memories))
        self.assertTrue(all(row["action"] == "imported" for row in rows))


class TestExportStoreSelection(MemoryTestCase):
    """export must not fall back to another project's store."""

    def setUp(self) -> None:
        super().setUp()
        self.projects_root = make_projects_root(self.tmp)

    def test_no_cwd_match_without_store_refuses(self) -> None:
        store = _store_from_slug(self.projects_root)

        with patch("memory.commands._common.discover_stores", return_value=(store,)):
            rc, out, err = run_memory_cli(["export", "--all", "--yes"])

        self.assertEqual(rc, 1)
        self.assertIn("--store=SLUG", err)
        self.assertEqual(out, "")

    def test_explicit_store_flag_exports_that_store(self) -> None:
        store = _store_from_slug(self.projects_root)

        with patch("memory.commands._common.load_store", return_value=store) as mock_load:
            rc, out, _ = run_memory_cli(
                ["export", f"--store={SLUG_MAIN}", "--all", "--yes", "--format", "json"]
            )

        self.assertEqual(rc, 0)
        mock_load.assert_called_once_with(SLUG_MAIN)
        self.assertEqual(len(json.loads(out)["memories"]), len(store.memories))


class TestExportBlocksNestedSecret(MemoryTestCase):
    def test_nested_frontmatter_secret_blocks_export(self) -> None:
        slug = "-Users-alice-code-nested-project"
        projects_dir = self.tmp / "projects"
        memory_dir = projects_dir / slug / "memory"
        memory_dir.mkdir(parents=True)
        (memory_dir / "n.md").write_text(
            "---\nname: n\ndescription: d\nmetadata:\n  type: feedback\n  node_type: memory\n"
            "  deep:\n    - " + "gh" + "p_" + "A" * 36 + "\n---\n\nclean body\n",
            encoding="utf-8",
        )
        store = load_store(slug, projects_root=projects_dir)

        with _export_store(store):
            rc, out, err = run_memory_cli(["export", "--all", "--yes"])

        self.assertEqual(rc, 1)
        self.assertIn("Export blocked", err)
        self.assertEqual(out, "")


if __name__ == "__main__":
    unittest.main()
