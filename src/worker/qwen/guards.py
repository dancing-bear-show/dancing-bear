"""Memory, disk and admission guards. Each fails OPEN on an unreadable source.

The memory precheck reads headroom the way macOS does (``memory_pressure``,
falling back to ``vm_stat``) and requires only the margin, not the model's
resident size, when Ollama's ``/api/ps`` shows the model already loaded.
See ``_available_memory_bytes`` and ``_assess_memory``.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path

from core.process import run_binary
from worker.qwen import contract, jobfiles, ollama
from worker.qwen.contract import _GIB, JOB_TYPE

_log = logging.getLogger(__name__)


# At most four digits, then the literal %: a value over 100 is rejected in the
# parser, and a longer run (a corrupted reading) does not match at all, so int()
# never sees an arbitrarily long string. Unbounded \d+ let a 4300+-digit value
# raise ValueError (Python's int-string length limit) out of the guard.
_FREE_PERCENT_RE = re.compile(r"System-wide memory free percentage:\s*(\d{1,4})%")


def _run_probe(argv: list[str]) -> str | None:
    """stdout of a fixed read-only system command; None if missing, failing or slow."""
    # run_binary never raises: missing, unrunnable and timed-out commands all
    # come back as a non-zero return code, so the caller falls back.
    out = run_binary(argv, timeout=5)
    return out.stdout if out.returncode == 0 else None


def _memory_pressure_output() -> str | None:
    """stdout of ``memory_pressure -Q``, or None. Test seam for the primary source."""
    return _run_probe(["memory_pressure", "-Q"])


def _vm_stat_output() -> str | None:
    """stdout of ``vm_stat``, or None. Test seam for the fallback source."""
    return _run_probe(["vm_stat"])


def _total_memory_bytes() -> int | None:
    """Physical memory (hw.memsize) via sysconf, or None where unsupported."""
    try:
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (AttributeError, ValueError, OSError):
        return None
    return total if total > 0 else None


def _parse_memory_pressure(text: str, total: int) -> int | None:
    """total * the "System-wide memory free percentage", or None if absent."""
    match = _FREE_PERCENT_RE.search(text)
    if not match or int(match.group(1)) > 100:
        return None
    return total * int(match.group(1)) // 100


def _memory_from_pressure() -> int | None:
    """Available bytes per the kernel's own memory_pressure view, or None."""
    text = _memory_pressure_output()
    if text is None:
        return None
    total = _total_memory_bytes()
    return _parse_memory_pressure(text, total) if total is not None else None


def _available_memory_bytes() -> int | None:
    """Memory a new model load can claim without pushing macOS into pressure.

    Primary source: ``memory_pressure -Q``'s free percentage times physical
    memory. That is the kernel's own figure and counts memory macOS reclaims
    cheaply (file-backed cache, compressible pages), which vm_stat's
    free/inactive/speculative pages leave out: on a healthy 32 GB Mac,
    vm_stat read ~11.9 GB while memory_pressure reported 47% (~15.1 GB).
    Fallback when memory_pressure is missing or unparseable: vm_stat's
    free+inactive+speculative pages, which are disjoint pools. None when
    neither is readable; the guard then fails open with a warning.
    """
    available = _memory_from_pressure()
    if available is not None:
        return available
    text = _vm_stat_output()
    return _parse_vm_stat(text) if text is not None else None


def _parse_vm_stat(text: str) -> int | None:
    """Parse vm_stat output into free+inactive+speculative bytes.

    Purgeable pages are deliberately left out: they are not a disjoint pool
    (a purgeable page is also counted as active or inactive), so adding them
    would double-count and overstate headroom. This feeds a safety guard,
    so the fallback errs low, never high.
    """
    page_match = re.search(r"page size of (\d+) bytes", text)
    if not page_match:
        return None
    wanted = ("Pages free", "Pages inactive", "Pages speculative")
    try:
        # int() raises ValueError on a digit run past Python's int-string
        # limit; a corrupted reading must stay "unparseable" (None), never
        # escape the guard as an exception.
        page_size = int(page_match.group(1))
        total_pages = 0
        for line in text.splitlines():
            for label in wanted:
                if line.startswith(label):
                    digits = re.sub(r"[^\d]", "", line.split(":", 1)[-1])
                    if digits:
                        total_pages += int(digits)
    except ValueError:
        return None
    return total_pages * page_size if total_pages else None


def _nearest_existing_ancestor(path: Path) -> Path:
    """path itself, or its closest ancestor that exists; path if none does.

    The patch directory is created on the first successful write, so on a
    first run neither it nor its parent may exist yet. Measuring the nearest
    existing ancestor reads the filesystem the directory will be created on,
    without creating anything.
    """
    for candidate in (path, *path.parents):
        if candidate.exists():
            return candidate
    return path


def _free_disk_bytes(path: Path) -> int | None:
    """Return free bytes on the filesystem that holds (or will hold) path.

    None only when even the nearest existing ancestor cannot be measured;
    the disk guard then fails open per contract.disk_guard.
    """
    import shutil

    try:
        return shutil.disk_usage(str(_nearest_existing_ancestor(path))).free
    except OSError:
        return None


_LANE_FOLDERS = ("pending", "processing")


def _lane_depth(job_type: str) -> int:
    """Count every pending+processing job file of job_type (this type only).

    Deliberately NOT queue_ops.list_pending: that returns only jobs that are
    due now, and every deferral sets a future not_before, so deferred qwen
    jobs - exactly the backlog this cap exists to bound - would vanish from
    the count. Each job file's type is read from the file itself.
    """
    from core.fileutil import load_json_object
    from worker import queue_ops

    folders = queue_ops._ensure_dirs(queue_ops.QUEUE_ROOT)
    count = 0
    for folder in _LANE_FOLDERS:
        for path in queue_ops._list_job_paths(folders[folder]):
            data = load_json_object(path)
            if data is not None and str(data.get("type")) == job_type:
                count += 1
    return count


@dataclass(frozen=True)
class MemoryCheck:
    """The memory guard's verdict plus the figures behind it (explain mode reports them).

    requirement is "model_resident+margin" (a cold load), "margin_only" (the
    model is already resident in Ollama) or "unguarded" (no memory reading).
    """

    verdict: str | None
    requirement: str
    required_gb: float | None
    available_bytes: int | None


def _assess_memory(host: str, model: str, model_resident_gb: float | None = None) -> MemoryCheck:
    """Apply the memory precheck for model on host. Fails open on no reading.

    A cold load needs model_resident_gb + memory_margin_gb. Only when that
    is not met is Ollama asked whether model is already loaded; if it is,
    the generation allocates no new model memory and only the margin is
    required. An unanswered /api/ps keeps the full requirement.
    ``model_resident_gb`` overrides the default model's estimate.
    """
    available = _available_memory_bytes()
    if available is None:
        _log.warning("qwen: memory reading unavailable; proceeding without a memory guard")
        return MemoryCheck(None, "unguarded", None, None)
    resident_gb = model_resident_gb or contract.THRESHOLDS.model_resident_gb
    full_gb = resident_gb + contract.THRESHOLDS.memory_margin_gb
    if available >= full_gb * _GIB:
        return MemoryCheck(None, "model_resident+margin", full_gb, available)
    margin_gb = contract.THRESHOLDS.memory_margin_gb
    if available >= margin_gb * _GIB and ollama._model_loaded(host, model):
        return MemoryCheck(None, "margin_only", margin_gb, available)
    return MemoryCheck("deferred-low-memory", "model_resident+margin", full_gb, available)


def _check_memory_guard(
    host: str, model: str, model_resident_gb: float | None = None
) -> str | None:
    """Return "deferred-low-memory" if insufficient, else None. Fails open."""
    return _assess_memory(host, model, model_resident_gb).verdict


def _check_disk_guard() -> str | None:
    """Return "deferred-low-disk" if insufficient, else None. Fails open."""
    free = _free_disk_bytes(jobfiles._patch_dir())
    if free is None:
        _log.warning("qwen: disk reading unavailable; proceeding without a disk guard")
        return None
    if free < contract.THRESHOLDS.min_free_disk_gb * _GIB:
        return "deferred-low-disk"
    return None


def _check_admission_cap() -> str | None:
    """Return "terminal-lane-over-capacity" if the qwen_patch lane is full, else None."""
    if _lane_depth(JOB_TYPE) >= contract.THRESHOLDS.max_lane_depth:
        return "terminal-lane-over-capacity"
    return None
