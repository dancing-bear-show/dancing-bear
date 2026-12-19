"""Queue state transitions: claim, finish, retry, and requeue.

Every transition that moves a processing/ record runs under the queue's
transition lock and checks the caller's claim token, so a worker that lost
its claim never writes. Also completes staged requeues a crash interrupted.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import timedelta
from pathlib import Path

from core.date_utils import iso_now, now_utc
from core.fileutil import atomic_write_json, load_json_object, safe_load_json
from worker import queue_ops as q
from worker import queue_publish as qp
from worker._helpers import FIELD_UPDATED_AT, ISO_DATETIME_FORMAT
from worker.queue_ops import _JOB_SUFFIX, _TERMINAL_FOLDERS, CLAIM_TOKEN_FIELD, REQUEUE_ID_FIELD
from worker.queue_publish import _REQUEUE_STAGING_SUFFIX

_log = logging.getLogger(__name__)

# Sentinel distinguishing "caller has no token concept, skip the check"
# (the parameter's default) from "caller expects the record to carry no
# token" (an explicit None passed as the expected value). Both states use
# `None` as data -- a missing claim token IS `None` -- so a bare `None`
# default cannot tell them apart; the check in _stage_and_requeue keys off
# identity against this sentinel instead.
_NO_TOKEN_CHECK = object()

SHUTDOWN_REQUEUE_REASON = "requeued-on-shutdown"


def start_processing(job_path: Path, root: Path | None = None) -> tuple[Path, str] | None:
    """Move a job from pending/ to processing/ and return (new_path, claim_token), or None.

    Returns None when another worker has already claimed the job between
    listing and claim, which can occur under high concurrency.

    Both the rename and the metadata write happen under ``_transition_lock``.
    Without the lock, a stale reaper could observe ``processing/<id>.json``
    after the rename but before the claim-token and ``processing_started_at``
    fields are written, decide the job is stale (no start time), stage it back
    to pending/, and allow a second worker to pick it up while this worker is
    still running it.

    The claim token written inside the lock is returned as the second element of
    the tuple so callers never need a second file-read to learn their own token.
    A separate ``claim_token()`` call after this one has a TOCTOU window: the
    lock is released before the read, and in that gap another worker's reaper
    can reclaim the stem and write a new token — the re-read then returns the
    replacement token and the caller proceeds to process a job it does not own.
    Returning the token here, while the lock is still held, closes that window.

    When the metadata write fails, the returned token is an empty string rather
    than None (None would widen the return to three states and lose the path).
    Callers that need a non-empty token to establish ownership must check for
    an empty string and requeue; see ``_start_batch`` and ``process_one``.

    Also returns None, leaving ``job_path`` in pending/, when processing/
    already holds a record with the same id. ``enqueue`` accepts an explicit
    id and never looks at processing/, so a pending copy of a running job is
    possible; renaming over it would replace the active claim's record, token
    and payload before any ownership check could protect them. Every writer
    of processing/ holds the transition lock, so the existence check below
    stays valid until the rename. The duplicate becomes claimable once the
    active claim leaves processing/.
    """
    paths = q._ensure_dirs(root)
    job_id = job_path.stem
    new_path = q._job_path(paths["processing"], job_id)
    token: str = ""
    try:
        with q._transition_lock(root):
            if new_path.exists():
                _log.warning(
                    "Not claiming job %s: processing/ already holds a claim for this id; "
                    "leaving the duplicate in pending/",
                    job_id,
                )
                return None
            # Claim the job atomically: rename then write metadata before the
            # lock is released, so a reaper cannot observe the processing/
            # record in a partially-initialised state.
            q._rename(job_path, new_path)
            try:
                # A record that is missing, unparseable, or not a JSON object
                # (null, []) is rewritten from scratch: the caller holds the
                # job's data from the pending listing, and a claim left without
                # a token would sit in processing/ that the reaper skips.
                data = load_json_object(new_path) or {}
                data["status"] = "processing"
                token = uuid.uuid4().hex
                data[CLAIM_TOKEN_FIELD] = token
                data["processing_started_at"] = iso_now()
                data[FIELD_UPDATED_AT] = iso_now()
                atomic_write_json(new_path, data)
            except Exception as exc:
                _log.debug("Failed to update processing job %s: %s", new_path, exc)
                token = ""  # nosec B105 - empty string signals metadata-write failure, not a credential
            qp._reconcile_staged_on_claim(job_path)
        return new_path, token
    except FileNotFoundError:
        # Claimed elsewhere; ignore
        return None


def claim_token(proc_path: Path) -> str | None:
    """Return the claim token ``start_processing`` wrote to ``proc_path``, or None."""
    data = safe_load_json(proc_path, default=None)
    token = data.get(CLAIM_TOKEN_FIELD) if isinstance(data, dict) else None
    return str(token) if token else None


def _owned_record(job_path: Path, token: str | None) -> dict[str, object] | None:
    """Return ``job_path``'s record if the caller still owns it, else None.

    Call with ``_transition_lock`` held. A missing or unreadable record means
    another transition (a shutdown drain, a reap) took the job; a token that
    differs means the job was requeued and claimed again by someone else.
    Either way the caller has lost ownership and must write nothing.
    """
    data = safe_load_json(job_path, default=None)
    if not isinstance(data, dict) or not data:
        _log.warning("Ownership lost for job %s: %s is gone or unreadable", job_path.stem, job_path)
        return None
    if token is not None and data.get(CLAIM_TOKEN_FIELD) != token:
        _log.warning("Ownership lost for job %s: claimed again by another worker", job_path.stem)
        return None
    return data


def finish(
    job_path: Path,
    success: bool,
    *,
    root: Path | None = None,
    error_msg: str | None = None,
    result: object | None = None,
    claim_token: str | None = None,
) -> Path | None:
    """Rewrite the processing/ record as done or error, then move it there.

    Returns None and writes nothing when the caller no longer owns the job:
    ``job_path`` is gone or unreadable, or ``claim_token`` is given and does
    not match the record's (see ``_owned_record``).
    """
    with q._transition_lock(root):
        data = _owned_record(job_path, claim_token)
        if data is None:
            return None
        return _write_finished(
            job_path, data, success, root=root, error_msg=error_msg, result=result
        )


def _write_finished(
    job_path: Path,
    data: dict[str, object],
    success: bool,
    *,
    root: Path | None,
    error_msg: str | None,
    result: object | None,
) -> Path:
    """Rewrite ``job_path`` as a done/ or error/ record, then move it there.

    The record is rewritten in place and then renamed, so the claim ends in
    one step: the terminal record appears exactly when the processing/ one
    disappears. Publishing the terminal record first and unlinking second left
    both behind when the unlink failed, with the processing/ copy still
    carrying this claim's token -- dead-thread cleanup then requeued a job
    that had already finished. If the rename fails, the processing/ record
    already carries the terminal status and no token: no owner's token
    matches it, and ``_stage_and_requeue`` completes the move rather than
    requeueing it.
    """
    data.pop(CLAIM_TOKEN_FIELD, None)
    data[FIELD_UPDATED_AT] = iso_now()
    if success:
        data["status"] = "done"
        if result is not None:
            try:
                # Ensure JSON-serializable; fallback to string
                json.dumps(result)
                data["result"] = result
            except Exception:  # nosec B110 - intentional: fallback to string
                data["result"] = str(result)
    else:
        data["status"] = "error"
        if error_msg:
            data["error"] = str(error_msg)
    target_folder = "done" if success else "error"
    paths = q._ensure_dirs(root)
    new_path = q._job_path(paths[target_folder], job_path.stem)
    atomic_write_json(job_path, data)
    q._rename(job_path, new_path)
    return new_path


def retry(
    job_path: Path,
    *,
    delay_sec: int = 60,
    root: Path | None = None,
    reason: str | None = None,
    claim_token: str | None = None,
    count_attempt: bool = True,
) -> Path | None:
    """Bump attempts, set not_before to now+delay, and move back to pending/.

    ``count_attempt=False`` leaves ``attempts`` unchanged (a handler deferral).
    It is applied here, inside the transition, because a correction written
    after the publish could land on a newer generation of the same stem: once
    the lock is released another worker can claim, run and retry the pending/
    copy, and a late rewrite would reset that generation's counter.

    The record goes through the same stage -> rewrite -> no-clobber publish
    path as a shutdown requeue, so an existing pending/ job is never
    overwritten. Returns the pending/ path, or None when the caller no longer
    owns the job (nothing is written; see ``finish``) or the publish was
    refused (the staged copy is kept for ``recover_staged_requeues``).
    """
    paths = q._ensure_dirs(root)
    with q._transition_lock(root):
        data = _owned_record(job_path, claim_token)
        if data is None:
            return None
        staged = qp._stage(job_path)
        if staged is None:
            return None
        if count_attempt:
            raw_attempts = data.get("attempts")
            attempts = int(raw_attempts) if isinstance(raw_attempts, (int, float, str)) else 0
            data["attempts"] = attempts + 1
        nb = now_utc() + timedelta(seconds=int(delay_sec))
        data["status"] = "pending"
        data["not_before"] = nb.strftime(ISO_DATETIME_FORMAT)
        data[FIELD_UPDATED_AT] = iso_now()
        data.pop(CLAIM_TOKEN_FIELD, None)
        data[REQUEUE_ID_FIELD] = uuid.uuid4().hex
        if reason:
            data["last_error"] = str(reason)
        atomic_write_json(staged, data)
        new_path = q._job_path(paths["pending"], job_path.stem)
        return new_path if qp._publish_no_clobber(staged, new_path) else None


def _normalize_requeued(data: dict[str, object], reason: str) -> None:
    """Set the metadata every requeued pending/ record carries.

    Eligible immediately, ``reason`` as ``last_error``, attempts untouched,
    no claim token (the next claim writes its own), and a fresh
    ``REQUEUE_ID_FIELD`` (``retry`` writes one too).
    Shared by every requeue path that publishes a staged record, so they
    cannot drift.
    """
    now = iso_now()
    data["status"] = "pending"
    data["not_before"] = now
    data[FIELD_UPDATED_AT] = now
    data["last_error"] = str(reason)
    data.pop(CLAIM_TOKEN_FIELD, None)
    data[REQUEUE_ID_FIELD] = uuid.uuid4().hex


def _rewrite_staged(staged: Path, reason: str, *, only_if_unnormalized: bool) -> None:
    """Normalise a staged record's metadata in place, before it is published.

    ``only_if_unnormalized`` leaves a record that already says
    ``status: pending`` untouched: its requeue (or retry) finished the
    rewrite before it was interrupted. A record that is not a JSON object is
    published as-is rather than replaced with near-empty metadata; stale
    metadata beats a lost job. A read or write failure raises, and the
    caller must then leave ``staged`` unpublished: a record published
    without its fresh ``REQUEUE_ID_FIELD`` cannot be recognised by
    ``_published_copy_of`` once it is claimed.
    """
    try:
        data = qp._read_json_strict(staged)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        _log.debug("Staged job %s is not a JSON object; publishing unchanged", staged)
        return
    if only_if_unnormalized and data.get("status") == "pending":
        return
    _normalize_requeued(data, reason)
    atomic_write_json(staged, data)


def _complete_interrupted_finish(src: Path, data: object, root: Path) -> bool:
    """Move ``src`` to done/ or error/ if ``finish`` already rewrote it; True if moved.

    Call with ``_transition_lock`` held. A processing/ record whose status is
    terminal is one whose ``finish`` failed at its final rename (see
    ``_write_finished``): the job already ran to an outcome, so requeueing it
    would run it again. Checked before staging, so a failed move leaves the
    record where it was rather than as a staged file recovery would publish
    to pending/. ``data`` is ``src``'s record as read under the lock.
    """
    status = data.get("status") if isinstance(data, dict) else None
    if status not in _TERMINAL_FOLDERS:
        return False
    q._rename(src, q._job_path(root / str(status), src.stem))
    _log.warning("Completed interrupted finish of job %s into %s/", src.stem, status)
    return True


def _stage_and_requeue(
    src: Path,
    pending_dir: Path,
    reason: str,
    *,
    expected_token: str | None | object = _NO_TOKEN_CHECK,
    lock_timeout: float | None = None,
) -> Path | None:
    """Claim ``src`` from processing/ by renaming it, normalise it, then publish it.

    Runs under ``_transition_lock`` for the queue that owns ``pending_dir``,
    so no other worker can pick up the pending/ copy before its metadata is
    written and recovery never sees it half-done. Returns the pending/ path,
    or None when ``src`` was already gone (nothing is written) or the publish
    was refused (the staged file stays for ``recover_staged_requeues``).
    A failed metadata rewrite re-raises with the staged file kept for that
    recovery, which rewrites it before publishing (see ``_rewrite_staged``).
    A record ``finish`` already rewrote to a terminal status is moved to its
    terminal folder instead and None is returned (see
    ``_complete_interrupted_finish``): requeueing it would run it again.

    When ``expected_token`` is given -- anything other than the module's
    ``_NO_TOKEN_CHECK`` sentinel, including an explicit ``None`` -- the
    record's claim token is compared against it under the lock, before
    staging. A mismatch means the job was reclaimed while the caller was
    deciding to requeue it; nothing is moved and None is returned, leaving
    the new claim undisturbed. Passing ``None`` explicitly checks that the
    record STILL carries no token (the caller's own claim failed its metadata
    write, so it never had one) rather than skipping the check: a bare
    ``None`` default could not tell "no token to compare" apart from "caller
    has no token concept at all", because a missing claim token is itself
    represented as ``None`` -- that ambiguity is exactly what let two call
    sites requeue a stem with no ownership check at all.

    ``lock_timeout`` is forwarded to ``_transition_lock``: when given, the
    call raises ``_TransitionLockTimeout`` instead of blocking indefinitely.
    All callers use the default (None = block forever) except
    ``drain_live_threads``, which passes a deadline-derived budget to avoid
    exceeding the shutdown grace period.
    """
    with q._transition_lock(pending_dir.parent, timeout=lock_timeout):
        # Every writer of a processing/ record holds this lock, so the record
        # read here is the one staged below. Checking it before staging means
        # a refusal leaves the record untouched: there is no staged file to
        # restore, and so none that per-tick recovery could publish while
        # another worker still owns the claim.
        data = safe_load_json(src, default=None)
        if _complete_interrupted_finish(src, data, pending_dir.parent):
            return None
        if expected_token is not _NO_TOKEN_CHECK and (
            not isinstance(data, dict) or data.get(CLAIM_TOKEN_FIELD) != expected_token
        ):
            _log.debug(
                "Skipping requeue of %s: gone, or claim token changed (job was reclaimed)",
                src.stem,
            )
            return None
        staged = qp._stage(src)
        if staged is None:
            return None
        try:
            _rewrite_staged(staged, reason, only_if_unnormalized=False)
        except Exception as exc:
            # Publishing now would put a record with no fresh REQUEUE_ID_FIELD
            # in pending/; once claimed, recovery could not recognise it and
            # would publish the job again. recover_staged_requeues rewrites
            # and publishes the staged file instead.
            _log.warning(
                "Failed to update metadata for requeued job %s: %s; left staged for recovery",
                src.stem,
                exc,
            )
            raise
        new_path = q._job_path(pending_dir, src.stem)
        return new_path if qp._publish_no_clobber(staged, new_path) else None


def requeue_processing(
    job_id: str,
    *,
    reason: str,
    root: Path | None = None,
    claim_token: str | None | object = _NO_TOKEN_CHECK,
    lock_timeout: float | None = None,
) -> Path | None:
    """Move processing/<job_id> back to pending/ without consuming an attempt.

    The job becomes eligible immediately and records ``reason`` as
    ``last_error``. Returns the pending/ path, or None when the job is no
    longer in processing/ (it finished or was moved elsewhere first), in
    which case nothing is written, or when pending/ already holds a job with
    that id (the staged copy is kept for ``recover_staged_requeues``).

    Unlike ``retry``, a job that vanished before the claim is never
    recreated from empty metadata, and no other worker can claim the
    pending/ copy before its metadata is written; see ``_stage_and_requeue``.

    ``claim_token``, when given -- including an explicit ``None`` -- is
    revalidated under the transition lock (see ``_stage_and_requeue``'s
    ``expected_token``): identifying the job by stem alone is not enough when
    another worker's stale-job reaper, or a finish-then-reclaim, can put a
    *different* claim at the same stem between the caller's decision to
    requeue and this call acquiring the lock. A mismatch means the stem is
    now owned by someone else, so nothing is written and the new claim is
    left alone. Pass ``None`` explicitly (not by omission) when the caller's
    own claim never had a token to begin with -- a failed ``start_processing``
    metadata write -- so this still verifies the record has not since been
    claimed by someone else with a real token; leaving the parameter
    unset skips the check entirely, for callers with no token to compare.

    ``lock_timeout`` is forwarded to ``_stage_and_requeue`` and from there to
    ``_transition_lock``. All callers use the default (None = block forever)
    except ``drain_live_threads``, which passes a deadline-derived budget to
    avoid exceeding the shutdown grace period.
    """
    paths = q._ensure_dirs(root)
    return _stage_and_requeue(
        q._job_path(paths["processing"], job_id),
        paths["pending"],
        reason,
        expected_token=claim_token,
        lock_timeout=lock_timeout,
    )


def recover_staged_requeues(root: Path | None = None) -> list[str]:
    """Complete any interrupted staged requeue in processing/.

    A crash between staging a job and publishing it leaves a
    ``*.json.requeue`` file that ``_list_job_paths`` never matches (it
    filters to ``suffix == ".json"``). Every queue-consuming entry point
    (``worker daemon`` and ``worker run-once``) calls this before claiming
    work; it publishes each staged file to pending/ and returns the
    recovered job ids. It holds ``_transition_lock`` throughout, so a staged
    file another live worker is still writing is never touched.

    A crash can also land before the staged metadata was rewritten, leaving
    ``status: processing``. Such a record is normalised exactly as
    ``requeue_processing`` would have, with ``SHUTDOWN_REQUEUE_REASON`` as
    ``last_error``; one already rewritten is published unchanged. An
    existing pending/ job with the same id is never overwritten, and a
    second call is a no-op. A staged file whose earlier publish already
    reached pending/ and was claimed (or finished) is removed rather than
    published again; see ``_publish_no_clobber``. A staged file that cannot
    be read, or whose possible descendant is present but unreadable, is left
    for a later pass.
    """
    paths = q._ensure_dirs(root)
    recovered: list[str] = []
    with q._transition_lock(root):
        for staged in list(paths["processing"].iterdir()):
            if not staged.name.endswith(_JOB_SUFFIX + _REQUEUE_STAGING_SUFFIX):
                continue
            job_id = staged.name[: -len(_JOB_SUFFIX + _REQUEUE_STAGING_SUFFIX)]
            try:
                _rewrite_staged(staged, SHUTDOWN_REQUEUE_REASON, only_if_unnormalized=True)
                if qp._publish_no_clobber(staged, q._job_path(paths["pending"], job_id)):
                    recovered.append(job_id)
                    _log.info("recovered staged requeue for job %s", job_id)
            except Exception as exc:  # nosec B110 - best-effort recovery; log and continue
                # Warning, not debug: the staged file stays invisible to every
                # listing until a later pass succeeds, so a failure is worth seeing.
                _log.warning("Failed to recover staged requeue for job %s: %s", job_id, exc)
    return recovered
