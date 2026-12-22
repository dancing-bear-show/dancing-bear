"""``claims build-round N``: fill the claim forms for one round from its round.yaml.

Per form in the round's grouping (people with at least one receipt, in group
order): a claim PDF (form pages only), a COMPLETE packet PDF (form pages, then
each distinct receipt file once: people in group order, each person's receipts
by date and invoice), their fill YAMLs and forms sidecars, and one summary
workbook for the round. Everything is built and verified (``forms.build`` with
``strict=True``) in a private staging folder; only a fully successful build is
swapped into the round dir (see ``claims.swap``). Findings are reported by
code and field only; no value is ever printed.
"""

from __future__ import annotations

import shutil
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

from core.cli_errors import CLIError, ConfigError, ExitCode
from core.fileutil import atomic_write_bytes, atomic_write_text
from forms.sidecar import SIDECAR_SUFFIX

from .config_types import ClaimForm, ClaimsConfig, Round
from .round import (
    ROUND_FILE,
    RoundFile,
    RoundReceipt,
    check_grouping,
    effective_forms,
    load_round_file,
)
from .summary import SummaryRow, write_summary
from .swap import MANIFEST, check_targets, make_staging, read_manifest, swap_in

if TYPE_CHECKING:  # pragma: no cover - typing only
    from forms.report import Finding
    from forms.spec import FormSpec

FILL_SUFFIX = ".fill.yaml"
MAX_ISSUES_SHOWN = 20


def money(value: Decimal) -> str:
    return f"{value:.2f}"


@dataclass
class PersonLine:
    person: str
    total: Decimal
    receipts: int


@dataclass
class FormBuild:
    key: str
    people: list[PersonLine]
    receipts: list[RoundReceipt]
    attachments: list[Path]
    claim: str
    packet: str
    form_pages: int = 0
    packet_pages: int = 0

    @property
    def total(self) -> Decimal:
        return sum((p.total for p in self.people), Decimal("0"))

    @staticmethod
    def fill_name(pdf: str) -> str:
        return pdf.removesuffix(".pdf") + FILL_SUFFIX

    def outputs(self) -> list[str]:
        out = []
        for pdf in (self.claim, self.packet):
            out += [pdf, pdf + SIDECAR_SUFFIX, self.fill_name(pdf)]
        return out


@dataclass
class RoundBuild:
    round: int
    signed: date
    round_dir: Path
    forms: list[FormBuild]
    skipped: list[str]
    summary: str
    dry_run: bool
    archive: str | None = None
    exported: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def total(self) -> Decimal:
        return sum((f.total for f in self.forms), Decimal("0"))

    @property
    def receipt_count(self) -> int:
        return sum(len(f.receipts) for f in self.forms)

    def outputs(self) -> list[str]:
        return [n for f in self.forms for n in f.outputs()] + [self.summary]

    def to_dict(self) -> dict[str, Any]:
        return {
            "round": self.round,
            "signed": self.signed.isoformat(),
            "dry_run": self.dry_run,
            "round_dir": str(self.round_dir),
            "forms": [
                {
                    "form": f.key,
                    "people": [
                        {"person": p.person, "receipts": p.receipts, "total": money(p.total)}
                        for p in f.people
                    ],
                    "receipts": len(f.receipts),
                    "total": money(f.total),
                    "claim": f.claim,
                    "packet": f.packet,
                    "form_pages": f.form_pages,
                    "packet_pages": f.packet_pages,
                }
                for f in self.forms
            ],
            "skipped": self.skipped,
            "summary": self.summary,
            "receipts": self.receipt_count,
            "total": money(self.total),
            "archive": self.archive,
            "exported": self.exported,
            "warnings": self.warnings,
        }


@dataclass(frozen=True)
class BuildIssue:
    form: str
    output: str
    code: str
    field: str

    def line(self) -> str:
        where = f"{self.form} {self.output}".strip()
        return f"{where}: {self.code} {self.field}".rstrip()


@dataclass
class _Context:
    cfg: ClaimsConfig
    rnd: Round
    rf: RoundFile
    cf: ClaimForm
    grouping: dict[str, tuple[str, ...]]
    spec: FormSpec


# ------------------------------------------------------------------ context


def _spec_error(exc: Exception) -> ConfigError:
    code = getattr(exc, "code", "E_SPEC")
    where = getattr(exc, "path", "")
    return ConfigError(f"claim_form spec: {code} {where}".rstrip())


def _load_spec(cf: ClaimForm, rnd: Round) -> FormSpec:
    from forms.spec import SpecError, find_spec, load_spec

    try:
        if cf.spec is not None:
            path = str(cf.spec)
        else:
            path = find_spec(cf.form or "", explicit=None, fill_dir=str(rnd.dir), fill_path="")
        return load_spec(path)
    except SpecError as exc:
        raise _spec_error(exc) from None


def _check_spec(spec: FormSpec, cf: ClaimForm) -> None:
    table = spec.tables.get(cf.table)
    if table is None:
        raise ConfigError(f"claim_form.table: the spec has no table {cf.table!r}")
    if cf.amount not in table.row:
        raise ConfigError(f"claim_form.amount: table {cf.table!r} has no column {cf.amount!r}")
    for key in ("total", "signed"):
        name = getattr(cf, key)
        if name not in spec.fields:
            raise ConfigError(f"claim_form.{key}: the spec has no field {name!r}")


def _context(cfg: ClaimsConfig, number: int) -> _Context:
    rnd = cfg.rounds.get(number)
    if rnd is None:
        raise ConfigError(f"round {number} is not configured", hint="add it under rounds:")
    cf = cfg.claim_form
    if cf is None:
        raise ConfigError(
            "claim_form: not configured in claims.yaml", hint="see config/claims.example.yaml"
        )
    if cf.export.dir is not None and cf.export.dir.resolve() == rnd.dir.resolve():
        raise ConfigError("claim_form.export.dir: must not be the round folder")
    rf = load_round_file(rnd, cfg)
    if not rf.receipts:
        raise ConfigError(f"{rf.path}: receipts: the round has no receipts")
    grouping = effective_forms(rf, cfg)
    check_grouping(rf, grouping)
    spec = _load_spec(cf, rnd)
    _check_spec(spec, cf)
    return _Context(cfg, rnd, rf, cf, grouping, spec)


# ------------------------------------------------------------------ plan


def _order(receipts: list[RoundReceipt]) -> list[RoundReceipt]:
    return sorted(receipts, key=lambda r: (r.date, r.person, r.invoice))


def _distinct_files(receipts: list[RoundReceipt]) -> list[Path]:
    return list(dict.fromkeys(r.file for r in receipts))


def _form(ctx: _Context, key: str, members: tuple[str, ...], by_person: dict) -> FormBuild | None:
    people = [p for p in members if by_person.get(p)]
    if not people:
        return None
    receipts = [r for p in people for r in _order(by_person[p])]
    names = {"form": key, "round": ctx.rf.number, "year": ctx.rf.signed.year}
    return FormBuild(
        key=key,
        people=[
            PersonLine(p, sum((r.amount for r in by_person[p]), Decimal("0")), len(by_person[p]))
            for p in people
        ],
        receipts=receipts,
        attachments=_distinct_files(receipts),
        claim=ctx.cf.files.claim.format(**names),
        packet=ctx.cf.files.packet.format(**names),
    )


def plan_round(ctx: _Context, dry_run: bool) -> RoundBuild:
    by_person: dict[str, list[RoundReceipt]] = defaultdict(list)
    for r in ctx.rf.receipts:
        by_person[r.person].append(r)
    forms, skipped = [], []
    for key, members in ctx.grouping.items():
        planned = _form(ctx, key, members, by_person)
        if planned is None:
            skipped.append(key)
        else:
            forms.append(planned)
    names = {"round": ctx.rf.number, "year": ctx.rf.signed.year}
    plan = RoundBuild(
        round=ctx.rf.number,
        signed=ctx.rf.signed,
        round_dir=ctx.rnd.dir,
        forms=forms,
        skipped=skipped,
        summary=ctx.cf.files.summary.format(**names),
        dry_run=dry_run,
        warnings=list(ctx.rf.warnings),
    )
    outputs = plan.outputs()
    dupes = sorted({n for n in outputs if outputs.count(n) > 1})
    if dupes:
        raise ConfigError(f"claim_form.files: outputs collide: {', '.join(dupes)}")
    return plan


# ------------------------------------------------------------------ fills


def fill_doc(ctx: _Context, form: FormBuild, *, packet: bool) -> dict[str, Any]:
    cf = ctx.cf
    values: dict[str, str] = {
        **cf.values,
        cf.total: money(form.total),
        cf.signed: ctx.rf.signed.isoformat(),
    }
    rows = [{**ctx.cfg.people[p.person].form_row, cf.amount: money(p.total)} for p in form.people]
    doc: dict[str, Any] = {"form": ctx.spec.form, "values": values, "tables": {cf.table: rows}}
    if packet:
        doc["attachments"] = [str(a) for a in form.attachments]
    return doc


def fill_text(doc: dict[str, Any]) -> str:
    import yaml

    return yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, default_flow_style=False)


def _issues(form: str, output: str, findings: list[Finding]) -> list[BuildIssue]:
    seen = dict.fromkeys(BuildIssue(form, output, f.code, f.field) for f in findings)
    return list(seen)


def _raise_issues(issues: list[BuildIssue], number: int) -> None:
    if not issues:
        return
    lines = [i.line() for i in issues[:MAX_ISSUES_SHOWN]]
    more = len(issues) - len(lines)
    if more:
        lines.append(f"... {more} more")
    raise CLIError(
        f"round {number}: build failed; nothing in the round folder changed\n  "
        + "\n  ".join(lines),
        ExitCode.ERROR,
        "fix round.yaml or the claim_form spec; `./bin/forms` explains each code",
    )


# ------------------------------------------------------------------ pages


def _pdf_pages(path: Path | str) -> int:
    import pymupdf

    with pymupdf.open(str(path), filetype="pdf") as doc:
        return int(doc.page_count)


def _count_pages(ctx: _Context, plan: RoundBuild) -> None:
    pages = _pdf_pages(ctx.spec.template_abspath())
    for f in plan.forms:
        f.form_pages = pages
        f.packet_pages = pages + sum(_pdf_pages(a) for a in f.attachments)


# ------------------------------------------------------------------ dry run


def _dry_validate(ctx: _Context, plan: RoundBuild) -> list[BuildIssue]:
    """The checks forms.build runs before writing, for every output; writes nothing."""
    from forms.build import check
    from forms.fillfile import parse_fill

    issues: list[BuildIssue] = []
    for f in plan.forms:
        for output, packet in (("claim", False), ("packet", True)):
            fill = parse_fill(fill_text(fill_doc(ctx, f, packet=packet)), str(ctx.rnd.dir))
            issues += _issues(f.key, output, check(ctx.spec, fill, strict=True).errors(strict=True))
    return issues


# ------------------------------------------------------------------ build


def _write_private(path: Path, text: str) -> None:
    atomic_write_text(
        path, text, refuse_symlink=True, new_file_mode=0o600, keep_existing_mode=False
    )


def _build_pdf(ctx: _Context, form: FormBuild, staging: Path, *, packet: bool) -> list[BuildIssue]:
    from forms.build import build
    from forms.fillfile import load_fill

    pdf = form.packet if packet else form.claim
    fill_path = staging / form.fill_name(pdf)
    _write_private(fill_path, fill_text(fill_doc(ctx, form, packet=packet)))
    result = build(ctx.spec, load_fill(fill_path), str(staging / pdf), strict=True)
    output = "packet" if packet else "claim"
    issues = _issues(form.key, output, result.report.errors(strict=True))
    if not result.written and not issues:
        issues.append(BuildIssue(form.key, output, "E_WRITE", ""))
    return issues


def _summary_rows(ctx: _Context, plan: RoundBuild) -> list[SummaryRow]:
    root = ctx.rnd.dir.resolve()
    rows = []
    for f in plan.forms:
        for r in f.receipts:
            shown = str(r.file.relative_to(root)) if root in r.file.parents else str(r.file)
            rows.append(
                SummaryRow(
                    r.date, r.person, r.category, r.provider, r.invoice, r.amount, f.key, shown
                )
            )
    return rows


def _build_all(ctx: _Context, plan: RoundBuild, staging: Path) -> list[BuildIssue]:
    issues: list[BuildIssue] = []
    for f in plan.forms:
        issues += _build_pdf(ctx, f, staging, packet=False)
        issues += _build_pdf(ctx, f, staging, packet=True)
        if not issues:
            f.form_pages = _pdf_pages(staging / f.claim)
            f.packet_pages = _pdf_pages(staging / f.packet)
    if not issues:
        write_summary(staging / plan.summary, _summary_rows(ctx, plan))
    return issues


def _export(ctx: _Context, plan: RoundBuild) -> list[str]:
    exp = ctx.cf.export
    if exp.dir is None:
        return []
    prefix = exp.prefix.format(round=plan.round, year=plan.signed.year)
    exp.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    names = [f.claim for f in plan.forms] + [f.packet for f in plan.forms] + [plan.summary]
    out = []
    for name in names:
        dest = exp.dir / f"{prefix}{name}"
        atomic_write_bytes(
            dest,
            (ctx.rnd.dir / name).read_bytes(),
            refuse_symlink=True,
            new_file_mode=0o600,
            keep_existing_mode=False,
        )
        out.append(str(dest))
    return out


def _protected(ctx: _Context) -> set[str]:
    """Top-level names in the round dir a build must never remove or replace."""
    root = ctx.rnd.dir.resolve()
    receipts = {r.file.name for r in ctx.rf.receipts if r.file.parent == root}
    return {ROUND_FILE, MANIFEST, *receipts}


def build_round(
    cfg: ClaimsConfig, number: int, *, dry_run: bool = False, now: datetime | None = None
) -> RoundBuild:
    """Validate, build in staging, then swap into the round dir (or only plan, for dry_run)."""
    ctx = _context(cfg, number)
    plan = plan_round(ctx, dry_run)
    protected = _protected(ctx)
    previous = read_manifest(ctx.rnd.dir, protected)
    check_targets(ctx.rnd.dir, plan.outputs(), previous, protected)
    if dry_run:
        _raise_issues(_dry_validate(ctx, plan), number)
        _count_pages(ctx, plan)
        return plan
    staging = make_staging(ctx.rnd.dir)
    try:
        _raise_issues(_build_all(ctx, plan, staging), number)
        archive = swap_in(
            ctx.rnd.dir, staging, plan.outputs(), previous, number, now or datetime.now()
        )
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    plan.archive = str(archive) if archive else None
    try:
        plan.exported = _export(ctx, plan)
    except OSError as exc:
        plan.warnings.append(f"built; export failed: {exc}")
    return plan
