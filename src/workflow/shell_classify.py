"""Classify a line of workflow stage prose as shell or prose, and resolve its quoting.

:func:`is_command_line` decides whether a line starts a command; the rules it
applies are described in :mod:`shell_text`, which extracts the segments.
:func:`quote_context` resolves quoting with a small lexer rather than a regex
over the shell text.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from .shell_lex import _Lexer
from .shell_parse import parse_shell as _parse_shell
from .shell_wrappers import WRAPPER_NAMES as _WRAPPER_NAMES

__all__ = [
    "is_command_line",
    "quote_context",
]

_STRONG_COMMANDS: frozenset[str] = frozenset(
    {
        "gh",
        "git",
        "jq",
        "curl",
        "grep",
        "rg",
        "sed",
        "awk",
        "mkdir",
        "rm",
        "cp",
        "mv",
        "ls",
        "cat",
        "printf",
        "echo",
        "cd",
        "ollama",
        "launchctl",
        "qlty",
        "xargs",
        "wc",
        "mktemp",
        "shasum",
        "du",
        "df",
        "vm_stat",
        "uv",
        "pip",
        "npm",
        "chmod",
        "PYTHONPATH",
    }
)

_WEAK_COMMANDS: frozenset[str] = frozenset(
    {
        "make",
        "test",
        "find",
        "sort",
        "head",
        "tail",
        "diff",
        "touch",
        "export",
        "command",
        "for",
        "while",
        "until",
        "if",
        "read",
        "set",
        "local",
        "declare",
        "readonly",
        "typeset",
    }
)

# A compound-command head counts only with its body keyword on the same line:
# Python's ``for x in y:`` / ``if x:`` and prose "for R in $ROOTS" have none.
_COMPOUND_HEADS: dict[str, str] = {"for": "do", "while": "do", "until": "do", "if": "then"}


_ASSIGN_START_RE = re.compile(r"^[A-Z_][A-Z0-9_]*=")


# Mirrors linter_shell.py's _PYTHON_WORD_RE: a bare or path-prefixed
# interpreter name, optionally version-suffixed (python3.11, python3.12, ...).
# Matching only the exact names "python"/"python3" once left a versioned
# interpreter line unextracted, so the isolation rule in linter_shell never
# saw it. An interpreter word is judged by _interpreter_line_is_command,
# which keeps "python3 is required" out while letting "python3 runner" in.
_PYTHON_WORD_RE = re.compile(r"^(?:.*/)?python3?(?:\.\d+)?$")
# Words that, right after an interpreter name, make the line English rather
# than a command: function words and verbs ("python3 is required", "python3
# and pip"), plus the nouns workflow prose puts there ("a short python3
# script for", "every python invocation", "use python3 inline"). No script
# is plausibly named one of these; any other first operand is a script.
_INTERPRETER_PROSE_WORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "not",
        "to",
        "for",
        "with",
        "on",
        "in",
        "of",
        "from",
        "as",
        "is",
        "are",
        "was",
        "must",
        "should",
        "will",
        "can",
        "may",
        "version",
        "interpreter",
        "installed",
        "required",
        "script",
        "command",
        "invocation",
        "snippet",
        "inline",
        "there",
    }
)
_PROSE_TRAILING_PUNCTUATION = ".,;:!?"
# Shells and eval, bare or path-qualified (``/bin/bash``). The guard refuses
# ``eval``, ``sh -c`` and a shell reading stdin anywhere, so lines they lead
# must be extracted -- but each is also an English word ("sh is the default
# shell", "eval is dangerous", "bash scripts should ..."). So, like a weak
# command, one counts only when the next word looks like shell (an option,
# quote, ``$``, path, or redirect) or names a shell script; otherwise only an
# operator leading into more shell makes the line a command.
_SHELL_WORDS: frozenset[str] = frozenset({"bash", "sh", "zsh", "dash", "ksh", "eval"})
_SHELL_SCRIPT_RE = re.compile(r"[\w.-]+\.(?:sh|bash|zsh|ksh)")
_REDIRECT_PREFIXES = ("<", ">")
# "python 3.11 or newer": an all-numeric dotted version, never a script name.
# Matched whole after trailing punctuation is stripped, so "3.11," is a
# version while "3.py", "2026_job.py" and "3x" are scripts.
_VERSION_WORD_RE = re.compile(r"\d+(?:\.\d+)*")
# Operators that join a further command onto a line (see _operator_candidates).
_JOINING_OPS: frozenset[str] = frozenset({";", "&&", "||", "|", "|&"})
_PROMPT_PREFIX = "$ "
_SHELLISH_ARG_PREFIXES = ("-", '"', "'", "$", ".", "/", "~", "{")


# is_command_line judges a line, then the texts its operators lead into, and
# so on. Past this many texts it stops and calls the line shell: a line of a
# thousand "python3 is;" joins is not prose, and judging every tail of it
# would take quadratic time.
_MAX_JUDGED_TEXTS = 64


def quote_context(text: str) -> list[str]:
    """Return, per character of *text*, the quote it sits inside.

    Each entry is ``"'"``, ``'"'``, or ``""`` (unquoted); an opening quote
    character is reported with the context outside it. A backslash outside
    single quotes escapes the next character, as in POSIX sh. A ``$(...)``
    opens a fresh quoting level, even inside double quotes, so the inner
    quotes of ``"$(jq -r '.x' "$F")"`` do not close the outer ones.
    """
    return _scan(text).ctx


@dataclass
class _Scan:
    """Result of lexing a piece of shell text for quotes and parentheses."""

    ctx: list[str]
    stack: list[str]  # levels still open at the end: "'", '"', or "("
    stray_close: bool = False  # an unquoted ")" that closed nothing


def _scan(text: str) -> _Scan:
    """Lex *text* for quoting; see :func:`quote_context`."""
    result = _Scan(ctx=[], stack=[])
    escaped = False
    for i, ch in enumerate(text):
        top = result.stack[-1] if result.stack else ""
        result.ctx.append(top if top in _QUOTES else "")
        if escaped:
            escaped = False
        elif ch == "\\" and top != "'":
            escaped = True
        elif top == "'":
            if ch == "'":
                result.stack.pop()
        else:
            _advance(result, top, ch, text[i - 1 : i])
    return result


_QUOTES = ("'", '"')


def _advance(result: _Scan, top: str, ch: str, prev: str) -> None:
    """Apply one character outside single quotes to the quoting stack.

    Inside double quotes only ``$(`` opens a level; elsewhere any ``(`` does,
    so a subshell ``(cd x && y)`` balances.
    """
    stack = result.stack
    if ch == "(" and (prev == "$" or top != '"'):
        stack.append("(")
    elif ch == ")" and top == "(":
        stack.pop()
    elif ch == ")" and not top:
        result.stray_close = True
    elif ch == '"' and top == '"':
        stack.pop()
    elif ch in _QUOTES and top != '"':
        stack.append(ch)


def _ends_open(text: str) -> bool:
    """True when *text* ends inside an unclosed quote or with a line continuation."""
    if text.rstrip().endswith("\\"):
        return True
    return bool(_scan(text).stack)


def _command_body(line: str) -> str:
    """*line* stripped of surrounding whitespace and a ``$ `` prompt."""
    body = line.strip()
    return body[len(_PROMPT_PREFIX) :] if body.startswith(_PROMPT_PREFIX) else body


def _is_command_word(word: str) -> bool:
    """True for a repo wrapper path, a qlty path, or a strong command."""
    word = word.lstrip("(")
    if word.startswith(("./bin/", "bin/", "~/.qlty/bin/")):
        return True
    return word.endswith("/qlty") or word in _STRONG_COMMANDS


def _interpreter_line_is_command(operand: str) -> bool:
    """An interpreter line is a command unless its first operand is English.

    Only the word right after the interpreter decides: ``python3 runner
    input``, ``python3 runner --flag`` and ``python3 -m pkg x`` are commands,
    while "python3 is required" and "python 3.11 or newer" are prose (see
    :data:`_INTERPRETER_PROSE_WORDS`). A bare interpreter (*operand* "") counts.
    """
    word = operand.rstrip(_PROSE_TRAILING_PUNCTUATION).lower()
    return word not in _INTERPRETER_PROSE_WORDS and not _VERSION_WORD_RE.fullmatch(word)


@dataclass(frozen=True)
class _Candidate:
    """A text that makes the line it came from shell when it is a command line itself."""

    text: str
    # False for a tail of an already-scanned text (what follows an operator,
    # or the command a wrapper runs): its operators are that text's too, and
    # are already queued, so scanning them again would only repeat work.
    scan_operators: bool = True


def _wrapper_target(body: str) -> str | None:
    """The text from the command a wrapper line runs, or None when it runs nothing.

    :func:`shell_parse.parse_shell` resolves the wrapper's own options and
    operands exactly as the linter rules will, so ``timeout 5 python3 x`` is
    judged on ``python3 x`` and "timeout to interrupt a handler" on
    "interrupt a handler". A wrapper that runs nothing (``env | grep``,
    ``command -v x``) has no target.
    """
    commands = _parse_shell(body).commands
    word = commands[0].word if commands else None
    if word is None or word.start == 0:
        return None
    return body[word.start :]


def _operator_candidates(body: str) -> tuple[bool, list[_Candidate]]:
    """Whether an unquoted operator in *body* surely introduces more shell, and what else might.

    The interpreter and wrapper prose exceptions judge one word, or the
    first simple command; a line such as ``python3 is; rm -rf scratch``
    still runs everything after the operator. So a line is shell, whatever
    its first operand says, when it joins on a command (``;``, ``&&``,
    ``||``, ``|`` followed by a command line), substitutes one (``$(...)``,
    backticks, ``<(...)`` whose body is a command line), or redirects to a
    path-shaped target (``> /dev/null``, ``< "$F"``). The lexer decides, so
    an operator inside quotes or a comment does not count.

    A path-shaped redirect decides at once (True). Otherwise the texts after
    each joining operator and inside each substitution are returned for
    :func:`is_command_line` to judge in turn, rather than judged here by
    recursion: a long run of joined prose would otherwise exhaust the stack.

    What follows each operator must itself look like shell because workflow
    prose uses the same characters: "python3 script for the aggregation; it
    is deterministic", "timeout to interrupt a handler; read job_runtime
    before", "(>= 3.11)", and Markdown code spans that lex as backticks.
    """
    tokens = _Lexer(body).tokens()
    candidates: list[_Candidate] = []
    for tok, nxt in zip(tokens, [*tokens[1:], None], strict=False):
        if tok.kind == "op" and tok.text in _JOINING_OPS:
            candidates.append(_Candidate(body[tok.start + len(tok.text) :], scan_operators=False))
        elif tok.kind == "redirect":
            if nxt is not None and nxt.kind == "word" and _is_path_shaped(nxt.raw):
                return True, []
        else:
            candidates.extend(_Candidate(sub) for sub, _ in tok.subs)
    return False, candidates


def _is_path_shaped(word: str) -> bool:
    """A redirect target that reads as a path or an expansion, not an English word."""
    return word.startswith(_SHELLISH_ARG_PREFIXES) or "/" in word


def _closes_unopened_paren(line: str) -> bool:
    """True when an unquoted ``)`` on *line* closes nothing.

    That is a prose line wrapped mid-parenthesis ("git add -A) and run ...");
    as shell it would be a syntax error.
    """
    return _scan(line).stray_close


def _shell_word_is_command(second: str) -> bool:
    """A line led by a shell or ``eval`` is a command when its next word looks like shell.

    ``bash -s name``, ``/bin/bash < script``, ``eval "$CMD"`` and ``sh
    run.sh`` count; "sh is the default shell" and "bash scripts should" do not.
    """
    if second.startswith(_SHELLISH_ARG_PREFIXES + _REDIRECT_PREFIXES) or "/" in second:
        return True
    return bool(_SHELL_SCRIPT_RE.fullmatch(second))


def _weak_word_is_command(first: str, second: str, line: str) -> bool:
    """A common-English command word counts only with shell-looking context."""
    if first in _COMPOUND_HEADS:
        return any(tok.raw == _COMPOUND_HEADS[first] for tok in _Lexer(line).tokens())
    if _ASSIGN_START_RE.match(second):
        return True  # export FOO=..., local BAR=...
    return second.startswith(_SHELLISH_ARG_PREFIXES) or "/" in second


def is_command_line(line: str) -> bool:
    """True when *line* starts with a command or an upper-case assignment.

    Iterative: *line* is judged first, then each text its operators,
    substitutions or wrapper lead into (see :func:`_judge`), until one is a
    command or none are left. Past :data:`_MAX_JUDGED_TEXTS` the line is
    called shell rather than judged further.
    """
    pending = [_Candidate(line)]
    for _ in range(_MAX_JUDGED_TEXTS):
        if not pending:
            return False
        found, more = _judge(pending.pop())
        if found:
            return True
        pending.extend(reversed(more))
    return bool(pending)


def _english_word_operand_test(first: str) -> Callable[[str], bool] | None:
    """How to judge a line led by an interpreter or shell word, which is also English.

    The test decides from the next word alone; when it says prose, only an
    operator leading into more shell makes the line a command. None for any
    other first word.
    """
    word = first.lstrip("(")
    if _PYTHON_WORD_RE.match(word):
        return _interpreter_line_is_command
    if word.rsplit("/", 1)[-1] in _SHELL_WORDS:
        return _shell_word_is_command
    return None


def _judge(candidate: _Candidate) -> tuple[bool, list[_Candidate]]:
    """Whether *candidate* is a command line, or which further texts could make it one."""
    line = candidate.text
    body = _command_body(line)
    words = body.split(None, 3)
    if not words or _closes_unopened_paren(line):
        return False, []
    first = words[0]
    if _ASSIGN_START_RE.match(first) or _is_command_word(first):
        return True, []
    second = words[1] if len(words) > 1 else ""
    operand_test = _english_word_operand_test(first)
    if operand_test is not None:
        if operand_test(second):
            return True, []
        return _operator_candidates(body) if candidate.scan_operators else (False, [])
    if first in _WEAK_COMMANDS and _weak_word_is_command(first, second, line):
        return True, []
    if first.rsplit("/", 1)[-1] not in _WRAPPER_NAMES:
        return False, []
    found, more = _operator_candidates(body) if candidate.scan_operators else (False, [])
    target = _wrapper_target(body)
    if target is not None:
        more.insert(0, _Candidate(target, scan_operators=False))
    return found, more
