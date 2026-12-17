"""Schedule Assistant CLI

Conventions:
- plan then apply (apply requires --apply; default is dry-run)
- small, dependency-light modules with lazy imports
- YAML IO helpers kept minimal and human-friendly

Initial scope: generate a canonical schedule plan from simple sources
(CSV/XLSX/PDF/website via calendar.importer) and simulate
application (dry-run by default). This provides a stable CLI surface
to extend later with real calendar integrations.
"""

from __future__ import annotations

import argparse
import datetime as _dt
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.assistant import BaseAssistant
from core.auth import OutlookServiceConfig, build_outlook_service_from_args
from core.cli_errors import CLIError, ExitCode
from core.cli_framework import CLIApp
from core.cli_help_text import HELP_START_DATE
from core.cli_output import OutputWriter
from core.date_utils import day_range_to_iso
from core.paths import output_dir
from core.yamlio import dump_config as _dump_yaml
from core.yamlio import load_config as _load_yaml

from ..meta import META
from ..pipeline import (
    ApplyProcessor,
    ApplyProducer,
    ApplyRequest,
    ApplyRequestConsumer,
    ExportScheduleProcessor,
    ExportScheduleProducer,
    ExportScheduleRequest,
    ExportScheduleRequestConsumer,
    PlanProcessor,
    PlanProducer,
    PlanRequest,
    PlanRequestConsumer,
    SyncProcessor,
    SyncProducer,
    SyncRequest,
    SyncRequestConsumer,
    VerifyProcessor,
    VerifyProducer,
    VerifyRequest,
    VerifyRequestConsumer,
    _expand_recurring_occurrences,  # noqa: F401 - re-exported for tests
)


def _read_yaml(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"YAML file not found: {p}")
    data = _load_yaml(str(p)) or {}
    if not isinstance(data, dict):
        raise ValueError("Top-level YAML must be a mapping (dict)")
    return data


def _write_yaml(path: str | Path, data: dict[str, Any]) -> None:
    p = Path(path)
    _dump_yaml(str(p), data)


# Compress command helpers
def _iso_to_date(iso: Any) -> _dt.date:
    """Parse ISO datetime string to date."""
    s = str(iso).replace("Z", "").strip()
    if "T" in s:
        s = s.split("T", 1)[0]
    elif " " in s:
        s = s.split(" ", 1)[0]
    return _dt.date.fromisoformat(s)


def _iso_to_time(iso: Any) -> str:
    """Extract HH:MM time from ISO datetime string."""
    s = str(iso).replace("Z", "").strip()
    t = s
    if "T" in s:
        t = s.split("T", 1)[1]
    elif " " in s:
        t = s.split(" ", 1)[1]
    return t[:5]


def _weekday_code(d: _dt.date) -> str:
    """Get weekday code (MO, TU, etc.) from date."""
    return ["MO", "TU", "WE", "TH", "FR", "SA", "SU"][d.weekday()]


def _group_one_offs(
    one_offs: list[dict[str, Any]],
) -> tuple[dict[tuple, list[_dt.date]], dict[tuple, dict[str, Any]]]:
    """Group one-off events by (subject, start_time, end_time, weekday, location)."""
    groups: dict[tuple, list[_dt.date]] = {}
    meta: dict[tuple, dict[str, Any]] = {}
    for ev in one_offs:
        subj = (ev.get("subject") or "").strip()
        st = str(ev.get("start") or "")
        en = str(ev.get("end") or "")
        if not subj or not st or not en:
            continue
        d = _iso_to_date(st)
        key = (
            subj,
            _iso_to_time(st),
            _iso_to_time(en),
            _weekday_code(d),
            (ev.get("location") or "").strip(),
        )
        groups.setdefault(key, []).append(d)
        if key not in meta:
            meta[key] = {"calendar": ev.get("calendar"), "subject": subj, "location": key[4]}
    return groups, meta


def _compute_exdates(
    dates_sorted: list[_dt.date], start_date: _dt.date, end_date: _dt.date
) -> list[str]:
    """Compute exclusion dates for weekly series."""
    exdates: list[str] = []
    cur = start_date
    while cur <= end_date:
        if cur not in dates_sorted:
            exdates.append(cur.isoformat())
        cur = cur + _dt.timedelta(days=7)
    return exdates


@dataclass
class EventParams:
    """Common parameters for building calendar events."""

    subject: str
    start_time: str
    end_time: str
    location: str = ""
    calendar: str | None = None


@dataclass
class SeriesParams(EventParams):
    """Parameters for building a recurring series event."""

    day_of_week: str = ""
    start_date: _dt.date | None = None
    end_date: _dt.date | None = None
    exdates: list[str] | None = None


def _build_one_off_event(params: EventParams, d: _dt.date) -> dict[str, Any]:
    """Build a one-off event dict."""
    ev: dict[str, Any] = {
        "subject": params.subject,
        "start": f"{d.isoformat()}T{params.start_time}",
        "end": f"{d.isoformat()}T{params.end_time}",
    }
    if params.location:
        ev["location"] = params.location
    if params.calendar:
        ev["calendar"] = params.calendar
    return ev


def _build_series_event(params: SeriesParams) -> dict[str, Any]:
    """Build a recurring series event dict."""
    ev: dict[str, Any] = {
        "subject": params.subject,
        "repeat": "weekly",
        "byday": [params.day_of_week],
        "start_time": params.start_time,
        "end_time": params.end_time,
        "range": {
            "start_date": params.start_date.isoformat() if params.start_date else "",
            "until": params.end_date.isoformat() if params.end_date else "",
        },
    }
    if params.location:
        ev["location"] = params.location
    if params.exdates:
        ev["exdates"] = params.exdates
    if params.calendar:
        ev["calendar"] = params.calendar
    return ev


def _compress_events(
    groups: dict[tuple, list[_dt.date]],
    meta: dict[tuple, dict[str, Any]],
    min_occur: int,
    override_cal: str | None,
) -> list[dict[str, Any]]:
    """Compress grouped events into series or keep as one-offs."""
    out_events: list[dict[str, Any]] = []
    for key, dates in groups.items():
        subj, st_time, en_time, dow, loc = key
        dates_sorted = sorted(set(dates))
        cal = override_cal or meta[key].get("calendar")

        if len(dates_sorted) < min_occur:
            ep = EventParams(
                subject=subj, start_time=st_time, end_time=en_time, location=loc, calendar=cal
            )
            for d in dates_sorted:
                out_events.append(_build_one_off_event(ep, d))
        else:
            start_date, end_date = dates_sorted[0], dates_sorted[-1]
            exdates = _compute_exdates(dates_sorted, start_date, end_date)
            out_events.append(
                _build_series_event(
                    SeriesParams(
                        subject=subj,
                        start_time=st_time,
                        end_time=en_time,
                        location=loc,
                        calendar=cal,
                        day_of_week=dow,
                        start_date=start_date,
                        end_date=end_date,
                        exdates=exdates,
                    )
                )
            )
    return out_events


def _compress_sort_key(e: dict[str, Any]) -> tuple:
    """Sort key for compressed events."""
    subj = e.get("subject") or ""
    if e.get("repeat"):
        dow = (e.get("byday") or [""])[0]
        sd = (e.get("range") or {}).get("start_date") or ""
        tm = e.get("start_time") or ""
        return (subj, dow, sd, tm)
    return (subj, "", e.get("start") or "", "")


# Create the CLI app
app = CLIApp(
    "schedule-assistant",
    "Schedule Assistant CLI for calendar plan generation and application.",
    add_common_args=True,
)

# Create assistant for agentic support
assistant = BaseAssistant(META.app_id, META.agentic_fallback)


def _emit_agentic(fmt: str, compact: bool) -> int:
    # `..agentic`, not `.agentic`: this module is schedule.cli.main, so a
    # single dot resolves to schedule.cli.agentic, which does not exist. The
    # resulting ModuleNotFoundError was swallowed by maybe_emit_agentic's
    # except-Exception fallback, which printed the two-line banner instead --
    # so `./bin/schedule --agentic` emitted 79 bytes while the real capsule
    # (1602 bytes, with CLI Tree and Flow Map) was never reached.
    from ..agentic import emit_agentic_context

    return emit_agentic_context(fmt, compact)


@app.command("plan", help="Generate a canonical schedule plan from sources")
@app.argument(
    "--source",
    action="append",
    default=[],
    help="Source path/URL (repeatable); supports CSV/XLSX/PDF/website",
)
@app.argument(
    "--kind",
    choices=["auto", "csv", "xlsx", "pdf", "website"],
    default="auto",
    help="Force parser kind (default auto)",
)
@app.argument("--out", default=None, help="Output YAML path (default: schedule data dir)")
def cmd_plan(args: argparse.Namespace) -> int:
    out_path = Path(getattr(args, "out", None) or output_dir("schedule") / "schedule.plan.yaml")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sources = getattr(args, "source", []) or []
    request = PlanRequest(sources=sources, kind=getattr(args, "kind", None), out_path=out_path)
    envelope = PlanProcessor().process(PlanRequestConsumer(request).consume())
    PlanProducer().produce(envelope)
    if envelope.ok():
        return 0
    return int((envelope.diagnostics or {}).get("code", 2))


def _build_outlook_service_from_args(args: argparse.Namespace):
    """Construct an OutlookService instance via shared auth helpers."""
    _writer = OutputWriter()
    try:
        return build_outlook_service_from_args(args)
    except RuntimeError as exc:
        _writer.print_error(str(exc))
        return None
    except (ImportError, OSError, ValueError) as exc:  # nosec B110 - surface provider init failures to caller
        _writer.print_error(f"Outlook provider unavailable: {exc}")
        return None


@app.command("verify", help="Verify a schedule plan against Outlook calendar within a window")
@app.argument("--plan", required=True, help="Plan YAML path")
@app.argument("--calendar", required=True, help="Target calendar name")
@app.argument("--from", dest="from_date", required=True, help="Start date (YYYY-MM-DD)")
@app.argument("--to", dest="to_date", required=True, help="End date (YYYY-MM-DD)")
@app.argument(
    "--match",
    choices=["subject", "subject-time"],
    default="subject",
    help="Verification mode (default subject)",
)
@app.argument("--client-id", help="Outlook client ID")
@app.argument("--tenant", help="Azure tenant (default consumers)")
@app.argument("--token", help="Path to Outlook token cache")
def cmd_verify(args: argparse.Namespace) -> int:
    auth = OutlookServiceConfig(
        profile=getattr(args, "profile", None),
        client_id=getattr(args, "client_id", None),
        tenant=getattr(args, "tenant", None),
        token_path=getattr(args, "token", None),
    )
    request = VerifyRequest(
        plan_path=Path(args.plan),
        calendar=getattr(args, "calendar", None),
        from_date=getattr(args, "from_date", None),
        to_date=getattr(args, "to_date", None),
        match=getattr(args, "match", "subject"),
        auth=auth,
    )
    envelope = VerifyProcessor().process(VerifyRequestConsumer(request).consume())
    VerifyProducer().produce(envelope)
    if envelope.ok():
        return 0
    return int((envelope.diagnostics or {}).get("code", 2))


@app.command(
    "sync",
    help="Create missing items from plan; optionally delete extraneous one-offs (dry-run by default)",
)
@app.argument("--plan", required=True, help="Plan YAML path")
@app.argument("--calendar", required=True, help="Target calendar name")
@app.argument("--from", dest="from_date", required=True, help="Start date (YYYY-MM-DD)")
@app.argument("--to", dest="to_date", required=True, help="End date (YYYY-MM-DD)")
@app.argument(
    "--match",
    choices=["subject", "subject-time"],
    default="subject-time",
    help="Matching mode for sync (default subject-time)",
)
@app.argument(
    "--delete-missing",
    action="store_true",
    help="Delete calendar items not present in plan (respects --match)",
)
@app.argument(
    "--delete-unplanned-series",
    action="store_true",
    help="Also delete entire recurring series with no matching occurrences in window",
)
@app.argument("--apply", action="store_true", help="Perform changes (omit for dry-run)")
@app.argument("--client-id", help="Outlook client ID")
@app.argument("--tenant", help="Azure tenant (default consumers)")
@app.argument("--token", help="Path to Outlook token cache")
def cmd_sync(args: argparse.Namespace) -> int:
    auth = OutlookServiceConfig(
        profile=getattr(args, "profile", None),
        client_id=getattr(args, "client_id", None),
        tenant=getattr(args, "tenant", None),
        token_path=getattr(args, "token", None),
    )
    request = SyncRequest(
        plan_path=Path(args.plan),
        calendar=getattr(args, "calendar", None),
        from_date=getattr(args, "from_date", None),
        to_date=getattr(args, "to_date", None),
        match=getattr(args, "match", "subject-time"),
        delete_missing=bool(getattr(args, "delete_missing", False)),
        delete_unplanned_series=bool(getattr(args, "delete_unplanned_series", False)),
        apply=bool(getattr(args, "apply", False)),
        auth=auth,
    )
    envelope = SyncProcessor().process(SyncRequestConsumer(request).consume())
    SyncProducer().produce(envelope)
    if envelope.ok():
        return 0
    return int((envelope.diagnostics or {}).get("code", 2))


@app.command("export", help="Export Outlook calendar events to a plan YAML (one-offs for backup)")
@app.argument("--calendar", required=True, help="Outlook calendar name (e.g., 'Activities')")
@app.argument("--from", dest="from_date", required=True, help=HELP_START_DATE)
@app.argument("--to", dest="to_date", required=True, help="End date YYYY-MM-DD")
@app.argument(
    "--out", required=True, help="Output YAML path (e.g., config/calendar/activities.yaml)"
)
@app.argument("--client-id", help="Outlook client ID")
@app.argument("--tenant", help="Azure tenant (default consumers)")
@app.argument("--token", help="Path to Outlook token cache")
def cmd_export(args: argparse.Namespace) -> int:
    """Export Outlook calendar events to plan YAML."""

    # Validate service
    svc = _build_outlook_service_from_args(args)
    if not svc:
        raise CLIError("Outlook service unavailable; check credentials.", ExitCode.AUTH_ERROR)

    # Validate calendar name
    cal_name = getattr(args, "calendar", None)
    if not cal_name:
        raise CLIError("--calendar is required", ExitCode.USAGE)

    # Parse and validate date range
    try:
        start_iso, end_iso = day_range_to_iso(args.from_date, args.to_date)
    except ValueError as exc:
        raise CLIError(str(exc), ExitCode.USAGE) from exc

    out_path = Path(args.out)
    request = ExportScheduleRequest(
        service=svc,
        cal_name=cal_name,
        start_iso=start_iso,
        end_iso=end_iso,
        out_path=out_path,
    )
    envelope = ExportScheduleProcessor().process(ExportScheduleRequestConsumer(request).consume())
    ExportScheduleProducer().produce(envelope)
    if envelope.ok():
        return 0
    return int((envelope.diagnostics or {}).get("code", ExitCode.ERROR))


@app.command("compress", help="Infer recurring weekly series from one-off plan events")
@app.argument(
    "--in", dest="in_path", required=True, help="Input plan YAML with one-offs (events: [])"
)
@app.argument("--out", required=True, help="Output compressed plan YAML")
@app.argument("--calendar", help="Calendar name to set on series (optional)")
@app.argument(
    "--min-occur", type=int, default=2, help="Minimum occurrences to form a series (default 2)"
)
def cmd_compress(args: argparse.Namespace) -> int:
    _writer = OutputWriter()
    inp = Path(args.in_path)
    if not inp.exists():
        _writer.print_error(f"Input not found: {inp}")
        return ExitCode.NOT_FOUND

    data = _read_yaml(inp)
    items = data.get("events") or []
    if not isinstance(items, list):
        _writer.print_error("Invalid input: events must be a list")
        return ExitCode.ERROR

    # Filter to one-offs only (events with start and end)
    one_offs = [ev for ev in items if ev.get("start") and ev.get("end")]
    if not one_offs:
        _writer.print("No one-off events found to compress.")
        return ExitCode.SUCCESS

    # Group and compress
    groups, meta = _group_one_offs(one_offs)
    min_occur = max(1, int(getattr(args, "min_occur", 2)))
    override_cal = getattr(args, "calendar", None)
    out_events = _compress_events(groups, meta, min_occur, override_cal)
    out_events.sort(key=_compress_sort_key)

    # Write output
    _write_yaml(Path(args.out), {"events": out_events})
    total_input = sum(len(v) for v in groups.values())
    _writer.print(f"Compressed {total_input} one-offs into {len(out_events)} entries → {args.out}")
    return ExitCode.SUCCESS


@app.command("apply", help="Apply a schedule plan (dry-run by default)")
@app.argument("--plan", "--config", dest="plan", help="Plan YAML path")
@app.argument("--calendar", help="Target calendar name (optional)")
@app.argument("--provider", choices=["outlook", "gmail"], help="Provider (default outlook)")
@app.argument("--apply", action="store_true", help="Perform changes (omit for dry-run)")
@app.argument("--client-id", help="Outlook client ID")
@app.argument("--tenant", help="Azure tenant (default consumers)")
@app.argument("--token", help="Path to Outlook token cache")
def cmd_apply(args: argparse.Namespace) -> int:
    plan_value = getattr(args, "plan", None)
    if not plan_value:
        raise CLIError("Missing --plan PATH", ExitCode.USAGE)
    auth = OutlookServiceConfig(
        profile=getattr(args, "profile", None),
        client_id=getattr(args, "client_id", None),
        tenant=getattr(args, "tenant", None),
        token_path=getattr(args, "token", None),
    )
    request = ApplyRequest(
        plan_path=Path(plan_value),
        calendar=getattr(args, "calendar", None),
        provider=getattr(args, "provider", None) or "outlook",
        apply=bool(getattr(args, "apply", False)),
        auth=auth,
    )
    envelope = ApplyProcessor().process(ApplyRequestConsumer(request).consume())
    ApplyProducer().produce(envelope)
    if envelope.ok():
        return 0
    return int((envelope.diagnostics or {}).get("code", 2))


def main(argv: list[str] | None = None) -> int:
    """Run the CLI."""
    return app.run_with_assistant(
        assistant=assistant,
        emit_func=_emit_agentic,
        argv=argv,
    )


if __name__ == "__main__":
    raise SystemExit(main())
