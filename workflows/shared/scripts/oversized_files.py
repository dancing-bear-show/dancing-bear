"""List Python files the branch created or grew past a line-count threshold.

Usage: oversized_files.py BASE_REF SOURCE_THRESHOLD TEST_THRESHOLD
           [BRANCH_JSON_OR_DASH] > OUT.json

Run from the repo root. The changed set is the union of committed changes
(``git diff BASE...HEAD``), uncommitted edits and untracked files; only existing
``*.py`` files under ``src/`` or ``tests/`` are examined (``__pycache__`` is
dropped). A path under ``tests/`` uses TEST_THRESHOLD, any other SOURCE_THRESHOLD.
Lines are counted like ``wc -l`` (newline characters).

Every path at or over its threshold is classified against BASE_REF:
  new          absent at base
  crossed      under the threshold at base
  preexisting  already at or over the threshold at base

``new`` and ``crossed`` go to ``split_candidates``; ``preexisting`` goes to
``report_only`` (splitting a monster the branch merely touched would balloon the
change). An unresolvable base is an error, never "nothing changed".

The optional 4th argument names a ``branch.json`` (a run's recorded baseline).
When it is a path to an existing file whose string ``baseline_head`` is
non-empty, that ref is the base (``"base_source": "branch.json"``); with ``-``,
a missing file, or a missing/empty key, BASE_REF is used (``"param"``). A file
that exists but is not a JSON object, or whose ``baseline_head`` is not a
non-empty string of the right type or does not resolve, is an error; there is
no silent fallback.

Prints ``{"base", "base_source", "source_threshold", "test_threshold",
"split_candidates", "report_only", "checked"}``; both lists are sorted by path and hold
``{"path", "kind", "lines", "base_lines", "status"}``.

Stdlib only so it runs under ``./bin/py -I`` with no repo imports.
"""

import json
import subprocess  # nosec B404 - runs fixed git argv lists only, never a shell
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

ROOTS = ("src/", "tests/")
TEST_ROOT = "tests/"


@dataclass(frozen=True)
class Finding:
    path: str
    kind: str
    lines: int
    base_lines: int | None
    status: str


class GitError(RuntimeError):
    """A git invocation failed."""


def _git(*args: str) -> bytes:
    proc = subprocess.run(  # nosec B603 B607 - fixed git argv, no shell, no user-built command string
        ["git", *args], capture_output=True, check=False
    )
    if proc.returncode != 0:
        raise GitError(proc.stderr.decode("utf-8", "replace").strip() or f"git {args[0]} failed")
    return proc.stdout


def _split_z(raw: bytes) -> set[str]:
    return {p.decode("utf-8", "surrogateescape") for p in raw.split(b"\0") if p}


def resolve_base(base: str) -> None:
    """Raise GitError unless BASE names a commit."""
    try:
        _git("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
    except GitError as exc:
        raise GitError(f"base ref {base!r} does not resolve to a commit ({exc})") from exc


def changed_paths(base: str) -> set[str]:
    """Union of committed (BASE...HEAD), uncommitted and untracked paths."""
    return (
        _split_z(_git("diff", "--name-only", "-z", f"{base}...HEAD"))
        | _split_z(_git("diff", "--name-only", "-z", "HEAD"))
        | _split_z(_git("ls-files", "--others", "--exclude-standard", "-z"))
    )


def is_candidate_path(path: str) -> bool:
    """True for a ``*.py`` file under src/ or tests/ outside ``__pycache__``."""
    return path.endswith(".py") and path.startswith(ROOTS) and "__pycache__" not in path


def count_lines(data: bytes) -> int:
    return data.count(b"\n")


def base_line_count(base: str, path: str) -> int | None:
    """Line count of ``path`` at BASE, or None when absent there."""
    try:
        _git("cat-file", "-e", f"{base}:{path}")
    except GitError:
        return None
    return count_lines(_git("show", f"{base}:{path}"))


def classify(lines: int, base_lines: int | None, threshold: int) -> str | None:
    """Status of a file against its threshold; None when under it."""
    if lines < threshold:
        return None
    if base_lines is None:
        return "new"
    return "crossed" if base_lines < threshold else "preexisting"


def choose_base(base_ref: str, branch_json: str) -> tuple[str, str]:
    """Pick the base: branch.json ``baseline_head`` when recorded, else BASE_REF.

    Returns ``(ref, source)`` with source ``"branch.json"`` or ``"param"``.
    Raises GitError for a file that exists but cannot be used.
    """
    path = Path(branch_json)
    if branch_json == "-" or not path.is_file():
        return base_ref, "param"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GitError(f"{branch_json} is not valid JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise GitError(f"{branch_json} is not a JSON object")
    head = data.get("baseline_head")
    if head is None or head == "":
        return base_ref, "param"
    if not isinstance(head, str):
        raise GitError(f"{branch_json}: baseline_head must be a string")
    return head, "branch.json"


def scan(
    base: str,
    source_threshold: int,
    test_threshold: int,
    base_source: str = "param",
) -> dict:
    """Examine the changed set and build the report."""
    resolve_base(base)
    candidates: list[Finding] = []
    report_only: list[Finding] = []
    checked = 0
    for path in sorted(p for p in changed_paths(base) if is_candidate_path(p)):
        target = Path(path)
        if not target.is_file():
            continue
        checked += 1
        is_test = path.startswith(TEST_ROOT)
        lines = count_lines(target.read_bytes())
        base_lines = base_line_count(base, path)
        status = classify(lines, base_lines, test_threshold if is_test else source_threshold)
        if status is None:
            continue
        finding = Finding(path, "test" if is_test else "source", lines, base_lines, status)
        (report_only if status == "preexisting" else candidates).append(finding)
    return {
        "base": base,
        "base_source": base_source,
        "source_threshold": source_threshold,
        "test_threshold": test_threshold,
        "split_candidates": [asdict(f) for f in candidates],
        "report_only": [asdict(f) for f in report_only],
        "checked": checked,
    }


def main(argv: list[str]) -> int:
    """CLI entry: BASE_REF SOURCE_THRESHOLD TEST_THRESHOLD [BRANCH_JSON]; JSON on stdout."""
    usage = (
        "usage: oversized_files.py BASE_REF SOURCE_THRESHOLD TEST_THRESHOLD [BRANCH_JSON_OR_DASH]\n"
    )
    if len(argv) not in (3, 4) or not (argv[1].isdigit() and argv[2].isdigit()):
        sys.stderr.write(usage)
        return 2
    try:
        base, base_source = choose_base(argv[0], argv[3] if len(argv) == 4 else "-")
        report = scan(base, int(argv[1]), int(argv[2]), base_source)
    except GitError as exc:
        sys.stderr.write(f"oversized_files.py: {exc}\n")
        return 1
    json.dump(report, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
