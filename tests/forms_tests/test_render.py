"""render.py (B.3): field-region PNGs and `build --render-dir`."""

from __future__ import annotations

import os
import unittest

import pymupdf
from forms.inspect import list_fields
from forms.names import resolve
from forms.render import render_field_png, render_fields
from forms.spec import load_spec

from tests.forms_tests.fixtures import FormsCase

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


class TestBuildRenderDir(FormsCase):
    def test_render_dir_gets_one_png_per_mapped_widget_and_nothing_else_is_added(self):
        fx = self.fixture("flat")
        pngs = os.path.join(self.tmpdir, "pngs")
        result = self.build(fx, "--render-dir", pngs)
        self.assertEqual(result.rc, 0, result.out)
        written = os.listdir(pngs)
        mapped = len(resolve(load_spec(fx.spec), list_fields(fx.pdf)).resolved)
        self.assertEqual(len(written), mapped)
        self.assertTrue(all(name.endswith(".png") for name in written))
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
