"""Checkbox/choice targets that already carry the expected X are rejected as occupied."""

from __future__ import annotations

import pymupdf

from forms.inject import _x_diagonals
from tests.forms_tests import fixtures_overlay as ov
from tests.forms_tests.test_inject import OverlayCase


def _template_with_x(*rects: tuple[float, float, float, float]) -> bytes:
    doc = pymupdf.open("pdf", ov.build_template())
    try:
        for rect in rects:
            for a, b in ((d[:2], d[2:]) for d in _x_diagonals(rect)):
                doc[1].draw_line(a, b, color=(0, 0, 0), width=1.0)
        return bytes(doc.tobytes())
    finally:
        doc.close()


class TestPremarkedTargets(OverlayCase):
    def occupied(self, fx) -> list[tuple[str, str]]:
        found = self.findings(self.preflight(fx), "E_INJECT_TARGET")
        return [(f["field"], f["message"]) for f in found]

    def test_a_clean_template_has_no_occupied_checkbox_or_choice(self):
        self.assertEqual(self.occupied(self.overlay()), [])

    def test_a_premarked_checkbox_is_rejected_as_occupied(self):
        fx = self.overlay(template=_template_with_x(ov.AGREE_RECT), agree=False)
        self.assertEqual(self.occupied(fx), [("agree", "inject target invalid: occupied")])

    def test_a_premarked_choice_option_is_rejected_as_occupied(self):
        fx = self.overlay(template=_template_with_x(ov.PLAN_PLUS))
        self.assertEqual(self.occupied(fx), [("plan.plus", "inject target invalid: occupied")])

    def test_an_off_inset_diagonal_x_is_rejected_as_occupied(self):
        x0, y0, x1, y1 = ov.AGREE_RECT
        doc = pymupdf.open("pdf", ov.build_template())
        try:
            doc[1].draw_line((x0 + 0.5, y0 + 0.5), (x1 - 0.5, y1 - 0.5), color=(0, 0, 0), width=1.0)
            template = bytes(doc.tobytes())
        finally:
            doc.close()
        fx = self.overlay(template=template, agree=False)
        self.assertEqual(self.occupied(fx), [("agree", "inject target invalid: occupied")])

    def test_a_printed_empty_box_border_is_accepted(self):
        fx = self.overlay(agree=False)  # fixture prints a plain square border at AGREE_RECT
        self.assertEqual(self.occupied(fx), [])
