"""Shell command parser: tokenise shell text into simple-command values.

:func:`parse_shell` turns shell text into :class:`SimpleCommand` values -- the
one model of "which word is the program" every rule in ``linter_shell`` asks
about. It splits on control operators (``;``, ``&&``, ``||``, ``|``, ``&``,
newline, ``(``, ``)``), passes over reserved words (``if``, ``then``, ``do``,
``!``, ``{``, ``time`` ...) and leading ``NAME=value`` words, sees through
wrappers (``env``, ``sudo``, ``xargs``, ``timeout N`` ...; see
:data:`WRAPPER_NAMES`), recurses into
``$(...)``, backticks and ``<(...)`` -- also where they sit inside a
``${...}`` or arithmetic body -- and reads heredoc bodies as data rather
than as commands. shlex cannot do this: it reports no offsets, strips the
quotes that tell ``"rm"`` from ``rm``, and has no notion of heredocs.
This module groups the lexer's tokens into :mod:`shell_model` values. The
value types live in :mod:`shell_model`, wrapper resolution in
:mod:`shell_wrappers`, and the lexer it reads tokens from -- :class:`shell_lex.ShellToken`,
heredocs, and the nesting bounds -- in :mod:`shell_lex`.
"""

from __future__ import annotations

from dataclasses import replace

from .shell_lex import MAX_DEPTH as _MAX_DEPTH
from .shell_lex import ShellToken as _ShellToken
from .shell_lex import Span as _Span
from .shell_lex import _Lexer
from .shell_model import LoopVariable, Redirect, ShellScript, SimpleCommand
from .shell_wrappers import _resolve_command

__all__ = ["parse_shell"]

# Reserved words that open or continue a compound command: the next word is
# still in command position. ``do rm x`` runs ``rm``, not a program ``do``.
_KEEP_START = frozenset(
    {"!", "{", "then", "do", "else", "elif", "if", "while", "until", "time", "coproc"}
)
_COMPOUND_CLOSERS = frozenset({"}", "fi", "done", "esac"})
# Reserved word -> the parser state it opens when met in command position.
_START_STATES = {
    "for": "loop_var",
    "select": "loop_var",  # the header is not a command
    "case": "case_subject",
    "function": "function_name",
    "[[": "test",  # < and > compare inside [[ ]]
}
_CASE_ENDS = frozenset({";;", ";&", ";;&"})
# Reserved words that open a compound command; each _COMPOUND_CLOSERS word
# closes one. A command inside may not run, or not decide the exit status.
_COMPOUND_OPENERS = frozenset({"if", "while", "until", "{", "for", "select", "case"})
# Reserved words whose pipeline's exit status the shell list never sees as a failure.
_STATUS_MASKING_WORDS = frozenset({"!", "coproc"})
# Control operators that mask the exit status of the command before them.
_STATUS_MASKING_OPS = frozenset({"|", "|&", "&", "||"})
_PIPE_OPS = frozenset({"|", "|&"})
# After ``||``, these stop the shell, so the failure on the left still ends it.
_EXITING_COMMANDS = frozenset({"exit", "return"})


class _CommandSplitter:
    """Group a token stream into :class:`SimpleCommand` values.

    Tracks just enough shell grammar to know where each command word sits:
    reserved words, ``for``/``case`` headers, ``[[ ]]`` tests (whose ``<``
    and ``>`` compare rather than redirect), subshells, and loop bodies.
    """

    def __init__(self, in_loop: bool, subshell: _Span | None, depth: int = 0) -> None:
        self.outer_loop = in_loop
        self.subshell = subshell
        self.depth = depth
        self.loop_depth = 0
        self.state = "start"
        self.commands: list[SimpleCommand] = []
        self.loop_variables: list[LoopVariable] = []
        self.nested: list[ShellScript] = []
        # One entry per open "(": (its offset, commands and loop variables
        # recorded before it) for a ( ... ) group; None for a name ( ) definition.
        self._groups: list[tuple[int, int, int] | None] = []
        self._words: list[_ShellToken] = []
        self._assignments: list[_ShellToken] = []
        self._redirects: list[Redirect] = []
        self._redirect_op: str | None = None
        self._in_loop = in_loop
        self._after_time = False
        # What SimpleCommand.unconditional needs: open compound commands, and
        # how the command being read sits in its list and pipeline.
        self._compound = 0
        self._masked = False  # the current pipeline is negated (!) or run by coproc
        self._piped = False  # the current command follows | or |&
        self._after_or = False  # the current command runs only when the one before failed
        self._or_left: int | None = None  # a command followed by ||, until what comes next is known
        self._on_word = {
            "start": self._start_word,
            "after": self._start_word,
            "args": self._words.append,
            "test": self._test_word,
            "loop_var": self._loop_var_word,
            "loop_head": self._loop_head_word,
            "case_subject": self._case_subject_word,
            "case_pattern": self._case_pattern_word,
            "function_name": self._function_name_word,
        }

    @property
    def inside_loop(self) -> bool:
        return self.outer_loop or self.loop_depth > 0

    def feed(self, tok: _ShellToken) -> None:
        for body, offset in tok.subs:
            self.nested.append(
                parse_shell(
                    body, offset, self.inside_loop, (offset, offset + len(body)), self.depth + 1
                )
            )
        if tok.kind == "word" and self._redirect_op is not None:
            self._redirects.append(Redirect(self._redirect_op, tok.text))
            self._redirect_op = None
        elif tok.kind == "word":
            self._on_word[self.state](tok)
        elif tok.kind == "redirect" and self.state != "test":
            self._redirect_op = tok.text
        elif tok.kind == "op":
            self._operator(tok)
        elif tok.kind == "arith":
            self.state = "loop_head" if self.state == "loop_var" else self.state

    def finish(self) -> None:
        if self._words or self._assignments or self._redirects:
            words = tuple(self._words)
            resolved = _resolve_command(words)
            unconditional = not (self._compound or self._masked or self._piped or self._after_or)
            self.commands.append(
                SimpleCommand(
                    words,
                    tuple(self._assignments + resolved.assigned),
                    tuple(self._redirects),
                    resolved.index,
                    self._in_loop,
                    self.subshell,
                    self.depth,
                    resolved.split_string,
                    unconditional,
                )
            )
            self._settle_or(self.commands[-1])
        self._words.clear()
        self._assignments = []
        self._redirects = []
        self._redirect_op = None
        self._in_loop = self.inside_loop
        self._after_time = False

    def _operator(self, tok: _ShellToken) -> None:
        op = tok.text
        if self.state == "test" and op != "\n":
            return  # && || ( ) are test logic inside [[ ]]
        if self.state == "case_pattern":
            self.state = "start" if op == ")" else self.state
            return
        if op == "(" and self.state == "args" and len(self._words) == 1:
            self._words.clear()  # name ( ): a function definition
            self._groups.append(None)
            self.state = "start"
            return
        if op == "(":
            self._groups.append((tok.start, len(self.commands), len(self.loop_variables)))
            return
        before = len(self.commands)
        self.finish()
        self._join(op, before if len(self.commands) > before else None)
        if op == ")":
            self._close_group(tok.start + 1)
            self.state = "after"
        else:
            self.state = "case_pattern" if op in _CASE_ENDS else "start"

    def _join(self, op: str, finished: int | None) -> None:
        """Record what control operator *op* says about the command before it and the next.

        *finished* is the index of the command *op* ended, if it ended one.
        A pipe, ``&`` or ``||`` after a command masks its exit status; a
        ``||`` is settled by what follows it (see :meth:`_settle_or`).
        """
        if finished is not None and op in _STATUS_MASKING_OPS:
            cmd = self.commands[finished]
            self.commands[finished] = replace(cmd, unconditional=False)
            if op == "||" and cmd.unconditional:
                self._or_left = finished
        self._piped = op in _PIPE_OPS
        self._after_or = op == "||" or (self._after_or and self._piped)
        self._masked = self._masked and self._piped  # ! and coproc cover one pipeline

    def _settle_or(self, cmd: SimpleCommand) -> None:
        """``a || exit`` stops the shell when ``a`` fails, so ``a``'s status is not masked."""
        if self._or_left is None:
            return
        if cmd.name in _EXITING_COMMANDS:
            self.commands[self._or_left] = replace(self.commands[self._or_left], unconditional=True)
        self._or_left = None

    def _close_group(self, end: int) -> None:
        """Mark what a closing ( ... ) group recorded as running in that child shell.

        Only entries still at this splitter's own scope move: one already in a
        deeper group, closed earlier, keeps that innermost span.
        """
        group = self._groups.pop() if self._groups else None
        if group is None:
            return
        start, first_command, first_variable = group
        span = (start, end)
        for i in range(first_command, len(self.commands)):
            if self.commands[i].subshell == self.subshell:
                self.commands[i] = replace(self.commands[i], subshell=span)
        for i in range(first_variable, len(self.loop_variables)):
            if self.loop_variables[i].subshell == self.subshell:
                self.loop_variables[i] = replace(self.loop_variables[i], subshell=span)

    def _start_word(self, tok: _ShellToken) -> None:
        word = tok.raw  # only an unquoted word can be a reserved word
        if self._after_time and word == "-p":
            self._after_time = False
            return
        self._after_time = word == "time"
        if word in _KEEP_START:
            self.loop_depth += word == "do"
            self._in_loop = self.inside_loop
            self._compound += word in _COMPOUND_OPENERS
            self._masked = self._masked or word in _STATUS_MASKING_WORDS
        elif word in _COMPOUND_CLOSERS:
            self.loop_depth -= word == "done" and self.loop_depth > 0
            self._close_compound()
            self.state = "after"  # a redirect after `done` still belongs to the loop
        elif word in _START_STATES:
            self._compound += word in _COMPOUND_OPENERS
            self.state = _START_STATES[word]
        elif tok.assigned_name and not self._words:
            self._assignments.append(tok)
        else:
            self._words.append(tok)
            self.state = "args"

    def _test_word(self, tok: _ShellToken) -> None:
        if tok.raw == "]]":
            self.state = "after"

    def _loop_var_word(self, tok: _ShellToken) -> None:
        self.loop_variables.append(LoopVariable(tok.text, self.subshell))
        self.state = "loop_head"

    def _loop_head_word(self, tok: _ShellToken) -> None:
        if tok.raw == "do":  # `for f do ...` needs no separator before `do`
            self.state = "start"
            self._start_word(tok)

    def _case_subject_word(self, tok: _ShellToken) -> None:
        if tok.raw == "in":
            self.state = "case_pattern"

    def _case_pattern_word(self, tok: _ShellToken) -> None:
        if tok.raw == "esac":
            self._close_compound()
            self.state = "after"

    def _close_compound(self) -> None:
        self._compound = max(self._compound - 1, 0)

    def _function_name_word(self, tok: _ShellToken) -> None:
        self.state = "start"


def parse_shell(
    text: str, base: int = 0, in_loop: bool = False, subshell: _Span | None = None, depth: int = 0
) -> ShellScript:
    """Every simple command in shell *text*, including those in substitutions.

    Offsets in the result are positions in *text* plus *base*. *in_loop*
    marks every command as inside a loop body (a substitution within one);
    *subshell* is the child shell *text* runs in, None for the outermost.
    *depth* is how many parsers enclose *text* (see SimpleCommand.depth).
    Past :data:`shell_lex.MAX_DEPTH` nothing is parsed and the result's ``too_deep``
    is set: the guard refuses there, so the text is reported, not dropped.
    The lexer sets it too when substitutions nest past that bound within
    *text*, and sets ``too_nested`` when any construct, ``${...}`` and
    arithmetic included, nests past :data:`shell_lex.MAX_EXPANSION_NEST` (see
    :class:`shell_lex._Lexer`), so no input recurses without limit.
    """
    if depth > _MAX_DEPTH:
        return ShellScript((), (), (), (), max_depth=depth)
    # Every substitution is also a nesting level, so a body parsed at *depth*
    # sat at least that many levels deep in the text that contained it.
    lexer = _Lexer(text, base, depth=depth, nest=depth)
    splitter = _CommandSplitter(in_loop, subshell, depth)
    for tok in lexer.tokens():
        splitter.feed(tok)
    splitter.finish()
    nested = list(splitter.nested)
    for doc in lexer.heredocs:
        nested.extend(
            parse_shell(body, offset, in_loop, (offset, offset + len(body)), depth + 1)
            for body, offset in doc.subs
        )
    return ShellScript(
        commands=tuple(splitter.commands) + tuple(c for s in nested for c in s.commands),
        heredocs=tuple(lexer.heredocs) + tuple(d for s in nested for d in s.heredocs),
        loop_variables=tuple(splitter.loop_variables)
        + tuple(v for s in nested for v in s.loop_variables),
        comments=tuple(lexer.comments) + tuple(c for s in nested for c in s.comments),
        max_depth=max(
            (_MAX_DEPTH + 1 if lexer.overflow else depth, *(s.max_depth for s in nested))
        ),
        too_nested=lexer.too_nested or any(s.too_nested for s in nested),
    )
