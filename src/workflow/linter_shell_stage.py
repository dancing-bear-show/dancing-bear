"""A stage's parsed shell text, and what every shell lint rule shares.

:class:`_StageShell` parses a stage's shell segments once for all rules. This
module also owns the rule ids and the helpers that build and describe a
warning, so the rule modules (:mod:`linter_shell_params`,
:mod:`linter_shell_checks`) depend on it and not on each other.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from core.text_utils import truncate_text

from .linter_types import LintWarning
from .shell_classify import quote_context
from .shell_model import ShellScript, SimpleCommand
from .shell_parse import parse_shell
from .shell_text import (
    ShellSegment,
    extract_labelled_assignments,
    extract_shell_segments,
)

if TYPE_CHECKING:
    from workflow.models import StageSpec

__all__ = [
    "RULE_GUARD_REFUSED",
    "RULE_PYTHON_NOT_ISOLATED",
    "RULE_UNBOUND_VARIABLE",
    "RULE_UNQUOTED_FAN_OUT_KEY",
    "RULE_UNVALIDATED_PARAM",
    "RULE_VALIDATE_WRITES_OUTPUT",
    "ShellLintContext",
]

RULE_UNVALIDATED_PARAM = "shell-unvalidated-param"
RULE_UNQUOTED_FAN_OUT_KEY = "shell-unquoted-fan-out-key"
RULE_UNBOUND_VARIABLE = "shell-unbound-variable"
RULE_PYTHON_NOT_ISOLATED = "python-not-isolated"
RULE_VALIDATE_WRITES_OUTPUT = "validate-stage-writes-output"
RULE_GUARD_REFUSED = "shell-guard-refused"

_FIELD = "description"
_SNIPPET_LEN = 72


_WORKER_QUEUE = "worker_queue"  # FanOutMode.WORKER_QUEUE, and the executor of that name


@dataclass(frozen=True)
class ShellLintContext:
    """What the shell rules need to know beyond the stage text itself."""

    caller_params: frozenset[str]
    """Names a caller can override with ``--params`` (``work_dir`` excluded)."""
    ruled_params: frozenset[str]
    """Names constrained by an engine-enforced ``trigger.param_rules`` entry."""
    fragment_stages: frozenset[str] = frozenset()
    """Stages inlined from a fragment: only the context-dependent rule applies."""


@dataclass(frozen=True)
class _ParsedSegment:
    """One shell segment and the commands parsed out of it."""

    segment: ShellSegment
    script: ShellScript

    @property
    def text(self) -> str:
        return self.segment.text

    def live_matches(self, pattern: re.Pattern[str]) -> Iterable[re.Match[str]]:
        """Matches of *pattern* outside quoted heredoc bodies and shell comments.

        The shell expands neither. A ``{param}`` substituted into the text
        before the shell reads it escapes both, so the pre-shell rule reads
        the whole text instead (see :func:`_unvalidated_params`).
        """
        dead = self.script.inert_spans() + list(self.script.comments)
        for m in pattern.finditer(self.segment.text):
            if not any(lo <= m.start() < hi for lo, hi in dead):
                yield m

    def quote_context(self) -> list[str]:
        """:func:`shell_classify.quote_context` of the text, ignoring comments and heredoc bodies.

        Neither is shell words: an apostrophe in ``# don't`` or in a heredoc
        body opens no quote, and read raw it would mark the rest of the
        segment single-quoted.
        """
        chars = list(self.segment.text)
        for lo, hi in (*self.script.comments, *self.script.heredoc_spans()):
            chars[lo:hi] = " " * (hi - lo)
        return quote_context("".join(chars))


@dataclass(frozen=True)
class _StageShell:
    """A stage's shell segments, parsed once and shared by every rule."""

    stage: StageSpec
    segments: tuple[_ParsedSegment, ...]
    labels: tuple[ShellScript, ...] = ()  # assignments behind a prose label
    # Worker-queue scripts with their field names: whole shell text, no prose.
    scripts: tuple[tuple[str, _ParsedSegment], ...] = ()

    @classmethod
    def parse(cls, stage: StageSpec) -> _StageShell:
        segments = tuple(
            _ParsedSegment(seg, parse_shell(seg.text))
            for seg in extract_shell_segments(stage.description)
        )
        labels = tuple(
            parse_shell(seg.text) for seg in extract_labelled_assignments(stage.description)
        )
        scripts = tuple(
            (field, _ParsedSegment(ShellSegment(text, "script"), parse_shell(text)))
            for field, text in _worker_scripts(stage)
        )
        return cls(stage, segments, labels, scripts)

    def commands(self) -> Iterable[SimpleCommand]:
        for seg in self.segments:
            yield from seg.script.commands

    def units(self) -> tuple[_ShellUnit, ...]:
        """The shell text that runs: each worker script alone, else the description's.

        A stage a worker runs executes its script fields, each as its own
        ``bash FILE``; its description reaches no shell and no agent, so it
        is not checked. Any other stage's description segments share one shell.
        """
        if _is_worker_dispatched(self.stage):
            return tuple(_ShellUnit(field, (seg,)) for field, seg in self.scripts)
        return (_ShellUnit(_FIELD, self.segments, self.labels),)

    def check_params_segments(self) -> tuple[_ParsedSegment, ...]:
        """Segments whose ``check-params`` calls count as validation: none for a worker stage.

        A worker stage's description is not what runs, so a check written
        there proves nothing. Nor does one in its worker script: the engine
        records the stage ``pending`` when it enqueues the job and never reads
        the job's exit status, so a rejected check stops no later stage.
        """
        return () if _is_worker_dispatched(self.stage) else self.segments


@dataclass(frozen=True)
class _ShellUnit:
    """Shell text one shell process runs, and the stage field it comes from."""

    field: str
    segments: tuple[_ParsedSegment, ...]
    labels: tuple[ShellScript, ...] = ()  # assignments behind a prose label


def _worker_scripts(stage: StageSpec) -> list[tuple[str, str]]:
    """(field, text) of each script a worker runs through bash for *stage*.

    ``handle_run_shell`` writes the script to a file and runs ``bash FILE``,
    so the whole field is shell text. A worker_queue fan-out substitutes the
    item's key into ``fan_out.script``; the dispatcher enqueues the stage
    ``script`` of an ``executor: worker_queue`` stage.
    """
    fan_out = stage.fan_out
    scripts = []
    if fan_out is not None and fan_out.mode == _WORKER_QUEUE and fan_out.script.strip():
        scripts.append(("fan_out.script", fan_out.script))
    if stage.executor == _WORKER_QUEUE and stage.script.strip():
        scripts.append(("script", stage.script))
    return scripts


def _warn(stage: str, rule: str, message: str, field: str = _FIELD) -> LintWarning:
    return LintWarning(stage=stage, field=field, message=f"[{rule}] {message}", rule=rule)


def _snippet(text: str) -> str:
    """The first line of *text*, trimmed for a warning message."""
    first = text.strip().splitlines()[0] if text.strip() else ""
    return truncate_text(first, _SNIPPET_LEN, "...")


def _is_worker_dispatched(stage: StageSpec) -> bool:
    """True when a worker runs *stage*'s scripts and no agent reads its description."""
    fan_out = stage.fan_out
    return stage.executor == _WORKER_QUEUE or (
        fan_out is not None and fan_out.mode == _WORKER_QUEUE
    )
