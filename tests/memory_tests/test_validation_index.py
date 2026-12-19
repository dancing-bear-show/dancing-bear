"""Covers the index and contradiction checks in memory.checks_index."""

from __future__ import annotations

import unittest

from memory.models import IndexEntry
from memory.validation import run_checks
from tests.memory_tests.fixtures import MemoryTestCase
from tests.memory_tests.validation_helpers import _make_memory, _make_store

# ---------------------------------------------------------------------------
# Specific check behaviors
# ---------------------------------------------------------------------------


class TestIndexOrphan(MemoryTestCase):
    def test_orphan_detected(self) -> None:
        m = _make_memory(
            self.tmp,
            "orphan_mem",
            "---\nmetadata:\n  type: feedback\n  node_type: memory\n---\n\n**Why:** Test.\n\n**How to apply:** Test.\n",
        )
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(store, checks=("index-orphan",))
        orphan_results = [r for r in results if r.check_id == "index-orphan"]
        self.assertEqual(len(orphan_results), 1)
        self.assertEqual(orphan_results[0].severity, "warn")
        self.assertTrue(orphan_results[0].fixable)

    def test_indexed_memory_no_orphan(self) -> None:
        m = _make_memory(
            self.tmp,
            "indexed_mem",
            "---\nmetadata:\n  type: feedback\n  node_type: memory\n---\n\n**Why:** Test.\n\n**How to apply:** Test.\n",
        )
        entry = IndexEntry(
            target="indexed_mem.md",
            title="Indexed Mem",
            hook="hook",
            section="Feedback",
            line_no=2,
        )
        store = _make_store(self.tmp, memories=(m,), index_entries=(entry,))
        results = run_checks(store, checks=("index-orphan",))
        orphan_results = [r for r in results if r.check_id == "index-orphan"]
        self.assertEqual(orphan_results, [])


class TestIndexDangling(MemoryTestCase):
    def test_dangling_detected(self) -> None:
        entry = IndexEntry(
            target="nonexistent.md",
            title="Ghost",
            hook="hook",
            section="Feedback",
            line_no=2,
        )
        store = _make_store(self.tmp, index_entries=(entry,))
        results = run_checks(store, checks=("index-dangling",))
        dangling = [r for r in results if r.check_id == "index-dangling"]
        self.assertEqual(len(dangling), 1)
        self.assertEqual(dangling[0].target, "nonexistent.md")
        self.assertEqual(dangling[0].severity, "warn")
        self.assertTrue(dangling[0].fixable)


class TestIndexDuplicateEntry(MemoryTestCase):
    def test_duplicate_entry_detected(self) -> None:
        entry1 = IndexEntry(target="dup.md", title="Dup", hook="h", section="Feedback", line_no=2)
        entry2 = IndexEntry(target="dup.md", title="Dup2", hook="h2", section="Feedback", line_no=4)
        store = _make_store(self.tmp, index_entries=(entry1, entry2))
        results = run_checks(store, checks=("index-duplicate-entry",))
        dup_entries = [r for r in results if r.check_id == "index-duplicate-entry"]
        self.assertEqual(len(dup_entries), 1)
        self.assertEqual(dup_entries[0].target, "dup.md")


class TestIndexDuplicateSection(MemoryTestCase):
    def test_duplicate_section_detected(self) -> None:
        """A '## Reference' header appearing twice in the real file must fire."""
        index_path = self.tmp / "MEMORY.md"
        index_path.write_text(
            "## Reference\n- [a.md](a.md) — first\n## Reference\n- [b.md](b.md) — second\n",
            encoding="utf-8",
        )
        entry1 = IndexEntry(target="a.md", title="A", hook="h", section="Reference", line_no=2)
        entry2 = IndexEntry(target="b.md", title="B", hook="h", section="Reference", line_no=4)
        store = _make_store(
            self.tmp,
            index_entries=(entry1, entry2),
            index_path=str(index_path),
        )
        results = run_checks(store, checks=("index-duplicate-section",))
        dup_sec = [r for r in results if r.check_id == "index-duplicate-section"]
        self.assertEqual(len(dup_sec), 1)

    def test_multiple_entries_under_one_header_is_not_a_false_positive(self) -> None:
        """Many entries sharing one section NAME under a single header must NOT fire."""
        index_path = self.tmp / "MEMORY.md"
        index_path.write_text(
            "## Reference\n"
            "- [a.md](a.md) — first\n"
            "- [b.md](b.md) — second\n"
            "- [c.md](c.md) — third\n",
            encoding="utf-8",
        )
        entries = tuple(
            IndexEntry(
                target=f"{letter}.md",
                title=letter.upper(),
                hook="h",
                section="Reference",
                line_no=i + 2,
            )
            for i, letter in enumerate(("a", "b", "c"))
        )
        store = _make_store(
            self.tmp,
            index_entries=entries,
            index_path=str(index_path),
        )
        results = run_checks(store, checks=("index-duplicate-section",))
        dup_sec = [r for r in results if r.check_id == "index-duplicate-section"]
        self.assertEqual(dup_sec, [])


# ---------------------------------------------------------------------------
# _check_index_duplicate_section: index_path exists but nonexistent file
# ---------------------------------------------------------------------------


class TestIndexDuplicateSectionPathMissing(MemoryTestCase):
    def test_no_finding_when_index_path_file_does_not_exist(self) -> None:
        """When store.index_path is set but the file doesn't exist, return empty."""
        store = _make_store(
            self.tmp,
            index_path=str(self.tmp / "MISSING_MEMORY.md"),
        )
        results = run_checks(store, checks=("index-duplicate-section",))
        dup = [r for r in results if r.check_id == "index-duplicate-section"]
        self.assertEqual(dup, [])


# ---------------------------------------------------------------------------
# _check_index_hook_drift
# ---------------------------------------------------------------------------


class TestIndexHookDrift(MemoryTestCase):
    def test_hook_drift_detected_when_no_shared_tokens(self) -> None:
        m = _make_memory(
            self.tmp,
            "drift_mem",
            "---\ntype: feedback\nname: drift_mem\ndescription: worktree isolation strategy for branches\n---\n\nBody.\n",
        )
        entry = IndexEntry(
            target="drift_mem.md",
            title="Drift Mem",
            hook="unrelated xyz completely different",
            section="Feedback",
            line_no=2,
        )
        store = _make_store(self.tmp, memories=(m,), index_entries=(entry,))
        results = run_checks(store, checks=("index-hook-drift",))
        drift = [r for r in results if r.check_id == "index-hook-drift"]
        self.assertEqual(len(drift), 1)
        self.assertEqual(drift[0].severity, "info")
        self.assertFalse(drift[0].fixable)
        self.assertIsNotNone(drift[0].detail)
        self.assertIn("hook=", drift[0].detail or "")
        self.assertIn("description=", drift[0].detail or "")

    def test_hook_drift_no_finding_when_tokens_overlap(self) -> None:
        m = _make_memory(
            self.tmp,
            "aligned_mem",
            "---\ntype: feedback\nname: aligned_mem\ndescription: memory isolation strategy\n---\n\nBody.\n",
        )
        entry = IndexEntry(
            target="aligned_mem.md",
            title="Aligned Mem",
            hook="memory isolation policy",
            section="Feedback",
            line_no=2,
        )
        store = _make_store(self.tmp, memories=(m,), index_entries=(entry,))
        results = run_checks(store, checks=("index-hook-drift",))
        drift = [r for r in results if r.check_id == "index-hook-drift"]
        self.assertEqual(drift, [])

    def test_hook_drift_skipped_when_no_index_entry(self) -> None:
        """Memory with no corresponding index entry must produce no hook-drift finding."""
        m = _make_memory(
            self.tmp,
            "unindexed_drift",
            "---\ntype: feedback\nname: unindexed_drift\ndescription: some description\n---\n\nBody.\n",
        )
        store = _make_store(self.tmp, memories=(m,), index_entries=())
        results = run_checks(store, checks=("index-hook-drift",))
        drift = [r for r in results if r.check_id == "index-hook-drift"]
        self.assertEqual(drift, [])

    def test_hook_drift_skipped_when_no_description(self) -> None:
        """Memory without a frontmatter description must produce no hook-drift finding."""
        m = _make_memory(
            self.tmp,
            "nodesc_mem",
            "---\ntype: feedback\n---\n\nBody.\n",
        )
        entry = IndexEntry(
            target="nodesc_mem.md",
            title="No Desc",
            hook="completely unrelated hook words",
            section="Feedback",
            line_no=2,
        )
        store = _make_store(self.tmp, memories=(m,), index_entries=(entry,))
        results = run_checks(store, checks=("index-hook-drift",))
        drift = [r for r in results if r.check_id == "index-hook-drift"]
        self.assertEqual(drift, [])

    def test_hook_drift_skipped_when_hook_tokenizes_to_empty(self) -> None:
        """When the index entry hook has no alphanumeric tokens, skip the comparison."""
        m = _make_memory(
            self.tmp,
            "empty_hook_mem",
            "---\ntype: feedback\nname: empty_hook_mem\ndescription: memory isolation strategy\n---\n\nBody.\n",
        )
        entry = IndexEntry(
            target="empty_hook_mem.md",
            title="Empty Hook",
            hook="--- --- ---",
            section="Feedback",
            line_no=2,
        )
        store = _make_store(self.tmp, memories=(m,), index_entries=(entry,))
        results = run_checks(store, checks=("index-hook-drift",))
        drift = [r for r in results if r.check_id == "index-hook-drift"]
        self.assertEqual(drift, [])


# ---------------------------------------------------------------------------
# _tokenize
# ---------------------------------------------------------------------------


class TestTokenize(unittest.TestCase):
    def test_tokenize_lowercases_and_splits(self) -> None:
        from memory.checks_index import _tokenize

        result = _tokenize("Hello World 123")
        self.assertEqual(result, {"hello", "world", "123"})

    def test_tokenize_empty_string(self) -> None:
        from memory.checks_index import _tokenize

        result = _tokenize("")
        self.assertEqual(result, set())

    def test_tokenize_punctuation_only(self) -> None:
        from memory.checks_index import _tokenize

        result = _tokenize("!!! --- ???")
        self.assertEqual(result, set())


# ---------------------------------------------------------------------------
# _check_contradiction_topic_overlap
# ---------------------------------------------------------------------------


class TestContradictionTopicOverlap(MemoryTestCase):
    def test_overlap_detected_when_anchor_in_claude_md(self) -> None:
        """An anchor mentioned in both the memory body and a CLAUDE.md-style file fires."""
        claude_file = self.tmp / "CLAUDE.md"
        claude_file.write_text(
            "# Project rules\n\nUse `worktree` isolation for all agents.\n",
            encoding="utf-8",
        )
        m = _make_memory(
            self.tmp,
            "overlap_mem",
            "---\ntype: feedback\n---\n\nAlways use `worktree` isolation.\n",
        )
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(
            store,
            checks=("contradiction-topic-overlap",),
            claude_md=(str(claude_file),),
        )
        overlaps = [r for r in results if r.check_id == "contradiction-topic-overlap"]
        self.assertEqual(len(overlaps), 1)
        self.assertEqual(overlaps[0].severity, "info")
        self.assertFalse(overlaps[0].fixable)
        self.assertIn("worktree", overlaps[0].message)
        self.assertIsNotNone(overlaps[0].detail)
        self.assertIn("memory:", overlaps[0].detail or "")
        self.assertIn("claude_md:", overlaps[0].detail or "")

    def test_no_overlap_when_anchors_differ(self) -> None:
        claude_file = self.tmp / "CLAUDE.md"
        claude_file.write_text(
            "# Rules\n\nUse `main` as the base branch.\n",
            encoding="utf-8",
        )
        m = _make_memory(
            self.tmp,
            "no_overlap_mem",
            "---\ntype: feedback\n---\n\nAlways use `worktree` isolation.\n",
        )
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(
            store,
            checks=("contradiction-topic-overlap",),
            claude_md=(str(claude_file),),
        )
        overlaps = [r for r in results if r.check_id == "contradiction-topic-overlap"]
        self.assertEqual(overlaps, [])

    def test_no_overlap_when_no_claude_md_paths(self) -> None:
        """When no CLAUDE.md paths are found/given, the check returns empty."""
        m = _make_memory(
            self.tmp,
            "no_claude_mem",
            "---\ntype: feedback\n---\n\nUse `worktree` isolation.\n",
        )
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(
            store,
            checks=("contradiction-topic-overlap",),
            claude_md=(str(self.tmp / "DOES_NOT_EXIST.md"),),
        )
        overlaps = [r for r in results if r.check_id == "contradiction-topic-overlap"]
        self.assertEqual(overlaps, [])


class TestContradictionExcerptWindow(MemoryTestCase):
    def test_memory_excerpt_is_windowed_around_anchor(self) -> None:
        from memory.check_types import _CheckContext
        from memory.checks_index import _check_contradiction_topic_overlap
        from memory.parser import extract_anchors

        probe = "Never use `rm -rf` in scripts."
        anchors = extract_anchors(probe)
        self.assertTrue(anchors)
        anchor = anchors[0]
        body = "x" * 2000 + " " + probe
        m = _make_memory(
            self.tmp,
            "feedback_long",
            f"---\nname: feedback_long\ndescription: d\ntype: feedback\n---\n\n{body}\n",
        )
        claude = self.tmp / "CLAUDE.md"
        claude.write_text(f"rules: {probe}\n", encoding="utf-8")
        ctx = _CheckContext(repo=None, claude_md_paths=(claude,), fix=False)
        results = _check_contradiction_topic_overlap(_make_store(self.tmp, memories=(m,)), ctx)
        self.assertEqual(len(results), 1)
        detail = results[0].detail
        if detail is None:
            self.fail("contradiction-topic-overlap must carry a detail excerpt")
        memory_line = detail.splitlines()[0]
        self.assertIn(anchor, memory_line)
        self.assertLess(len(memory_line), 40 + len(anchor) + 40 + 30)
