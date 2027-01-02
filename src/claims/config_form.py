"""Parse the ``claim_form:`` section of the claims config."""

from __future__ import annotations

import re
import string
from pathlib import Path
from typing import Any

from .config_checks import (
    as_mapping,
    as_str,
    as_str_mapping,
    fail,
    resolve_path,
)
from .config_types import (
    DEFAULT_EXPORT_PREFIX,
    DEFAULT_FILES,
    ClaimExport,
    ClaimFiles,
    ClaimForm,
    Person,
)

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
_EXPORT_KEYS = {"dir", "prefix"}
# A form key names output files, so it is held to a file-name-safe shape.
FORM_KEY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
FILE_PLACEHOLDERS = ("form", "round", "year")


def parse_forms(
    path: Path, where: str, raw: Any, people: dict[str, Person]
) -> dict[str, tuple[str, ...]]:
    """Form key -> person keys in row order; each person on at most one form."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise fail(path, where, "expected a mapping of form key -> list of person keys")
    forms: dict[str, tuple[str, ...]] = {}
    placed: dict[str, str] = {}
    for key, members in raw.items():
        fwhere = f"{where}.{key}"
        if not isinstance(key, str) or not FORM_KEY_RE.fullmatch(key):
            raise fail(path, fwhere, "form key must be letters, digits, '_' or '-'")
        if not isinstance(members, list) or not members:
            raise fail(path, fwhere, "expected a non-empty list of person keys")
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
            raise fail(path, f"{where}[{i}]", "unknown person (not a key under people:)")
        if person in placed:
            raise fail(path, f"{where}[{i}]", f"person already on form {placed[person]!r}")
        placed[person] = key


def _placeholders(path: Path, where: str, text: str, allowed: tuple[str, ...]) -> set[str]:
    """Placeholder names in a file-name template; no path separators, only ``allowed``."""
    if "/" in text or "\\" in text:
        raise fail(path, where, "must not contain a path separator")
    try:
        parts = [
            (n, spec, conv) for _, n, spec, conv in string.Formatter().parse(text) if n is not None
        ]
    except ValueError as exc:
        raise fail(path, where, f"bad placeholder: {exc}") from exc
    if any(n not in allowed or spec or conv for n, spec, conv in parts):
        shown = ", ".join(f"{{{a}}}" for a in allowed)
        raise fail(path, where, f"unknown placeholder; allowed: {shown}")
    return {n for n, _, _ in parts}


def _template(path: Path, where: str, value: Any, *, needs_form: bool, suffix: str) -> str:
    text = as_str(path, where, value)
    if not text.endswith(suffix):
        raise fail(path, where, f"expected a file name ending in {suffix}")
    has_form = "form" in _placeholders(path, where, text, FILE_PLACEHOLDERS)
    if needs_form and not has_form:
        raise fail(path, where, "must contain {form} so forms cannot share a file")
    if has_form and not needs_form:
        raise fail(path, where, "is one file per round; {form} is not allowed")
    return text


def _parse_files(path: Path, raw: Any) -> ClaimFiles:
    raw = as_mapping(path, "claim_form.files", raw or {}, _FILES_KEYS)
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
        raise fail(path, "claim_form.files", "claim and packet must differ")
    return files


def _parse_export(path: Path, raw: Any, base: Path) -> ClaimExport:
    raw = as_mapping(path, "claim_form.export", raw or {}, _EXPORT_KEYS)
    where = "claim_form.export.prefix"
    prefix = as_str(path, where, raw.get("prefix", DEFAULT_EXPORT_PREFIX), required=False)
    _placeholders(path, where, prefix, ("round", "year"))
    directory = raw.get("dir")
    return ClaimExport(
        dir=resolve_path(base, as_str(path, "claim_form.export.dir", directory))
        if directory
        else None,
        prefix=prefix,
    )


def _name(path: Path, raw: dict[str, Any], key: str, default: str) -> str:
    return as_str(path, f"claim_form.{key}", raw.get(key, default)).strip()


def parse_claim_form(path: Path, raw: Any, people: dict[str, Person]) -> ClaimForm | None:
    if raw is None:
        return None
    raw = as_mapping(path, "claim_form", raw, _CLAIM_FORM_KEYS)
    form, spec = raw.get("form"), raw.get("spec")
    if bool(form) == bool(spec):
        raise fail(path, "claim_form", "set exactly one of form (spec id) or spec (path)")
    if form and not re.fullmatch(r"[a-z0-9_-]+", as_str(path, "claim_form.form", form)):
        raise fail(path, "claim_form.form", "spec id must be lowercase letters, digits, '_' or '-'")
    values = as_str_mapping(path, "claim_form.values", raw.get("values"))
    amount = _name(path, raw, "amount", "amount")
    total = _name(path, raw, "total", "total")
    signed = _name(path, raw, "signed", "signed")
    # The build computes these fields, so a configured value would never apply.
    for field_name in (total, signed):
        if field_name in values:
            raise fail(
                path,
                f"claim_form.values.{field_name}",
                "set by the build (total/signed field); remove it",
            )
    for key, person in people.items():
        if amount in person.form_row:
            raise fail(
                path,
                f"people.{key}.form_row.{amount}",
                "set by the build (claim_form.amount column); remove it",
            )
    return ClaimForm(
        form=form or None,
        spec=resolve_path(path.parent, as_str(path, "claim_form.spec", spec)) if spec else None,
        values=values,
        forms=parse_forms(path, "claim_form.forms", raw.get("forms"), people),
        table=_name(path, raw, "table", "claimants"),
        amount=amount,
        total=total,
        signed=signed,
        files=_parse_files(path, raw.get("files")),
        export=_parse_export(path, raw.get("export"), path.parent),
    )
