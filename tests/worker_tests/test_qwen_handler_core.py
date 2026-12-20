"""Tests for worker.qwen.handler: happy path, retry_map, backward compatibility, exception boundary."""

from __future__ import annotations

import os
import time
import unittest.mock as mock
import urllib.error
from pathlib import Path

from tests.worker_tests.qwen_fixtures import (
    GREET_DIFF,
    GREET_PATH,
    MODEL,
    REAL_GIT_APPLY_CHECK,
    RESULT_SCHEMA_KEYS,
    RUNNING_DIGEST,
    QwenHandlerCase,
    edit_block,
    http_error,
    model_says,
    require,
)
from tests.worker_tests.qwen_handler_helpers import _PLAIN
from worker import queue_maintenance as qm
from worker import queue_ops as q
from worker import queue_transitions as qt
from worker.qwen import contract as qwen_contract
from worker.qwen import handler as qwen_handler
from worker.qwen import prompting as qwen_prompting


class QwenHandlerHappyPathTests(QwenHandlerCase):
    """A 200 response carrying an edit block succeeds."""

    def test_valid_diff_returns_success_matching_result_schema(self) -> None:
        ok, result = self.run_handler()

        self.assertTrue(ok)
        result = self.as_dict(result)
        self.assertEqual(set(result), RESULT_SCHEMA_KEYS)
        self.assertIs(result["patch_valid"], True)
        self.assertEqual(result["files_touched"], 1)
        self.assertEqual(result["lines_changed"], 2)
        self.assertEqual(result["model"], MODEL)
        self.assertEqual(result["model_digest"], RUNNING_DIGEST)
        self.assertIsNone(result["digest_matches_recorded"])
        self.assertEqual(result["prompt_tokens"], 84)
        self.assertEqual(result["completion_tokens"], 57)
        duration_ms = result["duration_ms"]
        self.assertIsInstance(duration_ms, int)
        self.assertGreaterEqual(int(str(duration_ms)), 0)
        self.assertIsNone(result["deferral_reasons"])
        self.assertEqual(len(self.generate_requests()), 1)

    def test_patch_artifact_holds_the_built_diff_under_patch_dir(self) -> None:
        ok, result = self.run_handler()

        self.assertTrue(ok)
        result = self.as_dict(result)
        patch_path = Path(str(result["patch_path"]))
        self.assertEqual(patch_path, self.patch_dir / "qwen-test-job.patch")
        self.assertEqual(patch_path.read_text(encoding="utf-8"), GREET_DIFF)
        self.assertEqual(self.patch_files(), [patch_path])

    def test_request_body_matches_the_transport_contract(self) -> None:
        self.run_handler({"system": "be terse"})

        [(url, raw_body, timeout)] = self.generate_requests()
        self.assertEqual(url, "http://localhost:11434/api/generate")
        body = require(raw_body)
        self.assertEqual(body["model"], MODEL)
        self.assertIs(body["stream"], False)
        self.assertEqual(body["system"], "be terse")
        self.assertEqual(
            body["options"], {"temperature": 0.2, "num_predict": 8192, "num_ctx": 16384}
        )
        self.assertAlmostEqual(require(timeout), qwen_prompting._derived_timeout(8192), places=1)
        self.assertIn("return the greeting", body["prompt"])

    def test_ollama_host_env_override_is_used(self) -> None:
        os.environ["QWEN_OLLAMA_HOST"] = "http://ollama.test:1234"

        ok, _ = self.run_handler()

        self.assertTrue(ok)
        self.assertEqual(self.generate_requests()[0][0], "http://ollama.test:1234/api/generate")

    def test_timeout_payload_defaults_to_derived_honours_less_and_caps_more(self) -> None:
        """Invalid timeouts are covered by QwenOptionValidationTests.

        With no explicit timeout the sent value is derived from max_tokens
        (default 8192).  A smaller caller-supplied timeout is honoured; a
        larger one is capped at ollama_request_timeout_sec (2000).
        """
        default = qwen_prompting._derived_timeout(8192)
        cases: list[tuple[float | None, float]] = [
            (None, default),
            (42, 42),
            (7.5, 7.5),
            (300, 300),
            (1200, 1200),
            (3600, qwen_contract.THRESHOLDS.ollama_request_timeout_sec),
        ]
        for raw, expected in cases:
            with self.subTest(timeout=raw):
                self.requests.clear()
                self.run_handler({"timeout": raw})
                sent = require(self.generate_requests()[0][2])
                if raw is None:
                    self.assertAlmostEqual(sent, expected, places=1)
                else:
                    self.assertEqual(sent, expected)

    def test_built_diff_passes_the_real_git_apply_check(self) -> None:
        with mock.patch(
            "worker.qwen.patchcheck._git_apply_check", wraps=REAL_GIT_APPLY_CHECK
        ) as check:
            ok, result = self.run_handler()

        self.assertTrue(ok, result)
        check.assert_called_once()
        self.assertEqual(check.call_args.args[0], GREET_DIFF)
        self.assertTrue(REAL_GIT_APPLY_CHECK(GREET_DIFF, self.repo_root))
        self.assertFalse(REAL_GIT_APPLY_CHECK(GREET_DIFF.replace("print", "echo"), self.repo_root))


class QwenRetryMapTests(QwenHandlerCase):
    """Every row of contract.json's retry_map, by exact outcome string."""

    def _assert_plain(self, out: object, detail: str) -> None:
        self.assertEqual(out, f"{_PLAIN}: {detail}")

    def test_connection_refused_is_plain_failure(self) -> None:
        self.generate_error = urllib.error.URLError(
            ConnectionRefusedError(61, "Connection refused")
        )

        ok, out = self.run_handler()

        self.assertFalse(ok)
        self._assert_plain(out, "[Errno 61] Connection refused")

    def test_connect_timeout_is_plain_failure(self) -> None:
        self.generate_error = urllib.error.URLError(TimeoutError("timed out"))

        ok, out = self.run_handler()

        self.assertFalse(ok)
        self._assert_plain(out, "timed out")

    def test_read_timeout_is_plain_failure(self) -> None:
        """A timeout during resp.read() escapes urlopen unwrapped."""
        self.generate_error = TimeoutError("timed out")

        ok, out = self.run_handler()

        self.assertFalse(ok)
        self._assert_plain(out, "timed out")

    def test_http_5xx_is_plain_failure(self) -> None:
        self.generate_error = http_error(503)

        ok, out = self.run_handler()

        self.assertFalse(ok)
        self._assert_plain(out, "http-error-503")

    def test_http_404_model_not_found_is_terminal(self) -> None:
        self.generate_error = http_error(404)

        ok, out = self.run_handler()

        self.assertFalse(ok)
        self.assertEqual(out, "terminal-model-not-found")

    def test_client_errors_are_terminal_not_retried(self) -> None:
        """Re-sending a refused request cannot fix it, so it must not burn attempts."""
        for status in (400, 401, 403, 405, 413, 422):
            with self.subTest(status=status):
                self.generate_error = http_error(status)

                ok, out = self.run_handler()

                self.assertFalse(ok)
                self.assertEqual(out, f"terminal-ollama-request-rejected: http-error-{status}")

    def test_retryable_statuses_stay_plain(self) -> None:
        """5xx, 408 and 429 are transient: plain failures the queue retries."""
        for status in (408, 429, 500, 502, 503, 504):
            with self.subTest(status=status):
                self.generate_error = http_error(status)

                ok, out = self.run_handler()

                self.assertFalse(ok)
                self._assert_plain(out, f"http-error-{status}")

    def test_seam_error_shapes_classify_by_status(self) -> None:
        """The exact shapes _ollama_request emits, injected at the seam."""
        cases = (
            (qwen_contract.QwenGuardError("http-error-404"), "terminal-model-not-found"),
            (qwen_contract.QwenGuardError("http-error-503"), f"{_PLAIN}: http-error-503"),
            (ConnectionError("refused"), f"{_PLAIN}: refused"),
        )
        for exc, expected in cases:
            with (
                self.subTest(exc=repr(exc)),
                mock.patch("worker.qwen.ollama._ollama_request", side_effect=exc),
            ):
                self.assertEqual(self.run_handler(), (False, expected))

    def test_malformed_json_body_is_plain_failure(self) -> None:
        for raw, detail in (
            (b"<html>502 Bad Gateway</html>", "malformed response body"),
            (b"\xff\xfe", "malformed response body"),
            (b"[1, 2]", "response body is not a JSON object"),
        ):
            with self.subTest(raw=raw):
                self.generate_raw = raw
                ok, out = self.run_handler()
                self.assertFalse(ok)
                self._assert_plain(out, detail)

    def test_no_edit_blocks_is_terminal(self) -> None:
        responses: tuple[dict[str, object], ...] = (
            {"response": "sorry, I cannot help with that"},
            {"response": ""},
            {"error": "model runner crashed"},
            model_says(f"```diff\n{GREET_DIFF}```"),
        )
        for response in responses:
            with self.subTest(response=response):
                self.generate_response = response
                self.assertEqual(self.run_handler(), (False, "terminal-no-edits-found"))
        self.assertEqual(self.patch_files(), [])

    def test_each_edit_outcome_reaches_the_handler_result(self) -> None:
        cases = (
            (edit_block("src/other.py", "def greet(name):", "x"), "terminal-edit-outside-inputs"),
            (edit_block(GREET_PATH, "absent line", "x"), "terminal-edit-not-found"),
            (
                f"FILE: {GREET_PATH}\n<<<<<<< SEARCH\n=======\nx\n>>>>>>> REPLACE\n",
                "terminal-edit-ambiguous",
            ),
            (edit_block(GREET_PATH, "def greet(name):", "def greet(name):"), "terminal-no-change"),
            (
                f"FILE: {GREET_PATH}\n<<<<<<< SEARCH\ndef greet(name):\n=======\n",
                "terminal-edit-malformed",
            ),
        )
        for text, expected in cases:
            with self.subTest(expected=expected):
                self.generate_response = model_says(text)
                self.assertEqual(self.run_handler(), (False, expected))
        self.assertEqual(self.patch_files(), [])

    def test_patch_fails_git_apply_check_is_terminal(self) -> None:
        with mock.patch("worker.qwen.patchcheck._git_apply_check", return_value=False):
            ok, out = self.run_handler()

        self.assertFalse(ok)
        self.assertEqual(out, "terminal-patch-does-not-apply")
        self.assertEqual(self.patch_files(), [])

    def test_disallowed_files_path_is_terminal_path_not_allowed(self) -> None:
        outside = Path(self.tmpdir) / "outside.txt"
        outside.write_text("root:x:0:0::/root:/bin/bash\n", encoding="utf-8")

        with mock.patch("pathlib.Path.read_text", side_effect=AssertionError("file was read")):
            ok, out = self.run_handler({"files": ["../outside.txt"]})

        self.assertFalse(ok)
        self.assertEqual(out, "terminal-path-not-allowed: ../outside.txt")
        self.assertEqual(self.generate_requests(), [])

    def test_nonexistent_file_inside_allowlist_is_terminal_path_not_allowed(self) -> None:
        ok, out = self.run_handler({"files": ["src/missing.py"]})

        self.assertFalse(ok)
        self.assertEqual(out, "terminal-path-not-allowed: src/missing.py")

    def test_patch_too_broad_is_terminal(self) -> None:
        """Real check_patch_caps, fed through the handler: one edit to each of
        max_files + 1 input files."""
        paths = [f"src/example/f{i}.py" for i in range(qwen_contract.THRESHOLDS.max_files + 1)]
        for i, path in enumerate(paths):
            (self.repo_root / path).write_text(f"line{i}\n", encoding="utf-8")
        self.generate_response = model_says(
            "".join(edit_block(path, f"line{i}", f"changed{i}") for i, path in enumerate(paths))
        )

        ok, out = self.run_handler({"files": paths})

        self.assertFalse(ok)
        self.assertEqual(out, "terminal-patch-too-broad")
        self.assertEqual(self.patch_files(), [])

    def test_prompt_too_large_is_terminal(self) -> None:
        with mock.patch("worker.qwen.contract.THRESHOLDS", qwen_contract.QwenThresholds(num_ctx=1)):
            ok, out = self.run_handler()

        self.assertFalse(ok)
        self.assertEqual(out, "terminal-prompt-too-large")
        self.assertEqual(self.generate_requests(), [])

    def test_max_tokens_leaving_no_room_for_the_prompt_is_prompt_too_large(self) -> None:
        """num_ctx - 1 is the largest valid max_tokens; it leaves one token of
        budget, which no real prompt fits. Larger values are invalid payloads."""
        self.assertEqual(
            self.run_handler({"max_tokens": qwen_contract.THRESHOLDS.num_ctx - 1}),
            (False, "terminal-prompt-too-large"),
        )
        self.assertEqual(self.generate_requests(), [])

    def test_invalid_payload_is_terminal(self) -> None:
        cases: tuple[dict[str, object], ...] = (
            {"files": None},
            {"files": []},
            {"files": "src/example/greet.py"},
            {"files": [1]},
            {"instruction": None},
            {"instruction": "   "},
        )
        for overrides in cases:
            with self.subTest(overrides=overrides):
                ok, out = self.run_handler(overrides)
                self.assertFalse(ok)
                self.assertTrue(str(out).startswith("terminal-invalid-payload: "), out)
        self.assertEqual(self.generate_requests(), [])


class QwenBackwardCompatibilityTests(QwenHandlerCase):
    """Route (a): no heartbeat field is written or read by this handler."""

    def test_job_with_no_heartbeat_field_processes_normally(self) -> None:
        job = self.job()
        self.assertNotIn("heartbeat", job)

        ok, _ = qwen_handler.handle_qwen_patch(job)

        self.assertTrue(ok)
        self.assertNotIn("heartbeat", job)

    def test_existing_reaper_behaviour_unchanged_for_qwen_job_shape(self) -> None:
        """A qwen job enqueued with the default timeout_sec is never reaped
        under the shipped plist's job_timeout of 0, however old it is."""
        queue_root = Path(self.tmpdir) / "queue"
        job = q.Job(
            id="qwen-reaper-job",
            type="qwen_patch",
            payload={"files": [GREET_PATH], "instruction": "x"},
        )
        self.assertEqual(job.timeout_sec, 0)
        claim = require(qt.start_processing(q.enqueue(job, root=queue_root), root=queue_root))
        proc_path, _tok = claim
        day_old = time.time() - 86_400
        os.utime(proc_path, (day_old, day_old))

        reaped = qm.reap_stale_processing_jobs(0, root=queue_root)

        self.assertEqual(reaped, [])
        self.assertTrue(proc_path.exists())


class QwenExceptionBoundaryTests(QwenHandlerCase):
    def test_prompt_assembly_exception_returns_masked_content_free_string(self) -> None:
        secret_content = "MY-CONFIDENTIAL-FILE-CONTENTS-xyz"  # nosec B105 - fixture file content, not a real credential
        boom = ValueError(f"could not assemble prompt: saw {secret_content!r}")

        with mock.patch("worker.qwen.prompting._build_prompt", side_effect=boom):
            ok, out = self.run_handler()

        self.assertEqual((ok, out), (False, "terminal-internal-error: ValueError"))
