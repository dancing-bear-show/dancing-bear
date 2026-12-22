"""Tests for the qwen_patch edit-block path (worker.qwen_edits) at handler
level: the prompt label, and persisting the model's masked response when a
failure follows its answer.

Tests inherit QwenHandlerCase, so no network, queue, collector or real output
directory is touched.
"""

from __future__ import annotations

import json
import os
import stat
import unittest
import unittest.mock as mock
from pathlib import Path

from tests.worker_tests.qwen_fixtures import (
    GREET_EDIT,
    GREET_ORIGINAL,
    GREET_PATH,
    QwenHandlerCase,
    edit_block,
    model_says,
    require,
)
from worker import qwen_edits
from worker.qwen import responses as qwen_responses

_FAKE_TOKEN = "ghp_abcdefghijklmnopqrstuvwxyz0123456789"  # nosec B105 - fixture value asserted as masked, not a real credential


class PromptLabelTests(QwenHandlerCase):
    def _prompt(self) -> str:
        [(_, body, _)] = self.generate_requests()
        return str(require(body)["prompt"])

    def test_prompt_labels_files_repo_relative_and_never_shows_the_root(self) -> None:
        ok, _ = self.run_handler()

        self.assertTrue(ok)
        prompt = self._prompt()
        self.assertIn(f"FILE: {GREET_PATH}\n{GREET_ORIGINAL}", prompt)
        for root in (str(self.repo_root), str(self.repo_root.resolve()), self.tmpdir):
            self.assertNotIn(root, prompt)

    def test_prompt_asks_for_edit_blocks_not_a_diff(self) -> None:
        self.run_handler()

        prompt = self._prompt()
        for marker in ("<<<<<<< SEARCH", "=======", ">>>>>>> REPLACE"):
            self.assertIn(marker, prompt)
        self.assertNotIn("unified diff", prompt)

    def test_explain_mode_measures_the_prompt_a_real_run_sends(self) -> None:
        ok, report = self.run_handler({"explain": True})
        self.assertTrue(ok)

        self.run_handler()

        estimated = self.as_dict(report)["assembled_prompt_tokens"]
        self.assertEqual(estimated, len(self._prompt()) // 4)


class ResponsePersistenceTests(QwenHandlerCase):
    """A failure after the model answered keeps its masked response."""

    def _secret_response(self) -> str:
        return f"I think token={_FAKE_TOKEN} goes here:\n" + edit_block(
            GREET_PATH, "not in the file", "x"
        )

    def _response_file(self) -> Path:
        return self.response_dir / "qwen-test-job.txt"

    def test_failure_persists_the_masked_response_with_private_modes(self) -> None:
        self.generate_response = model_says(self._secret_response())

        ok, out = self.run_handler()

        self.assertEqual((ok, out), (False, qwen_edits.EDIT_NOT_FOUND_OUTCOME))
        saved = self._response_file().read_text(encoding="utf-8")
        self.assertNotIn(_FAKE_TOKEN, saved)
        self.assertIn("REDACTED", saved)
        self.assertIn("<<<<<<< SEARCH\nnot in the file\n", saved)
        self.assertEqual(stat.S_IMODE(self._response_file().stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.response_dir.stat().st_mode) & 0o077, 0)
        self.assertNotIn(_FAKE_TOKEN, json.dumps(out))

    def test_every_post_response_failure_persists(self) -> None:
        cases = (
            ("sorry", qwen_edits.NO_EDITS_OUTCOME, None),
            (edit_block("src/other.py", "x", "y"), qwen_edits.EDIT_OUTSIDE_INPUTS_OUTCOME, None),
            (
                edit_block(GREET_PATH, "def greet(name):", "def greet(name):"),
                qwen_edits.NO_CHANGE_OUTCOME,
                None,
            ),
            (GREET_EDIT, "terminal-patch-does-not-apply", False),
            (GREET_EDIT, "terminal-patch-too-broad", "caps"),
        )
        for text, expected, variant in cases:
            with self.subTest(expected=expected):
                self._response_file().unlink(missing_ok=True)
                self.generate_response = model_says(text)
                with (
                    mock.patch(
                        "worker.qwen.patchcheck._git_apply_check", return_value=variant is not False
                    ),
                    mock.patch(
                        "worker.qwen.patchcheck.check_patch_caps",
                        return_value="terminal-patch-too-broad" if variant == "caps" else None,
                    ),
                ):
                    self.assertEqual(self.run_handler(), (False, expected))
                self.assertEqual(self._response_file().read_text(encoding="utf-8"), text)

    def test_response_is_capped_and_masked_across_the_cap(self) -> None:
        """A secret that starts just before _MASK_INPUT_CHARS is masked.

        _MASK_MARGIN_CHARS extra bytes are fed to mask_text so a secret
        straddling the persist-cap boundary is matched whole. A GitHub token
        (40 chars) placed 10 bytes before _MASK_INPUT_CHARS must not appear
        in the persisted file; the full token fits within the margin.
        """
        cap = qwen_responses._MASK_INPUT_CHARS
        filler = "no edits here\n" * (cap // 14 - 10)
        # Place the token 10 bytes before _MASK_INPUT_CHARS so the regex
        # pattern has to look into the margin to match the full token.
        pad = " " * (cap - len(filler) - 10)
        text = f"{filler}{pad}{_FAKE_TOKEN}\n" + "tail\n" * 5000
        self.assertEqual(text.index(_FAKE_TOKEN), cap - 10)
        self.generate_response = model_says(text)

        self.assertEqual(self.run_handler(), (False, qwen_edits.NO_EDITS_OUTCOME))

        saved = self._response_file().read_bytes()
        self.assertLessEqual(len(saved), qwen_responses.MAX_PERSISTED_RESPONSE_BYTES)
        self.assertNotIn(_FAKE_TOKEN[:10].encode("utf-8"), saved)

    def test_success_and_pre_response_failures_persist_nothing(self) -> None:
        self.assertTrue(self.run_handler()[0])
        with mock.patch("worker.qwen.prompting._build_prompt", side_effect=ValueError("boom")):
            self.run_handler()
        self.generate_error = OSError("refused")
        self.run_handler()

        self.assertEqual(self.response_files(), [])

    def test_persistence_failure_does_not_change_the_outcome(self) -> None:
        """A regular file where the response directory should be: mkdir fails
        for real, and the job still reports its own outcome."""
        self.response_dir.write_text("in the way", encoding="utf-8")
        self.generate_response = model_says(self._secret_response())

        self.assertEqual(self.run_handler(), (False, qwen_edits.EDIT_NOT_FOUND_OUTCOME))
        self.assertEqual(self.response_dir.read_text(encoding="utf-8"), "in the way")

    def test_symlink_at_the_response_path_is_not_followed(self) -> None:
        self.response_dir.mkdir()
        victim = Path(self.tmpdir) / "victim.txt"
        victim.write_text("keep", encoding="utf-8")
        os.symlink(victim, self._response_file())
        self.generate_response = model_says("sorry")

        self.assertEqual(self.run_handler(), (False, qwen_edits.NO_EDITS_OUTCOME))
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep")


if __name__ == "__main__":
    unittest.main()
