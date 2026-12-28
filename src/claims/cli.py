"""Insurance claims CLI: import statements, reconcile receipts, report caps.

Local only: reads statement PDFs/text and round receipt files, writes one
workbook. No network.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from core.assistant import BaseAssistant
from core.cli_errors import UsageError
from core.cli_framework import CLIApp
from core.cli_output import normalize_for_output

from .config import load_config
from .config_types import ClaimsConfig
from .meta import META
from .report import Reconciliation, reconcile
from .store import ImportResult, import_statements
from .tracker import WORKBOOK_NAME, write_workbook

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .build import RoundBuild
    from .sweep import SweepResult
    from .sweep_sources import Candidate

assistant = BaseAssistant(META.app_id, META.agentic_fallback)

app = CLIApp("claims", "Insurance claim statement reconciliation", add_common_args=False)

FORMATS = ("text", "json")
DEFAULT_IMPORT_FROM = "~/Downloads"


@lru_cache(maxsize=1)
def _lazy_agentic():
    from . import agentic as _agentic

    return _agentic.emit_agentic_context


def _as_of(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD, got {value!r}") from exc


def _today(args: argparse.Namespace) -> date:
    return args.as_of or date.today()


def _emit_json(data: object) -> None:
    print(json.dumps(normalize_for_output(data), indent=2))


def _config(args: argparse.Namespace) -> ClaimsConfig:
    return load_config(args.config)


# ------------------------------------------------------------------ statements

statements_group = app.group("statements", help="Insurer statement files")


@statements_group.command("import", help="Copy new statement PDFs into the statements dir")
@statements_group.argument("--from", dest="src", default=DEFAULT_IMPORT_FROM, help="Folder to scan")
@statements_group.argument("--dry-run", action="store_true", help="Report without copying")
@statements_group.argument("--config", help="claims.yaml path")
@statements_group.argument("--format", choices=FORMATS, default="text", help="Output format")
def cmd_statements_import(args: argparse.Namespace) -> int:
    cfg = _config(args)
    src = Path(os.path.expanduser(args.src))
    if not src.is_dir():
        raise UsageError(f"--from is not a directory: {src}")
    result = import_statements(src, cfg.statements_dir, dry_run=args.dry_run)
    if args.format == "json":
        _emit_json(result)
    else:
        _print_import(result)
    return 0


def _print_import(r: ImportResult) -> None:
    verb = "would import" if r.dry_run else "imported"
    print(
        f"{verb} {len(r.imported)}, duplicate {len(r.duplicate)}, skipped {len(r.skipped)} -> {r.dest}"
    )
    for name in r.imported:
        print(f"  + {name}")
    for sk in r.skipped:
        print(f"  ! {sk.name} ({sk.reason})")


# ------------------------------------------------------------------ reconcile


@app.command("reconcile", help="Match receipts to statements; write the tracker workbook")
@app.argument("--out", help="Workbook path (default: <output>/claims-tracker.xlsx)")
@app.argument("--config", help="claims.yaml path")
@app.argument("--as-of", type=_as_of, help="Treat this date as today (YYYY-MM-DD)")
@app.argument("--format", choices=FORMATS, default="text", help="Output format")
def cmd_reconcile(args: argparse.Namespace) -> int:
    cfg = _config(args)
    rec = reconcile(cfg, _today(args))
    _warn(rec)
    out = Path(os.path.expanduser(args.out)) if args.out else cfg.output / WORKBOOK_NAME
    rec.workbook = str(write_workbook(rec, out))
    if args.format == "json":
        _emit_json(rec)
    else:
        _print_reconciliation(rec)
    return 0


def _warn(rec: Reconciliation) -> None:
    for w in rec.warnings:
        print(f"warning: {w}", file=sys.stderr)


def _print_reconciliation(rec: Reconciliation) -> None:
    print(
        f"{rec.statement_files} statements ({len(rec.skipped)} skipped); {rec.statement_lines} statement lines; "
        f"{rec.receipt_count} receipts; wrote {rec.workbook}"
    )
    for sk in rec.skipped:
        print(f"  skipped {sk.file}: {sk.reason}")
    for s in rec.summary:
        counts = ", ".join(f"{k}: {v}" for k, v in s.status_counts.items())
        print(
            f"  {s.round} mailed {s.mailed} receipts {s.receipts} claimed ${s.claimed:,.2f} paid ${s.paid:,.2f} | {counts}"
        )
    print("follow-ups:")
    for f in rec.followups:
        print(f"  {f.action} {f.date} {f.person} {f.ref} {f.amount:.2f} - {f.why}")
    _print_flagged_caps(rec)


def _print_flagged_caps(rec: Reconciliation) -> None:
    print("caps flagged:")
    for c in rec.caps:
        if c.flag:
            print(
                f"  {c.person} {c.group} paid {c.paid:.2f} expected {c.expected:.2f} left {c.left:.2f} {c.flag}"
            )


# ------------------------------------------------------------------ caps


@app.command("caps", help="Per-person cap usage for the current year")
@app.argument("--config", help="claims.yaml path")
@app.argument("--as-of", type=_as_of, help="Treat this date as today (YYYY-MM-DD)")
@app.argument("--format", choices=FORMATS, default="text", help="Output format")
def cmd_caps(args: argparse.Namespace) -> int:
    rec = reconcile(_config(args), _today(args))
    _warn(rec)
    if args.format == "json":
        _emit_json({"year": rec.year, "as_of": rec.as_of, "caps": rec.caps})
    else:
        _print_caps(rec)
    return 0


def _print_caps(rec: Reconciliation) -> None:
    print(f"caps {rec.year} (paid $, as of {rec.as_of}):")
    for c in rec.caps:
        flag = f" {c.flag}" if c.flag else ""
        print(
            f"  {c.person} {c.group}: cap {c.cap:.2f} paid {c.paid:.2f} expected {c.expected:.2f} "
            f"left {c.left:.2f} (receipt ${c.headroom:.2f}) waiting {c.waiting:.2f}{flag}"
        )


# ------------------------------------------------------------------ build-round


@app.command("build-round", help="Fill a round's claim forms and packets from round.yaml")
@app.argument("number", type=int, help="Round number (a key under rounds:)")
@app.argument("--dry-run", action="store_true", help="Validate and print the plan; write nothing")
@app.argument("--config", help="claims.yaml path")
@app.argument("--format", choices=FORMATS, default="text", help="Output format")
def cmd_build_round(args: argparse.Namespace) -> int:
    from .build import build_round

    result = build_round(_config(args), args.number, dry_run=args.dry_run)
    for w in result.warnings:
        print(f"warning: {w}", file=sys.stderr)
    if args.format == "json":
        _emit_json(result.to_dict())
    else:
        _print_build(result)
    return 0


def _print_build(r: RoundBuild) -> None:
    from .build import money

    head = "would build" if r.dry_run else "built"
    print(f"{head} round {r.round} (signed {r.signed}) -> {r.round_dir}")
    for f in r.forms:
        print(
            f"  {f.key}: {len(f.people)} people, {len(f.receipts)} receipts, "
            f"${money(f.total)}, packet {f.packet_pages} pages"
        )
    for key in r.skipped:
        print(f"  {key}: skipped (no receipts)")
    print(f"total: {len(r.forms)} forms, {r.receipt_count} receipts, ${money(r.total)}")
    if r.archive:
        print(f"archived previous build -> {r.archive}")
    if r.exported:
        print(f"exported {len(r.exported)} files")


# ------------------------------------------------------------------ round

round_group = app.group("round", help="Per-round receipt file (round.yaml)")


@round_group.command("from-legacy", help="Write round.yaml from the round's rows.csv or xlsx")
@round_group.argument("number", type=int, help="Round number (a key under rounds:)")
@round_group.argument("--intake", help="Folder holding the receipts named by rows.csv source")
@round_group.argument("--signed", type=_as_of, help="Signing date (default: the round's mailed)")
@round_group.argument("--force", action="store_true", help="Overwrite an existing round.yaml")
@round_group.argument(
    "--move", action="store_true", help="Delete used intake files once archived and verified"
)
@round_group.argument("--config", help="claims.yaml path")
@round_group.argument("--format", choices=FORMATS, default="text", help="Output format")
def cmd_round_from_legacy(args: argparse.Namespace) -> int:
    from .legacy import from_legacy

    intake = Path(os.path.expanduser(args.intake)) if args.intake else None
    if intake is not None and not intake.is_dir():
        raise UsageError(f"--intake is not a directory: {intake}")
    result = from_legacy(
        _config(args),
        args.number,
        intake=intake,
        signed=args.signed,
        force=args.force,
        move=args.move,
    )
    for w in result.warnings:
        print(f"warning: {w}", file=sys.stderr)
    if args.format == "json":
        _emit_json(result)
    else:
        print(
            f"wrote {result.path}: {result.receipts} receipts, signed {result.signed} "
            f"(from {Path(result.source).name})"
        )
        if result.archived or result.reused or result.moved:
            print(
                f"receipts: {result.archived} archived, {result.reused} already there, "
                f"{result.moved} intake files removed"
            )
    return 0


_SINCE_RE = re.compile(r"\d{4}-\d{2}-\d{2}(T\d{2}:\d{2})?")


def _since(value: str) -> datetime:
    try:
        if _SINCE_RE.fullmatch(value):
            return datetime.fromisoformat(value)
    except ValueError:
        pass  # well-formed but not a real date/time; reported below
    raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD[THH:MM], got {value!r}")


def _sweep_candidates(
    args: argparse.Namespace, cfg: ClaimsConfig, warnings: list[str]
) -> list[Candidate]:
    from .sweep_sources import folder_candidates, gmail_candidates, whatsapp_candidates

    folders = [Path(os.path.expanduser(f)) for f in args.folder or []]
    if not (folders or args.whatsapp or args.gmail_profile):
        raise UsageError("no source: pass --folder DIR, --whatsapp and/or --gmail-profile P")
    if (args.whatsapp or args.gmail_profile) and cfg.sweep is None:
        raise UsageError("--whatsapp/--gmail-profile need a sweep: section in claims.yaml")
    out: list[Candidate] = []
    for folder in folders:
        out.extend(folder_candidates(folder, args.since, cfg.sweep, warnings))
    if args.whatsapp and cfg.sweep:
        out.extend(whatsapp_candidates(cfg.sweep, args.since, warnings))
    if args.gmail_profile and cfg.sweep:
        out.extend(gmail_candidates(cfg.sweep, args.since, args.gmail_profile))
    return out


@round_group.command("sweep", help="Gather new receipt files into <round dir>/intake (plan)")
@round_group.argument("number", type=int, help="Round number (a key under rounds:)")
@round_group.argument(
    "--since", type=_since, required=True, help="Only files received at/after YYYY-MM-DD[THH:MM]"
)
@round_group.argument(
    "--folder", action="append", help="Folder to scan (repeatable; --since uses mtime)"
)
@round_group.argument("--whatsapp", action="store_true", help="Scan sweep.providers whatsapp_chats")
@round_group.argument("--gmail-profile", help="Scan Gmail (credentials.ini profile)")
@round_group.argument("--apply", action="store_true", help="Copy into intake/ + write sweep.yaml")
@round_group.argument("--config", help="claims.yaml path")
@round_group.argument("--format", choices=FORMATS, default="text", help="Output format")
def cmd_round_sweep(args: argparse.Namespace) -> int:
    from .sweep import apply_sweep, plan_sweep

    cfg = _config(args)
    if args.number not in cfg.rounds:
        raise UsageError(f"round {args.number} is not configured (add it under rounds:)")
    source_warnings: list[str] = []
    candidates = _sweep_candidates(args, cfg, source_warnings)
    result, planned = plan_sweep(cfg, args.number, args.since, candidates)
    result.warnings.extend(source_warnings)
    if args.apply:
        apply_sweep(cfg, result, planned)
    for w in result.warnings:
        print(f"warning: {w}", file=sys.stderr)
    if args.format == "json":
        _emit_json(result)
    else:
        _print_sweep(result)
    return 0


def _counts(counts: dict[str, int]) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none"


def _print_sweep(r: SweepResult) -> None:
    head = "swept" if r.applied else "would sweep"
    print(f"{head} round {r.round} since {r.since} -> {r.intake}")
    dupes = sum(r.duplicates.values())
    print(f"found {_counts(r.found)}; new {len(r.new)}, duplicate {dupes}")
    if dupes:
        print(f"  duplicates: {_counts(r.duplicates)} (of {_counts(r.duplicate_of)})")
    for item in r.new:
        print(f"  + {item.file} ({item.source})")
    if r.applied and r.new:
        print(f"recorded in {r.sweep_file}; review, then add receipts to round.yaml")
    elif r.new:
        print("dry run: pass --apply to copy")


def main(argv: list[str] | None = None) -> int:
    """Entry point for the claims CLI."""
    return app.run_with_assistant(
        assistant, emit_func=lambda fmt, compact: _lazy_agentic()(fmt, compact), argv=argv
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
