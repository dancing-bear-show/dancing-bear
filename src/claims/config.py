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
from pathlib import Path
from typing import Any

from core.cli_errors import ConfigError
from core.paths import config_file, output_dir

from .config_checks import (
    as_date,
    as_folder_name,
    as_mapping,
    as_number,
    as_patterns,
    as_str,
    as_str_mapping,
    fail,
    positive_number,
    resolve_path,
)
from .config_form import parse_claim_form
from .config_sweep import parse_sweep
from .config_types import (
    CLAIM_NUMBER_GROUPS,
    OTHER_GROUP,
    ClaimsConfig,
    Group,
    NoteRules,
    Person,
    Plan,
    Round,
)

ENV_CONFIG = "DANCING_BEAR_CLAIMS_CONFIG"
CONFIG_NAME = "claims.yaml"
DOMAIN = "claims"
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

# --------------------------------------------------------------------- sections


def _parse_people(path: Path, raw: Any) -> dict[str, Person]:
    if not isinstance(raw, dict) or not raw:
        raise fail(path, "people", "expected a non-empty mapping of person key -> settings")
    people: dict[str, Person] = {}
    seen_names: set[str] = set()
    for key, val in raw.items():
        where = f"people.{key}"
        key = as_str(path, where, key)
        val = as_mapping(path, where, val, _PERSON_KEYS)
        name = as_str(path, f"{where}.statement_name", val.get("statement_name")).strip()
        if name in seen_names:
            raise fail(path, f"{where}.statement_name", f"duplicate statement_name {name!r}")
        seen_names.add(name)
        rel = as_str(path, f"{where}.relationship", val.get("relationship"))
        row = as_str_mapping(path, f"{where}.form_row", val.get("form_row"))
        folder = as_folder_name(path, f"{where}.receipts_dir", val.get("receipts_dir"))
        people[key] = Person(
            key=key, statement_name=name, relationship=rel, form_row=row, receipts_dir=folder
        )
    return people


def _parse_claim_pattern(path: Path, value: Any) -> re.Pattern[str] | None:
    if value is None:
        return None
    where = "plan.claim_number_pattern"
    pat = as_str(path, where, value)
    try:
        compiled = re.compile(pat)
    except re.error as exc:
        raise fail(path, where, f"invalid regex: {exc}") from exc
    missing = [g for g in CLAIM_NUMBER_GROUPS if g not in compiled.groupindex]
    if missing:
        raise fail(path, where, f"missing named group(s): {', '.join(missing)}")
    return compiled


def _parse_plan(path: Path, raw: Any) -> Plan:
    raw = as_mapping(path, "plan", raw, _PLAN_KEYS)
    contract = as_str(path, "plan.contract", raw.get("contract")).strip()
    pct = as_number(path, "plan.coverage_pct", raw.get("coverage_pct"))
    if not 0 < pct <= 100:
        raise fail(path, "plan.coverage_pct", f"must be in (0, 100], got {pct:g}")
    start = as_date(path, "plan.coverage_start", raw.get("coverage_start"), required=True)
    if start is None:  # unreachable: required=True raises instead
        raise fail(path, "plan.coverage_start", "required")
    insurer = as_str(path, "plan.insurer", raw.get("insurer", "insurer"))
    return Plan(
        contract=contract,
        coverage_pct=pct,
        coverage_start=start,
        claim_number_pattern=_parse_claim_pattern(path, raw.get("claim_number_pattern")),
        insurer=insurer,
    )


def _parse_group(path: Path, i: int, raw: Any) -> Group:
    where = f"groups[{i}]"
    raw = as_mapping(path, where, raw, _GROUP_KEYS)
    name = as_str(path, f"{where}.name", raw.get("name"))
    if name == OTHER_GROUP:
        raise fail(path, f"{where}.name", f"{OTHER_GROUP!r} is reserved for unmatched items")
    cap_raw = raw.get("cap")
    cap = None if cap_raw is None else as_number(path, f"{where}.cap", cap_raw)
    if cap is not None and cap < 0:
        raise fail(path, f"{where}.cap", "must be >= 0 or null")
    fallback = raw.get("amount_fallback", False)
    if not isinstance(fallback, bool):
        raise fail(path, f"{where}.amount_fallback", "expected true or false")
    base = raw.get("fallback_base", "larger")
    if base not in FALLBACK_BASES:
        raise fail(path, f"{where}.fallback_base", f"expected one of {', '.join(FALLBACK_BASES)}")
    return Group(
        name=name,
        cap=cap,
        statement_patterns=as_patterns(
            path, f"{where}.statement_patterns", raw.get("statement_patterns")
        ),
        receipt_patterns=as_patterns(
            path, f"{where}.receipt_patterns", raw.get("receipt_patterns")
        ),
        amount_fallback=fallback,
        fallback_base=base,
    )


def _parse_groups(path: Path, raw: Any) -> tuple[Group, ...]:
    if not isinstance(raw, list) or not raw:
        raise fail(path, "groups", "expected a non-empty list")
    groups = tuple(_parse_group(path, i, g) for i, g in enumerate(raw))
    names = [g.name for g in groups]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise fail(path, "groups", f"duplicate group name(s): {', '.join(dupes)}")
    return groups


def _round_number(path: Path, key: Any) -> int:
    if isinstance(key, bool):
        raise fail(path, f"rounds.{key}", "round keys must be integers")
    if isinstance(key, int):
        return key
    if isinstance(key, str) and key.isdigit():
        return int(key)
    raise fail(path, f"rounds.{key}", "round keys must be integers")


def _parse_rounds(path: Path, raw: Any, data_root: Path) -> dict[int, Round]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise fail(path, "rounds", "expected a mapping of round number -> settings")
    rounds: dict[int, Round] = {}
    for key, val in raw.items():
        n = _round_number(path, key)
        where = f"rounds.{n}"
        if n in rounds:
            raise fail(path, where, "duplicate round number")
        val = as_mapping(path, where, val, _ROUND_KEYS)
        mailed = as_date(path, f"{where}.mailed", val.get("mailed"), required=False)
        received = as_date(path, f"{where}.received", val.get("received"), required=False)
        if received and not mailed:
            raise fail(path, f"{where}.received", "set without a mailed date")
        xlsx = val.get("xlsx")
        rounds[n] = Round(
            number=n,
            dir=resolve_path(data_root, as_str(path, f"{where}.dir", val.get("dir"))),
            mailed=mailed,
            received=received,
            note=as_str(path, f"{where}.note", val.get("note"), required=False),
            xlsx=as_str(path, f"{where}.xlsx", xlsx) if xlsx is not None else None,
        )
    return dict(sorted(rounds.items()))


def _code_list(path: Path, where: str, value: Any) -> frozenset[str]:
    if value is None:
        return frozenset()
    if not isinstance(value, list):
        raise fail(path, where, "expected a list of note codes")
    return frozenset(as_str(path, f"{where}[{i}]", c).strip() for i, c in enumerate(value))


def _parse_notes(path: Path, raw: Any) -> NoteRules:
    if raw is None:
        return NoteRules()
    raw = as_mapping(path, "notes", raw, _NOTES_KEYS)
    labels_raw = raw.get("labels") or {}
    if not isinstance(labels_raw, dict):
        raise fail(path, "notes.labels", "expected a mapping of code -> short label")
    labels = {
        as_str(path, "notes.labels", k): as_str(path, f"notes.labels.{k}", v)
        for k, v in labels_raw.items()
    }
    return NoteRules(
        labels=labels,
        ignore=_code_list(path, "notes.ignore", raw.get("ignore")),
        actionable=_code_list(path, "notes.actionable", raw.get("actionable")),
    )


# --------------------------------------------------------------------- entry


def resolve_config_path(override: str | None = None) -> Path:
    """Return the config path: explicit flag, then env, then the config home."""
    return config_file(CONFIG_NAME, override or os.environ.get(ENV_CONFIG) or None)


def parse_config(raw: Any, path: Path) -> ClaimsConfig:
    """Validate a decoded YAML document and build a :class:`ClaimsConfig`."""
    raw = as_mapping(path, "top level", raw, _TOP_KEYS)
    for required in ("people", "plan", "groups", "data_root"):
        if required not in raw:
            raise fail(path, "top level", f"missing required key {required!r}")
    base = path.parent
    data_root = resolve_path(base, as_str(path, "data_root", raw["data_root"]))
    out_raw = raw.get("output")
    out = resolve_path(base, as_str(path, "output", out_raw)) if out_raw else output_dir(DOMAIN)
    stmts_raw = raw.get("statements_dir")
    stmts = (
        resolve_path(base, as_str(path, "statements_dir", stmts_raw))
        if stmts_raw
        else out / "statements"
    )
    days = positive_number(path, "resubmit_after_days", raw.get("resubmit_after_days"), 30)
    if days != int(days):
        raise fail(path, "resubmit_after_days", "must be a whole number of days")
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
        near_cap_margin=positive_number(path, "near_cap_margin", raw.get("near_cap_margin"), 150.0),
        notes=_parse_notes(path, raw.get("notes")),
        claim_form=parse_claim_form(path, raw.get("claim_form"), people),
        sweep=parse_sweep(path, raw.get("sweep")),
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
