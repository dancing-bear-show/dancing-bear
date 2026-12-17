"""Classify coverage targets as new/modified, measured or excluded by config.

Usage: coverage_classify.py COVERAGE_JSON BASE_HEAD_OR_DASH TARGETS_JSON

COVERAGE_JSON is ``coverage json`` output, BASE_HEAD_OR_DASH the commit the
branch started from (``-`` when unknown: nothing is "new" and changed lines
are not computed), TARGETS_JSON ``{"targets": [paths]}``. ``.coveragerc`` is
read from the current directory for its ``[run] omit`` patterns.

Prints ``{"files": [row, ...]}`` with one row per target: ``path``,
``excluded_by_config`` (coverage did NOT report it and an omit pattern matches
- a file coverage reported is always measured), ``measured``, ``new`` (absent
at BASE_HEAD), ``whole_pct``, ``changed_executable``, ``changed_missing`` and
``changed_pct`` (the last four are null when unmeasured).

Stdlib only so it runs under ``./bin/py -I`` with no repo imports.
"""

import configparser
import fnmatch
import json
import re
import subprocess  # nosec B404 - fixed git argv only, no shell
import sys
from typing import Any

_HUNK_RE = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", re.M)


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603 B607 - fixed git argv built from repo paths, no shell
        ["git", *args], capture_output=True, text=True
    )


def changed_lines(base: str, path: str) -> set[int]:
    """Line numbers in the working tree for ``path`` that differ from ``base``."""
    diff = _git("diff", "--no-color", "--no-ext-diff", "--no-renames", "-U0", base, "--", path)
    lines: set[int] = set()
    for m in _HUNK_RE.finditer(diff.stdout):
        start = int(m.group(1))
        lines.update(range(start, start + int(m.group(2) or 1)))
    return lines


def omit_patterns(rcfile: str = ".coveragerc") -> list[str]:
    """Return the ``[run] omit`` patterns from the coverage config."""
    cp = configparser.ConfigParser()
    cp.read(rcfile)
    return cp.get("run", "omit", fallback="").split()


def _is_new(base: str, path: str) -> bool:
    return base != "-" and _git("cat-file", "-e", base + ":" + path).returncode != 0


def _line_stats(entry: dict[str, Any], changed: set[int]) -> dict[str, Any]:
    executed = set(entry["executed_lines"])
    missing = set(entry["missing_lines"])
    exec_changed = changed & (executed | missing)
    pct = 100.0
    if exec_changed:
        pct = round(100.0 * len(changed & executed) / len(exec_changed), 1)
    return {
        "whole_pct": entry["summary"]["percent_covered"],
        "changed_executable": len(exec_changed),
        "changed_missing": sorted(changed & missing),
        "changed_pct": pct,
    }


def classify(
    path: str,
    entry: dict[str, Any] | None,
    changed: set[int],
    base: str,
    omit: list[str],
) -> dict[str, Any]:
    """Build the classification row for one target path."""
    row: dict[str, Any] = {
        "path": path,
        "excluded_by_config": entry is None and any(fnmatch.fnmatch(path, o) for o in omit),
        "measured": entry is not None,
        "new": _is_new(base, path),
    }
    if entry is None:
        row.update(whole_pct=None, changed_executable=None, changed_missing=None, changed_pct=None)
    else:
        row.update(_line_stats(entry, changed))
    return row


def main(argv: list[str]) -> int:
    """CLI entry: COVERAGE_JSON BASE_HEAD_OR_DASH TARGETS_JSON; JSON on stdout."""
    if len(argv) != 3:
        sys.stderr.write(
            "usage: coverage_classify.py COVERAGE_JSON BASE_HEAD_OR_DASH TARGETS_JSON\n"
        )
        return 2
    base = argv[1]
    with open(argv[0], encoding="utf-8") as fh:
        cov = json.load(fh)["files"]
    with open(argv[2], encoding="utf-8") as fh:
        targets = json.load(fh)["targets"]
    omit = omit_patterns()
    rows = [
        classify(p, cov.get(p), changed_lines(base, p) if base != "-" else set(), base, omit)
        for p in targets
    ]
    json.dump({"files": rows}, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
