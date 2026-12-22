"""Lint checks on ``{placeholder}`` text in stage descriptions.

Two checks: ``{var}`` references that ``trigger.params`` does not declare, and
doubled ``{{`` braces, which the engine renders verbatim rather than unescaping.
Both only warn.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .linter_types import LintResult, LintWarning
from .placeholders import find_refs, in_backtick_span

if TYPE_CHECKING:
    from workflow.models import WorkflowDefinition

_RUNTIME_BUILTIN_VARS: frozenset[str] = frozenset({"workspace"})

_DOUBLE_BRACE_RE = re.compile(r"\{\{")
_GO_TEMPLATE_RE = re.compile(r"\{\{\s*\.")  # {{. — Go template


def _fragment_stage_names(defn: object) -> frozenset[str]:
    """Return the names of stages that were injected from included fragments."""
    from workflow.models import WorkflowDefinition

    if not isinstance(defn, WorkflowDefinition) or not defn.includes:
        return frozenset()

    prefixes = tuple(inc.prefix + "-" for inc in defn.includes if inc.prefix)
    if not prefixes:
        return frozenset()

    return frozenset(stage.name for stage in defn.stages if stage.name.startswith(prefixes))


def _extract_var_refs(text: str) -> set[str]:
    """Return all ``{param}`` placeholder names found in *text*.

    Skips matches inside backtick code spans so that references in inline-code
    examples (e.g. `` `{pkg}` ``) do not trigger undeclared-variable warnings.
    """
    return find_refs(text, skip_code=True)


def _build_known_vars(defn: WorkflowDefinition) -> tuple[frozenset[str], frozenset[str]]:
    """Return (fragment_stage_names, known_vars) for var-ref suppression logic."""
    declared_params = set(defn.trigger.params.keys())
    fragment_names = _fragment_stage_names(defn)

    fragment_vars: set[str] = set()
    caller_vars: set[str] = set()
    for stage in defn.stages:
        if stage.name in fragment_names:
            fragment_vars |= _extract_var_refs(stage.description)
        else:
            caller_vars |= _extract_var_refs(stage.description)

    exclusive_fragment_vars = fragment_vars - caller_vars
    return fragment_names, frozenset(
        declared_params | _RUNTIME_BUILTIN_VARS | exclusive_fragment_vars
    )


def _stage_undeclared_refs(stage: object, known: frozenset[str]) -> list[str]:
    """Return var refs in *stage* that are not covered by *known*."""
    from workflow.models import StageSpec

    if not isinstance(stage, StageSpec):
        return []
    fan_out_key = stage.fan_out.key if stage.fan_out is not None else None
    stage_known = known | ({fan_out_key} if fan_out_key else set())
    return [ref for ref in _extract_var_refs(stage.description) if ref not in stage_known]


def _check_var_refs(defn: object, result: LintResult) -> None:
    """Append warnings for undeclared {var} references in stage descriptions."""
    from workflow.models import WorkflowDefinition

    if not isinstance(defn, WorkflowDefinition):
        return

    fragment_names, known = _build_known_vars(defn)
    for stage in defn.stages:
        if stage.name in fragment_names:
            continue
        for ref in _stage_undeclared_refs(stage, known):
            result.warnings.append(
                LintWarning(
                    stage=stage.name,
                    field="description",
                    message=f"references undeclared variable '{{{ref}}}' (not in trigger.params)",
                )
            )


def _description_has_escape_brace(description: str) -> bool:
    """Return True if *description* contains a ``{{`` that looks like an escape attempt.

    Exemptions:
    - ``${{`` — GitHub Actions expression syntax
    - ``{{.`` — Go template syntax
    - ``{{`` inside a backtick code span on the same line
    """
    for line in description.splitlines():
        for m in _DOUBLE_BRACE_RE.finditer(line):
            pos = m.start()
            if pos > 0 and line[pos - 1] == "$":
                continue  # ${{ GitHub Actions
            if _GO_TEMPLATE_RE.match(line, pos):
                continue  # {{. Go template
            if in_backtick_span(line, pos):
                continue  # inside backtick span
            return True
    return False


def _check_escape_style_braces(stages: tuple[object, ...], result: LintResult) -> None:
    """Warn when a stage description contains ``{{`` that looks like an escape attempt.

    The workflow engine does not unescape doubled braces — ``{{`` renders
    verbatim.  Authors who write ``{{`` intending a single ``{`` in a JSON
    example will see the doubled form in the agent prompt.

    Exemptions (not warned):
    - ``${{`` — GitHub Actions expression syntax
    - ``{{.Name}}`` — Go template syntax (``{{`` followed by ``.'')
    - ``{{`` that appears inside a backtick code span on the same line
    """
    from workflow.models import StageSpec

    for stage in stages:
        if not isinstance(stage, StageSpec) or not stage.description:
            continue
        if _description_has_escape_brace(stage.description):
            result.warnings.append(
                LintWarning(
                    stage=stage.name,
                    field="description",
                    message=(
                        "description contains '{{' — the engine does not unescape doubled braces; "
                        "write single braces for JSON examples"
                    ),
                )
            )
