"""Executes the rendered update-review-concerns jq lines against a fixture workspace.

These render the real YAML through the engine, as an agent would receive it,
and execute the rendered jq lines against a fixture workspace. The rereview
stages are shell-heavy and gate the run on exit status, so a read-through is
not enough: the commands have to be shown to pass on good data and fail on
empty or partial data.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess  # nosec B404 - runs the workflow's own rendered jq lines in a temp dir
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from tests.workflow_tests.update_review_concerns_prompts_helpers import (
    _PROMPT_FILE,
    _STEPS,
    _jq_lines,
    _procedure,
    _prompts,
)

#: Input round per fixture thread: 406 has a round-0 and a round-2 thread,
#: 395 has one unplaced (null) thread.
_ROUNDS: dict[str, int | None] = {"T406-0": 0, "T406-1": 2, "T395-0": None}
#: A full commit OID, the only commit shape review-rounds writes.
_OID = "0123456789abcdef0123456789abcdef01234567"
_CATEGORY_FOR_ROUND: dict[int | None, str] = {0: "ROUND0", None: "NOISE"}


def _cluster(
    cls: str,
    category: str,
    prs: list[str],
    threads: int,
    guide: str,
    sweep: Mapping[str, object],
    examples: list[str],
    hits: int | None = None,
) -> dict[str, object]:
    """One promoted gap-clusters.json entry in the R7 shape."""
    return {
        "theme": f"{cls} ({category})",
        "occurrences": len(prs),
        "pr_numbers": prs,
        "file_types": [".py"],
        "guide_file": guide,
        "example_comments": examples,
        "source": "rereview",
        "class": cls,
        "cause_category": category,
        "thread_count": threads,
        "sweep": sweep,
        "sweep_hits": hits,
        "sweep_hits_reason": None if hits is not None else "no tree count",
    }


def _gap(**over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "concern_id": "stale-prose-after-behavior-change",
        "guide_file": "patterns.md",
        "class": "doc-claims-drift-from-code",
        "cause_category": "COLLATERAL_DOC",
        "pr_numbers": ["406", "395"],
        "thread_count": 8,
        "example": "README.md:12 — stale claim",
    }
    return {**base, **over}


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "needs jq and bash")
class TestRenderedJqExecutes(unittest.TestCase):
    """Run the rendered jq lines, one Bash call each, as the agent would."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name)
        (self.ws / "outputs/rounds").mkdir(parents=True)
        (self.ws / "outputs/classified").mkdir(parents=True)
        summary = [{"pr": 406, "threads": 2}, {"pr": 395, "threads": 1}, {"pr": 12, "threads": 0}]
        self._write("outputs/rounds/summary.json", summary)
        for pr, n in ((406, 2), (395, 1), (12, 0)):
            self._write(
                f"outputs/rounds/pr{pr}.json",
                {
                    "pr": pr,
                    "threads": [
                        {
                            "thread_id": f"T{pr}-{i}",
                            "round": _ROUNDS[f"T{pr}-{i}"],
                            "path": f"src/f{pr}_{i}.py",
                            "line": 10 + i,
                            "original_line": 10 + i,
                        }
                        for i in range(n)
                    ],
                },
            )
        prompts = _prompts(str(self.ws), mode="rereview", min_threads="1")
        fetch = _jq_lines(prompts["fetch-round-history"])
        self.refuse_empty = next(c for c in fetch if "length > 0' " in c and "items" not in c)
        self.build_index = next(c for c in fetch if "--argjson min" in c)
        (self.gate,) = [c for c in fetch if "def okc" in c]
        (self.sanitise,) = [c for c in fetch if "--slurpfile u " in c]
        (self.extract,) = [c for c in _jq_lines(prompts["classify-rereview"]) if "--arg pr " in c]
        agg = _jq_lines(prompts["aggregate-rereview"])
        self.merge, self.counts, self.check, self.explain, self.invariants = agg

    def _write(self, rel: str, doc: object) -> None:
        (self.ws / rel).write_text(json.dumps(doc), encoding="utf-8")

    def _run(self, cmd: str) -> subprocess.CompletedProcess[str]:
        argv = [str(shutil.which("bash")), "-c", cmd]
        return subprocess.run(argv, capture_output=True, text=True, check=False)  # nosec B603 - rendered workflow lines against a temp dir

    def _classify(
        self, pr: int, n: int, override: Mapping[str, Mapping[str, object]] | None = None
    ) -> None:
        """Write a valid classified file for the first n input threads of ``pr``.

        thread_ids match the source rounds data (T{pr}-{i}) so the multiset
        comparison passes; round, category and class obey the prompt's rules.
        ``path``, ``line`` and ``original_line`` are copied verbatim from the
        sanitised copy (fetch-round-history Steps 5 and 6 are run first), which
        is what the classifier is given, so an unsafe path is copied as null.
        ``override`` maps a thread_id to fields replacing the valid ones, and
        ``counts`` is always the true tally of what is written.
        """
        for cmd in (self.gate, self.sanitise):
            self.assertEqual(self._run(cmd).returncode, 0, cmd)
        given = json.loads((self.ws / "outputs/rounds-sanitised.json").read_text())
        source = {t["thread_id"]: t for t in given[str(pr)]["threads"]}
        threads: list[dict[str, object]] = []
        for i in range(n):
            tid = f"T{pr}-{i}"
            rnd = _ROUNDS.get(tid)
            category = _CATEGORY_FOR_ROUND.get(rnd, "LATE_DISCOVERY")
            src = source.get(tid, {})
            entry: dict[str, object] = {
                "thread_id": tid,
                "round": rnd,
                "category": category,
                "class": "no-defect" if rnd is None else "unquoted-shell-var",
                "path": src.get("path"),
                "line": src.get("line"),
                "original_line": src.get("original_line"),
            }
            entry.update((override or {}).get(tid, {}))
            threads.append(entry)
        counts: dict[str, int] = {}
        for entry in threads:
            counts[str(entry["category"])] = counts.get(str(entry["category"]), 0) + 1
        self._write(
            f"outputs/classified/pr{pr}.json", {"pr": pr, "threads": threads, "counts": counts}
        )

    def _index(self) -> None:
        self.assertEqual(self._run(self.build_index).returncode, 0)

    def test_index_applies_thread_floor(self) -> None:
        self._index()
        index = json.loads((self.ws / "outputs/rereview-index.json").read_text())
        self.assertEqual(index, {"items": [{"pr": "406"}, {"pr": "395"}]})

    def test_index_keys_must_be_pr_numbers(self) -> None:
        fetch = _jq_lines(
            _prompts(str(self.ws), mode="rereview", min_threads="1")["fetch-round-history"]
        )
        (check,) = [c for c in fetch if "all(.pr | test(" in c]
        self._index()
        self.assertEqual(self._run(check).returncode, 0)
        for bad in ("$(id)", "../x", "0", "406 ", "a"):
            with self.subTest(key=bad):
                self._write("outputs/rereview-index.json", {"items": [{"pr": "406"}, {"pr": bad}]})
                self.assertNotEqual(self._run(check).returncode, 0)

    def _seed_block(self) -> str:
        """The rendered seed-class-list Step 1 `if ls ... fi` block, dedented."""
        lines = _prompts(str(self.ws), mode="rereview", min_threads="1")[
            "seed-class-list"
        ].splitlines()
        start = next(i for i, ln in enumerate(lines) if ln.strip().startswith("if ls "))
        end = next(i for i in range(start, len(lines)) if lines[i].strip() == "fi")
        return "\n".join(ln.strip() for ln in lines[start : end + 1])

    def test_seed_list_reads_earlier_classified_files(self) -> None:
        # A quoted glob ("…/pr*.json") never expands, so the seed list came back
        # [] even when an earlier run had left classified files behind.
        self._classify(406, 2)
        self.assertEqual(self._run(self._seed_block()).returncode, 0)
        seed = json.loads((self.ws / "outputs/seed-classes.json").read_text())
        self.assertEqual(seed, ["unquoted-shell-var"])

    def test_seed_list_is_empty_on_a_fresh_workspace(self) -> None:
        self.assertEqual(self._run(self._seed_block()).returncode, 0)
        self.assertEqual(json.loads((self.ws / "outputs/seed-classes.json").read_text()), [])

    def test_empty_summary_halts(self) -> None:
        self._write("outputs/rounds/summary.json", [])
        self.assertNotEqual(self._run(self.refuse_empty).returncode, 0)
        self.assertNotEqual(self._run(self.build_index).returncode, 0)

    def test_nothing_over_the_floor_halts(self) -> None:
        self._write("outputs/rounds/summary.json", [{"pr": 12, "threads": 0}])
        self.assertEqual(self._run(self.refuse_empty).returncode, 0)
        self.assertNotEqual(self._run(self.build_index).returncode, 0)

    def test_aggregate_passes_when_complete_and_ignores_stale_files(self) -> None:
        self._index()
        self._classify(406, 2)
        self._classify(395, 1)
        self._classify(12, 0)  # outside the index: a stale file from an earlier run
        for cmd in (self.merge, self.counts, self.check):
            self.assertEqual(self._run(cmd).returncode, 0, cmd)
        merged = json.loads((self.ws / "outputs/rereview-classified.json").read_text())
        self.assertEqual(sorted(d["pr"] for d in merged), [395, 406])

    def test_aggregate_halts_on_missing_pr(self) -> None:
        self._index()
        self._classify(406, 2)
        for cmd in (self.merge, self.counts):
            self.assertEqual(self._run(cmd).returncode, 0, cmd)
        self.assertNotEqual(self._run(self.check).returncode, 0)
        self.assertIn("395: 0 classified files", self._run(self.explain).stdout)

    def test_pr_number_mode_keeps_a_pr_under_the_floor(self) -> None:
        """#429 has 5 threads; with pr_number set, Step 4 and Step 5 must pass it."""
        self._write("outputs/rounds/summary.json", [{"pr": 429, "threads": 5}])
        fetch = _jq_lines(
            _prompts(str(self.ws), mode="rereview", pr_number="429")["fetch-round-history"]
        )
        refuse_empty = next(c for c in fetch if "length > 0' " in c and "items" not in c)
        build_index = next(c for c in fetch if "select(.items" in c and "--argjson" not in c)
        self.assertEqual(self._run(refuse_empty).returncode, 0)
        self.assertEqual(self._run(build_index).returncode, 0)
        index = json.loads((self.ws / "outputs/rereview-index.json").read_text())
        self.assertEqual(index, {"items": [{"pr": "429"}]})

    def test_cluster_totals_are_computed_by_jq(self) -> None:
        self._write(
            "outputs/rereview-classified.json",
            [
                {
                    "pr": 406,
                    "threads": [
                        {"category": "SIBLING"},
                        {"category": "ROUND0"},
                        {"category": "SIBLING"},
                    ],
                },
                {"pr": 395, "threads": [{"category": "NOISE"}]},
            ],
        )
        self._write("outputs/known-concern-ids.json", ["a", "b", "c"])
        text = _prompts(str(self.ws), mode="rereview")["cluster-gaps"]
        (totals,) = [c for c in _jq_lines(text) if "known concern ids" in c]
        res = self._run(totals)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(
            res.stdout.splitlines(),
            [
                "PRs: 2",
                "threads: 4",
                "NOISE: 1",
                "ROUND0: 1",
                "SIBLING: 2",
                "known concern ids: 3",
            ],
        )

    def test_classifier_count_jq_executes(self) -> None:
        body = _PROMPT_FILE.read_text(encoding="utf-8")
        (line,) = [ln.strip() for ln in body.splitlines() if ln.strip().startswith("jq '[.threads")]
        out = self.ws / "outputs/classified/pr1.json"
        self._write(
            "outputs/classified/pr1.json",
            {
                "pr": 1,
                "threads": [
                    {"category": "SIBLING"},
                    {"category": "SIBLING"},
                    {"category": "NOISE"},
                ],
            },
        )
        self.assertIn('"<your output file>"', line)
        res = self._run(line.replace("<your output file>", str(out)))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout), {"NOISE": 1, "SIBLING": 2})

    def test_aggregate_halts_on_partial_classification(self) -> None:
        self._index()
        self._classify(406, 1)
        self._classify(395, 1)
        for cmd in (self.merge, self.counts):
            self.assertEqual(self._run(cmd).returncode, 0, cmd)
        self.assertNotEqual(self._run(self.check).returncode, 0)
        self.assertIn("406: thread_id mismatch", self._run(self.explain).stdout)

    def _invariants_after(
        self,
        override: Mapping[str, Mapping[str, object]] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Classify both indexed PRs validly except ``override``, pass Steps 1-3, run Step 4."""
        self._index()
        self._classify(406, 2, override)
        self._classify(395, 1, override)
        for cmd in (self.merge, self.counts, self.check):
            self.assertEqual(
                self._run(cmd).returncode, 0, cmd
            )  # thread_ids are right in every case
        return self._run(self.invariants)

    def test_invariants_pass_on_clean_files(self) -> None:
        # _classify copies path, line and original_line verbatim, so this is
        # also the happy path for test_path_line_original_line_must_be_copied_verbatim.
        res = self._invariants_after()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(res.stdout.strip(), "true")

    def test_later_round_thread_labelled_round0_fails(self) -> None:
        """PR 400: 11 later-round threads on round-0 code were filed as ROUND0."""
        res = self._invariants_after({"T406-1": {"category": "ROUND0"}})
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("406 T406-1: category ROUND0 with input round 2", res.stdout)

    def test_round0_thread_labelled_late_discovery_fails(self) -> None:
        res = self._invariants_after({"T406-0": {"category": "LATE_DISCOVERY"}})
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("406 T406-0: category LATE_DISCOVERY with input round 0", res.stdout)

    def test_unplaced_thread_must_be_noise(self) -> None:
        for category, needle in (
            ("ROUND0", "category ROUND0 with input round null"),
            ("LATE_DISCOVERY", "category LATE_DISCOVERY with input round null (must be NOISE)"),
        ):
            with self.subTest(category=category):
                res = self._invariants_after(
                    {"T395-0": {"category": category, "class": "unquoted-shell-var"}}
                )
                self.assertNotEqual(res.returncode, 0)
                self.assertIn(f"395 T395-0: {needle}", res.stdout)

    def test_round_miscopied_fails_even_when_category_matches_the_copy(self) -> None:
        """The gate reads the INPUT round, so a copied round of 0 cannot launder ROUND0."""
        res = self._invariants_after({"T406-1": {"round": 0, "category": "ROUND0"}})
        self.assertNotEqual(res.returncode, 0)
        self.assertIn(
            "406 T406-1: category ROUND0 with input round 2; round 0 copied, input has 2",
            res.stdout,
        )

    def test_path_line_original_line_must_be_copied_verbatim(self) -> None:
        """A classifier can relocate or drop the evidence location while every
        other invariant (thread_id/round/category/class/counts) stays valid;
        Step 4 must catch that independently."""
        for field, bad, needle in (
            (
                "path",
                "src/somewhere_else.py",
                'path "src/somewhere_else.py" copied, input has "src/f406_1.py"',
            ),
            ("line", 999, "line 999 copied, input has 11"),
            ("original_line", 999, "original_line 999 copied, input has 11"),
        ):
            with self.subTest(field=field):
                res = self._invariants_after({"T406-1": {field: bad}})
                self.assertNotEqual(res.returncode, 0)
                self.assertIn(f"406 T406-1: {needle}", res.stdout)

    def test_unknown_category_and_bad_class_fail(self) -> None:
        for fields, needle in (
            ({"category": "UNPLACED"}, 'category "UNPLACED" is not allowed'),
            (
                {"class": "spec-or-logic-error"},
                "class spec-or-logic-error is a forbidden catch-all",
            ),
            ({"class": ""}, "class is missing"),
            ({"class": "no-defect"}, "class no-defect with category LATE_DISCOVERY"),
        ):
            with self.subTest(fields=fields):
                res = self._invariants_after({"T406-1": fields})
                self.assertNotEqual(res.returncode, 0)
                self.assertIn(f"406 T406-1: {needle}", res.stdout)

    def test_counts_disagreeing_with_tally_fail(self) -> None:
        self._invariants_after()
        doc = json.loads((self.ws / "outputs/rereview-classified.json").read_text())
        doc[0]["counts"] = {"ROUND0": 2, "LATE_DISCOVERY": 0, "NOISE": 0}
        self._write("outputs/rereview-classified.json", doc)
        res = self._run(self.invariants)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn(f"{doc[0]['pr']}: counts ", res.stdout)
        self.assertIn("!= tally", res.stdout)

    def test_banned_classes_match_the_prompt_list(self) -> None:
        body = _PROMPT_FILE.read_text(encoding="utf-8")
        section = body[
            body.index("**Forbidden catch-alls**") : body.index("and any name ending in")
        ]
        from_prompt = set(re.findall(r"`([a-z-]+)`", section))
        in_gate = set(
            re.findall(r'"([a-z-]+)"', self.invariants.split("as $cats")[1].split("as $banned")[0])
        )
        self.assertTrue(from_prompt)
        self.assertEqual(from_prompt, in_gate)

    def test_class_shape_rules_fail_catch_all_suffixes_and_non_kebab_names(self) -> None:
        for cls, needle in (
            ("validation-error", "class validation-error ends in a catch-all suffix"),
            ("parser-issue", "class parser-issue ends in a catch-all suffix"),
            ("regex-problem", "class regex-problem ends in a catch-all suffix"),
            ("guard-bug", "class guard-bug ends in a catch-all suffix"),
            ("Unquoted_Var", 'class "Unquoted_Var" is not kebab-case'),
            ("unquoted-", 'class "unquoted-" is not kebab-case'),
            ("9-lives", 'class "9-lives" is not kebab-case'),
        ):
            with self.subTest(cls=cls):
                res = self._invariants_after({"T406-1": {"class": cls}})
                self.assertNotEqual(res.returncode, 0)
                self.assertIn(f"406 T406-1: {needle}", res.stdout)

    def test_every_seed_class_passes_the_gate(self) -> None:
        body = _PROMPT_FILE.read_text(encoding="utf-8")
        table = body[body.index("#### Seed class list") : body.index("### 2. `category`")]
        seeds = re.findall(r"^\| `([^`]+)` \|", table, flags=re.MULTILINE)
        self.assertGreater(len(seeds), 20)
        for cls in seeds:
            with self.subTest(cls=cls):
                res = self._invariants_after({"T406-1": {"class": cls}})
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_unplaced_thread_must_be_no_defect(self) -> None:
        res = self._invariants_after({"T395-0": {"class": "unquoted-shell-var"}})
        self.assertNotEqual(res.returncode, 0)
        self.assertIn(
            "395 T395-0: class unquoted-shell-var with input round null (must be no-defect)",
            res.stdout,
        )

    def test_prompt_states_the_gate_suffixes_and_shape(self) -> None:
        body = _PROMPT_FILE.read_text(encoding="utf-8")
        suffixes = body[
            body.index("and any name ending in") : body.index("whatever precedes the suffix")
        ]
        in_gate = re.search(r"-\(([a-z|]+)\)\$", self.invariants)
        if in_gate is None:
            self.fail("suffix regex missing from the gate")
        self.assertEqual(
            set(re.findall(r"`-([a-z]+)`", suffixes)), set(in_gate.group(1).split("|"))
        )
        self.assertIn("`^[a-z][a-z0-9]*(-[a-z0-9]+)*$`", body)
        self.assertIn('test("^[a-z][a-z0-9]*(-[a-z0-9]+)*$")', self.invariants)

    def _rounds_406(
        self,
        paths: tuple[object, object],
        thread_commit: object = _OID,
        round_commit: object = _OID,
    ) -> None:
        """Rewrite pr406.json with a commit and a path on each of its two threads."""
        threads = [
            {
                "thread_id": f"T406-{i}",
                "round": _ROUNDS[f"T406-{i}"],
                "commit": thread_commit,
                "path": path,
                "body": "b",
            }
            for i, path in enumerate(paths)
        ]
        self._write(
            "outputs/rounds/pr406.json",
            {"pr": 406, "rounds": [{"round": 0, "commit": round_commit}], "threads": threads},
        )

    def _gate_and_sanitise(self) -> tuple[list[object], dict[str, Any]]:
        for cmd in (self.gate, self.sanitise):
            res = self._run(cmd)
            self.assertEqual(res.returncode, 0, res.stderr)
        unsafe = json.loads((self.ws / "outputs/rounds/unsafe-paths.json").read_text())
        return unsafe, json.loads((self.ws / "outputs/rounds-sanitised.json").read_text())

    def test_gate_nulls_shell_unfriendly_paths_without_failing(self) -> None:
        bad = [
            "src/$(id).py",
            "docs/my file.md",
            "src/`id`.py",
            "../etc/passwd",
            "a/./b",
            ".github/workflows/ci.yml",
            ".claude/settings.json",
            "src/.GIT/hooks",
            "src/.envrc",
            "-rf",
            "/etc/passwd",
            "it's.py",
            "café.py",
        ]
        for path in bad:
            with self.subTest(path=path):
                self._rounds_406((path, "src/core/ok_file-1.py"))
                unsafe, safe = self._gate_and_sanitise()
                self.assertEqual(unsafe, [{"pr": 406, "thread_id": "T406-0", "path": path}])
                self.assertEqual(
                    [t["path"] for t in safe["406"]["threads"]], [None, "src/core/ok_file-1.py"]
                )

    def test_gate_fails_on_a_short_or_missing_commit(self) -> None:
        for label, kwargs in (
            ("thread short", {"thread_commit": "abc123"}),
            ("thread uppercase", {"thread_commit": _OID.upper()}),
            ("round short", {"round_commit": "abc123"}),
            ("round null", {"round_commit": None}),
        ):
            with self.subTest(case=label):
                self._rounds_406(("src/a.py", "src/b.py"), **kwargs)
                res = self._run(self.gate)
                self.assertNotEqual(res.returncode, 0)
                self.assertIn("commit is not a full OID", res.stderr)

    def test_valid_data_passes_unchanged(self) -> None:
        self._rounds_406(("src/a.py", None), thread_commit=None)
        originals = {
            p: json.loads((self.ws / f"outputs/rounds/pr{p}.json").read_text())
            for p in (406, 395, 12)
        }
        unsafe, safe = self._gate_and_sanitise()
        self.assertEqual(unsafe, [])
        self.assertEqual(safe, {str(p): doc for p, doc in originals.items()})
        self.assertEqual(
            json.loads((self.ws / "outputs/rounds/pr406.json").read_text()), originals[406]
        )

    def test_classifier_extract_is_the_sanitised_copy(self) -> None:
        self._rounds_406(("src/$(id).py", "src/a.py"))
        _, safe = self._gate_and_sanitise()
        (self.ws / "outputs/rounds-safe").mkdir()
        res = self._run(self.extract.replace("{pr}", "406"))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(
            json.loads((self.ws / "outputs/rounds-safe/pr406.json").read_text()), safe["406"]
        )
        self.assertNotEqual(self._run(self.extract.replace("{pr}", "999")).returncode, 0)

    def test_unsafe_path_copied_as_the_sanitised_null_passes(self) -> None:
        """The classifier reads rounds-sanitised.json, so a null it copies for an
        unsafe path is correct; Step 4 must compare against that copy."""
        self._rounds_406(("src/$(id).py", "src/a.py"))
        res = self._invariants_after()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(res.stdout.strip(), "true")

    def test_unsafe_path_copied_back_from_the_raw_source_fails(self) -> None:
        self._rounds_406(("src/$(id).py", "src/a.py"))
        res = self._invariants_after({"T406-0": {"path": "src/$(id).py"}})
        self.assertNotEqual(res.returncode, 0)
        self.assertIn('406 T406-0: path "src/$(id).py" copied, input has null', res.stdout)

    def test_safe_path_copied_verbatim_passes_and_altered_fails(self) -> None:
        self._rounds_406(("src/$(id).py", "src/a.py"))
        with self.subTest(case="verbatim"):
            res = self._invariants_after()
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        with self.subTest(case="altered"):
            res = self._invariants_after({"T406-1": {"path": "src/b.py"}})
            self.assertNotEqual(res.returncode, 0)
            self.assertIn('406 T406-1: path "src/b.py" copied, input has "src/a.py"', res.stdout)

    def test_round_is_still_checked_against_the_untouched_source(self) -> None:
        """Only path/line/original_line come from the sanitised copy: a doctored
        round there must not launder a miscopied round."""
        self._index()
        self._classify(406, 2, {"T406-1": {"round": 0, "category": "ROUND0"}})
        self._classify(395, 1)
        safe_file = self.ws / "outputs/rounds-sanitised.json"
        safe = json.loads(safe_file.read_text())
        safe["406"]["threads"][1]["round"] = 0
        safe_file.write_text(json.dumps(safe), encoding="utf-8")
        for cmd in (self.merge, self.counts, self.check):
            self.assertEqual(self._run(cmd).returncode, 0, cmd)
        res = self._run(self.invariants)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn(
            "406 T406-1: category ROUND0 with input round 2; round 0 copied, input has 2",
            res.stdout,
        )

    def test_aggregate_multiset_passes_on_sanitised_data(self) -> None:
        self._rounds_406(("src/$(id).py", "docs/my file.md"))
        _, safe = self._gate_and_sanitise()
        self.assertTrue(all(t["path"] is None for t in safe["406"]["threads"]))
        res = self._invariants_after()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def _propose_line(self, needle: str) -> str:
        (line,) = [
            c
            for c in _jq_lines(_prompts(str(self.ws), mode="rereview")["propose-concerns"])
            if needle in c
        ]
        return line

    def _group(self, clusters: list[dict[str, object]]) -> list[dict[str, object]]:
        self._write("outputs/gap-clusters.json", clusters)
        res = self._run(self._propose_line("rereview-concern-groups.json"))
        self.assertEqual(res.returncode, 0, res.stderr)
        groups: list[dict[str, object]] = json.loads(
            (self.ws / "outputs/rereview-concern-groups.json").read_text()
        )
        return groups

    def test_one_class_in_three_categories_yields_one_group(self) -> None:
        """The live run promoted incomplete-guard-coverage under four categories."""
        procedure = {"procedure": _procedure()}
        pattern = {"pattern": "check-params[^|]*--check", "paths": ["workflows/"]}
        clusters = [
            _cluster(
                "incomplete-guard-coverage",
                "LATE_DISCOVERY",
                ["406", "395"],
                5,
                "security.md",
                procedure,
                ["#406 a.py:1 — x", "#406 a.py:9 — y", "#395 b.py:2 — z"],
            ),
            _cluster(
                "incomplete-guard-coverage",
                "SIBLING",
                ["395", "400"],
                4,
                "collateral-damage.md",
                pattern,
                ["#395 c.py:3 — w", "#400 d.py:4 — v"],
                hits=7,
            ),
            _cluster(
                "incomplete-guard-coverage",
                "FIX_REGRESSION",
                ["400", "412"],
                3,
                "security.md",
                {"structural": "every guard lists its input forms"},
                ["#412 e.py:5 — u"],
            ),
            _cluster(
                "unquoted-shell-var",
                "SIBLING",
                ["406", "412"],
                2,
                "security.md",
                pattern,
                ["#406 f.sh:1 — t"],
            ),
        ]
        groups = {g["class"]: g for g in self._group(clusters)}
        self.assertEqual(set(groups), {"incomplete-guard-coverage", "unquoted-shell-var"})
        g = groups["incomplete-guard-coverage"]
        self.assertEqual(g["cause_categories"], ["FIX_REGRESSION", "LATE_DISCOVERY", "SIBLING"])
        self.assertEqual(g["pr_numbers"], ["395", "400", "406", "412"])
        self.assertEqual(g["occurrences"], 4)
        self.assertEqual(g["thread_count"], 12)
        self.assertEqual(g["cluster_count"], 3)
        self.assertEqual(g["guide_file"], "collateral-damage.md")
        self.assertEqual(g["sweep"], pattern)  # a pattern beats the earlier procedure
        self.assertEqual(g["sweep_hits"], 7)
        examples = g["example_comments"]
        if not isinstance(examples, list):
            self.fail(f"example_comments is {examples!r}")
        self.assertEqual(len(examples), 3)
        self.assertEqual({str(e).split()[0] for e in examples}, {"#395", "#400", "#406"})
        self.assertEqual(groups["unquoted-shell-var"]["cause_categories"], ["SIBLING"])

    def test_group_guide_is_the_most_common_without_collateral(self) -> None:
        sweep = {"structural": "x"}
        clusters = [
            _cluster("k", "SIBLING", ["1"], 1, "tests.md", sweep, []),
            _cluster("k", "LATE_DISCOVERY", ["2"], 1, "security.md", sweep, []),
            _cluster(
                "k", "FIX_REGRESSION", ["3"], 1, "security.md", {"procedure": _procedure()}, []
            ),
        ]
        (g,) = self._group(clusters)
        self.assertEqual(g["guide_file"], "security.md")
        self.assertEqual(g["sweep"], sweep)  # structural beats procedure
        self.assertIsNone(g["sweep_hits"])

    def test_proposal_id_gate(self) -> None:
        gate = self._propose_line("collides with a known concern id")
        self._write("outputs/known-concern-ids.json", ["unquoted-shell-var-in-stage"])
        good = [
            {"concern_id": "guard-input-forms-listed", "class": "incomplete-guard-coverage"},
            {"concern_id": "topic-entry"},
        ]  # topics entries carry no class
        self._write("outputs/proposed-concerns.json", good)
        res = self._run(gate)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(res.stdout.strip(), "true")
        bad = {
            "duplicate id": (
                [*good, {"concern_id": "guard-input-forms-listed", "class": "other-class"}],
                "guard-input-forms-listed: proposed 2 times",
            ),
            "known id": (
                [*good, {"concern_id": "unquoted-shell-var-in-stage"}],
                "unquoted-shell-var-in-stage: collides with a known concern id",
            ),
            "same class twice": (
                [*good, {"concern_id": "second-id", "class": "incomplete-guard-coverage"}],
                "class incomplete-guard-coverage: 2 proposals, expected 1",
            ),
            "missing id": ([*good, {"class": "z"}], "?: concern_id is missing"),
        }
        for label, (doc, needle) in bad.items():
            with self.subTest(case=label):
                self._write("outputs/proposed-concerns.json", doc)
                res = self._run(gate)
                self.assertNotEqual(res.returncode, 0)
                self.assertIn(needle, res.stdout)

    def _sweep_gate(self, stage: str, file: str) -> str:
        prompts = _prompts(str(self.ws), mode="rereview")
        (line,) = [
            c for c in _jq_lines(prompts[stage]) if f"outputs/{file}" in c and "structural" in c
        ]
        return line

    def test_sweep_gate_accepts_data_and_refuses_shell_or_unsafe_paths(self) -> None:
        gate = self._sweep_gate("cluster-gaps", "gap-clusters.json")
        good = [
            {
                "class": "a",
                "sweep": {
                    "pattern": "check-params[^|]*--check",
                    "paths": ["workflows/", "src/core"],
                },
            },
            {
                "class": "b",
                "sweep": {"structural": "every isolated stage that names the workspace"},
            },
        ]
        self._write("outputs/gap-clusters.json", good)
        res = self._run(gate)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        bad_sweeps = {
            "command-string": "grep -rnE 'x' workflows/; id",
            "dotdot": {"pattern": "x", "paths": ["workflows/../../etc"]},
            "absolute": {"pattern": "x", "paths": ["/etc"]},
            "home": {"pattern": "x", "paths": ["~/x"]},
            "option": {"pattern": "x", "paths": ["-rf"]},
            "substitution": {"pattern": "x", "paths": ["src/$(id)"]},
            "github": {"pattern": "x", "paths": [".github/workflows"]},
            "claude": {"pattern": "x", "paths": [".claude/settings.json"]},
            "git-segment": {"pattern": "x", "paths": ["src/.GIT/hooks"]},
            "envrc": {"pattern": "x", "paths": ["src/.envrc"]},
            "no-paths": {"pattern": "x", "paths": []},
            "extra-key": {"pattern": "x", "paths": ["src"], "cmd": "id"},
            "empty-structural": {"structural": ""},
            "single-quote": {"pattern": "it's", "paths": ["src"]},
            "newline": {"pattern": "a\nb", "paths": ["src"]},
        }
        for label, sweep in bad_sweeps.items():
            with self.subTest(case=label):
                self._write("outputs/gap-clusters.json", [*good, {"class": label, "sweep": sweep}])
                res = self._run(gate)
                self.assertNotEqual(res.returncode, 0)
                self.assertIn(f"{label}: ", res.stdout)
                self.assertNotIn("a: ", res.stdout)

    def test_proposal_gate_is_the_cluster_gate(self) -> None:
        cluster = self._sweep_gate("cluster-gaps", "gap-clusters.json")
        proposal = self._sweep_gate("propose-concerns", "proposed-concerns.json")
        self.assertIn('has("procedure")', cluster)
        self.assertEqual(
            proposal,
            cluster.replace("gap-clusters.json", "proposed-concerns.json").replace(
                '(.class // "?")', '(.concern_id // "?")'
            ),
        )

    def _gate_both(
        self, entry_sweep: dict[str, object], label: str
    ) -> list[subprocess.CompletedProcess[str]]:
        """Run the cluster gate and the proposal gate over one extra entry."""
        results = []
        for stage, file, key in (
            ("cluster-gaps", "gap-clusters.json", "class"),
            ("propose-concerns", "proposed-concerns.json", "concern_id"),
        ):
            gate = self._sweep_gate(stage, file)
            self._write(
                f"outputs/{file}",
                [
                    {key: "a", "sweep": {"pattern": "x", "paths": ["src"]}},
                    {key: label, "sweep": entry_sweep},
                ],
            )
            results.append(self._run(gate))
        return results

    def test_sweep_gate_accepts_a_valid_procedure(self) -> None:
        for res in self._gate_both({"procedure": _procedure()}, "guard"):
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertEqual(res.stdout.strip(), "true")

    def test_worked_example_in_the_prompt_passes_the_gate(self) -> None:
        """The example R5 teaches must itself be a valid procedure."""
        text = _prompts(str(self.ws), mode="rereview")["cluster-gaps"]
        (line,) = [
            ln.strip()
            for ln in text.splitlines()
            if ln.strip().startswith('{"procedure": {"trigger": "a function')
        ]
        for res in self._gate_both(json.loads(line), "example"):
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_sweep_gate_refuses_non_mechanical_procedures(self) -> None:
        steps = _STEPS
        bad = {
            "one-step": _procedure(steps=steps[:1]),
            "seven-steps": _procedure(steps=[f"Is item {i} tested?" for i in range(7)]),
            "no-steps": _procedure(steps=[]),
            "empty-step": _procedure(steps=[steps[0], ""]),
            "blank-step": _procedure(steps=[steps[0], "   "]),
            "not-a-question": _procedure(steps=[steps[0], "List every entry point."]),
            "non-string-step": _procedure(steps=[steps[0], 3]),
            "judgement": _procedure(steps=[steps[0], "Was the guard checked carefully?"]),
            "accuracy": _procedure(evidence="review for accuracy"),
            "blank-trigger": _procedure(trigger=" "),
            "no-trigger": {k: v for k, v in _procedure().items() if k != "trigger"},
            "no-evidence": {k: v for k, v in _procedure().items() if k != "evidence"},
            "extra-key": {**_procedure(), "cmd": "id"},
            "steps-as-string": _procedure(steps="Is it tested?"),
        }
        for label, proc in bad.items():
            with self.subTest(case=label):
                for res in self._gate_both({"procedure": proc}, label):
                    self.assertNotEqual(res.returncode, 0)
                    self.assertIn(f"{label}: ", res.stdout)
                    self.assertNotIn("a: ", res.stdout)
        with self.subTest(case="procedure-beside-pattern"):
            for res in self._gate_both(
                {"procedure": _procedure(), "pattern": "x", "paths": ["src"]}, "mixed"
            ):
                self.assertNotEqual(res.returncode, 0)

    def _enforcement_lines(self) -> tuple[str, str]:
        text = _prompts(str(self.ws), mode="rereview")["cluster-gaps"]
        lines = [c for c in _jq_lines(text) if "outputs/enforcement-gaps.json" in c]
        (gate,) = [c for c in lines if "--slurpfile k" in c]
        (table,) = [c for c in lines if "None." in c]
        return gate, table

    def test_enforcement_gap_gate_requires_a_known_concern_and_two_prs(self) -> None:
        gate, _ = self._enforcement_lines()
        self._write(
            "outputs/known-concern-ids.json",
            ["stale-prose-after-behavior-change", "silent-failure"],
        )
        self._write("outputs/enforcement-gaps.json", [])
        self.assertEqual(self._run(gate).returncode, 0)
        self._write("outputs/enforcement-gaps.json", [_gap()])
        res = self._run(gate)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        bad = {
            "unknown-id": _gap(concern_id="unknown-id"),
            "one-pr": _gap(concern_id="silent-failure", pr_numbers=["406", "406"]),
            "bad-guide": _gap(concern_id="silent-failure", guide_file="../x.md"),
            "no-example": _gap(concern_id="silent-failure", example=""),
        }
        for label, entry in bad.items():
            with self.subTest(case=label):
                self._write("outputs/enforcement-gaps.json", [_gap(), entry])
                res = self._run(gate)
                self.assertNotEqual(res.returncode, 0)
                self.assertEqual(res.stdout.count("\n"), 2, res.stdout)  # one bad line, then false

    def test_enforcement_gap_table_is_rendered_by_jq(self) -> None:
        _, table = self._enforcement_lines()
        self._write("outputs/enforcement-gaps.json", [])
        self.assertEqual(self._run(table).stdout.strip(), "None.")
        self._write("outputs/enforcement-gaps.json", [_gap(example="a.md:3 — x | y")])
        res = self._run(table)
        self.assertEqual(res.returncode, 0, res.stderr)
        rows = res.stdout.splitlines()
        self.assertEqual(len(rows), 3)
        self.assertEqual(
            rows[2],
            "| `stale-prose-after-behavior-change` | patterns.md | doc-claims-drift-from-code"
            " | COLLATERAL_DOC | 406, 395 | 8 | a.md:3 — x   y |",
        )


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
