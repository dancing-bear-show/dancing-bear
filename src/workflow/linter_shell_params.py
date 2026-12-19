"""Lint rules for caller-controlled values reaching shell text.

``shell-unvalidated-param`` and ``shell-unquoted-fan-out-key``; both are
described in :mod:`linter_shell`.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from itertools import pairwise

from .linter_shell_stage import (
    RULE_UNQUOTED_FAN_OUT_KEY,
    RULE_UNVALIDATED_PARAM,
    _is_worker_dispatched,
    _ParsedSegment,
    _snippet,
    _StageShell,
    _warn,
)
from .linter_types import LintWarning
from .placeholders import PLACEHOLDER_RE
from .shell_model import ShellScript, SimpleCommand

_CHECK_PARAMS = "check-params"
_WORKFLOW_CLI = "workflow"  # the only program that runs check-params


def _check_params_call(cmd: SimpleCommand) -> tuple[int, list[str]] | None:
    """(offset, operands) when *cmd* runs ``workflow check-params``, else None.

    check-params is a subcommand of the workflow CLI, so the program word's
    basename must be ``workflow`` (``./bin/workflow``, an absolute path to
    it, or a bare ``workflow``) and its first operand ``check-params``. Any
    other program runs something else, path-qualified or not:
    ``/tmp/anything check-params --check ...`` validates nothing, and neither
    does ``echo check-params`` or a bare ``check-params``, which names no
    executable. Only this command's own operands are returned, so a later
    command's ``--check`` never donates a spec.
    """
    rest = cmd.arguments
    if cmd.name != _WORKFLOW_CLI or not rest or rest[0].text != _CHECK_PARAMS:
        return None
    return rest[0].start, [tok.text for tok in rest[1:]]


def _check_param_names(operands: list[str]) -> list[str]:
    """Param names named by every ``--check <spec>``/``--check=<spec>`` in *operands*."""
    specs = [nxt for tok, nxt in pairwise(operands) if tok == "--check"]
    specs += [tok[len("--check=") :] for tok in operands if tok.startswith("--check=")]
    names = []
    for spec in specs:
        name, sep, _ = spec.partition("=")
        if sep and name:
            names.append(name)
    return names


def _command_start(cmd: SimpleCommand) -> int:
    """Offset of *cmd*'s first word or assignment; -1 for a redirect-only command."""
    return min((tok.start for tok in (*cmd.assignments, *cmd.words)), default=-1)


def _captured_status(script: ShellScript, cmd: SimpleCommand) -> SimpleCommand | None:
    """The command whose exit status the assignment-only *cmd* returns, if one decides it.

    ``HOST=$(./bin/workflow check-params ... --print h) || exit 1`` is the
    repo's capture idiom: a command with no program word exits with the
    status of its last command substitution, which is that of the last
    command run in it. So the check counts when it is that last command and
    is :attr:`SimpleCommand.unconditional` within the substitution. A
    ``( ... )`` group after it in the body decides the status instead.
    """
    if cmd.words:
        return None
    subs = [sub for tok in cmd.assignments for sub in tok.subs]
    if not subs:
        return None
    body, offset = subs[-1]
    span = (offset, offset + len(body))
    inside = [
        c
        for c in script.commands
        if c.depth == cmd.depth + 1
        and c.subshell is not None
        and span[0] <= c.subshell[0]
        and c.subshell[1] <= span[1]
    ]
    last = max(inside, key=_command_start, default=None)
    if last is None or last.subshell != span or not last.unconditional:
        return None
    return last


def _credited_checks(script: ShellScript) -> Iterator[SimpleCommand]:
    """Commands in *script* whose failure can stop the stage.

    A check-params call validates only when a rejection stops what follows,
    so its exit status must reach the stage's shell unmasked: it runs in that
    shell (not in ``$(...)``, backticks, ``<(...)`` or a ``( )`` group) and is
    :attr:`SimpleCommand.unconditional` there -- outside every compound
    command, pipeline, ``!``, ``&`` and ``||`` (a ``|| exit`` after it is
    fine). ``echo "$(./bin/workflow check-params ...)"`` checks nothing: echo
    succeeds whatever the check says. The one child-shell exception is the
    capture idiom, see :func:`_captured_status`.
    """
    for cmd in script.commands:
        if cmd.subshell is not None or not cmd.unconditional:
            continue
        yield cmd
        captured = _captured_status(script, cmd)
        if captured is not None:
            yield captured


def _checked_param_positions(segments: Iterable[_ParsedSegment]) -> dict[str, tuple[int, int]]:
    """Param name -> (segment index, char offset) of its earliest credited check-params call.

    The position is what lets a caller distinguish "checked before this use" from
    "checked after it" within the same stage: a ``{param}`` substituted into shell
    text before the stage's own ``check-params --check`` call has already reached
    shell by the time the check runs, so only uses at or after that position may be
    credited to a same-stage check. Only calls :func:`_credited_checks` admits count,
    for this stage and for its descendants alike.
    """
    positions: dict[str, tuple[int, int]] = {}
    for seg_index, seg in enumerate(segments):
        for cmd in _credited_checks(seg.script):
            call = _check_params_call(cmd)
            if call is None:
                continue
            offset, operands = call
            for name in _check_param_names(operands):
                if (seg_index, offset) < positions.get(name, (seg_index + 1, 0)):
                    positions[name] = (seg_index, offset)
    return positions


def _ancestors(name: str, deps: Mapping[str, tuple[str, ...]]) -> set[str]:
    """Every stage *name* depends on, transitively."""
    seen: set[str] = set()
    stack = list(deps.get(name, ()))
    while stack:
        dep = stack.pop()
        if dep not in seen:
            seen.add(dep)
            stack.extend(deps.get(dep, ()))
    return seen


def _validated_by_stage(
    parsed: list[_StageShell], ruled: frozenset[str]
) -> dict[str, frozenset[str]]:
    """Per stage: params the engine rules or a check-params here or upstream cover.

    Upstream (ancestor-stage) checks validate unconditionally: an ancestor's shell
    text runs to completion before this stage starts, so ordering within it cannot
    leave an unvalidated use reaching this stage's shell. A check in THIS stage is
    different -- the check and the use can appear in either order in the same
    segment sequence -- so it is not folded into this per-stage name set; see
    ``_unvalidated_params``, which applies it only to uses at or after its position.
    """
    own = {p.stage.name: set(_checked_param_positions(p.check_params_segments())) for p in parsed}
    deps = {p.stage.name: tuple(p.stage.depends_on) for p in parsed}
    out: dict[str, frozenset[str]] = {}
    for name in own:
        upstream = set().union(*(own.get(a, set()) for a in _ancestors(name, deps)))
        out[name] = frozenset(ruled | upstream)
    return out


def _unvalidated_params(
    item: _StageShell, caller: frozenset[str], validated: frozenset[str]
) -> list[LintWarning]:
    own_checks = _checked_param_positions(item.check_params_segments())
    reported: dict[str, str] = {}
    for seg_index, seg in enumerate(item.segments):
        # Every occurrence: the value is substituted before bash parses the
        # text, so a newline in it ends a comment, and a newline plus the
        # delimiter ends a quoted heredoc (param_guard's module docstring).
        for m in PLACEHOLDER_RE.finditer(seg.text):
            name = m.group(1)
            if name not in caller or name in validated:
                continue
            checked_at = own_checks.get(name)
            if checked_at is not None and (seg_index, m.start()) >= checked_at:
                continue
            reported.setdefault(name, seg.text)
    return [
        _warn(
            item.stage.name,
            RULE_UNVALIDATED_PARAM,
            f"'{{{name}}}' reaches shell unvalidated (`{_snippet(text)}`); "
            f"add trigger.param_rules[{name}] or a check-params --check",
        )
        for name, text in sorted(reported.items())
    ]


def _unquoted_fan_out_keys(item: _StageShell) -> list[LintWarning]:
    fan_out = item.stage.fan_out
    if fan_out is None or not fan_out.key:
        return []
    if _is_worker_dispatched(item.stage):
        return _worker_key_references(item, fan_out.key)
    for seg in item.segments:
        ctx = seg.quote_context()
        for m in seg.live_matches(PLACEHOLDER_RE):
            if m.group(1) == fan_out.key and ctx[m.start()] == "":
                return [
                    _warn(
                        item.stage.name,
                        RULE_UNQUOTED_FAN_OUT_KEY,
                        f"fan-out key '{{{fan_out.key}}}' is prior-stage data, unquoted in "
                        f"shell (`{_snippet(seg.text)}`); quote it or read it from the file",
                    )
                ]
    return []


def _worker_key_references(item: _StageShell, key: str) -> list[LintWarning]:
    """One warning per worker script that names *key* anywhere in its text.

    An agent fan-out's key is held to SKILL.md's ``SAFE_KEY_VALUE`` before
    it is substituted, so quoting and comments are real controls there. No
    such allowlist runs before worker dispatch, and the value is substituted
    into the script before bash parses it: a quote, ``$(...)`` or newline in
    it escapes a quoted string, a comment, or a quoted heredoc alike. So
    every occurrence counts, in whatever shell context it sits.
    """
    warnings = []
    for field, seg in item.scripts:
        count = sum(1 for m in PLACEHOLDER_RE.finditer(seg.text) if m.group(1) == key)
        if count:
            warnings.append(
                _warn(
                    item.stage.name,
                    RULE_UNQUOTED_FAN_OUT_KEY,
                    f"fan-out key '{{{key}}}' is interpolated into a worker script {count} time(s) "
                    f"(`{_snippet(seg.text)}`); it is not allowlisted before worker dispatch and is "
                    f"substituted before bash parses the script, so quoting and comments do not "
                    f"contain it -- pass it as data (read it from a file or environment variable)",
                    field,
                )
            )
    return warnings
