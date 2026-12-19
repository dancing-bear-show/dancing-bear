"""Lint rules over the shell a stage runs.

``shell-unbound-variable``, ``python-not-isolated``, ``shell-guard-refused``
and ``validate-stage-writes-output``; all are described in :mod:`linter_shell`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING

from .linter_shell_stage import (
    RULE_GUARD_REFUSED,
    RULE_PYTHON_NOT_ISOLATED,
    RULE_UNBOUND_VARIABLE,
    RULE_VALIDATE_WRITES_OUTPUT,
    _ParsedSegment,
    _ShellUnit,
    _snippet,
    _StageShell,
    _warn,
)
from .linter_types import LintWarning
from .shell_guard import refused_construct
from .shell_lex import Span
from .shell_model import ShellScript, SimpleCommand

if TYPE_CHECKING:
    from workflow.models import StageSpec

# ``$NAME`` or exactly ``${NAME}``. ``${NAME:-default}``, ``${NAME:+x}`` and
# friends handle an unset NAME, so the braced form must close right after it.
_EXPANSION_RE = re.compile(r"\$(?:\{([A-Z_][A-Z0-9_]*)\}|([A-Z_][A-Z0-9_]*))")
_PYTHON_WORD_RE = re.compile(r"^(?:.*/)?python3?(?:\.\d+)?$")
_WRITE_INSTRUCTION_RE = re.compile(
    r"\b(?:Write|write|Save|save|Create|create|Emit|emit|Output|output|Produce|produce)\s+"
    r"(?:it\s+to:?\s+|to:?\s+|the\s+\S+\s+to:?\s+)?"
    r"\"?\{workspace\}/\S+\.[A-Za-z0-9]+\b"
)

# Commands whose NAME=value operands bind NAME in the current shell.
_DECLARING_COMMANDS = frozenset({"export", "local", "declare", "readonly", "typeset"})
# ``read`` options whose value is the next word, not a variable name.
_READ_VALUE_OPTS = frozenset({"-d", "-i", "-n", "-N", "-p", "-t", "-u"})


# Set by the shell, the OS, or the harness -- never assigned in stage text.
_ENVIRONMENT_VARS: frozenset[str] = frozenset(
    {
        "HOME",
        "PWD",
        "OLDPWD",
        "PATH",
        "USER",
        "SHELL",
        "TMPDIR",
        "IFS",
        "PYTHONPATH",
        "RANDOM",
        "LINENO",
        "SECONDS",
        "CI",
        "EDITOR",
        "LANG",
    }
)
_ENVIRONMENT_PREFIXES = ("BASH_", "CLAUDE_", "GITHUB_", "GH_", "RUNNER_", "DANCING_BEAR_")

# -I (isolated) and -E both make the interpreter ignore PYTHONPATH, which is
# where a foreign checkout's sitecustomize comes from. -S is not required:
# alone it does not ignore PYTHONPATH, and it would break ``-m pip``.
_PYTHONPATH_IGNORING_FLAGS = frozenset({"I", "E"})


def _read_names(args: list[str]) -> list[str]:
    """Variable names a ``read`` command assigns: its operands, skipping option values."""
    names = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in _READ_VALUE_OPTS:
            skip = True
        elif arg.isidentifier():
            names.append(arg)
    return names


def _command_bindings(cmd: SimpleCommand) -> Iterable[str]:
    """Names *cmd* binds: leading ``NAME=value`` words, declarations, and ``read``."""
    yield from (tok.assigned_name for tok in cmd.assignments)
    if cmd.name in _DECLARING_COMMANDS:
        yield from (tok.assigned_name for tok in cmd.arguments if tok.assigned_name)
    elif cmd.name == "read":
        yield from _read_names(cmd.args)


def _script_bindings(script: ShellScript) -> Iterator[tuple[str, Span | None]]:
    """Each name *script* binds, with the child shell it is bound in (None: the stage's shell)."""
    for var in script.loop_variables:
        yield var.name, var.subshell
    for cmd in script.commands:
        for name in _command_bindings(cmd):
            yield name, cmd.subshell


def _assigned_names(unit: _ShellUnit) -> set[str]:
    """Names the stage's own shell binds, or an assignment behind a prose label binds.

    Bindings come from parsed commands only, so an assignment-shaped word
    that is quoted text, an argument (``echo FOO=literal``), or heredoc data
    binds nothing. A binding made in a child shell is left out: the stage's
    shell never sees it (see :func:`_child_bindings`).
    """
    names: set[str] = set()
    for script in (*(seg.script for seg in unit.segments), *unit.labels):
        names.update(name for name, subshell in _script_bindings(script) if subshell is None)
    return names


def _child_bindings(script: ShellScript) -> dict[str, list[Span]]:
    """Name -> the child shells in *script* that bind it, visible only inside those spans."""
    spans: dict[str, list[Span]] = {}
    for name, subshell in _script_bindings(script):
        if subshell is not None:
            spans.setdefault(name, []).append(subshell)
    return spans


def _is_environment(name: str) -> bool:
    return name in _ENVIRONMENT_VARS or name.startswith(_ENVIRONMENT_PREFIXES)


def _is_escaped(text: str, pos: int) -> bool:
    """True when a run of an odd number of backslashes immediately precedes *pos*.

    POSIX sh: a backslash outside single quotes escapes the next character, so
    ``\\$NAME`` expands nothing -- the ``$`` is literal. A *pair* of
    backslashes (``\\\\$NAME``) is itself an escaped backslash, so the ``$``
    is unescaped again; only an odd run counts.
    """
    run = 0
    i = pos - 1
    while i >= 0 and text[i] == "\\":
        run += 1
        i -= 1
    return run % 2 == 1


def _expanded_names(seg: _ParsedSegment) -> list[tuple[str, int]]:
    """Upper-case ``$NAME`` expansions, with offsets, outside single quotes, comments, and inert heredocs."""
    ctx = seg.quote_context()
    return [
        (m.group(1) or m.group(2), m.start())
        for m in seg.live_matches(_EXPANSION_RE)
        if ctx[m.start()] != "'" and not _is_escaped(seg.text, m.start())
    ]


def _unbound_variables(item: _StageShell) -> list[LintWarning]:
    return [warning for unit in item.units() for warning in _unbound_in_unit(item.stage.name, unit)]


def _unbound_in_unit(stage: str, unit: _ShellUnit) -> list[LintWarning]:
    assigned = _assigned_names(unit)
    reported: dict[str, str] = {}
    for seg in unit.segments:
        child = _child_bindings(seg.script)
        for name, pos in _expanded_names(seg):
            if name in assigned or _is_environment(name):
                continue
            if not any(lo <= pos < hi for lo, hi in child.get(name, ())):
                reported.setdefault(name, seg.text)
    return [
        _warn(
            stage,
            RULE_UNBOUND_VARIABLE,
            f"${name} is expanded but never assigned in this stage (`{_snippet(text)}`)",
            unit.field,
        )
        for name, text in sorted(reported.items())
    ]


# ---------------------------------------------------------------------------
# python-not-isolated
# ---------------------------------------------------------------------------


_VALUE_TAKING_FLAGS = frozenset({"-X", "-W"})


def _isolation_flags(args: list[str]) -> set[str]:
    """Single-letter interpreter flags given before the program or module.

    ``-X`` and ``-W`` each take the NEXT token as their value (``-X utf8``,
    ``-W error``), not a bundled suffix -- that value token must be skipped
    rather than treated as the end of the flag list, or a later isolation
    flag (``-I``) is never reached: ``python3 -X utf8 -I -c '...'`` would
    otherwise stop scanning at ``utf8`` and report the invocation as
    unisolated even though ``-I`` is present.
    """
    flags: set[str] = set()
    i = 0
    while i < len(args):
        arg = args[i]
        if not arg.startswith("-") or arg.startswith("--"):
            break
        flags.update(arg[1:])
        if "c" in arg or "m" in arg:
            break
        i += 2 if arg in _VALUE_TAKING_FLAGS else 1
    return flags


def _python_offenders(script: ShellScript) -> list[str]:
    """Each unisolated interpreter in *script*, as a short display string.

    Only the program word of a simple command counts: ``echo python3 -c`` runs
    echo. Whatever follows that word -- an option, ``tools/run_checks``, a bare
    ``runner``, or nothing -- the interpreter starts with the ambient
    PYTHONPATH. Prose such as "python3 is required" is kept out upstream:
    ``shell_classify.is_command_line`` never extracts it as a segment, so this
    does not re-judge operands. A ``PYTHONPATH=`` assignment exempts the
    command it prefixes (or that an ``env`` wrapper sets it for), never a
    later command.
    """
    offenders: list[str] = []
    for cmd in script.commands:
        word = cmd.word
        if word is None or not _PYTHON_WORD_RE.match(cmd.name):
            continue
        if any(tok.text.startswith("PYTHONPATH=") for tok in cmd.assignments):
            continue  # the author set PYTHONPATH on purpose; -I would ignore it
        args = cmd.args
        if not _isolation_flags(args) & _PYTHONPATH_IGNORING_FLAGS:
            offenders.append(" ".join([word.text, *args[:3]]))
    return offenders


def _unisolated_pythons(item: _StageShell) -> list[LintWarning]:
    """At most one warning per unit: its first unisolated interpreter."""
    warnings = []
    for unit in item.units():
        offender = next((o for seg in unit.segments for o in _python_offenders(seg.script)), None)
        if offender is not None:
            warnings.append(
                _warn(
                    item.stage.name,
                    RULE_PYTHON_NOT_ISOLATED,
                    f"`{_snippet(offender)}` lacks -I; a foreign PYTHONPATH "
                    f"sitecustomize runs at startup (use python3 -I -S, or ./bin/py for repo imports)",
                    unit.field,
                )
            )
    return warnings


# ---------------------------------------------------------------------------
# shell-guard-refused
# ---------------------------------------------------------------------------


def _guard_refused(item: _StageShell) -> list[LintWarning]:
    """At most one warning per unit: its first refused construct."""
    warnings = []
    for unit in item.units():
        hit = next(
            ((what, seg) for seg in unit.segments if (what := refused_construct(seg.script))), None
        )
        if hit is not None:
            what, seg = hit
            warnings.append(
                _warn(
                    item.stage.name,
                    RULE_GUARD_REFUSED,
                    f"{what} in shell (`{_snippet(seg.text)}`) is refused by the Bash guard "
                    f"hook; use a script file or one command per call",
                    unit.field,
                )
            )
    return warnings


# ---------------------------------------------------------------------------
# validate-stage-writes-output
# ---------------------------------------------------------------------------


def _validate_writes_output(stage: StageSpec) -> list[LintWarning]:
    from workflow.models import StageKind

    if stage.kind != StageKind.validate:
        return []
    m = _WRITE_INSTRUCTION_RE.search(stage.description)
    if m is None:
        return []
    return [
        _warn(
            stage.name,
            RULE_VALIDATE_WRITES_OUTPUT,
            f"kind: validate appends a findings-array block that competes with "
            f"`{_snippet(m.group(0))}`; use kind: execute",
        )
    ]
