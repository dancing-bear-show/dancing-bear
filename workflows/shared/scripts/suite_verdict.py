"""Judge a unittest run from its log, exit code and optional baseline.

Usage: suite_verdict.py LOG EXIT_CODE BASE_JSON_OR_DASH

Prints JSON with ``green``, ``reason``, ``ran``, ``failing`` (every failure
header), ``new`` (headers not in the baseline) and ``accounted`` (a ``Ran N``
line is present and the failure headers match the failure count).
BASE_JSON is a file holding ``baseline_failing_tests``; ``-`` means none, so
every failure header is new. A missing exit-code file must be passed as a
non-zero code, never 0.

A run is green only if a ``Ran N tests`` line has N > 0 AND the final status
line starts with ``OK`` AND the exit code is 0; or, failing that, every
failure header is in the baseline and the header count equals the failure
count on the ``FAILED (...)`` line.

Stdlib only so it runs under ``./bin/py -I`` with no repo imports.
"""

import json
import re
import sys
from dataclasses import dataclass

_RAN_RE = re.compile(r"Ran (\d+) test")
_STATUS_RE = re.compile(r"(OK|FAILED)( |$)")
_HEADER_RE = re.compile(r"(FAIL|ERROR|UNEXPECTED SUCCESS): [^ ]+ \([A-Za-z0-9_.]+\)")
_COUNT_RE = re.compile(r"([a-z ]+)=(\d+)")
_COUNTED = ("failures", "errors", "unexpected successes")


@dataclass(frozen=True)
class Verdict:
    """Outcome of judging one test run."""

    green: bool
    reason: str
    ran: int
    failing: list[str]
    new: list[str]
    accounted: bool


def failure_count(status_line: str) -> int:
    """Sum the failure-type counters on a ``FAILED (...)`` status line."""
    counts = {k.strip(): int(v) for k, v in _COUNT_RE.findall(status_line)}
    return sum(counts.get(k, 0) for k in _COUNTED)


def _reason(green: bool, baseline_only: bool, has_ran: bool) -> str:
    if green:
        return "green"
    if baseline_only:
        return "baseline-only failures"
    if not has_ran:
        return "no Ran N tests line"
    return "new or unparsed failure, count mismatch, or exit code mismatch"


def judge(lines: list[str], exit_code: str, baseline: set[str]) -> Verdict:
    """Apply the verdict rule to a run's log lines."""
    ran = [int(m.group(1)) for line in lines if (m := _RAN_RE.match(line))]
    statuses = [line for line in lines if _STATUS_RE.match(line)]
    headers = [m.group(0) for line in lines if (m := _HEADER_RE.match(line))]
    last = statuses[-1] if statuses else ""
    new = sorted(set(headers) - baseline)
    has_ran = bool(ran) and ran[-1] > 0
    green = has_ran and last.startswith("OK") and exit_code.strip() == "0"
    accounted = (
        has_ran
        and last.startswith("FAILED")
        and failure_count(last) > 0
        and len(headers) == failure_count(last)
    )
    baseline_only = accounted and not new
    return Verdict(
        green=bool(green or baseline_only),
        reason=_reason(bool(green), bool(baseline_only), has_ran),
        ran=ran[-1] if ran else 0,
        failing=sorted(set(headers)),
        new=new,
        accounted=bool(accounted),
    )


def load_baseline(arg: str) -> set[str]:
    """Read ``baseline_failing_tests`` from a JSON file, or an empty set for ``-``."""
    if arg == "-":
        return set()
    with open(arg, encoding="utf-8") as fh:
        return set(json.load(fh).get("baseline_failing_tests", []))


def main(argv: list[str]) -> int:
    """CLI entry: LOG EXIT_CODE BASE_JSON_OR_DASH; JSON on stdout."""
    if len(argv) != 3:
        sys.stderr.write("usage: suite_verdict.py LOG EXIT_CODE BASE_JSON_OR_DASH\n")
        return 2
    with open(argv[0], errors="replace", encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    verdict = judge(lines, argv[1], load_baseline(argv[2]))
    json.dump(verdict.__dict__, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
