"""Shared helper for the qwen edit-block test modules."""

from __future__ import annotations

from collections.abc import Callable

from worker import qwen_edits

__all__ = ["_outcome"]


def _outcome(fn: Callable[..., object], *args: object) -> str:
    """The outcome string fn raises as an EditBlockError."""
    try:
        fn(*args)
    except qwen_edits.EditBlockError as exc:
        return str(exc)
    raise AssertionError("expected an EditBlockError")
