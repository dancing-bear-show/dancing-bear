"""Shell option parsing for the destructive-bash guard parity check.

Answers, for a ``sh``/``bash``/``zsh`` command line: does it carry ``-c``
(its first operand is code) or ``-s`` (its program comes from stdin), and is
that operand free of run-time expansions? Mirrors ``h_shell`` and
``_OptReader`` in the guard's write-target scan (``_bash_write_targets.py``
under the hooks directory). :mod:`workflow.shell_guard` and
:mod:`workflow.shell_guard_writes` build on it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .shell_lex import ShellToken
from .shell_model import SimpleCommand

# Shells whose ``-c`` string both guards treat as code: h_shell in the
# write-target scan, and the nested-shell check in block-destructive-bash.sh
# (which adds fish).
_SHELLS = frozenset({"sh", "bash", "zsh", "ksh", "dash", "fish"})
# h_shell's option spec: short letters and long names that take a value.
_SHELL_SHORT_VALUE = "oO"
_SHELL_LONG_VALUE = ("rcfile", "init-file")
# block-destructive-bash.sh's nested-shell regex: after the shell name, any
# run of letter-only clusters, then one ending in ``c``.
_LETTER_CLUSTER_RE = re.compile(r"-[a-zA-Z]*")
_NESTED_C_CLUSTER_RE = re.compile(r"-[a-zA-Z]*c")


@dataclass(frozen=True)
class _ShellArgs:
    """What a ``sh``/``bash``/``zsh`` command line asks the shell to run."""

    has_c: bool  # -c: the first operand is shell code
    has_s: bool  # -s: the program comes from stdin; operands are its arguments
    operand: str | None  # the first operand: the -c string, or a script file
    operand_static: bool = True  # False when the operand token contains substitutions


def _drop_plus_options(args: list[str]) -> list[str]:
    """*args* without ``+o NAME``/``+O NAME`` pairs and other ``+x`` words.

    Mirrors ``_drop_plus_options`` in _bash_write_targets.py, which removes
    them anywhere in the list before option parsing.
    """
    kept: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg.startswith("+") and len(arg) > 1:
            i += 2 if arg in ("+o", "+O") else 1
            continue
        kept.append(arg)
        i += 1
    return kept


def _takes_long_value(raw: str) -> bool:
    """True when ``--raw`` (no ``=``) names a value-taking long option.

    GNU getopt accepts a unique prefix, as ``_long_name`` does in the guard.
    """
    if raw in _SHELL_LONG_VALUE:
        return True
    matches = [name for name in _SHELL_LONG_VALUE if raw and name.startswith(raw)]
    return len(matches) == 1


_DQUOTE_ESCAPE_CHARS = frozenset(("$", "`", '"', "\\", "\n"))


def _scan_double_quoted(raw: str, start: int) -> tuple[bool, int]:
    """Scan a double-quoted span beginning just after the opening ``"``.

    Returns ``(dynamic, end)`` where *dynamic* is True when an unescaped ``$``
    or backtick was found, and *end* is the index of the character after the
    closing ``"`` (or ``len(raw)`` if unterminated).

    Inside ``"..."``: single quotes are literal; ``$`` and backtick expand;
    backslash only escapes ``$``, ``\\```, ``"``, ``\\``, and newline.
    """
    i = start
    while i < len(raw):
        ch = raw[i]
        if ch == '"':
            return False, i + 1
        if ch == "\\" and i + 1 < len(raw) and raw[i + 1] in _DQUOTE_ESCAPE_CHARS:
            i += 2
            continue
        if ch in ("$", "`"):
            return True, i + 1
        i += 1
    return False, len(raw)


def _raw_has_dynamic_expansion(raw: str) -> bool:
    """True when *raw* (a word's source spelling) contains an unprotected ``$`` or backtick.

    Single-quoted sections (``'...'``) and backslash escapes protect their content
    from expansion, so ``'$x'`` and ``\\$x`` are literal.  An unescaped, unquoted
    ``$`` or an unescaped ``$`` inside double quotes causes a run-time expansion,
    making the operand non-static.

    Double-quote state is tracked separately: inside ``"..."``, a single quote
    is a literal character (not a quote), so ``"'$CMD'"`` is dynamic because
    ``$CMD`` expands.  Inside double quotes, backslash only escapes ``$``,
    ``\\```, ``"``, ``\\``, and newline; other backslashes are literal.
    """
    in_single = False
    i = 0
    while i < len(raw):
        ch = raw[i]
        if in_single:
            if ch == "'":
                in_single = False
        elif ch == "'":
            in_single = True
        elif ch == '"':
            dynamic, i = _scan_double_quoted(raw, i + 1)
            if dynamic:
                return True
            continue
        elif ch == "\\":
            i += 2  # skip the escaped character
            continue
        elif ch in ("$", "`"):
            return True
        i += 1
    return False


def _operand_is_static(operand: str | None, tokens: tuple[ShellToken, ...] | None) -> bool:
    """False when *operand* contains any run-time expansion (``$VAR``, ``$(…)``, etc.).

    Matches *operand* (the text of the first non-option argument) against
    *tokens* to recover the original raw spelling, then delegates to
    :func:`_raw_has_dynamic_expansion`. ``ShellToken.subs`` covers ``$(…)``
    and backticks; the raw scan also catches plain ``$VAR`` and ``${VAR}``.

    This mirrors the guard's ``text_of()``, which returns ``None`` for any word
    that contains an ``Unknown`` slot (any unquoted or double-quoted ``$`` expansion).
    """
    if operand is None or tokens is None:
        return True
    tok = next((t for t in tokens if t.text == operand), None)
    if tok is None:
        return True
    return not (tok.subs or _raw_has_dynamic_expansion(tok.raw))


def _cluster_letters(arg: str) -> tuple[str, bool]:
    """Flag letters of the short cluster *arg*, and whether it takes the next word.

    A value letter (``o``/``O``) ends the cluster: the rest of the word is
    its value (``-oc`` sets option ``c``), or the next word is when nothing
    follows it (``-eo pipefail``). Mirrors the guard's ``_OptReader._cluster``.
    """
    for k, ch in enumerate(arg[1:], start=1):
        if ch in _SHELL_SHORT_VALUE:
            return arg[1:k], k == len(arg) - 1
    return arg[1:], False


def _shell_args(
    args: list[str],
    tokens: tuple[ShellToken, ...] | None = None,
) -> _ShellArgs:
    """The ``-c``/``-s`` flags and first operand of a shell's own argument list.

    Reads options the way h_shell does (getopt, stopping at the first
    operand): letters combine in clusters (``-es``, ``-ec``), ``-o``/``-O``
    and ``--rcfile``/``--init-file`` take a value, and ``--`` ends options.

    When *tokens* is supplied (the full ``arguments`` tuple before
    ``_drop_plus_options`` strips some away), ``operand_static`` is False
    for a ``-c`` operand that contains variable or command substitutions --
    the guard's ``text_of()`` refuses those because it cannot inspect the
    string the shell will actually run.
    """
    args = _drop_plus_options(args)
    letters = ""
    i = 0
    while i < len(args) and args[i].startswith("-") and args[i] != "-":
        arg = args[i]
        i += 1
        if arg == "--":
            break
        if arg.startswith("--"):
            raw, eq, _ = arg[2:].partition("=")
            i += 1 if not eq and _takes_long_value(raw) else 0
            continue
        cluster, takes_next = _cluster_letters(arg)
        letters += cluster
        i += 1 if takes_next else 0
    operand = args[i] if i < len(args) else None
    static = _operand_is_static(operand, tokens)
    return _ShellArgs("c" in letters, "s" in letters, operand, static)


def _shell_reads_stdin(cmd: SimpleCommand) -> bool:
    """h_shell refuses a shell with no ``-c`` and no script: its program comes from stdin.

    ``-s`` in any cluster (``-s``, ``-es``) says so even with operands, which
    are then the program's arguments; ``-c`` wins when both are given.
    """
    shell = _shell_args(cmd.args)
    return not shell.has_c and (shell.has_s or shell.operand is None)


def _has_nested_c_cluster(args: list[str]) -> bool:
    """block-destructive-bash.sh's test for ``sh -c``: a ``c``-ending letter cluster.

    Its regex accepts only letter clusters before it, so ``bash -ec x``
    matches while ``bash -o pipefail -c x`` and ``bash --norc -c x`` do not
    (h_shell still parses those strings; see :func:`workflow.shell_guard._inner_script`).
    """
    for arg in args:
        if _NESTED_C_CLUSTER_RE.fullmatch(arg):
            return True
        if not _LETTER_CLUSTER_RE.fullmatch(arg):
            return False
    return False
