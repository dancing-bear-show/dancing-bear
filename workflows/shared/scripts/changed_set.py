"""Parse ``git status --porcelain=v1 -z`` output into the set of changed paths.

Usage: changed_set.py STATUS.z WORKSPACE BASELINE_PATHS_JSON_OR_DASH > OUT.json

Prints ``{"paths": [...]}``: every modified, added or untracked path. A rename
contributes both its new and its old path (the old path is a deletion); a copy
contributes only the new path. ``__pycache__``, ``.pyc``, ``out/``, ``outputs/``
and workspace paths are dropped, as is every path in the baseline JSON
(``{"paths": [...]}``); pass ``-`` for no baseline.

Stdlib only so it runs under ``./bin/py -I`` with no repo imports.
"""

import json
import os
import sys
from collections.abc import Iterator


def _is_pair(entry: bytes) -> bool:
    """True when the entry's status is a rename or copy (a second path follows)."""
    return entry[0:1] in (b"R", b"C") or entry[1:2] in (b"R", b"C")


def parse_status(raw: bytes) -> list[str]:
    """Return every path named in NUL-separated porcelain v1 output."""
    tokens: Iterator[bytes] = iter(raw.split(b"\0"))
    paths: list[bytes] = []
    for entry in tokens:
        if len(entry) <= 3:
            continue
        second = next(tokens, b"") if _is_pair(entry) else b""
        paths.append(entry[3:])
        if b"R" in entry[:2]:
            paths.append(second)
    return [p.decode("utf-8", "surrogateescape") for p in paths]


def filter_paths(paths: list[str], workspace: str, baseline: set[str]) -> list[str]:
    """Drop noise, workspace paths and baseline paths; return sorted unique paths."""
    ws = os.path.relpath(workspace).rstrip("/") + "/"
    skipped_prefixes = ("out/", "outputs/", ws)
    return sorted(
        {
            p
            for p in paths
            if "__pycache__" not in p
            and not p.endswith(".pyc")
            and not p.startswith(skipped_prefixes)
            and p not in baseline
        }
    )


def load_baseline(arg: str) -> set[str]:
    """Read the baseline path set from a JSON file, or an empty set for ``-``."""
    if arg == "-":
        return set()
    with open(arg, encoding="utf-8") as fh:
        return set(json.load(fh)["paths"])


def main(argv: list[str]) -> int:
    """CLI entry: STATUS.z WORKSPACE BASELINE_OR_DASH; JSON on stdout."""
    if len(argv) != 3:
        sys.stderr.write("usage: changed_set.py STATUS.z WORKSPACE BASELINE_PATHS_JSON_OR_DASH\n")
        return 2
    with open(argv[0], "rb") as fh:
        raw = fh.read()
    keep = filter_paths(parse_status(raw), argv[1], load_baseline(argv[2]))
    json.dump({"paths": keep}, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
