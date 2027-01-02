"""WhatsApp pipeline primitives built on shared core scaffolding."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.cli_output import (
    OutputFormat,
    OutputWriter,
    emit_one,
    emit_rows,
    normalize_for_output,
)
from core.pipeline import BaseProducer, RequestConsumer, SafeProcessor

from .attachments import (
    ALL_REFUSED_NOTE,
    ATTACHMENT_HEADERS,
    EXTRACT_HEADERS,
    AttachmentsOutcome,
    AttachmentsRequest,
    all_media_refused,
    run_attachments,
)
from .export import ExportRequest, ExportResult, run_export
from .search import MessageQuery, MessageRow, format_rows_json, format_rows_text, search_messages
from .summarize import SummarizeOutcome, SummarizeRequest, run_summarize
from .threads import THREAD_HEADERS, ThreadRow, run_threads


@dataclass
class SearchRequest:
    """Search parameters for WhatsApp message lookup."""

    db_path: str | None = None
    contains: list[str] | None = None
    match_all: bool = False
    contact: str | None = None
    from_me: bool | None = None
    since_days: int | None = None
    limit: int = 50
    output_format: OutputFormat = OutputFormat.TEXT


# Type alias for backward compatibility
SearchRequestConsumer = RequestConsumer[SearchRequest]


@dataclass
class SearchResult:
    """Container for search results and output preferences."""

    rows: list[MessageRow]
    output_format: OutputFormat = OutputFormat.TEXT


class SearchProcessor(SafeProcessor[SearchRequest, SearchResult]):
    """Execute WhatsApp search with automatic error handling."""

    def _process_safe(self, payload: SearchRequest) -> SearchResult:
        rows = search_messages(
            db_path=payload.db_path,
            query=MessageQuery(
                contains=payload.contains,
                match_all=payload.match_all,
                contact=payload.contact,
                from_me=payload.from_me,
                since_days=payload.since_days,
                limit=payload.limit,
            ),
        )
        return SearchResult(rows=rows, output_format=payload.output_format)


class SearchProducer(BaseProducer):
    """Output search results to stdout (text or JSON)."""

    def __init__(self, writer: OutputWriter | None = None) -> None:
        super().__init__()
        self._writer = writer or OutputWriter()

    def _produce_success(self, payload: SearchResult, diagnostics: dict[str, Any] | None) -> None:
        if payload.output_format == OutputFormat.JSON:
            self._writer.print(format_rows_json(payload.rows))
        else:
            self._writer.print(format_rows_text(payload.rows))


def _format_name(fmt: OutputFormat | str) -> str:
    """Return the plain format string (csv is not an OutputFormat member)."""
    return fmt.value if isinstance(fmt, OutputFormat) else fmt


@dataclass(frozen=True)
class ListThreadsRequest:
    """Parameters for listing chats."""

    db_path: str | None = None
    limit: int = 50
    output_format: OutputFormat | str = OutputFormat.JSON


@dataclass(frozen=True)
class ListThreadsResult:
    """Chat rows and output preference."""

    rows: list[ThreadRow]
    output_format: OutputFormat | str = OutputFormat.JSON


class ListThreadsProcessor(SafeProcessor[ListThreadsRequest, ListThreadsResult]):
    """List chats with automatic error handling."""

    def _process_safe(self, payload: ListThreadsRequest) -> ListThreadsResult:
        rows = run_threads(payload.db_path, limit=payload.limit)
        return ListThreadsResult(rows=rows, output_format=payload.output_format)


class ListThreadsProducer(BaseProducer):
    """Emit chat rows."""

    def _produce_success(
        self, payload: ListThreadsResult, diagnostics: dict[str, Any] | None
    ) -> None:
        emit_rows(
            payload.rows,
            _format_name(payload.output_format),
            headers=THREAD_HEADERS,
            empty_msg="No chats.",
            structured_empty=True,
            writer=self._writer,
            csv_safe=True,
        )


class ExportChatProcessor(SafeProcessor[ExportRequest, ExportResult]):
    """Export one chat with automatic error handling."""

    def _process_safe(self, payload: ExportRequest) -> ExportResult:
        return run_export(payload)


class ExportChatProducer(BaseProducer):
    """Emit the export result as JSON."""

    def _produce_success(self, payload: ExportResult, diagnostics: dict[str, Any] | None) -> None:
        if payload.truncated:
            self._writer.print_warning(
                f"export truncated at {payload.messages} messages; raise --limit"
            )
        emit_one(payload, "json", writer=self._writer)


@dataclass(frozen=True)
class ListAttachmentsRequest:
    """Wraps an attachments request."""

    request: AttachmentsRequest
    output_format: OutputFormat | str = OutputFormat.JSON


@dataclass(frozen=True)
class ListAttachmentsResult:
    """Attachment outcome and output preference."""

    outcome: AttachmentsOutcome
    output_format: OutputFormat | str = OutputFormat.JSON


class ListAttachmentsProcessor(SafeProcessor[ListAttachmentsRequest, ListAttachmentsResult]):
    """List (and optionally copy) attachments with automatic error handling."""

    def _process_safe(self, payload: ListAttachmentsRequest) -> ListAttachmentsResult:
        outcome = run_attachments(payload.request)
        return ListAttachmentsResult(outcome=outcome, output_format=payload.output_format)


class ListAttachmentsProducer(BaseProducer):
    """Emit attachment rows; with an extraction plan, one document per format.

    Without ``--extract-to``: the attachment rows. With it: json/yaml emit one
    mapping ``{"attachments": [...], "extraction": [...]}``; csv emits only the
    extraction rows (they carry ``message_id`` for joining); table prints both.
    """

    def _produce_success(
        self, payload: ListAttachmentsResult, diagnostics: dict[str, Any] | None
    ) -> None:
        fmt = _format_name(payload.output_format)
        outcome = payload.outcome
        if outcome.truncated:
            self._writer.print_warning(
                f"attachments truncated at {len(outcome.rows)} rows; raise --limit"
            )
        if all_media_refused(outcome.rows):
            self._writer.print(ALL_REFUSED_NOTE, file=self._writer.config.error_stream)
        rows = list(outcome.rows)
        if outcome.extraction is None:
            self._emit_attachments(rows, fmt)
            return
        extraction = list(outcome.extraction)
        if fmt in ("json", "yaml"):
            self._note_empty(rows, extraction)
            emit_one(
                {
                    "attachments": normalize_for_output(rows),
                    "extraction": normalize_for_output(extraction),
                },
                fmt,
                writer=self._writer,
            )
            return
        if fmt != "csv":
            self._emit_attachments(rows, fmt)
        self._emit_extraction(extraction, fmt)

    def _note_empty(self, rows: list[Any], extraction: list[Any]) -> None:
        if not rows:
            self._writer.print("No attachments.", file=self._writer.config.error_stream)
        if not extraction:
            self._writer.print("Nothing to extract.", file=self._writer.config.error_stream)

    def _emit_attachments(self, rows: list[Any], fmt: str) -> None:
        emit_rows(
            rows,
            fmt,
            headers=ATTACHMENT_HEADERS,
            empty_msg="No attachments.",
            structured_empty=True,
            writer=self._writer,
            csv_safe=True,
        )

    def _emit_extraction(self, extraction: list[Any], fmt: str) -> None:
        emit_rows(
            extraction,
            fmt,
            headers=EXTRACT_HEADERS,
            empty_msg="Nothing to extract.",
            structured_empty=True,
            writer=self._writer,
            csv_safe=True,
        )


@dataclass(frozen=True)
class SummarizeChatRequest:
    """Wraps a summarize request."""

    request: SummarizeRequest
    output_format: OutputFormat | str = OutputFormat.JSON


@dataclass(frozen=True)
class SummarizeChatResult:
    """Summarize outcome and output preference."""

    outcome: SummarizeOutcome
    output_format: OutputFormat | str = OutputFormat.JSON


class SummarizeChatProcessor(SafeProcessor[SummarizeChatRequest, SummarizeChatResult]):
    """Summarize one chat with automatic error handling."""

    def _process_safe(self, payload: SummarizeChatRequest) -> SummarizeChatResult:
        outcome = run_summarize(payload.request)
        return SummarizeChatResult(outcome=outcome, output_format=payload.output_format)


class SummarizeChatProducer(BaseProducer):
    """Emit the summarize outcome."""

    def _produce_success(
        self, payload: SummarizeChatResult, diagnostics: dict[str, Any] | None
    ) -> None:
        emit_one(payload.outcome, _format_name(payload.output_format), writer=self._writer)
