"""Tests for worker.qwen.handler: explain mode, seams, prompt budget, option validation."""

from __future__ import annotations

import contextlib
import os
import subprocess  # nosec B404 - builds throwaway git repos inside the test temp dir
import unittest
import unittest.mock as mock
from pathlib import Path

from tests.worker_tests.qwen_fixtures import (
    GREET_PATH,
    MODEL,
    QwenHandlerCase,
    require,
)
from worker.qwen import contract as qwen_contract
from worker.qwen import guards as qwen_guards
from worker.qwen import modellock as qwen_modellock
from worker.qwen import prompting as qwen_prompting


class QwenExplainModeTests(QwenHandlerCase):
    def test_explain_mode_does_not_call_model_or_take_the_lock(self) -> None:
        with mock.patch("worker.qwen.modellock._acquire_model_lock") as acquire:
            ok, _ = self.run_handler({"explain": True})

        self.assertTrue(ok)
        self.assertEqual(self.generate_requests(), [])
        acquire.assert_not_called()
        self.assertEqual(self.patch_files(), [])

    def test_explain_mode_reports_resolved_files_and_prompt_size(self) -> None:
        instruction = "return the greeting"

        ok, report = self.run_handler({"explain": True, "instruction": instruction})

        self.assertTrue(ok)
        report = self.as_dict(report)
        greet = str((self.repo_root / GREET_PATH).resolve())
        size = (self.repo_root / GREET_PATH).stat().st_size
        self.assertEqual(report["resolved_files"], [greet])
        self.assertEqual(report["per_file_bytes"], {greet: size})
        self.assertEqual(report["total_prompt_chars"], len(instruction) + size)
        self.assertEqual(report["estimated_prompt_tokens"], (len(instruction) + size) // 4)
        self.assertEqual(report["model"], MODEL)

    def test_explain_mode_reports_each_guards_real_verdict(self) -> None:
        all_pass = {
            "confinement": "pass",
            "memory": "pass",
            "disk": "pass",
            "admission": "pass",
            "prompt_budget": "pass",
        }
        cases = (
            (None, all_pass),
            (("_available_memory_bytes", 1024), {**all_pass, "memory": "deferred-low-memory"}),
            (("_free_disk_bytes", 1024 * 1024), {**all_pass, "disk": "deferred-low-disk"}),
            (
                ("_lane_depth", qwen_contract.THRESHOLDS.max_lane_depth),
                {**all_pass, "admission": "terminal-lane-over-capacity"},
            ),
        )
        for override, expected in cases:
            with self.subTest(override=override):
                patcher = (
                    mock.patch(f"worker.qwen.guards.{override[0]}", return_value=override[1])
                    if override
                    else contextlib.nullcontext()
                )
                with patcher:
                    ok, report = self.run_handler({"explain": True})
                self.assertTrue(ok)
                report = self.as_dict(report)
                self.assertEqual(report["guard_results"], expected)
        self.assertFalse(self.deferral_file().exists(), "explain mode must not record deferrals")

    def test_explain_mode_reports_the_real_prompt_budget_verdict(self) -> None:
        """The budget check runs on the assembled prompt, as a real run would."""
        big = self.repo_root / "src" / "example" / "big.py"
        big.write_text("x" * (qwen_contract.THRESHOLDS.max_file_bytes - 1000), encoding="utf-8")
        cases: tuple[tuple[dict[str, object], str], ...] = (
            ({}, "pass"),
            ({"max_tokens": qwen_contract.THRESHOLDS.num_ctx - 1}, "terminal-prompt-too-large"),
            ({"files": ["src/example/big.py"]}, "terminal-prompt-too-large"),
        )
        for extra, expected in cases:
            with self.subTest(extra=extra):
                ok, report = self.run_handler({"explain": True, **extra})
                self.assertTrue(ok)
                report = self.as_dict(report)
                guard_results = self.as_dict(report["guard_results"])
                self.assertEqual(guard_results["prompt_budget"], expected)
                self.assertIsInstance(report["assembled_prompt_tokens"], int)
        self.assertEqual(self.generate_requests(), [])

    def test_explain_mode_still_rejects_disallowed_path(self) -> None:
        """The assertion that stops explain mode from becoming a guard bypass."""
        ok, out = self.run_handler({"files": ["../../etc/passwd"], "explain": True})

        self.assertEqual((ok, out), (False, "terminal-path-not-allowed: ../../etc/passwd"))
        self.assertEqual(self.generate_requests(), [])


class QwenSeamTests(unittest.TestCase):
    """Direct tests of the side-effect seams every handler test mocks."""

    def test_pid_is_worker_matches_worker_command_lines(self) -> None:
        def ps(stdout: str, rc: int = 0) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(["ps"], rc, stdout=stdout, stderr="")

        cases = (
            (ps("/usr/bin/python3 -m worker daemon\n"), True),
            (ps("/bin/zsh\n"), False),
            (ps("", rc=1), None),
        )
        for completed, expected in cases:
            with (
                self.subTest(stdout=completed.stdout),
                mock.patch("subprocess.run", return_value=completed) as run,
            ):
                self.assertIs(qwen_modellock._pid_is_worker(123), expected)
                self.assertEqual(run.call_args.args[0], ["ps", "-p", "123", "-o", "command="])

    def test_pid_is_worker_is_unknown_when_ps_cannot_run(self) -> None:
        """An unreadable process table is "unknown", never "confirmed not a worker"."""
        for error in (FileNotFoundError("ps"), subprocess.TimeoutExpired(["ps"], 5)):
            with (
                self.subTest(error=type(error).__name__),
                mock.patch("subprocess.run", side_effect=error),
            ):
                self.assertIsNone(qwen_modellock._pid_is_worker(123))

    def test_free_disk_bytes_is_none_on_error_and_int_for_a_real_file(self) -> None:
        missing = Path(os.sep) / "definitely" / "not" / "here"
        with mock.patch("shutil.disk_usage", side_effect=OSError("gone")):
            self.assertIsNone(qwen_guards._free_disk_bytes(missing))
        self.assertIsInstance(qwen_guards._free_disk_bytes(Path(__file__)), int)


class QwenSystemPromptBudgetTests(QwenHandlerCase):
    """options.system is sent to Ollama as its own field but shares the
    context window, so the budget guard must count it."""

    def _oversized_system(self) -> str:
        budget = qwen_contract.THRESHOLDS.num_ctx - qwen_prompting.DEFAULT_MAX_TOKENS
        return "s" * (4 * budget + 4)

    def test_small_prompt_with_oversized_system_is_prompt_too_large(self) -> None:
        ok, out = self.run_handler({"system": self._oversized_system()})

        self.assertEqual((ok, out), (False, "terminal-prompt-too-large"))
        self.assertEqual(self.generate_requests(), [])

    def test_explain_reports_the_system_text_in_the_budget(self) -> None:
        system = self._oversized_system()

        ok, report = self.run_handler({"explain": True, "system": system})

        self.assertTrue(ok)
        report = self.as_dict(report)
        self.assertEqual(
            self.as_dict(report["guard_results"])["prompt_budget"], "terminal-prompt-too-large"
        )
        size = (self.repo_root / GREET_PATH).stat().st_size
        self.assertEqual(
            report["total_prompt_chars"], len("return the greeting") + size + len(system)
        )
        tokens = report["assembled_prompt_tokens"]
        self.assertIsInstance(tokens, int)
        self.assertGreater(int(str(tokens)), len(system) // 4)

    def test_small_system_still_fits(self) -> None:
        ok, _ = self.run_handler({"system": "be terse"})

        self.assertTrue(ok)


class QwenOptionValidationTests(QwenHandlerCase):
    """Every optional payload key is type- and range-checked up front: an
    invalid one is terminal-invalid-payload before any file is touched and
    before the prompt-budget guard."""

    def _assert_invalid(self, key: str, raw: object, message: str) -> None:
        with (
            self.subTest(key=key, raw=raw),
            mock.patch(
                "worker.qwen.confinement._resolve_real_path",
                side_effect=AssertionError("touched a file"),
            ),
        ):
            self.assertEqual(
                self.run_handler({key: raw}), (False, f"terminal-invalid-payload: {message}")
            )

    def test_invalid_max_tokens_is_rejected(self) -> None:
        upper = qwen_contract.THRESHOLDS.num_ctx - 1
        for raw in (-1, 0, True, False, 4096.0, "4096", upper + 1, 10**9):
            self._assert_invalid("max_tokens", raw, f"max_tokens must be an int in [1, {upper}]")
        self.assertEqual(self.generate_requests(), [])

    def test_invalid_temperature_is_rejected(self) -> None:
        for raw in (float("nan"), float("inf"), float("-inf"), -0.1, 2.5, True, "0.2"):
            self._assert_invalid(
                "temperature", raw, "temperature must be a finite number in [0, 2.0]"
            )
        self.assertEqual(self.generate_requests(), [])

    def test_invalid_timeout_is_rejected(self) -> None:
        for raw in (0, -5, "30", True, float("nan"), float("inf")):
            self._assert_invalid("timeout", raw, "timeout must be a finite number > 0")
        self.assertEqual(self.generate_requests(), [])

    def test_non_string_and_non_bool_options_are_rejected(self) -> None:
        for key, raw, message in (
            ("system", 123, "system must be a str"),
            ("model", ["qwen"], "model must be a str"),
            ("explain", "false", "explain must be a bool"),
            ("explain", 1, "explain must be a bool"),
        ):
            self._assert_invalid(key, raw, message)
        self.assertEqual(self.generate_requests(), [])

    def test_explain_mode_rejects_an_invalid_option_too(self) -> None:
        self.assertEqual(
            self.run_handler({"explain": True, "max_tokens": -1}),
            (
                False,
                f"terminal-invalid-payload: max_tokens must be an int in [1, {qwen_contract.THRESHOLDS.num_ctx - 1}]",
            ),
        )

    def test_boundary_values_are_accepted_and_sent(self) -> None:
        for temperature in (0, 1, 2.0):
            with self.subTest(temperature=temperature):
                self.requests.clear()
                ok, _ = self.run_handler({"temperature": temperature, "max_tokens": 1})
                self.assertTrue(ok)
                [(_, body, _)] = self.generate_requests()
                options = require(body)["options"]
                self.assertEqual((options["temperature"], options["num_predict"]), (temperature, 1))
