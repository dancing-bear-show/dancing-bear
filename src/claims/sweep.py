"""``claims round sweep``: gather new receipt files into ``<round dir>/intake/`` for review.

Sources (folders, WhatsApp media, Gmail attachments; see ``sweep_sources``) yield
candidate files received since a cut-off. Each is deduped by content sha256
against every receipt already known: files under each round's ``Receipts/`` and
``intake/``, every round.yaml ``file:`` entry, and every hash recorded in a
round's ``sweep.yaml`` (so a file rejected at review is not swept again).

Without ``apply`` nothing is written. With it, each new file is copied to
``intake/<PROVIDER>-<date>-<letter><ext>`` (0600, temp file + hard link, so an
existing file is never replaced), verified by hash, and recorded in
``sweep.yaml`` with best-effort guesses parsed from PDF text.

round.yaml is never written here: it stays the reviewed source of truth.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import tempfile
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from core.cli_errors import CLIError, ConfigError
from core.fileutil import atomic_write_text, file_sha256

from .config import UNKNOWN_PROVIDER, ClaimsConfig, Round
from .round import ROUND_FILE, read_round_text
from .sweep_sources import Candidate

INTAKE_DIR = "intake"
SWEEP_FILE = "sweep.yaml"
RECEIPTS_DIR = "Receipts"
TMP_PREFIX = ".sweep-"
ARCHIVED, INTAKE, SWEPT, BATCH = "archived", "intake", "swept", "batch"
_ALPHABET = "abcdefghijklmnopqrstuvwxyz"
_MONTHS = "Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec"
# The captured code must also hold a digit (checked in guess_from_text).
RE_GUESS_INVOICE = re.compile(r"\b(?:invoice|inv|receipt)\b(?:\s*(?:no\.?|number))?[\s:#]*(\w[\w-]*)", re.I)  # fmt: skip
RE_GUESS_AMOUNT = re.compile(
    r"\b(?:total|amount paid|paid|balance due|amount)\b[^\d\n]{0,20}?(\d{1,5}(?:,\d{3})*\.\d{2})\b",
    re.I,
)
RE_GUESS_ISO = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
RE_GUESS_LONG = re.compile(rf"\b({_MONTHS})[a-z]*\.?\s+(\d{{1,2}}),?\s+(\d{{4}})\b", re.I)


@dataclass
class Guess:
    """Values parsed from a PDF's text. Unverified: for the reviewer only."""

    invoice: str | None = None
    date: str | None = None
    amount: str | None = None

    def as_dict(self) -> dict[str, str]:
        return {k: v for k, v in vars(self).items() if v}


@dataclass
class SweepItem:
    file: str  # name inside intake/
    source: str
    provider: str
    received: str  # YYYY-MM-DDTHH:MM, local time
    sha256: str
    guess: Guess | None = None


@dataclass
class SweepResult:
    round: int
    intake: str
    since: str
    applied: bool
    found: dict[str, int] = field(default_factory=dict)  # by source
    new: list[SweepItem] = field(default_factory=list)
    duplicates: dict[str, int] = field(default_factory=dict)  # by source
    duplicate_of: dict[str, int] = field(default_factory=dict)  # archived/intake/swept/batch
    sweep_file: str = ""
    warnings: list[str] = field(default_factory=list)


@dataclass
class _Planned:
    item: SweepItem
    candidate: Candidate


# ------------------------------------------------------------------ known hashes


def _files_under(root: Path) -> Iterable[Path]:
    if not root.is_dir():
        return []
    return (p for p in sorted(root.rglob("*")) if p.is_file() and not p.name.startswith("."))


def _round_yaml_files(rnd: Round, warnings: list[str]) -> list[Path]:
    """Files named by a round's round.yaml (read as plain data, not validated)."""
    path = rnd.dir / ROUND_FILE
    if not path.is_file():
        return []
    raw = read_round_text(path.read_text(encoding="utf-8"), path)
    entries = raw.get("receipts") if isinstance(raw, dict) else None
    out = []
    for i, entry in enumerate(entries if isinstance(entries, list) else []):
        value = entry.get("file") if isinstance(entry, dict) else None
        if not isinstance(value, str) or not value.strip():
            continue
        p = Path(os.path.expanduser(value.strip()))
        p = p if p.is_absolute() else rnd.dir / p
        if p.is_file():
            out.append(p)
        else:
            warnings.append(f"round {rnd.number}: receipts[{i}].file not found; not deduped")
    return out


def _swept_hashes(rnd: Round) -> set[str]:
    path = rnd.dir / SWEEP_FILE
    if not path.is_file():
        return set()
    return {e["sha256"] for e in load_sweep_entries(path)}


def known_hashes(cfg: ClaimsConfig, warnings: list[str]) -> dict[str, str]:
    """sha256 -> where it is already held (archived, intake or swept), over every round."""
    known: dict[str, str] = {}
    for rnd in cfg.rounds.values():
        for p in [*_round_yaml_files(rnd, warnings), *_files_under(rnd.dir / RECEIPTS_DIR)]:
            known.setdefault(file_sha256(p), ARCHIVED)
        for p in _files_under(rnd.dir / INTAKE_DIR):
            known.setdefault(file_sha256(p), INTAKE)
        for h in _swept_hashes(rnd):
            known.setdefault(h, SWEPT)
    return known


# ------------------------------------------------------------------ naming


def _letters(i: int) -> str:
    """0 -> a, 25 -> z, 26 -> aa, ..."""
    out = ""
    i += 1
    while i:
        i, r = divmod(i - 1, len(_ALPHABET))
        out = _ALPHABET[r] + out
    return out


def intake_name(provider: str, day: date, suffix: str, taken: set[str]) -> str:
    """First free ``<PROVIDER>-<YYYY-MM-DD>-<letter><suffix>``; adds it to ``taken``."""
    i = 0
    while True:
        name = f"{provider}-{day.isoformat()}-{_letters(i)}{suffix}"
        if name.lower() not in taken:
            taken.add(name.lower())
            return name
        i += 1


# ------------------------------------------------------------------ plan


def plan_sweep(
    cfg: ClaimsConfig, number: int, since: datetime, candidates: Iterable[Candidate]
) -> tuple[SweepResult, list[_Planned]]:
    """Dedupe and name every candidate; reads only."""
    rnd = cfg.rounds.get(number)
    if rnd is None:
        raise ConfigError(f"round {number} is not configured", hint="add it under rounds:")
    intake = rnd.dir / INTAKE_DIR
    result = SweepResult(
        round=number, intake=str(intake), since=since.isoformat(timespec="minutes"), applied=False
    )
    known = known_hashes(cfg, result.warnings)
    taken = {p.name.lower() for p in intake.iterdir()} if intake.is_dir() else set()
    # Names already recorded in sweep.yaml stay reserved even if the file left intake/.
    sweep_path = rnd.dir / SWEEP_FILE
    if sweep_path.is_file():
        taken.update(
            Path(str(e.get("file", ""))).name.lower() for e in load_sweep_entries(sweep_path)
        )
    found: Counter[str] = Counter()
    dupes: Counter[str] = Counter()
    dupe_of: Counter[str] = Counter()
    planned: list[_Planned] = []
    for c in candidates:
        found[c.source] += 1
        digest = c.sha256()
        if digest in known:
            dupes[c.source] += 1
            dupe_of[known[digest]] += 1
            continue
        known[digest] = BATCH
        provider = c.provider or UNKNOWN_PROVIDER
        item = SweepItem(
            file=intake_name(provider, c.received.date(), c.suffix, taken),
            source=c.source,
            provider=provider,
            received=c.received.isoformat(timespec="minutes"),
            sha256=digest,
        )
        planned.append(_Planned(item, c))
    result.found, result.duplicates, result.duplicate_of = dict(found), dict(dupes), dict(dupe_of)
    result.new = [p.item for p in planned]
    return result, planned


# ------------------------------------------------------------------ guesses


def _guess_date(text: str) -> str | None:
    m = RE_GUESS_ISO.search(text)
    if m:
        with contextlib.suppress(ValueError):
            return date.fromisoformat(m.group(1)).isoformat()
    m = RE_GUESS_LONG.search(text)
    if m:
        with contextlib.suppress(ValueError):
            day = datetime.strptime(f"{m.group(1)[:3]} {m.group(2)} {m.group(3)}", "%b %d %Y")
            return day.date().isoformat()
    return None


def guess_from_text(text: str) -> Guess:
    codes = (m.group(1) for m in RE_GUESS_INVOICE.finditer(text))
    amt = RE_GUESS_AMOUNT.search(text)
    return Guess(
        invoice=next((c for c in codes if any(ch.isdigit() for ch in c)), None),
        date=_guess_date(text),
        amount=amt.group(1).replace(",", "") if amt else None,
    )


def guess_from_pdf(path: Path) -> Guess | None:
    """Guesses from ``pdftotext`` output; None when not a PDF or text is unavailable."""
    from .statements import pdf_to_text

    if path.suffix.lower() != ".pdf":
        return None
    try:
        text = pdf_to_text(path)
    except CLIError:  # pdftotext missing or failed: guesses are optional
        return None
    guess = guess_from_text(text)
    return guess if guess.as_dict() else None


# ------------------------------------------------------------------ sweep.yaml


def load_sweep_entries(path: Path) -> list[dict[str, Any]]:
    """Entries of an existing sweep.yaml; ConfigError if it is not one this tool wrote."""
    import yaml  # lazy: optional at import time

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"{path}: unreadable: {type(exc).__name__}") from exc
    entries = raw.get("candidates") if isinstance(raw, dict) else None
    if not isinstance(entries, list) or not all(
        isinstance(e, dict) and isinstance(e.get("sha256"), str) for e in entries
    ):
        raise ConfigError(f"{path}: expected candidates: a list of entries with sha256")
    return entries


def _entry(p: _Planned) -> dict[str, Any]:
    item = p.item
    entry: dict[str, Any] = {
        "file": f"{INTAKE_DIR}/{item.file}",
        "sha256": item.sha256,
        "source": item.source,
        "origin": p.candidate.origin,
        "original_name": p.candidate.name,
        "received": item.received,
        "provider_guess": item.provider,
    }
    if item.guess:
        entry["guess"] = item.guess.as_dict()
    return entry


def dump_sweep(number: int, entries: list[dict[str, Any]]) -> str:
    import yaml

    header = (
        f"# Round {number} sweep: files gathered into intake/ for review.\n"
        "# provider_guess and guess: are unverified. Nothing here is read by build-round\n"
        "# or reconcile; copy reviewed receipts into round.yaml by hand.\n"
    )
    body = yaml.safe_dump(
        {"round": number, "candidates": entries}, sort_keys=False, allow_unicode=True
    )
    return header + body


# ------------------------------------------------------------------ apply


def _check_destinations(intake: Path, planned: list[_Planned]) -> None:
    """Refuse before copying anything when intake or any destination is already taken."""
    if intake.is_symlink() or (intake.exists() and not intake.is_dir()):
        raise ConfigError(f"{intake}: not a directory")
    for p in planned:
        dst = intake / p.item.file
        if os.path.lexists(dst):
            raise ConfigError(f"{dst.name} already exists in intake; re-run the sweep")


def _copy_one(intake: Path, p: _Planned) -> None:
    """Write the candidate to a temp file, hard-link it into place (never replacing), verify."""
    data = p.candidate.read_bytes()
    if hashlib.sha256(data).hexdigest() != p.item.sha256:
        raise ConfigError(f"{p.item.file}: source changed since it was hashed")
    dst = intake / p.item.file
    fd, tmp = tempfile.mkstemp(dir=intake, prefix=TMP_PREFIX, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            os.fchmod(fh.fileno(), 0o600)
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.link(tmp, dst)
        except FileExistsError:
            raise ConfigError(f"{dst.name} already exists in intake; not replaced") from None
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
    if file_sha256(dst) != p.item.sha256:
        raise ConfigError(f"{dst.name}: copy does not match its source")


def apply_sweep(cfg: ClaimsConfig, result: SweepResult, planned: list[_Planned]) -> SweepResult:
    """Copy each planned file into intake/ and record it in sweep.yaml."""
    rnd = cfg.rounds[result.round]
    intake = Path(result.intake)
    sweep_path = rnd.dir / SWEEP_FILE
    if sweep_path.is_symlink():
        raise ConfigError(f"{sweep_path}: is a symlink; refusing to write through it")
    existing = load_sweep_entries(sweep_path) if sweep_path.exists() else []
    _check_destinations(intake, planned)
    result.applied = True
    result.sweep_file = str(sweep_path)
    if not planned:
        return result
    intake.mkdir(mode=0o700, parents=True, exist_ok=True)
    have = {e["sha256"] for e in existing}
    copied: list[_Planned] = []
    copy_error: Exception | None = None
    try:
        for p in planned:
            _copy_one(intake, p)
            copied.append(p)
            p.item.guess = guess_from_pdf(intake / p.item.file)
    except Exception as exc:  # re-raised below, after sweep.yaml records what landed
        copy_error = exc
    # Record whatever reached intake/, even when a later copy failed.
    if copied:
        entries = existing + [_entry(p) for p in copied if p.item.sha256 not in have]
        try:
            atomic_write_text(
                sweep_path,
                dump_sweep(result.round, entries),
                refuse_symlink=True,
                new_file_mode=0o600,
                keep_existing_mode=False,
            )
        except Exception as write_error:
            if copy_error is not None:
                write_error.__cause__ = copy_error  # keep both causes
            raise
    if copy_error is not None:
        raise copy_error
    return result
