"""The guarded model call: request, edit blocks to diff, validation, patch file.

``_run_with_lock`` gates every model call through the model lock and turns
guard/transient errors into outcome strings.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from core.secrets import mask_text
from worker.qwen import contract, guards, jobfiles, modellock, ollama, patchcheck, responses
from worker.qwen.contract import (
    OUTPUT_TRUNCATED_OUTCOME,
    TRANSIENT_OUTCOME_PREFIX,
    QwenGuardError,
    QwenTransientError,
)
from worker.qwen.prompting import GenerationOptions
from worker.qwen_edits import EditBlockError, edits_to_diff


@dataclass(frozen=True)
class GenerationResult:
    """Every field of contract.json's result_schema, assembled by the caller

    and handed to _build_result as one value instead of eleven keyword
    arguments.
    """

    patch_path: Path
    patch_valid: bool
    files_touched: int
    lines_changed: int
    model: str
    model_digest: str | None
    digest_matches: bool | None
    prompt_tokens: int | None
    completion_tokens: int | None
    duration_ms: int
    deferral_reasons: dict[str, int] | None = None


def _build_result(r: GenerationResult) -> dict[str, object]:
    """The persisted success result.

    model is the only payload-derived string here, so it is masked like the
    failure strings are. Every other field is computed by the handler: the
    patch path from a validated job id, counts and durations, and the digest
    Ollama reports.
    """
    return {
        "patch_path": str(r.patch_path),
        "patch_valid": r.patch_valid,
        "files_touched": r.files_touched,
        "lines_changed": r.lines_changed,
        "model": mask_text(r.model),
        "model_digest": r.model_digest,
        "digest_matches_recorded": r.digest_matches,
        "prompt_tokens": r.prompt_tokens,
        "completion_tokens": r.completion_tokens,
        "duration_ms": r.duration_ms,
        "deferral_reasons": r.deferral_reasons,
    }


def _check_output_complete(response: dict[str, object]) -> None:
    """Raise QwenGuardError(OUTPUT_TRUNCATED_OUTCOME) when Ollama reports
    that generation stopped at num_predict.

    Checked before the edit blocks are parsed: a response cut exactly at a
    block boundary parses as valid blocks, and applying them would yield a
    silently incomplete patch. Only done_reason "length" fails the job. An
    absent or unrecognised done_reason (an older Ollama, or a reason this
    code does not know) keeps the pre-existing behaviour rather than failing
    jobs that may well be complete.
    """
    if response.get("done_reason") == "length":
        raise QwenGuardError(OUTPUT_TRUNCATED_OUTCOME)


def _validated_diff(response_text: str, files: dict[str, str]) -> str:
    """The diff built from the response's edit blocks, once git apply
    --check and the patch caps accept it. Raises QwenGuardError."""
    try:
        diff = edits_to_diff(response_text, files)
    except EditBlockError as exc:
        raise QwenGuardError(str(exc)) from exc
    if not patchcheck._git_apply_check(diff, jobfiles._repo_root()):
        raise QwenGuardError("terminal-patch-does-not-apply")
    caps_verdict = patchcheck.check_patch_caps(diff)
    if caps_verdict is not None:
        raise QwenGuardError(caps_verdict)
    return diff


@dataclass(frozen=True)
class _GenerationRequest:
    """What one model call needs: the assembled prompt, and the repo-relative
    file contents it was built from, which the edit blocks are applied to."""

    job_id: str
    host: str
    prompt: str
    files: dict[str, str]
    options: GenerationOptions
    timeout: float


def _generate_and_validate_patch(request: _GenerationRequest) -> tuple[str, dict[str, object]]:
    """Call the model, turn its edit blocks into a diff, and validate it.

    Raises QwenGuardError (a terminal/deferred outcome string) or
    QwenTransientError (a plain, retryable failure) on failure. A
    QwenGuardError raised after the model answered persists its response
    first (_persist_response).
    """
    options = request.options
    body: dict[str, object] = {
        "model": options.model,
        "prompt": request.prompt,
        "stream": False,
        "options": {
            "temperature": options.temperature,
            "num_predict": options.max_tokens,
            "num_ctx": contract.THRESHOLDS.num_ctx,
        },
    }
    if options.system:
        body["system"] = options.system
    response = ollama._call_ollama_generate(f"{request.host}/api/generate", body, request.timeout)

    response_text = str(response.get("response") or "")
    try:
        _check_output_complete(response)
        diff = _validated_diff(response_text, request.files)
    except QwenGuardError:
        responses._persist_response(request.job_id, response_text)
        raise
    except Exception:
        responses._persist_response(request.job_id, response_text)
        raise
    return diff, response


def _write_patch_file(job_id: str, diff: str) -> Path:
    patch_path = jobfiles.patch_path_for_job(job_id)
    jobfiles._write_job_file(patch_path, patchcheck._ensure_trailing_newline(diff))
    return patch_path


def _run_with_lock(request: _GenerationRequest) -> tuple[str, dict[str, object]] | str:
    """Acquire the lock, run the model call, release in finally.

    Goes through _acquire_model_lock/_release_model_lock (not the lower-level
    _acquire_lock_with_wait/_release_lock directly) so those job_id-keyed
    names are the single seam that gates every model call — mocking either
    one to force lock contention must be sufficient to prove the model is
    never invoked while the lock is held.

    Returns (diff, response) on success, or a string outcome: a
    "terminal-"/"deferred-" prefixed string from QwenGuardError, or a PLAIN
    string from QwenTransientError, prefixed TRANSIENT_OUTCOME_PREFIX —
    connection-refused, timeout, and HTTP 5xx are contract.retry_map
    "plain" outcomes, so job_processing's ordinary attempts/backoff loop must
    see them, not the terminal/deferred fast paths. The fixed prefix keeps
    the outcome non-empty even when the exception message is. Masking
    happens once, at handle_qwen_patch's boundary.
    """
    holder = modellock._acquire_model_lock(request.job_id)
    if not holder:
        return "deferred-qwen-busy"
    try:
        # Re-check memory now that the lock is held. The pre-lock check is a
        # snapshot: the lock wait can last up to wait_ceiling_sec, long enough
        # for Ollama to unload a model that was warm (so this call would
        # cold-load it under a margin-only admission) or for headroom to drop.
        # Only Ollama's own load step remains outside this window.
        memory_verdict = guards._check_memory_guard(request.host, request.options.model)
        if memory_verdict is not None:
            return memory_verdict
        return _generate_and_validate_patch(request)
    except QwenGuardError as exc:
        return str(exc)
    except QwenTransientError as exc:
        return f"{TRANSIENT_OUTCOME_PREFIX}: {exc}"
    finally:
        modellock._release_model_lock(request.job_id, holder)
