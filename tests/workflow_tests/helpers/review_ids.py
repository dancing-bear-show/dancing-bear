"""Shared constants, builders and base classes for the review_ids test modules."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import unittest
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from core.overview_paths import file_id as parser_file_id
from tests.fixtures import TempDirMixin

__all__ = [
    "KNOWN_BODY",
    "KNOWN_FINGERPRINT",
    "REAL_ID_A",
    "REAL_ID_B",
    "REAL_ID_TRAILING_DASH",
    "UNLINKED_A",
    "UNLINKED_B",
    "_ABSENT",
    "_JsonFiles",
    "_WRAPPER_TIMEOUT_S",
    "_call",
    "_entry",
    "_fetched",
    "_ids",
    "_index",
]

#: Cap on the wrapper subprocess: a hung wrapper must not hang the suite.
_WRAPPER_TIMEOUT_S = 60


#: A fixed body exercising every normalisation step: CRLF, tabs, runs of
#: spaces, a blank line, leading/trailing whitespace on lines and on the whole.
KNOWN_BODY = "First   line\twith  tabs  \r\n\r\n   indented   second line\r\nthird line   \n\n"


#: Computed ONCE with the exact expression the workflow specified:
#:   sha256("\n".join(" ".join(line.split()) for line in
#:          body.replace("\r\n", "\n").split("\n")).strip().encode("utf-8")).hexdigest()
#: Values recorded by earlier runs are compared against this algorithm, so
#: this pin is what stops a "cleanup" from silently changing it.
KNOWN_FINGERPRINT = "4e0f866081ac2e316851cb8aed1ccadedf2a8bd3dea4c4df2bf74be8ecd86005"


#: Real thread ids from PR #391. Note the trailing dash on the first.
REAL_ID_TRAILING_DASH = "PRRT_kwDOQr1kjM6k7gn-"


REAL_ID_A = "PRRT_kwDOQr1kjM6k6s65"


REAL_ID_B = "PRRT_kwDOQr1kjM6k67nb"


#: Unlinked overview ids that sanitise to the same characters; only
#: file_id's hash suffix keeps their result files apart.
UNLINKED_A = "unlinked:src/a/b.py:10"


UNLINKED_B = "unlinked:src/a-b.py:10"


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def _fetched(
    thread_id: str | None, path: str | None, line: int | None, *, db_id: int | None, body: str
) -> dict[str, Any]:
    return {
        "thread_id": thread_id,
        "path": path,
        "line": line,
        "comments": [{"author": "bot", "body": body, "database_id": db_id}],
    }


_ABSENT = object()


def _entry(
    finding_id: object, file_id: object = _ABSENT, thread_id: str | None = None
) -> dict[str, Any]:
    """A fix-index entry. file_id defaults to the parser's real file_id(id).
    Pass _ABSENT as finding_id to leave ``id`` out; any explicit file_id,
    None included, is written as given."""
    entry: dict[str, Any] = {"thread_id": thread_id}
    if finding_id is not _ABSENT:
        entry["id"] = finding_id
    if file_id is _ABSENT and isinstance(finding_id, str):
        entry["file_id"] = parser_file_id(finding_id)
    elif file_id is not _ABSENT:
        entry["file_id"] = file_id
    return entry


def _index(*groups: Sequence[dict[str, Any]], paths: Sequence[str] = ()) -> dict[str, Any]:
    """Build a fix-index.json with one item per group of entries. Group i's
    file is paths[i], or f{i}.py when no paths are given."""
    return {
        "total": len(groups),
        "items": [
            {
                "index": str(i),
                "data": {"path": paths[i] if paths else f"f{i}.py", "threads": list(entries)},
            }
            for i, entries in enumerate(groups)
        ],
    }


def _ids(*ids: str) -> list[dict[str, Any]]:
    return [_entry(i) for i in ids]


class _JsonFiles(TempDirMixin, unittest.TestCase):
    """Temp dir plus a JSON writer. The dir name carries a space, like
    ``Application Support``, so path handling is exercised too."""

    def setUp(self) -> None:
        super().setUp()
        self.root = Path(self.tmpdir) / "Application Support"
        self.root.mkdir()

    def write(self, name: str, doc: object) -> str:
        path = self.root / name
        path.write_text(json.dumps(doc), encoding="utf-8")
        return str(path)

    def read(self, name: str) -> Any:
        return json.loads((self.root / name).read_text(encoding="utf-8"))


def _call(
    handler: Callable[[argparse.Namespace], int], args: argparse.Namespace
) -> tuple[int, str, str]:
    """Run a handler, returning (exit status, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = handler(args)
    return code, out.getvalue(), err.getvalue()
