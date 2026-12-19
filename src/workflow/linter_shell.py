"""Shell-text rules for the workflow linter.

Workflow YAML is the largest source of late review findings, because stage
prose with embedded shell has no executable check. These rules lint the shell
that ``shell_text.extract_shell_segments`` finds in each stage description --
never the surrounding prose -- and emit warnings with stable rule ids:

``shell-unvalidated-param``
    A caller-overridable ``{param}`` is substituted into shell text, and
    neither ``trigger.param_rules`` nor a ``workflow check-params --check`` in
    this stage or an ancestor constrains it. A check counts only when its
    failure can stop the stage (see :func:`_credited_checks`): not inside
    ``echo "$(...)"``, a pipeline, ``!``, ``if`` or ``|| true``. Quoting is
    not the control: double quotes do not stop ``$(...)``. Nor is a shell comment or a quoted
    heredoc (``<<'EOF'``): the value is substituted into the text before the
    shell reads it, so a newline in it ends the comment, and a newline plus
    the delimiter ends the heredoc (the break-out ``param_guard`` documents).
    This rule reads both; the shell-expansion rules below treat them as inert.
``shell-unquoted-fan-out-key``
    A fan-out key placeholder -- a value read from a prior stage's JSON, which
    no param rule can constrain -- sits unquoted in shell text. For a stage
    a worker runs (``fan_out.mode: worker_queue`` or ``executor:
    worker_queue``) the text checked is the script the worker runs
    (``fan_out.script``, and the stage ``script`` it enqueues), not the
    description, which no shell and no agent ever reads in that mode; and
    there every occurrence counts, quoted or in a comment, because no
    allowlist constrains the value before worker dispatch and it is
    substituted before bash parses the script.
``shell-unbound-variable``
    ``$NAME`` (upper case) is expanded in shell text but no shell text in the
    same stage assigns it; each stage is a fresh shell. An assignment inside a
    child shell -- ``$(...)``, backticks, ``<(...)``, ``( ... )`` -- binds only
    for expansions inside that same child shell.
``python-not-isolated``
    A ``python``/``python3`` invocation lacks ``-I`` (or ``-E``), so a foreign
    ``PYTHONPATH`` entry's ``sitecustomize`` runs at startup. A command with an
    explicit ``PYTHONPATH=...`` prefix is exempt: its author wants PYTHONPATH
    honoured, which ``-I`` would defeat.
``validate-stage-writes-output``
    A ``kind: validate`` stage's description instructs writing a file (any
    write-shaped verb -- ``Write``, ``Save``, ``Create``, ``Emit``, ``Output``,
    ``Produce`` -- naming a ``{workspace}``-rooted path with any extension).
    The validate prompt renders the description under ``## Task`` but appends a
    findings-array format that competes with the instruction (see
    ``validate-kind-custom-output-contract``).
``shell-guard-refused``
    An unquoted-delimiter heredoc (``<<EOF``, not ``<<'EOF'``), whose body the
    Bash guard hook cannot inspect because ``$(...)`` and backticks in it expand
    before the guard ever sees the result, including one inside an ``sh -c``
    string; ``env -S``, which splits a string into the command line it runs;
    ``eval``, a bare ``sh -c``/``bash
    -c``, or ``xargs`` into a shell, which the guard blocks anywhere; or a
    ``for``/``while``/``until`` loop whose body contains a command the guard's
    write-target scan would refuse -- including one run by ``find -exec`` or
    inside an ``sh -c`` string, and ``find -delete``; or, loop or not, a
    shell reading its program from stdin (``bash -s``, ``bash < file``).
    A quoted-delimiter heredoc and a read-only loop are both things the guard's
    own contract (``.claude/hooks/README.md``, ``.claude/hooks/tests/guard-contract.yaml``)
    explicitly allows, so this rule does not fire on either.
    Which constructs the guard refuses is decided in ``shell_guard``; this
    module only reports them.

Every rule that asks "which command runs here" reads the same model:
``shell_parse.parse_shell``, which identifies the program word of each simple
command through separators, reserved words, wrappers, and substitutions, and
keeps heredoc bodies out of it. A rule never matches a bare token or a
substring of the raw text to decide that. Rules that do scan the raw text for
an expansion (``$NAME``, ``{key}``) skip what the parser reports as comments,
and read quoting from the text with comments and heredoc bodies masked, since
an apostrophe in either opens no quote.

For a stage a worker runs, ``shell-unbound-variable``, ``python-not-isolated``
and ``shell-guard-refused`` check each script field on its own -- each runs
as a separate ``bash FILE`` -- and name that field in the warning; the
description, which never executes in that mode, is not checked.
``shell-unvalidated-param`` still reads only the description: the engine
substitutes caller params into the description, never into a script. A
worker stage's ``check-params`` calls -- in its description or its scripts --
validate nothing, for itself or its descendants (see
:meth:`_StageShell.check_params_segments`); its description is still read for
uses, so an unchecked ``{param}`` there warns rather than passing silently.

Fragment stages inlined into a workflow get only the context-dependent rule
(``shell-unvalidated-param``) there, because their params are the importer's;
the context-free rules run when the fragment file itself is linted.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .linter_shell_checks import (
    _guard_refused,
    _unbound_variables,
    _unisolated_pythons,
    _validate_writes_output,
)
from .linter_shell_params import (
    _unquoted_fan_out_keys,
    _unvalidated_params,
    _validated_by_stage,
)
from .linter_shell_stage import ShellLintContext, _StageShell
from .linter_types import LintResult

if TYPE_CHECKING:
    from workflow.models import StageSpec

__all__ = ["check_shell_rules"]


def check_shell_rules(
    stages: tuple[StageSpec, ...], context: ShellLintContext, result: LintResult
) -> None:
    """Append a warning for every shell-text rule violation in *stages*."""
    parsed = [_StageShell.parse(s) for s in stages]
    validated = _validated_by_stage(parsed, context.ruled_params)
    for item in parsed:
        name = item.stage.name
        result.warnings.extend(_unvalidated_params(item, context.caller_params, validated[name]))
        if name in context.fragment_stages:
            continue
        result.warnings.extend(_unquoted_fan_out_keys(item))
        result.warnings.extend(_unbound_variables(item))
        result.warnings.extend(_unisolated_pythons(item))
        result.warnings.extend(_guard_refused(item))
        result.warnings.extend(_validate_writes_output(item.stage))
