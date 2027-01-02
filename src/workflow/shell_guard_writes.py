"""Which commands write, by the destructive-bash guard's own test.

Mirrors the write-target scan in the guard's hooks (``_bash_write_targets.py``
and its "Written" table in the hooks README): the plain mutating commands, and
the ones whose flags decide it -- ``sed -i``, ``patch``, ``find -delete`` /
``-fprint``, and a shell reading its program from stdin. :func:`_find_parts`
also splits out the ``find -exec`` bodies that
:func:`workflow.shell_guard._inner_script` judges as commands of their own.
"""

from __future__ import annotations

from collections.abc import Callable

from .shell_guard_args import _SHELLS, _shell_reads_stdin
from .shell_lex import ShellToken
from .shell_model import SimpleCommand

# Commands the real destructive-bash guard treats as write targets (see the
# "Written" table in the hooks README), matched by basename as the
# guard resolves them. A loop whose body calls none of these, and contains no
# output redirection, is read-only and the guard allows it outright
# (guard-contract.yaml: "for f in src/*.py; do wc -l "$f"; done"). `sed` and
# `patch` are handled separately in _is_mutating because the guard's own
# contract for them is conditional on their flags, not on the bare command
# name -- see the "Written" table's `sed` and `patch` rows.
_MUTATING_COMMANDS = frozenset(
    {
        "rm",
        "rmdir",
        "unlink",
        "shred",
        "chmod",
        "chown",
        "chgrp",
        "mv",
        "cp",
        "ln",
        "install",
        "touch",
        "tee",
        "truncate",
        "dd",
        "mkdir",
    }
)
# h_find's actions (_bash_write_targets.py _FIND_OUTPUTS and _FIND_EXECS):
# -delete acts on the roots, -fprint* write a file, -exec* run a command.
_FIND_WRITE_ACTIONS = frozenset({"-delete", "-fprint", "-fprint0", "-fls", "-fprintf"})
_FIND_EXEC_ACTIONS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
_FIND_EXEC_ENDS = frozenset({";", "+"})


def _has_sed_in_place(args: list[str]) -> bool:
    """True when a ``sed`` command's own *args* carry ``-i``/``--in-place``.

    The guard's "Written" table blocks `sed` operands only with `-i`/`--in-place`
    present -- a plain `sed -n ...` is a read. `-i` can appear bare, clustered
    with other short flags (`-ie`), or with an attached suffix (`-i.bak`).
    """
    for tok in args:
        if tok == "--in-place" or tok.startswith("--in-place="):
            return True
        if tok.startswith("-") and not tok.startswith("--") and "i" in tok[1:]:
            return True
    return False


def _patch_output_flag(arg: str, next_arg: str | None) -> bool:
    """True when *arg* (and optionally *next_arg*) is a safe-output flag for ``patch``.

    Accepted forms: ``--dry-run`` (exact), ``-o FILE`` / ``--output FILE``,
    ``--output=FILE``, or ``-o`` in a short cluster that either has an attached
    value (``-o/tmp/out``) or has a following word (``-Ro FILE``).
    """
    if arg == "--dry-run":
        return True
    if arg in ("-o", "--output") and next_arg is not None:
        return True
    if arg.startswith("--output="):
        return True
    if arg.startswith("-") and not arg.startswith("--") and "o" in arg[1:]:
        o_pos = arg.index("o", 1)
        if o_pos < len(arg) - 1:  # attached value: -o/tmp/out
            return True
        if next_arg is not None:  # last letter, next word is the value: -Ro FILE
            return True
    return False


def _patch_mutates(cmd: SimpleCommand) -> bool:
    """`patch` writes the files named inside the diff unless ``--dry-run`` or ``-o FILE``.

    The guard's option check is exact, not prefix-based:

    * ``--dry-run`` must match literally; ``--dry-running`` does not qualify.
    * ``-o`` / ``--output`` require a value (the next argument, or attached with
      ``=``); a lone ``-o`` with no operand is a malformed invocation that the
      guard refuses.
    * ``-o`` can also appear in a combined cluster such as ``-Ro FILE``.
    """
    args = cmd.args
    return not any(
        _patch_output_flag(args[i], args[i + 1] if i + 1 < len(args) else None)
        for i in range(len(args))
    )


def _find_parts(cmd: SimpleCommand) -> tuple[list[str], list[tuple[ShellToken, ...]]]:
    """A ``find`` expression split into its own words and each ``-exec``-style body.

    Mirrors ``_find_expression``/``_find_exec`` in _bash_write_targets.py: a
    body runs from ``-exec``/``-execdir``/``-ok``/``-okdir`` to its ``;`` or
    ``+``, and its words are not find's own (``-exec grep -delete x \\;``
    deletes nothing).
    """
    args = cmd.arguments
    own: list[str] = []
    bodies: list[tuple[ShellToken, ...]] = []
    i = 0
    while i < len(args):
        word = args[i].text
        i += 1
        if word not in _FIND_EXEC_ACTIONS:
            own.append(word)
            continue
        end = next((j for j in range(i, len(args)) if args[j].text in _FIND_EXEC_ENDS), len(args))
        bodies.append(args[i:end])
        i = end + 1
    return own, bodies


def _find_writes(cmd: SimpleCommand) -> bool:
    """h_find: ``-delete`` acts on the roots, and ``-fprint``-style actions write a file.

    Known approximation: the guard also refuses a find whose root or
    expression word is decided at run time (``find "$p" -name x``), since it
    could be ``-delete``; this rule judges only the literal action words.
    """
    return any(word in _FIND_WRITE_ACTIONS for word in _find_parts(cmd)[0])


# Commands whose arguments, not their name, decide whether they write.
_ARGUMENT_CHECKS: dict[str, Callable[[SimpleCommand], bool]] = {
    "sed": lambda cmd: _has_sed_in_place(cmd.args),
    "gsed": lambda cmd: _has_sed_in_place(cmd.args),
    "patch": _patch_mutates,
    "find": _find_writes,
    **dict.fromkeys(_SHELLS, _shell_reads_stdin),
}


def _is_mutating(cmd: SimpleCommand) -> bool:
    """True when *cmd* writes anything, by the guard's own test.

    The guard refuses a loop whose body calls a command from its "Written"
    table or redirects output (``>``, ``>>``; not ``2>&1``, not a ``>``
    comparison inside ``[[ ]]``). `sed` is refused only with `-i`/`--in-place`,
    `patch` unless `--dry-run` or `-o FILE` is present, `find` with
    ``-delete`` or ``-fprint``, and a shell reading its program from stdin.
    What ``find -exec`` and ``sh -c`` run is judged as commands of its own
    (see :func:`workflow.shell_guard._expanded`). This is deliberately narrower
    than the guard's full write-target parser -- it is enough to stop flagging
    the read-only loops the guard actually allows.
    """
    if any(r.writes for r in cmd.redirects) or cmd.name in _MUTATING_COMMANDS:
        return True
    check = _ARGUMENT_CHECKS.get(cmd.name)
    return check is not None and check(cmd)
