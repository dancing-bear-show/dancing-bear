"""Tests for worker.qwen.handler: memory, UTF-8, disk and model-pin guards, and redaction."""

from __future__ import annotations

import json
import logging
import unittest.mock as mock
import urllib.error

from tests.worker_tests.qwen_fixtures import (
    GREET_PATH,
    MODEL,
    RUNNING_DIGEST,
    QwenHandlerCase,
    http_error,
)
from tests.worker_tests.qwen_handler_helpers import _FAKE_TOKEN, _PLAIN
from worker.qwen import contract as qwen_contract
from worker.qwen import guards as qwen_guards
from worker.qwen import ollama as qwen_ollama


class QwenMemoryPrecheckTests(QwenHandlerCase):
    def test_low_memory_defers_and_does_not_call_model(self) -> None:
        with mock.patch("worker.qwen.guards._available_memory_bytes", return_value=1024**2):
            ok, out = self.run_handler()

        self.assertFalse(ok)
        self.assertEqual(out, "deferred-low-memory")
        self.assertEqual(self.generate_requests(), [])
        self.assertTrue(self.deferral_file().exists())

    def test_ample_memory_proceeds_to_call_model(self) -> None:
        ok, _ = self.run_handler()

        self.assertTrue(ok)
        self.assertEqual(len(self.generate_requests()), 1)

    def test_memory_source_unavailable_proceeds_with_warning(self) -> None:
        """A precheck that fails closed would silently stop every qwen job."""
        with (
            mock.patch("worker.qwen.guards._available_memory_bytes", return_value=None),
            self.assertLogs("worker.qwen", level=logging.WARNING) as logs,
        ):
            ok, _ = self.run_handler()

        self.assertTrue(ok)
        self.assertEqual(len(self.generate_requests()), 1)
        self.assertTrue(any("memory reading unavailable" in line for line in logs.output))

    def test_parse_vm_stat_sums_free_inactive_speculative_pages(self) -> None:
        sample = (
            "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
            "Pages free:                               12345.\n"
            "Pages active:                            100000.\n"
            "Pages inactive:                           20000.\n"
            "Pages speculative:                         3000.\n"
            "Pages wired down:                         50000.\n"
        )

        self.assertEqual(qwen_guards._parse_vm_stat(sample), (12345 + 20000 + 3000) * 16384)
        self.assertIsNone(qwen_guards._parse_vm_stat("no page size line"))


class QwenUtf8ValidationTests(QwenHandlerCase):
    """_prompt_files: non-UTF-8 input is rejected before the model is called."""

    def test_non_utf8_input_returns_terminal_outcome(self) -> None:
        """A file containing an invalid UTF-8 byte sequence must return
        terminal-not-utf8 without calling the model."""
        greet = self.repo_root / GREET_PATH
        greet.write_bytes(b"def greet():\n    pass\n\xff\xfe invalid bytes\n")

        ok, out = self.run_handler()

        self.assertFalse(ok)
        self.assertEqual(out, f"terminal-not-utf8: {GREET_PATH}")
        self.assertEqual(self.generate_requests(), [], "model was called despite non-UTF-8 input")

    def test_nul_byte_input_is_binary_even_when_valid_utf8(self) -> None:
        """A NUL byte decodes as valid UTF-8 but marks a binary file (git's own
        test): the job must return terminal-binary-input without calling the
        model, so no text patch is produced for it."""
        greet = self.repo_root / GREET_PATH
        data = greet.read_bytes() + b"blob\x00tail\n"
        data.decode("utf-8")  # precondition: still valid UTF-8
        greet.write_bytes(data)

        ok, out = self.run_handler()

        self.assertFalse(ok)
        self.assertEqual(out, f"terminal-binary-input: {GREET_PATH}")
        self.assertEqual(self.generate_requests(), [], "model was called despite binary input")

    def test_valid_utf8_input_proceeds_to_model(self) -> None:
        """A file with valid UTF-8 (including multi-byte characters) must not
        be rejected by the UTF-8 guard; the handler must reach the model call."""
        greet = self.repo_root / GREET_PATH
        # Append a UTF-8 encoded comment so multi-byte characters are present
        # while keeping the SEARCH target the default edit needs intact.
        original = greet.read_bytes()
        greet.write_bytes(original + "# à bientôt\n".encode())

        ok, out = self.run_handler()

        # The appended content does not affect the SEARCH match, so the edit
        # applies and the job succeeds — and the model was definitely called.
        self.assertTrue(ok, f"expected success for valid UTF-8 input, got: {out}")
        self.assertGreater(len(self.generate_requests()), 0, "model was not called")


class QwenDiskGuardTests(QwenHandlerCase):
    def test_low_disk_defers_and_writes_no_patch_file(self) -> None:
        with mock.patch("worker.qwen.guards._free_disk_bytes", return_value=1024):
            ok, out = self.run_handler()

        self.assertFalse(ok)
        self.assertEqual(out, "deferred-low-disk")
        self.assertEqual(self.patch_files(), [])

    def test_ample_disk_proceeds(self) -> None:
        ok, _ = self.run_handler()

        self.assertTrue(ok)
        self.assertEqual(len(self.patch_files()), 1)

    def test_disk_source_unreadable_proceeds_with_warning(self) -> None:
        with (
            mock.patch("worker.qwen.guards._free_disk_bytes", return_value=None),
            self.assertLogs("worker.qwen", level=logging.WARNING) as logs,
        ):
            ok, _ = self.run_handler()

        self.assertTrue(ok)
        self.assertTrue(any("disk reading unavailable" in line for line in logs.output))

    def test_low_disk_deferral_persists_model_response(self) -> None:
        """After the model answers, a low-disk deferral must persist the
        response so a diagnostic file exists for the failed job."""
        with mock.patch("worker.qwen.guards._free_disk_bytes", return_value=1024):
            ok, out = self.run_handler()

        self.assertFalse(ok)
        self.assertEqual(out, "deferred-low-disk")
        response_files = self.response_files()
        self.assertEqual(
            len(response_files), 1, "persisted response file was not created on low-disk deferral"
        )


class QwenModelPinningTests(QwenHandlerCase):
    """contract.model_pinning: compare against the install-time record."""

    def _pin_status(self) -> object:
        return self.span_attrs()[-1]["qwen.model_pin"]

    def test_digest_mismatch_recorded_but_job_still_succeeds(self) -> None:
        self.record_digest("0" * 64)

        with self.assertLogs("worker.qwen", level=logging.WARNING) as logs:
            ok, result = self.run_handler()

        self.assertTrue(ok, "a digest mismatch must not fail the job")
        result = self.as_dict(result)
        self.assertIs(result["digest_matches_recorded"], False)
        self.assertEqual(result["model_digest"], RUNNING_DIGEST)
        self.assertEqual(self._pin_status(), "mismatch")
        self.assertTrue(any("digest drift" in line for line in logs.output))

    def test_digest_match_is_true(self) -> None:
        self.record_digest(f"sha256:{RUNNING_DIGEST.upper()}")

        ok, result = self.run_handler()

        self.assertTrue(ok)
        result = self.as_dict(result)
        self.assertIs(result["digest_matches_recorded"], True)
        self.assertEqual(self._pin_status(), "match")

    def test_no_recorded_digest_is_reported_unpinned(self) -> None:
        with self.assertLogs("worker.qwen", level=logging.WARNING) as logs:
            ok, result = self.run_handler()

        self.assertTrue(ok)
        result = self.as_dict(result)
        self.assertIsNone(result["digest_matches_recorded"])
        self.assertEqual(self._pin_status(), "unpinned")
        self.assertTrue(any("unpinned" in line for line in logs.output))

    def test_record_for_a_different_model_is_unpinned(self) -> None:
        self.record_digest(RUNNING_DIGEST, model="llama3:8b")

        _, result = self.run_handler()

        result = self.as_dict(result)
        self.assertIsNone(result["digest_matches_recorded"])
        self.assertEqual(self._pin_status(), "unpinned")

    def test_corrupt_record_is_unpinned_not_an_error(self) -> None:
        self.digest_record.parent.mkdir(parents=True, exist_ok=True)
        self.digest_record.write_text("{not json", encoding="utf-8")

        ok, result = self.run_handler()

        self.assertTrue(ok)
        result = self.as_dict(result)
        self.assertIsNone(result["digest_matches_recorded"])

    def test_running_digest_unreadable_is_unverified(self) -> None:
        self.record_digest(RUNNING_DIGEST)
        for error in (http_error(500), urllib.error.URLError(ConnectionRefusedError())):
            with self.subTest(error=repr(error)):
                self.tags_error = error
                ok, result = self.run_handler()
                self.assertTrue(ok)
                result = self.as_dict(result)
                self.assertIsNone(result["model_digest"])
                self.assertIsNone(result["digest_matches_recorded"])
                self.assertEqual(self._pin_status(), "unverified")

    def test_model_digest_reads_the_api_tags_models_list(self) -> None:
        self.tags_response = {
            "models": [
                {"name": "llama3:8b", "digest": "1" * 64},
                {"name": MODEL, "digest": RUNNING_DIGEST},
            ]
        }

        self.assertEqual(qwen_ollama._model_digest("http://localhost:11434", MODEL), RUNNING_DIGEST)
        self.assertIsNone(qwen_ollama._model_digest("http://localhost:11434", "missing:1b"))
        self.assertEqual(self.requests[-1][0], "http://localhost:11434/api/tags")


class QwenRedactionTests(QwenHandlerCase):
    """contract.redaction: no secret reaches the outcome or the span."""

    def _assert_masked(self, out: object) -> None:
        self.assertNotIn(_FAKE_TOKEN, json.dumps(out))
        self.assertNotIn(_FAKE_TOKEN, json.dumps(self.span_attrs(), default=str))
        self.assertIn("REDACTED", str(out))

    def test_secret_in_transport_error_is_masked_in_outcome_and_span(self) -> None:
        errors = (
            urllib.error.URLError(ConnectionRefusedError(f"refused token={_FAKE_TOKEN}")),
            TimeoutError(f"timed out Authorization: Bearer {_FAKE_TOKEN}"),
        )
        for error in errors:
            with self.subTest(error=type(error).__name__):
                self.export.reset_mock()
                self.generate_error = error
                ok, out = self.run_handler()
                self.assertFalse(ok)
                self.assertTrue(str(out).startswith(f"{_PLAIN}: "), out)
                self.assertEqual(len(self.span_attrs()), 1)
                self._assert_masked(out)

    def test_secret_in_guard_error_is_masked(self) -> None:
        with mock.patch(
            "worker.qwen.ollama._ollama_request",
            side_effect=qwen_contract.QwenGuardError(f"http-error-502 token={_FAKE_TOKEN}"),
        ):
            ok, out = self.run_handler()

        self.assertFalse(ok)
        self._assert_masked(out)

    def test_secret_in_payload_path_is_masked(self) -> None:
        ok, out = self.run_handler({"files": [f"src/x?api_key={_FAKE_TOKEN}"]})

        self.assertFalse(ok)
        self.assertTrue(str(out).startswith("terminal-path-not-allowed: "))
        self._assert_masked(out)
