"""Covers fix application and write safety in memory.fixers."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import patch

from memory.check_types import CheckResult
from memory.models import IndexEntry, MemoryStore
from memory.validation import run_checks
from tests.memory_tests.fixtures import MemoryTestCase
from tests.memory_tests.validation_helpers import _make_memory, _make_store

# ---------------------------------------------------------------------------
# Fix application paths (fix=True)
# ---------------------------------------------------------------------------


class TestFixApplication(MemoryTestCase):
    def test_fix_index_orphan_adds_entry(self) -> None:
        """fix=True for index-orphan must append the orphaned memory to MEMORY.md."""
        index_file = self.tmp / "MEMORY.md"
        index_file.write_text("## Feedback\n", encoding="utf-8")

        m = _make_memory(
            self.tmp,
            "orphan_fix_test",
            "---\nmetadata:\n  type: feedback\n  node_type: memory\nname: orphan_fix_test\ndescription: orphan fix test\n---\n\n**Why:** Test.\n\n**How to apply:** Test.\n",
        )
        store = MemoryStore(
            project_slug="test-slug",
            root=str(self.tmp),
            memories=(m,),
            non_memory_files=(),
            index_path=str(index_file),
            index_entries=(),
            inferred_repo=None,
            is_worktree_slug=False,
        )

        results = run_checks(store, checks=("index-orphan",), fix=True)
        orphan_results = [r for r in results if r.check_id == "index-orphan"]
        self.assertEqual(len(orphan_results), 1)

        content = index_file.read_text(encoding="utf-8")
        self.assertIn("orphan_fix_test.md", content)

    def test_fix_index_dangling_removes_entry(self) -> None:
        """fix=True for index-dangling must remove the entry for the missing file."""
        index_file = self.tmp / "MEMORY.md"
        index_file.write_text(
            "## Feedback\n- [ghost.md](ghost.md) — ghost entry\n",
            encoding="utf-8",
        )

        entry = IndexEntry(
            target="ghost.md",
            title="ghost.md",
            hook="ghost entry",
            section="Feedback",
            line_no=2,
        )
        store = MemoryStore(
            project_slug="test-slug",
            root=str(self.tmp),
            memories=(),
            non_memory_files=(),
            index_path=str(index_file),
            index_entries=(entry,),
            inferred_repo=None,
            is_worktree_slug=False,
        )

        results = run_checks(store, checks=("index-dangling",), fix=True)
        dangling_results = [r for r in results if r.check_id == "index-dangling"]
        self.assertEqual(len(dangling_results), 1)

        content = index_file.read_text(encoding="utf-8")
        self.assertNotIn("ghost.md", content)

    def test_fix_index_duplicate_section_merges(self) -> None:
        """fix=True for index-duplicate-section must merge duplicate sections."""
        index_file = self.tmp / "MEMORY.md"
        index_file.write_text(
            "## Feedback\n- [a.md](a.md) — first\n## Feedback\n- [b.md](b.md) — second\n",
            encoding="utf-8",
        )
        entry1 = IndexEntry(
            target="a.md", title="a.md", hook="first", section="Feedback", line_no=2
        )
        entry2 = IndexEntry(
            target="b.md", title="b.md", hook="second", section="Feedback", line_no=4
        )

        store = MemoryStore(
            project_slug="test-slug",
            root=str(self.tmp),
            memories=(),
            non_memory_files=(),
            index_path=str(index_file),
            index_entries=(entry1, entry2),
            inferred_repo=None,
            is_worktree_slug=False,
        )

        run_checks(store, checks=("index-duplicate-section",), fix=True)

        content = index_file.read_text(encoding="utf-8")
        self.assertEqual(content.count("## Feedback"), 1)

    def test_check_exception_surfaces_as_error_result(self) -> None:
        """A check that raises an exception must surface as an error-severity CheckResult."""
        store = _make_store(self.tmp)

        def _broken_check(s, ctx):
            raise RuntimeError("something went very wrong")

        with patch.dict("memory.validation.CHECK_REGISTRY", {"staleness": _broken_check}):
            results = run_checks(store, checks=("staleness",))

        error_results = [r for r in results if r.severity == "error"]
        self.assertEqual(len(error_results), 1)
        self.assertIn("staleness", error_results[0].check_id)
        self.assertIn("something went very wrong", error_results[0].message)

    def test_fix_schema_missing_type_inserts_into_existing_frontmatter(self) -> None:
        """fix=True for schema-missing-type must insert a type: line into an
        existing frontmatter block, backing up the original file first."""
        from memory.models import Memory, MemoryFrontmatter, SchemaShape

        mem_path = self.tmp / "feedback_typeless.md"
        mem_path.write_text(
            "---\nname: feedback_typeless\ndescription: no type field\n---\n\nBody.\n",
            encoding="utf-8",
        )
        fm = MemoryFrontmatter(
            name="feedback_typeless",
            description="no type field",
            type=None,
            node_type=None,
            origin_session_id=None,
            modified=None,
            shape=SchemaShape.FLAT,
        )
        mem = Memory(
            slug="feedback_typeless",
            path=str(mem_path),
            project_slug="test-slug",
            frontmatter=fm,
            body="Body.",
            why=None,
            how_to_apply=None,
            wikilinks=(),
            mtime=datetime.now(UTC),
            size_bytes=mem_path.stat().st_size,
            indexed=False,
            index_hook=None,
            index_section=None,
        )
        store = _make_store(self.tmp, memories=(mem,))

        results = run_checks(store, checks=("schema-missing-type",), fix=True)
        missing = [r for r in results if r.check_id == "schema-missing-type"]
        self.assertEqual(len(missing), 1)

        rewritten = mem_path.read_text(encoding="utf-8")
        self.assertIn("type: feedback", rewritten)

        backup_path = mem_path.with_suffix(mem_path.suffix + ".bak")
        self.assertTrue(backup_path.exists())
        self.assertNotIn("type:", backup_path.read_text(encoding="utf-8"))

    def test_fix_schema_missing_type_prepends_frontmatter_when_absent(self) -> None:
        """fix=True for schema-missing-type on a body with no frontmatter block
        at all must prepend a fresh --- type: ... --- block."""
        from memory.models import Memory, MemoryFrontmatter, SchemaShape

        mem_path = self.tmp / "project_typeless.md"
        mem_path.write_text("No frontmatter here, just body text.\n", encoding="utf-8")
        fm = MemoryFrontmatter(
            name="project_typeless",
            description="no type field",
            type=None,
            node_type=None,
            origin_session_id=None,
            modified=None,
            shape=SchemaShape.FLAT,
        )
        mem = Memory(
            slug="project_typeless",
            path=str(mem_path),
            project_slug="test-slug",
            frontmatter=fm,
            body="No frontmatter here, just body text.",
            why=None,
            how_to_apply=None,
            wikilinks=(),
            mtime=datetime.now(UTC),
            size_bytes=mem_path.stat().st_size,
            indexed=False,
            index_hook=None,
            index_section=None,
        )
        store = _make_store(self.tmp, memories=(mem,))

        run_checks(store, checks=("schema-missing-type",), fix=True)

        rewritten = mem_path.read_text(encoding="utf-8")
        self.assertTrue(rewritten.startswith("---\ntype: project\n---\n\n"))
        self.assertIn("No frontmatter here", rewritten)

    def test_fix_schema_no_frontmatter_archives_file(self) -> None:
        """fix=True for schema-no-frontmatter must back up and move the
        offending file into an _archive/ subdirectory."""
        from memory.fixers import _FIXERS

        raw_path = self.tmp / "no_frontmatter.md"
        raw_path.write_text("Just a plain markdown file, no frontmatter.\n", encoding="utf-8")
        store = _make_store(self.tmp, non_memory_files=(str(raw_path),))

        finding = CheckResult(
            check_id="schema-no-frontmatter",
            severity="warn",
            target=str(raw_path),
            message="no frontmatter",
            fixable=True,
        )

        _FIXERS["schema-no-frontmatter"](store, (finding,))

        self.assertFalse(raw_path.exists())
        archived = self.tmp / "_archive" / "no_frontmatter.md"
        self.assertTrue(archived.exists())
        backup_path = raw_path.with_suffix(raw_path.suffix + ".bak")
        self.assertTrue(backup_path.exists())


# ---------------------------------------------------------------------------
# _apply_fix_* no-index_path guard
# ---------------------------------------------------------------------------


class TestFixerNoIndexPath(MemoryTestCase):
    def test_fix_index_orphan_noop_when_no_index_path(self) -> None:
        """_apply_fix_index_orphan must be a no-op when store.index_path is None."""
        from memory.fixers import _FIXERS

        m = _make_memory(
            self.tmp,
            "orphan_noop",
            "---\ntype: feedback\n---\n\nBody.\n",
        )
        store = _make_store(self.tmp, memories=(m,), index_path=None)
        finding = CheckResult(
            check_id="index-orphan",
            severity="warn",
            target="orphan_noop",
            message="orphan",
            fixable=True,
        )
        _FIXERS["index-orphan"](store, (finding,))

    def test_fix_index_dangling_noop_when_no_index_path(self) -> None:
        """_apply_fix_index_dangling must be a no-op when store.index_path is None."""
        from memory.fixers import _FIXERS

        store = _make_store(self.tmp, index_path=None)
        finding = CheckResult(
            check_id="index-dangling",
            severity="warn",
            target="ghost.md",
            message="dangling",
            fixable=True,
        )
        _FIXERS["index-dangling"](store, (finding,))

    def test_fix_index_duplicate_section_noop_when_no_index_path(self) -> None:
        """_apply_fix_index_duplicate_section must be a no-op when store.index_path is None."""
        from memory.fixers import _FIXERS

        store = _make_store(self.tmp, index_path=None)
        finding = CheckResult(
            check_id="index-duplicate-section",
            severity="warn",
            target="MEMORY.md",
            message="dup section",
            fixable=True,
        )
        _FIXERS["index-duplicate-section"](store, (finding,))


# ---------------------------------------------------------------------------
# _apply_fix_schema_missing_type: target-not-in-store and unknown-prefix
# ---------------------------------------------------------------------------


class TestFixSchemaTypeSadPaths(MemoryTestCase):
    def test_fix_schema_missing_type_ignores_wrong_check_id(self) -> None:
        """Findings with check_id other than schema-missing-type must be ignored."""
        from memory.fixers import _FIXERS

        store = _make_store(self.tmp, memories=())
        finding = CheckResult(
            check_id="index-orphan",
            severity="warn",
            target="some_slug",
            message="wrong check",
            fixable=True,
        )
        _FIXERS["schema-missing-type"](store, (finding,))

    def test_fix_schema_missing_type_noop_when_target_not_in_store(self) -> None:
        """Finding whose target slug does not match any store memory must be a no-op."""
        from memory.fixers import _FIXERS

        store = _make_store(self.tmp, memories=())
        finding = CheckResult(
            check_id="schema-missing-type",
            severity="warn",
            target="nonexistent_slug",
            message="no type",
            fixable=True,
        )
        _FIXERS["schema-missing-type"](store, (finding,))

    def test_fix_schema_missing_type_noop_for_unknown_prefix(self) -> None:
        """A memory slug with an unrecognized prefix must produce no file modification."""
        from memory.fixers import _FIXERS
        from memory.models import Memory, MemoryFrontmatter, SchemaShape

        mem_path = self.tmp / "unknown_typeless.md"
        mem_path.write_text(
            "---\nname: unknown_typeless\ndescription: no type\n---\n\nBody.\n",
            encoding="utf-8",
        )
        original = mem_path.read_text(encoding="utf-8")

        fm = MemoryFrontmatter(
            name="unknown_typeless",
            description="no type",
            type=None,
            node_type=None,
            origin_session_id=None,
            modified=None,
            shape=SchemaShape.FLAT,
        )
        mem = Memory(
            slug="unknown_typeless",
            path=str(mem_path),
            project_slug="test-slug",
            frontmatter=fm,
            body="Body.",
            why=None,
            how_to_apply=None,
            wikilinks=(),
            mtime=datetime.now(UTC),
            size_bytes=mem_path.stat().st_size,
            indexed=False,
            index_hook=None,
            index_section=None,
        )
        store = _make_store(self.tmp, memories=(mem,))
        finding = CheckResult(
            check_id="schema-missing-type",
            severity="warn",
            target="unknown_typeless",
            message="no type",
            fixable=True,
        )
        _FIXERS["schema-missing-type"](store, (finding,))

        self.assertEqual(mem_path.read_text(encoding="utf-8"), original)
        self.assertFalse(mem_path.with_suffix(mem_path.suffix + ".bak").exists())


# ---------------------------------------------------------------------------
# _apply_fix_schema_no_frontmatter: wrong check_id and non-file path
# ---------------------------------------------------------------------------


class TestFixSchemaNoFrontmatterSadPaths(MemoryTestCase):
    def test_fix_schema_no_frontmatter_ignores_wrong_check_id(self) -> None:
        """Findings with check_id other than schema-no-frontmatter must be ignored."""
        from memory.fixers import _FIXERS

        raw_path = self.tmp / "some_file.md"
        raw_path.write_text("content\n", encoding="utf-8")
        store = _make_store(self.tmp)
        finding = CheckResult(
            check_id="schema-missing-type",
            severity="warn",
            target=str(raw_path),
            message="not this check",
            fixable=True,
        )
        _FIXERS["schema-no-frontmatter"](store, (finding,))
        self.assertTrue(raw_path.exists())

    def test_fix_schema_no_frontmatter_noop_when_file_missing(self) -> None:
        """When the target path doesn't exist, the fixer must not raise."""
        from memory.fixers import _FIXERS

        store = _make_store(self.tmp)
        finding = CheckResult(
            check_id="schema-no-frontmatter",
            severity="warn",
            target=str(self.tmp / "nonexistent_file.md"),
            message="no frontmatter",
            fixable=True,
        )
        _FIXERS["schema-no-frontmatter"](store, (finding,))


# ---------------------------------------------------------------------------
# _rewrite_frontmatter_type: nested dialect path
# ---------------------------------------------------------------------------


class TestRewriteFrontmatterTypeNested(MemoryTestCase):
    def test_rewrite_inserts_under_metadata_in_nested_dialect(self) -> None:
        """A file with a nested 'metadata:' block must get type inserted under metadata."""
        from memory.fixers import _FIXERS
        from memory.models import Memory, MemoryFrontmatter, SchemaShape

        mem_path = self.tmp / "feedback_nested.md"
        mem_path.write_text(
            "---\nname: feedback_nested\ndescription: nested dialect memory\nmetadata:\n  node_type: memory\n---\n\n**Why:** Test.\n\n**How to apply:** Apply.\n",
            encoding="utf-8",
        )
        fm = MemoryFrontmatter(
            name="feedback_nested",
            description="nested dialect memory",
            type=None,
            node_type="memory",
            origin_session_id=None,
            modified=None,
            shape=SchemaShape.NESTED,
        )
        mem = Memory(
            slug="feedback_nested",
            path=str(mem_path),
            project_slug="test-slug",
            frontmatter=fm,
            body="**Why:** Test.\n\n**How to apply:** Apply.",
            why="Test.",
            how_to_apply="Apply.",
            wikilinks=(),
            mtime=datetime.now(UTC),
            size_bytes=mem_path.stat().st_size,
            indexed=False,
            index_hook=None,
            index_section=None,
        )
        store = _make_store(self.tmp, memories=(mem,))
        finding = CheckResult(
            check_id="schema-missing-type",
            severity="warn",
            target="feedback_nested",
            message="no type",
            fixable=True,
        )
        _FIXERS["schema-missing-type"](store, (finding,))

        rewritten = mem_path.read_text(encoding="utf-8")
        self.assertIn("  type: feedback", rewritten)
        self.assertIn("metadata:", rewritten)

    def test_rewrite_frontmatter_type_no_closing_dashes(self) -> None:
        """A file that starts with --- but has no closing --- falls through to prepend path."""
        from memory.fixers import _rewrite_frontmatter_type
        from memory.models import MemoryType

        broken_path = self.tmp / "broken_fm.md"
        broken_path.write_text(
            "---\nname: broken\nno closing dashes here\n",
            encoding="utf-8",
        )
        self.assertFalse(_rewrite_frontmatter_type(broken_path, MemoryType.PROJECT))

        # Unterminated block: left unchanged, no second block prepended.
        self.assertEqual(
            broken_path.read_text(encoding="utf-8"), "---\nname: broken\nno closing dashes here\n"
        )


# ---------------------------------------------------------------------------
# Review fixes: --fix write safety, excerpt window, stale-pr trust boundary
# ---------------------------------------------------------------------------


class TestFixWriteSafety(MemoryTestCase):
    def test_nested_dialect_uses_existing_child_indent(self) -> None:
        from memory.fixers import _rewrite_frontmatter_type
        from memory.models import MemoryType

        path = self.tmp / "feedback_four.md"
        path.write_text(
            "---\nname: feedback_four\ndescription: d\nmetadata:\n    node_type: memory\n---\nbody\n",
            encoding="utf-8",
        )
        self.assertTrue(_rewrite_frontmatter_type(path, MemoryType.FEEDBACK))
        self.assertIn(
            "\n    type: feedback\n    node_type: memory\n", path.read_text(encoding="utf-8")
        )

    def test_unterminated_frontmatter_unchanged_and_not_fixable(self) -> None:
        from memory.checks_schema import _is_unterminated_file
        from memory.fixers import _rewrite_frontmatter_type
        from memory.models import MemoryType

        path = self.tmp / "project_broken.md"
        content = "---\nname: project_broken\nno close\n"
        path.write_text(content, encoding="utf-8")
        self.assertTrue(_is_unterminated_file(str(path)))
        self.assertFalse(_rewrite_frontmatter_type(path, MemoryType.PROJECT))
        self.assertEqual(path.read_text(encoding="utf-8"), content)
        self.assertFalse(path.with_suffix(".md.bak").exists())

    def test_rewrite_goes_through_atomic_write(self) -> None:
        from memory.fixers import _rewrite_frontmatter_type
        from memory.models import MemoryType

        path = self.tmp / "project_atomic.md"
        path.write_text("---\nname: project_atomic\n---\nbody\n", encoding="utf-8")
        with patch("memory.fixers.atomic_write_text") as writer:
            _rewrite_frontmatter_type(path, MemoryType.PROJECT)
        writer.assert_called_once()

    def test_archival_does_not_overwrite_existing_archive_entry(self) -> None:
        from memory.fixers import _FIXERS

        src = self.tmp / "notes.md"
        src.write_text("second\n", encoding="utf-8")
        archive = self.tmp / "_archive"
        archive.mkdir()
        (archive / "notes.md").write_text("first\n", encoding="utf-8")
        finding = CheckResult("schema-no-frontmatter", "warn", str(src), "m", True)
        _FIXERS["schema-no-frontmatter"](_make_store(self.tmp), (finding,))
        self.assertFalse(src.exists())
        self.assertEqual((archive / "notes.md").read_text(encoding="utf-8"), "first\n")
        self.assertEqual((archive / "notes.1.md").read_text(encoding="utf-8"), "second\n")

    def test_backup_replaces_symlink_instead_of_writing_through(self) -> None:
        from memory.fixers import _write_backup

        victim = self.tmp / "victim.txt"
        victim.write_text("keep", encoding="utf-8")
        path = self.tmp / "m.md"
        path.write_text("data", encoding="utf-8")
        (self.tmp / "m.md.bak").symlink_to(victim)
        _write_backup(path)
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep")
        bak = self.tmp / "m.md.bak"
        self.assertFalse(bak.is_symlink())
        self.assertEqual(bak.read_text(encoding="utf-8"), "data")
