"""Findings and reports for the forms CLI.

A Finding's message is rendered only from the template registered for its code
in ``MESSAGES``. Parameters are template- or spec-derived (names, enum words,
slot counts, page numbers, exception type names), never fill values.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Literal

Level = Literal["error", "warn", "info"]
Param = int | float | str

MESSAGES: dict[str, str] = {
    # any command
    "E_SPEC": "spec invalid: {reason}",
    "E_FILL": "fill invalid: {reason}",
    "E_SPEC_NOT_FOUND": "no spec found for form {form}",
    "E_FORM_MISMATCH": "fill form id differs from the spec form id",
    "E_INTERNAL": "internal error: {type}",
    # preflight
    "E_TEMPLATE": "template missing or unreadable",
    "E_NO_WIDGETS": "template has 0 AcroForm widgets; use an inject: section; see forms spec docs",
    "E_INJECT_TARGET": "inject target invalid: {reason}",
    "E_UNRESOLVED": "pdf name {pdf} does not resolve to exactly one widget ({reason})",
    "E_KIND_MISMATCH": "kind {kind} does not fit widget type {widget_type}",
    "E_OVERFLOW": "worst-case value does not fit the widget ({width} pt wide at font {font}); largest max_len that fits: {fit}",
    "W_UNMAPPED": "template field {pdf} is neither mapped nor ignored",
    "W_NO_LABEL": "no label set; cannot verify the widget by proximity",
    "E_LABEL_NOT_FOUND": "no printed word near a candidate widget equals label {label}",
    "E_LABEL_AMBIGUOUS": "label {label} binds more than one widget or collides with another option",
    "W_NO_MAX_LEN": "text field has no max_len; overflow not checked",
    "E_TEMPLATE_HASH": "template differs from spec ({change})",
    "I_LABEL_MAP": "label {label} -> {pdf} page {page}",
    "W_XFA": "template AcroForm carries /XFA; build drops it and sets NeedAppearances",
    # validate PRE
    "W_UNKNOWN_KEY": "key not in spec (closest: {suggestion})",
    "W_UNQUOTED_VALUE": "unquoted scalar would be typed by YAML 1.1; quote this value",
    "E_MISSING_REQUIRED": "required field has no value",
    "E_BAD_VALUE": "value invalid for kind {kind}: {reason}",
    "E_TOO_MANY_ROWS": "table has more rows than its {slots} slots",
    "E_RULE": "rule {rule} violated",
    "E_ATTACHMENT_MISSING": "attachment is missing, unreadable or not a PDF",
    # validate POST
    "E_XREF_DRIFT": "template widget xref {xref} does not name this field in the output",
    "E_READBACK": "field does not read back as written",
    "E_CHECKBOX_STATE": "checkbox or radio state is wrong",
    "E_STALE_VALUE": "unused or unmapped field holds a value",
    "E_TRUNCATED": "value does not fit its box ({width} pt wide at font {font})",
    "E_PAGE_COUNT": "page count {actual} differs from expected {expected}",
    "E_ATTACHMENT_ORDER": "pages after the form do not match the attachments in fill order",
    "E_SIDECAR": "sidecar problem: {reason}",
    "I_POST_FLATTENED": "flattened output; widget checks skipped",
    # build
    "W_XFA_DROPPED": "removed /XFA from the AcroForm and set NeedAppearances",
    "W_RENDER": "output written, but rendering spot-check PNGs failed: {type}",
    "E_WRITE": "could not promote the {stage}; previous pair kept or restored, else only in <out>.bak",
}

# Warnings that --strict does not promote: build corrects the condition itself
# (W_XFA, W_XFA_DROPPED), or the pair is already promoted when it is raised
# (W_RENDER), so failing would be "replaced, then exit 1".
STRICT_EXEMPT: frozenset[str] = frozenset({"W_XFA", "W_XFA_DROPPED", "W_RENDER"})

# Warnings a spec may list under ``accept_warnings``: both describe the spec,
# not a fill, so a reviewed spec can opt out of promoting them under --strict.
ACCEPTABLE_WARNINGS: frozenset[str] = frozenset({"W_NO_LABEL", "W_NO_MAX_LEN"})

_LEVEL_LABEL = {"error": "ERROR", "warn": "WARN", "info": "INFO"}


class _Lenient(dict):
    """format_map table: a parameter the caller did not supply renders as '-'."""

    def __missing__(self, key: str) -> str:
        return "-"


def _tidy(value: Param) -> Param:
    return round(value, 2) if isinstance(value, float) else value


def render_message(code: str, params: Mapping[str, Param]) -> str:
    """Render the registered template for ``code``; KeyError for an unregistered code."""
    return MESSAGES[code].format_map(_Lenient({k: _tidy(v) for k, v in params.items()}))


@dataclass(frozen=True)
class Finding:
    """One check result. Never carries a fill value."""

    level: Level
    code: str
    field: str
    message: str
    params: tuple[tuple[str, Param], ...] = ()


@dataclass
class Report:
    """Ordered findings for one command run."""

    command: str
    findings: list[Finding] = field(default_factory=list)
    checked: int = 0
    accepted: frozenset[str] = frozenset()  # spec accept_warnings: not promoted by --strict

    def add(self, level: Level, code: str, field: str, **params: Param) -> None:
        """Append a Finding rendered from MESSAGES[code]; KeyError for an unregistered code."""
        tidy = {k: _tidy(v) for k, v in params.items()}
        message = render_message(code, tidy)
        self.findings.append(Finding(level, code, field, message, tuple(tidy.items())))

    def extend(self, other: Report | Iterable[Finding]) -> None:
        """Append findings (and the checked count when ``other`` is a Report)."""
        if isinstance(other, Report):
            self.findings.extend(other.findings)
            self.checked += other.checked
        else:
            self.findings.extend(other)

    def errors(self, strict: bool = False) -> list[Finding]:
        """Errors, plus non-exempt warnings when strict."""
        return [f for f in self.findings if _is_error(f, strict, self.accepted)]

    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "warn"]

    def infos(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "info"]

    def exit_code(self, strict: bool = False) -> int:
        """3 if any E_INTERNAL; else 1 if any error; else 0. Info never counts."""
        if any(f.code == "E_INTERNAL" for f in self.findings):
            return 3
        return 1 if self.errors(strict) else 0

    def _counts(self, strict: bool) -> tuple[int, int]:
        """(errors, warnings) after strict promotion."""
        n_err = len(self.errors(strict))
        n_warn = sum(
            1
            for f in self.findings
            if f.level == "warn" and not _is_error(f, strict, self.accepted)
        )
        return n_err, n_warn

    def render_text(self, strict: bool = False) -> str:
        """Lines 'LEVEL CODE field: message' and a summary line."""
        lines = []
        for f in self.findings:
            label = "ERROR" if _is_error(f, strict, self.accepted) else _LEVEL_LABEL[f.level]
            where = f" {f.field}" if f.field else ""
            lines.append(f"{label} {f.code}{where}: {f.message}")
        n_err, n_warn = self._counts(strict)
        lines.append(f"forms {self.command}: {n_err} error, {n_warn} warn")
        return "\n".join(lines)

    def to_dict(self, strict: bool = False) -> dict[str, object]:
        n_err, n_warn = self._counts(strict)
        return {
            "command": self.command,
            "ok": self.exit_code(strict) == 0,
            "errors": n_err,
            "warnings": n_warn,
            "infos": len(self.infos()),
            "checked": self.checked,
            "findings": [self._finding_dict(f, strict) for f in self.findings],
        }

    def _finding_dict(self, f: Finding, strict: bool) -> dict[str, object]:
        out: dict[str, object] = {
            "level": "error" if _is_error(f, strict, self.accepted) else f.level,
            "code": f.code,
            "field": f.field,
            "message": f.message,
        }
        if f.level == "warn" and f.code in self.accepted:
            out["accepted"] = True
        return out


def _is_error(f: Finding, strict: bool, accepted: frozenset[str] = frozenset()) -> bool:
    if f.level == "error":
        return True
    return strict and f.level == "warn" and f.code not in STRICT_EXEMPT and f.code not in accepted
