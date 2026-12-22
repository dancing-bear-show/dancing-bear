"""Shared OutputWriter helper for the Outlook producer tests."""

from __future__ import annotations

from io import StringIO

from core.cli_output import OutputConfig, OutputWriter

__all__ = ["_writer"]


def _writer(buf: StringIO) -> OutputWriter:
    """Return an OutputWriter whose error_stream is also buf."""
    return OutputWriter(OutputConfig(file=buf))
