"""Tests for worker.qwen.handler: patch caps, header parsing, output truncation, thresholds."""

from __future__ import annotations

import subprocess  # nosec B404 - builds throwaway git repos inside the test temp dir
import unittest
import unittest.mock as mock
from pathlib import Path

from tests.worker_tests.qwen_fixtures import (
    GREET_DIFF,
    GREET_EDIT,
    REAL_GIT_APPLY_CHECK,
    QwenHandlerCase,
    edit_block,
    model_says,
    require,
)
from worker.qwen import contract as qwen_contract
from worker.qwen import patchcheck as qwen_patchcheck
from worker.qwen import prompting as qwen_prompting


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(  # nosec B603 B607 - fixed git argv inside a test temp dir
        ["git", *args], cwd=str(repo), capture_output=True, text=True, check=True
    )
    return result.stdout


def _many_files_diff(count: int) -> str:
    return "".join(
        f"--- a/src/f{i}.py\n+++ b/src/f{i}.py\n@@ -0,0 +1 @@\n+line{i}\n" for i in range(count)
    )


def _single_file_diff(path: str) -> str:
    return f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-old\n+new\n"


class QwenPatchCapsTests(unittest.TestCase):
    def test_check_patch_caps_max_files_exceeded(self) -> None:
        self.assertEqual(
            qwen_patchcheck.check_patch_caps(_many_files_diff(9)), "terminal-patch-too-broad"
        )
        self.assertIsNone(qwen_patchcheck.check_patch_caps(_many_files_diff(8)))

    def test_check_patch_caps_max_lines_exceeded(self) -> None:
        def big(n: int) -> str:
            return "--- a/src/big.py\n+++ b/src/big.py\n@@ -0,0 +1 @@\n" + "".join(
                f"+l{i}\n" for i in range(n)
            )

        self.assertEqual(qwen_patchcheck.check_patch_caps(big(401)), "terminal-patch-too-broad")
        self.assertIsNone(qwen_patchcheck.check_patch_caps(big(400)))

    def test_check_patch_caps_ok_diff_returns_none(self) -> None:
        self.assertIsNone(qwen_patchcheck.check_patch_caps(GREET_DIFF))

    def test_denied_targets_including_case_and_path_variants(self) -> None:
        denied = (
            ".github/workflows/ci.yml",
            "bin/qwen",
            "configs/x.plist",
            ".claude/settings.json",
            "Bin/qwen",
            ".GitHub/workflows/ci.yml",
            "CONFIGS/x",
            ".Claude/settings.json",
            "./bin/x",
            "src/../bin/x",
            "src/.git/hooks/pre-commit",
            ".GIT/config",
            "../outside.py",
            "src/../../outside.py",
            "/etc/passwd",
        )
        for target in denied:
            with self.subTest(target=target):
                self.assertEqual(
                    qwen_patchcheck.check_patch_caps(_single_file_diff(target)),
                    "terminal-patch-too-broad",
                )

    def test_similar_but_allowed_targets_pass(self) -> None:
        for target in (
            "src/binder.py",
            "src/bin/x.py",
            "docs/configs.md",
            "src/binary.txt",
            "src/./x.py",
        ):
            with self.subTest(target=target):
                self.assertIsNone(qwen_patchcheck.check_patch_caps(_single_file_diff(target)))

    def test_sensitive_names_are_denied_as_patch_targets(self) -> None:
        """The input denylist applies to what the model writes, not just what it reads."""
        for target in (
            "src/credentials.ini",
            "src/.env",
            "tests/.env.local",
            "src/my_token.json",
            "docs/id_rsa",
            "src/cert.pem",
            "src/Credentials.INI",
        ):
            with self.subTest(target=target):
                self.assertEqual(
                    qwen_patchcheck.check_patch_caps(_single_file_diff(target)),
                    "terminal-patch-too-broad",
                )

    def test_targets_outside_the_allowlisted_directories_are_denied(self) -> None:
        """A patch may only write where the job may read: src/, tests/, workflows/, concerns/, docs/."""
        for target in (
            "README.md",
            "binary.txt",
            "pyproject.toml",
            "out/generated.json",
            "_data/q.json",
            "srcevil/x.py",
        ):
            with self.subTest(target=target):
                self.assertEqual(
                    qwen_patchcheck.check_patch_caps(_single_file_diff(target)),
                    "terminal-patch-too-broad",
                )

    def test_quoted_header_path_is_unquoted_before_the_check(self) -> None:
        """git quotes a path holding special characters, a/ b/ prefix included."""
        diff = '--- "a/bin/quoted name"\n+++ "b/bin/quoted name"\n@@ -1 +1 @@\n-a\n+b\n'

        self.assertEqual(qwen_patchcheck.diff_stats(diff)[0], ["bin/quoted name"])
        self.assertEqual(qwen_patchcheck.check_patch_caps(diff), "terminal-patch-too-broad")

    def test_rename_only_diff_into_denied_prefix_is_caught(self) -> None:
        """A pure rename has no ---/+++ lines; the extended headers name the paths."""
        diff = (
            "diff --git a/src/tool.py b/bin/tool\n"
            "similarity index 100%\n"
            "rename from src/tool.py\n"
            "rename to bin/tool\n"
        )

        self.assertEqual(qwen_patchcheck.check_patch_caps(diff), "terminal-patch-too-broad")
        self.assertEqual(qwen_patchcheck.diff_stats(diff)[0], ["src/tool.py", "bin/tool"])

    def test_header_with_timestamp_is_parsed(self) -> None:
        diff = "--- a/bin/x\t2026-09-23 10:00:00\n+++ b/bin/x\t2026-09-23 10:00:01\n@@ -1 +1 @@\n-a\n+b\n"

        self.assertEqual(qwen_patchcheck.diff_stats(diff), (["bin/x"], 2))
        self.assertEqual(qwen_patchcheck.check_patch_caps(diff), "terminal-patch-too-broad")


class QwenPatchHeaderParsingTests(unittest.TestCase):
    """Headers the caps check must read the way git apply reads them.

    A patch with no ---/+++ lines (mode change, rename, binary) names its
    paths only in the diff --git and extended headers, so an unparsed header
    there is an unchecked write.
    """

    def test_quoted_diff_git_header_with_spaces_into_denied_prefix(self) -> None:
        diff = 'diff --git "a/bin/x y" "b/bin/x y"\nold mode 100644\nnew mode 100755\n'

        self.assertEqual(qwen_patchcheck.diff_stats(diff)[0], ["bin/x y"])
        self.assertEqual(qwen_patchcheck.check_patch_caps(diff), "terminal-patch-too-broad")

    def test_octal_escaped_quoted_names_are_decoded(self) -> None:
        """git writes non-ASCII bytes as C-style octal escapes: \\303\\251 is UTF-8 e-acute."""
        diff = 'diff --git "a/bin/caf\\303\\251" "b/bin/caf\\303\\251"\nold mode 100644\nnew mode 100755\n'

        self.assertEqual(qwen_patchcheck.diff_stats(diff)[0], ["bin/café"])
        self.assertEqual(qwen_patchcheck.check_patch_caps(diff), "terminal-patch-too-broad")

    def test_quoted_rename_headers_are_decoded(self) -> None:
        diff = (
            'diff --git a/src/tool.py "b/bin/t\\303\\251 x"\n'
            "similarity index 100%\n"
            "rename from src/tool.py\n"
            'rename to "bin/t\\303\\251 x"\n'
        )

        self.assertEqual(qwen_patchcheck.diff_stats(diff)[0], ["src/tool.py", "bin/té x"])
        self.assertEqual(qwen_patchcheck.check_patch_caps(diff), "terminal-patch-too-broad")

    def test_unparseable_path_header_fails_closed(self) -> None:
        for header in (
            'diff --git "a/bin/x',
            "diff --git a/src/x",
            'diff --git "a/src/x"b/src/x',
            'diff --git "a/src/\\q" "b/src/x"',
            'diff --git "a/src/x" "b/src/x" trailing',
            'rename to "src/unterminated',
        ):
            with self.subTest(header=header):
                diff = f"{header}\nold mode 100644\nnew mode 100755\n"
                self.assertEqual(qwen_patchcheck.check_patch_caps(diff), "terminal-patch-too-broad")

    def test_binary_patches_are_too_broad_even_on_allowed_paths(self) -> None:
        git_binary = (
            "diff --git a/src/blob.bin b/src/blob.bin\n"
            "new file mode 100644\n"
            "index 0000000..6b0c3d4\n"
            "GIT binary patch\n"
            "literal 3\n"
            "KcmZ?wdnf=\n"
            "\n"
            "literal 0\n"
            "HcmV?d00001\n"
        )
        summary = "diff --git a/src/blob.bin b/src/blob.bin\nindex 1..2 100644\nBinary files a/src/blob.bin and b/src/blob.bin differ\n"
        for name, diff in (("git-binary-patch", git_binary), ("binary-files-differ", summary)):
            with self.subTest(name=name):
                self.assertEqual(qwen_patchcheck.check_patch_caps(diff), "terminal-patch-too-broad")

    def test_any_first_component_is_stripped_like_git_apply_p1(self) -> None:
        """git apply strips the first component whatever it is: +++ y/bin/qwen writes bin/qwen."""
        diff = "--- x/bin/qwen\n+++ y/bin/qwen\n@@ -1 +1 @@\n-a\n+b\n"

        self.assertEqual(qwen_patchcheck.diff_stats(diff)[0], ["bin/qwen"])
        self.assertEqual(qwen_patchcheck.check_patch_caps(diff), "terminal-patch-too-broad")

    def test_removed_line_that_reads_like_a_header_is_a_change(self) -> None:
        """Removing the SQL comment "-- note" shows as "--- note" inside the hunk."""
        diff = "--- a/src/q.sql\n+++ b/src/q.sql\n@@ -1,2 +1 @@\n--- note\n keep\n"

        self.assertEqual(qwen_patchcheck.diff_stats(diff), (["src/q.sql"], 1))
        self.assertIsNone(qwen_patchcheck.check_patch_caps(diff))


class QwenPatchCapsThroughHandlerTests(QwenHandlerCase):
    """The caps check catches what git apply --check accepts."""

    def _init_repo_with(self, rel: str, content: str) -> Path:
        _git(self.repo_root, "init", "-q")
        target = self.repo_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        _git(self.repo_root, "add", rel)
        return target

    def test_edit_to_a_readable_but_denied_target_applies_but_is_too_broad(self) -> None:
        """bin/ is an allowed INPUT directory but a denied patch target: the
        built diff passes the real git apply --check, and the caps reject it."""
        self._init_repo_with("bin/tool", "echo old\n")
        self.generate_response = model_says(edit_block("bin/tool", "echo old", "echo new"))

        with mock.patch(
            "worker.qwen.patchcheck._git_apply_check", wraps=REAL_GIT_APPLY_CHECK
        ) as check:
            ok, out = self.run_handler({"files": ["bin/tool"]})

        check.assert_called_once()
        self.assertTrue(
            REAL_GIT_APPLY_CHECK(check.call_args.args[0], self.repo_root), "built diff must apply"
        )
        self.assertEqual((ok, out), (False, "terminal-patch-too-broad"))
        self.assertEqual(self.patch_files(), [])

    def test_edit_naming_a_non_input_path_is_refused_before_any_diff(self) -> None:
        """A case variant, an escape, or another file: the model can only edit
        the files it was given, so none of these ever reaches git apply."""
        for target in (
            "Bin/qwen",
            "../outside.py",
            "./configs/x.plist",
            "SRC/example/greet.py",
            "/etc/passwd",
        ):
            with (
                self.subTest(target=target),
                mock.patch("worker.qwen.patchcheck._git_apply_check") as check,
            ):
                self.generate_response = model_says(edit_block(target, "def greet(name):", "x"))
                self.assertEqual(self.run_handler(), (False, "terminal-edit-outside-inputs"))
                check.assert_not_called()
        self.assertEqual(self.patch_files(), [])

    def test_edit_cut_mid_block_without_done_reason_is_malformed(self) -> None:
        """With no done_reason to go on, a block missing its REPLACE marker is
        still caught by the parser."""
        self.generate_response = model_says(GREET_EDIT.split(">>>>>>> REPLACE")[0])

        ok, out = self.run_handler()

        self.assertEqual((ok, out), (False, "terminal-edit-malformed"))


class QwenOutputTruncationTests(QwenHandlerCase):
    """done_reason "length" (generation hit num_predict) fails closed before
    the edit blocks are parsed; "stop", an absent field and an unknown value
    keep the ordinary path."""

    def _assert_truncated(self, response_text: str) -> None:
        self.generate_response = {**model_says(response_text), "done_reason": "length"}

        ok, out = self.run_handler()

        self.assertEqual((ok, out), (False, qwen_contract.OUTPUT_TRUNCATED_OUTCOME))
        self.assertEqual(out, "terminal-output-truncated")
        self.assertEqual(self.patch_files(), [])
        self.assertEqual(
            len(self.generate_requests()), 1, "the model call must not be retried in-handler"
        )
        [saved] = self.response_files()
        self.assertEqual(saved.name, "qwen-test-job.txt")
        self.assertEqual(saved.read_text(encoding="utf-8"), response_text)

    def test_truncation_mid_block_is_output_truncated(self) -> None:
        self._assert_truncated(GREET_EDIT.split(">>>>>>> REPLACE")[0])

    def test_truncation_at_a_block_boundary_is_output_truncated_not_a_partial_patch(self) -> None:
        """The response ends exactly after a complete block, so it parses as
        valid edits; without the done_reason check this would write a patch
        that silently lacks the blocks the model never got to emit."""
        self._assert_truncated(GREET_EDIT)

    def test_truncated_outcome_is_terminal_so_the_queue_does_not_retry(self) -> None:
        self.generate_response = {**model_says(GREET_EDIT), "done_reason": "length"}

        _, out = self.run_handler()

        self.assertTrue(str(out).startswith("terminal-"))
        self.assertFalse(str(out).startswith(qwen_contract.TRANSIENT_OUTCOME_PREFIX))

    def test_other_done_reasons_keep_the_success_path(self) -> None:
        """Only "length" fails the job; an absent field (older Ollama) or an
        unrecognised value must not fail a response that may be complete."""
        cases: tuple[dict[str, object], ...] = (
            {"done_reason": "stop"},
            {},
            {"done_reason": "unload"},
            {"done_reason": None},
        )
        for extra in cases:
            with self.subTest(extra=extra):
                for path in self.patch_files():
                    path.unlink()
                self.generate_response = {**model_says(GREET_EDIT), **extra}

                ok, result = self.run_handler()

                self.assertTrue(ok, result)
                self.assertEqual(
                    self.as_dict(result)["patch_path"], str(self.patch_dir / "qwen-test-job.patch")
                )
                self.assertEqual(self.response_files(), [])


class QwenThresholdInvariantTests(QwenHandlerCase):
    def test_stale_ceiling_exceeds_the_request_timeout(self) -> None:
        """A live job inside its model call must never make the lock look stale."""
        self.assertGreater(
            qwen_contract.THRESHOLDS.stale_ceiling_sec,
            qwen_contract.THRESHOLDS.ollama_request_timeout_sec,
        )

    def test_effective_request_timeout_never_reaches_the_stale_ceiling(self) -> None:
        """job_processing copies a daemon --job-timeout into payload["timeout"];
        the timeout actually sent to Ollama must stay below the stale ceiling
        whatever that value is, while a smaller one is still honoured."""
        default = qwen_prompting._derived_timeout(8192)
        cap = qwen_contract.THRESHOLDS.ollama_request_timeout_sec
        cases: list[tuple[float | None, float | None]] = [
            (None, None),
            (300, 300),
            (3600, cap),
            (10**6, cap),
        ]
        for raw, expected in cases:
            with self.subTest(timeout=raw):
                self.requests.clear()
                self.run_handler({} if raw is None else {"timeout": raw})
                [(_, _, sent_raw)] = self.generate_requests()
                sent = require(sent_raw)
                if expected is None:
                    self.assertAlmostEqual(sent, default, places=1)
                else:
                    self.assertEqual(sent, expected)
                self.assertLess(sent, qwen_contract.THRESHOLDS.stale_ceiling_sec)

    def test_derived_timeout_scales_with_max_tokens(self) -> None:
        """Higher max_tokens must yield a larger timeout up to the hard ceiling."""
        t_default = qwen_prompting._derived_timeout(qwen_prompting.DEFAULT_MAX_TOKENS)
        t_max = qwen_prompting._derived_timeout(qwen_contract.THRESHOLDS.num_ctx - 1)
        self.assertGreater(t_max, t_default)

    def test_derived_timeout_for_max_allowed_tokens_fits_below_stale_ceiling(self) -> None:
        """A valid request at the highest accepted max_tokens (num_ctx - 1) must
        time out before the lock's stale_ceiling_sec so the job is never wrongly
        marked stale while generation is still running."""
        max_tokens = qwen_contract.THRESHOLDS.num_ctx - 1
        derived = qwen_prompting._derived_timeout(max_tokens)
        self.assertLess(derived, qwen_contract.THRESHOLDS.stale_ceiling_sec)

    def test_timeout_for_large_max_tokens_exceeds_old_fixed_ceiling(self) -> None:
        """Regression: under the old fixed 1200 s timeout a 13,000-token request
        would time out before Ollama could return done_reason: 'length', making
        a truncation look like a retryable transport failure.  The derived timeout
        must be large enough to cover that budget."""
        # At 10.7 tok/s a 13,000-token response needs at least 1,215 s of
        # generation time alone; add overhead and the total exceeds 1,200.
        large_max_tokens = 13_000
        derived = qwen_prompting._derived_timeout(large_max_tokens)
        self.assertGreater(derived, 1200)

    def test_handler_sends_derived_timeout_for_large_max_tokens(self) -> None:
        """When max_tokens is large the handler must send a timeout derived from
        that budget — not the old fixed 1,200 s value that would misclassify a
        slow-but-valid generation as a transport failure."""
        large_max_tokens = 13_000
        self.run_handler({"max_tokens": large_max_tokens})
        [(_, _, sent_raw)] = self.generate_requests()
        sent = require(sent_raw)
        expected = qwen_prompting._derived_timeout(large_max_tokens)
        self.assertAlmostEqual(sent, expected, places=1)
        self.assertGreater(sent, 1200)
        self.assertLess(sent, qwen_contract.THRESHOLDS.stale_ceiling_sec)

    def test_derived_timeout_clamps_to_request_cap_and_floors_at_overhead(self) -> None:
        thresholds = qwen_contract.THRESHOLDS
        cap = thresholds.ollama_request_timeout_sec
        # Positive control: an in-range budget is not clamped.
        in_range = qwen_prompting._derived_timeout(1000)
        self.assertAlmostEqual(
            in_range, 1000 / thresholds.tok_per_sec + thresholds.request_timeout_overhead_sec
        )
        self.assertLess(in_range, cap)
        # Boundary: zero tokens yields exactly the fixed overhead.
        self.assertEqual(
            qwen_prompting._derived_timeout(0), thresholds.request_timeout_overhead_sec
        )
        # Edge: an out-of-range budget is clamped to the cap, not extrapolated.
        self.assertGreater(10**6 / thresholds.tok_per_sec, cap)
        self.assertEqual(qwen_prompting._derived_timeout(10**6), cap)

    def test_default_max_tokens_leaves_half_the_context_for_the_prompt(self) -> None:
        self.assertEqual(qwen_contract.THRESHOLDS.num_ctx, 16384)
        self.assertEqual(qwen_prompting.DEFAULT_MAX_TOKENS, 8192)
        self.assertEqual(qwen_contract.THRESHOLDS.num_ctx - qwen_prompting.DEFAULT_MAX_TOKENS, 8192)
