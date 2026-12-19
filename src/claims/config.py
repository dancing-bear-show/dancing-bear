"""Load and validate the claims config (``claims.yaml``).

Everything personal — names as the insurer prints them, the contract number,
where receipts live — is kept in this file, outside the checkout. The repo
ships only ``config/claims.example.yaml`` with invented values.

Resolution order: ``--config`` flag, ``$DANCING_BEAR_CLAIMS_CONFIG``, then
``core.paths.config_file("claims.yaml")``.
"""

from __future__ import annotations

import os
import re
import string
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from core.cli_errors import ConfigError
from core.paths import config_file, output_dir

ENV_CONFIG = "DANCING_BEAR_CLAIMS_CONFIG"
CONFIG_NAME = "claims.yaml"
DOMAIN = "claims"
OTHER_GROUP = "Other"
CLAIM_NUMBER_GROUPS = ("received", "batch", "seq")
FALLBACK_BASES = ("larger", "receipt")

_TOP_KEYS = {
    "people",
    "plan",
    "groups",
    "data_root",
    "statements_dir",
    "output",
    "rounds",
    "resubmit_after_days",
    "near_cap_margin",
    "notes",
    "claim_form",
    "sweep",
}
_PERSON_KEYS = {"statement_name", "relationship", "form_row", "receipts_dir"}
_PLAN_KEYS = {"contract", "coverage_pct", "coverage_start", "claim_number_pattern", "insurer"}
_GROUP_KEYS = {
    "name",
    "cap",
    "statement_patterns",
    "receipt_patterns",
    "amount_fallback",
    "fallback_base",
}
_ROUND_KEYS = {"dir", "mailed", "received", "note", "xlsx"}
_NOTES_KEYS = {"labels", "ignore", "actionable"}
_CLAIM_FORM_KEYS = {
    "form",
    "spec",
    "values",
    "table",
    "amount",
    "total",
    "signed",
    "forms",
    "files",
    "export",
}
_FILES_KEYS = {"claim", "packet", "summary"}
_SWEEP_KEYS = {"providers", "whatsapp_db"}
_SWEEP_PROVIDER_KEYS = {"whatsapp_chats", "gmail_from", "gmail_query", "file_patterns"}
# A provider key prefixes intake file names (APR-2026-12-16-a.pdf): no '-' or separators.
PROVIDER_KEY_RE = re.compile(r"[A-Za-z0-9]{1,16}")
UNKNOWN_PROVIDER = "UNK"
# A gmail_from entry is spliced into from:(a OR b); keep it to address characters.
GMAIL_FROM_RE = re.compile(r"[A-Za-z0-9._%+@-]+")
_EXPORT_KEYS = {"dir", "prefix"}
# A form key names output files, so it is held to a file-name-safe shape.
FORM_KEY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
FILE_PLACEHOLDERS = ("form", "round", "year")
DEFAULT_FILES = {
    "claim": "claim_{year}_{form}.pdf",
    "packet": "COMPLETE_claim_{form}.pdf",
    "summary": "claims_{year}-{round}.xlsx",
}
DEFAULT_EXPORT_PREFIX = "s{round}_"


@dataclass(frozen=True)
class Person:
    key: str
    statement_name: str
    # Validated, not read: claim forms take the relationship from form_row.
    relationship: str  # noqa
    # Spec table columns for this person's claimant row on a claim form.
    form_row: dict[str, str] = field(default_factory=dict)
    # Folder name under Receipts/<provider>/ for this person's archived receipts.
    receipts_dir: str = ""

    @property
    def receipts_folder(self) -> str:
        return self.receipts_dir or self.key


@dataclass(frozen=True)
class Plan:
    contract: str
    coverage_pct: float
    coverage_start: date
    claim_number_pattern: re.Pattern[str] | None = None
    insurer: str = "insurer"

    @property
    def coverage(self) -> float:
        return self.coverage_pct / 100

    def decode_claim_number(self, claim: str) -> dict[str, str]:
        """Return the received/batch/seq parts of ``claim``, or {} on no match."""
        if self.claim_number_pattern is None:
            return {}
        m = self.claim_number_pattern.fullmatch(claim)
        return {k: m.group(k) for k in CLAIM_NUMBER_GROUPS} if m else {}


@dataclass(frozen=True)
class Group:
    name: str
    cap: float | None
    statement_patterns: tuple[re.Pattern[str], ...]
    receipt_patterns: tuple[re.Pattern[str], ...]
    amount_fallback: bool = False
    # Base for "reduced" on an amount-differs match: the larger of statement
    # and receipt amounts, or the receipt amount (drugs under COB list full
    # price on the statement while the receipt is the patient-pays part).
    fallback_base: str = "larger"


@dataclass(frozen=True)
class Round:
    number: int
    dir: Path
    mailed: date | None = None
    received: date | None = None
    note: str = ""
    xlsx: str | None = None


@dataclass(frozen=True)
class NoteRules:
    labels: dict[str, str] = field(default_factory=dict)
    ignore: frozenset[str] = frozenset()
    actionable: frozenset[str] = frozenset()

    def label(self, code: str) -> str:
        return self.labels.get(code, code)


@dataclass(frozen=True)
class ClaimFiles:
    """Output file-name templates; placeholders {form} {round} {year}."""

    claim: str = DEFAULT_FILES["claim"]
    packet: str = DEFAULT_FILES["packet"]
    summary: str = DEFAULT_FILES["summary"]


@dataclass(frozen=True)
class ClaimExport:
    dir: Path | None = None
    prefix: str = DEFAULT_EXPORT_PREFIX


@dataclass(frozen=True)
class ClaimForm:
    """How build-round fills the insurer's claim form (``claim_form:``)."""

    form: str | None
    spec: Path | None
    values: dict[str, str]
    forms: dict[str, tuple[str, ...]]
    table: str = "claimants"
    amount: str = "amount"
    total: str = "total"
    signed: str = "signed"
    files: ClaimFiles = field(default_factory=ClaimFiles)
    export: ClaimExport = field(default_factory=ClaimExport)


@dataclass(frozen=True)
class SweepProvider:
    """Where one provider's receipts arrive (``sweep.providers.<KEY>``)."""

    key: str
    whatsapp_chats: tuple[str, ...] = ()
    gmail_from: tuple[str, ...] = ()
    gmail_query: tuple[str, ...] = ()
    file_patterns: tuple[re.Pattern[str], ...] = ()


@dataclass(frozen=True)
class SweepConfig:
    """``claims round sweep`` sources (``sweep:``)."""

    providers: dict[str, SweepProvider]
    whatsapp_db: Path | None = None

    def provider_for_file(self, name: str) -> str | None:
        """First provider whose file_patterns match ``name``; None if none do."""
        return next(
            (
                p.key
                for p in self.providers.values()
                if any(r.search(name) for r in p.file_patterns)
            ),
            None,
        )


@dataclass(frozen=True)
class ClaimsConfig:
    path: Path
    people: dict[str, Person]
    plan: Plan
    groups: tuple[Group, ...]
    data_root: Path
    statements_dir: Path
    output: Path
    rounds: dict[int, Round]
    resubmit_after_days: int = 30
    near_cap_margin: float = 150.0
    notes: NoteRules = field(default_factory=NoteRules)
    claim_form: ClaimForm | None = None
    sweep: SweepConfig | None = None

    def person_for_statement_name(self, name: str) -> str | None:
        """Map a name printed on a statement to a person key; None if unknown."""
        name = name.strip()
        return next((p.key for p in self.people.values() if p.statement_name == name), None)

    def group_by_name(self, name: str) -> Group | None:
        return next((g for g in self.groups if g.name == name), None)


# --------------------------------------------------------------------- helpers


def _fail(path: Path, where: str, msg: str) -> ConfigError:
    return ConfigError(f"{path}: {where}: {msg}")


def _mapping(path: Path, where: str, value: Any, allowed: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _fail(path, where, f"expected a mapping, got {type(value).__name__}")
    unknown = sorted(str(k) for k in value if k not in allowed)
    if unknown:
        raise _fail(path, where, f"unknown key(s): {', '.join(unknown)}")
    return value


def _str(path: Path, where: str, value: Any, *, required: bool = True) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        hint = " (quote it in YAML)" if isinstance(value, int | float) else ""
        raise _fail(path, where, f"expected a non-empty string{hint}")
    return value


def _date(path: Path, where: str, value: Any, *, required: bool) -> date | None:
    if value in (None, "") and not required:
        return None
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise _fail(path, where, f"expected a YYYY-MM-DD date, got {value!r}")


def _number(path: Path, where: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _fail(path, where, f"expected a number, got {value!r}")
    return float(value)


def _patterns(path: Path, where: str, value: Any) -> tuple[re.Pattern[str], ...]:
    if not isinstance(value, list) or not value:
        raise _fail(path, where, "expected a non-empty list of regexes")
    out = []
    for i, pat in enumerate(value):
        pat = _str(path, f"{where}[{i}]", pat)
        try:
            out.append(re.compile(pat, re.I))
        except re.error as exc:
            raise _fail(path, f"{where}[{i}]", f"invalid regex {pat!r}: {exc}") from exc
    return tuple(out)


def _resolve(base: Path, value: str) -> Path:
    p = Path(os.path.expanduser(value))
    return p if p.is_absolute() else base / p


# --------------------------------------------------------------------- sections


def _folder_name(path: Path, where: str, value: Any) -> str:
    """One plain folder name (no separators, not . or ..), or "" when unset."""
    if value is None:
        return ""
    name = _str(path, where, value).strip()
    if name in (".", "..") or "/" in name or "\\" in name:
        raise _fail(path, where, "expected a plain folder name")
    return name


def _parse_people(path: Path, raw: Any) -> dict[str, Person]:
    if not isinstance(raw, dict) or not raw:
        raise _fail(path, "people", "expected a non-empty mapping of person key -> settings")
    people: dict[str, Person] = {}
    seen_names: set[str] = set()
    for key, val in raw.items():
        where = f"people.{key}"
        key = _str(path, where, key)
        val = _mapping(path, where, val, _PERSON_KEYS)
        name = _str(path, f"{where}.statement_name", val.get("statement_name")).strip()
        if name in seen_names:
            raise _fail(path, f"{where}.statement_name", f"duplicate statement_name {name!r}")
        seen_names.add(name)
        rel = _str(path, f"{where}.relationship", val.get("relationship"))
        row = _str_mapping(path, f"{where}.form_row", val.get("form_row"))
        folder = _folder_name(path, f"{where}.receipts_dir", val.get("receipts_dir"))
        people[key] = Person(
            key=key, statement_name=name, relationship=rel, form_row=row, receipts_dir=folder
        )
    return people


def _str_mapping(path: Path, where: str, raw: Any) -> dict[str, str]:
    """A mapping of name -> string; values must be quoted strings in YAML."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise _fail(path, where, "expected a mapping of name -> string")
    return {
        _str(path, where, k): _str(path, f"{where}.{k}", v, required=False) for k, v in raw.items()
    }


def _parse_claim_pattern(path: Path, value: Any) -> re.Pattern[str] | None:
    if value is None:
        return None
    where = "plan.claim_number_pattern"
    pat = _str(path, where, value)
    try:
        compiled = re.compile(pat)
    except re.error as exc:
        raise _fail(path, where, f"invalid regex: {exc}") from exc
    missing = [g for g in CLAIM_NUMBER_GROUPS if g not in compiled.groupindex]
    if missing:
        raise _fail(path, where, f"missing named group(s): {', '.join(missing)}")
    return compiled


def _parse_plan(path: Path, raw: Any) -> Plan:
    raw = _mapping(path, "plan", raw, _PLAN_KEYS)
    contract = _str(path, "plan.contract", raw.get("contract")).strip()
    pct = _number(path, "plan.coverage_pct", raw.get("coverage_pct"))
    if not 0 < pct <= 100:
        raise _fail(path, "plan.coverage_pct", f"must be in (0, 100], got {pct:g}")
    start = _date(path, "plan.coverage_start", raw.get("coverage_start"), required=True)
    if start is None:  # unreachable: required=True raises instead
        raise _fail(path, "plan.coverage_start", "required")
    insurer = _str(path, "plan.insurer", raw.get("insurer", "insurer"))
    return Plan(
        contract=contract,
        coverage_pct=pct,
        coverage_start=start,
        claim_number_pattern=_parse_claim_pattern(path, raw.get("claim_number_pattern")),
        insurer=insurer,
    )


def _parse_group(path: Path, i: int, raw: Any) -> Group:
    where = f"groups[{i}]"
    raw = _mapping(path, where, raw, _GROUP_KEYS)
    name = _str(path, f"{where}.name", raw.get("name"))
    if name == OTHER_GROUP:
        raise _fail(path, f"{where}.name", f"{OTHER_GROUP!r} is reserved for unmatched items")
    cap_raw = raw.get("cap")
    cap = None if cap_raw is None else _number(path, f"{where}.cap", cap_raw)
    if cap is not None and cap < 0:
        raise _fail(path, f"{where}.cap", "must be >= 0 or null")
    fallback = raw.get("amount_fallback", False)
    if not isinstance(fallback, bool):
        raise _fail(path, f"{where}.amount_fallback", "expected true or false")
    base = raw.get("fallback_base", "larger")
    if base not in FALLBACK_BASES:
        raise _fail(path, f"{where}.fallback_base", f"expected one of {', '.join(FALLBACK_BASES)}")
    return Group(
        name=name,
        cap=cap,
        statement_patterns=_patterns(
            path, f"{where}.statement_patterns", raw.get("statement_patterns")
        ),
        receipt_patterns=_patterns(path, f"{where}.receipt_patterns", raw.get("receipt_patterns")),
        amount_fallback=fallback,
        fallback_base=base,
    )


def _parse_groups(path: Path, raw: Any) -> tuple[Group, ...]:
    if not isinstance(raw, list) or not raw:
        raise _fail(path, "groups", "expected a non-empty list")
    groups = tuple(_parse_group(path, i, g) for i, g in enumerate(raw))
    names = [g.name for g in groups]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise _fail(path, "groups", f"duplicate group name(s): {', '.join(dupes)}")
    return groups


def _round_number(path: Path, key: Any) -> int:
    if isinstance(key, bool):
        raise _fail(path, f"rounds.{key}", "round keys must be integers")
    if isinstance(key, int):
        return key
    if isinstance(key, str) and key.isdigit():
        return int(key)
    raise _fail(path, f"rounds.{key}", "round keys must be integers")


def _parse_rounds(path: Path, raw: Any, data_root: Path) -> dict[int, Round]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise _fail(path, "rounds", "expected a mapping of round number -> settings")
    rounds: dict[int, Round] = {}
    for key, val in raw.items():
        n = _round_number(path, key)
        where = f"rounds.{n}"
        if n in rounds:
            raise _fail(path, where, "duplicate round number")
        val = _mapping(path, where, val, _ROUND_KEYS)
        mailed = _date(path, f"{where}.mailed", val.get("mailed"), required=False)
        received = _date(path, f"{where}.received", val.get("received"), required=False)
        if received and not mailed:
            raise _fail(path, f"{where}.received", "set without a mailed date")
        xlsx = val.get("xlsx")
        rounds[n] = Round(
            number=n,
            dir=_resolve(data_root, _str(path, f"{where}.dir", val.get("dir"))),
            mailed=mailed,
            received=received,
            note=_str(path, f"{where}.note", val.get("note"), required=False),
            xlsx=_str(path, f"{where}.xlsx", xlsx) if xlsx is not None else None,
        )
    return dict(sorted(rounds.items()))


def _code_list(path: Path, where: str, value: Any) -> frozenset[str]:
    if value is None:
        return frozenset()
    if not isinstance(value, list):
        raise _fail(path, where, "expected a list of note codes")
    return frozenset(_str(path, f"{where}[{i}]", c).strip() for i, c in enumerate(value))


def _parse_notes(path: Path, raw: Any) -> NoteRules:
    if raw is None:
        return NoteRules()
    raw = _mapping(path, "notes", raw, _NOTES_KEYS)
    labels_raw = raw.get("labels") or {}
    if not isinstance(labels_raw, dict):
        raise _fail(path, "notes.labels", "expected a mapping of code -> short label")
    labels = {
        _str(path, "notes.labels", k): _str(path, f"notes.labels.{k}", v)
        for k, v in labels_raw.items()
    }
    return NoteRules(
        labels=labels,
        ignore=_code_list(path, "notes.ignore", raw.get("ignore")),
        actionable=_code_list(path, "notes.actionable", raw.get("actionable")),
    )


def parse_forms(
    path: Path, where: str, raw: Any, people: dict[str, Person]
) -> dict[str, tuple[str, ...]]:
    """Form key -> person keys in row order; each person on at most one form."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise _fail(path, where, "expected a mapping of form key -> list of person keys")
    forms: dict[str, tuple[str, ...]] = {}
    placed: dict[str, str] = {}
    for key, members in raw.items():
        fwhere = f"{where}.{key}"
        if not isinstance(key, str) or not FORM_KEY_RE.fullmatch(key):
            raise _fail(path, fwhere, "form key must be letters, digits, '_' or '-'")
        if not isinstance(members, list) or not members:
            raise _fail(path, fwhere, "expected a non-empty list of person keys")
        _place(path, fwhere, key, members, people, placed)
        forms[key] = tuple(members)
    return forms


def _place(
    path: Path,
    where: str,
    key: str,
    members: list[Any],
    people: dict[str, Person],
    placed: dict[str, str],
) -> None:
    """Record each member of form ``key``; a person may sit on one form only."""
    for i, person in enumerate(members):
        if person not in people:
            raise _fail(path, f"{where}[{i}]", "unknown person (not a key under people:)")
        if person in placed:
            raise _fail(path, f"{where}[{i}]", f"person already on form {placed[person]!r}")
        placed[person] = key


def _placeholders(path: Path, where: str, text: str, allowed: tuple[str, ...]) -> set[str]:
    """Placeholder names in a file-name template; no path separators, only ``allowed``."""
    if "/" in text or "\\" in text:
        raise _fail(path, where, "must not contain a path separator")
    try:
        parts = [
            (n, spec, conv) for _, n, spec, conv in string.Formatter().parse(text) if n is not None
        ]
    except ValueError as exc:
        raise _fail(path, where, f"bad placeholder: {exc}") from exc
    if any(n not in allowed or spec or conv for n, spec, conv in parts):
        shown = ", ".join(f"{{{a}}}" for a in allowed)
        raise _fail(path, where, f"unknown placeholder; allowed: {shown}")
    return {n for n, _, _ in parts}


def _template(path: Path, where: str, value: Any, *, needs_form: bool, suffix: str) -> str:
    text = _str(path, where, value)
    if not text.endswith(suffix):
        raise _fail(path, where, f"expected a file name ending in {suffix}")
    has_form = "form" in _placeholders(path, where, text, FILE_PLACEHOLDERS)
    if needs_form and not has_form:
        raise _fail(path, where, "must contain {form} so forms cannot share a file")
    if has_form and not needs_form:
        raise _fail(path, where, "is one file per round; {form} is not allowed")
    return text


def _parse_files(path: Path, raw: Any) -> ClaimFiles:
    raw = _mapping(path, "claim_form.files", raw or {}, _FILES_KEYS)
    vals = {k: raw.get(k, DEFAULT_FILES[k]) for k in _FILES_KEYS}
    files = ClaimFiles(
        claim=_template(
            path, "claim_form.files.claim", vals["claim"], needs_form=True, suffix=".pdf"
        ),
        packet=_template(
            path, "claim_form.files.packet", vals["packet"], needs_form=True, suffix=".pdf"
        ),
        summary=_template(
            path, "claim_form.files.summary", vals["summary"], needs_form=False, suffix=".xlsx"
        ),
    )
    if files.claim == files.packet:
        raise _fail(path, "claim_form.files", "claim and packet must differ")
    return files


def _parse_export(path: Path, raw: Any, base: Path) -> ClaimExport:
    raw = _mapping(path, "claim_form.export", raw or {}, _EXPORT_KEYS)
    where = "claim_form.export.prefix"
    prefix = _str(path, where, raw.get("prefix", DEFAULT_EXPORT_PREFIX), required=False)
    _placeholders(path, where, prefix, ("round", "year"))
    directory = raw.get("dir")
    return ClaimExport(
        dir=_resolve(base, _str(path, "claim_form.export.dir", directory)) if directory else None,
        prefix=prefix,
    )


def _name(path: Path, raw: dict[str, Any], key: str, default: str) -> str:
    return _str(path, f"claim_form.{key}", raw.get(key, default)).strip()


def _parse_claim_form(path: Path, raw: Any, people: dict[str, Person]) -> ClaimForm | None:
    if raw is None:
        return None
    raw = _mapping(path, "claim_form", raw, _CLAIM_FORM_KEYS)
    form, spec = raw.get("form"), raw.get("spec")
    if bool(form) == bool(spec):
        raise _fail(path, "claim_form", "set exactly one of form (spec id) or spec (path)")
    if form and not re.fullmatch(r"[a-z0-9_-]+", _str(path, "claim_form.form", form)):
        raise _fail(
            path, "claim_form.form", "spec id must be lowercase letters, digits, '_' or '-'"
        )
    values = _str_mapping(path, "claim_form.values", raw.get("values"))
    amount = _name(path, raw, "amount", "amount")
    total = _name(path, raw, "total", "total")
    signed = _name(path, raw, "signed", "signed")
    # The build computes these fields, so a configured value would never apply.
    for field_name in (total, signed):
        if field_name in values:
            raise _fail(
                path,
                f"claim_form.values.{field_name}",
                "set by the build (total/signed field); remove it",
            )
    for key, person in people.items():
        if amount in person.form_row:
            raise _fail(
                path,
                f"people.{key}.form_row.{amount}",
                "set by the build (claim_form.amount column); remove it",
            )
    return ClaimForm(
        form=form or None,
        spec=_resolve(path.parent, _str(path, "claim_form.spec", spec)) if spec else None,
        values=values,
        forms=parse_forms(path, "claim_form.forms", raw.get("forms"), people),
        table=_name(path, raw, "table", "claimants"),
        amount=amount,
        total=total,
        signed=signed,
        files=_parse_files(path, raw.get("files")),
        export=_parse_export(path, raw.get("export"), path.parent),
    )


def _positive(path: Path, where: str, value: Any, default: float) -> float:
    if value is None:
        return default
    n = _number(path, where, value)
    if n <= 0:
        raise _fail(path, where, "must be > 0")
    return n


def _str_list(path: Path, where: str, value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not value:
        raise _fail(path, where, "expected a non-empty list of strings")
    return tuple(_str(path, f"{where}[{i}]", v).strip() for i, v in enumerate(value))


def _claim_values(
    path: Path, where: str, owners: dict[str, str], key: str, values: tuple[str, ...]
) -> None:
    """Each value (case-insensitive) belongs to one provider, so the guess is unambiguous."""
    for v in values:
        owner = owners.setdefault(v.lower(), key)
        if owner != key:
            raise _fail(path, where, f"already listed under provider {owner!r}")


def _sweep_provider_key(path: Path, key: Any) -> str:
    where = f"sweep.providers.{key}"
    if not isinstance(key, str) or not PROVIDER_KEY_RE.fullmatch(key):
        raise _fail(path, where, "provider key must be 1-16 letters or digits")
    if key == UNKNOWN_PROVIDER:
        raise _fail(path, where, f"{UNKNOWN_PROVIDER!r} is reserved for unmatched files")
    return key


def _parse_sweep_provider(
    path: Path, key: str, raw: Any, owners: dict[str, dict[str, str]]
) -> SweepProvider:
    where = f"sweep.providers.{key}"
    raw = _mapping(path, where, raw, _SWEEP_PROVIDER_KEYS)
    if not raw:
        raise _fail(path, where, f"set at least one of {', '.join(sorted(_SWEEP_PROVIDER_KEYS))}")
    chats = _str_list(path, f"{where}.whatsapp_chats", raw.get("whatsapp_chats"))
    senders = _str_list(path, f"{where}.gmail_from", raw.get("gmail_from"))
    for i, sender in enumerate(senders):
        if not GMAIL_FROM_RE.fullmatch(sender):
            raise _fail(path, f"{where}.gmail_from[{i}]", "expected an address or domain")
    _claim_values(path, f"{where}.whatsapp_chats", owners["chats"], key, chats)
    _claim_values(path, f"{where}.gmail_from", owners["from"], key, senders)
    patterns = raw.get("file_patterns")
    return SweepProvider(
        key=key,
        whatsapp_chats=chats,
        gmail_from=senders,
        gmail_query=_str_list(path, f"{where}.gmail_query", raw.get("gmail_query")),
        file_patterns=_patterns(path, f"{where}.file_patterns", patterns) if patterns else (),
    )


def _parse_sweep(path: Path, raw: Any) -> SweepConfig | None:
    if raw is None:
        return None
    raw = _mapping(path, "sweep", raw, _SWEEP_KEYS)
    providers_raw = raw.get("providers")
    if not isinstance(providers_raw, dict) or not providers_raw:
        raise _fail(path, "sweep.providers", "expected a non-empty mapping of key -> sources")
    owners: dict[str, dict[str, str]] = {"chats": {}, "from": {}}
    providers: dict[str, SweepProvider] = {}
    for k, v in providers_raw.items():
        key = _sweep_provider_key(path, k)
        providers[key] = _parse_sweep_provider(path, key, v, owners)
    db = raw.get("whatsapp_db")
    return SweepConfig(
        providers=providers,
        whatsapp_db=_resolve(path.parent, _str(path, "sweep.whatsapp_db", db)) if db else None,
    )


# --------------------------------------------------------------------- entry


def resolve_config_path(override: str | None = None) -> Path:
    """Return the config path: explicit flag, then env, then the config home."""
    return config_file(CONFIG_NAME, override or os.environ.get(ENV_CONFIG) or None)


def parse_config(raw: Any, path: Path) -> ClaimsConfig:
    """Validate a decoded YAML document and build a :class:`ClaimsConfig`."""
    raw = _mapping(path, "top level", raw, _TOP_KEYS)
    for required in ("people", "plan", "groups", "data_root"):
        if required not in raw:
            raise _fail(path, "top level", f"missing required key {required!r}")
    base = path.parent
    data_root = _resolve(base, _str(path, "data_root", raw["data_root"]))
    out_raw = raw.get("output")
    out = _resolve(base, _str(path, "output", out_raw)) if out_raw else output_dir(DOMAIN)
    stmts_raw = raw.get("statements_dir")
    stmts = (
        _resolve(base, _str(path, "statements_dir", stmts_raw)) if stmts_raw else out / "statements"
    )
    days = _positive(path, "resubmit_after_days", raw.get("resubmit_after_days"), 30)
    if days != int(days):
        raise _fail(path, "resubmit_after_days", "must be a whole number of days")
    people = _parse_people(path, raw["people"])
    return ClaimsConfig(
        path=path,
        people=people,
        plan=_parse_plan(path, raw["plan"]),
        groups=_parse_groups(path, raw["groups"]),
        data_root=data_root,
        statements_dir=stmts,
        output=out,
        rounds=_parse_rounds(path, raw.get("rounds"), data_root),
        resubmit_after_days=int(days),
        near_cap_margin=_positive(path, "near_cap_margin", raw.get("near_cap_margin"), 150.0),
        notes=_parse_notes(path, raw.get("notes")),
        claim_form=_parse_claim_form(path, raw.get("claim_form"), people),
        sweep=_parse_sweep(path, raw.get("sweep")),
    )


def load_config(override: str | None = None) -> ClaimsConfig:
    """Read and validate the claims config; raise ConfigError with a clear message."""
    import yaml  # lazy: optional at import time

    path = resolve_config_path(override)
    if not path.is_file():
        raise ConfigError(
            f"claims config not found: {path}",
            hint=f"cp config/claims.example.yaml {path} and edit it (or pass --config / set {ENV_CONFIG})",
        )
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: invalid YAML: {exc}") from exc
    return parse_config(raw, path)
