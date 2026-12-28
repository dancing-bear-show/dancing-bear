"""File-level I/O, session management, and orchestration for parse-transcripts.

Extracted from parse_transcripts.py to reduce complexity.
Record-parsing helpers (no I/O) live in _transcript_record_parser.py.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import BinaryIO

from core.cli_errors import CLIError
from core.date_utils import now_utc, parse_duration_seconds
from core.fileutil import atomic_write_json, safe_load_json
from core.paths import claude_projects_dir
from telemetry._menubar_budget import _to_int
from telemetry._transcript_record_parser import _process_one_record
from telemetry.parse_transcripts_emit import ParseResult
from telemetry.redaction import agent_type_for_transcript

DEFAULT_INDEX_DIR = Path.home() / ".config" / "dancing-bear" / "work" / "prompt-index"
# A subagent transcript with no .meta.json is held back this long (by mtime) in
# case the meta file is written late; older files are legacy and index as-is.
META_GRACE_SECONDS = 3600
STATE_FILE = ".state.json"
LOCK_FILE = ".lock"


def _load_json_nullable(path: Path) -> dict[str, object] | None:
    """Load JSON from path, returning None if the file is missing or invalid.

    safe_load_json always returns a dict (coerces None → {}), so this helper
    is kept for the one call site that needs to distinguish "file absent" from
    "file present but empty".
    """
    try:
        with open(path, encoding="utf-8") as f:
            result = json.load(f)
            return result if isinstance(result, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _parse_since_window(since: str) -> datetime | None:
    """Parse a time window string like '7d', '30d', 'all' into a UTC cutoff datetime.

    Requires an explicit unit suffix (d/h/m/s/w) — bare integers are rejected so
    that callers always state the unit explicitly.
    """
    if since.lower() == "all":
        return None
    # Unit suffix is mandatory: bare integers and float prefixes ("1.5d") are rejected.
    secs = parse_duration_seconds(since, compound=False)
    if secs is None:
        raise CLIError(f"Cannot parse time window: {since!r}. Use e.g. 7d, 30d, all.")
    return now_utc() - timedelta(seconds=secs)


def _passes_since_filter(p: Path, since_dt: datetime | None) -> bool:
    """Return True when p should be included given the since_dt mtime cutoff."""
    if since_dt is None:
        return True
    try:
        mtime = datetime.fromtimestamp(p.stat().st_mtime, tz=UTC)
    except OSError:
        return False
    return mtime >= since_dt


def _find_jsonl_files(projects_dir: Path, since_dt: datetime | None) -> list[Path]:
    """Return all .jsonl files under projects_dir, optionally filtered by mtime."""
    if not projects_dir.exists():
        return []
    return [
        p
        for p in projects_dir.rglob("*.jsonl")
        if p.is_file() and _passes_since_filter(p, since_dt)
    ]


def _session_id_from_path(path: Path) -> str:
    """Derive a session_id from the JSONL filename stem."""
    return path.stem


def _safe_mtime(p: Path) -> float:
    """Return p's mtime, or 0.0 if the file no longer exists (TOCTOU guard)."""
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def _coerce_count(raw: object, fallback: int) -> int:
    """Coerce a possibly-corrupt scalar count to an int, falling back on junk.

    A persisted index is untrusted: any JSON type can land in a count field and
    would break later arithmetic. Resolution order, all behaviour-significant:
    - None or 0 -> fallback (the companion list's length)
    - a non-bool int/float -> _to_int (exact for ints, tolerant for floats)
    - anything else -> parsed as a numeric string, or fallback when that raises

    bool is deliberately excluded from the numeric branch, so True parses as the
    string "True" and lands on fallback rather than counting as 1.
    """
    if raw is None or raw == 0:
        return fallback
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return _to_int(raw)  # exact for ints, tolerant for floats
    try:
        return int(float(str(raw)))  # numeric strings; raises on junk
    except (TypeError, ValueError):
        return fallback  # corrupted entry — fall back to list length


def _list_length(value: object) -> int:
    """Return the length of a list/tuple value, or 0 for any other type."""
    return len(value) if isinstance(value, (list, tuple)) else 0


def _normalize_session_index(idx: dict[str, object]) -> dict[str, object]:
    """Repair list and scalar-count fields on a loaded index, in place."""
    # Ensure list fields exist for safe appending
    for key in ("prompts", "bash_commands", "tool_calls"):
        if not isinstance(idx.get(key), list):
            idx[key] = []
    # Coerce scalar counts — a corrupted JSON value (e.g. str) would break arithmetic.
    for key, list_key in (("prompt_count", "prompts"), ("bash_count", "bash_commands")):
        idx[key] = _coerce_count(idx.get(key), _list_length(idx[list_key]))
    return idx


def _load_or_init_session_index(index_dir: Path, session_id: str) -> dict[str, object]:
    index_path = index_dir / f"{session_id}.json"
    idx: dict[str, object] = _load_json_nullable(index_path) or {}
    if idx:
        return _normalize_session_index(idx)
    return {
        "session_id": session_id,
        "project_path": "",
        "last_updated": "",
        "prompts": [],
        "bash_commands": [],
        "tool_calls": [],
        "prompt_count": 0,
        "bash_count": 0,
    }


def _process_one_line(
    raw_line: bytes,
    session_index: dict[str, object],
    prompt_index_base: int,
    prompts_added_so_far: int,
    agent_type: str = "",
) -> tuple[int, int] | None:
    """Parse and apply one raw JSONL line to session_index.

    Returns (prompts_delta, bash_delta) for a valid record, or None when the
    line is blank, malformed JSON, or not a JSON object — all of which still
    count as "processed" bytes but contribute no record deltas.
    """
    line = raw_line.decode("utf-8", errors="replace").strip()
    if not line:
        return None
    try:
        record = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(record, dict):
        return None
    return _process_one_record(
        record, session_index, prompt_index_base, prompts_added_so_far, agent_type
    )


def _stream_jsonl_lines(
    f: BinaryIO,
    effective_offset: int,
    session_index: dict[str, object],
    agent_type: str = "",
) -> tuple[int, int, int, int]:
    """Iterate complete lines from an open binary file handle, applying each.

    Returns (prompts_added, bash_added, bytes_processed, new_offset).
    """
    prompt_index_base = len(session_index.get("prompts", []))  # type: ignore[arg-type]
    prompts_added = 0
    bash_added = 0
    bytes_processed = 0
    # new_offset tracks the HWM — only advances past complete lines (lines
    # ending with \n). A partial line at EOF is left for the next run to
    # retry, keeping peak memory proportional to one line.
    new_offset = effective_offset

    for raw_line in f:
        if not raw_line.endswith(b"\n"):
            # Partial record at EOF — stop without advancing HWM.
            break
        new_offset += len(raw_line)
        bytes_processed += len(raw_line)
        deltas = _process_one_line(
            raw_line, session_index, prompt_index_base, prompts_added, agent_type
        )
        if deltas is not None:
            prompts_added += deltas[0]
            bash_added += deltas[1]

    return prompts_added, bash_added, bytes_processed, new_offset


def _awaiting_subagent_meta(path: Path) -> bool:
    """True when a subagents/*.jsonl has no usable agent type and was written recently.

    "Usable" means agent_type_for_transcript finds an agentType, so a missing,
    empty, malformed or typeless meta file is held back like an absent one.
    Indexing now would store lines unredacted and advance the offset past them,
    so a late meta file could never redact them. A future mtime (clock skew)
    counts as recent. Files untouched for META_GRACE_SECONDS are treated as
    legacy and indexed as-is.

    Residual gap: a meta file that appears after META_GRACE_SECONDS cannot
    redact lines already indexed.
    """
    if path.parent.name != "subagents":
        return False
    if agent_type_for_transcript(path):
        return False
    mtime = _safe_mtime(path)
    if mtime <= 0.0:
        return False
    age = datetime.now(UTC).timestamp() - mtime
    return age < META_GRACE_SECONDS  # negative age (future mtime) is recent


def _process_jsonl_file(
    path: Path,
    start_offset: int,
    session_index: dict[str, object],
    project_path: str,
) -> tuple[int, int, int, int]:
    """Stream new bytes from path starting at start_offset.

    Returns (prompts_added, bash_added, bytes_processed, new_offset).
    """
    if _awaiting_subagent_meta(path):
        return 0, 0, 0, start_offset  # fail closed: re-read once the meta file exists
    agent_type = agent_type_for_transcript(path)
    try:
        with open(path, "rb") as f:
            file_size = f.seek(0, 2)
            # If file was truncated/rotated, reprocess from the beginning.
            effective_offset = start_offset if start_offset <= file_size else 0
            f.seek(effective_offset)
            prompts_added, bash_added, bytes_processed, new_offset = _stream_jsonl_lines(
                f, effective_offset, session_index, agent_type
            )
    except OSError:
        return 0, 0, 0, start_offset

    session_index["prompt_count"] = len(session_index["prompts"])  # type: ignore[arg-type]
    session_index["bash_count"] = len(session_index["bash_commands"])  # type: ignore[arg-type]
    session_index["last_updated"] = now_utc().isoformat()
    session_index["project_path"] = project_path

    return prompts_added, bash_added, bytes_processed, new_offset


def _process_one_file(
    jsonl_path: Path,
    index_dir: Path,
    state: dict[str, object],
    state_path: Path,
    force: bool,
) -> ParseResult:
    """Process a single JSONL file and update state. Returns a ParseResult."""
    abs_path = str(jsonl_path.resolve())
    session_id = _session_id_from_path(jsonl_path)
    try:
        start_offset = 0 if force else _to_int(state.get(abs_path, 0) or 0)
    except (TypeError, ValueError):
        start_offset = 0  # corrupted state entry — reprocess from beginning
    project_path = str(jsonl_path.parent)
    session_index = _load_or_init_session_index(index_dir, session_id)

    try:
        prompts_added, bash_added, bytes_proc, new_offset = _process_jsonl_file(
            jsonl_path, start_offset, session_index, project_path
        )
    except Exception as exc:
        print(f"[parse-transcripts] error processing {jsonl_path}: {exc}", file=sys.stderr)
        return ParseResult(
            session_id=session_id, prompts_added=0, bash_added=0, bytes_processed=0, status="error"
        )

    atomic_write_json(index_dir / f"{session_id}.json", session_index)
    state[abs_path] = new_offset
    atomic_write_json(state_path, state)

    return ParseResult(
        session_id=session_id,
        prompts_added=prompts_added,
        bash_added=bash_added,
        bytes_processed=bytes_proc,
        status="ok" if bytes_proc > 0 else "skipped",
    )


def run_parse_transcripts(
    since: str,
    projects_dir: Path | None,
    index_dir: Path,
    force: bool,
    limit: int,
) -> list[ParseResult]:
    """Core logic for parse-transcripts, separated for testability."""
    import fcntl

    index_dir.mkdir(parents=True, exist_ok=True)
    lock_path = index_dir / LOCK_FILE
    lock_fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
    results: list[ParseResult] = []

    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)

        state_path = index_dir / STATE_FILE
        raw_state = safe_load_json(state_path)
        state: dict[str, object] = raw_state if isinstance(raw_state, dict) else {}

        if projects_dir is None:
            projects_dir = claude_projects_dir()

        since_dt = _parse_since_window(since)
        files = _find_jsonl_files(projects_dir, since_dt)

        if limit > 0:
            files.sort(key=_safe_mtime, reverse=True)
            files = files[:limit]

        for jsonl_path in files:
            results.append(_process_one_file(jsonl_path, index_dir, state, state_path, force))

    except CLIError:
        raise  # propagate bad --since values to the CLI layer for user-facing error
    except Exception as exc:
        print(f"[parse-transcripts] unexpected error: {exc}", file=sys.stderr)
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)

    return results
