"""No-clobber publishing of staged queue records.

Stages a processing/ record under a name no listing matches, then publishes it
to pending/ without ever overwriting another record there: by hard link where
the filesystem supports one, otherwise by an exclusive temp-file copy. Also
recognises a staged record an earlier, interrupted publish already delivered,
so recovery never runs a job twice.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import uuid
from glob import escape as glob_escape
from pathlib import Path

from core.fileutil import safe_load_json
from worker import queue_ops as q
from worker.queue_ops import _TERMINAL_FOLDERS, REQUEUE_ID_FIELD

_log = logging.getLogger(__name__)

_REQUEUE_STAGING_SUFFIX = ".requeue"


class _NoClobberRaceLost(Exception):
    """Raised when the no-hardlink fallback in ``_copy_exclusive`` cannot rule
    out a rival's record being overwritten.

    Without hard links there is no single syscall that both (a) fails instead
    of replacing an existing ``dest`` and (b) never makes an in-progress write
    visible as an empty file — the two properties this function's docstring
    promises trade off against each other once hard links are unavailable.
    Rather than silently pick one, the no-hardlink path performs the
    existence check, replace, and a post-replace content re-read, and raises
    this when the post-replace read does not match what was just written —
    the only case that distinguishes "we published cleanly" from "a rival
    landed a write in the gap between the check and the replace". The caller
    (``_publish_no_clobber``) treats this the same as ``staged`` vanishing:
    the record is left alone rather than assumed published.
    """


def _copy_exclusive(staged: Path, dest: Path) -> None:
    """Create ``dest`` with ``staged``'s bytes; FileExistsError if it exists.

    Writes bytes to a hidden temp file in the same directory, fsyncs them, then
    publishes the temp file to ``dest`` atomically so that ``list_pending()``
    and ``start_processing()`` can never observe a partially written record:
    the destination is either absent or fully written.

    No-clobber is preserved: ``os.link(tmp, dest)`` raises ``FileExistsError``
    atomically if ``dest`` already exists. On filesystems where hard links are
    unavailable even within the same directory, there is no single syscall
    that is simultaneously (a) a no-replace publish and (b) guaranteed never
    to expose a partially-written ``dest``: claiming ``dest`` itself with
    ``O_CREAT|O_EXCL`` would publish an empty file before the content write
    completes -- reopening the exact defect ``PRRT_kwDOQr1kjM6mf6TU`` fixed --
    while renaming a fully-written temp file over ``dest`` is atomic but
    always replaces, never fails, so it cannot detect a rival's record at all.

    The fallback therefore does both: check ``dest.exists()`` first (so an
    already-present rival is refused, matching the hard-link path), then
    publish via ``tmp.replace(dest)``, then immediately re-read ``dest`` and
    compare it against the bytes just written. A mismatch means a rival's
    write landed in the gap between the check and the replace and this
    replace overwrote it (or a still-later rival overwrote this one before
    the re-read) -- ``_NoClobberRaceLost`` is raised so the caller treats the
    outcome as unpublished rather than trusting a replace that may have
    destroyed another worker's record. The window is narrow (bounded by one
    replace and one read, not by however long ``_transition_lock`` is held
    elsewhere) and every existing caller already runs under that lock for
    every lock-aware writer; the residual risk is ``enqueue()``, which
    deliberately writes pending/ without the lock for a brand-new job, and
    this check is what catches a collision with it.
    """
    content = staged.read_bytes()
    tmp = dest.with_name(f"{_publish_temp_prefix(dest)}{uuid.uuid4().hex}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    try:
        # Publish atomically: os.link raises FileExistsError if dest exists,
        # preserving the no-clobber guarantee. EEXIST is not in
        # _LINK_UNSUPPORTED_ERRNOS, so it re-raises here unchanged, as does
        # every failure that is not "this filesystem has no hard links".
        try:
            os.link(tmp, dest)
        except OSError as exc:
            if not _links_unsupported(exc):
                raise
            _replace_if_absent(tmp, dest, content)
    finally:
        # No outcome needs the temp name: after a link it is a second name
        # for dest, after a replace it is gone, and on any error it holds
        # bytes nothing will publish.
        tmp.unlink(missing_ok=True)


# errno values link(2) returns when the filesystem cannot hard-link at all.
# Only these select _copy_exclusive's check-then-replace fallback; any other
# link failure (EIO, EACCES, ENOSPC, EMLINK, ...) re-raises, because treating
# a transient or permission error as "no links" would give up the atomic
# no-clobber publish on a filesystem that supports it.
# - EPERM: Linux's "filesystem does not support hard links" (vfat, some
#   FUSE/SMB mounts). link(2) reports a denied directory write as EACCES, not
#   EPERM, and the other EPERM causes (directory source, immutable file,
#   protected_hardlinks on a file owned by someone else) do not arise for the
#   queue's own regular files. If one did, the fallback is still safe: its
#   O_EXCL temp create fails on a real permission problem, and otherwise it
#   copies rather than links.
# - ENOTSUP / EOPNOTSUPP: macOS and FUSE "operation not supported" (the two
#   are distinct values on macOS, equal on Linux).
# - ENOSYS: a FUSE filesystem that does not implement link at all.
# - EXDEV: cross-device; cannot happen for a same-directory temp, but it is a
#   "no link possible here" condition, not a transient one.
_LINK_UNSUPPORTED_ERRNOS: frozenset[int] = frozenset(
    {errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS, errno.EXDEV}
)


def _links_unsupported(exc: OSError) -> bool:
    """True if ``exc`` from ``os.link`` means hard links are unavailable here."""
    return exc.errno in _LINK_UNSUPPORTED_ERRNOS


def _replace_if_absent(tmp: Path, dest: Path, content: bytes) -> None:
    """Publish ``tmp`` as ``dest`` without hard links; see ``_copy_exclusive``.

    Raises FileExistsError if ``dest`` exists and ``_NoClobberRaceLost`` if a
    post-replace re-read does not return ``content``.
    """
    # dest.exists() never creates a placeholder, so a pre-existing rival is
    # refused exactly as the hard-link path refuses one.
    if dest.exists():
        raise FileExistsError(dest)
    # Second check, immediately before the replace, narrows the window for a
    # rival that created dest since the first; the re-read below catches what
    # remains.
    if dest.exists():
        raise FileExistsError(dest)
    tmp.replace(dest)
    # A mismatch means a rival overwrote our record (or we overwrote theirs
    # and a still-later rival then overwrote us): raise so the caller leaves
    # staged in place for recover_staged_requeues rather than trusting a
    # publish that may have destroyed another worker's record.
    try:
        observed = dest.read_bytes()
    except FileNotFoundError:
        # Gone already -- something else raced past our own publish.
        raise _NoClobberRaceLost(dest) from None
    if observed != content:
        raise _NoClobberRaceLost(dest)


def _publish_temp_prefix(dest: Path) -> str:
    """Name prefix of the hidden temp files ``_copy_exclusive`` writes for ``dest``."""
    return f".{dest.name}.tmp."


def _discard_publish_temps(dest: Path) -> None:
    """Remove ``_copy_exclusive`` temp files left beside ``dest`` that are ``dest``.

    A crash after ``os.link(tmp, dest)`` but before ``tmp.unlink()`` leaves the
    temp name as a second link to the published record. Only temps that are
    the same inode as ``dest`` are removed, so nothing but a redundant name
    for the record already published is ever deleted.
    """
    for tmp in dest.parent.glob(f"{glob_escape(_publish_temp_prefix(dest))}*"):
        try:
            if tmp.samefile(dest):
                tmp.unlink()
        except OSError:
            pass  # nosec B110 - a leftover name is harmless; the record itself is published


def _is_own_interrupted_publish(staged: Path, dest: Path) -> bool:
    """True if ``dest`` is ``staged``'s record from an earlier, interrupted publish.

    An earlier publish can create ``dest`` and then crash before
    ``staged.unlink()``. Treating that ``dest`` as a rival strands ``staged``:
    once ``dest`` is claimed into processing/, a later recovery pass finds
    pending/ free and publishes ``staged`` again, running the job twice.

    Inode identity recognises only the direct hard-link publish. The
    ``_copy_exclusive`` fallback links ``dest`` to its hidden temp file (or
    renames the temp over ``dest``), so ``dest`` is never ``staged``'s inode
    there, and a retry's ``os.link(staged, dest)`` reports FileExistsError
    before the fallback is ever reached. Identical bytes are therefore also
    recognised: every publisher writes ``staged`` before publishing it, so
    ``dest`` holds exactly those bytes. A rival with a different record (or an
    unreadable ``dest``) is not a match and is left for the caller to refuse.
    """
    try:
        return dest.samefile(staged) or dest.read_bytes() == staged.read_bytes()
    except OSError:
        return False  # nosec B110 - unreadable dest is treated as a rival, not a self-match


def _requeue_id(data: object) -> str | None:
    """A loaded record's ``REQUEUE_ID_FIELD``, or None if it has no usable one."""
    value = data.get(REQUEUE_ID_FIELD) if isinstance(data, dict) else None
    return value if isinstance(value, str) and value else None


def _load_requeue_id(path: Path) -> str | None:
    """``_requeue_id`` of the record at ``path``; None if missing or unreadable."""
    return _requeue_id(safe_load_json(path, default=None))


def _read_json_strict(path: Path) -> object:
    """Parsed JSON at ``path``, or None if ``path`` does not exist.

    Unlike ``safe_load_json``, a present file that cannot be read raises
    OSError and one that is not valid JSON raises ValueError, so the caller
    can tell "no record" apart from "a record it could not see".
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    return json.loads(raw)


class _PublishUndecidable(Exception):
    """A record ``_published_copy_of`` must inspect is present but unreadable.

    ``staged`` may already have been published and claimed, so it is not
    published; ``_publish_no_clobber`` leaves it for a later recovery pass.
    """


def _candidate_requeue_id(path: Path) -> str | None:
    """``_requeue_id`` of ``path``; None if absent. Raises ``_PublishUndecidable``."""
    try:
        return _requeue_id(_read_json_strict(path))
    except (OSError, ValueError) as exc:
        raise _PublishUndecidable(f"{path}: {exc}") from exc


def _published_copy_of(staged: Path, dest: Path) -> tuple[Path, str] | None:
    """The processing/, done/ or error/ record ``staged`` was already published as.

    An earlier publish can put ``staged``'s record at ``dest`` and stop before
    ``staged.unlink()``; if that ``dest`` is claimed before recovery runs,
    ``dest`` is gone and publishing ``staged`` again would run the job twice.
    Every publisher writes a fresh ``REQUEUE_ID_FIELD`` into ``staged`` and
    sets ``status: pending`` before publishing, and claim and finish keep the
    field, so a record under ``dest``'s id carrying the same value descends
    from this staged file. Only a ``pending`` staged record is checked: one
    still saying ``processing`` was never rewritten, so never published, and
    its field (if any) is from an earlier generation. A genuinely new enqueue
    of the same id has no such field and is never matched.

    Returns the matching record's path and the shared id. Only a candidate
    that does not exist is skipped: one that is present but cannot be read
    or parsed (EIO, EACCES, corrupt JSON) might be the claimed copy, so
    ``_PublishUndecidable`` is raised and ``staged`` must stay unpublished.
    ``staged`` itself is read the same way, except that one which is not
    valid JSON has no identity and is never matched.

    The match lasts only while a descendant stays in processing/, done/ or
    error/; ``start_processing`` therefore discards a superseded staged
    file at claim time (see ``_reconcile_staged_on_claim``), before
    ``purge`` or a same-id replacement could remove that descendant.
    """
    try:
        data = _read_json_strict(staged)
    except OSError as exc:
        raise _PublishUndecidable(f"{staged}: {exc}") from exc
    except ValueError:
        return None
    requeue_id = _requeue_id(data)
    if requeue_id is None or not isinstance(data, dict) or data.get("status") != "pending":
        return None
    root = dest.parent.parent
    for folder in ("processing", *_TERMINAL_FOLDERS):
        candidate = q._job_path(root / folder, dest.stem)
        if _candidate_requeue_id(candidate) == requeue_id:
            return candidate, requeue_id
    return None


def _discard_superseded_staged(staged: Path, dest: Path) -> bool:
    """Remove ``staged`` and its leftover temps if it was already published; True if so.

    See ``_published_copy_of``, whose ``_PublishUndecidable`` propagates.
    Call with ``_transition_lock`` held, so no ``_copy_exclusive`` temp
    matched here belongs to a publish in progress.
    """
    match = _published_copy_of(staged, dest)
    if match is None:
        return False
    copy, requeue_id = match
    for tmp in dest.parent.glob(f"{glob_escape(_publish_temp_prefix(dest))}*"):
        if _load_requeue_id(tmp) == requeue_id:
            tmp.unlink(missing_ok=True)
    staged.unlink(missing_ok=True)
    _log.warning("Not publishing %s: an earlier publish of it is already at %s", staged.name, copy)
    return True


def _reconcile_staged_on_claim(claimed: Path) -> None:
    """Discard a staged requeue that ``start_processing`` just claimed a copy of.

    ``claimed`` is the pending/ path the claim renamed from. Call with
    ``_transition_lock`` held, right after the claim. A staged file left by
    a publish interrupted before ``staged.unlink()`` is recognised only
    while its descendant stays in processing/, done/ or error/; discarding
    it here, while the claimed record certainly carries its identity, keeps
    a later ``purge`` or same-id replacement from making it look unpublished.
    Any failure is logged: ``recover_staged_requeues`` checks again.

    Known limit: if this reconciliation fails and the claimed job then
    finishes and is purged (or replaced by a same-id job) before any
    recovery pass, the staged copy looks unpublished and is published again.
    That needs a crash between publish and ``staged.unlink()``, a read error
    here, a finish and a purge in that order. Refusing the claim on failure
    would close it, at the cost of a persistently unreadable staged file
    blocking the job indefinitely; a possible second run was preferred.
    """
    staged = claimed.parent.parent / "processing" / f"{claimed.name}{_REQUEUE_STAGING_SUFFIX}"
    if not staged.exists():
        return
    try:
        _discard_superseded_staged(staged, claimed)
    except Exception as exc:  # nosec B110 - recovery re-checks; the claim itself succeeded
        _log.warning("Could not reconcile staged requeue %s on claim: %s", staged.name, exc)


def _publish_no_clobber(staged: Path, dest: Path) -> bool:
    """Move ``staged`` to ``dest`` unless ``dest`` already holds another file.

    A hard link publishes atomically and fails if ``dest`` exists, so a
    pending/ job with the same id is never overwritten. Without hard links,
    ``_copy_exclusive`` writes a hidden temp file and publishes it whole, so
    ``dest`` is either absent or complete; a crash can leave only the temp
    name and ``staged`` behind, never a partial ``dest`` or a lost job.

    A crash after ``dest`` was published but before ``staged`` was unlinked
    is recovered in both of its later states. If ``dest`` is still present
    and is ``staged``'s record -- the same inode or identical bytes (see
    ``_is_own_interrupted_publish``) -- only the staging name and any
    leftover temp link are removed, and True is returned. If ``dest`` was
    already claimed, or claimed and finished, the record carrying
    ``staged``'s ``REQUEUE_ID_FIELD`` is found in processing/, done/ or
    error/ (see ``_published_copy_of``); ``staged`` and its leftover temps
    are removed and False is returned, since nothing was published.

    Otherwise returns False when ``staged`` is gone (published by someone
    else) or, leaving ``staged`` in place for a later recovery, when
    ``dest`` is a different file or a record that check must read is
    present but unreadable (``_PublishUndecidable``).
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        if _discard_superseded_staged(staged, dest):
            return False
    except _PublishUndecidable as exc:
        _log.warning(
            "Not publishing %s yet: cannot tell whether it was already published (%s); "
            "left for a later recovery pass",
            staged.name,
            exc,
        )
        return False
    try:
        os.link(staged, dest)
    except FileExistsError:
        return _settle_existing_dest(staged, dest)
    except FileNotFoundError:
        _log.debug("Not publishing %s: it is already gone", staged.name)
        return False
    except OSError as exc:
        # Any other link failure re-raises with staged in place, so a later
        # recovery pass retries it; only "no hard links here" takes the copy.
        if not _links_unsupported(exc):
            raise
        return _publish_by_copy(staged, dest)
    staged.unlink(missing_ok=True)
    return True


def _settle_existing_dest(staged: Path, dest: Path) -> bool:
    """Handle a publish that found ``dest`` present; True if it is ``staged``'s own.

    ``dest`` left by an earlier interrupted publish of ``staged`` completes
    that publish (the staging name and any leftover temp link are removed).
    Any other ``dest`` is a rival: ``staged`` is kept and False is returned.
    """
    if not _is_own_interrupted_publish(staged, dest):
        _log.warning("Not publishing %s: %s already exists", staged.name, dest)
        return False
    _discard_publish_temps(dest)
    staged.unlink(missing_ok=True)
    return True


def _publish_by_copy(staged: Path, dest: Path) -> bool:
    """``_publish_no_clobber`` for a filesystem without hard links."""
    try:
        _copy_exclusive(staged, dest)
    except FileExistsError:
        return _settle_existing_dest(staged, dest)
    except FileNotFoundError:
        _log.debug("Not publishing %s: it is already gone", staged.name)
        return False
    except _NoClobberRaceLost:
        # A rival (most likely a lock-free enqueue() of the same id)
        # claimed dest in the narrow check-then-replace gap this
        # filesystem class cannot close atomically. staged is left in
        # place for recover_staged_requeues rather than trusting a
        # replace that may have destroyed the rival's record.
        _log.warning("Not publishing %s: lost a no-clobber race for %s", staged.name, dest)
        return False
    staged.unlink(missing_ok=True)
    return True


def _stage(src: Path) -> Path | None:
    """Rename ``src`` to its staging name; None if ``src`` is already gone.

    The staging name matches no queue listing, so the rename is an atomic
    claim that no other worker can race.
    """
    staged = src.with_name(src.name + _REQUEUE_STAGING_SUFFIX)
    try:
        src.rename(staged)
    except FileNotFoundError:
        return None
    return staged
