"""qwen_patch contract: guard thresholds, fixed names, errors and outcome strings.

``THRESHOLDS`` is the single mutable seam here: every other qwen module reads
it as ``contract.THRESHOLDS`` at call time, so a test patches it once with
``mock.patch("worker.qwen.contract.THRESHOLDS", ...)``.

Outcome strings (the handler's second return value on failure):

* ``terminal-invalid-job-id`` - job id is not a safe file-name component
* ``terminal-invalid-payload: <reason>``
* ``terminal-path-not-allowed: <path>`` - input confinement
* ``terminal-lane-over-capacity`` - admission cap
* ``terminal-prompt-too-large`` - assembled prompt exceeds the context budget
* ``terminal-model-not-found`` - HTTP 404 from Ollama
* ``terminal-ollama-request-rejected: http-error-<code>`` - any other HTTP
  status that retrying cannot fix (400, 401, 403, ...)
* ``terminal-output-truncated`` - Ollama stopped at the output cap
  (``done_reason`` "length"); checked before the edit blocks are parsed
* ``terminal-no-edits-found`` - the response holds no SEARCH/REPLACE block
* ``terminal-edit-malformed`` - a block is missing a marker (e.g. truncated)
* ``terminal-edit-outside-inputs`` - a block names a file that is not an input
* ``terminal-edit-not-found`` / ``terminal-edit-ambiguous`` - a SEARCH body
  matches the file's current content zero times / more than once (an empty
  SEARCH is ambiguous)
* ``terminal-no-change`` - the edits apply but change nothing
* ``terminal-patch-does-not-apply`` - the locally built diff fails
  ``git apply --check`` (fail-closed backstop)
* ``terminal-patch-too-broad`` - caps, denied targets, binary or unparseable
  path headers
* ``terminal-binary-input: <path>`` - a confined input file contains a NUL
  byte (binary, even when it is valid UTF-8)
* ``terminal-not-utf8: <path>`` - a confined input file is not valid UTF-8
* ``terminal-deferral-limit[: <reason>]``
* ``terminal-internal-error: <exception type>``
* ``deferred-low-memory`` / ``deferred-qwen-busy`` / ``deferred-low-disk``
* ``ollama-request-failed: <detail>`` - plain, retryable transport failure
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class QwenThresholds:
    """Frozen threshold table for the qwen_patch handler's guards."""

    wait_ceiling_sec: float = 180
    lock_poll_interval_sec: float = 2
    # Must stay strictly greater than ollama_request_timeout_sec: a lock held
    # by a live job that is still inside its model call must never read as
    # stale.
    stale_ceiling_sec: float = 2400
    deferral_ceiling_count: int = 20
    deferral_wallclock_ceiling_min: float = 45
    # Measured with `ollama ps`: 9.5 GB at num_ctx 8192, 10 GB at 16384.
    model_resident_gb: float = 10
    memory_margin_gb: float = 4
    max_file_bytes: int = 200_000
    # payload.files entries accepted, checked on the raw list before any
    # path is resolved, stat'd or opened. At num_ctx 16384 with the default
    # max_tokens 8192, the prompt budget is 8192 tokens, ~32 KiB of text
    # (chars/4), so a request naming more than 32 files cannot carry a
    # useful share of each one; the cap bounds the per-file
    # confinement work that runs before the prompt-budget guard can refuse.
    max_input_files: int = 32
    max_files: int = 8
    max_lines: int = 400
    min_free_disk_gb: float = 5
    max_lane_depth: int = 10
    # Measured generation rate used to derive per-request timeouts from
    # max_tokens.  At num_ctx 16384 and max_tokens 16383 (~1,531 s of
    # generation at 10.7 tok/s) plus overhead this yields ~1,965 s, which
    # fits under the 2,000 s hard ceiling and below stale_ceiling_sec (2,400).
    tok_per_sec: float = 10.7
    request_timeout_overhead_sec: float = 434.0
    # Hard ceiling on the request timeout; must stay strictly below
    # stale_ceiling_sec.  Sized so the derived timeout for max_tokens up to
    # num_ctx - 1 (16,383) never exceeds it:
    #   ceil(16383 / 10.7 + 434) = 1,965 s  <  2,000 s.
    ollama_request_timeout_sec: float = 2000
    num_ctx: int = 16384
    # Retention for responses/ (see _prune_response_entries): a persisted
    # response older than the age is removed on the next persist, and at
    # most max_files responses are kept, newest first. At the 256 KiB
    # per-file cap, 200 files bounds the directory at ~50 MiB. An idle
    # worker prunes nothing; `worker purge --folders qwen-responses` does.
    response_retention_days: float = 14
    response_retention_max_files: int = 200


THRESHOLDS = QwenThresholds()


JOB_TYPE = "qwen_patch"


DEFAULT_MODEL_TAG = "qwen2.5-coder:14b"


DEFAULT_OLLAMA_HOST = "http://localhost:11434"


OLLAMA_HOST_ENV = "QWEN_OLLAMA_HOST"


_GIB = 1024**3


ALLOWLIST_DIRS = ("src/", "tests/", "bin/", "workflows/", "concerns/", "docs/")


DENYLIST_NAMES = ("credentials.ini", "id_rsa", "id_ed25519")


DENYLIST_SUFFIXES = (".pem", ".p12")


DENIED_PATCH_PREFIXES = (".github/", "bin/", "configs/", ".claude/")


class QwenGuardError(Exception):
    """Raised by a guard that rejects a job; str(exc) is the outcome string."""


class QwenTransientError(Exception):
    """A retryable transport failure (connection refused, timeout, HTTP 5xx,
    malformed response body).

    Deliberately distinct from QwenGuardError: str(exc) here is NOT an outcome
    string. It becomes a plain (unprefixed) failure per contract.retry_map, so
    job_processing's normal attempts/backoff loop handles it rather than the
    terminal/deferred fast paths.
    """


TRANSIENT_OUTCOME_PREFIX = "ollama-request-failed"


INVALID_JOB_ID_OUTCOME = "terminal-invalid-job-id"


# Terminal, not retried: the same prompt and max_tokens truncate again.
OUTPUT_TRUNCATED_OUTCOME = "terminal-output-truncated"
