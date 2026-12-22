"""Coverage for memory.commands.import_cmd and memory.commands.export_cmd (import store targeting and provenance scan):
error paths (missing selector, no stores, blocking redactions, bad bundle path),
--on-conflict skip/rename/overwrite dispositions, native-file overwrite guard,
--dry-run, and export's confirmation/--yes/--output paths.

Patches discover_stores where it is USED in each command module, not
where it is defined, per project convention.
"""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from memory.bundle import IMPORT_MARKER_KEY
from memory.models import MemoryBundle
from tests.memory_tests.cli_import_export_helpers import _store_with_index, _write_bundle_file
from tests.memory_tests.fixtures import MemoryTestCase, run_memory_cli, sample_bundle

# ---------------------------------------------------------------------------
# import_cmd — store targeting and field scanning
# ---------------------------------------------------------------------------

_LINUX_CWD = "/home/alice/src/proj"


_LINUX_SLUG = "-home-alice-src-proj"


_OTHER_SLUG = "-home-alice-src-other"


class TestImportStoreTargeting(MemoryTestCase):
    """import must write only to a matched or explicitly named store."""

    def setUp(self) -> None:
        super().setUp()
        self.projects = self.home / ".claude" / "projects"
        self.projects.mkdir(parents=True)
        self.proj_mem = self._make_store(_LINUX_SLUG, mtime=1_000_000)
        # The unrelated store is NEWER, so elect_canonical would pick it.
        self.other_mem = self._make_store(_OTHER_SLUG, mtime=2_000_000)
        self.bundle_path = _write_bundle_file(self.tmp, sample_bundle())

    def _make_store(self, slug: str, *, mtime: int) -> Path:
        memory_dir = self.projects / slug / "memory"
        memory_dir.mkdir(parents=True)
        seed = memory_dir / "seed.md"
        seed.write_text("---\nname: seed\ndescription: d\n---\n\nbody\n", encoding="utf-8")
        os.utime(seed, (mtime, mtime))
        return memory_dir

    def _files(self, memory_dir: Path) -> set[str]:
        return {p.name for p in memory_dir.glob("*.md")}

    def test_linux_cwd_resolves_to_encoded_store(self) -> None:
        with patch("memory.discovery.os.getcwd", return_value=_LINUX_CWD + "/pkg"):
            rc, _, _ = run_memory_cli(["import", str(self.bundle_path)])

        self.assertEqual(rc, 0)
        self.assertIn("imported_test_memory.md", self._files(self.proj_mem))
        self.assertNotIn("imported_test_memory.md", self._files(self.other_mem))

    def test_unmatched_cwd_exits_1_and_writes_nothing(self) -> None:
        with patch("memory.discovery.os.getcwd", return_value="/srv/unrelated"):
            rc, _, err = run_memory_cli(["import", str(self.bundle_path), "--reindex"])

        self.assertEqual(rc, 1)
        self.assertIn("--store", err)
        self.assertEqual(self._files(self.proj_mem), {"seed.md"})
        self.assertEqual(self._files(self.other_mem), {"seed.md"})

    def test_store_flag_writes_into_named_store(self) -> None:
        with patch("memory.discovery.os.getcwd", return_value="/srv/unrelated"):
            rc, _, _ = run_memory_cli(["import", str(self.bundle_path), f"--store={_OTHER_SLUG}"])

        self.assertEqual(rc, 0)
        self.assertIn("imported_test_memory.md", self._files(self.other_mem))
        self.assertNotIn("imported_test_memory.md", self._files(self.proj_mem))

    def test_store_flag_rejects_escaping_slug(self) -> None:
        rc, _, err = run_memory_cli(["import", str(self.bundle_path), "--store", "../../etc"])

        self.assertEqual(rc, 1)
        self.assertIn("--store", err)

    def _bundle_with(self, **changes: Any) -> Path:
        import dataclasses

        bundle = sample_bundle()
        em = bundle.memories[0]
        fm = dataclasses.replace(em.frontmatter, **changes)
        dirty = dataclasses.replace(em, frontmatter=fm)
        return _write_bundle_file(
            self.tmp,
            MemoryBundle(
                bundle_version=bundle.bundle_version,
                created_at=bundle.created_at,
                memories=(dirty,),
                notes=bundle.notes,
            ),
        )

    def test_blocking_secret_in_description_rejected(self) -> None:
        path = self._bundle_with(description="token " + "gh" + "p_" + "A" * 36)

        rc, _, err = run_memory_cli(["import", str(path), f"--store={_LINUX_SLUG}"])

        self.assertEqual(rc, 1)
        self.assertIn("blocking", err)
        self.assertEqual(self._files(self.proj_mem), {"seed.md"})

    def test_blocking_secret_in_name_rejected(self) -> None:
        path = self._bundle_with(name="gh" + "p_" + "A" * 36)

        rc, _, _ = run_memory_cli(["import", str(path), f"--store={_LINUX_SLUG}"])

        self.assertEqual(rc, 1)

    def test_blocking_secret_in_unknown_keys_rejected(self) -> None:
        path = self._bundle_with(unknown_keys={"note": "gh" + "p_" + "A" * 36})

        rc, _, _ = run_memory_cli(["import", str(path), f"--store={_LINUX_SLUG}"])

        self.assertEqual(rc, 1)

    def test_native_memory_mentioning_marker_not_overwritten(self) -> None:
        target = self.proj_mem / "imported_test_memory.md"
        native = (
            f"---\nname: native\ndescription: about {IMPORT_MARKER_KEY}\n---\n\n"
            f"prose mentioning {IMPORT_MARKER_KEY}\n"
        )
        target.write_text(native, encoding="utf-8")

        rc, out, _ = run_memory_cli(
            [
                "import",
                str(self.bundle_path),
                f"--store={_LINUX_SLUG}",
                "--on-conflict",
                "overwrite",
                "--format",
                "json",
            ]
        )

        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)[0]["action"], "error")
        self.assertEqual(target.read_text(encoding="utf-8"), native)


class TestImportScansProvenance(MemoryTestCase):
    """Provenance strings reach the rendered file, so they must be scanned."""

    def _bundle_with_provenance(self, **overrides: Any) -> Path:
        import dataclasses

        bundle = sample_bundle()
        em = bundle.memories[0]
        prov = dataclasses.replace(em.provenance, **overrides)
        em = dataclasses.replace(em, provenance=prov)
        bundle = dataclasses.replace(bundle, memories=(em,))
        return _write_bundle_file(self.tmp, bundle)

    def test_blocking_secret_in_each_provenance_field_refuses_import(self) -> None:
        secret = "gh" + "p_" + "A" * 36
        fields = (
            "origin_project_slug",
            "origin_repo",
            "origin_user",
            "origin_host",
            "exported_by_version",
            "source_sha256",
        )
        for field in fields:
            with self.subTest(field=field):
                path = self._bundle_with_provenance(**{field: secret})
                store = _store_with_index(
                    self.tmp, slug=f"-Users-alice-code-prov-{field.replace('_', '-')}"
                )

                with patch("memory.commands.import_cmd.select_single_store", return_value=store):
                    rc, _, err = run_memory_cli(["import", str(path)])

                self.assertEqual(rc, 1)
                self.assertIn("blocking", err)
                self.assertFalse(list((Path(store.root) / "memory").glob("imported_*")))


if __name__ == "__main__":
    unittest.main()
