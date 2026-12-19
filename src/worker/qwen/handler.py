"""qwen_patch job handler entry point: ``handle_qwen_patch``.

Guard order (contract.json): the job id is validated first (it becomes a
file name under the qwen state and patch dirs), then the payload shape and
every option are validated (no disk access), then input confinement runs
(before any file is opened and before the concurrency lock), then the memory
precheck, then the lock/model call, then patch validation/caps/disk precheck.
See ``handle_qwen_patch`` for the full sequence.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from core.secrets import mask_text
from worker.qwen import (
    confinement,
    deferral,
    generation,
    guards,
    jobfiles,
    jobtelemetry,
    ollama,
    patchcheck,
    pinning,
    prompting,
    responses,
)
from worker.qwen.contract import _GIB, DEFAULT_MODEL_TAG, INVALID_JOB_ID_OUTCOME, QwenGuardError
from worker.qwen.generation import GenerationResult, _GenerationRequest
from worker.qwen.jobtelemetry import JobIdentity, _JobRun
from worker.qwen.prompting import GenerationOptions


def _verdict(result: str | None) -> str:
    return "pass" if result is None else result


def _masked(value: object) -> object:
    """value with every string in it masked, dict keys included, recursively."""
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, dict):
        return {_masked(k): _masked(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_masked(item) for item in value]
    return value


def _explain_report(prepared: _PreparedJob) -> dict[str, object]:
    """Build the explain_mode report: guard results without calling the model.

    The files are read through the same descriptor-bound path a real run
    uses, and the prompt is assembled for real, so the prompt_budget
    verdict is the one the job would hit rather than an estimate.

    The report is persisted as the job's result and most of it echoes the
    payload (file paths, model, system text), so every string in it - keys
    included - is masked on the way out.

    memory_detail records which memory requirement applied (see MemoryCheck),
    using the same host and model the real run would check.
    """
    files, instruction, options = prepared.files, prepared.instruction, prepared.options
    contents = confinement._read_confined_bytes(files, prepared.root)
    memory = guards._assess_memory(prepared.host, options.model)
    per_file_bytes = {path: len(data) for path, data in contents.items()}
    # The system text shares the context window, so it counts here exactly
    # as it does in _check_prompt_budget.
    prompt_chars = len(instruction) + sum(per_file_bytes.values()) + len(options.system or "")
    prompt = prompting._build_prompt(
        instruction, confinement._prompt_files(contents, prepared.root)
    )
    report: dict[str, object] = {
        "resolved_files": [str(f) for f in files],
        "per_file_bytes": per_file_bytes,
        "total_prompt_chars": prompt_chars,
        "estimated_prompt_tokens": prompt_chars // 4,
        "assembled_prompt_tokens": prompting._estimate_request_tokens(prompt, options),
        "model": options.model,
        "options": {
            "system": options.system,
            "temperature": options.temperature,
            "max_tokens": options.max_tokens,
            "explain": options.explain,
        },
        "guard_results": {
            "confinement": "pass",
            "memory": _verdict(memory.verdict),
            "disk": _verdict(guards._check_disk_guard()),
            "admission": _verdict(guards._check_admission_cap()),
            "prompt_budget": _verdict(prompting._check_prompt_budget(prompt, options)),
        },
        "memory_detail": {
            "requirement": memory.requirement,
            "required_gb": memory.required_gb,
            # Floor to 2 decimal places so the displayed value stays on the same side
            # of the threshold as the guard's decision (round-to-nearest can flip it).
            "available_gb": None
            if memory.available_bytes is None
            else memory.available_bytes * 100 // _GIB / 100,
        },
    }
    return {mask_text(key): _masked(value) for key, value in report.items()}


@dataclass(frozen=True)
class _PreparedJob:
    """A validated payload: confined files plus the resolved options."""

    files: list[Path]
    instruction: str
    options: GenerationOptions
    host: str
    root: Path


def _handle_string_outcome(job_id: str, outcome: str) -> tuple[bool, object]:
    """Turn a deferred/terminal string outcome from _run_with_lock into a result tuple."""
    if outcome == "deferred-qwen-busy":
        return (False, deferral._deferral_outcome(job_id, "qwen-busy", outcome))
    if outcome == "deferred-low-memory":
        # The post-lock memory re-check: count it like the pre-lock deferral,
        # so the deferral bound still applies.
        return (False, deferral._deferral_outcome(job_id, "low-memory", outcome))
    return (False, outcome)


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _finalize_success(
    run: _JobRun, host: str, diff: str, response: dict[str, object]
) -> tuple[bool, object]:
    """Write the patch, compute stats/pinning, record telemetry facts, and build the success result."""
    patch_path = generation._write_patch_file(run.identity.job_id, diff)
    paths_touched, lines_changed = patchcheck.diff_stats(diff)
    run.pin = pinning._check_model_pin(host, run.identity.model)
    run.prompt_tokens = _int_or_none(response.get("prompt_eval_count"))
    run.completion_tokens = _int_or_none(response.get("eval_count"))
    run.patch_valid = True
    start_ns, end_ns = run.generation_ns or (run.start_ns, time.time_ns())

    result = generation._build_result(
        GenerationResult(
            patch_path=patch_path,
            patch_valid=True,
            files_touched=len(paths_touched),
            lines_changed=lines_changed,
            model=run.identity.model,
            model_digest=run.pin.running_digest,
            digest_matches=run.pin.matches_recorded,
            prompt_tokens=run.prompt_tokens,
            completion_tokens=run.completion_tokens,
            duration_ms=(end_ns - start_ns) // 1_000_000,
        )
    )
    return (True, result)


def _run_generation(run: _JobRun, prepared: _PreparedJob, timeout: float) -> tuple[bool, object]:
    """Guarded model call through result building. Assumes explain/admission/memory already checked."""
    contents = confinement._read_confined_bytes(prepared.files, prepared.root)
    files = confinement._prompt_files(contents, prepared.root)
    prompt = prompting._build_prompt(prepared.instruction, files)

    budget_verdict = prompting._check_prompt_budget(prompt, prepared.options)
    if budget_verdict is not None:
        return (False, budget_verdict)

    job_id = run.identity.job_id
    start_ns = time.time_ns()
    outcome = generation._run_with_lock(
        _GenerationRequest(job_id, prepared.host, prompt, files, prepared.options, timeout)
    )
    run.generation_ns = (start_ns, time.time_ns())

    if isinstance(outcome, str):
        return _handle_string_outcome(job_id, outcome)

    diff, response = outcome
    response_text = str(response.get("response") or "")
    try:
        disk_verdict = guards._check_disk_guard()
        if disk_verdict is not None:
            responses._persist_response(job_id, response_text)
            return (False, deferral._deferral_outcome(job_id, "low-disk", disk_verdict))

        return _finalize_success(run, prepared.host, diff, response)
    except Exception:
        responses._persist_response(job_id, response_text)
        raise


def _run_guarded(payload: dict[str, object], run: _JobRun) -> tuple[bool, object]:
    """Guards + generation, run inside the outer exception boundary."""
    job_id = run.identity.job_id
    if not jobfiles.is_safe_job_id(job_id):
        # Before anything else: every later step may build a path from it.
        return (False, INVALID_JOB_ID_OUTCOME)
    files, instruction = prompting._validate_payload(payload)
    # Every option is validated before confinement touches the disk.
    options = prompting._resolve_payload_options(payload)
    timeout = prompting._resolve_timeout(payload, options.max_tokens)
    root = jobfiles._repo_root().resolve()
    prepared = _PreparedJob(
        files=confinement.resolve_input_files(files, root),
        instruction=instruction,
        options=options,
        host=ollama.ollama_host(),
        root=root,
    )

    if prepared.options.explain:
        run.explain = True
        return (True, _explain_report(prepared))

    admission_verdict = guards._check_admission_cap()
    if admission_verdict is not None:
        return (False, admission_verdict)

    memory_verdict = guards._check_memory_guard(prepared.host, prepared.options.model)
    if memory_verdict is not None:
        return (False, deferral._deferral_outcome(job_id, "low-memory", memory_verdict))

    return _run_generation(run, prepared, timeout)


def _job_identity(job: dict[str, object], payload: dict[str, object]) -> JobIdentity:
    """Identity for telemetry, derived without any step that can raise."""
    try:
        attempt = deferral._as_int(job.get("attempts"), 0)
    except (TypeError, ValueError):
        attempt = 0
    return JobIdentity(
        job_id=str(job.get("id") or ""),
        model=str(payload.get("model") or DEFAULT_MODEL_TAG),
        attempt=attempt,
    )


def handle_qwen_patch(job: dict[str, object]) -> tuple[bool, object]:  # noqa - registered in handlers.REGISTRY
    """qwen_patch handler.

    job is the full job record; job["payload"] carries files, instruction,
    and optional model/system/temperature/max_tokens/explain/timeout keys.
    Never raises: the whole body runs inside one outer exception boundary
    that returns a masked, content-free string rather than letting a
    traceback (which could carry file content raised during prompt assembly)
    reach job_processing's unmasked error path.

    The boundary is also the single exit every outcome passes through, so
    three rules are applied here once rather than at each return site: every
    failure string is masked (job_processing writes it to last_error verbatim);
    the deferral side-channel file is deleted on success and on every
    terminal-* exit (contract.deferral_bound.cleanup); and exactly one span
    plus metrics are emitted for every outcome - guard exits, deferrals and
    internal errors included. The one exception is a successful explain-mode
    run, which is a dry-run report rather than a job outcome.
    """
    raw_payload = job.get("payload")
    payload = dict(raw_payload) if isinstance(raw_payload, dict) else {}
    run = _JobRun(identity=_job_identity(job, payload), start_ns=time.time_ns())
    try:
        ok, out = _run_guarded(payload, run)
    except QwenGuardError as exc:
        ok, out = False, str(exc)
    except Exception as exc:  # nosec B110 - exception boundary: convert to a content-free terminal string per contract.redaction.exception_boundary
        ok, out = False, f"terminal-internal-error: {type(exc).__name__}"
    if not ok:
        out = mask_text(str(out))
    if ok or str(out).startswith("terminal-"):
        deferral._clear_deferral_state(run.identity.job_id)
    if not (ok and run.explain):
        jobtelemetry._emit_telemetry(
            jobtelemetry._telemetry_event(run, "success" if ok else str(out), time.time_ns())
        )
    return ok, out
