"""WhatsApp CLI.

Read-only helpers to search, list, export, extract attachments from and
summarize chats in the local macOS WhatsApp database (ChatStorage.sqlite).
Nothing is sent over the network except by ``summarize``: its worker job posts the
transcript to the Ollama host in ``$QWEN_OLLAMA_HOST`` (local by default; ``--no-llm``
sends nothing). ``attachments`` copies only with ``--extract-to`` plus
``--apply``; ``export`` writes one local create-only file and ``summarize`` enqueues
one local job unless ``--dry-run`` is given.
"""

from __future__ import annotations

import argparse
import sys
from functools import lru_cache
from typing import Any

from core.assistant import BaseAssistant
from core.cli_errors import CLIError, ExitCode, UsageError
from core.cli_framework import CLIApp
from core.cli_output import OutputFormat
from core.pipeline import ResultEnvelope

from ..attachments import DEFAULT_ATTACHMENT_LIMIT, AttachmentsRequest
from ..export import DEFAULT_EXPORT_LIMIT, EXPORT_FORMATS, ExportRequest
from ..meta import META
from ..pipeline import (
    ExportChatProcessor,
    ExportChatProducer,
    ListAttachmentsProcessor,
    ListAttachmentsProducer,
    ListAttachmentsRequest,
    ListThreadsProcessor,
    ListThreadsProducer,
    ListThreadsRequest,
    SearchProcessor,
    SearchProducer,
    SearchRequest,
    SearchRequestConsumer,
    SummarizeChatProcessor,
    SummarizeChatProducer,
    SummarizeChatRequest,
)
from ..search import default_db_path
from ..summarize import DEFAULT_MAX_MESSAGES, SummarizeRequest
from ..timewindow import TimeWindow, parse_time_window

assistant = BaseAssistant(META.app_id, META.agentic_fallback)

app = CLIApp(
    "whatsapp",
    "WhatsApp Assistant CLI (local-only)",
    add_common_args=False,  # We use our own args pattern
)


@lru_cache(maxsize=1)
def _lazy_agentic():
    from .. import agentic as _agentic

    return _agentic.emit_agentic_context


# Note: @argument decorators must come BEFORE @command (decorators apply bottom-up)
@app.command("search", help="Search local WhatsApp ChatStorage.sqlite for text matches")
@app.argument("--db", help="Path to ChatStorage.sqlite (defaults to macOS group container)")
@app.argument(
    "--contains",
    action="append",
    default=[],
    help="Text to search for (repeatable; case-insensitive)",
)
@app.argument(
    "--any",
    dest="match_any",
    action="store_true",
    help="Match ANY of the --contains terms (default)",
)
@app.argument(
    "--all", dest="match_all", action="store_true", help="Match ALL of the --contains terms"
)
@app.argument(
    "--contact", help="Filter by contact display name (substring match, case-insensitive)"
)
@app.argument("--from-me", dest="from_me", action="store_true", help="Only messages sent by me")
@app.argument(
    "--from-them",
    dest="from_them",
    action="store_true",
    help="Only messages received (not from me)",
)
@app.argument("--since-days", type=int, help="Restrict to messages in the last N days")
@app.argument("--limit", type=int, default=50, help="Max rows to return (default 50)")
@app.argument("--json", action="store_true", help="Output JSON instead of text table")
def cmd_search(args) -> int:
    """Execute the search command."""
    # Handle mutual exclusivity of --from-me and --from-them
    if getattr(args, "from_me", False) and getattr(args, "from_them", False):
        print("Error: --from-me and --from-them are mutually exclusive", file=sys.stderr)
        return 1

    # Determine from_me filter
    from_me_filter: bool | None = None
    if getattr(args, "from_me", False):
        from_me_filter = True
    elif getattr(args, "from_them", False):
        from_me_filter = False

    fmt = OutputFormat.JSON if getattr(args, "json", False) else OutputFormat.TEXT
    request = SearchRequest(
        db_path=getattr(args, "db", None),
        contains=getattr(args, "contains", None) or [],
        match_all=bool(getattr(args, "match_all", False) and not getattr(args, "match_any", False)),
        contact=getattr(args, "contact", None),
        from_me=from_me_filter,
        since_days=getattr(args, "since_days", None),
        limit=max(1, int(getattr(args, "limit", 50) or 50)),
        output_format=fmt,
    )

    envelope = SearchProcessor().process(SearchRequestConsumer(request).consume())
    SearchProducer().produce(envelope)

    if envelope.ok():
        return 0
    # Handle errors from envelope
    diag = envelope.diagnostics or {}
    error_msg = diag.get("message", "Unknown error")
    print(error_msg, file=sys.stderr)
    # Provide helpful hint for FileNotFoundError
    if "not found" in error_msg.lower() or "no such file" in error_msg.lower():
        print(
            "Hint: use --db to specify the path. Default macOS path is:",
            default_db_path(),
            file=sys.stderr,
        )
    return 1


_TABLE_FORMATS = ["json", "table", "csv", "yaml"]


def _window_from_args(args: argparse.Namespace, *, require_since: bool) -> TimeWindow:
    """Parse --since/--until into a UTC window; echo the resolved bounds on stderr."""
    window = parse_time_window(
        getattr(args, "since", None),
        getattr(args, "until", None),
        require_since=require_since,
    )
    print(f"window: {window.since_iso or '-'} .. {window.until_iso or '-'} (UTC)", file=sys.stderr)
    return window


def positive_int(raw: str) -> int:
    """argparse ``type=``: an integer >= 1, else a usage error (exit 2)."""
    try:
        value = int(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {raw!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return value


def _run_pipeline(processor: Any, producer: Any, request: Any) -> ResultEnvelope:
    """Process then produce; re-raise a failed envelope as CLIError so CLIApp maps its exit code."""
    envelope = processor.process(request)
    if not envelope.ok():
        diag = envelope.diagnostics or {}
        raise CLIError(
            str(diag.get("message") or "Unknown error"),
            ExitCode(int(diag.get("code", ExitCode.ERROR))),
        )
    producer.produce(envelope)
    return envelope


@app.command("threads", help="List chats with message counts and last activity (UTC)")
@app.argument("--db", help="Path to ChatStorage.sqlite (defaults to macOS group container)")
@app.argument("--limit", type=positive_int, default=50, help="Max chats (default 50)")
@app.argument("--format", choices=_TABLE_FORMATS, default="json", help="Output format")
def cmd_threads(args: argparse.Namespace) -> int:
    """List chats."""
    request = ListThreadsRequest(
        db_path=getattr(args, "db", None),
        limit=getattr(args, "limit", 50),
        output_format=args.format,
    )
    _run_pipeline(ListThreadsProcessor(), ListThreadsProducer(), request)
    return 0


@app.command("export", help="Export one chat to md/json/csv under the output dir")
@app.argument("--db", help="Path to ChatStorage.sqlite (defaults to macOS group container)")
@app.argument("--chat", required=True, help="Chat id or name (substring, case-insensitive)")
@app.argument("--since", help="UTC start: ISO date/datetime or relative 7d/12h/2w")
@app.argument("--until", help="UTC end (exclusive): ISO date/datetime or relative")
@app.argument("--format", choices=list(EXPORT_FORMATS), default="md", help="Export file format")
@app.argument("--out-dir", dest="out_dir", help="Output base dir (default: data home)")
@app.argument(
    "--limit",
    type=positive_int,
    default=DEFAULT_EXPORT_LIMIT,
    help="Max messages (default 100000)",
)
@app.argument("--overwrite", action="store_true", help="Replace an existing export file")
@app.argument("--dry-run", dest="dry_run", action="store_true", help="Plan only; write nothing")
def cmd_export(args: argparse.Namespace) -> int:
    """Export a chat."""
    request = ExportRequest(
        chat=args.chat,
        window=_window_from_args(args, require_since=False),
        fmt=args.format,
        db_path=getattr(args, "db", None),
        out_dir=getattr(args, "out_dir", None),
        limit=getattr(args, "limit", DEFAULT_EXPORT_LIMIT),
        overwrite=bool(getattr(args, "overwrite", False)),
        dry_run=bool(getattr(args, "dry_run", False)),
    )
    _run_pipeline(ExportChatProcessor(), ExportChatProducer(), request)
    return 0


@app.command("attachments", help="List chat media; plan or apply a copy-only extraction")
@app.argument("--db", help="Path to ChatStorage.sqlite (defaults to macOS group container)")
@app.argument("--chat", required=True, help="Chat id or name (substring, case-insensitive)")
@app.argument(
    "--since",
    required=True,
    help="UTC start (required): ISO date/datetime or relative 7d/12h/2w",
)
@app.argument("--until", help="UTC end (exclusive): ISO date/datetime or relative")
@app.argument(
    "--media-root", dest="media_root", help="WhatsApp media root (default: Message/ beside the DB)"
)
@app.argument(
    "--extract-to", dest="extract_to", help="Plan copying media into DIR (outside media root)"
)
@app.argument("--apply", action="store_true", help="Perform the copy planned by --extract-to")
@app.argument(
    "--limit", type=positive_int, default=DEFAULT_ATTACHMENT_LIMIT, help="Max rows (default 500)"
)
@app.argument("--format", choices=_TABLE_FORMATS, default="json", help="Output format")
def cmd_attachments(args: argparse.Namespace) -> int:
    """List attachments and optionally copy them."""
    if getattr(args, "apply", False) and not getattr(args, "extract_to", None):
        raise UsageError("--apply requires --extract-to")
    request = AttachmentsRequest(
        chat=args.chat,
        window=_window_from_args(args, require_since=True),
        db_path=getattr(args, "db", None),
        media_root=getattr(args, "media_root", None),
        extract_to=getattr(args, "extract_to", None),
        apply=bool(getattr(args, "apply", False)),
        limit=getattr(args, "limit", DEFAULT_ATTACHMENT_LIMIT),
    )
    envelope = _run_pipeline(
        ListAttachmentsProcessor(),
        ListAttachmentsProducer(),
        ListAttachmentsRequest(request, output_format=args.format),
    )
    extraction = envelope.unwrap().outcome.extraction or ()
    return 1 if any(row.status == "failed" for row in extraction) else 0


@app.command("summarize", help="Chat stats; queue an Ollama summary job unless --no-llm")
@app.argument("--db", help="Path to ChatStorage.sqlite (defaults to macOS group container)")
@app.argument("--chat", required=True, help="Chat id or name (substring, case-insensitive)")
@app.argument(
    "--since",
    required=True,
    help="UTC start (required): ISO date/datetime or relative 7d/12h/2w",
)
@app.argument("--until", help="UTC end (exclusive): ISO date/datetime or relative")
@app.argument("--model", help="Ollama model tag (default: worker default)")
@app.argument("--no-llm", dest="no_llm", action="store_true", help="Stats only; skip the LLM")
@app.argument("--dry-run", dest="dry_run", action="store_true", help="Plan only; enqueue nothing")
@app.argument(
    "--max-messages",
    dest="max_messages",
    type=positive_int,
    default=DEFAULT_MAX_MESSAGES,
    help="Max messages in the prompt (default 2000)",
)
@app.argument("--format", choices=["json", "yaml"], default="json", help="Output format")
def cmd_summarize(args: argparse.Namespace) -> int:
    """Summarize a chat."""
    request = SummarizeRequest(
        chat=args.chat,
        window=_window_from_args(args, require_since=True),
        db_path=getattr(args, "db", None),
        model=getattr(args, "model", None),
        no_llm=bool(getattr(args, "no_llm", False)),
        dry_run=bool(getattr(args, "dry_run", False)),
        max_messages=getattr(args, "max_messages", DEFAULT_MAX_MESSAGES),
    )
    _run_pipeline(
        SummarizeChatProcessor(),
        SummarizeChatProducer(),
        SummarizeChatRequest(request, output_format=args.format),
    )
    return 0


def _install_output_masking() -> None:
    """Install output masking for secret shielding."""
    from core.secrets import install_output_masking_from_env

    install_output_masking_from_env()


def main(argv: list[str] | None = None) -> int:
    """Main entry point for the WhatsApp CLI."""
    return app.run_with_assistant(
        assistant=assistant,
        emit_func=lambda fmt, compact: _lazy_agentic()(fmt, compact),
        argv=argv,
        pre_run_hook=_install_output_masking,
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
