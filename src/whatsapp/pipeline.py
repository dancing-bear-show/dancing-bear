"""WhatsApp pipeline primitives built on shared core scaffolding."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Any

from core.cli_output import OutputFormat, OutputWriter, emit_one, emit_rows
from core.pipeline import BaseProducer, RequestConsumer, SafeProcessor

from .attachments import (
    ATTACHMENT_HEADERS,
    EXTRACT_HEADERS,
    AttachmentsOutcome,
    AttachmentsRequest,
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


@dataclass
class ListThreadsRequest:
    """Parameters for listing chats."""

    db_path: str | None = None
    limit: int = 50
    output_format: OutputFormat | str = OutputFormat.JSON


@dataclass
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

    def __init__(self, writer: OutputWriter | None = None) -> None:
        super().__init__(writer)

    def _produce_success(
        self, payload: ListThreadsResult, diagnostics: dict[str, Any] | None
    ) -> None:
        emit_rows(
            payload.rows,
            _format_name(payload.output_format),
            headers=THREAD_HEADERS,
            empty_msg="No chats.",
            structured_empty=True,
        )


@dataclass
class ExportChatRequest:
    """Wraps an export request."""

    request: ExportRequest


class ExportChatProcessor(SafeProcessor[ExportChatRequest, ExportResult]):
    """Export one chat with automatic error handling."""

    def _process_safe(self, payload: ExportChatRequest) -> ExportResult:
        return run_export(payload.request)


class ExportChatProducer(BaseProducer):
    """Emit the export result as JSON."""

    def __init__(self, writer: OutputWriter | None = None) -> None:
        super().__init__(writer)

    def _produce_success(self, payload: ExportResult, diagnostics: dict[str, Any] | None) -> None:
        if payload.truncated:
            print(
                f"Warning: export truncated at {payload.messages} messages; raise --limit",
                file=sys.stderr,
            )
        emit_one(payload, "json")


@dataclass
class ListAttachmentsRequest:
    """Wraps an attachments request."""

    request: AttachmentsRequest
    output_format: OutputFormat | str = OutputFormat.JSON


@dataclass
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
    """Emit attachment rows, then extraction rows when planned or applied."""

    def __init__(self, writer: OutputWriter | None = None) -> None:
        super().__init__(writer)

    def _produce_success(
        self, payload: ListAttachmentsResult, diagnostics: dict[str, Any] | None
    ) -> None:
        fmt = _format_name(payload.output_format)
        outcome = payload.outcome
        emit_rows(
            list(outcome.rows),
            fmt,
            headers=ATTACHMENT_HEADERS,
            empty_msg="No attachments.",
            structured_empty=True,
        )
        if outcome.extraction is not None:
            emit_rows(
                list(outcome.extraction),
                fmt,
                headers=EXTRACT_HEADERS,
                empty_msg="Nothing to extract.",
                structured_empty=True,
            )


@dataclass
class SummarizeChatRequest:
    """Wraps a summarize request."""

    request: SummarizeRequest
    output_format: OutputFormat | str = OutputFormat.JSON


@dataclass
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

    def __init__(self, writer: OutputWriter | None = None) -> None:
        super().__init__(writer)

    def _produce_success(
        self, payload: SummarizeChatResult, diagnostics: dict[str, Any] | None
    ) -> None:
        emit_one(payload.outcome, _format_name(payload.output_format))
