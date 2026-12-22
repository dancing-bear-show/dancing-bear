"""Synthetic claims fixtures: statement text shaped like ``pdftotext -layout``.

Every name, number and provider here is invented. Nothing is derived from a
real statement or receipt.
"""

from __future__ import annotations

import csv
import tempfile
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from claims.config import load_config
from claims.config_types import ClaimsConfig
from claims.receipts import Receipt
from claims.statements import StatementLine

CONTRACT = "999999"
PEOPLE = {
    "Pat": {"statement_name": "PAT EXAMPLE", "relationship": "Self"},
    "Sam": {"statement_name": "SAM", "relationship": "Spouse"},
}
GROUPS: list[dict[str, Any]] = [
    {
        "name": "Speech",
        "cap": 1500,
        "statement_patterns": ["Speech"],
        "receipt_patterns": ["Speech"],
    },
    {
        "name": "Physio + OT",
        "cap": 1000,
        "statement_patterns": ["Physio", "Occupational"],
        "receipt_patterns": ["Physio", "Occupational"],
    },
    {
        "name": "Chiro",
        "cap": 1000,
        "statement_patterns": ["Chiropract"],
        "receipt_patterns": ["Chiro"],
    },
    {
        "name": "Acupuncture",
        "cap": 500,
        "statement_patterns": ["Acupunct"],
        "receipt_patterns": ["Acupunct"],
    },
    {
        "name": "Vision",
        "cap": None,
        "statement_patterns": ["glasses", "Vision"],
        "receipt_patterns": ["Vision", "glasses"],
        "amount_fallback": True,
    },
    {
        "name": "Drugs",
        "cap": None,
        "statement_patterns": ["Drug", "DIN"],
        "receipt_patterns": ["Drug", "Pharm"],
        "amount_fallback": True,
        "fallback_base": "receipt",
    },
]
ROUNDS = {
    1: {"dir": "round-1", "mailed": "2026-10-01", "received": "2026-10-03", "note": "first"},
    2: {"dir": "round-2", "mailed": "2026-11-20"},
    3: {"dir": "round-3"},
}
CSV_HEADER = ["date", "person", "category", "provider", "invoice", "amount", "source", "suffix"]


def base_config(**overrides: Any) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "people": PEOPLE,
        "plan": {"contract": CONTRACT, "coverage_pct": 90, "coverage_start": "2026-01-01"},
        "groups": GROUPS,
        "data_root": "data",
        "statements_dir": "statements",
        "output": "out",
        "rounds": ROUNDS,
        "notes": {"labels": {"X01": "reasonable limit"}, "ignore": ["X90"], "actionable": ["X03"]},
    }
    cfg.update(overrides)
    return cfg


def write_config(root: Path, raw: dict[str, Any] | str) -> Path:
    path = root / "claims.yaml"
    text = raw if isinstance(raw, str) else yaml.safe_dump(raw, sort_keys=False)
    path.write_text(text, encoding="utf-8")
    return path


def load(root: Path, **overrides: Any) -> ClaimsConfig:
    return load_config(str(write_config(root, base_config(**overrides))))


# ------------------------------------------------------------------ statements


@dataclass
class Item:
    desc: str
    claimed: float
    paid: float
    eligible: float | None = None
    pct: int = 90
    cob: float | None = None  # "Paid by another plan" column
    above: str = ""  # continuation row printed above (drug name over a DIN row)
    notes: str = ""  # "See note X below" row printed under the line


@dataclass
class Service:
    date: str  # "October 3, 2026"
    items: list[Item]


@dataclass
class Claim:
    name: str  # as printed: "PAT EXAMPLE"
    number: str
    services: list[Service]
    notes: str = ""


@dataclass
class Statement:
    claims: list[Claim]
    stmt_date: str = "November 20, 2026"
    contract: str = CONTRACT
    payee: str = "your bank account"
    estimate: bool = False
    note_defs: dict[str, str] = field(default_factory=dict)
    total_override: dict[str, float] = field(default_factory=dict)
    paid_total_override: dict[str, float] = field(default_factory=dict)
    omit_totals: set[str] = field(default_factory=set)  # names whose Total row is left out

    def text(self) -> str:
        out = [
            "",
            f"                                                     {self.stmt_date}",
            "  Claim Statement" if not self.estimate else "  Dental expense estimate",
            "",
            "  Contract number",
            f"  Example Employer Plan {self.contract}",
            "",
            f"  Amount paid to {self.payee}     $1.00",
            "",
            "  Details of your claims",
        ]
        totals: dict[str, tuple[float, float]] = {}
        for c in self.claims:
            out.extend(_claim_rows(c))
            items = [it for s in c.services for it in s.items]
            claimed, paid = totals.get(c.name, (0.0, 0.0))
            totals[c.name] = (
                claimed + sum(it.claimed for it in items),
                paid + sum(it.paid for it in items),
            )
        for name, (claimed, paid) in totals.items():
            if name in self.omit_totals:
                continue
            shown = self.total_override.get(name, claimed)
            shown_paid = self.paid_total_override.get(name, paid)
            out.append(f"  Total for {name}     ${shown:,.2f}    ${shown_paid:,.2f}")
        out.append("")
        out.extend(f"Note {code} {meaning}" for code, meaning in self.note_defs.items())
        return "\n".join(out) + "\n"


def _claim_rows(c: Claim) -> list[str]:
    suffix = f"      See note {c.notes} below" if c.notes else ""
    rows = [f"  Claim for {c.name}", f"   Claim Number {c.number}{suffix}"]
    for s in c.services:
        rows.append(f"   {s.date}")
        for it in s.items:
            rows.extend([f"    {it.above}"] if it.above else [])
            rows.append(_line(it))
            rows.extend([f"      See notes {it.notes} below"] if it.notes else [])
    return rows


def _line(it: Item) -> str:
    eligible = it.claimed if it.eligible is None else it.eligible
    cob = f"{it.cob:>10,.2f}  " if it.cob is not None else ""
    return f"    {it.desc:<34}  {it.claimed:>9,.2f}  {eligible:>9,.2f}  {0:>6.2f}  {it.pct}%  {cob}{it.paid:>9,.2f}"


def simple_statement(
    *items: tuple[str, str, str, float, float], number: str = "261120-AAA00-01", **kw: Any
) -> Statement:
    """Statement from (name, date, desc, claimed, paid) tuples, one claim per name."""
    by_name: dict[str, Claim] = {}
    for name, when, desc, claimed, paid in items:
        claim = by_name.setdefault(name, Claim(name, number, []))
        svc = next((s for s in claim.services if s.date == when), None)
        if svc is None:
            svc = Service(when, [])
            claim.services.append(svc)
        svc.items.append(Item(desc, claimed, paid))
    return Statement(list(by_name.values()), **kw)


# ------------------------------------------------------------------ env


class ClaimsEnv:
    """A temp tree holding claims.yaml, statements/ and data/<round>/rows.csv."""

    def __init__(self, **config_overrides: Any):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.config_overrides = config_overrides
        self.config_path = write_config(self.root, base_config(**config_overrides))

    def cleanup(self) -> None:
        self._tmp.cleanup()

    @property
    def statements(self) -> Path:
        return self.root / "statements"

    @property
    def out(self) -> Path:
        return self.root / "out"

    def add_statement(self, name: str, stmt: Statement | str) -> Path:
        self.statements.mkdir(parents=True, exist_ok=True)
        path = self.statements / name
        path.write_text(stmt if isinstance(stmt, str) else stmt.text(), encoding="utf-8")
        return path

    def add_rows(self, rnd: int, rows: list[list[Any]]) -> Path:
        d = self.root / "data" / f"round-{rnd}"
        d.mkdir(parents=True, exist_ok=True)
        path = d / "rows.csv"
        with path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(CSV_HEADER)
            for r in rows:
                w.writerow(list(r) + [""] * (len(CSV_HEADER) - len(r)))
        return path

    def config(self) -> ClaimsConfig:
        return load_config(str(self.config_path))


# ------------------------------------------------------------------ direct objects


# Test-friendly aliases: `when` for date, `rnd` for round.
_ALIASES = {"when": "date", "rnd": "round"}


def _fields(kw: dict[str, Any]) -> dict[str, Any]:
    return {_ALIASES.get(k, k): v for k, v in kw.items()}


def receipt(**kw: Any) -> Receipt:
    """A receipt (Pat, 2026-10-03, $80 Chiro, round 1) with overrides."""
    f: dict[str, Any] = {
        "round": 1,
        "date": "2026-10-03",
        "person": "Pat",
        "provider": "Example Clinic",
        "invoice": "",
        "amount": 80.0,
        "group": "Chiro",
    }
    f.update(_fields(kw))
    f.setdefault("category", f["group"])
    return Receipt(**f)


def line(lid: int, **kw: Any) -> StatementLine:
    """A statement line (Pat, 2026-10-03, $80 claimed / $72 paid, Chiro) with overrides."""
    f: dict[str, Any] = {
        "stmt_date": "2026-11-20",
        "claim": "C-1",
        "person": "Pat",
        "date": "2026-10-03",
        "claimed": 80.0,
        "pct": 90,
        "paid": 72.0,
        "notes": (),
        "direct": "",
        "group": "Chiro",
    }
    f.update(_fields(kw))
    f.setdefault("desc", f["group"])
    f.setdefault("eligible", f["claimed"])
    return StatementLine(id=lid, **f)


TODAY = date(2026, 12, 16)
