"""render.py (B.3): field-region PNGs and `build --render-dir`."""

from __future__ import annotations

import os
import stat
import unittest
import unittest.mock as mock

import pymupdf

from forms.inspect import list_fields
from forms.names import resolve
from forms.render import render_field_png, render_fields, render_regions
from forms.spec import load_spec
from tests.forms_tests.fixtures_case import FormsCase

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def size_of(path: str) -> tuple[int, int]:
    pix = pymupdf.Pixmap(path)
    return pix.width, pix.height


class TestRenderFieldPng(FormsCase):
    def setUp(self) -> None:
        super().setUp()
        self.fx = self.fixture("flat")
        self.info = next(i for i in list_fields(self.fx.pdf) if i.name == "lastName")
        self.doc = pymupdf.open(str(self.fx.pdf))
        self.addCleanup(self.doc.close)

    def render(self, name: str, **kw) -> str:
        return render_field_png(self.doc, self.info, os.path.join(self.tmpdir, name), **kw)

    def test_file_is_a_nonempty_png_and_the_path_is_returned(self):
        path = self.render("a.png")
        self.assertEqual(path, os.path.join(self.tmpdir, "a.png"))
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(8), PNG_MAGIC)
        self.assertGreater(os.path.getsize(path), 100)

    def test_default_pixel_size_is_rect_plus_margin_at_150_dpi(self):
        width, height = size_of(self.render("a.png"))
        want_w = (self.info.width + 2 * 6.0) * 150 / 72
        want_h = ((self.info.rect[3] - self.info.rect[1]) + 2 * 6.0) * 150 / 72
        self.assertAlmostEqual(width, want_w, delta=2)
        self.assertAlmostEqual(height, want_h, delta=2)

    def test_dpi_scales_the_image(self):
        low = size_of(self.render("lo.png", dpi=72))
        high = size_of(self.render("hi.png", dpi=144))
        self.assertAlmostEqual(high[0], 2 * low[0], delta=2)
        self.assertAlmostEqual(high[1], 2 * low[1], delta=2)

    def test_margin_grows_the_image(self):
        tight = size_of(self.render("t.png", margin=0.0, dpi=72))
        loose = size_of(self.render("l.png", margin=10.0, dpi=72))
        self.assertAlmostEqual(tight[0], self.info.width, delta=2)
        self.assertAlmostEqual(loose[0] - tight[0], 20, delta=2)


class TestRenderFields(FormsCase):
    def test_one_png_per_widget_with_distinct_names(self):
        fx = self.fixture("flat")
        infos = [i for i in list_fields(fx.pdf) if i.name.startswith("3.total_claimed")]
        out_dir = os.path.join(self.tmpdir, "pngs")
        os.makedirs(out_dir)
        with pymupdf.open(str(fx.pdf)) as doc:
            paths = render_fields(doc, infos, out_dir)
        self.assertEqual(len(paths), len(infos))
        self.assertEqual(len(set(paths)), len(infos))
        self.assertEqual(sorted(os.listdir(out_dir)), sorted(os.path.basename(p) for p in paths))
        for path in paths:
            self.assertGreater(os.path.getsize(path), 0)

    def test_nothing_to_render_writes_nothing(self):
        out_dir = os.path.join(self.tmpdir, "pngs")
        os.makedirs(out_dir)
        fx = self.fixture("flat")
        with pymupdf.open(str(fx.pdf)) as doc:
            self.assertEqual(render_fields(doc, [], out_dir), [])
        self.assertEqual(os.listdir(out_dir), [])


class TestRenderRegions(FormsCase):
    def render(self, names: list[str]) -> list[str]:
        fx = self.fixture("flat")
        info = next(i for i in list_fields(fx.pdf) if i.name == "lastName")
        out_dir = os.path.join(self.tmpdir, "pngs")
        regions = [(n, info.page - 1, info.rect) for n in names]
        with pymupdf.open(str(fx.pdf)) as doc:
            return render_regions(doc, regions, out_dir)

    def test_distinct_names_keep_their_own_png(self):
        paths = self.render(["alpha", "beta"])
        self.assertEqual([os.path.basename(p) for p in paths], ["alpha.png", "beta.png"])

    def test_names_sanitizing_to_one_stem_get_distinct_files(self):
        paths = self.render(["name", "_name", "name!"])
        self.assertEqual(
            [os.path.basename(p) for p in paths], ["name.png", "name-2.png", "name-3.png"]
        )
        on_disk = sorted(os.listdir(os.path.dirname(paths[0])))
        self.assertEqual(on_disk, sorted(os.path.basename(p) for p in paths))

    def test_names_differing_only_in_case_get_casefold_distinct_files(self):
        paths = self.render(["name", "Name", "NAME"])
        names = [os.path.basename(p) for p in paths]
        self.assertEqual(names, ["name.png", "Name-2.png", "NAME-3.png"])
        self.assertEqual(len({n.casefold() for n in names}), 3)


class TestRenderPrivacy(FormsCase):
    """PNGs show filled values: owner-only from creation, not after a chmod."""

    def setUp(self) -> None:
        super().setUp()
        old = os.umask(0o022)  # a permissive umask: default-created files would be 0644
        self.addCleanup(os.umask, old)
        fx = self.fixture("flat")
        self.infos = [i for i in list_fields(fx.pdf) if i.name == "lastName"]
        self.doc = pymupdf.open(str(fx.pdf))
        self.addCleanup(self.doc.close)
        self.out_dir = os.path.join(self.tmpdir, "pngs")

    @staticmethod
    def mode(path: str) -> int:
        return stat.S_IMODE(os.stat(path).st_mode)

    def test_png_is_owner_only_even_when_chmod_fails(self):
        with mock.patch("os.chmod", side_effect=OSError("chmod denied")):
            paths = render_fields(self.doc, self.infos, self.out_dir)
        self.assertEqual(len(paths), 1)
        self.assertEqual(self.mode(paths[0]), 0o600)

    def test_new_render_dir_is_owner_only(self):
        render_fields(self.doc, self.infos, self.out_dir)
        self.assertEqual(self.mode(self.out_dir), 0o700)

    def test_a_stale_world_readable_png_is_replaced_owner_only(self):
        (path,) = render_fields(self.doc, self.infos, self.out_dir)
        os.chmod(path, 0o644)
        render_fields(self.doc, self.infos, self.out_dir)
        self.assertEqual(self.mode(path), 0o600)


class TestBuildRenderDir(FormsCase):
    def test_render_dir_gets_one_png_per_mapped_widget_and_nothing_else_is_added(self):
        fx = self.fixture("flat")
        pngs = os.path.join(self.tmpdir, "pngs")
        result = self.build(fx, "--render-dir", pngs)
        self.assertEqual(result.rc, 0, result.out)
        written = os.listdir(pngs)
        mapped = len(resolve(load_spec(fx.spec), list_fields(fx.pdf)).resolved)
        self.assertEqual(len(written), mapped)
        self.assertEqual([n for n in written if not n.endswith(".png")], [])
        self.assertEqual(
            sorted(set(os.listdir(fx.root)) - {"pngs"}),
            sorted(
                [
                    fx.pdf.name,
                    fx.spec.name,
                    fx.fill.name,
                    "receipts",
                    "out.pdf",
                    "out.pdf.forms.json",
                ]
            ),
        )

    def test_without_the_flag_no_pngs_are_written(self):
        fx = self.fixture("flat")
        self.assertEqual(self.build(fx).rc, 0)
        self.assertEqual([n for n in os.listdir(fx.root) if n.endswith(".png")], [])

    def test_every_png_decodes(self):
        fx = self.fixture("flat")
        pngs = os.path.join(self.tmpdir, "pngs")
        self.assertEqual(self.build(fx, "--render-dir", pngs).rc, 0)
        for name in os.listdir(pngs):
            width, height = size_of(os.path.join(pngs, name))
            self.assertGreater(width * height, 0, name)


if __name__ == "__main__":
    unittest.main()
