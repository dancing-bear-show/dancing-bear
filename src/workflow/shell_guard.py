"""Bash guard parity: which shell constructs the destructive-bash guard refuses.

The ``shell-guard-refused`` rule in ``linter_shell`` asks one question of each
parsed script -- :func:`refused_construct` -- and this module answers it the
way the guard does. It mirrors ``.claude/hooks/_bash_write_targets.py`` (the
write-target scan: shell option parsing, stdin shells, ``sh -c`` strings,
``find -exec`` bodies, and which commands write) and the nested-shell check in
``block-destructive-bash.sh`` (``eval``, ``sh -c`` clusters, ``xargs`` into a
shell). The hooks are the source of truth; each helper names the guard
function it follows. Shell option parsing lives in :mod:`shell_guard_args` and
the which-commands-write test in :mod:`shell_guard_writes`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator

from .shell_guard_args import (
    _SHELLS,
    _has_nested_c_cluster,
    _shell_args,
    _shell_reads_stdin,
)
from .shell_guard_writes import _find_parts, _is_mutating
from .shell_lex import MAX_DEPTH
from .shell_model import ShellScript, SimpleCommand
from .shell_parse import parse_shell
from .shell_wrappers import command_from_words

__all__ = ["refused_construct"]

# The shells h_shell handles (its HANDLERS entries): fish is not one, so the
# guard never refuses a fish reading stdin.
_STDIN_CHECKED_SHELLS = _SHELLS - {"fish"}


def _inner_script(cmd: SimpleCommand) -> ShellScript | None:
    """What *cmd* runs from its arguments: ``find -exec`` bodies and ``sh -c`` strings.

    Mirrors ``_find_exec`` and ``h_shell`` in _bash_write_targets.py, which
    parse and judge both. Each inner command stays in its parent's loop. As
    in the guard, an ``sh -c`` string is one nesting level deeper than the
    command running it, while a ``find -exec`` body is judged at its own.
    """
    if cmd.name == "find":
        bodies = _find_parts(cmd)[1]
        return ShellScript(
            tuple(command_from_words(body, cmd.in_loop, cmd.depth) for body in bodies),
            (),
            (),
            max_depth=cmd.depth,
        )
    if cmd.name in _SHELLS:
        shell = _shell_args(cmd.args, cmd.arguments)
        if shell.has_c and shell.operand is not None and shell.operand_static:
            return parse_shell(shell.operand, in_loop=cmd.in_loop, depth=cmd.depth + 1)
    return None


def _expanded(script: ShellScript) -> ShellScript:
    """*script*'s commands, each followed by the commands it runs from its arguments.

    ``max_depth`` covers the inner scripts too, so nesting past the guard's
    ``MAX_DEPTH`` -- which :func:`parse_shell` stops at and records rather
    than drops -- surfaces as ``too_deep`` instead of being cut off silently.
    The heredocs of every inner ``sh -c`` string are carried up as well: the
    guard parses that string like any other command line, so an expanding
    heredoc inside it is refused just as one outside it is.
    Iterative, because ``find -exec`` bodies nest without a depth bound.
    """
    commands: list[SimpleCommand] = []
    heredocs = list(script.heredocs)
    max_depth = script.max_depth
    too_nested = script.too_nested
    pending: list[Iterator[SimpleCommand]] = [iter(script.commands)]
    while pending:
        cmd = next(pending[-1], None)
        if cmd is None:
            pending.pop()
            continue
        commands.append(cmd)
        inner = _inner_script(cmd)
        if inner is not None:
            max_depth = max(max_depth, inner.max_depth)
            too_nested = too_nested or inner.too_nested
            heredocs.extend(inner.heredocs)
            pending.append(iter(inner.commands))
    return ShellScript(
        tuple(commands),
        tuple(heredocs),
        script.loop_variables,
        script.comments,
        max_depth,
        too_nested,
    )


def _is_nested_shell(cmd: SimpleCommand) -> bool:
    """A command block-destructive-bash.sh refuses anywhere, loop or not.

    Its "Nested shell evaluation: fail closed" check blocks ``eval``, a
    bare-named shell with a ``c``-ending option cluster (see
    :func:`workflow.shell_guard_args._has_nested_c_cluster`), and ``xargs`` into a
    shell, without inspecting the string. A path-qualified ``/bin/sh -c``
    escapes that check (README "Known gaps"); its string is judged through
    :func:`_expanded` instead, as _bash_write_targets.py does.
    """
    word = cmd.word
    if word is None:
        return False
    if cmd.name == "eval":
        return True
    if cmd.name not in _SHELLS:
        return False
    if any(w.text.rsplit("/", 1)[-1] == "xargs" for w in cmd.words[: cmd.command_index]):
        return True
    return "/" not in word.text and _has_nested_c_cluster(cmd.args)


def _has_opaque_c_string(cmd: SimpleCommand) -> bool:
    """True when a path-qualified shell uses ``-c`` with a dynamic (non-static) operand.

    block-destructive-bash.sh's nested-shell check does not inspect path-qualified
    programs (``/bin/sh``), so _bash_write_targets.py's h_shell takes over. h_shell
    calls ``text_of()`` on the ``-c`` operand, which refuses the command when the
    operand contains substitutions because it cannot read the code that will run.
    A bare-named shell is already refused by :func:`_is_nested_shell` before this.
    """
    word = cmd.word
    if word is None or "/" not in word.text or cmd.name not in _SHELLS:
        return False
    shell = _shell_args(cmd.args, cmd.arguments)
    return shell.has_c and shell.operand is not None and not shell.operand_static


def _any_command(test: Callable[[SimpleCommand], bool]) -> Callable[[ShellScript], bool]:
    """A script-level check that holds when *test* holds for any of its commands."""
    return lambda script: any(test(cmd) for cmd in script.commands)


# Refusal rules in the order the guard reports them: (message, test). The first
# rule whose test holds for the expanded script names the refused construct.
_REFUSALS: tuple[tuple[str, Callable[[ShellScript], bool]], ...] = (
    ("heredoc", lambda script: any(not doc.quoted and doc.subs for doc in script.heredocs)),
    (f"nesting deeper than {MAX_DEPTH}", lambda script: script.too_deep),
    ("expansions nested too deeply to parse", lambda script: script.too_nested),
    ("eval/sh -c", _any_command(lambda cmd: _is_nested_shell(cmd) or _has_opaque_c_string(cmd))),
    ("env -S", _any_command(lambda cmd: bool(cmd.split_string))),
    ("loop", _any_command(lambda cmd: cmd.in_loop and _is_mutating(cmd))),
    (
        "shell reading its program from stdin",
        _any_command(lambda cmd: cmd.name in _STDIN_CHECKED_SHELLS and _shell_reads_stdin(cmd)),
    ),
)


def refused_construct(script: ShellScript) -> str:
    """Name the guard-refused construct in *script*, or "" when there is none.

    A heredoc is refused only when its delimiter is unquoted and its body
    runs a substitution: the guard cannot inspect what that expands to. A
    quoted delimiter (``<<'EOF'``) makes the body inert, and a static body
    has nothing to expand -- the guard's contract allows both. Heredocs
    inside an ``sh -c`` string count too (see :func:`_expanded`).

    ``env -S``/``--split-string`` is refused anywhere: h_env in
    _bash_write_targets.py cannot see the command line that string becomes.

    A shell reading its program from stdin (``bash -s name``, ``/bin/bash <
    script``, ``cmd | sh``) is refused anywhere: h_shell in
    _bash_write_targets.py cannot inspect that program. Inside a loop it is
    reported as the loop, as before.

    Nesting deeper than the guard's ``MAX_DEPTH`` is refused whether or not
    a loop is involved: _bash_write_targets.py raises ``ParseError`` for the
    whole command there, and ``analyse_command`` turns that into a refusal.
    Only substitutions and nested shell strings count toward that bound;
    ``${...}`` and arithmetic do not. Expansions nested past the parser's own
    recursion bound (``MAX_EXPANSION_NEST``) were not read, so they are
    refused too, under a message of their own: the guard fails on
    RecursionError at a similar depth and refuses the command.
    """
    expanded = _expanded(script)
    return next((message for message, refused in _REFUSALS if refused(expanded)), "")
