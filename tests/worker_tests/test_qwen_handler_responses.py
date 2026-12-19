"""Tests for worker.qwen.handler: persisted responses, pruning, locking."""

from __future__ import annotations

import contextlib
import os
import time
import unittest
import unittest.mock as mock
from pathlib import Path

from tests.worker_tests.qwen_fixtures import (
    GREET_EDIT,
    QwenHandlerCase,
    model_says,
)
from tests.worker_tests.qwen_handler_helpers import _FAKE_TOKEN
from worker.qwen import contract as qwen_contract
from worker.qwen import jobfiles as qwen_jobfiles
from worker.qwen import responses as qwen_responses


class _ResponseDirHelpers(QwenHandlerCase):
    """Planting and inspecting files in the patched responses/ directory."""

    def _outside_dir(self) -> Path:
        """A 0755 directory outside the responses boundary, as a symlink target."""
        outside = self.response_dir.parent / "outside"
        outside.mkdir()
        os.chmod(outside, 0o755)  # nosec B103 - temp test dir; asserted unchanged, a 0700 result would mean the chmod followed the link
        return outside

    def _assert_outside_untouched(self, outside: Path) -> None:
        self.assertEqual(
            sorted(p.name for p in outside.iterdir()), [], "a file was written outside responses/"
        )
        self.assertEqual(
            oct(outside.stat().st_mode & 0o777), oct(0o755), "outside dir mode was changed"
        )

    def _plant_response(self, name: str, age_days: float) -> Path:
        """A regular file in responses/ whose mtime is age_days in the past."""
        self.response_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        path = self.response_dir / name
        path.write_text("old response", encoding="utf-8")
        stamp = time.time() - age_days * 86400
        os.utime(path, (stamp, stamp))
        return path

    def _response_names(self) -> list[str]:
        return sorted(p.name for p in self.response_dir.iterdir())


class QwenPersistResponseTests(_ResponseDirHelpers):
    """_persist_response: directory permissions, masking bounds, and the
    broad-catch coverage that ensures every post-response failure persists."""

    def _response_file(self) -> Path | None:
        """The persisted response file for job 'qwen-test-job', or None."""
        candidates = (
            list(self.response_dir.glob("qwen-test-job*")) if self.response_dir.exists() else []
        )
        return candidates[0] if len(candidates) == 1 else None

    def test_chmod_enforced_on_existing_directory(self) -> None:
        """mkdir exists_ok=True leaves an existing directory's permissions unchanged;
        the explicit os.chmod must correct that."""
        self.response_dir.mkdir(parents=True, mode=0o755)
        self.generate_response = model_says("no edits here")  # produces terminal-no-edits-found

        self.run_handler()

        # The directory must be 0700 regardless of what it was before.
        self.assertEqual(oct(self.response_dir.stat().st_mode & 0o777), oct(0o700))

    def test_masker_receives_at_most_mask_input_plus_margin_chars(self) -> None:
        """mask_text receives no more than _MASK_INPUT_CHARS + _MASK_MARGIN_CHARS.

        A response much longer than that must be clipped before masking so
        that mask_text does not stall the worker on a multi-hundred-KB
        unbroken text run (old cap was ~260 KB; new cap is ~68 KB).
        """
        max_input = qwen_responses._MASK_INPUT_CHARS + qwen_responses._MASK_MARGIN_CHARS
        long_response = "x" * (max_input + 100_000)
        self.generate_response = model_says(long_response)
        received: list[str] = []

        def spy(text: str) -> str:
            received.append(text)
            return text

        with mock.patch("worker.qwen.responses.mask_text", side_effect=spy):
            self.run_handler()

        mask_calls = [t for t in received if len(t) > 1]
        self.assertTrue(mask_calls, "mask_text was never called with a substantial text")
        for text in mask_calls:
            self.assertLessEqual(
                len(text),
                max_input,
                "mask_text received more chars than _MASK_INPUT_CHARS + _MASK_MARGIN_CHARS",
            )

    def test_timeout_expired_in_validated_diff_persists_response(self) -> None:
        """subprocess.TimeoutExpired from _git_apply_check must trigger
        _persist_response before re-raising, per the documented contract."""
        import subprocess as sp

        self.generate_response = model_says(f"```\n{GREET_EDIT}```")
        timeout_exc = sp.TimeoutExpired(["git"], 30)

        with mock.patch("worker.qwen.patchcheck._git_apply_check", side_effect=timeout_exc):
            ok, out = self.run_handler()

        self.assertFalse(ok)
        self.assertTrue(str(out).startswith("terminal-internal-error"), out)
        response_file = self._response_file()
        self.assertIsNotNone(response_file, "persisted response file was not created")

    def test_qwen_guard_error_in_validated_diff_persists_response(self) -> None:
        """A QwenGuardError raised during validation persists the response (happy path
        for _persist_response: a no-edit-block response produces the file)."""
        self.generate_response = model_says("no edit blocks here")

        ok, out = self.run_handler()

        self.assertFalse(ok)
        self.assertEqual(out, "terminal-no-edits-found")
        response_file = self._response_file()
        self.assertIsNotNone(response_file, "persisted response file was not created")

    def test_finalize_success_failure_persists_response(self) -> None:
        """An exception raised by _finalize_success (after the model answered)
        must persist the response before re-raising, extending the 'any failure
        after the model answers' contract to the post-generation path."""
        self.generate_response = model_says(f"```\n{GREET_EDIT}```")
        boom = OSError("disk full")

        with mock.patch("worker.qwen.handler._finalize_success", side_effect=boom):
            ok, out = self.run_handler()

        self.assertFalse(ok)
        self.assertTrue(str(out).startswith("terminal-internal-error"), out)
        response_file = self._response_file()
        self.assertIsNotNone(
            response_file, "persisted response file was not created after _finalize_success failure"
        )

    def test_symlink_at_responses_dir_is_refused(self) -> None:
        """A pre-existing symlink at the responses directory path must be
        refused: mkdir(exist_ok=True) silently succeeds through a symlink to a
        directory, allowing a response to be written to an arbitrary location
        outside the intended confidentiality boundary."""
        # Create a real target directory and plant a symlink at response_dir's path.
        real_target = self.response_dir.parent / "responses_real_target"
        real_target.mkdir(mode=0o700)
        self.response_dir.symlink_to(real_target)
        self.generate_response = model_says("no edit blocks here")

        ok, out = self.run_handler()

        # The handler must not have written anything through the symlink.
        self.assertFalse(ok)
        self.assertEqual(out, "terminal-no-edits-found")
        self.assertEqual(
            list(real_target.glob("*")), [], "response was written through the symlink"
        )

    def test_real_directory_at_responses_dir_is_accepted(self) -> None:
        """A real (non-symlink) responses directory must be accepted normally;
        this is the happy path for the symlink guard."""
        self.generate_response = model_says("no edit blocks here")

        ok, out = self.run_handler()

        self.assertFalse(ok)
        self.assertEqual(out, "terminal-no-edits-found")
        response_file = self._response_file()
        self.assertIsNotNone(response_file, "persisted response file was not created")
        self.assertFalse(self.response_dir.is_symlink(), "response_dir should be a real directory")

    def test_direct_persist_writes_masked_0600_file_in_0700_dir(self) -> None:
        qwen_responses._persist_response("qwen-test-job", f"token={_FAKE_TOKEN} tail")

        saved = self.response_dir / "qwen-test-job.txt"
        text = saved.read_text(encoding="utf-8")
        self.assertNotIn(_FAKE_TOKEN, text)
        self.assertIn("tail", text)
        self.assertEqual(oct(saved.stat().st_mode & 0o777), oct(0o600))
        self.assertEqual(oct(self.response_dir.stat().st_mode & 0o777), oct(0o700))
        self.assertEqual([p.name for p in self.response_dir.iterdir()], ["qwen-test-job.txt"])

    def test_direct_persist_refuses_planted_symlink_dir(self) -> None:
        outside = self._outside_dir()
        self.response_dir.symlink_to(outside)

        qwen_responses._persist_response("qwen-test-job", "some response")  # must not raise

        self._assert_outside_untouched(outside)

    def test_persist_prunes_stale_responses_and_keeps_fresh_ones(self) -> None:
        stale_days = qwen_contract.THRESHOLDS.response_retention_days + 1
        self._plant_response("old-job.txt", stale_days)
        self._plant_response(f".old-job.txt.{'a' * 32}", stale_days)
        self._plant_response("new-job.txt", 1)
        self._plant_response(f".new-job.txt.{'b' * 32}", 1)

        qwen_responses._persist_response("qwen-test-job", "some response")

        self.assertEqual(
            self._response_names(),
            [f".new-job.txt.{'b' * 32}", "new-job.txt", "qwen-test-job.txt"],
        )

    def test_persist_keeps_only_the_newest_responses_over_the_count_cap(self) -> None:
        for age, name in enumerate(["a-job.txt", "b-job.txt", "c-job.txt"], start=1):
            self._plant_response(name, age)

        with mock.patch.object(
            qwen_contract,
            "THRESHOLDS",
            qwen_contract.QwenThresholds(response_retention_max_files=2),
        ):
            qwen_responses._persist_response("qwen-test-job", "some response")

        self.assertEqual(self._response_names(), ["a-job.txt", "qwen-test-job.txt"])

    def test_prune_leaves_symlinks_and_foreign_names_untouched(self) -> None:
        stale_days = qwen_contract.THRESHOLDS.response_retention_days + 1
        outside_file = self.response_dir.parent / "outside.txt"
        outside_file.write_text("keep me", encoding="utf-8")
        foreign = [
            self._plant_response(n, stale_days).name for n in ("notes.md", ".hidden", "-bad.txt")
        ]
        link = self.response_dir / "linked-job.txt"
        link.symlink_to(outside_file)
        stamp = time.time() - stale_days * 86400
        os.utime(link, (stamp, stamp), follow_symlinks=False)

        qwen_responses._persist_response("qwen-test-job", "some response")

        self.assertEqual(
            self._response_names(), sorted([*foreign, "linked-job.txt", "qwen-test-job.txt"])
        )
        self.assertTrue(link.is_symlink())
        self.assertEqual(outside_file.read_text(encoding="utf-8"), "keep me")

    def test_failed_unlink_does_not_stop_the_new_response_being_written(self) -> None:
        stale = self._plant_response(
            "old-job.txt", qwen_contract.THRESHOLDS.response_retention_days + 1
        )

        with mock.patch.object(
            qwen_responses.os, "unlink", side_effect=PermissionError("denied")
        ) as unlink:
            qwen_responses._persist_response("qwen-test-job", "some response")

        unlink.assert_called_once()
        self.assertTrue(stale.exists())
        saved = self.response_dir / "qwen-test-job.txt"
        self.assertEqual(saved.read_text(encoding="utf-8"), "some response")

    def test_prune_error_does_not_change_the_job_outcome(self) -> None:
        self.generate_response = model_says("no edit blocks here")

        with mock.patch.object(
            qwen_responses, "_response_entries", side_effect=OSError("listdir failed")
        ) as entries:
            ok, out = self.run_handler()

        entries.assert_called_once()
        self.assertFalse(ok)
        self.assertEqual(out, "terminal-no-edits-found")
        self.assertIsNotNone(self._response_file(), "persisted response file was not created")

    def test_symlink_swapped_in_after_mkdir_is_not_followed(self) -> None:
        """responses/ replaced by a symlink between its creation and its use:
        neither the chmod nor the write may follow the link outside."""
        outside = self._outside_dir()
        real_mkdir = Path.mkdir
        response_dir = self.response_dir

        def racing_mkdir(
            path: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False
        ) -> None:
            real_mkdir(path, mode, parents, exist_ok)
            if path == response_dir and not path.is_symlink():
                path.rmdir()
                path.symlink_to(outside)

        with mock.patch.object(Path, "mkdir", racing_mkdir):
            qwen_responses._persist_response("qwen-test-job", "some response")  # must not raise

        self.assertTrue(self.response_dir.is_symlink(), "the race was not staged")
        self._assert_outside_untouched(outside)


class QwenPruneResponsesTests(_ResponseDirHelpers):
    """prune_responses: the scoped purge behind `worker purge --folders qwen-responses`."""

    window_sec = 7 * 86400

    def test_removes_stale_responses_and_temp_files_and_keeps_fresh_ones(self) -> None:
        self._plant_response("old-job.txt", 8)
        self._plant_response(f".old-job.txt.{'a' * 32}", 8)
        self._plant_response("new-job.txt", 1)
        self._plant_response(f".new-job.txt.{'b' * 32}", 1)

        removed = qwen_responses.prune_responses(self.window_sec)

        self.assertEqual(removed, 2)
        self.assertEqual(self._response_names(), [f".new-job.txt.{'b' * 32}", "new-job.txt"])

    def test_has_no_count_cap(self) -> None:
        for age, name in enumerate(["a-job.txt", "b-job.txt", "c-job.txt"], start=1):
            self._plant_response(name, age)

        with mock.patch.object(
            qwen_contract,
            "THRESHOLDS",
            qwen_contract.QwenThresholds(response_retention_max_files=1),
        ):
            removed = qwen_responses.prune_responses(self.window_sec)

        self.assertEqual(removed, 0)
        self.assertEqual(self._response_names(), ["a-job.txt", "b-job.txt", "c-job.txt"])

    def test_now_sets_the_cutoff(self) -> None:
        self._plant_response("old-job.txt", 3)

        self.assertEqual(qwen_responses.prune_responses(self.window_sec), 0)
        self.assertEqual(
            qwen_responses.prune_responses(self.window_sec, now=time.time() + 5 * 86400), 1
        )
        self.assertEqual(self._response_names(), [])

    def test_leaves_symlinks_and_foreign_names_untouched(self) -> None:
        outside_file = self.response_dir.parent / "outside.txt"
        outside_file.write_text("keep me", encoding="utf-8")
        foreign = [self._plant_response(n, 30).name for n in ("notes.md", ".hidden", "-bad.txt")]
        link = self.response_dir / "linked-job.txt"
        link.symlink_to(outside_file)
        stamp = time.time() - 30 * 86400
        os.utime(link, (stamp, stamp), follow_symlinks=False)

        removed = qwen_responses.prune_responses(self.window_sec)

        self.assertEqual(removed, 0)
        self.assertEqual(self._response_names(), sorted([*foreign, "linked-job.txt"]))
        self.assertTrue(link.is_symlink())
        self.assertEqual(outside_file.read_text(encoding="utf-8"), "keep me")

    def test_absent_directory_returns_zero_and_is_not_created(self) -> None:
        self.assertEqual(qwen_responses.prune_responses(self.window_sec), 0)
        self.assertFalse(self.response_dir.exists())
        self.assertFalse(self.response_dir.is_symlink())

    def test_symlinked_directory_is_refused_and_nothing_is_deleted(self) -> None:
        outside = self._outside_dir()
        target = outside / "old-job.txt"
        target.write_text("outside response", encoding="utf-8")
        stamp = time.time() - 30 * 86400
        os.utime(target, (stamp, stamp))
        self.response_dir.symlink_to(outside)

        with self.assertRaises(OSError):
            qwen_responses.prune_responses(self.window_sec)

        self.assertTrue(target.exists(), "a file was deleted through the symlinked responses/")
        self.assertEqual(
            oct(outside.stat().st_mode & 0o777), oct(0o755), "outside dir mode was changed"
        )

    def test_failed_unlink_is_skipped_and_not_counted(self) -> None:
        self._plant_response("a-job.txt", 8)
        self._plant_response("b-job.txt", 9)
        real_unlink = os.unlink

        def flaky_unlink(name: str, *, dir_fd: int | None = None) -> None:
            if name == "a-job.txt":
                raise PermissionError("denied")
            real_unlink(name, dir_fd=dir_fd)

        with mock.patch.object(qwen_responses.os, "unlink", side_effect=flaky_unlink):
            removed = qwen_responses.prune_responses(self.window_sec)

        self.assertEqual(removed, 1)
        self.assertEqual(self._response_names(), ["a-job.txt"])

    def test_dry_run_counts_what_would_be_removed_and_removes_nothing(self) -> None:
        self._plant_response("old-job.txt", 8)
        self._plant_response(f".old-job.txt.{'a' * 32}", 8)
        self._plant_response("new-job.txt", 1)
        foreign = self._plant_response("notes.md", 30).name
        before = self._response_names()

        self.assertEqual(qwen_responses.prune_responses(self.window_sec, dry_run=True), 2)
        self.assertEqual(self._response_names(), before)
        self.assertIn(foreign, before)

    def test_dry_run_of_an_absent_directory_is_zero_and_creates_nothing(self) -> None:
        self.assertEqual(qwen_responses.prune_responses(self.window_sec, dry_run=True), 0)
        self.assertFalse(self.response_dir.exists())

    def test_dry_run_leaves_the_directory_mode_alone_and_a_real_purge_repairs_it(self) -> None:
        self._plant_response("old-job.txt", 8)
        os.chmod(self.response_dir, 0o755)  # nosec B103 - temp test dir; asserts the dry run does not chmod it

        self.assertEqual(qwen_responses.prune_responses(self.window_sec, dry_run=True), 1)
        self.assertEqual(
            oct(self.response_dir.stat().st_mode & 0o777), oct(0o755), "a dry run changed the mode"
        )

        self.assertEqual(qwen_responses.prune_responses(self.window_sec), 1)
        self.assertEqual(oct(self.response_dir.stat().st_mode & 0o777), oct(0o700))

    def test_dry_run_still_refuses_a_symlinked_directory(self) -> None:
        outside = self._outside_dir()
        target = outside / "old-job.txt"
        target.write_text("outside response", encoding="utf-8")
        stamp = time.time() - 30 * 86400
        os.utime(target, (stamp, stamp))
        self.response_dir.symlink_to(outside)

        with self.assertRaises(OSError):
            qwen_responses.prune_responses(self.window_sec, dry_run=True)

        self.assertTrue(target.exists())
        self.assertEqual(
            oct(outside.stat().st_mode & 0o777), oct(0o755), "outside dir mode was changed"
        )


class QwenResponsesLockTests(_ResponseDirHelpers):
    """Persisting (write plus its prune) and prune_responses hold one flock on
    responses/, so a prune cannot unlink a response replaced after its lstat."""

    window_sec = 7 * 86400

    def _lock_is_held(self) -> bool:
        """True when another open file description holds the responses/ flock."""
        import fcntl

        fd = os.open(self.response_dir, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(fd)  # closing also releases a probe lock that was taken
        return False

    def _recording(
        self, module: object, name: str, seen: list[tuple[str, bool]]
    ) -> contextlib.AbstractContextManager[object]:
        """Patch module.<name> to record whether the lock is held, then run it."""
        real = getattr(module, name)

        def wrapper(*args: object, **kwargs: object) -> object:
            seen.append((name, self._lock_is_held()))
            return real(*args, **kwargs)

        return mock.patch.object(module, name, side_effect=wrapper)

    def test_prune_responses_holds_the_lock_and_releases_it(self) -> None:
        self._plant_response("old-job.txt", 8)
        seen: list[tuple[str, bool]] = []

        with self._recording(qwen_responses, "_prune_response_entries", seen):
            self.assertEqual(qwen_responses.prune_responses(self.window_sec), 1)

        self.assertEqual(seen, [("_prune_response_entries", True)])
        self.assertFalse(self._lock_is_held(), "the lock outlived prune_responses")

    def test_persist_holds_the_lock_across_the_write_and_its_prune(self) -> None:
        self.response_dir.mkdir(mode=0o700)
        seen: list[tuple[str, bool]] = []

        with (
            self._recording(qwen_jobfiles, "_replace_file_at", seen),
            self._recording(qwen_responses, "_prune_response_entries", seen),
        ):
            qwen_responses._persist_response("qwen-test-job", "some response")

        self.assertEqual(seen, [("_replace_file_at", True), ("_prune_response_entries", True)])
        self.assertFalse(self._lock_is_held(), "the lock outlived _persist_response")

    def test_write_between_lstat_and_unlink_waits_and_survives(self) -> None:
        """A worker persisting the same name after the prune's lstat: under
        the lock it must wait, so the prune unlinks only the stale file and
        the fresh response survives. Without the lock the fresh file would
        be written mid-prune and then unlinked by name."""
        job_id = "race-job"
        name = qwen_jobfiles.response_path_for_job(job_id).name
        self._plant_response(name, 30)
        real_entries = qwen_responses._response_entries
        deferred: list[bool] = []

        def entries_then_concurrent_write(dfd: int) -> list[tuple[float, str]]:
            entries = real_entries(dfd)  # the lstat has happened
            if not deferred:
                if self._lock_is_held():
                    deferred.append(True)  # the writer blocks until the prune releases
                else:
                    deferred.append(False)
                    qwen_responses._persist_response(
                        job_id, "fresh response"
                    )  # the writer wins the race
            return entries

        with mock.patch.object(
            qwen_responses, "_response_entries", side_effect=entries_then_concurrent_write
        ):
            removed = qwen_responses.prune_responses(self.window_sec)
        if deferred == [True]:
            qwen_responses._persist_response(job_id, "fresh response")  # the blocked writer resumes

        saved = self.response_dir / name
        self.assertTrue(
            saved.exists(), "the prune deleted the fresh response written after its lstat"
        )
        self.assertEqual(saved.read_text(encoding="utf-8"), "fresh response")
        self.assertEqual(removed, 1)
        self.assertEqual(deferred, [True], "the writer was not held off by the prune's lock")


if __name__ == "__main__":
    unittest.main()
