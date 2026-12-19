"""Per-job telemetry: one span plus metrics for every handler outcome.

``export_job_span``/``export_job_metrics`` are imported by name here, so
tests patch ``worker.qwen.jobtelemetry.export_job_span``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from core.secrets import mask_text
from worker.qwen.contract import JOB_TYPE
from worker.qwen.pinning import ModelPin
from worker.qwen_telemetry import (
    describe_exception,
    export_in_background,
    export_job_metrics,
    export_job_span,
)

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class JobIdentity:
    """job_id/model/attempt travel together from _run_guarded through to
    telemetry and result-building; grouping them keeps call sites at or
    under the 5-parameter guideline."""

    job_id: str
    model: str
    attempt: int


@dataclass
class _JobRun:
    """Per-job telemetry facts, filled in as the job progresses.

    handle_qwen_patch emits exactly one span + metrics from this at its
    single exit, whatever the outcome. A guard exit leaves generation_ns and
    the token counts unset, so its span covers the handler's own run and no
    token metrics are sent.
    """

    identity: JobIdentity
    start_ns: int
    generation_ns: tuple[int, int] | None = None
    patch_valid: bool | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    pin: ModelPin | None = None
    explain: bool = False


@dataclass(frozen=True)
class _TelemetryEvent:
    """The fields _emit_telemetry needs, grouped to keep its signature short."""

    identity: JobIdentity
    outcome: str
    patch_valid: bool | None
    start_ns: int
    end_ns: int
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    pin: ModelPin | None = None


def _telemetry_event(run: _JobRun, outcome: str, end_ns: int) -> _TelemetryEvent:
    """The model call's own window when there was one, else the handler's run."""
    start_ns, stop_ns = (
        run.generation_ns if run.generation_ns is not None else (run.start_ns, end_ns)
    )
    return _TelemetryEvent(
        run.identity,
        outcome,
        run.patch_valid,
        start_ns,
        stop_ns,
        run.prompt_tokens,
        run.completion_tokens,
        run.pin,
    )


def _telemetry_attrs(event: _TelemetryEvent) -> dict[str, object]:
    """Span attributes for event, every string value masked.

    job_id, model and outcome can all carry payload- or model-derived text
    (a transient outcome embeds the transport's error message), so the
    masking is applied to the whole mapping rather than per field.
    """
    attrs: dict[str, object] = {
        "qwen.job_id": event.identity.job_id,
        "qwen.job_type": JOB_TYPE,
        "qwen.model": event.identity.model,
        "qwen.outcome": event.outcome,
        "qwen.attempt": event.identity.attempt,
        "qwen.patch_valid": event.patch_valid,
    }
    if event.prompt_tokens is not None:
        attrs["qwen.prompt_tokens"] = event.prompt_tokens
    if event.completion_tokens is not None:
        attrs["qwen.completion_tokens"] = event.completion_tokens
    if event.pin is not None:
        attrs["qwen.model_pin"] = event.pin.status
        attrs["qwen.model_digest"] = event.pin.running_digest
    attrs["qwen.generation_duration_ms"] = (event.end_ns - event.start_ns) // 1_000_000
    return {
        key: mask_text(value) if isinstance(value, str) else value for key, value in attrs.items()
    }


def _export_event(event: _TelemetryEvent, attrs: dict[str, object]) -> None:
    # export_job_span/export_job_metrics are imported at module scope (not
    # locally) specifically so
    # mock.patch("worker.qwen.jobtelemetry.export_job_span", ...) — patch
    # where the name is used, per house convention — actually intercepts
    # these calls. Each call sits in its own try/except so a
    # failure in one can never skip the other: span and metrics export are
    # independent best-effort paths.
    try:
        export_job_span(attrs, event.start_ns, event.end_ns)
    except Exception as exc:  # nosec B110 - contract.telemetry.failure_is_nonfatal: export must never affect job outcome, independent of export_job_span's own internal guard
        _log.debug("qwen: span telemetry export raised (non-fatal): %s", describe_exception(exc))
    try:
        duration_ms = (event.end_ns - event.start_ns) / 1_000_000
        export_job_metrics(attrs, duration_ms, event.prompt_tokens, event.completion_tokens)
    except Exception as exc:  # nosec B110 - contract.telemetry.failure_is_nonfatal: export must never affect job outcome, independent of export_job_metrics's own internal guard
        _log.debug("qwen: metrics telemetry export raised (non-fatal): %s", describe_exception(exc))


def _emit_telemetry(event: _TelemetryEvent) -> None:
    """Hand the span and metrics to one background export thread and return.

    The attributes are built (and masked) here, on the job's thread; only
    the network calls move off it, so a slow or blackholed collector never
    delays the job.
    """
    try:
        attrs = _telemetry_attrs(event)
        export_in_background(lambda: _export_event(event, attrs))
    except Exception as exc:  # nosec B110 - contract.telemetry.failure_is_nonfatal: even failing to schedule the export must not affect the job
        _log.debug(
            "qwen: could not schedule telemetry export (non-fatal): %s", describe_exception(exc)
        )
