"""The per-round receipt file ``<round dir>/round.yaml``: the round's source of truth.

``build-round`` fills claim forms from it and ``reconcile`` reads it in place
of a legacy ``rows.csv`` / xlsx. It is read with YAML's BaseLoader, so every
scalar stays the text that was written: amounts become ``Decimal`` exactly,
and an invoice such as ``0123`` keeps its leading zero.

Error messages name the round file, the receipt index and the key that is
wrong; they never echo a name or an amount.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from core.cli_errors import ConfigError

from .config_form import parse_forms
from .config_types import ClaimsConfig, Round

ROUND_FILE = "round.yaml"
CENT = Decimal("0.01")
_TOP_KEYS = ("round", "signed", "forms", "receipts")
_RECEIPT_KEYS = ("date", "person", "category", "provider", "invoice", "amount", "file")
_RE_ISO = re.compile(r"\d{4}-\d{2}-\d{2}")
TOP = "top level"


@dataclass(frozen=True)
class RoundReceipt:
    """One receipt in round.yaml. ``file`` is absolute."""

    index: int
    date: date
    person: str
    category: str
    provider: str
    invoice: str
    amount: Decimal
    file: Path


@dataclass
class RoundFile:
    path: Path
    number: int
    signed: date
    forms: dict[str, tuple[str, ...]]  # per-round override; empty -> claim_form.forms
    receipts: list[RoundReceipt]
    warnings: list[str] = field(default_factory=list)


def round_file_path(rnd: Round) -> Path:
    return rnd.dir / ROUND_FILE


def _fail(path: Path, where: str, msg: str) -> ConfigError:
    return ConfigError(f"{path}: {where}: {msg}")


def _text(path: Path, where: str, value: Any, *, required: bool = True) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise _fail(path, where, "expected a non-empty value")
    return value.strip()


def parse_iso_date(path: Path, where: str, value: Any) -> date:
    text = value.strip() if isinstance(value, str) else ""
    if _RE_ISO.fullmatch(text):
        try:
            return date.fromisoformat(text)
        except ValueError as exc:  # well-formed but not a real day, e.g. 2026-02-30
            raise _fail(path, where, "expected a YYYY-MM-DD date") from exc
    raise _fail(path, where, "expected a YYYY-MM-DD date")


def parse_amount(path: Path, where: str, value: Any) -> Decimal:
    """A positive amount with at most two decimals, as an exact Decimal."""
    try:
        amount = Decimal(value.strip()) if isinstance(value, str) else None
    except InvalidOperation:
        amount = None
    if amount is None or not amount.is_finite():
        raise _fail(path, where, "expected a number such as 85.00")
    if amount <= 0:
        raise _fail(path, where, "must be greater than 0")
    if amount != amount.quantize(CENT):
        raise _fail(path, where, "at most 2 decimals")
    return amount.quantize(CENT)


def _person(path: Path, where: str, value: Any, cfg: ClaimsConfig) -> str:
    from .receipts import person_key  # lazy: receipts imports this module

    text = _text(path, where, value)
    try:
        return person_key(text, cfg, where)
    except ConfigError:
        raise _fail(
            path, where, "unknown person (not a key under people: in claims.yaml)"
        ) from None


def _inside(child: Path, parent: Path) -> bool:
    return child == parent or parent in child.parents


def _receipt_file(
    path: Path, where: str, value: Any, rnd: Round, warnings: list[str], check_files: bool = True
) -> Path:
    raw = Path(os.path.expanduser(_text(path, where, value)))
    root = rnd.dir.resolve()
    if raw.is_absolute():
        target = raw.resolve()
    else:
        if ".." in raw.parts:
            raise _fail(path, where, "relative path must not leave the round folder ('..')")
        target = (rnd.dir / raw).resolve()
        if not _inside(target, root):
            raise _fail(path, where, "relative path resolves outside the round folder")
    if not check_files:
        return target
    if not target.is_file():
        raise _fail(path, where, "file not found")
    if raw.is_absolute() and not _inside(target, root):
        warnings.append(f"{path}: {where}: not archived in the round folder")
    return target


def _receipt(
    path: Path,
    i: int,
    raw: Any,
    rnd: Round,
    cfg: ClaimsConfig,
    warnings: list[str],
    check_files: bool = True,
) -> RoundReceipt:
    where = f"receipts[{i}]"
    if not isinstance(raw, dict):
        raise _fail(path, where, "expected a mapping")
    unknown = sorted(str(k) for k in raw if k not in _RECEIPT_KEYS)
    if unknown:
        raise _fail(path, where, f"unknown key(s): {', '.join(unknown)}")
    return RoundReceipt(
        index=i,
        date=parse_iso_date(path, f"{where}.date", raw.get("date")),
        person=_person(path, f"{where}.person", raw.get("person"), cfg),
        category=_text(path, f"{where}.category", raw.get("category")),
        provider=_text(path, f"{where}.provider", raw.get("provider")),
        invoice=_text(path, f"{where}.invoice", raw.get("invoice"), required=False),
        amount=parse_amount(path, f"{where}.amount", raw.get("amount")),
        file=_receipt_file(path, f"{where}.file", raw.get("file"), rnd, warnings, check_files),
    )


def _check_invoices(path: Path, receipts: list[RoundReceipt]) -> None:
    seen: dict[tuple[str, str, str], int] = {}
    for r in receipts:
        if not r.invoice:
            continue
        key = (r.provider, r.invoice, r.person)
        if key in seen:
            raise _fail(
                path,
                f"receipts[{r.index}].invoice",
                f"duplicate of receipts[{seen[key]}] (same provider, invoice and person)",
            )
        seen[key] = r.index


def _round_number(path: Path, value: Any, rnd: Round) -> int:
    text = value.strip() if isinstance(value, str) else ""
    if not text.isdigit():
        raise _fail(path, "round", "expected a round number")
    if int(text) != rnd.number:
        raise _fail(path, "round", f"does not match rounds.{rnd.number} in claims.yaml")
    return rnd.number


def parse_round_file(
    raw: Any, path: Path, rnd: Round, cfg: ClaimsConfig, check_files: bool = True
) -> RoundFile:
    """Validate a round.yaml document read with BaseLoader (all scalars are str).

    check_files=False skips the receipt-file existence check and its warning (reconcile).
    """
    if not isinstance(raw, dict):
        raise _fail(path, TOP, "expected a mapping")
    unknown = sorted(str(k) for k in raw if k not in _TOP_KEYS)
    if unknown:
        raise _fail(path, TOP, f"unknown key(s): {', '.join(unknown)}")
    for key in ("round", "signed"):
        if key not in raw:
            raise _fail(path, TOP, f"missing required key {key!r}")
    receipts_raw = raw.get("receipts") or []
    if not isinstance(receipts_raw, list):
        raise _fail(path, "receipts", "expected a list")
    warnings: list[str] = []
    receipts = [
        _receipt(path, i, r, rnd, cfg, warnings, check_files) for i, r in enumerate(receipts_raw)
    ]
    _check_invoices(path, receipts)
    return RoundFile(
        path=path,
        number=_round_number(path, raw["round"], rnd),
        signed=parse_iso_date(path, "signed", raw["signed"]),
        forms=parse_forms(path, "forms", raw.get("forms") or None, cfg.people),
        receipts=receipts,
        warnings=warnings,
    )


def read_round_text(text: str, path: Path) -> Any:
    """Decode round.yaml with BaseLoader: plain data, every scalar a string."""
    import yaml  # lazy: optional at import time

    loader = yaml.BaseLoader(text)
    try:
        return loader.get_single_data()
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: invalid YAML: {exc}") from exc
    finally:
        loader.dispose()


def load_round_file(rnd: Round, cfg: ClaimsConfig, check_files: bool = True) -> RoundFile:
    path = round_file_path(rnd)
    if not path.is_file():
        raise ConfigError(
            f"round {rnd.number}: {ROUND_FILE} not found in {rnd.dir}",
            hint=f"./bin/claims round from-legacy {rnd.number} writes it from rows.csv or the xlsx",
        )
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{path}: unreadable: {type(exc).__name__}") from exc
    return parse_round_file(read_round_text(text, path), path, rnd, cfg, check_files)


# ------------------------------------------------------------------ grouping


def effective_forms(rf: RoundFile, cfg: ClaimsConfig) -> dict[str, tuple[str, ...]]:
    """The round's own forms: override, else claim_form.forms, else none."""
    if rf.forms:
        return rf.forms
    return dict(cfg.claim_form.forms) if cfg.claim_form else {}


def check_grouping(rf: RoundFile, forms: dict[str, tuple[str, ...]]) -> None:
    """Every person with a receipt is on exactly one form (config forbids two)."""
    if not forms:
        raise _fail(
            rf.path, "forms", "no claim-form grouping (set forms: here or claim_form.forms)"
        )
    placed = {p for members in forms.values() for p in members}
    for r in rf.receipts:
        if r.person not in placed:
            raise _fail(rf.path, f"receipts[{r.index}].person", "not on any claim form")


# ------------------------------------------------------------------ writing


def _dumper() -> Any:
    import yaml

    class RoundDumper(yaml.SafeDumper):
        """Amounts as plain 85.00 scalars."""

    RoundDumper.add_representer(
        Decimal, lambda d, v: d.represent_scalar("tag:yaml.org,2002:float", f"{v:.2f}")
    )
    return RoundDumper


def dump_round(number: int, signed: date, receipts: list[dict[str, Any]]) -> str:
    """round.yaml text; receipt dicts carry date (date), amount (Decimal) and str fields."""
    import yaml

    doc = {"round": number, "signed": signed, "receipts": receipts}
    body = yaml.dump(doc, Dumper=_dumper(), sort_keys=False, allow_unicode=True)
    header = (
        f"# Round {number} receipts: the source of truth for build-round and reconcile.\n"
        "# file: is relative to this folder, or absolute.\n"
    )
    return header + body
