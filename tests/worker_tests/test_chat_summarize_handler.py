"""chat_summarize handler: reference payload in, content-free result out.

Hermetic: QwenHandlerCase routes urllib to per-test fixtures (no network) and
points the lock, deferral and memory seams at the temp dir. The chat comes from
a synthetic database; summaries land under a patched DANCING_BEAR_DATA_HOME.
"""

from __future__ import annotations

import dataclasses
import http.client
import json
import os
import sqlite3
import unittest
import unittest.mock as mock
from pathlib import Path

from core.fileutil import file_sha256
from tests.whatsapp_tests.fixtures import (
    SAMPLE_ALICE_ID,
    SAMPLE_ALICE_NAME,
    SAMPLE_NON_LATIN_NAME,
    SAMPLE_QUIET_ID,
    build_sample_db,
)
from tests.worker_tests.helpers import QueueRootIsolationMixin
from tests.worker_tests.qwen_fixtures import (
    GIB,
    MODEL,
    QwenHandlerCase,
    http_error,
    model_says,
)
from whatsapp.summarize import ChatSummarizePayload, enqueue_summary_job
from worker import queue_ops
from worker.handlers import REGISTRY
from worker.qwen import chat_summarize
from worker.qwen import contract as qwen_contract
from worker.qwen import deferral as qwen_deferral
from worker.qwen import guards as qwen_guards
from worker.qwen import modellock as qwen_modellock

JOB_ID = "chat-summary-job"
MESSAGE_TEXTS = ("hello from alice", "reply from me", "see you, bye")
RESULT_KEYS = {
    "summary_path",
    "messages",
    "prompt_truncated",
    "output_truncated",
    "model",
    "prompt_tokens",
    "completion_tokens",
    "duration_ms",
}
SUMMARY_TEXT = "They greeted each other and said goodbye."


class SummarizeHandlerCase(QwenHandlerCase):
    def setUp(self) -> None:
        super().setUp()
        self.db = os.path.join(self.tmpdir, "ChatStorage.sqlite")
        build_sample_db(self.db)
        self.data_home = os.path.join(self.tmpdir, "data-home")
        os.environ["DANCING_BEAR_DATA_HOME"] = (
            self.data_home
        )  # restored by QwenHandlerCase's env patch
        self.generate_response = model_says(SUMMARY_TEXT)

    def payload(self, **overrides: object) -> dict[str, object]:
        values: dict[str, object] = {
            "db_path": self.db,
            "chat_id": SAMPLE_ALICE_ID,
            "since": "2024-01-01T00:00:00Z",
            "until": "",
            "model": MODEL,
            "max_messages": 2000,
            "ollama_endpoint": "http://localhost:11434",
        }
        values.update(overrides)
        return values

    def summarize_job(self, payload: object = None, **overrides: object) -> dict[str, object]:
        record: dict[str, object] = {
            "id": JOB_ID,
            "type": chat_summarize.CHAT_SUMMARIZE_JOB_TYPE,
            "attempts": 0,
            "max_attempts": 3,
            "payload": self.payload() if payload is None else payload,
        }
        record.update(overrides)
        return record

    def run_summarize(self, payload: object = None, **overrides: object) -> tuple[bool, object]:
        ok, out = chat_summarize.handle_chat_summarize(self.summarize_job(payload, **overrides))
        self.assertIsInstance(ok, bool)
        return ok, out

    def result(self, out: object) -> dict[str, object]:
        self.assertIsInstance(out, str)
        return self.as_dict(json.loads(str(out)))

    def deferral_count(self, job_id: str = JOB_ID) -> int:
        return int(str(qwen_deferral._load_deferral_state(job_id).get("count", 0)))

    def summary_files(self) -> list[Path]:
        root = Path(self.data_home) / "whatsapp" / "summaries"
        return sorted(root.glob("*")) if root.exists() else []

    def spy_lock(self):
        """Wrap the real lock acquire/release so call counts can be compared."""
        acquire = mock.patch(
            "worker.qwen.modellock._acquire_model_lock",
            autospec=True,
            wraps=qwen_modellock._acquire_model_lock,
        )
        release = mock.patch(
            "worker.qwen.modellock._release_model_lock",
            autospec=True,
            wraps=qwen_modellock._release_model_lock,
        )
        return self._start(acquire), self._start(release)


class TestWiring(unittest.TestCase):
    def test_job_type_constant(self):
        self.assertEqual(chat_summarize.CHAT_SUMMARIZE_JOB_TYPE, "chat_summarize")

    def test_registry_maps_type_to_handler(self):
        self.assertIs(
            REGISTRY[chat_summarize.CHAT_SUMMARIZE_JOB_TYPE], chat_summarize.handle_chat_summarize
        )

    def test_existing_handlers_still_registered(self):
        self.assertIn("qwen_patch", REGISTRY)
        self.assertIn("workflow_stage", REGISTRY)


class TestJobTypeMatchesCli(QueueRootIsolationMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.setup_queue_root()

    def test_cli_enqueues_the_registered_type(self):
        payload = ChatSummarizePayload(
            db_path="/synthetic/ChatStorage.sqlite",
            chat_id=1,
            since="2024-01-01T00:00:00Z",
            until="",
            model=MODEL,
            max_messages=10,
            ollama_endpoint="http://localhost:11434",
        )
        job_id = enqueue_summary_job(payload)
        data = queue_ops.list_pending()[0][1]
        self.assertEqual(data["id"], job_id)
        self.assertEqual(data["type"], chat_summarize.CHAT_SUMMARIZE_JOB_TYPE)
        self.assertIn(data["type"], REGISTRY)


class TestSuccess(SummarizeHandlerCase):
    def test_result_is_json_text_with_contract_keys(self):
        ok, out = self.run_summarize()
        self.assertTrue(ok)
        self.assertIsInstance(out, str)
        result = self.result(out)
        self.assertEqual(set(result), RESULT_KEYS)
        self.assertEqual(result["messages"], 3)
        self.assertIs(result["prompt_truncated"], False)
        self.assertIs(result["output_truncated"], False)
        self.assertEqual(result["model"], MODEL)
        self.assertEqual(result["prompt_tokens"], 84)
        self.assertEqual(result["completion_tokens"], 57)
        self.assertIsInstance(result["duration_ms"], int)
        self.assertGreaterEqual(int(str(result["duration_ms"])), 0)
        self.assertEqual(json.dumps(result), json.dumps(json.loads(str(out))))

    def test_summary_written_to_reported_path_with_owner_only_mode(self):
        _, out = self.run_summarize()
        path = Path(str(self.result(out)["summary_path"]))
        self.assertEqual(path, Path(self.data_home) / "whatsapp" / "summaries" / f"{JOB_ID}.md")
        self.assertEqual(path.read_text(encoding="utf-8").strip(), SUMMARY_TEXT)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_result_and_done_record_hold_no_chat_text(self):
        _, out = self.run_summarize()
        for secret in (*MESSAGE_TEXTS, SAMPLE_ALICE_NAME, SAMPLE_NON_LATIN_NAME, SUMMARY_TEXT):
            self.assertNotIn(secret, str(out))

    def test_prompt_sent_to_ollama_carries_messages_and_options(self):
        self.run_summarize()
        requests = self.generate_requests()
        self.assertEqual(len(requests), 1)
        url, body, timeout = requests[0]
        self.assertTrue(url.endswith("/api/generate"))
        self.assertIsNotNone(body)
        body = body or {}
        self.assertEqual(body["model"], MODEL)
        self.assertIs(body["stream"], False)
        for text in MESSAGE_TEXTS:
            self.assertIn(text, body["prompt"])
        self.assertIn("data", body["system"].lower())
        self.assertEqual(body["options"]["num_ctx"], qwen_contract.THRESHOLDS.num_ctx)
        self.assertIsNotNone(timeout)
        self.assertGreater(float(timeout or 0), 0)

    def test_output_truncated_flag_set_when_model_hits_length(self):
        self.generate_response = {**model_says(SUMMARY_TEXT), "done_reason": "length"}
        ok, out = self.run_summarize()
        self.assertTrue(ok)
        self.assertIs(self.result(out)["output_truncated"], True)

    def test_prompt_truncated_flag_when_max_messages_exceeded(self):
        ok, out = self.run_summarize(self.payload(max_messages=2))
        self.assertTrue(ok)
        result = self.result(out)
        self.assertEqual(result["messages"], 2)
        self.assertIs(result["prompt_truncated"], True)

    def test_zero_message_chat_makes_no_model_call_and_writes_nothing(self):
        acquired, released = self.spy_lock()
        ok, out = self.run_summarize(self.payload(chat_id=SAMPLE_QUIET_ID))
        self.assertTrue(ok)
        result = self.result(out)
        self.assertEqual(result["summary_path"], "")
        self.assertEqual(result["messages"], 0)
        self.assertEqual(self.generate_requests(), [])
        self.assertEqual(self.summary_files(), [])
        self.assertEqual(acquired.call_count, 0)
        self.assertEqual(released.call_count, 0)


class TestLockAndDeferral(SummarizeHandlerCase):
    def test_lock_acquired_and_released_once_on_success(self):
        acquired, released = self.spy_lock()
        ok, _ = self.run_summarize()
        self.assertTrue(ok)
        self.assertEqual((acquired.call_count, released.call_count), (1, 1))
        self.assertFalse(self.lock_path.exists())

    def test_lock_released_when_ollama_is_transient(self):
        acquired, released = self.spy_lock()
        self.generate_error = http_error(503)
        ok, out = self.run_summarize()
        self.assertFalse(ok)
        self.assertEqual((acquired.call_count, released.call_count), (1, 1))
        self.assertFalse(self.lock_path.exists())
        self.assertTrue(str(out).startswith(qwen_contract.TRANSIENT_OUTCOME_PREFIX))

    def test_lock_released_when_ollama_rejects_request(self):
        acquired, released = self.spy_lock()
        self.generate_error = http_error(400)
        ok, out = self.run_summarize()
        self.assertFalse(ok)
        self.assertEqual((acquired.call_count, released.call_count), (1, 1))
        self.assertTrue(str(out).startswith("terminal-ollama-request-rejected"))

    def test_lock_released_when_memory_is_low(self):
        acquired, released = self.spy_lock()
        with mock.patch(
            "worker.qwen.guards._check_memory_guard", return_value="deferred-low-memory"
        ):
            ok, out = self.run_summarize()
        self.assertEqual((ok, out), (False, "deferred-low-memory"))
        self.assertEqual((acquired.call_count, released.call_count), (1, 1))
        self.assertEqual(self.generate_requests(), [])

    def test_lock_released_when_unexpected_error_after_acquire(self):
        acquired, released = self.spy_lock()
        with mock.patch(
            "worker.qwen.ollama._call_ollama_generate", side_effect=RuntimeError("boom")
        ):
            ok, out = self.run_summarize()
        self.assertEqual((ok, out), (False, "terminal-internal-error: RuntimeError"))
        self.assertEqual((acquired.call_count, released.call_count), (1, 1))

    def test_busy_defers_without_calling_model_and_records_one_deferral(self):
        with mock.patch("worker.qwen.modellock._acquire_model_lock", return_value=None) as acquire:
            ok, out = self.run_summarize()
        self.assertEqual((ok, out), (False, "deferred-qwen-busy"))
        self.assertEqual(acquire.call_count, 1)
        self.assertEqual(self.generate_requests(), [])
        self.assertEqual(self.deferral_count(), 1)

    def test_low_memory_defers_and_records_one_deferral(self):
        with mock.patch(
            "worker.qwen.guards._check_memory_guard", return_value="deferred-low-memory"
        ):
            self.run_summarize()
        self.assertEqual(self.deferral_count(), 1)

    def test_nth_consecutive_busy_deferral_becomes_terminal_limit(self):
        limited = dataclasses.replace(qwen_contract.THRESHOLDS, deferral_ceiling_count=3)
        with mock.patch("worker.qwen.contract.THRESHOLDS", limited):
            with mock.patch("worker.qwen.modellock._acquire_model_lock", return_value=None):
                outcomes = [self.run_summarize() for _ in range(3)]
        self.assertEqual(outcomes[0], (False, "deferred-qwen-busy"))
        self.assertEqual(outcomes[1], (False, "deferred-qwen-busy"))
        self.assertFalse(outcomes[2][0])
        self.assertTrue(str(outcomes[2][1]).startswith("terminal-deferral-limit"))
        self.assertEqual(self.deferral_count(), 0, "terminal exit clears the deferral state")

    def test_mixed_busy_and_low_memory_deferrals_count_toward_the_same_limit(self):
        limited = dataclasses.replace(qwen_contract.THRESHOLDS, deferral_ceiling_count=3)
        with mock.patch("worker.qwen.contract.THRESHOLDS", limited):
            with mock.patch("worker.qwen.modellock._acquire_model_lock", return_value=None):
                first = self.run_summarize()
            with mock.patch(
                "worker.qwen.guards._check_memory_guard", return_value="deferred-low-memory"
            ):
                second = self.run_summarize()
                third = self.run_summarize()
        self.assertEqual(first, (False, "deferred-qwen-busy"))
        self.assertEqual(second, (False, "deferred-low-memory"))
        self.assertTrue(str(third[1]).startswith("terminal-deferral-limit"))

    def test_deferrals_below_the_ceiling_keep_their_state(self):
        limited = dataclasses.replace(qwen_contract.THRESHOLDS, deferral_ceiling_count=5)
        with mock.patch("worker.qwen.contract.THRESHOLDS", limited):
            with mock.patch("worker.qwen.modellock._acquire_model_lock", return_value=None):
                for _ in range(2):
                    ok, out = self.run_summarize()
                    self.assertEqual((ok, out), (False, "deferred-qwen-busy"))
        self.assertEqual(self.deferral_count(), 2)

    def test_deferral_state_cleared_on_success(self):
        qwen_deferral._record_deferral(JOB_ID, "qwen-busy")
        self.assertEqual(self.deferral_count(), 1)
        ok, _ = self.run_summarize()
        self.assertTrue(ok)
        self.assertEqual(self.deferral_count(), 0)

    def test_deferral_state_cleared_on_every_terminal_exit(self):
        cases = {
            "invalid-payload": lambda: self.run_summarize({"db_path": self.db}),
            "chat-unreadable": lambda: self.run_summarize(
                self.payload(db_path=os.path.join(self.tmpdir, "absent.sqlite"))
            ),
            "empty-response": lambda: self._run_with_response(model_says("   ")),
            "model-not-found": lambda: self._run_with_error(http_error(404)),
            "internal-error": lambda: self._run_with_internal_error(),
        }
        for name, run in cases.items():
            with self.subTest(case=name):
                qwen_deferral._record_deferral(JOB_ID, "qwen-busy")
                ok, out = run()
                self.assertFalse(ok)
                self.assertTrue(str(out).startswith("terminal-"), out)
                self.assertEqual(self.deferral_count(), 0)

    def test_deferral_state_kept_on_transient_failure(self):
        """A transient failure is retried; clearing here would reset the bound."""
        qwen_deferral._record_deferral(JOB_ID, "qwen-busy")
        self.generate_error = http_error(503)
        ok, out = self.run_summarize()
        self.assertFalse(ok)
        self.assertTrue(str(out).startswith(qwen_contract.TRANSIENT_OUTCOME_PREFIX))
        self.assertEqual(self.deferral_count(), 1)

    def _run_with_response(self, response: dict[str, object]) -> tuple[bool, object]:
        self.generate_response = response
        return self.run_summarize()

    def _run_with_error(self, error: BaseException) -> tuple[bool, object]:
        self.generate_error = error
        return self.run_summarize()

    def _run_with_internal_error(self) -> tuple[bool, object]:
        with mock.patch("whatsapp.summarize.build_prompt", side_effect=RuntimeError("boom")):
            return self.run_summarize()


class TestFailureOutcomes(SummarizeHandlerCase):
    def assertNoCall(self) -> None:
        self.assertEqual(self.generate_requests(), [])
        self.assertEqual(self.summary_files(), [])

    def test_transient_ollama_error_has_plain_prefixed_message(self):
        self.generate_raw = b"<html>proxy error</html>"
        ok, out = self.run_summarize()
        self.assertFalse(ok)
        self.assertEqual(out, f"{qwen_contract.TRANSIENT_OUTCOME_PREFIX}: malformed response body")
        self.assertEqual(self.summary_files(), [])

    def test_connection_failure_is_transient(self):
        self.generate_error = ConnectionError("refused")
        ok, out = self.run_summarize()
        self.assertFalse(ok)
        self.assertTrue(str(out).startswith(f"{qwen_contract.TRANSIENT_OUTCOME_PREFIX}: "))

    def test_incomplete_http_reply_is_transient_and_content_free(self):
        self.generate_error = http.client.IncompleteRead(b"secret chat text", 10)
        ok, out = self.run_summarize()
        self.assertFalse(ok)
        self.assertEqual(
            out,
            f"{qwen_contract.TRANSIENT_OUTCOME_PREFIX}: incomplete http response (IncompleteRead)",
        )
        self.assertEqual(self.summary_files(), [])

    def test_non_http_programming_error_is_still_terminal_internal(self):
        self.generate_error = RuntimeError("boom")
        ok, out = self.run_summarize()
        self.assertEqual((ok, out), (False, "terminal-internal-error: RuntimeError"))

    def test_model_not_found_is_terminal(self):
        self.generate_error = http_error(404)
        self.assertEqual(self.run_summarize(), (False, "terminal-model-not-found"))
        self.assertEqual(self.summary_files(), [])

    def test_memory_requirement_follows_the_selected_models_size(self):
        """Fails if every model is held to the default 14B estimate (10 GiB + 4 GiB margin)."""
        small = {"name": MODEL, "digest": "d", "size": 1 * GIB}
        self.tags_response = {"models": [small]}
        qwen_guards._available_memory_bytes.return_value = 7 * GIB  # 1 + 1 KV + 4 margin = 6
        ok, _ = self.run_summarize()
        self.assertTrue(ok)

    def test_large_model_is_deferred_even_when_default_estimate_would_pass(self):
        big = {"name": MODEL, "digest": "d", "size": 20 * GIB}
        self.tags_response = {"models": [big]}
        qwen_guards._available_memory_bytes.return_value = 16 * GIB  # needs 20 + 1 + 4
        self.assertEqual(self.run_summarize(), (False, "deferred-low-memory"))
        self.assertNoCall()

    def test_unknown_model_size_keeps_the_default_requirement(self):
        self.tags_response = {"models": [{"name": MODEL, "digest": "d"}]}
        qwen_guards._available_memory_bytes.return_value = 12 * GIB  # default needs 14
        self.assertEqual(self.run_summarize(), (False, "deferred-low-memory"))

    def test_empty_model_response_is_terminal_and_writes_nothing(self):
        self.generate_response = model_says("   \n")
        self.assertEqual(self.run_summarize(), (False, "terminal-empty-response"))
        self.assertEqual(self.summary_files(), [])

    def test_missing_payload_keys_are_invalid_payload(self):
        for key in (
            "db_path",
            "chat_id",
            "since",
            "until",
            "model",
            "max_messages",
            "ollama_endpoint",
        ):
            with self.subTest(missing=key):
                payload = self.payload()
                del payload[key]
                self.assertEqual(self.run_summarize(payload), (False, "terminal-invalid-payload"))
        self.assertNoCall()

    def test_blank_db_path_is_invalid_payload_and_never_opens_a_database(self):
        """Fails if '' falls through to resolve_db_path and opens the default ChatStorage."""
        with mock.patch("whatsapp.summarize.resolve_db_path") as resolve:
            self.assertEqual(
                self.run_summarize(self.payload(db_path="")), (False, "terminal-invalid-payload")
            )
        resolve.assert_not_called()
        self.assertNoCall()

    def test_endpoint_mismatch_is_terminal_before_chat_is_read_or_sent(self):
        """Fails if a worker with a different QWEN_OLLAMA_HOST still posts the transcript."""
        os.environ["QWEN_OLLAMA_HOST"] = "http://other-host:11434"
        with mock.patch("whatsapp.summarize.build_prompt") as build:
            result = self.run_summarize()
        self.assertEqual(result, (False, "terminal-ollama-endpoint-mismatch"))
        build.assert_not_called()
        self.assertNoCall()
        self.assertEqual(self.summary_files(), [])

    def test_matching_endpoint_ignores_credentials_and_case_in_worker_host(self):
        os.environ["QWEN_OLLAMA_HOST"] = "http://user:pw@LOCALHOST:11434/"
        ok, _ = self.run_summarize()
        self.assertTrue(ok)

    def test_non_dict_payload_is_invalid_payload(self):
        for bad in ("a string", ["list"], 7, None):
            with self.subTest(payload=bad):
                record = self.summarize_job()
                record["payload"] = bad
                self.assertEqual(
                    chat_summarize.handle_chat_summarize(record),
                    (False, "terminal-invalid-payload"),
                )
        self.assertNoCall()

    def test_ill_typed_payload_is_invalid_payload(self):
        self.assertEqual(
            self.run_summarize(self.payload(chat_id="1")), (False, "terminal-invalid-payload")
        )
        self.assertNoCall()

    def test_relative_and_date_only_windows_are_invalid_payload(self):
        for key, value in (
            ("since", "7d"),
            ("since", "2024-01-31"),
            ("until", "1d"),
            ("until", "2024-02-01"),
        ):
            with self.subTest(key=key, value=value):
                self.assertEqual(
                    self.run_summarize(self.payload(**{key: value})),
                    (False, "terminal-invalid-payload"),
                )
        self.assertNoCall()

    def test_resolved_instants_are_accepted(self):
        ok, _ = self.run_summarize(
            self.payload(since="2024-01-01T00:00:00Z", until="2024-02-01T00:00:00Z")
        )
        self.assertTrue(ok)

    def test_unsafe_job_ids_are_refused_before_any_work(self):
        for bad in ("../escape", "a/b", "", ".hidden", "x" * 200):
            with self.subTest(job_id=bad):
                self.assertEqual(
                    self.run_summarize(id=bad), (False, qwen_contract.INVALID_JOB_ID_OUTCOME)
                )
        self.assertNoCall()
        self.assertFalse(os.path.exists(os.path.join(self.tmpdir, "escape.md")))

    def test_missing_job_id_is_refused(self):
        record = self.summarize_job()
        del record["id"]
        self.assertEqual(
            chat_summarize.handle_chat_summarize(record),
            (False, qwen_contract.INVALID_JOB_ID_OUTCOME),
        )

    def test_missing_database_is_content_free_terminal(self):
        absent = os.path.join(self.tmpdir, "no-such-dir", "ChatStorage.sqlite")
        ok, out = self.run_summarize(self.payload(db_path=absent))
        self.assertFalse(ok)
        self.assertEqual(out, "terminal-chat-unreadable: NotFoundError")
        self.assertNotIn(absent, str(out))
        self.assertNoCall()

    def test_corrupt_database_is_content_free_terminal(self):
        corrupt = os.path.join(self.tmpdir, "corrupt.sqlite")
        Path(corrupt).write_bytes(b"this is not a sqlite file" * 40)
        ok, out = self.run_summarize(self.payload(db_path=corrupt))
        self.assertFalse(ok)
        self.assertTrue(str(out).startswith("terminal-chat-unreadable: "))
        self.assertNotIn("not a sqlite", str(out))
        self.assertNoCall()

    def test_locked_database_is_retryable_not_terminal(self):
        """Fails if a momentary 'database is locked' is reported as terminal-chat-unreadable."""
        for message in ("database is locked", "database table is locked", "database is busy"):
            with self.subTest(message=message):
                with mock.patch(
                    "whatsapp.summarize.build_prompt", side_effect=sqlite3.OperationalError(message)
                ):
                    ok, out = self.run_summarize(self.payload())
                self.assertFalse(ok)
                self.assertEqual(out, f"{chat_summarize.DB_BUSY_OUTCOME}: OperationalError")
                self.assertFalse(str(out).startswith(("terminal-", "deferred-")))
        self.assertNoCall()

    def test_other_operational_errors_stay_terminal(self):
        with mock.patch(
            "whatsapp.summarize.build_prompt",
            side_effect=sqlite3.OperationalError("no such table: ZWAMESSAGE"),
        ):
            ok, out = self.run_summarize(self.payload())
        self.assertEqual((ok, out), (False, "terminal-chat-unreadable: OperationalError"))

    def test_unknown_chat_id_is_unreadable_not_a_crash(self):
        ok, out = self.run_summarize(self.payload(chat_id=999))
        self.assertFalse(ok)
        self.assertTrue(str(out).startswith("terminal-chat-unreadable: "))

    def test_failure_strings_pass_through_mask_text(self):
        with mock.patch.object(chat_summarize, "mask_text", return_value="MASKED") as masker:
            ok, out = self.run_summarize({"db_path": self.db})
        self.assertEqual((ok, out), (False, "MASKED"))
        self.assertEqual(masker.call_count, 1)
        self.assertEqual(masker.call_args.args[0], "terminal-invalid-payload")

    def test_success_result_is_not_masked_or_altered(self):
        with mock.patch.object(
            chat_summarize, "mask_text", side_effect=lambda s: "MASKED"
        ) as masker:
            ok, out = self.run_summarize()
        self.assertTrue(ok)
        self.assertNotEqual(out, "MASKED")
        json.loads(str(out))
        # only the model tag inside the result is masked, never the whole success string
        self.assertLessEqual(masker.call_count, 1)

    def test_unexpected_exception_never_escapes_and_is_content_free(self):
        with mock.patch(
            "whatsapp.summarize.build_prompt",
            side_effect=RuntimeError("hello from alice leaked in a traceback"),
        ):
            ok, out = self.run_summarize()
        self.assertEqual((ok, out), (False, "terminal-internal-error: RuntimeError"))
        self.assertNotIn("alice", str(out))

    def test_summary_write_failure_never_escapes(self):
        with mock.patch("whatsapp.summarize.write_summary", side_effect=OSError("disk full")):
            ok, out = self.run_summarize()
        self.assertEqual((ok, out), (False, "terminal-internal-error: OSError"))

    def test_handler_returns_tuple_on_every_path(self):
        paths = (
            lambda: self.run_summarize(),
            lambda: self.run_summarize({"db_path": self.db}),
            lambda: self.run_summarize(id="../x"),
            lambda: self.run_summarize(self.payload(chat_id=SAMPLE_QUIET_ID)),
        )
        for run in paths:
            result = run()
            self.assertIsInstance(result, tuple)
            self.assertEqual(len(result), 2)

    def test_source_database_not_modified(self):
        before = file_sha256(self.db)
        self.run_summarize()
        self.assertEqual(file_sha256(self.db), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
