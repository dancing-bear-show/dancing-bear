"""Round-trip tests for core.pdf_forms against real PyMuPDF.

The companion suite (``test_core_pdf_forms.py``) drives these helpers through
``FakeDoc``/``FakeWidget`` stubs, which record every ``xref_set_key`` call.
That proves the helpers *ask* for the right writes; it cannot prove a real PDF
accepts them, because the stub is also the thing being asserted against. A
change to the AcroForm keys written -- or to how PyMuPDF interprets them --
passes the stub suite unchanged.

These tests build a real in-memory AcroForm, write through the helpers, save,
reopen, and assert on what the reopened document reports. Save-and-reopen is
the point: values held on a live object may never have reached the file.

**Both suites are load-bearing -- do not delete either as redundant.** Each
reaches 100% of ``core.pdf_forms`` on its own, and each asserts what the other
cannot. (This suite sat at 98.7% until the ``require_all=False`` round-trip
below closed the gap; the stub suite had been covering that branch alone.)

Only the stubs can assert the exact bytes handed to ``xref_set_key`` -- the
``/DA`` string, ``V = null`` versus ``/Off``, and ``writes == []`` proving
that *nothing* was written. They also reach states that are awkward to build
in a real document: an unknown on-state, and a widget whose
``button_states()`` returns ``None`` or ``{"normal": None}``.

Only these tests can show that PyMuPDF accepts those bytes and gives the
value back. The stub suite is written against the same understanding of the
format as the code, so a shared misunderstanding passes it unnoticed -- which
is exactly what happened with ``/AS``: dropping that write left the entire
stub suite green while producing a checkbox that reports "Yes" and renders
blank.

A missing PyMuPDF is a **failure, not a skip**. The first revision of this
file skipped the whole class when PyMuPDF was absent, which would have hidden
precisely the regression this suite exists to catch: if the ``[pdf]`` extra
ever falls out of the install line again, eight skips still report a green
``tests`` job and nobody reads the skip count. That is the same fail-open
shape as the ``jq`` guard in ``tests/infra/test_guard_hooks.py``, and it is
handled the same way -- an assertion with an actionable message.

PyMuPDF ships in the ``[pdf]`` extra, installed by ``make test`` (Makefile)
and by CI's ``tests`` job (.github/workflows/ci.yml).
"""

from __future__ import annotations

import importlib
import pathlib
import tempfile
import unittest
from typing import Any

from core.pdf_forms import (
    FALLBACK_FONT_SIZE,
    _widget_index,
    fill_text_fields,
    set_checkbox,
    set_checkbox_xref,
    set_text_field,
    set_text_xref,
)

pymupdf: Any = None
try:
    pymupdf = importlib.import_module("pymupdf")
except ImportError:  # pragma: no cover - the assertion below reports this
    pass

# Synthetic per-field size table: callers own sizes now. One narrow-cell
# prefix (7pt); everything else falls back to the 9pt default.
SIZES = {"2.phone.": 7}


_MISSING_FITZ = (
    "PyMuPDF is not installed, so these round-trip tests cannot run. This is a "
    "failure rather than a skip: a skipped run reports green while exercising "
    "none of the real-document behaviour, which is the regression this suite "
    'exists to catch. Install it with `pip install -e ".[pdf]"` -- `make test` '
    "and CI both request the extra."
)


# The suppressions in the two builders below sit on PyMuPDF's write-only
# Widget attributes: they are read inside ``page.add_widget()``, so vulture
# sees a write with no read.
#
# Suppressed per line rather than through ``ignore_names``, which applies to
# the whole repository: a name listed there is never reported again anywhere,
# so a genuinely dead ``field_type`` or ``rect`` in unrelated code would go
# unseen. The per-line form keeps the exemption where the justification is.
#
# (Spelling the directive out in this comment would make ruff parse it as a
# real one and warn about the missing rule codes, so it is described instead.)
def _add_text(page, name: str, y: float, *, fontsize: int = 11) -> None:
    w = pymupdf.Widget()
    w.field_name = name
    w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT  # noqa
    w.rect = pymupdf.Rect(50, y, 300, y + 20)  # noqa
    w.field_value = ""
    w.text_fontsize = fontsize
    page.add_widget(w)


def _add_checkbox(page, name: str, y: float) -> None:
    w = pymupdf.Widget()
    w.field_name = name
    w.field_type = pymupdf.PDF_WIDGET_TYPE_CHECKBOX  # noqa
    w.rect = pymupdf.Rect(50, y, 65, y + 15)  # noqa
    w.field_value = False
    page.add_widget(w)


class PdfFormsRoundTripTests(unittest.TestCase):
    """Write through the helpers, then read the saved file back."""

    def setUp(self):
        self.assertIsNotNone(pymupdf, _MISSING_FITZ)
        self.doc = pymupdf.open()
        page = self.doc.new_page(width=400, height=400)
        _add_text(page, "applicant_name", 50)
        _add_text(page, "2.phone.area", 90)
        _add_checkbox(page, "agree", 130)
        self.addCleanup(self.doc.close)

    def _reopen(self):
        """Save to disk and reopen, returning {field_name: widget}."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = pathlib.Path(tmp.name, "form.pdf")
        self.doc.save(str(path))
        reopened = pymupdf.open(str(path))
        self.addCleanup(reopened.close)
        self._reopened = reopened
        return {
            w.field_name: w
            for pno in range(reopened.page_count)
            for w in (reopened[pno].widgets() or [])
        }

    def _as_of(self, widget) -> str:
        """The widget's /AS appearance state in the document just reopened."""
        return self._reopened.xref_get_key(widget.xref, "AS")[1]

    def _raw_v(self, widget) -> str:
        """The widget's /V exactly as stored, ``"null"`` when the key is absent.

        Read from the object rather than ``field_value``, whose rendering of an
        absent /V is a PyMuPDF choice: "" before 2.0, "Off" from 2.0 on.
        """
        return self._reopened.xref_get_key(widget.xref, "V")[1]

    def test_set_text_field_value_survives_save_and_reopen(self):
        self.assertEqual(set_text_field(self.doc, "applicant_name", "Ada Lovelace", sizes=SIZES), 1)
        widgets = self._reopen()
        self.assertEqual(widgets["applicant_name"].field_value, "Ada Lovelace")

    def test_unmatched_field_name_writes_nothing(self):
        # Zero is the documented signal that a template field was renamed.
        self.assertEqual(set_text_field(self.doc, "no_such_field", "x", sizes=SIZES), 0)
        widgets = self._reopen()
        self.assertEqual(widgets["applicant_name"].field_value, "")

    def test_narrow_field_gets_the_smaller_font_size(self):
        # The caller's size table maps the phone-part prefix to 7pt and wide
        # fields fall back to 9pt. Assert the sizes actually stored in the
        # file, not just the ones the helper computed.
        #
        # Both expectations are literals, deliberately. An earlier revision
        # used assertNotEqual(..., 7) for the wide field, which passes for any
        # size that is not 7 -- changing the fallback to 22pt left the suite
        # green. Importing the constants instead does not fix that: the test
        # and the code would move together, so the assertion would restate the
        # implementation rather than pin the contract. Verified by mutation --
        # 9 -> 22 now fails this test.
        set_text_field(self.doc, "2.phone.area", "604", sizes=SIZES)
        set_text_field(self.doc, "applicant_name", "Ada Lovelace", sizes=SIZES)
        widgets = self._reopen()
        self.assertEqual(widgets["2.phone.area"].text_fontsize, 7)
        self.assertEqual(widgets["applicant_name"].text_fontsize, 9)

    def test_the_constants_still_match_the_sizes_pinned_above(self):
        # The literals above are the contract; these are the knobs. If someone
        # deliberately changes a size, this fails alongside the round-trip test
        # and points at the decision rather than at a mysterious 9.
        self.assertEqual(SIZES["2.phone."], 7)
        self.assertEqual(FALLBACK_FONT_SIZE, 9)

    def test_fill_text_fields_writes_every_named_field(self):
        counts = fill_text_fields(
            self.doc,
            {"applicant_name": "Grace Hopper", "2.phone.area": "250"},
            sizes=SIZES,
        )
        self.assertEqual(counts, {"applicant_name": 1, "2.phone.area": 1})
        widgets = self._reopen()
        self.assertEqual(widgets["applicant_name"].field_value, "Grace Hopper")
        self.assertEqual(widgets["2.phone.area"].field_value, "250")

    def test_fill_text_fields_raises_on_a_missing_field(self):
        with self.assertRaises(KeyError) as ctx:
            fill_text_fields(self.doc, {"applicant_name": "ok", "ghost": "x"}, sizes=SIZES)
        self.assertIn("ghost", str(ctx.exception))

    def test_require_all_false_writes_what_it_can(self):
        # The companion stub suite covers this branch; the round-trip did not,
        # so `fill_text_fields(..., require_all=False)` was the one public
        # path with no real-document coverage. The matched field must still
        # reach the file -- a tolerant call is not a silent no-op.
        counts = fill_text_fields(
            self.doc,
            {"applicant_name": "Katherine Johnson", "ghost": "x"},
            sizes=SIZES,
            require_all=False,
        )
        self.assertEqual(counts, {"applicant_name": 1, "ghost": 0})
        self.assertEqual(self._reopen()["applicant_name"].field_value, "Katherine Johnson")

    def test_pdf_syntax_in_a_value_survives_the_round_trip(self):
        # pdf_string escapes parens and backslashes so the written /V parses.
        # The stub suite asserts the escaped form -- "(Smith \\(Jr)" -- which
        # cannot show that a reader gives back the original. Only a real parse
        # can, and a wrong escape here corrupts the value or raises
        # FzErrorSyntax when the file is opened.
        #
        # The last three carry a backslash AND a paren. Escaping in the wrong
        # order -- parens before backslashes -- doubles the backslash that
        # escaping the paren just introduced. A paren-only value already
        # detects that inversion, so these are not the only cases that can;
        # what they add is the interleaving a real surname produces, where a
        # backslash sits immediately before a paren and each escape has to
        # survive the other. `\(` is the minimal such value.
        for value in (
            "Smith (Jr",
            "un)balanced",
            r"back\slash",
            "(balanced)",
            r"back\(slash",
            r"a\b(c)d\e",
            "\\(",
        ):
            with self.subTest(value=value):
                doc = pymupdf.open()
                page = doc.new_page(width=300, height=120)
                _add_text(page, "lastName", 20)
                self.addCleanup(doc.close)
                set_text_field(doc, "lastName", value, sizes=SIZES)
                with tempfile.TemporaryDirectory() as td:
                    path = pathlib.Path(td, "escaped.pdf")
                    doc.save(str(path))
                    reopened = pymupdf.open(str(path))
                    got = [
                        w.field_value
                        for pno in range(reopened.page_count)
                        for w in (reopened[pno].widgets() or [])
                    ]
                    reopened.close()
                self.assertEqual(got, [value])

    def test_checkbox_ticks_through_a_real_document(self):
        self.assertEqual(set_checkbox(self.doc, "agree", "Yes"), 1)
        widget = self._reopen()["agree"]
        self.assertEqual(widget.field_value, "Yes")
        # /AS is asserted alongside /V because the two can disagree: writing
        # the value alone leaves the appearance state at /Off, which renders
        # as an empty box while reporting "Yes".
        self.assertEqual(self._as_of(widget), "/Yes")

    def test_checkbox_cleared_with_none_has_no_value(self):
        # set_checkbox writes ``V = null`` for the off state, so a cleared box
        # has no /V in the saved file. The box is ticked and read back as /Yes
        # first, so "null" afterwards proves the clear was written rather than
        # the widget never having had a value -- an untouched widget is no
        # control here, because PyMuPDF 2.0's add_widget stores no /V either
        # (1.x stored /Off). This asserts on the stored object, not
        # field_value: 2.0 reports an absent /V as "Off" where 1.x said "".
        # The stub suite cannot see this, because it asserts on the literal
        # "null" handed to xref_set_key rather than on the saved file.
        set_checkbox(self.doc, "agree", "Yes")
        self.assertEqual(self._raw_v(self._reopen()["agree"]), "/Yes")
        self.assertEqual(set_checkbox(self.doc, "agree", None), 1)
        widget = self._reopen()["agree"]
        self.assertEqual(self._raw_v(widget), "null")
        self.assertEqual(self._as_of(widget), "/Off")


class CheckboxSiblingPairTests(unittest.TestCase):
    """A Yes/No pair sharing one field name, distinguished by on-state.

    This is the helper's real contract and the reason it writes each widget's
    xref individually: setting the *field* would tick both boxes at once.
    A single-widget test cannot show that, because there is no sibling to
    leave alone.

    Building the pair takes a detour. ``page.add_widget`` gives every checkbox
    the on-state ``Yes``, so the second widget's ``/AP /N`` dictionary is
    rewritten to key its on-appearance under ``No``. Renaming by writing
    ``AP/N/No`` and nulling ``AP/N/Yes`` is NOT enough -- the nulled key stays
    in the dictionary, ``_on_states`` still reports ``Yes`` first, and both
    widgets tick. The whole sub-dictionary has to be replaced.
    """

    def setUp(self):
        self.assertIsNotNone(pymupdf, _MISSING_FITZ)
        self.doc = pymupdf.open()
        page = self.doc.new_page(width=300, height=300)
        for i in range(2):
            _add_checkbox(page, "other_plan", 20 + i * 40)
        self.addCleanup(self.doc.close)

        self.xrefs = [
            w.xref for pno in range(self.doc.page_count) for w in (self.doc[pno].widgets() or [])
        ]
        _kind, val = self.doc.xref_get_key(self.xrefs[1], "AP/N")
        self.doc.xref_set_key(self.xrefs[1], "AP/N", val.replace("/Yes ", "/No "))

    def _values(self):
        """Reopen and return {xref: (stored /V, appearance_state)}.

        Both halves matter. ``/V`` is what a reader reports; ``/AS`` is the
        appearance state a *viewer* renders. They can disagree: writing ``/V``
        alone yields a widget that reports "Yes" while still drawing the Off
        appearance -- a box that is ticked in the data and blank on the page.
        Asserting only ``/V`` cannot see that, so both are returned.

        ``/V`` is read raw (``"null"`` when absent), not via ``field_value``,
        whose rendering of an absent /V changed in PyMuPDF 2.0.
        """
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = pathlib.Path(tmp.name, "pair.pdf")
        self.doc.save(str(path))
        reopened = pymupdf.open(str(path))
        self.addCleanup(reopened.close)
        return {
            w.xref: (
                reopened.xref_get_key(w.xref, "V")[1],
                reopened.xref_get_key(w.xref, "AS")[1],
            )
            for pno in range(reopened.page_count)
            for w in (reopened[pno].widgets() or [])
        }

    def test_the_fixture_really_builds_two_distinct_on_states(self):
        # Without this the pair tests could pass against two identical Yes
        # widgets, asserting nothing about sibling handling.
        states = [s for _n, _x, _t, s in _widget_index(self.doc)]
        self.assertEqual(states, [["Yes"], ["No"]])

    def test_ticking_yes_clears_the_no_sibling(self):
        self.assertEqual(set_checkbox(self.doc, "other_plan", "Yes"), 2)
        values = self._values()
        # The sibling was written off: /V null, /AS /Off. An untouched sibling
        # can look the same under PyMuPDF 2.0 (no /V), so the proof that a
        # clear is *written* lives in test_clearing_the_field_leaves_neither_ticked,
        # which ticks first.
        self.assertEqual(values[self.xrefs[0]], ("/Yes", "/Yes"))
        self.assertEqual(values[self.xrefs[1]], ("null", "/Off"))

    def test_ticking_no_clears_the_yes_sibling(self):
        # The mirror image: whichever widget owns the requested on-state wins,
        # so a helper that keyed off widget order rather than on-state would
        # pass the test above and fail this one.
        self.assertEqual(set_checkbox(self.doc, "other_plan", "No"), 2)
        values = self._values()
        self.assertEqual(values[self.xrefs[0]], ("null", "/Off"))
        self.assertEqual(values[self.xrefs[1]], ("/No", "/No"))

    def test_clearing_the_field_leaves_neither_ticked(self):
        set_checkbox(self.doc, "other_plan", "Yes")
        self.assertEqual(set_checkbox(self.doc, "other_plan", None), 2)
        self.assertEqual(set(self._values().values()), {("null", "/Off")})


class XrefWriterRoundTripTests(unittest.TestCase):
    """set_text_xref / set_checkbox_xref write raw keys that survive save+reopen."""

    def setUp(self):
        self.assertIsNotNone(pymupdf, _MISSING_FITZ)
        self.doc = pymupdf.open()
        page = self.doc.new_page(width=300, height=200)
        _add_text(page, "name", 20)
        _add_checkbox(page, "agree", 60)
        self.addCleanup(self.doc.close)
        self.xref = {w.field_name: w.xref for w in self.doc[0].widgets()}

    def _reopen(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = pathlib.Path(tmp.name, "x.pdf")
        self.doc.save(str(path), garbage=0)
        reopened = pymupdf.open(str(path))
        self.addCleanup(reopened.close)
        return reopened

    def test_text_xref_writes_parenthesized_da_and_value(self):
        set_text_xref(self.doc, self.xref["name"], r"a\(b", 7)
        doc = self._reopen()
        kind, da = doc.xref_get_key(self.xref["name"], "DA")
        self.assertEqual(kind, "string")
        self.assertIn("7 Tf", da)
        self.assertEqual(doc.xref_get_key(self.xref["name"], "AP")[0], "null")
        self.assertEqual(
            [w.field_value for w in doc[0].widgets() if w.field_name == "name"], [r"a\(b"]
        )

    def test_checkbox_xref_ticks_and_clears(self):
        set_checkbox_xref(self.doc, self.xref["agree"], "Yes")
        doc = self._reopen()
        self.assertEqual(doc.xref_get_key(self.xref["agree"], "AS")[1], "/Yes")
        self.assertEqual(doc.xref_get_key(self.xref["agree"], "V")[1], "/Yes")
        set_checkbox_xref(self.doc, self.xref["agree"], None)
        doc = self._reopen()
        self.assertEqual(doc.xref_get_key(self.xref["agree"], "AS")[1], "/Off")
        self.assertEqual(doc.xref_get_key(self.xref["agree"], "V")[1], "null")


if __name__ == "__main__":
    unittest.main()
