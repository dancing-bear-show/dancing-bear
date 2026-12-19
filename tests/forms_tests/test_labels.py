"""labels.py (B.2): on-state names are never trusted; labels bind by whole-word proximity."""

from __future__ import annotations

import unittest

import pymupdf

from forms.inspect import FieldInfo, list_fields
from forms.labels import label_for, nearby_words, resolve_labels
from tests.forms_tests.fixtures_case import FormsCase, run_forms
from tests.forms_tests.fixtures_pdf import build_ambiguous_label_pdf
from tests.forms_tests.fixtures_read import read_widgets, widget_near_word


def infos_named(path, *names: str) -> list[FieldInfo]:
    return [i for i in list_fields(path) if i.name in names]


class TestLabelFor(FormsCase):
    def test_swapped_widgets_read_the_opposite_printed_label(self):
        fx = self.fixture("swapped")
        by_state = {i.on_states: i for i in list_fields(fx.pdf)}
        with pymupdf.open(str(fx.pdf)) as doc:
            self.assertEqual(label_for(doc[0], by_state[("Yes",)]), "no")
            self.assertEqual(label_for(doc[0], by_state[("No",)]), "yes")

    def test_nearby_words_are_nearest_first_and_normalised(self):
        fx = self.fixture("shared")
        info = infos_named(fx.pdf, "yn_no")[0]
        with pymupdf.open(str(fx.pdf)) as doc:
            words = nearby_words(doc[0], pymupdf.Rect(*info.rect))
        self.assertEqual(words[0][0], "no")
        distances = [d for _, d in words]
        self.assertEqual(distances, sorted(distances))

    def test_a_far_away_word_is_not_returned(self):
        fx = self.fixture("shared")
        info = infos_named(fx.pdf, "yn_yes")[0]
        with pymupdf.open(str(fx.pdf)) as doc:
            labels = [w for w, _ in nearby_words(doc[0], pymupdf.Rect(*info.rect), radius=40.0)]
        self.assertNotIn("not", labels)


class TestResolveLabels(FormsCase):
    def resolve(self, name: str, candidates: dict[str, list[str]], labels: dict[str, str]):
        fx = self.fixture(name)
        infos = {n: infos_named(fx.pdf, *names) for n, names in candidates.items()}
        with pymupdf.open(str(fx.pdf)) as doc:
            return resolve_labels(doc, infos, labels), fx

    def test_swapped_pair_binds_by_label_not_on_state(self):
        (bindings, findings), _ = self.resolve(
            "swapped",
            {"consent.yes": ["consent", "consent"], "consent.no": ["consent", "consent"]},
            {"consent.yes": "Yes", "consent.no": "No"},
        )
        by_key = {b.key: b for b in bindings}
        self.assertEqual(by_key["consent.yes"].info.on_states, ("No",))
        self.assertEqual(by_key["consent.no"].info.on_states, ("Yes",))
        self.assertNotEqual(by_key["consent.yes"].info.xref, by_key["consent.no"].info.xref)
        self.assertEqual(sorted(f.code for f in findings), ["I_LABEL_MAP", "I_LABEL_MAP"])

    def test_one_span_holding_both_labels_resolves_each_to_its_own_widget(self):
        (bindings, findings), _ = self.resolve(
            "shared",
            {"agree.yes": ["yn_yes", "yn_no"], "agree.no": ["yn_yes", "yn_no"]},
            {"agree.yes": "Yes", "agree.no": "No"},
        )
        by_key = {b.key: b.info.name for b in bindings}
        self.assertEqual(by_key, {"agree.yes": "yn_yes", "agree.no": "yn_no"})
        self.assertEqual([f.level for f in findings], ["info", "info"])

    def test_no_does_not_match_not(self):
        (bindings, findings), _ = self.resolve(
            "shared", {"x.no": ["yn_yes", "third_box"]}, {"x.no": "No"}
        )
        self.assertIsNone(bindings[0].info)
        self.assertEqual([f.code for f in findings], ["E_LABEL_NOT_FOUND"])

    def test_not_matches_not(self):
        (bindings, findings), _ = self.resolve(
            "shared", {"x.not": ["yn_yes", "third_box"]}, {"x.not": "Not"}
        )
        self.assertEqual(bindings[0].info.name, "third_box")
        self.assertEqual([f.code for f in findings], ["I_LABEL_MAP"])

    def test_case_and_surrounding_punctuation_are_ignored(self):
        for label in ("YES", "yes:", "(Yes)", "Yes."):
            with self.subTest(label=label):
                (bindings, _), _ = self.resolve("shared", {"k": ["yn_yes", "yn_no"]}, {"k": label})
                self.assertEqual(bindings[0].info.name, "yn_yes")
                self.assertEqual(bindings[0].label, "yes")

    def test_a_substring_is_not_a_match(self):
        (bindings, findings), _ = self.resolve("shared", {"k": ["yn_yes", "yn_no"]}, {"k": "Ye"})
        self.assertIsNone(bindings[0].info)
        self.assertEqual([f.code for f in findings], ["E_LABEL_NOT_FOUND"])

    def test_two_keys_with_one_label_cannot_share_a_widget(self):
        (_, findings), _ = self.resolve(
            "shared",
            {"a": ["yn_yes", "yn_no"], "b": ["yn_yes", "yn_no"]},
            {"a": "Yes", "b": "Yes"},
        )
        self.assertIn("E_LABEL_AMBIGUOUS", [f.code for f in findings])

    def test_one_label_nearest_two_widgets_is_ambiguous(self):
        path = self.fixture("zero").root / "maybe.pdf"
        build_ambiguous_label_pdf(path)
        with pymupdf.open(str(path)) as doc:
            candidates = {"m": list_fields(path)}
            bindings, findings = resolve_labels(doc, candidates, {"m": "Maybe"})
        self.assertIsNone(bindings[0].info)
        self.assertEqual([f.code for f in findings], ["E_LABEL_AMBIGUOUS"])

    def test_option_fixture_binds_each_label_to_its_checkbox(self):
        (bindings, _), _ = self.resolve(
            "option",
            {
                "d.mail": ["opt_mail", "opt_pickup", "opt_courier"],
                "d.courier": ["opt_mail", "opt_pickup", "opt_courier"],
            },
            {"d.mail": "Mail", "d.courier": "Courier"},
        )
        self.assertEqual(
            {b.key: b.info.name for b in bindings},
            {"d.mail": "opt_mail", "d.courier": "opt_courier"},
        )


class TestBuildSelectsByLabel(FormsCase):
    """End to end: the ticked widget is the one printed next to the chosen label."""

    def choose(self, value: str):
        fx = self.fixture("swapped", consent=value)
        result = self.build(fx)
        self.assertEqual(result.rc, 0, result.out)
        return fx

    def test_choosing_yes_ticks_the_widget_printed_beside_yes(self):
        fx = self.choose("yes")
        beside_yes = widget_near_word(fx.out(), "Yes")
        beside_no = widget_near_word(fx.out(), "No")
        # the widget beside "Yes" carries on-state name "No": a name-trusting engine would tick the other one
        self.assertEqual(beside_yes.state, "No")
        self.assertEqual(beside_no.state, "Off")

    def test_choosing_no_ticks_the_widget_printed_beside_no(self):
        fx = self.choose("no")
        self.assertEqual(widget_near_word(fx.out(), "No").state, "Yes")
        self.assertEqual(widget_near_word(fx.out(), "Yes").state, "Off")

    def test_exactly_one_widget_of_the_group_is_ticked(self):
        fx = self.choose("yes")
        ticked = [w for w in read_widgets(fx.out()) if w.state not in ("Off", "")]
        self.assertEqual(len(ticked), 1)

    def test_single_span_labels_build_to_the_right_checkbox(self):
        fx = self.fixture("shared", agree="no")
        self.assertEqual(self.build(fx).rc, 0)
        states = {w.name: w.state for w in read_widgets(fx.out())}
        self.assertNotEqual(states["yn_no"], "Off")
        self.assertEqual(states["yn_yes"], "Off")
        self.assertEqual(states["third_box"], "Off")

    def test_disagreeing_on_refuses_the_build_and_writes_nothing(self):
        fx = self.fixture("swapped")
        text = fx.spec.read_text(encoding="utf-8").replace(
            '"yes": {label: "Yes"}', '"yes": {label: "Yes", on: "Yes"}'
        )
        fx.spec.write_text(text, encoding="utf-8")
        result = self.build(fx)
        self.assertEqual(result.rc, 1)
        self.assertIn("E_KIND_MISMATCH", result.codes())
        self.assertFalse(fx.out().exists())

    def test_cli_preflight_prints_the_label_map(self):
        fx = self.fixture("swapped")
        text = run_forms("preflight", str(fx.spec)).out
        self.assertEqual(text.count("INFO I_LABEL_MAP"), 2)


if __name__ == "__main__":
    unittest.main()
