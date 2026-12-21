"""Build a filled PDF from a fill file and its form spec, verify, then promote.

An inject (overlay) spec takes a shorter route, ``_build_overlay``: refuse an
aliased ``--out`` -> preflight and PRE validate -> draw overlays on the
template pages -> select ``pages`` -> attachments -> temp pair -> POST ->
promote. ``--flatten`` bakes any widgets the template carries.

Sequence (spec.md E.build): refuse an aliased ``--out`` -> preflight and PRE
validate -> pre-write fit gate -> xref-safe writes -> ``/NeedAppearances``
and ``/XFA`` -> attachments -> temp pair -> POST on the temp pair ->
[flatten, POST again] -> ``.failed`` on failure, else ``.bak`` copies and
``os.replace`` onto ``<out>``. Temp files are removed in ``finally``.

``<out>``, ``<out>.bak``, ``<out>.failed`` and render PNGs contain filled
values; the sidecar holds names and hashes only. All of them are created
owner-only (0o600), like the fill file: the temp PDF comes from ``mkstemp``
(unpredictable name, never a followed symlink), saves run under a 0o077
umask, and the rename into ``.failed`` or ``<out>`` keeps that mode; ``.bak``
copies are written 0o600 too.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass
from typing import TYPE_CHECKING

from core.cli_errors import UsageError
from core.fileutil import file_sha256

from .attachments import AttachmentRecord, append_attachments
from .inject import draw_overlays, entry_bounds, output_page, select_pages
from .inject_plan import Overlay, plan_overlays
from .inspect import FieldInfo, list_fields_doc, open_pdf
from .labels import bind_choices
from .names import Resolution, choice_slots, resolve
from .perms import PRIVATE_FILE, owner_only
from .preflight import fits, preflight
from .readback import validate_post
from .render import render_fields, render_regions
from .report import Report
from .rules import validate_pre
from .sidecar import SIDECAR_VERSION, Sidecar, sidecar_path, write_sidecar
from .writer import WritePlan, apply_ops, plan_writes, prepare_acroform

if TYPE_CHECKING:  # pragma: no cover - typing only
    import pymupdf

    from .fillfile import FillFile
    from .spec_model import FormSpec


@dataclass
class BuildResult:
    """Outcome of build()."""

    out_path: str
    sidecar_path: str
    report: Report
    written: bool
    fields_written: int
    backup_path: str | None
    failed_path: str | None = None


def _private_temp(out: str) -> str:
    """Create an empty 0o600 sibling of ``out`` under an unpredictable name.

    ``mkstemp`` opens with O_EXCL, so a pre-planted file or symlink at the name
    cannot redirect the write, and the rename later keeps the owner-only mode.
    """
    directory, base = os.path.split(os.path.abspath(out))
    fd, path = tempfile.mkstemp(prefix=f"{base}.tmp-", dir=directory)
    os.close(fd)
    return path


def _copy_private(src: str, dst: str) -> None:
    """Copy ``src`` to a fresh 0o600 ``dst`` (an existing ``dst``, or a symlink there, is unlinked first)."""
    _remove(dst)
    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, PRIVATE_FILE)
    with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
        shutil.copyfileobj(inp, out)


@dataclass
class _Paths:
    out: str
    out_sc: str
    tmp: str
    tmp_sc: str
    bak: str
    bak_sc: str
    failed: str
    failed_sc: str

    @classmethod
    def for_out(cls, out: str) -> _Paths:
        """Allocate the temp PDF (an empty 0o600 file) next to ``out``."""
        tmp = _private_temp(out)
        return cls(
            out=out,
            out_sc=sidecar_path(out),
            tmp=tmp,
            tmp_sc=sidecar_path(tmp),
            bak=f"{out}.bak",
            bak_sc=sidecar_path(f"{out}.bak"),
            failed=f"{out}.failed",
            failed_sc=sidecar_path(f"{out}.failed"),
        )


def _written_paths(out_path: str) -> set[str]:
    """Every path a build of ``out_path`` may write or replace, resolved."""
    names = [out_path, f"{out_path}.bak", f"{out_path}.failed"]
    return {os.path.realpath(n) for n in (*names, *map(sidecar_path, names))}


def _inside_render_dir(candidate: str, render_dir: str | None) -> bool:
    """True for a ``.png`` under ``render_dir``: the only files render writes."""
    if not render_dir or not candidate.lower().endswith(".png"):
        return False
    root = os.path.join(os.path.realpath(render_dir), "")
    return os.path.realpath(candidate).startswith(root)


def _same_file(candidate: str, out_path: str) -> bool:
    """Existing ``candidate`` is the (hard- or symlinked) ``out_path``."""
    return os.path.exists(out_path) and os.path.samefile(candidate, out_path)


def _refuse_alias(
    spec: FormSpec, fill: FillFile, out_path: str, render_dir: str | None = None
) -> None:
    """Refuse when an input is any file this build writes or replaces."""
    inputs = [spec.template_abspath(), spec.source_path, fill.source_path, *fill.attachment_paths()]
    written = _written_paths(out_path)
    for candidate in filter(None, inputs):
        aliased = (
            os.path.realpath(candidate) in written
            or _inside_render_dir(candidate, render_dir)
            or (os.path.exists(candidate) and _same_file(candidate, out_path))
        )
        if aliased:
            raise UsageError("--out names an input file (template, spec, fill or attachment)")


def _fit_gate(report: Report, plan: WritePlan) -> None:
    for planned in plan.writes:
        op = planned.op
        if op.kind == "text" and op.text and not fits(op.text, planned.info, op.font):
            report.add(
                "error",
                "E_TRUNCATED",
                planned.key,
                pdf=planned.info.name,
                width=round(planned.info.width, 1),
                font=op.font,
            )


def _written_names(plan: WritePlan) -> tuple[str, ...]:
    return tuple(dict.fromkeys(f"{p.key}:{p.info.name}" for p in plan.writes))


def _sidecar(
    spec: FormSpec,
    pages: int,
    pdf: str,
    flattened: bool,
    names: tuple[str, ...],
    records: list[AttachmentRecord],
    selection: tuple[int, ...],
) -> Sidecar:
    return Sidecar(
        version=SIDECAR_VERSION,
        form=spec.form,
        template_sha256=spec.template_sha256.casefold(),
        template_pages=pages,
        pdf_sha256=file_sha256(pdf),
        flattened=flattened,
        fields_written=names,
        attachments=tuple(records),
        template_page_selection=selection,
    )


def _remove(*paths: str | None) -> None:
    for path in paths:
        if path and os.path.lexists(path):  # lexists: a dangling symlink is removed, not followed
            os.remove(path)


def _flatten_form(
    form_bytes: bytes, checkbox_ap: dict[int, str], paths: list[str]
) -> pymupdf.Document:
    """Bake the filled form pages, then append the attachments."""
    import pymupdf

    doc = pymupdf.open("pdf", form_bytes)
    # The writes set /AP null; give checkboxes back their template appearance
    # dictionaries (garbage=0 kept the streams) and regenerate text
    # appearances from freshly loaded widgets, so bake() has something to draw.
    for xref, ap in checkbox_ap.items():
        doc.xref_set_key(xref, "AP", ap)
    for pno in range(doc.page_count):
        for widget in doc[pno].widgets() or []:
            if widget.field_type_string in ("Text", "ComboBox"):
                widget.update()
    doc.bake()
    append_attachments(doc, paths)
    return doc


def _stage_backup(p: _Paths) -> str:
    """Copy the previous pair to .bak and stage a restore copy; returns the restore path.

    Everything here runs before ``<out>`` is touched, so a failure leaves the
    previous pair as it was. The stale ``.bak`` sidecar is dropped first so it
    can never sit next to a newer ``.bak`` PDF.
    """
    _remove(p.bak_sc)
    _copy_private(p.out, p.bak)
    if os.path.exists(p.out_sc):
        _copy_private(p.out_sc, p.bak_sc)
    restore = _private_temp(p.out)
    try:
        _copy_private(p.bak, restore)
    except BaseException:  # clean up on any exit incl. KeyboardInterrupt, then re-raise
        _remove(restore)
        raise
    return restore


def _remove_quietly(*paths: str) -> None:
    for path in paths:
        try:
            _remove(path)
        except OSError:  # nosec B110 - best effort inside a failure path; E_WRITE is reported
            pass


def _rollback(p: _Paths, restore: str | None) -> bool:
    """Undo a promoted PDF after the sidecar replace failed; True when a consistent pair remains.

    With a previous output the staged copy is renamed back (one os.replace, no
    copying while failing). With none the new PDF is removed. If that also
    fails, drop both halves so no new PDF stays paired with an old sidecar: the
    previous pair is then only in ``.bak`` and E_WRITE says so.
    """
    try:
        if restore is not None:
            os.replace(restore, p.out)
        else:
            _remove(p.out)
        return True
    except OSError:
        _remove_quietly(p.out, p.out_sc)  # no mismatched pair, whatever else fails
        return False


def _promote(report: Report, p: _Paths) -> tuple[bool, str | None]:
    """Copy the previous pair to .bak, then replace PDF and sidecar (spec.md E.build step 9)."""
    had_previous = os.path.exists(p.out)
    backup: str | None = None
    restore: str | None = None
    try:
        if had_previous:
            restore = _stage_backup(p)
            backup = p.bak
        os.replace(p.tmp, p.out)
    except OSError:
        _remove(restore)
        report.add("error", "E_WRITE", "", stage="pdf")
        return False, backup
    try:
        os.replace(p.tmp_sc, p.out_sc)
    except OSError:
        restored = _rollback(p, restore)
        _remove(restore)
        report.add("error", "E_WRITE", "", stage="sidecar" if restored else "sidecar and rollback")
        return False, backup
    _remove(restore)
    return True, backup


def _fail(p: _Paths) -> str:
    os.replace(p.tmp, p.failed)
    if os.path.exists(p.tmp_sc):
        os.replace(p.tmp_sc, p.failed_sc)
    return p.failed


def _render(out_path: str, infos: list[FieldInfo], render_dir: str) -> None:
    doc = open_pdf(out_path)
    try:
        render_fields(doc, infos, render_dir)
    finally:
        doc.close()


def _render_after_promote(
    report: Report, out_path: str, infos: list[FieldInfo], render_dir: str
) -> None:
    """Render spot-checks; a failure here is a warning, the new pair is already in place."""
    import pymupdf

    try:
        _render(out_path, infos, render_dir)
    except (OSError, RuntimeError, ValueError, pymupdf.mupdf.FzErrorBase) as exc:
        report.add("warn", "W_RENDER", "", type=type(exc).__name__)


def _stage(
    spec: FormSpec,
    fill: FillFile,
    p: _Paths,
    template_fields: list[FieldInfo],
    form_bytes: bytes,
    doc: pymupdf.Document,
    flatten: bool,
    checkbox_ap: dict[int, str],
    plan: WritePlan,
    template_pages: int,
) -> Report:
    """Save the temp pair, POST it, and (for --flatten) bake and POST again."""
    report = Report("build", accepted=spec.accept_warnings)
    records = append_attachments(doc, fill.attachment_paths())
    with owner_only():
        doc.save(p.tmp, garbage=0)
    selection = tuple(range(1, template_pages + 1))
    write_sidecar(
        p.tmp_sc,
        _sidecar(spec, template_pages, p.tmp, False, _written_names(plan), records, selection),
    )
    post = validate_post(spec, fill, p.tmp, sidecar_path=p.tmp_sc, template_fields=template_fields)
    report.extend(post)
    if post.errors() or not flatten:
        return report
    flat = _flatten_form(form_bytes, checkbox_ap, fill.attachment_paths())
    try:
        with owner_only():
            flat.save(p.tmp, garbage=0)
    finally:
        flat.close()
    write_sidecar(
        p.tmp_sc,
        _sidecar(spec, template_pages, p.tmp, True, _written_names(plan), records, selection),
    )
    report.extend(
        validate_post(spec, fill, p.tmp, sidecar_path=p.tmp_sc, template_fields=template_fields)
    )
    return report


def _finish(result: BuildResult, p: _Paths, staged: Report, strict: bool) -> None:
    """Fold the staged report in, then keep the temp pair as ``.failed`` or promote it."""
    result.report.extend(staged)
    if staged.errors(strict):
        result.failed_path = _fail(p)
        return
    result.written, result.backup_path = _promote(result.report, p)
    if result.written:
        _remove(p.failed, p.failed_sc)  # a stale failed pair holds values of an older fill


def _stage_overlay(
    spec: FormSpec,
    fill: FillFile,
    p: _Paths,
    doc: pymupdf.Document,
    overlays: list[Overlay],
    flatten: bool,
) -> Report:
    """Save the temp pair for an overlay build and POST it."""
    report = Report("build", accepted=spec.accept_warnings)
    form_pages = doc.page_count
    records = append_attachments(doc, fill.attachment_paths())
    with owner_only():
        doc.save(p.tmp, garbage=1)  # drop the objects select_pages left unreferenced
    names = tuple(f"{o.key}:p{o.page}" for o in overlays)
    selection = spec.pages or tuple(range(1, form_pages + 1))
    write_sidecar(p.tmp_sc, _sidecar(spec, form_pages, p.tmp, flatten, names, records, selection))
    report.extend(validate_post(spec, fill, p.tmp, sidecar_path=p.tmp_sc))
    return report


def _render_overlays(report: Report, spec: FormSpec, out_path: str, render_dir: str) -> None:
    """PNG spot-check of each entry's region; failure is a warning (the pair is already promoted)."""
    import pymupdf

    regions = [
        (entry.name, output_page(spec, entry.page), entry_bounds(entry))
        for entry in spec.inject.values()
    ]
    try:
        doc = open_pdf(out_path)
        try:
            render_regions(doc, regions, render_dir)
        finally:
            doc.close()
    except (OSError, RuntimeError, ValueError, pymupdf.mupdf.FzErrorBase) as exc:
        report.add("warn", "W_RENDER", "", type=type(exc).__name__)


def _build_overlay(
    spec: FormSpec,
    fill: FillFile,
    result: BuildResult,
    strict: bool,
    render_dir: str | None,
    flatten: bool,
) -> BuildResult:
    """Draw the inject overlays on the template pages, keep ``pages``, verify, promote."""
    overlays = plan_overlays(spec, fill, Report("build"))  # value problems were reported by PRE
    doc = open_pdf(spec.template_abspath())
    try:
        draw_overlays(doc, overlays)
        if flatten:
            doc.bake()  # any widgets in the template become page content
        select_pages(doc, spec.pages)
        p = _Paths.for_out(result.out_path)
        try:
            _finish(result, p, _stage_overlay(spec, fill, p, doc, overlays, flatten), strict)
        finally:
            _remove(p.tmp, p.tmp_sc)
        result.fields_written = len(overlays)
    finally:
        doc.close()
    if result.written and render_dir:
        _render_overlays(result.report, spec, result.out_path, render_dir)
    return result


def _pre_checks(report: Report, spec: FormSpec, fill: FillFile) -> None:
    report.extend(preflight(spec))
    report.extend(validate_pre(spec, fill))


def _plan(
    report: Report,
    spec: FormSpec,
    fill: FillFile,
    doc: pymupdf.Document,
    template_fields: list[FieldInfo],
) -> tuple[Resolution, WritePlan]:
    """Resolve and plan the writes; unwritable values and the fit gate add errors."""
    resolution = resolve(spec, template_fields)
    bindings, _findings = bind_choices(doc, choice_slots(resolution))
    plan = plan_writes(fill, resolution, bindings)
    for skipped in plan.skipped:
        report.add("error", "E_BAD_VALUE", skipped.key, kind=skipped.kind, reason=skipped.reason)
    _fit_gate(report, plan)
    return resolution, plan


def check(spec: FormSpec, fill: FillFile, *, strict: bool = False) -> Report:
    """Every check build() runs before it writes (preflight, PRE, fit gate); writes nothing."""
    report = Report("build", accepted=spec.accept_warnings)
    _pre_checks(report, spec, fill)
    if report.errors(strict) or spec.is_overlay:
        return report
    doc = open_pdf(spec.template_abspath())
    try:
        _plan(report, spec, fill, doc, list_fields_doc(doc))
    finally:
        doc.close()
    return report


def build(
    spec: FormSpec,
    fill: FillFile,
    out_path: str,
    *,
    strict: bool = False,
    flatten: bool = False,
    render_dir: str | None = None,
) -> BuildResult:
    """spec.md E.build; see the module docstring for the sequence."""
    _refuse_alias(spec, fill, out_path, render_dir)
    report = Report("build", accepted=spec.accept_warnings)
    result = BuildResult(out_path, sidecar_path(out_path), report, False, 0, None)
    _pre_checks(report, spec, fill)
    if report.errors(strict):
        return result
    if spec.is_overlay:
        return _build_overlay(spec, fill, result, strict, render_dir, flatten)

    doc = open_pdf(spec.template_abspath())
    try:
        template_fields = list_fields_doc(doc)
        template_pages = doc.page_count
        resolution, plan = _plan(report, spec, fill, doc, template_fields)
        if report.errors(strict):
            return result
        checkbox_ap = {
            info.xref: doc.xref_get_key(info.xref, "AP")[1]
            for info in template_fields
            if info.type in ("checkbox", "radio") and doc.xref_get_key(info.xref, "AP")[0] == "dict"
        }
        result.fields_written = apply_ops(doc, [w.op for w in plan.writes])
        if prepare_acroform(doc):
            report.add("warn", "W_XFA_DROPPED", "")
        form_bytes = doc.tobytes(garbage=0)
        p = _Paths.for_out(out_path)
        try:
            staged = _stage(
                spec,
                fill,
                p,
                template_fields,
                form_bytes,
                doc,
                flatten,
                checkbox_ap,
                plan,
                template_pages,
            )
            _finish(result, p, staged, strict)
            if result.failed_path:
                return result
        finally:
            _remove(p.tmp, p.tmp_sc)
    finally:
        doc.close()
    if result.written and render_dir:
        mapped = list({r.info.xref: r.info for r in resolution.resolved}.values())
        _render_after_promote(report, out_path, mapped, render_dir)
    return result
