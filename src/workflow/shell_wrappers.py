"""Wrapper commands (``env``, ``sudo``, ``timeout`` ...): finding the program they run.

:data:`WRAPPER_NAMES` is the one wrapper vocabulary, so the segment extractor
in ``shell_classify`` recognises exactly the wrappers :func:`command_from_words`
and ``shell_parse`` see through.
"""

from __future__ import annotations

from dataclasses import dataclass

from .shell_lex import ShellToken as _ShellToken
from .shell_model import SimpleCommand

__all__ = [
    "WRAPPER_NAMES",
    "command_from_words",
]


@dataclass(frozen=True)
class _Wrapper:
    """How a wrapper command's own options are laid out before the command it runs."""

    value_opts: str = ""  # short options whose value is attached or the next word
    long_value_opts: tuple[str, ...] = ()  # long options whose value may be the next word
    lookup_opts: str = ""  # options that make it run nothing (``command -v``)
    leading_operands: int = 0  # operands before the command (``timeout``'s duration)
    takes_assignments: bool = False  # ``env NAME=value cmd``
    split_opts: str = ""  # value options whose value is the command line (``env -S``)
    long_split_opts: tuple[str, ...] = ()  # the same, spelled long (``--split-string``)


_TIMEOUT = _Wrapper(value_opts="sk", long_value_opts=("signal", "kill-after"), leading_operands=1)
# Mirrors the wrapper handlers in .claude/hooks/_bash_write_targets.py, which
# the Bash guard uses to find the command a wrapper runs.
_WRAPPERS: dict[str, _Wrapper] = {
    "env": _Wrapper(
        value_opts="uCSP",
        long_value_opts=("unset", "chdir", "split-string"),
        takes_assignments=True,
        split_opts="S",
        long_split_opts=("split-string",),
    ),
    "command": _Wrapper(lookup_opts="vV"),
    "builtin": _Wrapper(),
    "nohup": _Wrapper(),
    "exec": _Wrapper(value_opts="a"),
    "nice": _Wrapper(value_opts="n", long_value_opts=("adjustment",)),
    "stdbuf": _Wrapper(value_opts="ioe", long_value_opts=("input", "output", "error")),
    "time": _Wrapper(value_opts="of", long_value_opts=("output", "format")),
    "timeout": _TIMEOUT,
    "gtimeout": _TIMEOUT,
    "sudo": _Wrapper(
        value_opts="ugCDhprtTUc",
        lookup_opts="lvK",
        long_value_opts=("user", "group", "chdir", "host", "prompt", "role", "type", "other-user"),
    ),
    "doas": _Wrapper(value_opts="uC"),
    "xargs": _Wrapper(
        value_opts="IELnPsda",
        long_value_opts=(
            "arg-file",
            "delimiter",
            "max-args",
            "max-procs",
            "max-chars",
            "process-slot-var",
        ),
    ),
}
# The wrapper vocabulary, derived from the table above so the segment
# extractor in shell_classify recognises exactly the wrappers this parser sees
# through -- one list, not two that drift apart.
WRAPPER_NAMES: frozenset[str] = frozenset(_WRAPPERS)


# _option_width's answer for an option whose value is the command line itself.
_SPLITS = -1


def _short_option_width(word: str, spec: _Wrapper) -> int | None:
    """Words consumed by the short-option cluster *word*; None when it runs nothing.

    The first value letter ends the cluster, as in getopt: ``-iS`` is ``-i``
    then ``-S``, while ``-uS`` is ``-u`` with the value ``S``.
    """
    for k, ch in enumerate(word[1:], start=1):
        if ch in spec.lookup_opts:
            return None
        if ch in spec.split_opts:
            return _SPLITS
        if ch in spec.value_opts:
            return 1 if k + 1 < len(word) else 2
    return 1


def _long_option_name(raw: str, spec: _Wrapper) -> str:
    """*raw* resolved as GNU getopt does: a unique prefix of a known long option names it.

    Mirrors ``_long_name`` in _bash_write_targets.py, so ``env --split`` is
    ``--split-string``.
    """
    known = spec.long_value_opts
    if raw in known:
        return raw
    matches = [name for name in known if raw and name.startswith(raw)]
    return matches[0] if len(matches) == 1 else raw


def _option_width(word: str, spec: _Wrapper) -> int | None:
    """Words the wrapper option *word* consumes: 0 when it is not an option.

    :data:`_SPLITS` when the option's value is the command line to run.
    """
    if word == "-":
        return 1
    if word.startswith("--"):
        raw, eq, _ = word[2:].partition("=")
        name = _long_option_name(raw, spec)
        if name in spec.long_split_opts:
            return _SPLITS
        return 2 if not eq and name in spec.long_value_opts else 1
    if word.startswith("-"):
        return _short_option_width(word, spec)
    return 0


@dataclass(frozen=True)
class _Resolved:
    """Where a wrapper chain leads: the program word, and what the wrappers set."""

    index: int  # index of the program word; -1 when nothing runs
    assigned: list[_ShellToken]  # env's NAME=value operands
    split_string: bool = False  # a wrapper splits a string into the command line


def _skip_wrapper(words: tuple[_ShellToken, ...], i: int, spec: _Wrapper) -> _Resolved:
    """The command a wrapper at ``words[i - 1]`` runs, plus any env assignments."""
    while i < len(words) and words[i].text != "--":
        width = _option_width(words[i].text, spec)
        if width is None:
            return _Resolved(-1, [])
        if width == _SPLITS:
            return _Resolved(-1, [], split_string=True)
        if not width:
            break
        i += width
    if i < len(words) and words[i].text == "--":
        i += 1
    assigned = []
    while spec.takes_assignments and i < len(words) and words[i].assigned_name:
        assigned.append(words[i])
        i += 1
    i += spec.leading_operands
    return _Resolved(i if i < len(words) else -1, assigned)


def _resolve_command(words: tuple[_ShellToken, ...]) -> _Resolved:
    """The program word after any wrappers (index -1 for none), and env's assignments."""
    i = 0
    assigned: list[_ShellToken] = []
    while 0 <= i < len(words):
        spec = _WRAPPERS.get(words[i].text.rsplit("/", 1)[-1])
        if spec is None:
            return _Resolved(i, assigned)
        step = _skip_wrapper(words, i + 1, spec)
        assigned.extend(step.assigned)
        if step.split_string:
            return _Resolved(-1, assigned, split_string=True)
        i = step.index
    return _Resolved(-1, assigned)


def command_from_words(
    words: tuple[_ShellToken, ...], in_loop: bool = False, depth: int = 0
) -> SimpleCommand:
    """A :class:`SimpleCommand` for *words* that some other command runs.

    For argv a command hands on rather than shell text -- ``find -exec``'s
    body. Wrappers are resolved exactly as for a parsed command; there are no
    redirects, since the shell never sees these words as a command line.
    """
    resolved = _resolve_command(words)
    return SimpleCommand(
        words,
        tuple(resolved.assigned),
        (),
        resolved.index,
        in_loop,
        depth=depth,
        split_string=resolved.split_string,
    )
