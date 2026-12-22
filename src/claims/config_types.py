"""Claims config value objects (frozen dataclasses) and their shared constants."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

OTHER_GROUP = "Other"
CLAIM_NUMBER_GROUPS = ("received", "batch", "seq")
UNKNOWN_PROVIDER = "UNK"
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
