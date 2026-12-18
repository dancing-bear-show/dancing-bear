"""Blame, tips and compare aggregation over billed transcript sessions.

Pure and rich-free: no I/O and no printing. Callers pass ``BilledSession``
lists from ``TranscriptProvider.get_billed_sessions`` and format the rows.
"""

import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from telemetry.blame import BlameEngine
from telemetry.classify import ClassifyEngine
from telemetry.models import SessionEvent
from telemetry.providers.transcript import BilledSession
from telemetry.tips import TipsEngine
from telemetry.tool_stats import build_tool_stats

BLAME_DIMENSIONS: tuple[str, ...] = ("tool", "repo", "workflow")
COMPARE_DIMENSIONS: tuple[str, ...] = ("period", "model")
MISSING_KEY: str = "(none)"

_WORKTREE_MARKER = "//claude/worktrees/"
_WORKFLOW_FLAG = "--workflow"
_WORKFLOW_PROGRAM = "workflow"
_SEPARATOR_CHARS = frozenset("();<>|&")
# `workflow run` options that consume the next token (see `./bin/workflow run --help`).
_RUN_VALUE_FLAGS = frozenset({"--workspace", "--params", "--run-id", "--format", "-f"})
# Top-level `workflow` options that consume the next token (see `./bin/workflow --help`).
_GLOBAL_VALUE_FLAGS = frozenset({"--agentic-format", "--agentic-domain"})
# Wrapper commands skipped before the program word: name -> (value-taking flags, positionals).
_WRAPPERS: dict[str, tuple[frozenset[str], int]] = {
    "sudo": (frozenset({"-u", "-g"}), 0),
    "env": (frozenset({"-u"}), 0),
    "nohup": (frozenset(), 0),
    "time": (frozenset(), 0),
    "nice": (frozenset({"-n"}), 0),
    "timeout": (frozenset({"-s", "-k"}), 1),
    "uv": (frozenset({"--with", "--python", "-p"}), 0),
}
_SHELLS = frozenset({"bash", "sh", "zsh"})
_SHELL_SCRIPT_FLAGS = frozenset({"-c", "-lc", "-ic"})
# A call plausibly invoking the program: a `workflow` word (bare or `.../workflow`) then `run`.
_BASH_CALL = re.compile(r"(?:^|[\s;&|(/])workflow(?:\s+-\S+)*\s+run\b")
_SKILL_CALL = re.compile(r"--workflow\b")
_YAML_SUFFIXES = (".yaml", ".yml")

_KeyedEvents = list[tuple[str, SessionEvent]]


@dataclass(frozen=True)
class _WorkflowRun:
    """A workflow invocation; *target* is None when it does not resolve (e.g. ``$WF``)."""

    target: str | None


@dataclass(frozen=True)
class _LabelSource:
    """Text of a tool_use that can name a workflow, with how to read it."""

    finder: Callable[[list[str]], _WorkflowRun | None]
    pattern: re.Pattern[str]
    text: str


@dataclass(frozen=True)
class BlameRow:
    key: str
    calls: int
    cost: float
    avoidable_calls: int
    review_calls: int
    avoidable_cost: float
    review_cost: float


@dataclass(frozen=True)
class TipRow:
    severity: str
    waste_reason: str
    count: int
    cost_impact: float
    level: str
    name: str
    message: str
    fix_hint: str


@dataclass(frozen=True)
class CompareRow:
    key: str
    calls: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_creation_tokens: int
    cost: float


# ----------------------------------------------------------------------
# Key extraction
# ----------------------------------------------------------------------


def _split_words(text: str) -> list[str] | None:
    """Return shell-style tokens of *text*, or None when it cannot be tokenised.

    Shell operators (``;``, ``&&``, ``|`` ...) come back as their own tokens.
    """
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError:
        return None


def _positional_workflow(tokens: list[str]) -> _WorkflowRun | None:
    """Return the run named by a leading positional ``*.yaml`` / ``*.yml`` token, if any."""
    skip_value = False
    for tok in tokens:
        if skip_value:
            skip_value = False
        elif tok in _RUN_VALUE_FLAGS:
            skip_value = True
        elif tok and not tok.startswith("-"):
            if not tok.lower().endswith(_YAML_SUFFIXES):
                return None
            return _WorkflowRun(None if "$" in tok else tok)
    return None


def _skill_workflow(tokens: list[str]) -> _WorkflowRun | None:
    """Return the run named by Skill args: ``--workflow X``, ``--workflow=X`` or a positional yaml.

    A ``--workflow`` flag with no value is a run with an unknown target.
    """
    for i, tok in enumerate(tokens):
        if tok == _WORKFLOW_FLAG:
            return _WorkflowRun(tokens[i + 1] if i + 1 < len(tokens) else None)
        if tok.startswith(_WORKFLOW_FLAG + "="):
            return _WorkflowRun(tok.split("=", 1)[1] or None)
    return _positional_workflow(tokens)


def _is_separator(tok: str) -> bool:
    return bool(tok) and all(c in _SEPARATOR_CHARS for c in tok)


def _is_assignment(tok: str) -> bool:
    name, eq, _ = tok.partition("=")
    return bool(eq) and name.isidentifier()


def _simple_commands(tokens: list[str]) -> list[list[str]]:
    """Split *tokens* at shell operators; drop leading ``VAR=value`` words."""
    commands: list[list[str]] = []
    current: list[str] = []
    for tok in [*tokens, ";"]:
        if _is_separator(tok):
            if current:
                commands.append(current)
            current = []
        elif current or not _is_assignment(tok):
            current.append(tok)
    return commands


def _skip_options(args: list[str], value_flags: frozenset[str], positionals: int = 0) -> list[str]:
    """Drop leading flags (and values of *value_flags*), ``VAR=x`` words and *positionals* args."""
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in value_flags:
            i += 2
        elif tok.startswith("-") or _is_assignment(tok):
            i += 1
        elif positionals:
            positionals -= 1
            i += 1
        else:
            break
    return args[i:]


def _run_target(args: list[str]) -> str | None:
    """Return the first positional of ``workflow run`` args, skipping flags and their values.

    An empty token is not a positional; a shell variable is an unknown target (None).
    """
    skip_value = False
    for tok in args:
        if skip_value:
            skip_value = False
        elif tok in _RUN_VALUE_FLAGS:
            skip_value = True
        elif tok and not tok.startswith("-"):
            return None if "$" in tok else tok
    return None


def _strip_wrapper(cmd: list[str]) -> list[str] | None:
    """Return *cmd* without its wrapper command (sudo, env, timeout ...), or None."""
    name = Path(cmd[0]).name
    spec = _WRAPPERS.get(name)
    args = cmd[1:]
    if spec is None:
        return None
    if name == "uv":
        if args[:1] != ["run"]:
            return None
        args = args[1:]
    return _skip_options(args, spec[0], spec[1])


def _command_words(cmd: list[str]) -> list[str]:
    """Return *cmd* with every leading wrapper command removed."""
    while cmd:
        rest = _strip_wrapper(cmd)
        if rest is None:
            break
        cmd = rest
    return cmd


def _shell_script(cmd: list[str]) -> str | None:
    """Return the script of ``bash -c '<script>'`` (also sh, zsh), or None."""
    if Path(cmd[0]).name not in _SHELLS:
        return None
    for i, tok in enumerate(cmd[1:], start=1):
        if tok in _SHELL_SCRIPT_FLAGS:
            return cmd[i + 1] if i + 1 < len(cmd) else None
    return None


def _command_workflow(cmd: list[str]) -> _WorkflowRun | None:
    """Return the run when one simple command is ``[wrappers] workflow [flags] run [X]``."""
    cmd = _command_words(cmd)
    if not cmd:
        return None
    script = _shell_script(cmd)
    if script is not None:
        return _bash_workflow(_split_words(script) or [])
    if Path(cmd[0]).name != _WORKFLOW_PROGRAM:
        return None
    rest = _skip_options(cmd[1:], _GLOBAL_VALUE_FLAGS)
    return _WorkflowRun(_run_target(rest[1:])) if rest[:1] == ["run"] else None


def _bash_workflow(tokens: list[str]) -> _WorkflowRun | None:
    """Return the run of a ``<path>/workflow run X`` command in *tokens*, preferring a resolved one.

    Only a command word counts: ``echo workflow run foo`` is no run.
    Wrappers (sudo, env, nohup, timeout, time, nice, uv run, bash -c) are skipped.
    """
    runs = [run for cmd in _simple_commands(tokens) if (run := _command_workflow(cmd))]
    return next((r for r in runs if r.target), runs[0] if runs else None)


def _label_source(evt: SessionEvent) -> _LabelSource | None:
    """Return the label source for a tool_use that can carry a workflow label."""
    inp = evt.tool_input or {}
    if evt.tool_name == "Skill":
        finder, pattern, text = _skill_workflow, _SKILL_CALL, inp.get("args")
    elif evt.tool_name == "Bash":
        finder, pattern, text = _bash_workflow, _BASH_CALL, inp.get("command")
    else:
        return None
    return _LabelSource(finder, pattern, text) if isinstance(text, str) else None


def _workflow_run(evt: SessionEvent) -> _WorkflowRun | None:
    """Return the workflow run a tool_use invokes, or None.

    Tokenisable text is judged by the token parser alone, so prose that merely
    mentions ``workflow run`` is no run. Text that cannot be tokenised falls
    back to the raw-text pattern, as an unknown-target run.
    """
    source = _label_source(evt)
    if source is None:
        return None
    tokens = _split_words(source.text)
    if tokens is None:
        return _WorkflowRun(None) if source.pattern.search(source.text) else None
    return source.finder(tokens)


def workflow_name(evt: SessionEvent) -> str | None:
    """Return the workflow label a tool_use names, or None.

    Reads Skill args (``--workflow X`` or a positional ``X.yaml``) and Bash
    commands (``./bin/workflow run X``); the label is ``Path(X).stem``.
    """
    run = _workflow_run(evt)
    return Path(run.target).stem if run and run.target else None


def _is_workflow_call(evt: SessionEvent) -> bool:
    """True when a tool_use invokes a workflow, whether or not its target resolves."""
    return _workflow_run(evt) is not None


def repo_key(project_path: str) -> str:
    """Fold a worktree project path into its parent repo path."""
    return project_path.split(_WORKTREE_MARKER, 1)[0]


def _window_tools(session: BilledSession, since: datetime) -> list[SessionEvent]:
    """Billed tool_use events of *session* with timestamp >= since."""
    return [e for e in session.billed_events if e.event_type == "tool_use" and e.timestamp >= since]


def _keys_by_tool(session: BilledSession, since: datetime) -> _KeyedEvents:
    return [(e.tool_name or MISSING_KEY, e) for e in _window_tools(session, since)]


def _keys_by_repo(session: BilledSession, since: datetime) -> _KeyedEvents:
    key = repo_key(session.project_path) or MISSING_KEY
    return [(key, e) for e in _window_tools(session, since)]


def _keys_by_workflow(session: BilledSession, since: datetime) -> _KeyedEvents:
    """Attribute each tool_use to the latest workflow named at or before it.

    A workflow call whose label does not resolve (unparseable text or an
    unknown target such as ``$WF``) ends the previous label rather than
    inheriting it: its true workflow is unknown.
    """
    active = MISSING_KEY
    labels: dict[int, str] = {}
    for e in session.events:
        active = workflow_name(e) or (MISSING_KEY if _is_workflow_call(e) else active)
        labels[id(e)] = active
    return [(labels.get(id(e), MISSING_KEY), e) for e in _window_tools(session, since)]


_BLAME_KEYERS: dict[str, Callable[[BilledSession, datetime], _KeyedEvents]] = {
    "tool": _keys_by_tool,
    "repo": _keys_by_repo,
    "workflow": _keys_by_workflow,
}


# ----------------------------------------------------------------------
# Annotation and rows
# ----------------------------------------------------------------------


def annotate_sessions(sessions: list[BilledSession], rules: dict[str, Any]) -> None:
    """Classify and blame each session's full event list in place."""
    classifier = ClassifyEngine(rules)
    blamer = BlameEngine(rules)
    for session in sessions:
        classifier.classify(session.events)
        blamer.attribute(session.events)


def _blame_row(key: str, events: list[SessionEvent]) -> BlameRow:
    stats = list(build_tool_stats(events).values())
    return BlameRow(
        key=key,
        calls=sum(s.count for s in stats),
        cost=sum(s.cost for s in stats),
        avoidable_calls=sum(s.avoidable_count for s in stats),
        review_calls=sum(s.review_count for s in stats),
        avoidable_cost=sum(s.avoidable_cost for s in stats),
        review_cost=sum(s.review_cost for s in stats),
    )


def blame_rows(
    sessions: list[BilledSession], rules: dict[str, Any], by: str, since: datetime
) -> list[BlameRow]:
    """Group billed tool calls since *since* by *by*; sorted by cost descending."""
    keyer = _BLAME_KEYERS.get(by)
    if keyer is None:
        raise ValueError(f"unknown blame dimension: {by!r}")
    annotate_sessions(sessions, rules)
    groups: dict[str, list[SessionEvent]] = {}
    for session in sessions:
        for key, evt in keyer(session, since):
            groups.setdefault(key, []).append(evt)
    rows = [_blame_row(key, events) for key, events in groups.items()]
    rows.sort(key=lambda r: (-r.cost, r.key))
    return rows


def tip_rows(
    sessions: list[BilledSession], rules: dict[str, Any], since: datetime, limit: int
) -> list[TipRow]:
    """Return up to *limit* waste tips from billed events since *since*."""
    annotate_sessions(sessions, rules)
    window = [e for s in sessions for e in s.billed_events if e.timestamp >= since]
    tips = TipsEngine(rules).generate(window, max_tips=limit)
    return [
        TipRow(
            severity=t.severity,
            waste_reason=t.waste_reason,
            count=t.count,
            cost_impact=t.cost_impact,
            level=t.blame_target.level,
            name=t.blame_target.name,
            message=t.message,
            fix_hint=t.fix_hint,
        )
        for t in tips
    ]


def _compare_row(key: str, events: list[SessionEvent]) -> CompareRow:
    return CompareRow(
        key=key,
        calls=len(events),
        input_tokens=sum(e.input_tokens or 0 for e in events),
        output_tokens=sum(e.output_tokens or 0 for e in events),
        cache_read_tokens=sum(e.cache_read_tokens or 0 for e in events),
        cache_creation_tokens=sum(e.cache_creation_tokens or 0 for e in events),
        cost=sum(e.cost_usd or 0.0 for e in events),
    )


def _delta_row(current: CompareRow, previous: CompareRow) -> CompareRow:
    return CompareRow(
        key="delta",
        calls=current.calls - previous.calls,
        input_tokens=current.input_tokens - previous.input_tokens,
        output_tokens=current.output_tokens - previous.output_tokens,
        cache_read_tokens=current.cache_read_tokens - previous.cache_read_tokens,
        cache_creation_tokens=current.cache_creation_tokens - previous.cache_creation_tokens,
        cost=current.cost - previous.cost,
    )


def _compare_by_period(
    api_events: list[SessionEvent], now: datetime, days: int
) -> list[CompareRow]:
    window = timedelta(days=days)
    current = [e for e in api_events if e.timestamp >= now - window]
    previous = [e for e in api_events if now - 2 * window <= e.timestamp < now - window]
    cur_row = _compare_row("current", current)
    prev_row = _compare_row("previous", previous)
    return [prev_row, cur_row, _delta_row(cur_row, prev_row)]


def _compare_by_model(api_events: list[SessionEvent], now: datetime, days: int) -> list[CompareRow]:
    since = now - timedelta(days=days)
    groups: dict[str, list[SessionEvent]] = {}
    for e in api_events:
        if e.timestamp >= since:
            groups.setdefault(e.model or MISSING_KEY, []).append(e)
    rows = [_compare_row(key, events) for key, events in groups.items()]
    rows.sort(key=lambda r: (-r.cost, r.key))
    return rows


_COMPARERS: dict[str, Callable[[list[SessionEvent], datetime, int], list[CompareRow]]] = {
    "period": _compare_by_period,
    "model": _compare_by_model,
}


def compare_rows(
    sessions: list[BilledSession], by: str, now: datetime, days: int
) -> list[CompareRow]:
    """Compare billed api_request usage by period (previous/current/delta) or model."""
    comparer = _COMPARERS.get(by)
    if comparer is None:
        raise ValueError(f"unknown compare dimension: {by!r}")
    api_events = [e for s in sessions for e in s.billed_events if e.event_type == "api_request"]
    return comparer(api_events, now, days)
