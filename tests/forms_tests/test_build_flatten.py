"""build --flatten (B.4): never by default; explicit flag bakes widgets; flattened POST."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

import pymupdf

from tests.forms_tests.fixtures_case import FormsCase
from tests.forms_tests.fixtures_read import mutated_copy, read_widgets


def region_samples(
    path: Path, rect: tuple[float, float, float, float], margin: float = 3.0
) -> bytes:
    with pymupdf.open(str(path)) as doc:
        clip = pymupdf.Rect(*rect) + (-margin, -margin, margin, margin)
        return doc[0].get_pixmap(clip=clip, dpi=150).samples


class TestDefaultKeepsWidgets(FormsCase):
    def test_default_output_still_has_every_widget(self):
        fx = self.fixture("flat")
        self.assertEqual(self.build(fx).rc, 0)
        self.assertEqual(len(read_widgets(fx.out())), len(read_widgets(fx.pdf)))
        sidecar = json.loads(Path(f"{fx.out()}.forms.json").read_text(encoding="utf-8"))
        self.assertIs(sidecar["flattened"], False)


class TestFlatten(FormsCase):
    def setUp(self) -> None:
        super().setUp()
        self.fx = self.fixture("flat")
        self.result = self.build(self.fx, "--flatten")

    def test_build_succeeds(self):
        self.assertEqual(self.result.rc, 0, self.result.out)

    def test_no_widgets_remain(self):
        self.assertEqual(read_widgets(self.fx.out()), [])

    def test_filled_text_survives_on_the_page(self):
        with pymupdf.open(str(self.fx.out())) as doc:
            text = doc[0].get_text()
        for expected in ("Testperson", "1,200.50", "2026-01-15"):
            self.assertIn(expected, text)
        # a comb field renders one cell per character, so extraction splits it; the order must hold
        self.assertIn("AB123456", "".join(text.split()))

    def test_ticked_checkbox_region_renders_and_differs_from_its_unticked_sibling(self):
        template = {w.name: w for w in read_widgets(self.fx.pdf)}
        ticked = region_samples(self.fx.out(), template["2.other_plan_no"].rect)
        unticked = region_samples(self.fx.out(), template["2.other_plan_yes"].rect)
        self.assertGreater(len(set(ticked)), 1, "ticked checkbox region rendered uniform")
        self.assertNotEqual(ticked, unticked)

    def test_attachments_are_still_appended_after_the_form_page(self):
        with pymupdf.open(str(self.fx.out())) as doc:
            self.assertEqual(doc.page_count, 3)
            self.assertIn("attachment a page 1", doc[1].get_text())

    def test_sidecar_says_flattened_and_pairs_with_the_flattened_bytes(self):
        import hashlib

        data = json.loads(Path(f"{self.fx.out()}.forms.json").read_text(encoding="utf-8"))
        self.assertIs(data["flattened"], True)
        self.assertEqual(data["pdf_sha256"], hashlib.sha256(self.fx.out().read_bytes()).hexdigest())

    def test_flattened_pair_validates_with_one_info_and_no_widget_findings(self):
        post = self.post(self.fx)
        self.assertEqual(post.rc, 0, post.out)
        self.assertEqual([f["code"] for f in post.findings()], ["I_POST_FLATTENED"])
        self.assertEqual(post.find("I_POST_FLATTENED")[0]["level"], "info")

    def test_info_does_not_fail_strict(self):
        self.assertEqual(self.post(self.fx, None, "--strict").rc, 0)


class TestFlattenedPostStillChecks(FormsCase):
    def setUp(self) -> None:
        super().setUp()
        self.fx = self.fixture("flat", subdir="f")
        self.assertEqual(self.build(self.fx, "--flatten").rc, 0)

    def variant(self, mutate, *, rewrite: bool = False) -> Path:
        return mutated_copy(self.fx.out(), self.fx.root / "variant.pdf", mutate, rewrite=rewrite)

    def test_the_untouched_flattened_pair_passes(self):
        self.assertEqual(self.post(self.fx).rc, 0)

    def test_attachment_order_is_still_verified(self):
        moved = self.variant(lambda doc: doc.move_page(2, 1), rewrite=True)
        result = self.post(self.fx, moved)
        self.assertEqual(result.rc, 1)
        self.assertIn("E_ATTACHMENT_ORDER", result.codes())
        self.assertIn("I_POST_FLATTENED", result.codes())

    def test_a_widget_left_on_the_form_page_is_an_error(self):
        def add_widget(doc):
            widget = pymupdf.Widget()
            widget.field_name = "leftover"
            widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT  # noqa
            widget.rect = pymupdf.Rect(300, 700, 400, 716)
            doc[0].add_widget(widget)

        result = self.post(self.fx, self.variant(add_widget))
        self.assertEqual(result.rc, 1)
        errors = [f for f in result.findings() if f["level"] == "error"]
        self.assertGreaterEqual(len(errors), 1, result.out)

    def test_page_count_is_still_verified(self):
        result = self.post(self.fx, self.variant(lambda doc: doc.delete_page(2), rewrite=True))
        self.assertIn("E_PAGE_COUNT", result.codes())


if __name__ == "__main__":
    unittest.main()
