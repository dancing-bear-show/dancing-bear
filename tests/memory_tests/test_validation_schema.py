"""Covers the schema checks in memory.checks_schema."""

from __future__ import annotations

from datetime import UTC, datetime

from memory.validation import run_checks
from tests.memory_tests.fixtures import MemoryTestCase
from tests.memory_tests.validation_helpers import _make_memory, _make_store


class TestSchemaChecks(MemoryTestCase):
    def test_schema_missing_type_detected(self) -> None:
        from memory.models import Memory, MemoryFrontmatter, SchemaShape

        fm = MemoryFrontmatter(
            name="typeless",
            description="no type field",
            type=None,
            node_type=None,
            origin_session_id=None,
            modified=None,
            shape=SchemaShape.FLAT,
        )
        mem = Memory(
            slug="typeless",
            path=str(self.tmp / "typeless.md"),
            project_slug="test-slug",
            frontmatter=fm,
            body="Content.",
            why=None,
            how_to_apply=None,
            wikilinks=(),
            mtime=datetime.now(UTC),
            size_bytes=8,
            indexed=False,
            index_hook=None,
            index_section=None,
        )
        store = _make_store(self.tmp, memories=(mem,))
        results = run_checks(store, checks=("schema-missing-type",))
        missing = [r for r in results if r.check_id == "schema-missing-type"]
        self.assertEqual(len(missing), 1)
        self.assertEqual(missing[0].target, "typeless")
        self.assertEqual(missing[0].severity, "warn")

    def test_schema_flat_dialect_detected(self) -> None:
        m = _make_memory(
            self.tmp,
            "flat_mem",
            "---\ntype: feedback\nname: flat_mem\n---\n\nBody.\n",
        )
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(store, checks=("schema-flat-dialect",))
        flat_results = [r for r in results if r.check_id == "schema-flat-dialect"]
        self.assertEqual(len(flat_results), 1)
        self.assertEqual(flat_results[0].severity, "info")
        self.assertFalse(flat_results[0].fixable)

    def test_schema_unknown_key_detected(self) -> None:
        m = _make_memory(
            self.tmp,
            "unknown_key_mem",
            "---\ntype: feedback\nname: nm\nfuture_field: future_val\n---\n\nBody.\n",
        )
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(store, checks=("schema-unknown-key",))
        unknown = [r for r in results if r.check_id == "schema-unknown-key"]
        self.assertEqual(len(unknown), 1)
        self.assertEqual(unknown[0].severity, "info")

    def test_schema_name_slug_mismatch_detected(self) -> None:
        m = _make_memory(
            self.tmp,
            "my_slug",
            "---\ntype: feedback\nname: Totally Different Name\n---\n\nBody.\n",
        )
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(store, checks=("schema-name-slug-mismatch",))
        mismatch = [r for r in results if r.check_id == "schema-name-slug-mismatch"]
        self.assertEqual(len(mismatch), 1)
        self.assertEqual(mismatch[0].severity, "info")


# ---------------------------------------------------------------------------
# _check_schema_no_frontmatter
# ---------------------------------------------------------------------------


class TestSchemaNoFrontmatter(MemoryTestCase):
    def test_no_frontmatter_detected_for_plain_md_file(self) -> None:
        """A .md file with no --- block in non_memory_files fires schema-no-frontmatter."""
        raw_path = self.tmp / "plain.md"
        raw_path.write_text("# Just markdown\n\nNo frontmatter.\n", encoding="utf-8")
        store = _make_store(self.tmp, non_memory_files=(str(raw_path),))
        results = run_checks(store, checks=("schema-no-frontmatter",))
        findings = [r for r in results if r.check_id == "schema-no-frontmatter"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].severity, "warn")
        self.assertTrue(findings[0].fixable)
        self.assertIn("plain.md", findings[0].message)

    def test_no_frontmatter_skipped_for_missing_file(self) -> None:
        """A non_memory_files path that doesn't exist on disk must produce no finding."""
        store = _make_store(self.tmp, non_memory_files=(str(self.tmp / "missing.md"),))
        results = run_checks(store, checks=("schema-no-frontmatter",))
        findings = [r for r in results if r.check_id == "schema-no-frontmatter"]
        self.assertEqual(findings, [])

    def test_no_frontmatter_skipped_for_file_with_frontmatter(self) -> None:
        """A non_memory_files path that DOES have frontmatter must produce no finding."""
        fm_path = self.tmp / "has_fm.md"
        fm_path.write_text("---\nname: something\n---\n\nBody.\n", encoding="utf-8")
        store = _make_store(self.tmp, non_memory_files=(str(fm_path),))
        results = run_checks(store, checks=("schema-no-frontmatter",))
        findings = [r for r in results if r.check_id == "schema-no-frontmatter"]
        self.assertEqual(findings, [])


# ---------------------------------------------------------------------------
# _check_schema_ambiguous
# ---------------------------------------------------------------------------


class TestSchemaAmbiguous(MemoryTestCase):
    def test_ambiguous_detected_when_all_signals_absent(self) -> None:
        """Memory that passes is_memory but has no node_type, no Why/How, no name/description fires."""
        from memory.models import Memory, MemoryFrontmatter, SchemaShape

        fm = MemoryFrontmatter(
            name=None,
            description=None,
            type=None,
            node_type=None,
            origin_session_id=None,
            modified=None,
            shape=SchemaShape.FLAT,
        )
        mem = Memory(
            slug="ambiguous_mem",
            path=str(self.tmp / "ambiguous_mem.md"),
            project_slug="test-slug",
            frontmatter=fm,
            body="Some content without markers.",
            why=None,
            how_to_apply=None,
            wikilinks=(),
            mtime=datetime.now(UTC),
            size_bytes=30,
            indexed=False,
            index_hook=None,
            index_section=None,
        )
        store = _make_store(self.tmp, memories=(mem,))
        results = run_checks(store, checks=("schema-ambiguous",))
        ambiguous = [r for r in results if r.check_id == "schema-ambiguous"]
        self.assertEqual(len(ambiguous), 1)
        self.assertEqual(ambiguous[0].severity, "warn")
        self.assertFalse(ambiguous[0].fixable)

    def test_ambiguous_not_detected_when_node_type_present(self) -> None:
        """Memory with node_type='memory' must NOT fire schema-ambiguous."""
        m = _make_memory(
            self.tmp,
            "clear_mem",
            "---\nmetadata:\n  type: feedback\n  node_type: memory\n---\n\n**Why:** Exists.\n\n**How to apply:** Use it.\n",
        )
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(store, checks=("schema-ambiguous",))
        ambiguous = [r for r in results if r.check_id == "schema-ambiguous"]
        self.assertEqual(ambiguous, [])

    def test_ambiguous_not_detected_when_one_signal_present(self) -> None:
        """Any single signal (why/how/name/description) prevents schema-ambiguous."""
        from memory.models import Memory, MemoryFrontmatter, SchemaShape

        cases = [
            ("Has why text.", None, None, None),
            (None, "Has how text.", None, None),
            (None, None, "has_name", None),
            (None, None, None, "has description"),
        ]
        for why, how_to_apply, name, description in cases:
            with self.subTest(
                why=why, how_to_apply=how_to_apply, name=name, description=description
            ):
                fm = MemoryFrontmatter(
                    name=name,
                    description=description,
                    type=None,
                    node_type=None,
                    origin_session_id=None,
                    modified=None,
                    shape=SchemaShape.FLAT,
                )
                mem = Memory(
                    slug="partial_signal",
                    path=str(self.tmp / "partial_signal.md"),
                    project_slug="test-slug",
                    frontmatter=fm,
                    body="Content.",
                    why=why,
                    how_to_apply=how_to_apply,
                    wikilinks=(),
                    mtime=datetime.now(UTC),
                    size_bytes=8,
                    indexed=False,
                    index_hook=None,
                    index_section=None,
                )
                store = _make_store(self.tmp, memories=(mem,))
                results = run_checks(store, checks=("schema-ambiguous",))
                ambiguous = [r for r in results if r.check_id == "schema-ambiguous"]
                self.assertEqual(ambiguous, [])


# ---------------------------------------------------------------------------
# schema-name-slug-mismatch: no-name skip
# ---------------------------------------------------------------------------


class TestSchemaNameSlugMismatchNoName(MemoryTestCase):
    def test_no_finding_when_name_is_none(self) -> None:
        """Memory without a frontmatter name must produce no schema-name-slug-mismatch."""
        m = _make_memory(
            self.tmp,
            "unnamed_mem",
            "---\ntype: feedback\n---\n\nBody.\n",
        )
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(store, checks=("schema-name-slug-mismatch",))
        mismatch = [r for r in results if r.check_id == "schema-name-slug-mismatch"]
        self.assertEqual(mismatch, [])

    def test_no_finding_when_slugified_name_matches_slug(self) -> None:
        """Memory whose name slugifies to the same slug must produce no finding."""
        m = _make_memory(
            self.tmp,
            "my_slug",
            "---\ntype: feedback\nname: my_slug\n---\n\nBody.\n",
        )
        store = _make_store(self.tmp, memories=(m,))
        results = run_checks(store, checks=("schema-name-slug-mismatch",))
        mismatch = [r for r in results if r.check_id == "schema-name-slug-mismatch"]
        self.assertEqual(mismatch, [])


class TestSchemaUnparseable(MemoryTestCase):
    def _store_with_bad_files(self):
        listfm = self.tmp / "listfm.md"
        listfm.write_text("---\n- a\n- b\n---\nbody\n", encoding="utf-8")
        binary = self.tmp / "binary.md"
        binary.write_bytes(b"---\nname: \xff\xfe\n---\n")
        return _make_store(self.tmp, non_memory_files=(str(listfm), str(binary)))

    def test_run_checks_does_not_raise_and_reports_both(self) -> None:
        store = self._store_with_bad_files()
        results = run_checks(store, checks=("schema-no-frontmatter", "schema-unparseable"))
        self.assertEqual(
            sorted(r.target for r in results if r.check_id == "schema-unparseable"),
            ["binary.md", "listfm.md"],
        )
        self.assertTrue(all(r.severity == "warn" and not r.fixable for r in results))
        self.assertFalse([r for r in results if r.check_id == "schema-no-frontmatter"])
        self.assertFalse([r for r in results if r.severity == "error"])

    def test_default_checks_include_schema_unparseable(self) -> None:
        from memory.validation import DEFAULT_CHECKS

        self.assertIn("schema-unparseable", DEFAULT_CHECKS)
