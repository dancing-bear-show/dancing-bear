"""Payload validation, generation options, timeouts and prompt assembly.

Every option is type-checked before any file is touched; the assembled
prompt is checked against the context budget before the model is called.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from worker.qwen import contract
from worker.qwen.contract import DEFAULT_MODEL_TAG, QwenGuardError
from worker.qwen_edits import EDIT_FORMAT_EXAMPLE


def _validate_payload(payload: dict[str, object]) -> tuple[list[str], str]:
    """Validate required payload fields. Raises QwenGuardError on failure.

    The files count is a payload-shape error (terminal-invalid-payload), not
    a confinement verdict: no single path is at fault, and it is checked on
    the raw list so an oversized one is refused without touching the disk.
    """
    files = payload.get("files")
    if isinstance(files, list) and len(files) > contract.THRESHOLDS.max_input_files:
        raise QwenGuardError(
            f"terminal-invalid-payload: files must list at most {contract.THRESHOLDS.max_input_files} entries"
        )
    if not isinstance(files, list) or not files or not all(isinstance(f, str) for f in files):
        raise QwenGuardError("terminal-invalid-payload: files must be a non-empty list[str]")
    instruction = payload.get("instruction")
    if not isinstance(instruction, str) or not instruction.strip():
        raise QwenGuardError("terminal-invalid-payload: instruction must be a non-empty str")
    return files, instruction


@dataclass(frozen=True)
class GenerationOptions:
    """Resolved payload.model/system/temperature/max_tokens/explain, grouped

    so they travel as one value through the guard/transport/result chain
    instead of a wide parameter list or an untyped dict.
    """

    model: str
    system: str | None
    temperature: float
    max_tokens: int
    explain: bool


def _estimate_prompt_tokens(prompt: str) -> int:
    """A conservative chars/4 estimate, matching explain_mode's own estimator."""
    return len(prompt) // 4


def _estimate_request_tokens(prompt: str, options: GenerationOptions) -> int:
    """Estimate every input token the request spends: the prompt AND the
    system text, which is sent to Ollama as its own field but occupies the
    same context window."""
    return _estimate_prompt_tokens(prompt + (options.system or ""))


def _check_prompt_budget(prompt: str, options: GenerationOptions) -> str | None:
    """Return "terminal-prompt-too-large" if the assembled prompt plus the

    system text exceeds the context budget (num_ctx minus the reserved
    max_tokens), else None. Fails loudly per contract.retry_map rather than
    silently truncating content the user never approved truncating.
    """
    budget = contract.THRESHOLDS.num_ctx - options.max_tokens
    if budget <= 0 or _estimate_request_tokens(prompt, options) > budget:
        return "terminal-prompt-too-large"
    return None


def _build_prompt(instruction: str, file_contents: dict[str, str]) -> str:
    """The generation prompt. file_contents is keyed by repo-relative path
    (see _prompt_files)."""
    parts = [f"Instruction: {instruction}", "", "Files:"]
    for path, content in file_contents.items():
        parts.append(f"FILE: {path}")
        parts.append(content)
    parts += [
        "",
        "Answer ONLY with SEARCH/REPLACE edit blocks. Format example:",
        EDIT_FORMAT_EXAMPLE,
        "",
        "Rules: FILE is one of the paths above. SEARCH copies existing lines verbatim and has enough lines to match exactly once. Use one block per edit. No diffs.",
    ]
    return "\n".join(parts)


DEFAULT_TEMPERATURE = 0.2


DEFAULT_MAX_TOKENS = 8192


# Ollama accepts any float, but above 2 sampling degenerates into noise that
# will never parse as a diff; below 0 is meaningless.
MAX_TEMPERATURE = 2.0


def _invalid_option(message: str) -> QwenGuardError:
    return QwenGuardError(f"terminal-invalid-payload: {message}")


def _finite_number(value: object) -> float | None:
    """value as a float when it is a finite JSON number, else None.

    bool is refused although Python counts True as an int, and so are NaN
    and the infinities, which compare false against every bound.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _option_max_tokens(raw: object) -> int:
    """max_tokens is Ollama's num_predict, where -1 means unlimited, so the
    range is enforced: at least one token, and less than the whole context."""
    if raw is None:
        return DEFAULT_MAX_TOKENS
    upper = contract.THRESHOLDS.num_ctx - 1
    if not isinstance(raw, int) or isinstance(raw, bool) or not 1 <= raw <= upper:
        raise _invalid_option(f"max_tokens must be an int in [1, {upper}]")
    return raw


def _option_temperature(raw: object) -> float:
    if raw is None:
        return DEFAULT_TEMPERATURE
    value = _finite_number(raw)
    if value is None or not 0 <= value <= MAX_TEMPERATURE:
        raise _invalid_option(f"temperature must be a finite number in [0, {MAX_TEMPERATURE}]")
    return value


def _option_str(raw: object, name: str) -> str | None:
    """An optional string option; None when absent or empty."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise _invalid_option(f"{name} must be a str")
    return raw or None


def _option_explain(raw: object) -> bool:
    if raw is None:
        return False
    if not isinstance(raw, bool):
        raise _invalid_option("explain must be a bool")
    return raw


def _resolve_payload_options(payload: dict[str, object]) -> GenerationOptions:
    """Validate and resolve the optional payload keys. Raises QwenGuardError.

    Runs before any file is touched and before the prompt-budget guard.
    Every key is type-checked rather than coerced: a coercion let
    max_tokens -1 (Ollama's "unlimited") or a NaN temperature through, and
    turned a non-string system prompt into a silent no-op.
    """
    return GenerationOptions(
        model=_option_str(payload.get("model"), "model") or DEFAULT_MODEL_TAG,
        system=_option_str(payload.get("system"), "system"),
        temperature=_option_temperature(payload.get("temperature")),
        max_tokens=_option_max_tokens(payload.get("max_tokens")),
        explain=_option_explain(payload.get("explain")),
    )


def _derived_timeout(max_tokens: int) -> float:
    """Request timeout derived from the token budget.

    Uses the measured generation rate (tok_per_sec) plus a fixed overhead
    for cold load and prompt evaluation, capped at
    ollama_request_timeout_sec.  This ensures a valid request at any
    max_tokens up to num_ctx - 1 has enough time to complete before the
    timeout fires, rather than mis-classifying a slow but legitimate
    generation as a retryable transport failure.
    """
    raw = (
        max_tokens / contract.THRESHOLDS.tok_per_sec
        + contract.THRESHOLDS.request_timeout_overhead_sec
    )
    return min(raw, contract.THRESHOLDS.ollama_request_timeout_sec)


def _resolve_timeout(payload: dict[str, object], max_tokens: int) -> float:
    """The model request timeout: payload["timeout"], capped at
    THRESHOLDS.ollama_request_timeout_sec. Raises QwenGuardError.

    When no explicit payload timeout is provided the timeout is derived
    from max_tokens via _derived_timeout so that a request using a large
    token budget is not misclassified as a transport failure.

    payload["timeout"] is only injected by job_processing, and only for a
    positive resolved timeout_sec (a per-job timeout_sec or the daemon's
    --job-timeout); anything else there was put in the payload by hand and
    is rejected like any other invalid option. A smaller value is honoured.
    A larger one is capped, so the model call - which runs under the model
    lock - always ends before the lock's stale_ceiling_sec and a live job
    never reads as stale to a waiter.
    """
    raw = payload.get("timeout")
    if raw is None:
        return _derived_timeout(max_tokens)
    value = _finite_number(raw)
    if value is None or value <= 0:
        raise _invalid_option("timeout must be a finite number > 0")
    return min(value, contract.THRESHOLDS.ollama_request_timeout_sec)
