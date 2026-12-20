"""review-fix-threads prompts: unlinked-finding triage and thread output checks.

Four read-through reviews of this workflow missed what one live run found.
These render the real YAML through the engine, as an agent would receive it,
and pin the defects that run exposed in the prose no unit test otherwise
reaches.
"""

from __future__ import annotations

import json
import tempfile
import unittest

from tests.workflow_tests.review_fix_threads_prompts_helpers import (
    _ROOT,
    _WORKFLOW,
    _flat,
    _prompts,
)
from workflow.compiler import compile_workflow
from workflow.models import OutputCheck
from workflow.output_checks import run_output_checks
from workflow.parser import parse_workflow


class TestUnlinkedFindingTriageAndDispatchRules(unittest.TestCase):
    """PR #443 review threads PRRT_kwDOQr1kjM6nUv2O / PRRT_kwDOQr1kjM6nUv2h:
    no rendered-prompt regression checks pinned the unlinked-finding rules —
    stale exclusion, independent repeat_of judgement (including the
    previously_missed-without-repeat_of case a drifted-line merge produces),
    and dispatch/report reading confirmed ids only."""

    def setUp(self) -> None:
        self.triage_prompt = _flat(_prompts()["triage-threads"])
        self.dispatch_prompt = _flat(_prompts()["fix-dispatch"])
        self.report_prompt = _flat(_prompts()["report"])

    def test_stale_current_false_findings_are_not_dispatched(self) -> None:
        # (a) current: false -> stale_unlinked reporting, never dispatch.
        self.assertIn('"current": false', self.triage_prompt)
        self.assertIn("stale_unlinked", self.triage_prompt)
        self.assertIn("Do NOT dispatch it", self.triage_prompt)

    def test_repeat_of_is_judged_per_prior_id_by_title_and_body(self) -> None:
        # (b) prior_same_path alone grants nothing; each id is compared by
        # its own title/body before it can enter repeat_of.
        self.assertIn(
            'compare ITS "title" and "body" against the current finding\'s '
            "own title and body. Judge each prior id independently",
            self.triage_prompt,
        )
        self.assertIn(
            "only shows that an earlier finding cited the SAME FILE",
            self.triage_prompt,
        )
        # Positive rule: a same-concern prior IS recorded.
        self.assertIn(
            'record its id in this triage entry\'s "repeat_of" list',
            self.triage_prompt,
        )
        self.assertIn('do NOT add it to "repeat_of"', self.triage_prompt)

    def test_own_previously_missed_keeps_weight_with_empty_repeat_of(self) -> None:
        # (c) the Uv2O fix: _merge_drifted folds an earlier same-title raise
        # into the current entry (previously_missed stays true) without
        # populating repeat_of. That must still carry full weight.
        self.assertIn(
            '"previously_missed" can be true here with "repeat_of" left empty',
            self.triage_prompt,
        )
        self.assertIn(
            'grant this finding the same "previously missed" weight '
            'regardless of what "repeat_of" ends up containing',
            self.triage_prompt,
        )

    def test_earlier_raise_embedding_reads_repeat_of_not_prior_same_path(self) -> None:
        # (d) fix-dispatch must source the "Earlier raise" context from the
        # triage-judged repeat_of list, not the raw prior_same_path list.
        self.assertIn(
            'When triage.json\'s "repeat_of" for this entry is non-empty, add '
            "one more synthetic comment per listed id",
            self.dispatch_prompt,
        )
        self.assertIn('Read "repeat_of", never "prior_same_path", here', self.dispatch_prompt)
        self.assertIn('prefixed "Earlier raise (<path>:<line>):"', self.dispatch_prompt)
        # Negative: the dispatch prose must never instruct sourcing the
        # embedded comment directly from prior_same_path.
        self.assertNotIn(
            'add one more synthetic comment per listed id in "prior_same_path"',
            self.dispatch_prompt,
        )

    def test_superseded_by_requires_repeat_of_not_shared_path_alone(self) -> None:
        # (e) report: "superseded by" only fires from a triage-confirmed
        # repeat_of match, and a rejected path is shown labelled, not
        # "null:<line>".
        self.assertIn('Say "superseded by <id>" ONLY when', self.report_prompt)
        self.assertIn(
            'triage.json records that current finding\'s "repeat_of" as containing this stale id',
            self.report_prompt,
        )
        self.assertIn("not merely a current finding sharing the same path", self.report_prompt)
        self.assertIn('never "null:<line>"', self.report_prompt)

    def test_both_path_and_path_rejected_null_falls_back_to_id(self) -> None:
        # (f) a bare "unlinked:<digest>" finding (no path line was present to
        # parse or reject) has neither "path" nor "path_rejected" to show.
        # triage-threads must classify it "context" instead of dispatching a
        # null path, and report must label its bare id rather than
        # assembling "null:<line>".
        self.assertIn(
            'A finding can also have BOTH "path" and "path_rejected" null',
            self.triage_prompt,
        )
        self.assertIn("this finding has nowhere to be dispatched", self.triage_prompt)
        self.assertIn('When BOTH "path" and "path_rejected" are null', self.report_prompt)
        self.assertIn('labelled "(path unavailable)"', self.report_prompt)

    def test_partial_parse_stale_guidance_in_triage_and_report(self) -> None:
        # (g) when review-overview.json status is "partial", current: false
        # only means the finding was not parsed — it may still be live.
        # Triage must check the raw body before calling it stale; report must
        # label each such entry "staleness indeterminate (partial parse)".
        self.assertIn(
            "partial",
            self.triage_prompt,
        )
        self.assertIn(
            "staleness indeterminate: partial parse",
            self.triage_prompt,
        )
        self.assertIn(
            "staleness indeterminate (partial parse)",
            self.report_prompt,
        )

    def test_partial_parse_raw_body_selected_by_review_id_not_timestamp(
        self,
    ) -> None:
        # PR #453 PRRT_kwDOQr1kjM6njurS: "review_bodies" holds every non-empty
        # review, bot or human, so selecting by latest "submitted_at" can pick
        # a later human review's text over the newest Copilot overview. Pin
        # the actual selection mechanism — by "review_id" matching
        # review-overview.json "newest"."review_id" — not just the output
        # label.
        self.assertIn(
            'Select the "review_bodies" entry whose "review_id" equals '
            'review-overview.json "newest"."review_id"',
            self.triage_prompt,
        )
        self.assertIn("never by timestamp", self.triage_prompt)
        self.assertIn("treat the finding as indeterminate", self.triage_prompt)
        # Negative: the prose must no longer instruct selecting by latest
        # submitted_at for this fallback.
        self.assertNotIn(
            'look in threads.json "review_bodies" for the entry with the '
            'latest "submitted_at" timestamp',
            self.triage_prompt,
        )

    def test_partial_parse_title_match_triages_like_current_and_records_id(
        self,
    ) -> None:
        # The title-match branch must triage the finding like a current one
        # AND give it a triage entry keyed by its original id, since the
        # report's re-confirmed/indeterminate split depends on that entry
        # existing.
        self.assertIn(
            "If the title is present in a non-resolved section, triage it like a current finding",
            self.triage_prompt,
        )
        self.assertIn(
            "give it the usual triage fields including this finding's "
            'original "id" from review-overview.json so the report can join '
            "on it",
            self.triage_prompt,
        )

    def test_report_splits_reconfirmed_from_indeterminate_stale_findings(
        self,
    ) -> None:
        # The report must not apply a blanket "indeterminate" label to every
        # stale id under a partial parse — a stale id triage re-confirmed
        # (its own triage.json entry) must report its real fix-results.json
        # outcome; only a stale id with no triage entry is indeterminate.
        self.assertIn("This id has its OWN entry in triage.json", self.report_prompt)
        self.assertIn("Report its actual outcome from fix-results-merged.json", self.report_prompt)
        self.assertIn('never "indeterminate"', self.report_prompt)
        self.assertIn("This id has NO entry in triage.json", self.report_prompt)
        self.assertIn("No live match was established, so label it", self.report_prompt)

    def test_section_aware_title_check_uses_enclosing_section(self) -> None:
        # PR #453 PRRT_kwDOQr1kjM6oLmgJ: the title search must determine
        # the enclosing section of each occurrence, not just whether the title
        # string appears anywhere in the raw body.
        self.assertIn(
            "enclosing section",
            self.triage_prompt,
        )
        self.assertIn(
            "nearest preceding",
            self.triage_prompt,
        )
        self.assertIn(
            "<summary><strong>NAME (N)</strong></summary>",
            self.triage_prompt,
        )

    def test_resolved_section_occurrence_is_not_dispatched(self) -> None:
        # A title found only under "Resolved since last review" must NOT be
        # treated as live and must not be dispatched.
        self.assertIn(
            'title occurrence that falls inside a "Resolved since last review" section is NOT live',
            self.triage_prompt,
        )
        self.assertIn(
            'If the title is found ONLY under "Resolved since last review"',
            self.triage_prompt,
        )
        self.assertIn(
            "do NOT dispatch it",
            self.triage_prompt,
        )
        self.assertIn(
            "resolved by the reviewer",
            self.report_prompt,
        )

    def test_report_labels_resolved_section_occurrence_separately(self) -> None:
        # When a title was found only inside "Resolved since last review",
        # the report must label it as resolved by the reviewer — not as
        # "fixed or re-raised" and not as "indeterminate".
        self.assertIn(
            "resolved by the reviewer (title found only in Resolved since last review section)",
            self.report_prompt,
        )

    def test_resolved_by_reviewer_field_in_triage_schema(self) -> None:
        # PR #455: triage.json must carry a top-level resolved_by_reviewer
        # list so the report can distinguish reviewer-resolved stale ids from
        # truly indeterminate ones without relying on unstructured notes.
        self.assertIn('"resolved_by_reviewer"', self.triage_prompt)
        # The field description must require triage-threads to populate it.
        self.assertIn("resolved_by_reviewer", self.triage_prompt)

    def test_report_keys_resolved_by_reviewer_on_list_membership(self) -> None:
        # PR #455: the report must check triage.json's resolved_by_reviewer
        # list for membership — not rely on an unstructured note — so the two
        # cases (reviewer-resolved vs indeterminate) are distinguishable.
        self.assertIn(
            '"resolved_by_reviewer" list',
            self.report_prompt,
        )
        # Negative case: indeterminate branch must also reference the same
        # field so it's clear the absence of membership drives that label.
        self.assertIn(
            "does NOT appear in",
            self.report_prompt,
        )


class TestTriageThreadsValidatesOutput(unittest.TestCase):
    """Compiled triage-threads stage must carry has_key:resolved_by_reviewer.

    PR #455: the prose description requires resolved_by_reviewer in triage.json
    but the artifact contract must be enforced by the engine, not only stated in
    comments. Verify that the compiled StageSpec carries the check so an agent
    that omits the key fails the stage.
    """

    def setUp(self) -> None:
        defn = parse_workflow(str(_WORKFLOW))
        manifest = compile_workflow(defn, project_root=_ROOT, trigger_params={"pr_number": "405"})
        self.stage = manifest.resolved_stages["triage-threads"]

    def test_triage_output_check_present(self) -> None:
        all_checks: list[str] = []
        for oc in self.stage.spec.validates_output:
            all_checks.extend(oc.checks)
        self.assertIn(
            "has_key:resolved_by_reviewer",
            all_checks,
            "triage-threads validates_output must include has_key:resolved_by_reviewer",
        )

    def test_engine_rejects_triage_missing_resolved_by_reviewer(self) -> None:
        # Behavioural: run the real output checker against a triage.json that
        # lacks resolved_by_reviewer — the has_key check must fail.
        with tempfile.TemporaryDirectory() as ws:
            import os

            os.makedirs(os.path.join(ws, "outputs"))
            triage_path = os.path.join(ws, "outputs", "triage.json")
            with open(triage_path, "w") as fh:
                json.dump({"threads": [], "counts": {}}, fh)
            results = run_output_checks(
                ws,
                [
                    OutputCheck(
                        path="outputs/triage.json",
                        checks=["has_key:resolved_by_reviewer"],
                    )
                ],
            )
            self.assertEqual(len(results), 1)
            self.assertFalse(
                results[0].passed,
                "has_key:resolved_by_reviewer must fail when key is absent",
            )

    def test_engine_accepts_triage_with_resolved_by_reviewer(self) -> None:
        # Behavioural: run the real output checker against a triage.json that
        # includes resolved_by_reviewer (empty list is valid) — must pass.
        with tempfile.TemporaryDirectory() as ws:
            import os

            os.makedirs(os.path.join(ws, "outputs"))
            triage_path = os.path.join(ws, "outputs", "triage.json")
            with open(triage_path, "w") as fh:
                json.dump({"threads": [], "counts": {}, "resolved_by_reviewer": []}, fh)
            results = run_output_checks(
                ws,
                [
                    OutputCheck(
                        path="outputs/triage.json",
                        checks=["has_key:resolved_by_reviewer"],
                    )
                ],
            )
            self.assertEqual(len(results), 1)
            self.assertTrue(
                results[0].passed,
                "has_key:resolved_by_reviewer must pass when key is present",
            )


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
