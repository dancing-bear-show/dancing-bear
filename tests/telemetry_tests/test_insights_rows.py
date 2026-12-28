"""Tests for telemetry.insights row builders: repo_key, annotate_sessions,
blame_rows, tip_rows and compare_rows."""

from __future__ import annotations

import unittest
from datetime import timedelta

from telemetry.classify import ClassifyEngine
from telemetry.insights import (
    MISSING_KEY,
    BlameRow,
    CompareRow,
    TipRow,
    annotate_sessions,
    blame_rows,
    compare_rows,
    repo_key,
    tip_rows,
)
from telemetry.models import SessionEvent
from telemetry.tips import TipsEngine
from tests.telemetry_tests.insights_helpers import (
    DAYS,
    MAIN_PATH,
    SINCE,
    api_evt,
    by_key,
    grep_evt,
    session,
    tool_evt,
)
from tests.telemetry_tests.shared_fixtures import BASH_RULES
from tests.telemetry_tests.test_transcript_billed_sessions import NOW


class TestRepoKey(unittest.TestCase):
    def test_worktree_path_folds_into_parent_repo(self):
        self.assertEqual(repo_key("/Users/me/project//claude/worktrees/wt1"), MAIN_PATH)

    def test_plain_path_is_unchanged(self):
        self.assertEqual(repo_key(MAIN_PATH), MAIN_PATH)


class TestAnnotateSessions(unittest.TestCase):
    RULES = {
        "avoidable": {
            "redundant-read": {"enabled": True, "window_seconds": 60, "lookback_events": 1}
        }
    }

    def _read(self, secs: int) -> SessionEvent:
        evt = tool_evt("Read", {"file_path": "/a"})
        evt.timestamp = NOW - timedelta(hours=1) + timedelta(seconds=secs)
        return evt

    def _api(self, secs: int) -> SessionEvent:
        evt = api_evt()
        evt.timestamp = NOW - timedelta(hours=1) + timedelta(seconds=secs)
        return evt

    def test_classifies_on_full_events_including_deduped_api_request(self):
        first, between, second = self._read(0), self._api(10), self._read(20)
        sess = session([first, between, second], billed=[first, second])
        annotate_sessions([sess], self.RULES)
        # The api_request sits inside the 1-event lookback, as in `telemetry summary`.
        reference = [self._read(0), self._api(10), self._read(20)]
        ClassifyEngine(self.RULES).classify(reference)
        self.assertEqual(second.classification, reference[2].classification)
        self.assertNotEqual(second.classification, "avoidable")

    def test_without_intervening_event_second_read_is_redundant(self):
        first, second = self._read(0), self._read(20)
        sess = session([first, second])
        annotate_sessions([sess], self.RULES)
        self.assertEqual(second.classification, "avoidable")
        self.assertEqual(second.waste_reason, "redundant-read")

    def test_annotations_are_visible_through_billed_events(self):
        grep = grep_evt()
        sess = session([grep, api_evt()], billed=[grep])
        annotate_sessions([sess], BASH_RULES)
        self.assertEqual(sess.billed_events[0].classification, "avoidable")
        self.assertEqual(sess.events[0].blame_target.level, "session")


class TestBlameRows(unittest.TestCase):
    def test_by_tool_aggregates_calls_cost_and_waste(self):
        events = [
            grep_evt(cost=0.3),
            tool_evt("Bash", {"command": "pytest"}, cost=0.1),
            tool_evt("Read", {"file_path": "/a"}, cost=0.2),
            tool_evt("", None, cost=0.05),
        ]
        rows = blame_rows([session(events)], BASH_RULES, "tool", SINCE)
        self.assertEqual([r.key for r in rows], ["Bash", "Read", MISSING_KEY])
        bash = by_key(rows)["Bash"]
        self.assertIsInstance(bash, BlameRow)
        self.assertEqual((bash.calls, bash.avoidable_calls, bash.review_calls), (2, 1, 0))
        self.assertAlmostEqual(bash.cost, 0.4)
        self.assertAlmostEqual(bash.avoidable_cost, 0.3)
        self.assertAlmostEqual(bash.review_cost, 0.0)

    def test_pre_window_tool_use_is_excluded(self):
        events = [
            tool_evt("Read", {"file_path": "/a"}, age=timedelta(days=1)),
            tool_evt("Edit", {"file_path": "/a"}, age=timedelta(days=30)),
        ]
        rows = blame_rows([session(events)], BASH_RULES, "tool", SINCE)
        self.assertEqual([r.key for r in rows], ["Read"])
        wider = blame_rows([session(events)], BASH_RULES, "tool", NOW - timedelta(days=60))
        self.assertEqual({r.key for r in wider}, {"Read", "Edit"})

    def test_events_that_are_not_billed_are_not_counted(self):
        billed = tool_evt("Read", {"file_path": "/a"})
        duplicate = tool_evt("Read", {"file_path": "/a"})
        rows = blame_rows(
            [session([billed, duplicate], billed=[billed])], BASH_RULES, "tool", SINCE
        )
        self.assertEqual(by_key(rows)["Read"].calls, 1)

    def test_by_repo_folds_worktrees_into_parent_repo(self):
        sessions = [
            session([tool_evt("Read", {"file_path": "/a"}, session_id="a")], session_id="a"),
            session(
                [tool_evt("Read", {"file_path": "/a"}, session_id="b")],
                project_path=f"{MAIN_PATH}//claude/worktrees/wt1",
                session_id="b",
            ),
            session(
                [tool_evt("Read", {"file_path": "/a"}, session_id="c")],
                project_path=f"{MAIN_PATH}//claude/worktrees/wt2",
                session_id="c",
            ),
            session(
                [tool_evt("Read", {"file_path": "/a"}, session_id="d")],
                project_path="/Users/me/other",
                session_id="d",
            ),
        ]
        rows = by_key(blame_rows(sessions, BASH_RULES, "repo", SINCE))
        self.assertEqual(set(rows), {MAIN_PATH, "/Users/me/other"})
        self.assertEqual(rows[MAIN_PATH].calls, 3)
        self.assertEqual(rows["/Users/me/other"].calls, 1)

    def test_by_workflow_attributes_to_latest_named_workflow(self):
        events = [
            tool_evt("Read", {"file_path": "/a"}),
            tool_evt("Skill", {"skill": "workflow", "args": "--workflow a.yaml"}),
            tool_evt("Read", {"file_path": "/b"}),
            tool_evt("Bash", {"command": "ls -la"}),
            tool_evt("Bash", {"command": "./bin/workflow run workflows/b.yaml"}),
            tool_evt("Read", {"file_path": "/c"}),
        ]
        other = session([tool_evt("Read", {"file_path": "/z"}, session_id="s2")], session_id="s2")
        rows = by_key(blame_rows([session(events), other], BASH_RULES, "workflow", SINCE))
        self.assertEqual({k: r.calls for k, r in rows.items()}, {MISSING_KEY: 2, "a": 3, "b": 2})

    def test_by_workflow_without_any_name_is_all_missing_key(self):
        rows = blame_rows(
            [session([tool_evt("Read", {"file_path": "/a"})])], BASH_RULES, "workflow", SINCE
        )
        self.assertEqual([r.key for r in rows], [MISSING_KEY])

    def test_unknown_dimension_raises_value_error(self):
        with self.assertRaises(ValueError):
            blame_rows([session([tool_evt("Read")])], BASH_RULES, "model", SINCE)

    def test_no_sessions_gives_no_rows(self):
        self.assertEqual(blame_rows([], BASH_RULES, "tool", SINCE), [])


class TestTipRows(unittest.TestCase):
    def _events(self) -> list[SessionEvent]:
        return [
            grep_evt(cost=0.2),
            grep_evt(cost=0.2),
            grep_evt(cost=0.2),
            tool_evt("Bash", {"command": "cat README.md"}, cost=0.1),
        ]

    def test_tips_are_produced_after_annotation(self):
        rows = tip_rows([session(self._events())], BASH_RULES, SINCE, 5)
        self.assertEqual([r.waste_reason for r in rows], ["bash-as-grep", "bash-as-cat"])
        top = rows[0]
        self.assertIsInstance(top, TipRow)
        self.assertEqual(
            (top.severity, top.count, top.level, top.name), ("avoidable", 3, "session", "session")
        )
        self.assertAlmostEqual(top.cost_impact, 0.6)
        self.assertIn("bash-as-grep", top.message)
        self.assertTrue(top.fix_hint)

    def test_engine_alone_returns_nothing_without_annotation(self):
        events = self._events()
        self.assertEqual(TipsEngine(BASH_RULES).generate(events, max_tips=5), [])
        self.assertNotEqual(tip_rows([session(events)], BASH_RULES, SINCE, 5), [])

    def test_clean_events_give_no_tips(self):
        events = [tool_evt("Edit", {"file_path": "/a"}), tool_evt("Bash", {"command": "pytest"})]
        self.assertEqual(tip_rows([session(events)], BASH_RULES, SINCE, 5), [])

    def test_limit_caps_rows_keeping_highest_cost(self):
        rows = tip_rows([session(self._events())], BASH_RULES, SINCE, 1)
        self.assertEqual([r.waste_reason for r in rows], ["bash-as-grep"])

    def test_pre_window_events_are_excluded(self):
        events = [*self._events(), grep_evt(cost=5.0, age=timedelta(days=30))]
        top = tip_rows([session(events)], BASH_RULES, SINCE, 5)[0]
        self.assertEqual(top.count, 3)
        self.assertAlmostEqual(top.cost_impact, 0.6)

    def test_skill_in_effect_becomes_blame_level_and_name(self):
        events = [tool_evt("Skill", {"skill": "s2s:onboarding"}), grep_evt(cost=0.2)]
        [row] = tip_rows([session(events)], BASH_RULES, SINCE, 5)
        self.assertEqual((row.level, row.name), ("skill", "s2s:onboarding"))


class TestCompareRows(unittest.TestCase):
    def test_period_rows_split_on_event_timestamps(self):
        events = [
            api_evt(cost=1.0, age=timedelta(days=10), input_tokens=100),
            api_evt(cost=2.0, age=timedelta(days=1), input_tokens=300),
            api_evt(cost=9.0, age=timedelta(days=20), input_tokens=900),
        ]
        rows = compare_rows([session(events)], "period", NOW, DAYS)
        self.assertEqual([r.key for r in rows], ["previous", "current", "delta"])
        self.assertIsInstance(rows[0], CompareRow)
        prev, cur, delta = rows
        self.assertEqual((prev.calls, cur.calls, delta.calls), (1, 1, 0))
        self.assertEqual((prev.input_tokens, cur.input_tokens, delta.input_tokens), (100, 300, 200))
        self.assertAlmostEqual(delta.cost, 1.0)
        self.assertEqual(cur.cache_read_tokens, 5)
        self.assertEqual(cur.cache_creation_tokens, 2)
        self.assertEqual(cur.output_tokens, 10)

    def test_period_counts_events_of_session_that_started_before_window(self):
        events = [
            api_evt(cost=1.0, age=timedelta(days=20)),
            api_evt(cost=1.0, age=timedelta(days=10)),
            api_evt(cost=1.0, age=timedelta(days=1)),
        ]
        rows = by_key(compare_rows([session(events)], "period", NOW, DAYS))
        self.assertEqual((rows["previous"].calls, rows["current"].calls), (1, 1))

    def test_period_ignores_unbilled_copies_and_tool_events(self):
        billed, duplicate = api_evt(cost=1.0), api_evt(cost=1.0)
        tool = tool_evt("Read", {"file_path": "/a"}, cost=0.5)
        rows = by_key(
            compare_rows(
                [session([billed, duplicate, tool], billed=[billed, tool])], "period", NOW, DAYS
            )
        )
        self.assertEqual(rows["current"].calls, 1)
        self.assertAlmostEqual(rows["current"].cost, 1.0)

    def test_model_rows_sum_per_model_sorted_by_cost(self):
        events = [
            api_evt(cost=1.0, model="claude-haiku-4-5"),
            api_evt(cost=3.0, model="claude-opus-4-1"),
            api_evt(cost=1.5, model="claude-haiku-4-5"),
            api_evt(cost=99.0, model="claude-opus-4-1", age=timedelta(days=8)),
        ]
        rows = compare_rows([session(events)], "model", NOW, DAYS)
        self.assertEqual([r.key for r in rows], ["claude-opus-4-1", "claude-haiku-4-5"])
        self.assertAlmostEqual(rows[0].cost, 3.0)
        self.assertEqual(rows[1].calls, 2)
        self.assertAlmostEqual(rows[1].cost, 2.5)

    def test_empty_model_is_labelled_with_missing_key(self):
        rows = compare_rows([session([api_evt(model=""), api_evt(model=None)])], "model", NOW, DAYS)
        self.assertEqual([(r.key, r.calls) for r in rows], [(MISSING_KEY, 2)])

    def test_unknown_dimension_raises_value_error(self):
        with self.assertRaises(ValueError):
            compare_rows([session([api_evt()])], "tool", NOW, DAYS)

    def test_model_with_no_sessions_gives_no_rows(self):
        self.assertEqual(compare_rows([], "model", NOW, DAYS), [])


if __name__ == "__main__":
    unittest.main()
