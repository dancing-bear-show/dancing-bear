"""POST compares the ordered template-page selection recorded in the sidecar, not just the page count."""

from __future__ import annotations

import json

from forms.sidecar import read_sidecar, sidecar_path
from tests.forms_tests.fixtures_case import FormsCase
from tests.forms_tests.test_inject import OverlayCase

NO_VALUES = {"full_name": None, "member_id": None, "agree": None, "plan": None, "note": None}


class TestPageSelectionReadback(OverlayCase):
    def pages_only(self, pages: str):
        return self.overlay(body=f"pages: {pages}\n", **NO_VALUES)

    def sidecar_reasons(self, fx) -> list[str]:
        result = self.post(fx)
        return [f["message"] for f in result.findings() if f["code"] == "E_SIDECAR"]

    def test_the_selection_is_recorded_in_output_order(self):
        fx = self.overlay()  # default spec: pages [2, 3]
        self.built(fx)
        sc = read_sidecar(sidecar_path(str(fx.out())))
        self.assertEqual(sc.template_page_selection, (2, 3))

    def test_a_spec_without_pages_records_every_template_page(self):
        fx = self.overlay()
        self.edit_spec(fx, "pages: [2, 3]\n", "")
        self.built(fx)
        sc = read_sidecar(sidecar_path(str(fx.out())))
        self.assertEqual(sc.template_page_selection, (1, 2, 3))

    def test_an_unchanged_pages_only_spec_passes_post(self):
        fx = self.pages_only("[1]")
        self.built(fx)
        self.assertEqual(self.post(fx).rc, 0)

    def test_changing_the_page_after_a_pages_only_build_is_rejected(self):
        fx = self.pages_only("[1]")
        self.built(fx)
        self.edit_spec(fx, "pages: [1]", "pages: [2]")  # same page count, different page
        result = self.post(fx)
        self.assertEqual(result.rc, 1, result.out)
        self.assertEqual(self.sidecar_reasons(fx), ["sidecar problem: page_selection"])

    def test_reordering_the_pages_after_build_is_rejected(self):
        fx = self.pages_only("[1, 2]")
        self.built(fx)
        self.edit_spec(fx, "pages: [1, 2]", "pages: [2, 1]")
        self.assertEqual(self.sidecar_reasons(fx), ["sidecar problem: page_selection"])

    def test_dropping_a_page_after_build_is_rejected(self):
        fx = self.pages_only("[1, 2, 3]")
        self.built(fx)
        self.edit_spec(fx, "pages: [1, 2, 3]", "pages: [1, 2]")
        self.assertEqual(self.sidecar_reasons(fx), ["sidecar problem: page_selection"])

    def test_a_sidecar_without_the_selection_is_rejected_fail_closed(self):
        fx = self.pages_only("[1]")
        self.built(fx)
        path = sidecar_path(str(fx.out()))
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        del data["template_page_selection"]
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        self.assertEqual(self.sidecar_reasons(fx), ["sidecar problem: page_selection_missing"])


class TestWidgetSpecIgnoresPageSelection(FormsCase):
    def test_a_widget_sidecar_without_the_selection_does_not_report_it_missing(self):
        fx = self.fixture("flat")
        self.assertEqual(self.build(fx).rc, 0)
        path = sidecar_path(str(fx.out()))
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        data.pop("template_page_selection", None)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        result = self.post(fx)
        reasons = [f["message"] for f in result.findings() if f["code"] == "E_SIDECAR"]
        self.assertEqual(reasons, [])
        self.assertEqual(result.rc, 0, result.out)
