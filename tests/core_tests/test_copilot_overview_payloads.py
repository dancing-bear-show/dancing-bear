"""Copilot ccr-overview-v2 parser: parse CLI, real captured payloads, and the new body format."""

from __future__ import annotations

import argparse
import unittest

from core.copilot_overview import OVERVIEW_MARKER, parse_overview
from tests.core_tests.copilot_overview_helpers import (
    ZWSP,
    _badge,
    _body,
    _linked,
    _review,
    _section,
    _thread,
)


class TestParseOverviewCli(unittest.TestCase):
    """The CLI handler: every shape it refuses, and both output modes."""

    def _run(self, payload, *, out: bool = True, pr_number: str = "1"):
        import contextlib
        import io
        import json
        import tempfile
        from pathlib import Path

        from core.cli_errors import CLIError
        from workflow.cli_dispatch_review import _cmd_parse_overview

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "threads.json"
            path.write_text(
                payload if isinstance(payload, str) else json.dumps(payload),
                encoding="utf-8",
            )
            out_path = Path(tmp) / "nested" / "out.json"
            args = argparse.Namespace(
                threads_json=str(path),
                pr_number=pr_number,
                out_path=str(out_path) if out else "",
                all_claude_reviews=False,
            )
            stdout = io.StringIO()
            try:
                with contextlib.redirect_stdout(stdout):
                    code = _cmd_parse_overview(args)
            except CLIError as exc:
                return int(exc.code), str(exc), None
            written = json.loads(out_path.read_text()) if out else json.loads(stdout.getvalue())
            return code, "", written

    def test_refused_shapes(self):
        cases = {
            "not json": "{nope",
            "top level list": [],
            "review_bodies not a list": {"threads": [], "review_bodies": "x"},
            "threads not a list": {"threads": {}, "review_bodies": []},
            "review_bodies element not an object": {"threads": [], "review_bodies": ["x"]},
            "threads element not an object": {"threads": [None], "review_bodies": []},
            "threads key missing": {"review_bodies": []},
        }
        for label, payload in cases.items():
            with self.subTest(label):
                code, message, _ = self._run(payload)
                self.assertNotEqual(code, 0)
                self.assertTrue(message)

    def test_missing_file_is_refused(self):
        from core.cli_errors import CLIError
        from workflow.cli_dispatch_review import _cmd_parse_overview

        args = argparse.Namespace(
            threads_json="/nonexistent/threads.json",
            pr_number="1",
            out_path="",
            all_claude_reviews=False,
        )
        with self.assertRaises(CLIError):
            _cmd_parse_overview(args)

    def test_out_file_is_written_with_the_parse(self):
        body = _body(_section("Open", 1, _linked("111", "X")))
        payload = {"threads": [_thread("A", 111)], "review_bodies": [_review(body)]}

        code, _, written = self._run(payload)

        self.assertEqual(code, 0)
        self.assertEqual(written["findings"]["111"]["thread_id"], "A")

    def test_stdout_mode_prints_the_parse(self):
        payload = {"threads": [], "review_bodies": []}

        code, _, written = self._run(payload, out=False)

        self.assertEqual(code, 0)
        self.assertFalse(written["present"])

    def test_pr_number_falls_back_to_the_file(self):
        payload = {"pr_number": 395, "threads": [], "review_bodies": []}

        _, _, written = self._run(payload, pr_number="")

        self.assertEqual(written["pr_number"], "395")


class TestRealPayload(unittest.TestCase):
    """Pin the parse of a real captured PR, not only synthetic fixtures.

    data/copilot_overview_pr395.json is PR #395's seven Copilot overview
    bodies verbatim, trimmed to the fields the parser reads. It holds two real
    "Previously missed" findings that have no review thread anywhere on the PR
    — the case this parser exists for.
    """

    def test_pr395_parses_to_its_known_counts(self):
        import json
        from pathlib import Path

        data = json.loads(
            (Path(__file__).parent / "data" / "copilot_overview_pr395.json").read_text(
                encoding="utf-8"
            )
        )

        out = parse_overview(data["review_bodies"], data["threads"], pr_number="395")

        findings = out["findings"]
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["newest"]["findings_claimed"], 4)
        self.assertEqual(len(findings), 21)
        self.assertEqual(sum(f["linked"] for f in findings.values()), 19)
        self.assertEqual(out["cited_not_found"], [])
        self.assertEqual(out["threads_not_cited"], [])
        self.assertEqual(
            out["previously_missed"],
            [
                "unlinked:.claude/hooks/block-readonly-role-writes.sh:357",
                "unlinked:src/workflow/linter.py:408",
            ],
        )
        # A real finding in an ordinary source file: dispatchable.
        linter = findings["unlinked:src/workflow/linter.py:408"]
        self.assertEqual(linter["path"], "src/workflow/linter.py")
        self.assertIsNone(linter["path_rejected"])
        self.assertEqual(linter["severity"], "Medium")
        self.assertEqual(linter["section"], "Previously missed")

        # A real finding about a hook script: genuine, but protected, so its
        # location is reported and never handed to a fixer.
        hooks = findings["unlinked:.claude/hooks/block-readonly-role-writes.sh:357"]
        self.assertIsNone(hooks["path"])
        self.assertEqual(hooks["path_rejected"], ".claude/hooks/block-readonly-role-writes.sh")
        self.assertEqual(hooks["path_rejected_reason"], "protected-path")
        self.assertNotIn(ZWSP, hooks["path_rejected"])
        self.assertEqual(hooks["line"], 357)

        # Spot-check linked findings against the real shape, not only counts:
        # a severity or section regression must fail here, on real markup.
        first = findings["4077827266"]
        self.assertEqual(
            (first["severity"], first["section"], first["thread_id"]),
            ("High", "Open", "PRRT_kwDOQr1kjM6k9-X0"),
        )
        self.assertEqual(
            sorted({f["severity"] for f in findings.values()}),
            ["High", "Low", "Medium"],
        )
        self.assertEqual(out["newest"]["verdict"], "Changes recommended")
        self.assertEqual(
            out["newest"]["sections"],
            {"Open": 4, "Resolved since last review": 2},
        )


class TestRealPayloadPr436(unittest.TestCase):
    """Pin the parse of real PR #436 data (two Copilot overview reviews).

    data/copilot_overview_pr436.json holds the two Copilot review bodies for
    the unlinked-finding scenario: review 5346218197 listed a "Substring check"
    finding at line 89, then review 5346472260 re-raised it under a new title
    "Track bootstrap directory ownership explicitly" at line 82.
    """

    def test_pr436_parses_current_and_stale_correctly(self):
        import json
        from pathlib import Path

        data = json.loads(
            (Path(__file__).parent / "data" / "copilot_overview_pr436.json").read_text(
                encoding="utf-8"
            )
        )

        out = parse_overview(data["review_bodies"], data["threads"], pr_number="436")

        CURRENT_ID = "unlinked:tests/worker_tests/test_state_dir_is_private.py:82"
        STALE_ID = "unlinked:tests/worker_tests/test_state_dir_is_private.py:89"

        self.assertEqual(out["status"], "ok")
        self.assertIn(CURRENT_ID, out["findings"])
        self.assertIn(STALE_ID, out["findings"])

        # Line 82 is from the newest review — current.
        current = out["findings"][CURRENT_ID]
        self.assertTrue(current["current"])
        self.assertEqual(current["prior_same_path"], [STALE_ID])

        # Line 89 is from the older review — stale.
        stale = out["findings"][STALE_ID]
        self.assertFalse(stale["current"])
        self.assertEqual(stale["prior_same_path"], [])

        self.assertEqual(out["stale_unlinked"], [STALE_ID])

        # The newest review says "Findings: None" — claimed count is 0.
        self.assertEqual(out["newest"]["findings_claimed"], 0)


class TestRealPayloadPr473(unittest.TestCase):
    """Pin the parse of real PR #473 data — Copilot's new ccr-overview-v2 format.

    PR #473 introduced a new body format:
    - Section headers list the count FIRST: ``2 open issues`` instead of ``Open (2)``.
    - Finding links use full GitHub URLs: ``https://...#discussion_r<id>`` instead
      of bare ``#discussion_r<id>`` anchors.
    - ``**No open issues** 🎉`` replaces ``**Findings:** None`` for a zero count.
    - A ``What changed in this PR`` section with a file table must not produce
      findings.
    """

    def _load(self) -> dict:
        import json
        from pathlib import Path

        return json.loads(
            (Path(__file__).parent / "data" / "copilot_overview_pr473.json").read_text(
                encoding="utf-8"
            )
        )

    def test_pr473_known_counts(self):
        """Newest review is the approval; both findings parse; status ok."""
        data = self._load()
        out = parse_overview(data["review_bodies"], data["threads"], pr_number="473")

        self.assertEqual(out["newest"]["review_id"], 5794084483)
        self.assertEqual(out["newest"]["verdict"], "Approval recommended")
        self.assertEqual(out["newest"]["findings_claimed"], 0)
        self.assertEqual(out["newest"]["sections"], {"Resolved since last review": 2})
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["parse_shortfall"], 0)
        self.assertEqual(len(out["findings"]), 2)
        self.assertIn("4487598144", out["findings"])
        self.assertIn("4487598216", out["findings"])

    def test_pr473_finding_attributes(self):
        """Each finding: Medium severity, linked, correct thread, section history."""
        data = self._load()
        out = parse_overview(data["review_bodies"], data["threads"], pr_number="473")

        for fid, expected_thread in (
            ("4487598144", "PRRT_kwDOQr1kjM60U5ZD"),
            ("4487598216", "PRRT_kwDOQr1kjM60U5Z2"),
        ):
            with self.subTest(fid=fid):
                f = out["findings"][fid]
                self.assertEqual(f["severity"], "Medium")
                self.assertTrue(f["linked"])
                self.assertEqual(f["thread_id"], expected_thread)
                # Newest review puts these in the resolved section.
                self.assertEqual(f["section"], "Resolved since last review")
                # Sections history spans both reviews.
                self.assertIn("Open", f["sections"])
                self.assertIn("Resolved since last review", f["sections"])
                self.assertTrue(f["current"])

    def test_pr473_no_mismatched_citations(self):
        """All cited discussion ids are found; both real threads are cited."""
        data = self._load()
        out = parse_overview(data["review_bodies"], data["threads"], pr_number="473")

        self.assertEqual(out["cited_not_found"], [])
        self.assertEqual(out["threads_not_cited"], [])


class TestNewFormatBody(unittest.TestCase):
    """New ccr-overview-v2 body format: count-first headers, full-URL links."""

    def _new_section(self, count: int, name: str, *lines: str) -> str:
        return "\n".join(
            [
                "<details open>",
                f"<summary><strong>{count} {name}</strong></summary>",
                "",
                *lines,
                "</details>",
            ]
        )

    def _full_url_linked(self, anchor: str, title: str, severity: str = "High", pr: int = 1) -> str:
        url = f"https://github.com/example/repo/pull/{pr}#discussion_r{anchor}"
        return f"- {_badge(severity)} [{title}]({url}) · New"

    def _no_open_body(self, *sections: str) -> str:
        return "\n".join(
            [
                OVERVIEW_MARKER,
                "",
                "### 🟢 Approval recommended",
                "",
                "**No open issues** \U0001f389",
                "",
                *sections,
            ]
        )

    def _new_format_open_body(self, *sections: str) -> str:
        """Body with count-first open section and no ``**Findings:**`` line."""
        return "\n".join([OVERVIEW_MARKER, "", "### 🟡 Changes recommended", "", *sections])

    def test_count_first_header_parses_as_findings_section(self):
        """``N open issues`` is a valid findings section header."""
        body = _body(self._new_section(1, "open issues", _linked("111", "X")), claimed=1)
        out = parse_overview([_review(body)], [_thread("A", 111)])

        self.assertEqual(out["status"], "ok")
        self.assertIn("111", out["findings"])
        self.assertEqual(out["findings"]["111"]["section"], "Open")

    def test_count_first_singular_header_is_accepted(self):
        """``1 open issue`` normalises to the same section as ``open issues``."""
        body = _body(self._new_section(1, "open issue", _linked("111", "X")), claimed=1)
        out = parse_overview([_review(body)], [_thread("A", 111)])

        self.assertEqual(out["findings"]["111"]["section"], "Open")

    def test_full_url_link_is_parsed(self):
        """Full ``https://...#discussion_r<id>`` link is equivalent to bare anchor."""
        body = self._new_format_open_body(
            self._new_section(1, "open issues", self._full_url_linked("222", "Fix it"))
        )
        out = parse_overview([_review(body)], [_thread("A", 222)])

        self.assertIn("222", out["findings"])
        self.assertEqual(out["findings"]["222"]["thread_id"], "A")

    def test_no_open_issues_line_gives_findings_claimed_zero(self):
        """``**No open issues**`` is an explicit zero, not unknown."""
        body = self._no_open_body(
            self._new_section(
                2, "resolved since last review", _linked("111", "Done"), _linked("222", "Done2")
            )
        )
        out = parse_overview([_review(body)], [_thread("A", 111), _thread("B", 222)])

        self.assertEqual(out["newest"]["findings_claimed"], 0)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["parse_shortfall"], 0)

    def test_no_findings_line_derives_claim_from_open_section(self):
        """When ``**Findings:**`` is absent, the Open section count is the claim."""
        body = self._new_format_open_body(
            self._new_section(2, "open issues", _linked("111", "A"), _linked("222", "B"))
        )
        out = parse_overview([_review(body)], [_thread("A", 111), _thread("B", 222)])

        self.assertEqual(out["newest"]["findings_claimed"], 2)
        self.assertEqual(out["parse_shortfall"], 0)
        self.assertEqual(out["status"], "ok")

    def test_malformed_new_format_open_section_triggers_shortfall(self):
        """Open (2) declared but no parseable links → status partial, shortfall ≥ 1.

        This is the tripwire the bug defeated: a new-format body whose open
        section declares 2 but whose finding lines fail to parse returns
        status 'partial', not 'ok'.
        """
        body = self._new_format_open_body(
            "<details open>\n"
            "<summary><strong>2 open issues</strong></summary>\n"
            "\nNo links here — just text.\n"
            "</details>"
        )
        out = parse_overview([_review(body)], [])

        self.assertEqual(out["findings"], {})
        self.assertGreater(out["parse_shortfall"], 0)
        self.assertEqual(out["status"], "partial")

    def test_what_changed_section_does_not_produce_findings(self):
        """A count-less ``What changed in this PR`` section header ends scope.

        Lines and even stray links under it must not be attributed to the
        previous findings section.
        """
        body = "\n".join(
            [
                OVERVIEW_MARKER,
                "### 🟡 Changes recommended",
                "",
                self._new_section(1, "open issues", self._full_url_linked("111", "Real finding")),
                "",
                "<details>",
                "<summary><strong>What changed in this PR</strong></summary>",
                "",
                "Some description.",
                "",
                "| File | Description |",
                "| ---- | ----------- |",
                "| src/foo.py | Fixed it. |",
                "",
                "</details>",
            ]
        )
        out = parse_overview([_review(body)], [_thread("A", 111)])

        # Only the one real finding from the open section — the What changed
        # section contributes nothing.
        self.assertEqual(len(out["findings"]), 1)
        self.assertIn("111", out["findings"])

    def test_new_format_resolved_section_name_is_canonical(self):
        """``N resolved since last review`` maps to the same key as old format."""
        body = self._no_open_body(
            self._new_section(1, "resolved since last review", _linked("111", "Done"))
        )
        out = parse_overview([_review(body)], [_thread("A", 111)])

        self.assertEqual(out["newest"]["sections"], {"Resolved since last review": 1})
        self.assertEqual(out["findings"]["111"]["section"], "Resolved since last review")

    def test_section_counts_key_identical_across_formats(self):
        """Old and new format headers produce the same ``sections`` dict keys."""
        new_body = self._no_open_body(
            self._new_section(
                2, "resolved since last review", _linked("111", "A"), _linked("222", "B")
            )
        )
        old_body = _body(
            _section("Resolved since last review", 2, _linked("111", "A"), _linked("222", "B")),
            claimed=0,
        )
        for label, body in (("new-format", new_body), ("old-format", old_body)):
            with self.subTest(label=label):
                out = parse_overview(
                    [_review(body)],
                    [_thread("A", 111), _thread("B", 222)],
                )
                self.assertEqual(
                    out["newest"]["sections"],
                    {"Resolved since last review": 2},
                    f"sections dict mismatch for {label}",
                )
