"""AcroForm PDF fill CLI: inspect, preflight, validate, build.

Reports name fields only and never print a fill value. Every command body runs
inside ``run_guarded``, the single exception boundary.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import re
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

from core.assistant import BaseAssistant
from core.cli_errors import CLIError, UsageError
from core.cli_framework import CLIApp
from core.cli_output import normalize_for_output
from core.fileutil import file_sha256

from .fillfile import FillFile, load_fill
from .meta import META
from .report import Report
from .rules import validate_pre
from .spec import find_spec, load_spec
from .spec_model import FORM_ID_RE, FormSpec, SpecError

assistant = BaseAssistant(META.app_id, META.agentic_fallback)

app = CLIApp("forms", "AcroForm PDF fill toolkit", add_common_args=False)

FORMATS = ("text", "json")
INSPECT_FORMATS = ("text", "json", "yaml")
ZERO_WIDGETS = "0 widgets; use an inject: section; see forms spec docs"


@lru_cache(maxsize=1)
def _lazy_agentic() -> Callable[[str, bool], int]:
    from . import agentic as _agentic

    return _agentic.emit_agentic_context


# ------------------------------------------------------------------ boundary


def run_guarded(command: str, body: Callable[[], Report]) -> Report:
    """Run a command body; turn any failure into a Finding (type name / code only)."""
    try:
        return body()
    except (UsageError, CLIError):
        raise
    except SpecError as exc:
        report = Report(command)
        report.add("error", exc.code, exc.path, **exc.message_params)
        return report
    except Exception as exc:  # nosec B110 - single boundary: report the type name, never str(exc)
        report = Report(command)
        report.add("error", "E_INTERNAL", "", type=type(exc).__name__)
        return report


def _emit_report(report: Report, fmt: str, strict: bool) -> None:
    if fmt == "json":
        print(json.dumps(normalize_for_output(report.to_dict(strict)), indent=2))
    else:
        print(report.render_text(strict))


# ------------------------------------------------------------------ loading


def _load_pair(fill_path: str, spec_path: str | None) -> tuple[FormSpec, FillFile]:
    fill = load_fill(fill_path)
    found = find_spec(
        fill.form, explicit=spec_path, fill_dir=fill.base_dir, fill_path=fill.source_path
    )
    return load_spec(found), fill


# ------------------------------------------------------------------ inspect


def _form_id(pdf: str) -> str:
    stem = re.sub(r"[^a-z0-9_-]+", "-", Path(pdf).stem.lower()).strip("-")
    return stem if re.fullmatch(FORM_ID_RE, stem) else "form"


def _widget_line(info: Any) -> str:
    d = dataclasses.asdict(info)
    extras = []
    if d["on_states"]:
        extras.append("on=" + ",".join(d["on_states"]))
    if d["max_len"] is not None:
        extras.append(f"max_len={d['max_len']}")
    if d["comb"]:
        extras.append("comb")
    extras.append(f"width={d['width']:.1f}")
    return f"p{d['page']} {d['type']} {d['name']} " + " ".join(extras)


def _inspect_payload(fields: list[Any], fmt: str) -> str:
    if fmt == "text":
        if not fields:
            return ZERO_WIDGETS
        return "\n".join([f"{len(fields)} widgets", *(_widget_line(f) for f in fields)])
    rows = [dataclasses.asdict(f) for f in fields]
    data: dict[str, object] = {"count": len(rows), "widgets": rows}
    if not rows:
        data["note"] = ZERO_WIDGETS
    if fmt == "json":
        return json.dumps(normalize_for_output(data), indent=2)
    from core.yamlio import dump_yaml_text

    return dump_yaml_text(normalize_for_output(data))


@app.command("inspect", help="List PDF form widgets; --starter-spec drafts a spec")
@app.argument("pdf", help="Blank template PDF")
@app.argument("--format", choices=INSPECT_FORMATS, default="text", help="Output format")
@app.argument("--starter-spec", action="store_true", help="Emit a draft form spec")
@app.argument("--out-dir", help="Write <form>.yaml here (with --starter-spec)")
@app.argument("--force", action="store_true", help="Overwrite an existing <form>.yaml")
def cmd_inspect(args: argparse.Namespace) -> int:
    if args.out_dir and not args.starter_spec:
        raise UsageError("--out-dir requires --starter-spec")
    if args.force and not args.out_dir:
        raise UsageError("--force requires --out-dir")
    out: list[str] = []

    def body() -> Report:
        report = Report("inspect")
        try:
            out.append(_inspect_text(args))
        except (FileNotFoundError, ValueError):
            report.add("error", "E_TEMPLATE", "")
        return report

    report = run_guarded("inspect", body)
    if out:
        print(out[0])
        return 0
    _emit_report(report, "json" if args.format == "json" else "text", False)
    return report.exit_code()


def _inspect_text(args: argparse.Namespace) -> str:
    from . import inspect as _inspect

    fields = _inspect.list_fields(args.pdf)
    if not args.starter_spec:
        return _inspect_payload(list(fields), args.format)
    from .spec import dump_spec

    form_id = _form_id(args.pdf)
    template, digest = os.path.abspath(args.pdf), file_sha256(args.pdf)
    if fields:
        text = dump_spec(_inspect.starter_spec(fields, template, digest, form_id))
    else:
        sizes = _inspect.page_sizes(args.pdf)
        text = _page_size_comments(sizes) + dump_spec(
            _inspect.overlay_starter_spec(len(sizes), template, digest, form_id)
        )
    if not args.out_dir:
        return text.rstrip("\n")
    from core.paths import output_dir

    target = output_dir("forms", args.out_dir)
    target.mkdir(parents=True, exist_ok=True)
    path = target / f"{form_id}.yaml"
    _write_starter(path, text, force=args.force)
    return f"wrote {path}"


def _page_size_comments(sizes: list[tuple[float, float]]) -> str:
    """Comment header for a widget-less starter: page sizes in points (origin top-left)."""
    lines = [
        "# 0 widgets: add inject entries (rects are [x0, y0, x1, y1] in points, origin top-left)"
    ]
    lines += [f"# page {n}: {w:.0f} x {h:.0f} pt" for n, (w, h) in enumerate(sizes, start=1)]
    return "\n".join(lines) + "\n"


def _write_starter(path: Path, text: str, *, force: bool) -> None:
    """Create ``path``; an existing file needs ``force``. A symlink is never followed."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | (os.O_TRUNC if force else os.O_EXCL)
    try:
        fd = os.open(path, flags, 0o666)
    except FileExistsError:
        raise UsageError(f"{path} exists; pass --force to overwrite") from None
    except OSError:
        if path.is_symlink():
            raise UsageError(f"{path} is a symlink; refusing to write through it") from None
        raise
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)


# ------------------------------------------------------------------ preflight


@app.command("preflight", help="Check a form spec against its blank template")
@app.argument("spec", help="Form spec YAML")
@app.argument("--strict", action="store_true", help="Warnings are errors")
@app.argument("--format", choices=FORMATS, default="text", help="Output format")
def cmd_preflight(args: argparse.Namespace) -> int:
    def body() -> Report:
        from . import preflight as _preflight

        return _preflight.preflight(load_spec(args.spec), strict=args.strict)

    report = run_guarded("preflight", body)
    _emit_report(report, args.format, args.strict)
    return report.exit_code(args.strict)


# ------------------------------------------------------------------ validate


@app.command("validate", help="Check a fill file (and optionally the built PDF)")
@app.argument("fill", help="Fill YAML")
@app.argument("pdf", nargs="?", help="Built PDF to read back (POST checks)")
@app.argument("--spec", help="Form spec YAML (default: discovered from the fill's form id)")
@app.argument("--strict", action="store_true", help="Warnings are errors")
@app.argument("--format", choices=FORMATS, default="text", help="Output format")
def cmd_validate(args: argparse.Namespace) -> int:
    if args.pdf and not os.path.isfile(args.pdf):
        raise UsageError("pdf not found")

    def body() -> Report:
        spec, fill = _load_pair(args.fill, args.spec)
        report = validate_pre(spec, fill)
        if args.pdf and not any(f.code == "E_FORM_MISMATCH" for f in report.findings):
            from . import readback as _readback

            report.extend(_readback.validate_post(spec, fill, args.pdf))
        return report

    report = run_guarded("validate", body)
    _emit_report(report, args.format, args.strict)
    return report.exit_code(args.strict)


# ------------------------------------------------------------------ build


@app.command("build", help="Fill the template from a fill file; verify before writing")
@app.argument("fill", help="Fill YAML")
@app.argument("--out", required=True, help="Output PDF path")
@app.argument("--spec", help="Form spec YAML (default: discovered from the fill's form id)")
@app.argument("--strict", action="store_true", help="Warnings are errors")
@app.argument("--flatten", action="store_true", help="Bake form pages (no widgets remain)")
@app.argument("--render-dir", help="Write PNG spot-checks of mapped fields here")
@app.argument("--format", choices=FORMATS, default="text", help="Output format")
def cmd_build(args: argparse.Namespace) -> int:
    written: list[bool] = []

    def body() -> Report:
        from . import build as _build

        spec, fill = _load_pair(args.fill, args.spec)
        result = _build.build(
            spec,
            fill,
            args.out,
            strict=args.strict,
            flatten=args.flatten,
            render_dir=args.render_dir,
        )
        written.append(result.written)
        result.report.command = "build"
        return result.report

    report = run_guarded("build", body)
    ok = bool(written and written[0])
    _emit_report(report, args.format, args.strict)
    if ok and args.format == "text":
        print(f"wrote {args.out}")
    return report.exit_code(args.strict)


def main(argv: list[str] | None = None) -> int:
    """Entry point for the forms CLI."""
    return app.run_with_assistant(
        assistant, emit_func=lambda fmt, compact: _lazy_agentic()(fmt, compact), argv=argv
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
