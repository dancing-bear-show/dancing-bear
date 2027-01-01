"""qwen_patch job handler: local Ollama-backed code-patch generation.

Registered as ``REGISTRY["qwen_patch"] = handle_qwen_patch`` in
``worker.handlers`` (from ``worker.qwen.handler``). Given a set of
repo-relative files and a natural-language instruction, prompts a local
Ollama model (default ``qwen2.5-coder:14b``) for SEARCH/REPLACE edit blocks,
applies them to the file contents in memory, builds the unified diff locally
with ``difflib``, validates it with ``git apply --check``, and writes it to a
patch file under ``core.paths.output_dir("qwen")``. The patch is never applied
by this handler. The model is not asked for a diff: measured against
qwen2.5-coder:14b it got hunk-header line counts wrong in every sample. See
``worker.qwen_edits``.

Modules (each symbol lives in exactly one; import the module that owns it):

* ``contract`` - thresholds, fixed names, errors and outcome strings
* ``jobfiles`` - job-scoped paths and the qwen state/output directories
* ``confinement`` - input allowlist/denylist and descriptor-bound reads
* ``ollama`` - Ollama transport seams and failure classification
* ``guards`` - memory, disk and admission guards
* ``patchcheck`` - ``git apply --check`` and the patch caps
* ``modellock`` - the process-wide model-call lock
* ``deferral`` - the per-job deferral bound
* ``pinning`` - model digest pinning (``qwen pin-model``)
* ``responses`` - saved, masked model responses and their pruning
* ``prompting`` - payload validation, options, timeouts, prompt assembly
* ``jobtelemetry`` - per-job span and metrics
* ``generation`` - the guarded model call through the validated diff
* ``handler`` - ``handle_qwen_patch``, the single exit for every outcome
* ``chat_summarize`` - the ``chat_summarize`` job handler (WhatsApp chat summaries)

Every string derived from payload content or model output that reaches the
result (success, failure or explain report), a log line or telemetry is
masked via ``core.secrets.mask_text`` first. The prompt itself is never
persisted. File contents reach disk in two places, both outside the checkout:
the generated patch artifact, and - only when a job fails after the model
answered - the model's raw response, masked and capped, at
``output_dir("qwen")/responses/<job_id>.txt`` (mode 0600) for diagnosis. See
``responses._persist_response``; ``responses.prune_responses`` backs
``worker purge --folders qwen-responses``.
"""
