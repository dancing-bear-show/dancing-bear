"""Parse insurer claim statements (``pdftotext -layout`` text) into lines.

A statement that does not tie — any "Total for X" differing from the sum of
the lines parsed for X — raises :class:`StatementIntegrityError`. Callers must
let it abort the run: skipping the statement would leave every receipt on it
unmatched, and each would then be reported as missing and resubmitted.
"""

from __future__ import annotations

import re
import shutil
import subprocess  # nosec B404 - one fixed-argv call to pdftotext below
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from core.cli_errors import CLIError, ConfigError, ExitCode

from .config_types import OTHER_GROUP, ClaimsConfig, Group

MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
RE_CLAIM_FOR = re.compile(r"^\s*Claim for (.+?)\s*$")
RE_CLAIM_NO = re.compile(r"Claim Number (\S+)")
RE_DATE = re.compile(rf"^\s*((?:{MONTHS}) \d{{1,2}}, \d{{4}})\s*$")
# desc, claimed, eligible, (deductible/adjust), pct, [paid by another plan], paid
RE_LINE = re.compile(
    r"^\s{1,6}(\S.*?)\s{2,}([\d,]+\.\d\d)\s+([\d,]+\.\d\d)\s+([\d,]+\.\d\d)\s+(\d+)%\s+"
    r"(?:[\d,]+\.\d\d\s+)?([\d,]+\.\d\d)\s*$"
)
RE_PAID_TO = re.compile(r"Amount paid to (.+?)\s{2,}")
RE_NOTES = re.compile(r"See notes? ([A-Z0-9, ]+?)\s+below")
RE_TOTAL = re.compile(r"Total for (.+?)\s{2,}\$([\d,]+\.\d\d)\s+\$([\d,]+\.\d\d)")
RE_NOTE_DEF = re.compile(r"^Note ([A-Z][0-9A-Z]+)\s+(.*)$")
ESTIMATE_MARKER = "expense estimate"
ESTIMATE_WINDOW = 3000
DATE_HEADER_LINES = 12
DETAILS_MARKER = "Details of your"
STATEMENT_SUFFIXES = (".pdf", ".txt")


class StatementIntegrityError(CLIError):
    """A statement's per-person totals do not tie to its parsed lines."""

    def __init__(self, message: str, hint: str | None = None):
        super().__init__(
            message,
            ExitCode.ERROR,
            hint
            or "fix the parser or remove the file; reconcile will not run on a partial statement set",
        )


class StatementReadError(CLIError):
    """A statement file could not be converted to text."""

    def __init__(self, message: str):
        super().__init__(message, ExitCode.ERROR, None)


@dataclass
class StatementLine:
    id: int
    stmt_date: str
    claim: str
    person: str
    date: str
    desc: str
    claimed: float
    eligible: float
    pct: int
    paid: float
    notes: tuple[str, ...]
    direct: str
    group: str


@dataclass
class SkippedStatement:
    file: str
    reason: str


@dataclass
class PaidDiffers:
    """A skipped duplicate whose paid figures differ from the copy kept."""

    file: str
    kept: str
    stmt_date: str
    people: str
    paid_change: float  # this file's paid total minus the kept copy's


@dataclass
class StatementSet:
    lines: list[StatementLine] = field(default_factory=list)
    notes: dict[str, str] = field(default_factory=dict)
    files: list[str] = field(default_factory=list)
    skipped: list[SkippedStatement] = field(default_factory=list)
    paid_differs: list[PaidDiffers] = field(default_factory=list)


def num(s: str) -> float:
    return float(s.replace(",", ""))


def _iso(s: str) -> str:
    return datetime.strptime(s, "%B %d, %Y").date().isoformat()


def classify(text: str, groups: tuple[Group, ...], *, statement: bool) -> str:
    """Return the first group whose patterns match ``text``, else ``Other``."""
    for g in groups:
        pats = g.statement_patterns if statement else g.receipt_patterns
        if any(p.search(text) for p in pats):
            return g.name
    return OTHER_GROUP


def _statement_date(lines: list[str]) -> str:
    for ln in lines[:DATE_HEADER_LINES]:
        if m := RE_DATE.match(ln):
            return _iso(m.group(1))
    return ""


def _direct_payee(lines: list[str]) -> str:
    """Payee from the last "Amount paid to X" row; "" when paid to an account."""
    paid_to = ""
    for ln in lines:
        if m := RE_PAID_TO.search(ln):
            paid_to = m.group(1).strip()
    return paid_to if paid_to and "account" not in paid_to.lower() else ""


def harvest_notes(lines: list[str]) -> dict[str, str]:
    """Note code -> meaning, as printed in the statement's notes section."""
    return {m.group(1): m.group(2).strip() for ln in lines if (m := RE_NOTE_DEF.match(ln))}


def _codes(raw: str) -> list[str]:
    return [c for c in raw.replace(" ", "").split(",") if c]


@dataclass
class _Cursor:
    person: str | None = None
    claim: str = ""
    date: str | None = None
    claim_notes: list[str] = field(default_factory=list)


def _line_desc(desc: str, prev: str) -> str:
    # Drug lines print the DIN / numbered item on their own row under the name.
    if desc.startswith(("1.", "(DIN")) or desc[0].isdigit():
        return f"{prev} {desc}"
    return desc


def _line_notes(nxt: str) -> list[str]:
    mn = RE_NOTES.search(nxt)
    return _codes(mn.group(1)) if mn and not RE_LINE.match(nxt) else []


def person_on_statement(printed: str, fname: str, cfg: ClaimsConfig) -> str:
    """Person key for a printed name; an unknown name aborts the run.

    Kept raw, an unknown name would match no receipt, so every receipt of that
    person on the statement would be reported missing and resubmitted.
    """
    key = cfg.person_for_statement_name(printed)
    if key is None:
        raise StatementIntegrityError(
            f"{fname}: statement names {printed.strip()!r}, which matches no configured person",
            hint=f"add it to people.<key>.statement_name in {cfg.path}",
        )
    return key


def _advance(cur: _Cursor, ln: str, fname: str, cfg: ClaimsConfig) -> bool:
    """Update the cursor from a header row; True when ``ln`` was consumed."""
    if m := RE_CLAIM_FOR.match(ln):
        cur.person = person_on_statement(m.group(1), fname, cfg)
        cur.date = None
        return True
    if m := RE_CLAIM_NO.search(ln):
        cur.claim = m.group(1)
        mn = RE_NOTES.search(ln)
        cur.claim_notes = _codes(mn.group(1)) if mn else []
        cur.date = None
        return True
    if cur.person and (m := RE_DATE.match(ln)):
        cur.date = _iso(m.group(1))
        return True
    return False


def parse_statement(text: str, fname: str, cfg: ClaimsConfig) -> list[StatementLine]:
    """Parse one statement's text into lines; raise if any person's total does not tie."""
    lines = text.splitlines()
    stmt_date = _statement_date(lines)
    direct = _direct_payee(lines)
    out: list[StatementLine] = []
    cur = _Cursor()
    in_details = False
    for i, ln in enumerate(lines):
        in_details = in_details or DETAILS_MARKER in ln
        if not in_details or _advance(cur, ln, fname, cfg):
            continue
        m = RE_LINE.match(ln)
        if not (m and cur.person and cur.date):
            continue
        desc = _line_desc(m.group(1).strip(), lines[i - 1].strip())
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        codes = [c for c in cur.claim_notes + _line_notes(nxt) if c not in cfg.notes.ignore]
        out.append(
            StatementLine(
                id=-1,
                stmt_date=stmt_date,
                claim=cur.claim,
                person=cur.person,
                date=cur.date,
                desc=desc,
                claimed=num(m.group(2)),
                eligible=num(m.group(3)),
                pct=int(m.group(5)),
                paid=num(m.group(6)),
                notes=tuple(dict.fromkeys(codes)),
                direct=direct,
                group=classify(desc, cfg.groups, statement=True),
            )
        )
    _check_totals(text, out, fname, cfg)
    return out


def _check_totals(text: str, out: list[StatementLine], fname: str, cfg: ClaimsConfig) -> None:
    """Every person with lines has a "Total for" row, and both its totals tie.

    The row prints the claimed total, then the paid total. Paid is checked too:
    caps are built on it, and a misread paid column (the optional "paid by
    another plan" column shifting what RE_LINE captures) leaves claimed intact.
    """
    totalled: set[str] = set()
    for m in RE_TOTAL.finditer(text):
        who = person_on_statement(m.group(1), fname, cfg)
        totalled.add(who)
        mine = [r for r in out if r.person == who]
        got = round(sum(r.claimed for r in mine), 2)
        if abs(got - num(m.group(2))) > 0.01:
            raise StatementIntegrityError(
                f"{fname}: total for {who} is {m.group(2)} but parsed lines sum to {got:.2f}"
            )
        got_paid = round(sum(r.paid for r in mine), 2)
        if abs(got_paid - num(m.group(3))) > 0.01:
            raise StatementIntegrityError(
                f"{fname}: paid total for {who} is {m.group(3)} "
                f"but parsed lines sum to {got_paid:.2f}"
            )
    untotalled = sorted({r.person for r in out} - totalled)
    if untotalled:
        what = (
            "no 'Total for' rows" if not totalled else f"no total row for {', '.join(untotalled)}"
        )
        raise StatementIntegrityError(f"{fname}: parsed claim lines but found {what}")


def skip_reason(text: str, cfg: ClaimsConfig) -> str:
    """Why this statement is out of scope, or "" if it should be parsed."""
    # Digit-anchored: contract 23000 must not match inside 123000 or 230001.
    contract = re.escape(cfg.plan.contract)
    if not re.search(rf"Contract number\s*\n\s*.*?(?<!\d){contract}(?!\d)", text):
        return "different contract"
    if ESTIMATE_MARKER in text[:ESTIMATE_WINDOW]:
        return "expense estimate (not a claim)"
    return ""


def pdf_to_text(path: Path) -> str:
    """Run ``pdftotext -layout`` on ``path`` (poppler must be installed)."""
    exe = shutil.which("pdftotext")
    if not exe:
        raise ConfigError(
            "pdftotext not found (needed to read statement PDFs)",
            hint="install poppler: `brew install poppler` or `apt install poppler-utils`",
        )
    try:
        proc = subprocess.run(  # nosec B603 - fixed argv, resolved binary, no shell
            [exe, "-layout", str(path), "-"], capture_output=True, text=True, check=True
        )
    except subprocess.CalledProcessError as exc:
        raise StatementReadError(f"{path.name}: pdftotext failed: {exc.stderr.strip()}") from exc
    return proc.stdout


def read_statement_text(path: Path) -> str:
    """Text of a statement: ``.txt`` is read as-is, anything else goes through pdftotext."""
    if path.suffix.lower() == ".txt":
        return path.read_text(encoding="utf-8")
    return pdf_to_text(path)


def statement_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(
        p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in STATEMENT_SUFFIXES
    )


Identity = tuple[str, tuple[tuple[str, float], ...]]


@dataclass(frozen=True)
class _Seen:
    file: str
    paid: tuple[tuple[str, float, float], ...]


def _identity(rows: list[StatementLine]) -> Identity:
    """Statement identity: its date plus the set of (claim, claimed) pairs."""
    return rows[0].stmt_date, tuple(sorted({(r.claim, r.claimed) for r in rows}))


def _paid_signature(rows: list[StatementLine]) -> tuple[tuple[str, float, float], ...]:
    return tuple(sorted((r.claim, r.claimed, r.paid) for r in rows))


def add_statement(
    result: StatementSet, seen: dict[Identity, _Seen], text: str, fname: str, cfg: ClaimsConfig
) -> None:
    """Parse ``text`` into ``result`` unless out of scope or a duplicate."""
    reason = skip_reason(text, cfg)
    if reason:
        result.skipped.append(SkippedStatement(fname, reason))
        return
    rows = parse_statement(text, fname, cfg)
    result.notes.update(harvest_notes(text.splitlines()))
    if not rows:
        result.skipped.append(SkippedStatement(fname, "no claim lines"))
        return
    key = _identity(rows)
    earlier = seen.get(key)
    if earlier is not None:
        # Identity ignores paid amounts; an adjusted re-issue would look the
        # same, so say so instead of dropping it silently.
        why = "duplicate of an earlier statement"
        paid = _paid_signature(rows)
        if earlier.paid != paid:
            why = f"{why} ({earlier.file}) but PAID AMOUNTS DIFFER - check for an adjustment"
            change = sum(p for *_, p in paid) - sum(p for *_, p in earlier.paid)
            people = ", ".join(sorted({r.person for r in rows}))
            result.paid_differs.append(
                PaidDiffers(fname, earlier.file, rows[0].stmt_date, people, round(change, 2))
            )
        result.skipped.append(SkippedStatement(fname, why))
        return
    seen[key] = _Seen(fname, _paid_signature(rows))
    result.files.append(fname)
    result.lines.extend(rows)


def load_statements(cfg: ClaimsConfig) -> StatementSet:
    """Parse every statement in ``cfg.statements_dir``; integrity errors propagate."""
    result = StatementSet()
    seen: dict[Identity, _Seen] = {}
    for path in statement_files(cfg.statements_dir):
        add_statement(result, seen, read_statement_text(path), path.name, cfg)
    for i, line in enumerate(result.lines):
        line.id = i
    return result
