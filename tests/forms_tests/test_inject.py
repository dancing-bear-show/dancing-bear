"""Inject (coordinate overlay) specs: parse, preflight, PRE, build, readback, teeth and value leaks.

Every template here is generated in-test, widget-less, with invented names and values.
"""

from __future__ import annotations

import json
import os
import stat
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pymupdf

from forms.inject_plan import plan_overlays
from forms.report import Report
from forms.spec import dump_spec, parse_spec
from forms.textmetrics import text_width
from tests.forms_tests import fixtures_overlay as ov
from tests.forms_tests.fixtures_build import Fixture, dump_fill, make_attachment
from tests.forms_tests.fixtures_case import (
    ZERO_SHA,
    CliResult,
    FormsCase,
    leaked,
    run_forms,
    sentinel,
    swap,
)
from tests.forms_tests.fixtures_read import mutated_copy

HEAD = f"form: o\ntemplate: {{path: t.pdf, sha256: {ZERO_SHA}}}\n"
RECT = "[10, 10, 100, 30]"


def spec_of(body: str):
    return parse_spec(HEAD + body)


class OverlayCase(FormsCase):
    """Writes the overlay fixture and exposes build/validate helpers."""

    def overlay(self, *, body: str | None = None, template: bytes | None = None, **values: Any):
        merged = {**ov.DEFAULT_VALUES, **values}
        merged = {k: v for k, v in merged.items() if v is not None}
        return ov.write_overlay_fixture(
            Path(self.tmpdir) / "o", values=merged, body=body, template=template
        )

    def set_values(self, fx: Fixture, **values: Any) -> None:
        merged = {k: v for k, v in {**ov.DEFAULT_VALUES, **values}.items() if v is not None}
        fx.fill.write_text(dump_fill({"form": ov.FORM_ID, "values": merged}), encoding="utf-8")

    def edit_spec(self, fx: Fixture, old: str, new: str) -> None:
        fx.spec.write_text(swap(fx.spec.read_text(encoding="utf-8"), old, new), encoding="utf-8")

    def built(self, fx: Fixture, *extra: str) -> CliResult:
        result = self.build(fx, *extra)
        self.assertEqual(result.rc, 0, result.out)
        return result

    def findings(self, result: CliResult, code: str) -> list[dict[str, str]]:
        return result.find(code)

    def x_lines(self, pdf: Path, page: int, rect: tuple[float, float, float, float]) -> int:
        """Line segments of page ``page`` (0-based) wholly inside ``rect``."""
        x0, y0, x1, y1 = rect
        with pymupdf.open(str(pdf)) as doc:
            return sum(
                1
                for d in doc[page].get_drawings()
                for it in d["items"]
                if it[0] == "l" and all(x0 <= p.x <= x1 and y0 <= p.y <= y1 for p in (it[1], it[2]))
            )


# ------------------------------------------------------------------ spec


class TestInjectSpec(unittest.TestCase):
    def test_every_kind_parses_and_round_trips_through_dump(self):
        text = (
            "pages: [2, 1]\ninject:\n"
            "  a: {kind: text, page: 2, rect: [1, 2, 90, 20], font: 9, min_font: 6, pad: 2, "
            "align: right, required: true}\n"
            "  b: {kind: comb, page: 1, x: 10, y0: 20, y1: 36, cells: 4, cell_width: 12.5, "
            "font: 10, charset: digits, align: right}\n"
            "  c: {kind: checkbox, page: 1, rect: [1, 1, 13, 13]}\n"
            "  d: {kind: choice, page: 2, options: {one: {rect: [1, 1, 13, 13]}, "
            "two: {rect: [20, 1, 32, 13]}}}\n"
        )
        spec = spec_of(text)
        self.assertEqual(spec.pages, (2, 1))
        self.assertEqual((spec.inject["a"].align, spec.inject["a"].required), ("right", True))
        self.assertEqual((spec.inject["b"].cells, spec.inject["b"].cell_width), (4, 12.5))
        self.assertEqual(spec.inject["d"].options["two"], (20.0, 1.0, 32.0, 13.0))
        again = parse_spec(dump_spec(spec))
        self.assertEqual(again.inject, spec.inject)
        self.assertEqual(again.pages, spec.pages)

    def test_defaults_per_kind(self):
        spec = spec_of(
            "inject:\n  t: {kind: text, page: 1, rect: [1, 1, 50, 20]}\n"
            "  c: {kind: comb, page: 1, x: 1, y0: 1, y1: 20, cells: 3, cell_width: 10}\n"
        )
        t, c = spec.inject["t"], spec.inject["c"]
        self.assertEqual(
            (t.font, t.min_font, t.pad, t.align, t.required), (10.0, 5.0, 3.0, "left", False)
        )
        self.assertEqual((c.font, c.charset), (11.0, "any"))

    def test_comb_font_equal_to_the_text_default_survives_a_round_trip(self):
        text = "inject:\n  c: {kind: comb, page: 1, x: 1, y0: 1, y1: 20, cells: 3, cell_width: 10, font: 10}\n"
        self.assertEqual(parse_spec(dump_spec(spec_of(text))).inject["c"].font, 10.0)

    def test_comb_font_below_the_text_min_font_default_is_accepted(self):
        text = "inject:\n  c: {kind: comb, page: 1, x: 1, y0: 1, y1: 20, cells: 3, cell_width: 10, font: 4}\n"
        self.assertEqual(spec_of(text).inject["c"].font, 4.0)

    def test_bad_entries_are_rejected_with_their_path(self):
        bad = {
            "kind missing": "{page: 1, rect: " + RECT + "}",
            "unknown kind": "{kind: dial, page: 1, rect: " + RECT + "}",
            "page missing": "{kind: text, rect: " + RECT + "}",
            "page zero": "{kind: text, page: 0, rect: " + RECT + "}",
            "rect missing": "{kind: text, page: 1}",
            "rect inverted": "{kind: text, page: 1, rect: [100, 10, 10, 30]}",
            "rect short": "{kind: text, page: 1, rect: [1, 2, 3]}",
            "rect text": "{kind: text, page: 1, rect: [a, 2, 30, 40]}",
            "min_font above font": "{kind: text, page: 1, rect: "
            + RECT
            + ", font: 8, min_font: 9}",
            "font inf": "{kind: text, page: 1, rect: " + RECT + ", font: .inf}",
            "font nan": "{kind: text, page: 1, rect: " + RECT + ", font: .nan}",
            "rect inf": "{kind: text, page: 1, rect: [1, 2, .inf, 40]}",
            "comb key on text": "{kind: text, page: 1, rect: " + RECT + ", cells: 3}",
            "text key on checkbox": "{kind: checkbox, page: 1, rect: " + RECT + ", font: 9}",
            "typo key": "{kind: text, page: 1, rect: " + RECT + ", requird: true}",
            "comb cells zero": "{kind: comb, page: 1, x: 1, y0: 1, y1: 9, cells: 0, cell_width: 5}",
            "comb cells huge": "{kind: comb, page: 1, x: 1, y0: 1, y1: 9, cells: 1000000000, cell_width: 5}",
            "comb cells over cap": "{kind: comb, page: 1, x: 1, y0: 1, y1: 9, cells: 257, cell_width: 5}",
            "comb inverted": "{kind: comb, page: 1, x: 1, y0: 9, y1: 1, cells: 2, cell_width: 5}",
            "comb align centre": "{kind: comb, page: 1, x: 1, y0: 1, y1: 9, cells: 2, cell_width: 5, align: center}",
            "choice empty": "{kind: choice, page: 1, options: {}}",
            "choice no rect": "{kind: choice, page: 1, options: {a: {}}}",
        }
        for label, entry in bad.items():
            with self.subTest(label), self.assertRaises(Exception) as ctx:  # noqa: B017
                spec_of(f"inject:\n  x: {entry}\n")
            self.assertEqual(getattr(ctx.exception, "code", None), "E_SPEC", label)

    def test_comb_cells_at_the_cap_are_accepted(self):
        text = (
            "inject:\n  c: {kind: comb, page: 1, x: 1, y0: 1, y1: 20, cells: 256, cell_width: 1}\n"
        )
        self.assertEqual(spec_of(text).inject["c"].cells, 256)

    def test_typo_key_names_the_closest_key(self):
        with self.assertRaises(Exception) as ctx:  # noqa: B017
            spec_of("inject:\n  x: {kind: text, page: 1, rect: " + RECT + ", requird: true}\n")
        self.assertIn("closest required", str(ctx.exception))

    def test_pages_must_be_unique_positive_integers(self):
        for text in ("pages: [1, 1]\n", "pages: [0]\n", "pages: [one]\n", "pages: 3\n"):
            with self.subTest(text), self.assertRaises(Exception) as ctx:  # noqa: B017
                spec_of(text)
            self.assertEqual(getattr(ctx.exception, "code", None), "E_SPEC")

    def test_pages_alone_make_an_overlay_spec(self):
        self.assertTrue(spec_of("pages: [1]\n").is_overlay)
        self.assertFalse(spec_of("fields: {}\n").is_overlay)


# ------------------------------------------------------------------ preflight


class TestInjectFit(unittest.TestCase):
    """Font fitting is bounded and honours min_font and the rect height."""

    def plan(self, entry_body: str, text: str):
        spec = spec_of(f"inject:\n  a: {entry_body}\n")
        report = Report("validate")
        fill: Any = SimpleNamespace(values={"a": text})
        overlay = plan_overlays(spec, fill, report)
        return overlay, report

    def test_huge_font_that_fits_vertically_is_not_looped(self):
        overlay, report = self.plan(
            "{kind: text, page: 1, rect: [0, 0, 100, 30], font: 1.0e+30}", "x" * 40
        )
        self.assertEqual(overlay, [])
        self.assertEqual([f.code for f in report.findings], ["E_TRUNCATED"])

    def test_final_step_is_clamped_to_min_font(self):
        text = "W" * 8
        fits_at = text_width(text, 9.9)
        rect = f"[0, 0, {fits_at + 0.01 + 4}, 30]"
        overlay, report = self.plan(
            f"{{kind: text, page: 1, rect: {rect}, font: 10, min_font: 9.9, pad: 2}}", text
        )
        self.assertEqual(report.findings, [])
        self.assertEqual(overlay[0].font, 9.9)

    def test_text_taller_than_its_rect_is_reported_before_drawing(self):
        overlay, report = self.plan(
            "{kind: text, page: 1, rect: [0, 0, 100, 1], font: 10, min_font: 5}", "ab"
        )
        self.assertEqual(overlay, [])
        self.assertEqual([f.code for f in report.findings], ["E_BAD_VALUE"])
        self.assertIn("1.0 pt tall is too short for min font 5", report.findings[0].message)

    def test_comb_font_taller_than_its_cells_is_reported(self):
        body = "{kind: comb, page: 1, x: 10, y0: 20, y1: 21, cells: 4, cell_width: 12.5, font: 10}"
        overlay, report = self.plan(body, "ab")
        self.assertEqual(overlay, [])
        self.assertEqual([f.code for f in report.findings], ["E_BAD_VALUE"])
        self.assertIn("1.0 pt tall is too short for font 10", report.findings[0].message)

    def test_comb_that_fits_vertically_is_planned(self):
        body = "{kind: comb, page: 1, x: 10, y0: 20, y1: 36, cells: 4, cell_width: 12.5, font: 10}"
        overlay, report = self.plan(body, "ab")
        self.assertEqual(report.findings, [])
        self.assertEqual(len(overlay[0].glyphs), 2)


class TestInjectPreflight(OverlayCase):
    def test_a_widget_less_template_with_an_inject_section_is_clean(self):
        result = self.preflight(self.overlay())
        self.assertEqual((result.rc, result.findings()), (0, []))

    def test_inject_target_problems(self):
        base = ov.spec_text("t.pdf", ZERO_SHA).split("\n", 2)[2]
        cases = {
            "bounds": (str(list(ov.NAME_RECT)), "[500.0, 100.0, 650.0, 116.0]", "full_name"),
            "page_range": ("page: 3", "page: 9", "note"),
            "rect_size": (str(list(ov.AGREE_RECT)), "[150.0, 180.0, 152.0, 182.0]", "agree"),
            "page_dropped": ("pages: [2, 3]", "pages: [3]", "full_name"),
            "occupied": (str(list(ov.NAME_RECT)), "[72.0, 100.0, 140.0, 116.0]", "full_name"),
        }
        for reason, (old, new, field) in cases.items():
            with self.subTest(reason):
                fx = self.overlay(body=swap(base, old, new))
                found = self.findings(self.preflight(fx), "E_INJECT_TARGET")
                self.assertIn(
                    (field, f"inject target invalid: {reason}"),
                    [(f["field"], f["message"]) for f in found],
                )

    def test_pages_outside_the_template_are_named(self):
        fx = self.overlay()
        self.edit_spec(fx, "pages: [2, 3]", "pages: [2, 3, 7]")
        found = self.findings(self.preflight(fx), "E_INJECT_TARGET")
        self.assertEqual(
            [(f["field"], f["message"]) for f in found],
            [("pages", "inject target invalid: page_range")],
        )

    def test_entries_overlapping_on_one_page_are_both_named(self):
        fx = self.overlay()
        self.edit_spec(fx, str(list(ov.AGREE_RECT)), "[160.0, 104.0, 172.0, 116.0]")
        found = self.findings(self.preflight(fx), "E_INJECT_TARGET")
        self.assertEqual(
            sorted((f["field"], f["message"]) for f in found),
            [
                ("agree", "inject target invalid: overlap"),
                ("full_name", "inject target invalid: overlap"),
            ],
        )

    def test_entries_on_different_pages_with_the_same_rect_are_fine(self):
        self.assertEqual(ov.NAME_RECT, ov.NOTE_RECT)
        result = self.preflight(self.overlay())
        self.assertEqual(self.findings(result, "E_INJECT_TARGET"), [])

    def test_overlapping_choice_options_are_rejected(self):
        fx = self.overlay()
        self.edit_spec(fx, "[250.0, 220.0, 262.0, 232.0]", "[155.0, 220.0, 170.0, 232.0]")
        found = self.findings(self.preflight(fx), "E_INJECT_TARGET")
        self.assertEqual(
            [(f["field"], f["message"]) for f in found],
            [("plan", "inject target invalid: overlap")],
        )

    def test_a_rotated_page_is_refused_rather_than_misplaced(self):
        doc = pymupdf.open("pdf", ov.build_template())
        doc[1].set_rotation(90)
        rotated = doc.tobytes()
        doc.close()
        found = self.findings(self.preflight(self.overlay(template=rotated)), "E_INJECT_TARGET")
        self.assertIn("rotated", [f["message"].rsplit(" ", 1)[-1] for f in found])

    def test_template_drift_is_reported(self):
        fx = self.overlay()
        fx.pdf.write_bytes(fx.pdf.read_bytes() + b"\n%drift\n")
        self.assertIn("E_TEMPLATE_HASH", self.preflight(fx).codes())

    def test_a_template_with_widgets_is_not_mapped_or_warned_about(self):
        doc = pymupdf.open("pdf", ov.build_template())
        widget = pymupdf.Widget()
        widget.field_name = "stray"
        widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT  # noqa
        widget.rect = pymupdf.Rect(400, 400, 500, 420)
        doc[0].add_widget(widget)
        with_widget = doc.tobytes()
        doc.close()
        fx = self.overlay(template=with_widget)
        self.assertEqual(self.preflight(fx).findings(), [])
        self.built(fx)

    def test_a_widget_over_an_inject_target_is_rejected(self):
        doc = pymupdf.open("pdf", ov.build_template())
        widget = pymupdf.Widget()
        widget.field_name = "cover"
        widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT  # noqa
        widget.rect = pymupdf.Rect(*ov.NAME_RECT)
        doc[1].add_widget(widget)  # template page 2 carries full_name
        covered = doc.tobytes()
        doc.close()
        found = self.findings(self.preflight(self.overlay(template=covered)), "E_INJECT_TARGET")
        self.assertIn(
            ("full_name", "inject target invalid: widget"),
            [(f["field"], f["message"]) for f in found],
        )

    def test_no_inject_and_no_widgets_is_still_no_widgets(self):
        fx = self.overlay()
        fx.spec.write_text(ov.spec_text(fx.pdf.name, ZERO_SHA, "fields: {}\n"), encoding="utf-8")
        self.assertIn("E_NO_WIDGETS", self.preflight(fx).codes())


# ------------------------------------------------------------------ PRE


class TestInjectValues(OverlayCase):
    def test_a_good_fill_validates_clean(self):
        result = self.validate(self.overlay())
        self.assertEqual((result.rc, result.findings()), (0, []))

    def test_missing_required_names_the_entry(self):
        result = self.validate(self.overlay(full_name=None))
        self.assertEqual(
            [(f["code"], f["field"]) for f in result.findings()],
            [("E_MISSING_REQUIRED", "full_name")],
        )

    def test_an_optional_blank_value_is_fine(self):
        self.assertEqual(self.validate(self.overlay(note="  ", member_id=None)).findings(), [])

    def test_comb_value_longer_than_its_cells_reports_lengths_only(self):
        secret = sentinel(41) + "99"
        found = self.findings(self.validate(self.overlay(member_id=secret)), "E_BAD_VALUE")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["field"], "member_id")
        self.assertEqual(
            found[0]["message"], "value invalid for kind comb: length 10 exceeds 9 cells"
        )
        self.assertEqual(leaked(found[0]["message"], [secret]), [])

    def test_comb_charset_is_enforced(self):
        fx = self.overlay(member_id="12A45")
        self.edit_spec(fx, "charset: alnum", "charset: digits")
        self.assertEqual(
            [f["field"] for f in self.findings(self.validate(fx), "E_BAD_VALUE")], ["member_id"]
        )

    def test_unknown_option_suggests_the_closest_option_name(self):
        found = self.findings(self.validate(self.overlay(plan="pluss")), "E_BAD_VALUE")
        self.assertEqual(found[0]["message"], "value invalid for kind choice: option, closest plus")

    def test_unparseable_checkbox_and_non_scalar_are_bad_values(self):
        self.assertEqual(
            [
                f["field"]
                for f in self.findings(self.validate(self.overlay(agree="maybe")), "E_BAD_VALUE")
            ],
            ["agree"],
        )
        self.assertEqual(
            [
                f["field"]
                for f in self.findings(self.validate(self.overlay(note=["a"])), "E_BAD_VALUE")
            ],
            ["note"],
        )

    def test_text_that_cannot_fit_at_min_font_is_an_error_not_a_clip(self):
        result = self.validate(self.overlay(note="W" * 80))
        found = self.findings(result, "E_TRUNCATED")
        self.assertEqual([f["field"] for f in found], ["note"])
        self.assertIn("200.0 pt wide at font 6", found[0]["message"])

    def test_text_outside_latin1_or_with_control_characters_is_rejected(self):
        self.assertEqual(
            [
                f["field"]
                for f in self.findings(
                    self.validate(self.overlay(note="\u4e2d\u6587")), "E_BAD_VALUE"
                )
            ],
            ["note"],
        )
        self.assertEqual(
            [
                f["field"]
                for f in self.findings(self.validate(self.overlay(note="a\x07b")), "E_BAD_VALUE")
            ],
            ["note"],
        )

    def test_an_unknown_fill_key_warns_with_a_suggestion(self):
        found = self.findings(self.validate(self.overlay(ful_name="x")), "W_UNKNOWN_KEY")
        self.assertEqual(len(found), 1)
        self.assertIn("closest: full_name", found[0]["message"])


# ------------------------------------------------------------------ build


class TestInjectBuild(OverlayCase):
    def build_ok(self, fx: Fixture, *extra: str) -> Path:
        self.built(fx, *extra)
        return fx.out()

    def test_build_keeps_only_the_selected_pages_and_draws_the_values(self):
        out = self.build_ok(self.overlay())
        with pymupdf.open(str(out)) as doc:
            self.assertEqual(doc.page_count, 2)
            first, second = doc[0].get_text(), doc[1].get_text()
        self.assertIn("overlay form page 2", first)  # template page 2 leads; page 1 is dropped
        self.assertIn("overlay form page 3", second)
        self.assertNotIn("overlay form page 1", first + second)
        self.assertIn("Avery Example", first)
        self.assertIn("ZK4821937", first.replace("\n", "").replace(" ", ""))
        self.assertIn("Second page note", second)

    def test_comb_puts_one_character_per_cell_and_skips_spaces(self):
        fx = self.overlay(member_id="AB 12")
        out = self.build_ok(fx)
        with pymupdf.open(str(out)) as doc:
            cells = [
                doc[0]
                .get_text("text", clip=pymupdf.Rect(150 + i * 14, 140, 164 + i * 14, 156))
                .strip()
                for i in range(9)
            ]
        self.assertEqual(cells, ["A", "B", "", "1", "2", "", "", "", ""])

    def test_right_aligned_comb_fills_from_the_last_cell(self):
        fx = self.overlay(member_id="AB12")
        self.edit_spec(fx, "charset: alnum", "charset: alnum\n    align: right")
        out = self.build_ok(fx)
        with pymupdf.open(str(out)) as doc:
            last = (
                doc[0]
                .get_text("text", clip=pymupdf.Rect(150 + 8 * 14, 140, 150 + 9 * 14, 156))
                .strip()
            )
        self.assertEqual(last, "2")

    def test_the_x_marks_land_in_the_ticked_rects_only(self):
        out = self.build_ok(self.overlay(agree="yes", plan="plus"))
        printed = 0  # printed boxes are rectangles, not line segments
        self.assertEqual(self.x_lines(out, 0, ov.AGREE_RECT), printed + 2)
        self.assertEqual(self.x_lines(out, 0, ov.PLAN_PLUS), printed + 2)
        self.assertEqual(self.x_lines(out, 0, ov.PLAN_BASIC), printed)

    def test_an_unticked_checkbox_and_an_empty_choice_draw_nothing(self):
        out = self.build_ok(self.overlay(agree="no", plan=None))
        for rect in (ov.AGREE_RECT, ov.PLAN_BASIC, ov.PLAN_PLUS):
            self.assertEqual(self.x_lines(out, 0, rect), 0)

    def font_sizes(
        self, pdf: Path, page: int, rect: tuple[float, float, float, float]
    ) -> set[float]:
        with pymupdf.open(str(pdf)) as doc:
            blocks = doc[page].get_text("dict", clip=pymupdf.Rect(*rect))["blocks"]
        return {
            round(span["size"], 2)
            for block in blocks
            for line in block.get("lines", [])
            for span in line["spans"]
        }

    def test_long_text_shrinks_to_fit_and_short_text_keeps_the_start_size(self):
        out = self.build_ok(self.overlay(full_name="Avery Example", note="N" * 28))
        self.assertEqual(self.font_sizes(out, 0, ov.NAME_RECT), {10.0})
        shrunk = self.font_sizes(out, 1, ov.NOTE_RECT)
        self.assertEqual(len(shrunk), 1)
        self.assertTrue(6.0 <= shrunk.pop() < 10.0)

    def test_text_alignment_right_ends_at_the_padded_edge(self):
        fx = self.overlay(full_name="Avery Example")
        self.edit_spec(fx, "    required: true", "    required: true\n    align: right")
        out = self.build_ok(fx)
        with pymupdf.open(str(out)) as doc:
            words = doc[0].get_text("words", clip=pymupdf.Rect(*ov.NAME_RECT))
        self.assertAlmostEqual(max(w[2] for w in words), ov.NAME_RECT[2] - 3.0, delta=0.6)

    def test_page_order_follows_the_pages_list(self):
        fx = self.overlay()
        self.edit_spec(fx, "pages: [2, 3]", "pages: [3, 2]")
        out = self.build_ok(fx)
        with pymupdf.open(str(out)) as doc:
            self.assertIn("page 3", doc[0].get_text())
            self.assertIn("Second page note", doc[0].get_text())
            self.assertIn("Avery Example", doc[1].get_text())

    def test_without_pages_every_template_page_is_kept(self):
        fx = self.overlay()
        self.edit_spec(fx, "pages: [2, 3]\n", "")
        out = self.build_ok(fx)
        with pymupdf.open(str(out)) as doc:
            self.assertEqual(doc.page_count, 3)
            self.assertIn("Avery Example", doc[1].get_text())

    def test_attachments_follow_the_selected_pages(self):
        fx = self.overlay()
        make_attachment(fx.root / "extra.pdf", pages=2)
        fx.fill.write_text(
            dump_fill(
                {"form": ov.FORM_ID, "values": ov.DEFAULT_VALUES, "attachments": ["extra.pdf"]}
            ),
            encoding="utf-8",
        )
        out = self.build_ok(fx)
        with pymupdf.open(str(out)) as doc:
            self.assertEqual(doc.page_count, 4)
        self.assertEqual(self.post(fx).findings(), [])

    def test_output_and_sidecar_are_owner_only_and_the_sidecar_names_entries_only(self):
        fx = self.overlay(full_name=sentinel(51))
        out = self.build_ok(fx)
        for path in (out, Path(f"{out}.forms.json")):
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        sidecar = Path(f"{out}.forms.json").read_text(encoding="utf-8")
        self.assertIn("full_name:p2", sidecar)
        self.assertEqual(leaked(sidecar, [sentinel(51)]), [])

    def test_render_dir_gets_one_png_per_entry(self):
        fx = self.overlay()
        render = Path(self.tmpdir) / "render"
        self.built(fx, "--render-dir", str(render))
        self.assertEqual(
            sorted(p.name for p in render.iterdir()),
            ["agree.png", "full_name.png", "member_id.png", "note.png", "plan.png"],
        )
        self.assertEqual(stat.S_IMODE(os.stat(render / "plan.png").st_mode), 0o600)

    def test_flatten_of_a_widget_less_overlay_post_validates_with_only_an_info(self):
        fx = self.overlay()
        self.built(fx, "--flatten")
        self.assertEqual([f["code"] for f in self.post(fx).findings()], ["I_POST_FLATTENED"])

    def add_stray_widget(self, doc: pymupdf.Document, page_index: int) -> None:
        widget = pymupdf.Widget()
        widget.field_name = "stray"
        widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT  # noqa
        widget.rect = pymupdf.Rect(400, 400, 500, 420)
        doc[page_index].add_widget(widget)

    def widget_template(self) -> bytes:
        doc = pymupdf.open("pdf", ov.build_template())
        self.add_stray_widget(doc, 1)  # page 2 is a kept page
        data = doc.tobytes()
        doc.close()
        return data

    def widget_count(self, pdf: Path) -> int:
        with pymupdf.open(str(pdf)) as doc:
            return sum(len(list(page.widgets() or [])) for page in doc)

    def test_flatten_bakes_the_widgets_of_a_widget_bearing_template(self):
        fx = self.overlay(template=self.widget_template())
        out = self.build_ok(fx, "--flatten")
        self.assertEqual(self.widget_count(out), 0)

    def sidecar_flattened(self, out: Path) -> bool:
        return json.loads(Path(f"{out}.forms.json").read_text(encoding="utf-8"))["flattened"]

    def test_flatten_is_recorded_in_the_overlay_sidecar(self):
        out = self.build_ok(self.overlay(), "--flatten")
        self.assertIs(self.sidecar_flattened(out), True)

    def test_post_rejects_a_widget_left_in_a_flattened_overlay_output(self):
        fx = self.overlay()
        out = self.build_ok(fx, "--flatten")
        self.assertEqual(self.findings(self.post(fx), "E_READBACK"), [])
        with pymupdf.open(str(out)) as doc:
            self.add_stray_widget(doc, 0)
            doc.saveIncr()
        self.assertNotEqual(self.findings(self.post(fx), "E_READBACK"), [])

    def test_without_flatten_the_overlay_sidecar_says_not_flattened(self):
        out = self.build_ok(self.overlay())
        self.assertIs(self.sidecar_flattened(out), False)

    def test_without_flatten_template_widgets_stay_interactive(self):
        fx = self.overlay(template=self.widget_template())
        out = self.build_ok(fx)
        self.assertEqual(self.widget_count(out), 1)

    def test_dropped_pages_content_is_not_recoverable_from_the_output(self):
        out = self.build_ok(self.overlay())
        with pymupdf.open(str(out)) as doc:
            streams = b"".join(
                doc.xref_stream(x) or b""
                for x in range(1, doc.xref_length())
                if doc.xref_is_stream(x)
            )

        def hexed(text):
            # content streams hex-encode TJ text
            return text.encode().hex().encode()

        self.assertNotIn(hexed("Sample overlay form page 1"), streams)
        self.assertIn(hexed("Sample overlay form page 2"), streams)

    def test_a_bad_fill_writes_nothing(self):
        fx = self.overlay(member_id="X" * 12)
        result = self.build(fx)
        self.assertEqual(result.rc, 1)
        self.assertFalse(fx.out().exists())
        self.assertFalse(Path(f"{fx.out()}.forms.json").exists())

    def test_a_bad_target_writes_nothing(self):
        fx = self.overlay()
        self.edit_spec(fx, "page: 3", "page: 9")
        result = self.build(fx)
        self.assertEqual((result.rc, fx.out().exists()), (1, False))
        self.assertIn("E_INJECT_TARGET", result.codes())

    def test_rebuild_keeps_the_previous_pair_as_bak(self):
        fx = self.overlay()
        self.built(fx)
        self.set_values(fx, full_name="Blair Sample")
        self.built(fx)
        self.assertTrue(Path(f"{fx.out()}.bak").exists())
        with pymupdf.open(str(fx.out())) as doc:
            self.assertIn("Blair Sample", doc[0].get_text())

    def test_the_built_pair_validates_clean_with_the_same_fill(self):
        fx = self.overlay()
        self.built(fx)
        result = self.post(fx)
        self.assertEqual((result.rc, result.findings()), (0, []))


# ------------------------------------------------------------------ teeth


class TestInjectTeeth(OverlayCase):
    """One defect at a time into a copy of a good build; each must be caught by name."""

    def setUp(self) -> None:
        super().setUp()
        self.fx = self.overlay()
        self.built(self.fx)
        self.assertEqual(self.post(self.fx).findings(), [], "the good build must validate clean")

    def defect(self, mutate, *, rewrite: bool = False) -> Path:
        return mutated_copy(self.fx.out(), self.fx.root / "defect.pdf", mutate, rewrite=rewrite)

    def caught(self, defect: Path, code: str, field: str) -> None:
        result = self.post(self.fx, defect)
        self.assertEqual(result.rc, 1, result.out)
        self.assertIn((code, field), [(f["code"], f["field"]) for f in result.findings()])

    def test_text_added_inside_a_comb_cell_is_caught(self):
        def stray(doc: pymupdf.Document) -> None:
            doc[0].insert_text((152, 152), "Q", fontsize=10)  # cell 0 already holds Z

        self.caught(self.defect(stray), "E_READBACK", "member_id")

    def test_text_in_an_unfilled_region_is_caught(self):
        self.set_values(self.fx, note=None)
        self.built(self.fx)
        self.assertEqual(self.post(self.fx).findings(), [])

        def stray(doc: pymupdf.Document) -> None:
            doc[1].insert_text((155, 112), "stray", fontsize=10)

        self.caught(self.defect(stray), "E_READBACK", "note")

    def test_a_missing_text_value_is_caught(self):
        def blank(doc: pymupdf.Document) -> None:
            page = doc[0]
            page.add_redact_annot(pymupdf.Rect(*ov.NAME_RECT))
            page.apply_redactions()

        self.caught(self.defect(blank), "E_READBACK", "full_name")

    def test_a_stray_x_in_an_unticked_option_is_caught(self):
        def stray(doc: pymupdf.Document) -> None:
            r = ov.PLAN_BASIC
            doc[0].draw_line((r[0] + 2, r[1] + 2), (r[2] - 2, r[3] - 2), color=(0, 0, 0), width=1.3)
            doc[0].draw_line((r[0] + 2, r[3] - 2), (r[2] - 2, r[1] + 2), color=(0, 0, 0), width=1.3)

        self.caught(self.defect(stray), "E_CHECKBOX_STATE", "plan")

    def test_two_horizontal_lines_in_a_ticked_box_are_not_an_x(self):
        self.set_values(self.fx, plan=None)
        self.built(self.fx)
        self.assertEqual(self.post(self.fx).findings(), [])
        self.set_values(self.fx, plan="basic")

        def bars(doc: pymupdf.Document) -> None:
            r = ov.PLAN_BASIC
            for y in (r[1] + 4, r[3] - 4):
                doc[0].draw_line((r[0] + 2, y), (r[2] - 2, y), color=(0, 0, 0), width=1.3)

        self.caught(self.defect(bars), "E_CHECKBOX_STATE", "plan")

    def test_a_missing_x_is_caught_by_validating_another_fill(self):
        self.set_values(self.fx, plan="basic")
        self.caught(self.fx.out(), "E_CHECKBOX_STATE", "plan")

    def test_a_different_text_fill_is_caught(self):
        self.set_values(self.fx, full_name="Blair Sample")
        self.caught(self.fx.out(), "E_READBACK", "full_name")

    def test_a_dropped_page_is_caught(self):
        self.caught(self.defect(lambda d: d.delete_page(1), rewrite=True), "E_PAGE_COUNT", "")

    def test_a_dropped_template_page_in_an_edited_spec_is_a_target_finding(self):
        self.edit_spec(self.fx, "pages: [2, 3]", "pages: [3]")
        result = self.post(self.fx)
        self.assertEqual(result.rc, 1, result.out)
        self.assertNotIn("E_INTERNAL", result.codes())
        self.assertIn(
            ("E_INJECT_TARGET", "full_name"), [(f["code"], f["field"]) for f in result.findings()]
        )

    def test_an_out_of_range_template_page_in_an_edited_spec_is_a_target_finding(self):
        self.edit_spec(self.fx, "page: 3", "page: 9")
        result = self.post(self.fx)
        self.assertNotIn("E_INTERNAL", result.codes())
        self.assertIn(
            ("E_INJECT_TARGET", "note"), [(f["code"], f["field"]) for f in result.findings()]
        )

    def test_a_swapped_page_order_is_caught(self):
        result = self.post(self.fx, self.defect(lambda d: d.move_page(1, 0), rewrite=True))
        self.assertEqual(result.rc, 1)
        self.assertIn("E_READBACK", result.codes())

    def test_a_modified_pdf_without_a_refreshed_sidecar_is_caught(self):
        bad = self.fx.root / "tampered.pdf"
        bad.write_bytes(self.fx.out().read_bytes() + b"\n%x\n")
        Path(f"{bad}.forms.json").write_bytes(Path(f"{self.fx.out()}.forms.json").read_bytes())
        self.assertIn("E_SIDECAR", self.post(self.fx, bad).codes())


# ------------------------------------------------------------------ leaks and inspect


class TestInjectValueLeaks(OverlayCase):
    NAME, MEMBER, FREE = sentinel(61), sentinel(62), sentinel(63)

    def runs(self, fx: Fixture, pdf: Path | None) -> list[CliResult]:
        spec = ("--spec", str(fx.spec))
        out = []
        for fmt in ("text", "json"):
            out.append(run_forms("preflight", str(fx.spec), "--format", fmt))
            out.append(run_forms("validate", str(fx.fill), *spec, "--format", fmt))
            out.append(run_forms("validate", str(fx.fill), *spec, "--strict", "--format", fmt))
            out.append(
                run_forms("build", str(fx.fill), *spec, "--out", str(fx.out()), "--format", fmt)
            )
            if pdf is not None:
                out.append(run_forms("validate", str(fx.fill), str(pdf), *spec, "--format", fmt))
        return out

    def assertQuiet(self, results: list[CliResult], secrets: list[str]) -> None:
        for i, result in enumerate(results):
            self.assertEqual(leaked(result.out + result.err, secrets), [], f"run {i} leaked")

    def test_a_good_fill_leaks_nothing_and_the_output_does_hold_the_values(self):
        fx = self.overlay(full_name=self.NAME, member_id=self.MEMBER, note=self.FREE)
        secrets = [self.NAME, self.MEMBER, self.FREE]
        results = self.runs(fx, fx.out())
        self.assertEqual(results[3].rc, 0, results[3].out)
        self.assertQuiet(results, secrets)
        sidecar = Path(f"{fx.out()}.forms.json").read_text(encoding="utf-8")
        self.assertEqual(leaked(sidecar, secrets), [])
        with pymupdf.open(str(fx.out())) as doc:  # teeth: the search would see a leak
            held = doc[0].get_text().replace(" ", "") + doc[1].get_text()
        self.assertTrue(leaked(held, [self.NAME[:6], self.FREE]))

    def test_bad_values_leak_nothing(self):
        bad = {
            "comb too long": {"member_id": self.MEMBER + "99"},
            "unknown option": {"plan": self.NAME},
            "bad checkbox": {"agree": self.FREE},
            "non-scalar": {"note": [self.FREE]},
            "cannot fit": {"note": self.FREE * 12},
        }
        for label, values in bad.items():
            with self.subTest(label):
                fx = self.overlay(**values)
                results = self.runs(fx, None)
                self.assertTrue(any(r.rc == 1 for r in results), label)
                self.assertQuiet(results, [self.NAME, self.MEMBER, self.FREE])


class TestInspectStarter(OverlayCase):
    def test_a_widget_less_template_gets_a_starter_with_pages_and_sizes(self):
        fx = self.overlay()
        result = run_forms("inspect", str(fx.pdf), "--starter-spec")
        self.assertEqual(result.rc, 0)
        self.assertIn("# page 1: 612 x 792 pt", result.out)
        spec = parse_spec(result.out)
        self.assertEqual(spec.pages, (1, 2, 3))
        self.assertEqual(spec.inject, {})
        self.assertTrue(spec.is_overlay)

    def test_the_starter_round_trips_into_a_clean_preflight(self):
        fx = self.overlay()
        starter = Path(self.tmpdir) / "starter.yaml"
        starter.write_text(
            run_forms("inspect", str(fx.pdf), "--starter-spec").out, encoding="utf-8"
        )
        self.assertEqual(run_forms("preflight", str(starter), "--format", "json").rc, 0)

    def test_plain_listing_still_points_at_inject(self):
        result = run_forms("inspect", str(self.overlay().pdf))
        self.assertIn("inject:", result.out)


if __name__ == "__main__":
    unittest.main()
