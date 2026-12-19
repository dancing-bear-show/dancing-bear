"""Tests for core.claude_review: splitting an ``@claude review`` comment.

The fixture is the real comment the Claude app posted on PR #516. Treated as
one issue comment it was triaged "context" and all six findings were missed.
"""

from __future__ import annotations

import unittest
from pathlib import Path
from typing import Any

from core.claude_review import (
    claude_finding_comments,
    is_claude_review,
    parse_claude_reviews,
    split_findings,
)
from core.copilot_overview import parse_overview
from core.github.mutations import mark_reply_to

FIXTURE = (Path(__file__).parent / "data" / "claude_review_pr516.md").read_text(encoding="utf-8")
BOLD_FIXTURE = (Path(__file__).parent / "data" / "claude_review_pr531_bold_numbered.md").read_text(
    encoding="utf-8"
)
SYNTHETIC_FIXTURE = (
    Path(__file__).parent / "data" / "claude_review_bold_numbered_synthetic.md"
).read_text(encoding="utf-8")
REPO_FILES = [
    "src/phone/layout_merge.py",
    "src/phone/layout_restore.py",
    "src/phone/cli/cmd_merge.py",
]


def _comment(
    body: str,
    *,
    author: str = "claude[bot]",
    kind: str = "bot",
    at: str = "2026-12-14T23:56:19Z",
    cid: int = 7718027986,
) -> dict[str, Any]:
    return {
        "thread_id": None,
        "source": "issue-comment",
        "author": author,
        "author_kind": kind,
        "comments": [
            {
                "author": author,
                "body": body,
                "created_at": at,
                "url": f"u/{cid}",
                "database_id": cid,
            }
        ],
    }


def _review(body: str = FIXTURE, **kw: Any) -> dict[str, Any]:
    return _comment(body, **kw)


def _parse(*threads: dict[str, Any], repo_files: list[str] = REPO_FILES):
    return parse_claude_reviews(list(threads), repo_files)


class TestSplitRealReview(unittest.TestCase):
    def setUp(self) -> None:
        self.summary, self.findings = _parse(_review())
        self.rows = list(self.findings.values())

    def test_every_finding_is_split_out(self) -> None:
        self.assertEqual(
            [r["title"] for r in self.rows],
            [
                "The vendor rule overrides the curated `com.apple.*` entries",
                "Filing order changes the result",
                '"Faithful" renames duplicate folders on the device',
                "A trailing empty page is dropped",
                "Conservation isn't checked for `--faithful`",
                "Output formatting",
            ],
        )
        self.assertEqual(list(self.findings), [f"claude:7718027986:{n}" for n in range(1, 7)])

    def test_severity_and_section_come_from_the_heading(self) -> None:
        self.assertEqual(self.rows[0]["severity"], "Medium")
        self.assertEqual(self.rows[0]["section"], self.rows[0]["title"])
        self.assertEqual({r["severity"] for r in self.rows[1:]}, {"Low"})
        self.assertEqual({r["section"] for r in self.rows[1:]}, {"Minor"})

    def test_cited_locations_resolve_including_bare_filenames(self) -> None:
        located = [(r["path"], r["line"]) for r in self.rows]
        self.assertEqual(
            located,
            [
                ("src/phone/layout_merge.py", 270),
                ("src/phone/layout_merge.py", 405),  # cited as `layout_merge.py:405-406`
                ("src/phone/layout_restore.py", 33),
                (None, None),
                (None, None),
                ("src/phone/cli/cmd_merge.py", 261),
            ],
        )

    def test_looks_good_and_verification_note_are_not_findings(self) -> None:
        bodies = "\n".join(r["body"] for r in self.rows)
        self.assertNotIn("Looks good", bodies)
        self.assertNotIn("Verification note", bodies)

    def test_fix_this_deep_link_is_dropped(self) -> None:
        self.assertIn("[Fix this →](https://claude.ai/", FIXTURE)
        self.assertNotIn("claude.ai/code", self.rows[0]["body"])
        self.assertIn("com.apple.tv       Media -> Apple", self.rows[0]["body"])

    def test_findings_are_unresolvable_and_current(self) -> None:
        for row in self.rows:
            self.assertEqual(
                (row["linked"], row["resolvable"], row["thread_id"]), (False, False, None)
            )
            self.assertTrue(row["current"])
            self.assertEqual(row["source"], "claude-review")
        self.assertTrue(self.summary["present"])
        self.assertFalse(self.summary["answered"])
        self.assertEqual(self.summary["findings"], list(self.findings))


class TestSelection(unittest.TestCase):
    def test_other_authors_are_ignored(self) -> None:
        for kw in ({"author": "someone", "kind": "human"}, {"author": "other[bot]"}):
            with self.subTest(**kw):
                summary, findings = _parse(_review(**kw))
                self.assertFalse(summary["present"])
                self.assertEqual(findings, {})

    def test_human_spoofing_the_bot_login_is_ignored(self) -> None:
        self.assertFalse(is_claude_review(_review(author="claude", kind="human")))

    def test_in_progress_comment_is_not_parsed(self) -> None:
        body = "**Claude Code is working…** <img src=x>\n\n### 🟡 Not yet\n`src/a.py:1`"
        self.assertFalse(is_claude_review(_review(body)))
        self.assertTrue(is_claude_review(_review()))

    def test_newest_review_wins_and_older_is_superseded(self) -> None:
        old = _review(
            "**Claude finished**\n\n### 🟡 Old\n`src/a.py:1`", cid=1, at="2026-12-01T00:00:00Z"
        )
        summary, findings = _parse(old, _review())
        self.assertEqual(summary["comment_id"], 7718027986)
        self.assertEqual(summary["superseded"], [1])
        self.assertNotIn("claude:1:1", findings)


LATER = "2026-12-15T00:00:00Z"


class TestAnswered(unittest.TestCase):
    def _answer(self, *others: dict[str, Any], review: dict[str, Any] | None = None):
        summary, findings = _parse(review or _review(), *others)
        current = {f["current"] for f in findings.values()}
        self.assertEqual(len(current), 1)
        return summary["answered_reason"], current.pop()

    def test_own_reply_marker_is_a_strong_answer_from_any_account(self) -> None:
        marked = mark_reply_to("Fixed.", 7718027986)
        for kw in ({"author": "me", "kind": "human"}, {"author": "ci-app[bot]", "kind": "bot"}):
            with self.subTest(**kw):
                reply = _comment(marked, at=LATER, cid=9, **kw)
                self.assertEqual(self._answer(reply), ("marker", False))

    def test_marker_for_another_review_does_not_count(self) -> None:
        reply = _comment(mark_reply_to("Fixed.", 1), author="ci-app[bot]", at=LATER, cid=9)
        self.assertEqual(self._answer(reply), (None, True))

    def test_human_link_to_the_review_is_a_strong_answer(self) -> None:
        body = "Handled the points in https://x/pull/516#issuecomment-7718027986"
        reply = _comment(body, author="me", kind="human", at=LATER, cid=9)
        self.assertEqual(self._answer(reply), ("reference", False))

    def test_unrelated_human_comment_is_only_a_hint(self) -> None:
        reply = _comment("LGTM, rebased", author="me", kind="human", at=LATER, cid=9)
        self.assertEqual(self._answer(reply), ("heuristic", True))

    def test_strongest_answer_wins_regardless_of_order(self) -> None:
        weak = _comment("rebased", author="me", kind="human", at=LATER, cid=9)
        strong = _comment(mark_reply_to("Fixed.", 7718027986), author="me", kind="human",
                          at="2026-12-15T01:00:00Z", cid=10)  # fmt: skip
        self.assertEqual(self._answer(weak, strong), ("marker", False))
        self.assertEqual(self._answer(strong, weak), ("marker", False))

    def test_trigger_earlier_comment_and_bot_comment_do_not(self) -> None:
        trigger = _comment("@claude review again", author="me", kind="human", at=LATER, cid=9)
        earlier = _comment(
            "please review", author="me", kind="human", at="2026-12-14T00:00:00Z", cid=8
        )
        bot = _comment("CI passed", author="ci[bot]", at="2026-12-15T01:00:00Z", cid=10)
        self.assertEqual(self._answer(trigger, earlier, bot), (None, True))

    def test_comment_posted_while_the_review_ran_is_not_an_answer(self) -> None:
        review = _review()
        review["comments"][0]["updated_at"] = "2026-12-15T02:00:00Z"
        during = _comment("rebased", author="me", kind="human", at=LATER, cid=9)
        self.assertEqual(self._answer(during, review=review), (None, True))
        after = _comment("rebased", author="me", kind="human", at="2026-12-15T03:00:00Z", cid=11)
        self.assertEqual(self._answer(after, review=review), ("heuristic", True))


class TestPaths(unittest.TestCase):
    def _one(self, citation: str, repo_files: list[str] = REPO_FILES) -> dict[str, Any]:
        body = f"**Claude finished**\n\n### 🔴 Thing\n\n{citation}: broken."
        _, findings = _parse(_review(body), repo_files=repo_files)
        (row,) = findings.values()
        return row

    def test_red_is_high(self) -> None:
        self.assertEqual(self._one("`src/a.py:3`")["severity"], "High")

    def test_ambiguous_bare_filename_stays_unresolved(self) -> None:
        row = self._one("`cli.py:12`", repo_files=["src/a/cli.py", "src/b/cli.py"])
        self.assertEqual((row["path"], row["line"], row["path_rejected"]), (None, 12, None))

    def test_protected_and_escaping_paths_are_withheld(self) -> None:
        cases = {
            "`.github/workflows/ci.yml:4`": ("protected-path", ".github/workflows/ci.yml"),
            "`../../etc/passwd.txt:1`": ("escapes-repo", "../../etc/passwd.txt"),
        }
        for citation, (reason, cited) in cases.items():
            with self.subTest(citation=citation):
                row = self._one(citation)
                self.assertIsNone(row["path"])
                self.assertEqual(
                    (row["path_rejected"], row["path_rejected_reason"]), (cited, reason)
                )


class TestScanEdges(unittest.TestCase):
    def test_heading_inside_a_code_fence_is_body(self) -> None:
        body = "### 🟡 Real\n\n```md\n### 🟡 Fake\n```\nafter"
        (finding,) = split_findings(body)
        self.assertEqual(finding.title, "Real")
        self.assertIn("### 🟡 Fake", finding.body)
        self.assertIn("after", finding.body)

    def test_rule_line_ends_a_group(self) -> None:
        body = "### 🟢 Minor\n1. **One.** x\n2. **Two.** y\n\n---\n3. not a finding"
        self.assertEqual([f.title for f in split_findings(body)], ["One", "Two"])

    def test_group_words_at_the_start_of_a_real_title_are_single_findings(self) -> None:
        for title in ("Blocking: race in `src/a.py:10`", "Other callers of foo not updated"):
            with self.subTest(title=title):
                (finding,) = split_findings(f"### 🔴 {title}\n\nprose")
                self.assertEqual((finding.title, finding.body), (title, "prose"))

    def test_numbered_steps_under_a_real_title_stay_in_its_body(self) -> None:
        body = "### 🔴 Blocking: race in X\n\nRepro:\n1. start A\n2. start B"
        (finding,) = split_findings(body)
        self.assertEqual(finding.title, "Blocking: race in X")
        self.assertIn("2. start B", finding.body)

    def test_group_heading_over_prose_is_one_finding(self) -> None:
        (finding,) = split_findings("### 🟢 Minor issues (1)\n\njust prose `src/b.py:2`")
        self.assertEqual((finding.title, finding.severity), ("Minor issues (1)", "Low"))
        self.assertIn("src/b.py:2", finding.body)

    def test_plain_sub_heading_stays_in_the_body(self) -> None:
        body = "### 🟡 Title\n\nBody\n\n#### Suggested fix\n\nsee `src/c.py:3`\n### Next"
        (finding,) = split_findings(body)
        self.assertIn("#### Suggested fix", finding.body)
        self.assertIn("src/c.py:3", finding.body)
        self.assertNotIn("Next", finding.body)  # same level, no emoji: closes

    def test_bullet_under_a_numbered_item_is_detail(self) -> None:
        body = "### 🟢 Minor\n1. **One.** x\n- detail\n2. **Two.** y"
        findings = split_findings(body)
        self.assertEqual([f.title for f in findings], ["One", "Two"])
        self.assertIn("- detail", findings[0].body)

    def test_bullet_groups_still_split(self) -> None:
        body = "### 🟢 Nits\n- **One.** x\n- **Two.** y"
        self.assertEqual([f.title for f in split_findings(body)], ["One", "Two"])


class TestSplitFindingsNoFindings(unittest.TestCase):
    def test_split_findings_empty_body_yields_no_findings(self) -> None:
        self.assertEqual(split_findings(""), [])

    def test_split_findings_zero_width_only_body_yields_no_findings(self) -> None:
        self.assertEqual(split_findings("​\n​​"), [])

    def test_split_findings_prose_without_a_severity_heading_yields_no_findings(self) -> None:
        body = "Looks fine overall.\n\n1. **Not a finding.** no group heading\n- also not"
        self.assertEqual(split_findings(body), [])

    def test_split_findings_heading_without_severity_emoji_is_not_a_finding(self) -> None:
        body = "### Review of PR #5\n\nsome prose\n\n### ✅ Looks good\n\nnothing to do"
        self.assertEqual(split_findings(body), [])

    def test_split_findings_positive_control_real_heading_amid_zero_width_noise(self) -> None:
        body = (
            "\u200b\n\u200b\u200b\n### 🔴 Blocking: race in X\n\n\u200bprose `src/a.py:1`\n\u200b"
        )
        (finding,) = split_findings(body)
        self.assertEqual(finding.title, "Blocking: race in X")
        self.assertIn("src/a.py:1", finding.body)


class TestBoldNumberedWithSubBullets(unittest.TestCase):
    """Suggestions with an inner "- " list, then nits, then a "Looks good" list."""

    def setUp(self) -> None:
        self.findings = split_findings(SYNTHETIC_FIXTURE)

    def test_finding_count_excludes_sub_bullets_and_looks_good(self) -> None:
        # 3 bold-numbered suggestions + 2 nit bullets; the 2 sub-bullets inside
        # suggestion 1 and the 2 "Looks good" bullets are not findings.
        self.assertEqual(len(self.findings), 5)

    def test_titles_and_severities(self) -> None:
        self.assertEqual(
            [(f.title, f.severity) for f in self.findings],
            [
                (
                    "`round.yaml` rejects a repeated invoice even when it belongs to "
                    "different people",
                    "Medium",
                ),
                ("`import --move` can delete files outside `--intake`", "Medium"),
                ("The third suggestion has no line citation", "Medium"),
                ("`swap_in` isn't atomic across files", "Low"),
                ("No lock on the round folder", "Low"),
            ],
        )

    def test_sub_bullets_stay_in_the_item_body(self) -> None:
        body = self.findings[0].body
        self.assertIn("- one visit, one invoice, split into a row per person;", body)
        self.assertIn("- two providers that both number invoices from `1`.", body)
        self.assertIn("(provider, invoice, person)", body)
        self.assertNotIn("Fix this", body)  # deep link is stripped

    def test_looks_good_bullets_are_not_findings(self) -> None:
        text = "\n".join(f.title + f.body for f in self.findings)
        self.assertNotIn("Manifest entries", text)
        self.assertNotIn("normalised", text)

    def test_path_and_line_come_from_the_first_citation(self) -> None:
        files = ["src/pkg/swap.py", "src/pkg/round.py"]
        body = "**Claude finished a task in 1m 2s**\n\n---\n" + SYNTHETIC_FIXTURE
        _, records = _parse(_review(body), repo_files=files)
        rows = list(records.values())
        self.assertEqual(len(rows), 5)
        self.assertEqual((rows[0]["path"], rows[0]["line"]), ("src/pkg/round.py", 88))
        # Two citations in item 2: the first wins.
        self.assertEqual((rows[1]["path"], rows[1]["line"]), ("src/pkg/legacy.py", 149))
        # No `path:line` citation: nothing is guessed.
        self.assertEqual((rows[2]["path"], rows[2]["line"]), (None, None))
        # Bare filename in a nit resolves to the unique tracked file.
        self.assertEqual((rows[3]["path"], rows[3]["line"]), ("src/pkg/swap.py", 117))
        self.assertEqual((rows[4]["path"], rows[4]["line"]), (None, None))


class TestBoldNumberedItems(unittest.TestCase):
    def test_real_pr531_review_yields_seven_findings(self) -> None:
        findings = split_findings(BOLD_FIXTURE)
        self.assertEqual(
            [f.title for f in findings],
            [
                "A test that passes on retry can never get through `cov-coverage-gate`",
                "Flaky tests are handled differently across stages, despite the header "
                "saying one rule judges every run",
                '`suite_verdict.judge` compares the exit code with the exact string `"0"`',
                "`checkpoint-commit` runs `ruff check --fix` + `format` after `cov-coverage-gate`",
                "`changed_set.filter_paths` uses `os.path.relpath(workspace)`, which is "
                "relative to the current directory",
                "The prompt text is large and repeated",
                "In `cli-expansion-build`, `source_root`/`test_path` only matter as the "
                "fallback scope",
            ],
        )
        self.assertEqual([f.severity for f in findings], ["Medium"] * 3 + ["Low"] * 4)

    def test_locations_come_from_the_first_citation(self) -> None:
        _, records = _parse(_review(BOLD_FIXTURE), repo_files=[])
        rows = list(records.values())
        self.assertEqual(len(rows), 7)
        self.assertEqual(
            (rows[0]["path"], rows[0]["line"]), ("workflows/shared/expand-coverage.yaml", 448)
        )
        self.assertEqual(rows[2]["line"], 68)  # bare filename, unresolved without a tracked match
        self.assertIsNone(rows[2]["path"])
        self.assertIsNone(rows[5]["line"])

    def test_bold_label_and_nested_bullets_are_body(self) -> None:
        body = (
            "### 🟡 Suggestions\n\n"
            "**1. First.** x\n"
            "- detail `a.py:1`\n"
            "1. step\n"
            "**Fix:** do it\n\n"
            "**2. Second.** y\n"
        )
        findings = split_findings(body)
        self.assertEqual([f.title for f in findings], ["First", "Second"])
        for text in ("- detail", "1. step", "**Fix:** do it"):
            self.assertIn(text, findings[0].body)

    def test_checked_and_fine_group_is_excluded(self) -> None:
        body = "### Checked and fine\n- **ok:** fine\n"
        self.assertEqual(split_findings(body), [])

    def test_plain_numbered_and_bullet_groups_unchanged(self) -> None:
        body = "### 🟢 Minor\n1. **One.** x\n2. **Two.** y\n### 🟢 Nits\n- **Three.** z"
        self.assertEqual([f.title for f in split_findings(body)], ["One", "Two", "Three"])


class TestParseOverviewFold(unittest.TestCase):
    def test_claude_findings_join_the_overview_without_copilot(self) -> None:
        result = parse_overview([], [_review()], "516", repo_files=REPO_FILES)
        self.assertFalse(result["present"])  # Copilot only
        self.assertTrue(result["claude_review"]["present"])
        self.assertEqual(len([k for k in result["findings"] if k.startswith("claude:")]), 6)
        self.assertEqual(result["stale_unlinked"], [])

    def test_no_claude_review_gives_an_empty_block(self) -> None:
        result = parse_overview([], [], "1")
        self.assertFalse(result["claude_review"]["present"])
        self.assertEqual(result["findings"], {})


if __name__ == "__main__":
    unittest.main()


class TestClaudeFindingComments(unittest.TestCase):
    def _comments(self, *threads: dict[str, Any]) -> list[dict[str, Any]]:
        return claude_finding_comments(list(threads), REPO_FILES)

    def test_finding_objects_have_the_merge_shape(self) -> None:
        out = self._comments(_review())
        self.assertEqual(len(out), len(split_findings(FIXTURE)))
        for item in out:
            self.assertEqual(item["author"], "claude[bot]")
            self.assertTrue(item["is_bot"])
            self.assertEqual(item["role"], "finding")
            self.assertEqual(item["disposition"], "unknown")
            self.assertRegex(item["comment_id"], r"^claude:7718027986:\d+$")
        self.assertTrue(any(i["path"] for i in out))

    def test_ids_unique_and_no_parent(self) -> None:
        out = self._comments(_review())
        ids = [i["comment_id"] for i in out]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertNotIn("claude:7718027986", ids)
        self.assertTrue(all(i["body"] != FIXTURE.strip() for i in out))

    def test_all_finished_reviews_split_in_progress_ignored(self) -> None:
        old = _review(
            "**Claude finished**\n\n### 🟡 Old\n`src/a.py:1`", cid=1, at="2026-12-01T00:00:00Z"
        )
        busy = _review("**Claude Code is working…**\n\n### 🟡 Busy\n`src/a.py:1`", cid=2)
        out = self._comments(old, busy, _review())
        owners = {i["comment_id"].split(":")[1] for i in out}
        self.assertEqual(owners, {"1", "7718027986"})

    def test_other_authors_are_ignored(self) -> None:
        self.assertEqual(self._comments(_review(author="someone", kind="human")), [])
