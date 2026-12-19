"""Value types for parsed shell text: commands, redirects, loop variables, scripts.

:class:`SimpleCommand` is the one model of "which word is the program" that
every rule in ``linter_shell`` asks about; :class:`ShellScript` collects every
command, heredoc, loop variable and comment in a piece of shell text.
:func:`shell_parse.parse_shell` builds them. Each command and loop variable
records the child shell it runs in (:attr:`SimpleCommand.subshell`), so a
binding made inside ``$(...)`` or ``( ... )`` is not mistaken for one the
enclosing shell can see.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .shell_lex import MAX_DEPTH as _MAX_DEPTH
from .shell_lex import Heredoc as _Heredoc
from .shell_lex import ShellToken as _ShellToken
from .shell_lex import Span as _Span

__all__ = [
    "LoopVariable",
    "Redirect",
    "ShellScript",
    "SimpleCommand",
]

_WRITE_REDIRECTS = frozenset({">", ">>", ">|", "&>", "&>>", "<>", ">&"})
# ``2>&1`` / ``>&-`` duplicate or close a descriptor; they write no file.
_FD_TARGET_RE = re.compile(r"\d+-?|-")


@dataclass(frozen=True)
class Redirect:
    """A redirection operator and the word it applies to."""

    op: str
    target: str

    @property
    def writes(self) -> bool:
        """True when this redirect opens a file for writing."""
        if self.op not in _WRITE_REDIRECTS:
            return False
        return not (self.op == ">&" and _FD_TARGET_RE.fullmatch(self.target))


@dataclass(frozen=True)
class SimpleCommand:
    """One simple command, with the word that selects its program identified."""

    words: tuple[_ShellToken, ...]  # every word after the leading assignments
    assignments: tuple[_ShellToken, ...]  # leading NAME=value words, and any env sets
    redirects: tuple[Redirect, ...]
    command_index: int  # index in *words* of the program that runs; -1 for none
    in_loop: bool = False  # inside a for/while/until body (do ... done)
    # The innermost child shell this command runs in -- the body of a $(...),
    # backtick, <(...)/>(...) substitution, or a ( ... ) group -- or None for
    # the shell the text runs in. Pipeline members are not modelled as child
    # shells (bash's default, lastpipe off, forks every member): treating
    # them as the parent errs toward seeing a binding, never toward inventing
    # a missing one.
    subshell: _Span | None = None
    # Parsers the Bash guard nests to reach this command: one per enclosing
    # $(...), backtick, <(...)/>(...) substitution or ``sh -c`` string.
    depth: int = 0
    # A wrapper splits one string into the command line it runs (``env -S``,
    # ``env --split-string``), so what runs cannot be read from the words.
    split_string: bool = False
    # True when this command runs whenever its shell does and nothing masks
    # its exit status there: it is outside every compound command (if, while,
    # until, for, select, case, { } and function bodies), not a pipeline
    # member, not negated by ``!`` or run by ``coproc``, not backgrounded with
    # ``&``, not after ``||``, and not followed by ``||`` unless ``exit`` or
    # ``return`` comes next. Judged within :attr:`subshell`: a command in a
    # ``$(...)`` is unconditional within that child shell. False for words a
    # command hands on (:func:`command_from_words`).
    unconditional: bool = False

    @property
    def word(self) -> _ShellToken | None:
        """The word naming the program, after any wrappers; None when nothing runs."""
        return self.words[self.command_index] if self.command_index >= 0 else None

    @property
    def name(self) -> str:
        """The program's basename, as the guard resolves it (``/bin/rm`` -> ``rm``)."""
        word = self.word
        return word.text.rsplit("/", 1)[-1] if word is not None else ""

    @property
    def arguments(self) -> tuple[_ShellToken, ...]:
        """The words after the program word: this command's operands and options only."""
        return self.words[self.command_index + 1 :] if self.command_index >= 0 else ()

    @property
    def args(self) -> list[str]:
        return [tok.text for tok in self.arguments]


@dataclass(frozen=True)
class LoopVariable:
    """The variable a ``for``/``select`` header binds, and the child shell it is bound in."""

    name: str
    subshell: _Span | None = None  # as for SimpleCommand.subshell


@dataclass(frozen=True)
class ShellScript:
    """Every simple command, heredoc, loop variable, and comment in a piece of shell text."""

    commands: tuple[SimpleCommand, ...]
    heredocs: tuple[_Heredoc, ...]
    loop_variables: tuple[LoopVariable, ...]
    # (start, end) of each comment: a ``#`` that begins a word, outside quotes
    # and heredoc bodies, through the end of its line. ``a#b`` and ``${#x}``
    # are not comments.
    comments: tuple[_Span, ...] = ()
    # The deepest nesting level parsed (see SimpleCommand.depth). Past
    # MAX_DEPTH parsing stops, and this records that it did.
    max_depth: int = 0
    # Lexical nesting passed MAX_EXPANSION_NEST, so the rest was not read.
    too_nested: bool = False

    @property
    def too_deep(self) -> bool:
        """True when nesting exceeds the guard's MAX_DEPTH, which it refuses outright."""
        return self.max_depth > _MAX_DEPTH

    def inert_spans(self) -> list[_Span]:
        """(start, end) of each quoted heredoc body: text the shell never expands."""
        return [(d.start, d.start + len(d.body)) for d in self.heredocs if d.quoted]

    def heredoc_spans(self) -> list[_Span]:
        """(start, end) of every heredoc body, quoted or not: data, where quotes are literal."""
        return [(d.start, d.start + len(d.body)) for d in self.heredocs]
