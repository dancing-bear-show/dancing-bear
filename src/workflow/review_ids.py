"""Identity checks for the review-fix-threads workflow, as tested code.

These checks used to be Python snippets embedded in the workflow YAML, which an
LLM agent re-typed and executed at run time. No test ever ran them, and the
body fingerprint in particular was reproduced verbatim in three stages that had
to agree byte-for-byte -- three agents re-implementing one hash can disagree,
one tested implementation cannot.

These live in this package's ``review_*`` modules, each behind a ``./bin/workflow``
subcommand; this one holds the shared readers, fingerprints and the fix-index gate:

* :func:`body_fingerprint` -- the fallback discriminator for a review thread.
* :func:`check_fix_index` -- every fixer writes ``fixes/<file_id>.json`` and
  aggregation matches it back by ``id``, so an id or file_id that is missing,
  repeated, or (for file_id) not filename-safe loses or misplaces a result.
  It also refuses a file owned by two items (``path`` or ``extra_paths``).
* :func:`check_thread_ids` -- the id-coherence gate: triage has been observed
  shifting thread ids by one position and fabricating one, and a shifted id
  resolves the wrong thread successfully rather than erroring.
* :func:`aggregate_fix_results` -- merges ``fixes/<file_id>.json`` into
  fix-results.json, crediting a result only when its identity checks out.

Inputs are always read from workspace JSON files by path. Nothing a reviewer
or an LLM wrote is ever taken from the command line, and diagnostics name an
offending entry by its POSITION in the file, never by echoing its value: a
rejected id, file_id or thread_id is untrusted text by definition.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workflow.param_guard import load_params

#: Allowlist for a fix-index file_id. It becomes a filename, and an LLM stage
#: builds the index, so only this narrow shape is accepted. Every legitimate
#: file_id already fits it: core.overview_paths.file_id replaces everything
#: outside ``[A-Za-z0-9._-]`` and appends a hash, and every id starts with an
#: alphanumeric (``PRRT_``, ``unlinked:``, ``comment:``). The alphanumeric first
#: character rules out ``.``/``..``/hidden names and a leading ``-`` read as an
#: option. Do not widen it into a denylist.
FILE_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")


def body_fingerprint(body: str) -> str:
    """Return the sha256 fingerprint of a review comment body.

    Normalise CRLF, collapse whitespace WITHIN each line to single spaces, keep
    line structure, strip the whole, encode UTF-8. It does NOT collapse
    newlines. The algorithm is pinned by a known-answer test: values recorded
    by an earlier run are compared against this one, so any change to it
    silently fails every comparison.
    """
    normalised = "\n".join(
        " ".join(line.split()) for line in body.replace("\r\n", "\n").split("\n")
    ).strip()
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()


def _list_at(doc: dict[str, Any], key: str, path: str | Path) -> list[Any]:
    value = doc.get(key)
    if not isinstance(value, list):
        raise ValueError(f"{path}: {key!r} is not a JSON list")
    return value


def _first_comment(thread: dict[str, Any]) -> dict[str, Any]:
    comments = thread.get("comments")
    if isinstance(comments, list) and comments and isinstance(comments[0], dict):
        return comments[0]
    return {}


# ---------------------------------------------------------------------------
# Fingerprints
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ThreadFingerprint:
    """The discriminators for one threads.json entry, by position."""

    index: int
    thread_id: str | None
    database_id: int | str | None
    body_fingerprint: str | None


def thread_fingerprints(threads_path: str | Path) -> list[ThreadFingerprint]:
    """Compute the first-comment fingerprint of every thread in threads.json.

    Raises:
        ValueError: if the file is unreadable or not the expected shape.
    """
    threads = _list_at(load_params(threads_path, key=None), "threads", threads_path)
    rows: list[ThreadFingerprint] = []
    for index, thread in enumerate(threads):
        if not isinstance(thread, dict):
            raise ValueError(f"{threads_path}: threads[{index}] is not a JSON object")
        first = _first_comment(thread)
        body = first.get("body")
        thread_id = thread.get("thread_id")
        rows.append(
            ThreadFingerprint(
                index=index,
                thread_id=thread_id if isinstance(thread_id, str) else None,
                database_id=_db_id(first.get("database_id")),
                body_fingerprint=body_fingerprint(body) if isinstance(body, str) else None,
            )
        )
    return rows


# ---------------------------------------------------------------------------
# fix-index gate: id and file_id
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FixIndexResult:
    """Outcome of the fix-index gate. ``ok`` is the contract.

    Each failure names an entry by position only; the value itself is never
    included, because a rejected id or file_id is untrusted text.
    """

    checked: int
    failures: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.failures


def _index_entries(index_path: str | Path) -> list[tuple[str, dict[str, Any]]]:
    """Return ``(position, entry)`` for every finding in a fix-index.json.

    Raises:
        ValueError: if the file is unreadable or not the expected shape.
    """
    items = _list_at(load_params(index_path, key=None), "items", index_path)
    entries: list[tuple[str, dict[str, Any]]] = []
    for i, item in enumerate(items):
        data = item.get("data") if isinstance(item, dict) else None
        if not isinstance(data, dict) or not isinstance(data.get("threads"), list):
            raise ValueError(f"{index_path}: items[{i}].data.threads is not a JSON list")
        for j, entry in enumerate(data["threads"]):
            entries.append(
                (f"items[{i}].data.threads[{j}]", entry if isinstance(entry, dict) else {})
            )
    return entries


def check_fix_index(index_path: str | Path) -> FixIndexResult:
    """Validate every finding's ``id`` and ``file_id`` in a fix-index.json.

    ``id`` must be a non-empty string, unique across the whole index: it is
    what aggregation matches a result back to. ``file_id`` must be a string,
    unique, and match :data:`FILE_ID_PATTERN` in full: it names the result
    file, so a repeat makes one fixer overwrite another's result. Several
    missing values are reported as missing, never as duplicates of one another.

    Raises:
        ValueError: if the file is unreadable or not the expected shape.
    """
    entries = _index_entries(index_path)
    failures: list[str] = _ownership_failures(index_path)
    seen_ids: dict[str, str] = {}
    seen_files: dict[str, str] = {}
    for where, entry in entries:
        for failure in (
            _unique_string_failure("id", entry.get("id"), where, seen_ids, None),
            _unique_string_failure(
                "file_id", entry.get("file_id"), where, seen_files, FILE_ID_PATTERN
            ),
        ):
            if failure:
                failures.append(failure)
    return FixIndexResult(checked=len(entries), failures=tuple(failures))


def item_owned_paths(data: dict[str, Any], where: str) -> list[str]:
    """The files one fix-index item's fixer owns: ``path`` plus ``extra_paths``.

    ``extra_paths`` is optional. refix-dispatch adds it when a blocking sweep
    finding sits in a file other than the item's own, so the retry can fix it
    instead of the orchestrator editing that file by hand -- an edit no fixer
    reported, which check-unlisted then (correctly) refuses to commit.

    Raises:
        ValueError: if ``extra_paths`` is present and not a list of strings.
    """
    owned = [data["path"]] if isinstance(data.get("path"), str) else []
    extra = data.get("extra_paths", [])
    if not isinstance(extra, list) or not all(isinstance(p, str) for p in extra):
        raise ValueError(f"{where}.extra_paths is not a JSON list of strings")
    return owned + extra


def _ownership_failures(index_path: str | Path) -> list[str]:
    """Every file must be owned by at most one item.

    Items are fanned out to concurrent fixers. Two fixers editing one file is
    a lost-update race: the second writes over the first's edit with a read
    that predates it. Grouping by file in fix-dispatch prevents that, and
    ``extra_paths`` must not reopen it. Diagnostics name positions only.
    """
    items = _list_at(load_params(index_path, key=None), "items", index_path)
    owner: dict[str, str] = {}
    failures: list[str] = []
    for i, item in enumerate(items):
        where = f"items[{i}].data"
        data = item.get("data") if isinstance(item, dict) else None
        if not isinstance(data, dict):
            continue  # _index_entries reports the malformed item
        for path in dict.fromkeys(item_owned_paths(data, where)):
            if path in owner:
                failures.append(f"{where}: owns a file {owner[path]} already owns")
            else:
                owner[path] = where
    return failures


def _unique_string_failure(
    field_name: str,
    value: object,
    where: str,
    first_seen: dict[str, str],
    pattern: re.Pattern[str] | None,
) -> str | None:
    if value is None or value == "":
        return f"{where}: {field_name} is missing"
    if not isinstance(value, str):
        return f"{where}: {field_name} is not a string"
    if pattern is not None and not pattern.fullmatch(value):
        return f"{where}: {field_name} is not {pattern.pattern}"
    if value in first_seen:
        return f"{where}: {field_name} duplicates {first_seen[value]}"
    first_seen[value] = where
    return None


def _db_id(value: object) -> int | str | None:
    """Accept a database id as an int or an all-digit string; else None.

    A bool is an int subclass and is rejected explicitly.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return value
    return None
