"""CLI output formatting utilities.

Provides consistent output formatting across all assistant CLIs.
Supports JSON, YAML, and table formats.
"""

from __future__ import annotations

import io
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, is_dataclass
from enum import Enum
from typing import Any, TextIO

from core.cli_errors import CLIError
from core.yamlio import dump_yaml_text


class OutputFormat(str, Enum):
    """Output format options."""

    TEXT = "text"
    JSON = "json"
    YAML = "yaml"
    TABLE = "table"


@dataclass
class OutputConfig:
    """Configuration for output formatting."""

    format: OutputFormat = OutputFormat.TEXT
    verbose: bool = False
    quiet: bool = False
    no_color: bool = False
    file: TextIO | None = None

    @property
    def stream(self) -> TextIO:
        """Get the output stream."""
        return self.file or sys.stdout

    @property
    def error_stream(self) -> TextIO:
        """Get the stream for errors and warnings.

        Defaults to stderr, but an explicitly configured ``file`` wins so that
        an injected writer captures diagnostics too. Without this, a test that
        passes ``OutputConfig(file=buf)`` silently misses everything written by
        print_error/print_warning.
        """
        return self.file or sys.stderr


def normalize_for_output(data: Any) -> Any:
    """Recursively convert dataclass instances and enums to plain JSON/YAML values.

    Dataclasses become dicts, enums become their ``value``, tuples become lists;
    dict/list containers are rebuilt. Anything else is returned unchanged.
    """
    if is_dataclass(data) and not isinstance(data, type):
        return normalize_for_output(asdict(data))
    if isinstance(data, dict):
        return {k: normalize_for_output(v) for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return [normalize_for_output(v) for v in data]
    if isinstance(data, Enum):
        return data.value
    return data


class OutputWriter:
    """Handles formatted output for CLI commands."""

    def __init__(self, config: OutputConfig | None = None):
        self.config = config or OutputConfig()

    def print(self, *args, **kwargs) -> None:
        """Print to the configured output stream."""
        if self.config.quiet:
            return
        kwargs.setdefault("file", self.config.stream)
        print(*args, **kwargs)

    def print_error(self, message: str) -> None:
        """Print an error message to stderr (or the configured file)."""
        print(f"Error: {message}", file=self.config.error_stream)

    def print_warning(self, message: str) -> None:
        """Print a warning message to stderr (or the configured file)."""
        print(f"Warning: {message}", file=self.config.error_stream)

    def print_verbose(self, message: str) -> None:
        """Print a verbose message (only if verbose mode is enabled)."""
        if self.config.verbose:
            self.print(message)

    def print_data(self, data: Any, headers: list[str] | None = None) -> None:
        """Print data in the configured format.

        Args:
            data: Data to print (dict, list, dataclass, or any serializable object).
            headers: Optional column headers for table format.
        """
        fmt = self.config.format

        if fmt == OutputFormat.JSON:
            self._print_json(data)
        elif fmt == OutputFormat.YAML:
            self._print_yaml(data)
        elif fmt == OutputFormat.TABLE:
            self._print_table(data, headers)
        else:
            self._print_text(data)

    def _print_structured_shortcut(self, data: Any) -> bool:
        """Print data as JSON/YAML if the configured format calls for it.

        Returns True if output was written (caller should not fall through
        to its own text rendering).
        """
        if self.config.format == OutputFormat.JSON:
            self._print_json(data)
            return True
        if self.config.format == OutputFormat.YAML:
            self._print_yaml(data)
            return True
        return False

    def print_list(
        self,
        items: Sequence[Any],
        *,
        bullet: str = "-",
        indent: int = 0,
    ) -> None:
        """Print a list of items.

        Args:
            items: Items to print.
            bullet: Bullet character to use.
            indent: Number of spaces to indent.
        """
        if self._print_structured_shortcut(list(items)):
            return

        prefix = " " * indent
        for item in items:
            self.print(f"{prefix}{bullet} {item}")

    def print_dict(
        self,
        data: dict[str, Any],
        *,
        separator: str = ": ",
        indent: int = 0,
    ) -> None:
        """Print a dictionary as key-value pairs.

        Args:
            data: Dictionary to print.
            separator: Separator between key and value.
            indent: Number of spaces to indent.
        """
        if self._print_structured_shortcut(data):
            return

        prefix = " " * indent
        for key, value in data.items():
            self.print(f"{prefix}{key}{separator}{value}")

    def print_success(self, message: str) -> None:
        """Print a success message."""
        self.print(message)

    def print_dry_run(self, message: str) -> None:
        """Print a dry-run message."""
        self.print(f"[dry-run] {message}")

    def _print_json(self, data: Any) -> None:
        """Print data as JSON."""
        normalized = normalize_for_output(data)
        self.print(json.dumps(normalized, indent=2, ensure_ascii=False, default=str))

    def _print_yaml(self, data: Any) -> None:
        """Print data as YAML."""
        try:
            self.print(dump_yaml_text(normalize_for_output(data)))
        except CLIError:
            # Fallback to JSON if yaml not available
            self._print_json(data)

    def _row_to_strings(self, row: Any, headers: list[str] | None = None) -> list[str]:
        """Convert a row to list of strings based on its type.

        Args:
            row: Row data (dict, list, tuple, or other).
            headers: Optional headers for dict extraction.

        Returns:
            List of string values.
        """
        if isinstance(row, dict):
            return (
                [str(row.get(h, "")) for h in headers]
                if headers
                else [str(v) for v in row.values()]
            )
        if isinstance(row, (list, tuple)):
            return [str(v) for v in row]
        return [str(row)]

    def _calculate_column_widths(self, headers: list[str], str_rows: list[list[str]]) -> list[int]:
        """Calculate column widths based on headers and data.

        Args:
            headers: Column headers.
            str_rows: Rows as lists of strings.

        Returns:
            List of column widths.
        """
        widths = [len(h) for h in headers]
        for str_row in str_rows:
            for i, val in enumerate(str_row):
                if i < len(widths):
                    widths[i] = max(widths[i], len(val))
        return widths

    def _print_table_with_headers(self, headers: list[str], str_rows: list[list[str]]) -> None:
        """Print table with headers and separator.

        Args:
            headers: Column headers.
            str_rows: Rows as lists of strings.
        """
        widths = self._calculate_column_widths(headers, str_rows)

        # Print header
        header_line = " | ".join(h.ljust(widths[i]) for i, h in enumerate(headers))
        self.print(header_line)
        self.print("-" * len(header_line))

        # Print rows
        for str_row in str_rows:
            padded = [
                str_row[i].ljust(widths[i]) if i < len(widths) else str_row[i]
                for i in range(len(str_row))
            ]
            self.print(" | ".join(padded))

    def _print_rows_without_headers(self, rows: list[Any]) -> None:
        """Print rows with no header row, one per line."""
        for row in rows:
            if isinstance(row, (list, tuple)):
                self.print(" | ".join(str(v) for v in row))
            else:
                self.print(str(row))

    def _print_table(self, data: Any, headers: list[str] | None = None) -> None:
        """Print data as a table."""
        rows = self._to_rows(data)
        if not rows:
            return

        # Determine headers from first row if not provided
        if headers is None and rows and isinstance(rows[0], dict):
            headers = list(rows[0].keys())

        if not headers:
            self._print_rows_without_headers(rows)
            return

        str_rows = [self._row_to_strings(row, headers) for row in rows]
        self._print_table_with_headers(headers, str_rows)

    def _print_sequence(self, items: Sequence[Any]) -> None:
        """Print each item of a list/tuple on its own line."""
        for item in items:
            self.print(item)

    def _print_text(self, data: Any) -> None:
        """Print data as plain text."""
        if isinstance(data, str):
            self.print(data)
        elif isinstance(data, dict):
            self.print_dict(data)
        elif isinstance(data, (list, tuple)):
            self._print_sequence(data)
        elif is_dataclass(data):
            if isinstance(data, type):
                raise TypeError("asdict() should be called on dataclass instances")
            self.print_dict(asdict(data))
        else:
            self.print(str(data))

    def _to_rows(self, data: Any) -> list[Any]:
        """Convert data to a list of rows."""
        if isinstance(data, (list, tuple)):
            return list(data)
        if isinstance(data, dict):
            return [data]
        if is_dataclass(data):
            if isinstance(data, type):
                raise TypeError("asdict() should be called on dataclass instances")
            return [asdict(data)]
        return [data]


# Convenience functions for simple usage
_default_writer = OutputWriter()


def output(data: Any, format: OutputFormat = OutputFormat.TEXT) -> None:
    """Print data in the specified format."""
    writer = OutputWriter(OutputConfig(format=format))
    writer.print_data(data)


def output_json(data: Any) -> None:
    """Print data as JSON."""
    output(data, OutputFormat.JSON)


def output_yaml(data: Any) -> None:
    """Print data as YAML."""
    output(data, OutputFormat.YAML)


def output_table(data: Any, headers: list[str] | None = None) -> None:
    """Print data as a table."""
    writer = OutputWriter(OutputConfig(format=OutputFormat.TABLE))
    writer.print_data(data, headers)


def _streams(writer: OutputWriter | None) -> tuple[TextIO, TextIO]:
    """Resolve the (stdout, stderr) pair emitters should write to.

    Streams are resolved at call time (tests patch ``sys.stdout``). A quiet
    writer discards stdout (as ``OutputWriter.print`` does); diagnostics still
    reach its error stream. Nothing here swaps the process-global streams, so
    concurrent emitters cannot capture each other's output.
    """
    if writer is None:
        return sys.stdout, sys.stderr
    out = io.StringIO() if writer.config.quiet else writer.config.stream
    return out, writer.config.error_stream


def _emit_yaml(data: Any, out: TextIO) -> None:
    """Write ``data`` as YAML to ``out`` (JSON if yaml is unavailable)."""
    OutputWriter(OutputConfig(format=OutputFormat.YAML, file=out)).print_data(data)


def emit_one(data: object, fmt: str = "json", *, writer: OutputWriter | None = None) -> int:
    """Emit a single object to stdout (or ``writer``'s streams). Returns 0.

    ``json`` (default) and ``jsonl`` print the object itself; ``yaml`` prints it
    as a YAML mapping; ``table``/``csv`` render a dict as a one-row table. A
    non-dict under ``table``/``csv`` has no columns to render and falls back to
    indented JSON. Dataclass instances and enums are normalized first (see
    ``normalize_for_output``).
    """
    data = normalize_for_output(data)
    out, err = _streams(writer)
    if fmt == "jsonl":
        print(json.dumps(data, separators=(",", ":"), ensure_ascii=False, default=str), file=out)
    elif fmt == "yaml":
        _emit_yaml(data, out)
    elif fmt in ("table", "csv") and isinstance(data, dict):
        _emit_rows([data], fmt, None, "No results.", False, False, out, err)
    else:
        print(json.dumps(data, indent=2, ensure_ascii=False, default=str), file=out)
    return 0


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def csv_safe_cell(value: object) -> object:
    """Prefix a string a spreadsheet would read as a formula with ``'``; others pass through."""
    if isinstance(value, str) and value.startswith(_CSV_FORMULA_PREFIXES):
        return "'" + value
    return value


def csv_safe_rows(rows: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """Rows with every cell passed through ``csv_safe_cell``."""
    return [{key: csv_safe_cell(val) for key, val in row.items()} for row in rows]


def _emit_rows_csv(
    rows: Sequence[Mapping[str, object]],
    cols: list[str],
    out: TextIO,
    *,
    csv_safe: bool = False,
) -> None:
    """Write rows as CSV to ``out``; ``csv_safe`` neutralizes formula-like cells."""
    import csv

    w = csv.DictWriter(out, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    w.writerows(csv_safe_rows(rows) if csv_safe else rows)


def _emit_rows_table_plain(
    rows: Sequence[Mapping[str, object]], cols: list[str], out: TextIO
) -> None:
    """Write rows as a tab-separated plain-text table to ``out``."""
    print("\t".join(cols), file=out)
    for row in rows:
        print("\t".join(str(row.get(c, "")) for c in cols), file=out)


def _emit_rows_table(rows: Sequence[Mapping[str, object]], cols: list[str], out: TextIO) -> None:
    """Write rows as a rich table, falling back to plain text if rich is unavailable."""
    try:
        from rich.console import Console
        from rich.table import Table

        t = Table(*cols, show_header=True, header_style="bold")
        for row in rows:
            t.add_row(*[str(row.get(c, "")) for c in cols])
        Console(file=out).print(t)
    except ImportError:  # nosec B110 - rich is optional, fall back to plain text
        _emit_rows_table_plain(rows, cols, out)


def emit_rows(  # NOSONAR S3516 - always returns 0 by design; callers chain return emit_rows() as exit code
    rows: Sequence[Any],
    fmt: str = "json",
    headers: list[str] | None = None,
    empty_msg: str = "No results.",
    *,
    structured_empty: bool = False,
    writer: OutputWriter | None = None,
    csv_safe: bool = False,
) -> int:
    """Emit list of dicts as table, json, yaml, or csv. Returns 0 on success.

    ``csv_safe`` prefixes csv cells that start with ``= + - @`` (formula
    markers) with ``'`` so untrusted text is inert in a spreadsheet.

    ``writer`` routes output and diagnostics through that writer's streams
    (and honors its quiet flag) instead of the process streams.

    With no rows, ``empty_msg`` goes to stderr. ``structured_empty`` also emits
    an empty document (``[]`` or a header-only csv) for machine formats so a
    piped consumer still receives parseable output. Dataclass rows are
    normalized to dicts (see ``normalize_for_output``).
    """
    out, err = _streams(writer)
    _emit_rows(rows, fmt, headers, empty_msg, structured_empty, csv_safe, out, err)
    return 0


def _emit_rows(
    rows: Sequence[Any],
    fmt: str,
    headers: list[str] | None,
    empty_msg: str,
    structured_empty: bool,
    csv_safe: bool,
    out: TextIO,
    err: TextIO,
) -> None:
    if not rows:
        print(empty_msg, file=err)
        if not structured_empty:
            return
        if fmt in ("json", "yaml"):
            print("[]", file=out)
        elif fmt == "csv" and headers:
            _emit_rows_csv([], headers, out)
        return
    rows = [normalize_for_output(r) if is_dataclass(r) else r for r in rows]
    cols = headers or list(rows[0].keys())
    if fmt == "json":
        print(json.dumps(normalize_for_output(rows), ensure_ascii=False, default=str), file=out)
    elif fmt == "yaml":
        _emit_yaml(rows, out)
    elif fmt == "csv":
        _emit_rows_csv(rows, cols, out, csv_safe=csv_safe)
    else:  # table
        _emit_rows_table(rows, cols, out)
