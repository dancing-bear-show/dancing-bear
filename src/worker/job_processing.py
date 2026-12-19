"""Worker job processing: config, job context, outcome dispatch, and JobProcessor."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path

from core.cli_errors import UsageError
from core.cli_output import OutputWriter
from core.pipeline import BaseProducer, RequestConsumer, ResultEnvelope, SafeProcessor
from worker import daemon_support as ds
from worker import queue_maintenance as qm
from worker import queue_transitions as qt
from worker._helpers import log_perf_jsonl
from worker.daemon_support import _THREAD_START_FAILED_REASON
from worker.handlers import REGISTRY as HANDLERS

logger = logging.getLogger(__name__)


def _finish_or_retry(proc_path: Path, ctx: JobContext, config: WorkerConfig, reason: str) -> None:
    """Finish the job as errored if attempts are exhausted, else retry it."""
    attempts = ctx.attempts + 1
    if attempts >= ctx.max_attempts:
        qt.finish(proc_path, success=False, error_msg=reason, claim_token=ctx.claim_token)
    else:
        qt.retry(proc_path, delay_sec=config.backoff, reason=reason, claim_token=ctx.claim_token)


# ============================================================================
# Dataclasses
# ============================================================================


@dataclass
class WorkerConfig:
    """Configuration for worker daemon/processing."""

    backoff: int = 60
    max_per_tick: int = 3
    max_inflight: int = 0
    job_timeout: int = 0
    interval: float = 5.0
    # Seconds the daemon waits for running jobs after a stop request before
    # requeueing them; also bounds the requeue's transition-lock wait, but not
    # its filesystem I/O. Kept below launchd's default ExitTimeOut (20s) to
    # leave the requeue room before SIGKILL; a requeue killed mid-way is
    # recovered at the next start from its shutdown-timeout marker.
    shutdown_grace: float = 10.0


@dataclass
class JobContext:
    """Context for processing a single job."""

    job_path: Path
    job_data: dict[str, object]
    job_type: str
    attempts: int
    max_attempts: int
    # This worker's claim on the processing/ file (see qt.claim_token); outcome
    # transitions pass it so a job requeued or re-claimed elsewhere is left alone.
    claim_token: str | None = None

    @classmethod
    def from_item(
        cls,
        job_path: Path,
        job_data: dict[str, object],
        *,
        claim_token: str | None = None,
    ) -> JobContext:
        """Create JobContext from queue item."""
        raw_attempts = job_data.get("attempts") or 0
        raw_max = job_data.get("max_attempts") or 3
        return cls(
            job_path=job_path,
            job_data=job_data,
            job_type=str(job_data.get("type") or ""),
            attempts=int(raw_attempts) if isinstance(raw_attempts, (int, float, str)) else 0,
            max_attempts=int(raw_max) if isinstance(raw_max, (int, float, str)) else 3,
            claim_token=claim_token,
        )


@dataclass
class JobRequest:
    """Request payload for a single job invocation."""

    job_id: str
    payload: dict[str, object]


@dataclass
class JobResult:
    """Result of a single job invocation."""

    outcome: str
    logs: list[str]


@dataclass(frozen=True)
class OutcomeContext:
    """Bundle of state for dispatching a job outcome to queue operations."""

    proc_path: Path
    ctx: JobContext
    duration: int
    command: str
    config: WorkerConfig


# ============================================================================
# Outcome dispatch
# ============================================================================


def _handle_outcome(outcome_ctx: OutcomeContext, success: bool, out: object) -> None:
    """Dispatch a completed handler invocation to the appropriate queue operation."""
    proc_path = outcome_ctx.proc_path
    ctx = outcome_ctx.ctx
    duration = outcome_ctx.duration
    command = outcome_ctx.command
    config = outcome_ctx.config
    out_str = str(out)
    token = ctx.claim_token
    if success:
        qt.finish(proc_path, success=True, result=out, claim_token=token)
        log_perf_jsonl("worker", duration, args=[command, ctx.job_type, "ok"], exit_code=0)
    elif out_str.startswith("deferred-"):
        # Handler requested deferral — move back to pending without consuming
        # an attempt, inside the same transition as the move itself.
        qt.retry(
            proc_path,
            delay_sec=config.backoff,
            reason=out_str,
            claim_token=token,
            count_attempt=False,
        )
        log_perf_jsonl("worker", duration, args=[command, ctx.job_type, "deferred"], exit_code=0)
    elif out_str.startswith("terminal-"):
        # Handler signalled an unrecoverable failure — skip retry loop entirely.
        qt.finish(proc_path, success=False, error_msg=out_str, claim_token=token)
        log_perf_jsonl("worker", duration, args=[command, ctx.job_type, "terminal"], exit_code=1)
    else:
        status = "error" if ctx.attempts + 1 >= ctx.max_attempts else "retry"
        _finish_or_retry(proc_path, ctx, config, out_str)
        log_perf_jsonl("worker", duration, args=[command, ctx.job_type, status], exit_code=1)


# ============================================================================
# SafeProcessor / BaseProducer pipeline wrappers
# ============================================================================


class JobSafeProcessor(SafeProcessor[JobRequest, JobResult]):
    """SafeProcessor wrapper for a single job invocation.

    Delegates to the registered handler for the job type and returns a
    JobResult carrying the outcome string and any log lines.
    """

    def __init__(self, job_type: str, job_data: dict[str, object]) -> None:
        self._job_type = job_type
        self._job_data = job_data

    def _process_safe(self, payload: JobRequest) -> JobResult:
        """Invoke the handler and return a JobResult; raises on unrecoverable error."""
        handler = HANDLERS.get(self._job_type)
        if not handler:
            raise UsageError(f"unknown handler: {self._job_type}")
        success, out = handler(self._job_data)
        outcome = "success" if success else str(out)
        logs: list[str] = [str(out)] if out else []
        return JobResult(outcome=outcome, logs=logs)


class JobResultProducer(BaseProducer):
    """BaseProducer that dispatches a completed JobResult to the queue outcome handler."""

    def __init__(
        self,
        outcome_ctx: OutcomeContext,
        writer: OutputWriter | None = None,
    ) -> None:
        super().__init__(writer)
        self._outcome_ctx = outcome_ctx

    def _produce_success(self, payload: JobResult, diagnostics: dict[str, object] | None) -> None:
        """Dispatch outcome to queue operations based on the outcome string."""
        success = payload.outcome == "success"
        if not success:
            out_val: object = payload.outcome
        elif payload.logs:
            out_val = payload.logs[0]
        else:
            out_val = True
        _handle_outcome(self._outcome_ctx, success, out_val)


# ============================================================================
# Job Processor
# ============================================================================


class JobProcessor:
    """Processes individual jobs from the queue."""

    def __init__(self, config: WorkerConfig, command: str) -> None:
        """Initialize processor with configuration."""
        self.config = config
        self.command = command

    def process_one(self, job_path: Path, job_data: dict[str, object]) -> int:
        """Claim a pending job, then process it via ``process_claimed``.

        Returns:
            1 if processed, 0 if skipped (already claimed by another worker,
            or the claim's metadata write failed and the token could not be
            recovered)
        """
        st = time.time()
        claim = qt.start_processing(job_path)

        if claim is None:
            # Already claimed by another worker
            return 0

        proc_path, token = claim
        if not token:
            # start_processing's metadata write failed: the same undefined
            # ownership state _start_batch treats as a lost claim. Requeuing
            # here (rather than calling process_claimed with claim_token=None,
            # which would run the handler and let every finish()/retry() call
            # skip its ownership check) keeps run_once consistent with the
            # daemon-tick path.
            #
            # claim_token=None (explicit, not omitted) makes requeue_processing
            # verify under the transition lock that the record still carries no
            # token, rather than requeuing this stem unconditionally: another
            # worker's reaper could have already reclaimed it with a real
            # token in the time between the metadata failure and this call.
            logger.warning(
                "worker claim token missing for job %s after start_processing; requeueing",
                job_path.stem,
            )
            # A failed requeue leaves a recovery marker (see _release_unrun_claim).
            ds._release_unrun_claim(job_path.stem, None, _THREAD_START_FAILED_REASON)
            return 0

        self.process_claimed(proc_path, job_data, started_at=st, claim_token=token)
        return 1

    def process_claimed(
        self,
        proc_path: Path,
        job_data: dict[str, object],
        *,
        started_at: float | None = None,
        claim_token: str | None = None,
    ) -> None:
        """Process a job this worker has already moved into processing/.

        The daemon tick claims each job itself before starting a thread on
        this method, so only confirmed claims ever run here. ``started_at``
        lets ``process_one`` include its claim in the logged duration.
        Every path ends in a queue transition (finish or retry), each passing
        ``claim_token`` so it does nothing if the job was requeued meanwhile.
        """
        st = time.time() if started_at is None else started_at
        ctx = JobContext.from_item(proc_path, job_data, claim_token=claim_token)

        # A non-object payload can never be handled — terminal failure, no retry.
        raw_payload = job_data.get("payload")
        if raw_payload is not None and not isinstance(raw_payload, dict):
            qt.finish(
                proc_path,
                success=False,
                error_msg=f"invalid payload: expected object, got {type(raw_payload).__name__}",
                claim_token=claim_token,
            )
            log_perf_jsonl(
                "worker",
                int((time.time() - st) * 1000),
                args=[self.command, "invalid_payload", ctx.job_type],
                exit_code=2,
            )
            return
        base_payload: dict[str, object] = dict(raw_payload or {})

        # Resolve effective per-job timeout
        job_timeout_sec = qm.effective_job_timeout(job_data, self.config.job_timeout)
        if job_timeout_sec > 0:
            base_payload["timeout"] = job_timeout_sec
        # Handlers always see an object payload, whether or not a timeout applies.
        job_data = {**job_data, "payload": base_payload}

        # Check for handler — unknown type is a terminal failure, no retry.
        handler = HANDLERS.get(ctx.job_type)
        if not handler:
            qt.finish(
                proc_path,
                success=False,
                error_msg=f"unknown handler: {ctx.job_type}",
                claim_token=claim_token,
            )
            log_perf_jsonl(
                "worker",
                int((time.time() - st) * 1000),
                args=[self.command, "unknown", ctx.job_type],
                exit_code=2,
            )
            return

        # Execute handler via JobSafeProcessor; always call finish/retry even on exception.
        request = JobRequest(job_id=str(job_data.get("id") or ""), payload=dict(base_payload))
        processor = JobSafeProcessor(ctx.job_type, job_data)
        envelope: ResultEnvelope[JobResult] = processor.process(RequestConsumer(request).consume())

        duration = int((time.time() - st) * 1000)

        if not envelope.ok():
            # SafeProcessor caught an exception — treat as handler-raised error.
            reason = (envelope.diagnostics or {}).get("message", "handler raised: unknown error")
            _finish_or_retry(proc_path, ctx, self.config, str(reason))
            log_perf_jsonl(
                "worker",
                duration,
                args=[self.command, ctx.job_type, "exception"],
                exit_code=2,
            )
            return

        outcome_ctx = OutcomeContext(
            proc_path=proc_path,
            ctx=ctx,
            duration=duration,
            command=self.command,
            config=self.config,
        )
        producer = JobResultProducer(outcome_ctx)
        producer.produce(envelope)
