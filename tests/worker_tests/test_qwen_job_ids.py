"""Job ids become file names; an unsafe one must never become a path.

`worker enqueue --id` accepts any string, so a job id such as ../x would
otherwise put the deferral side-channel file (and its later unlink) or the
patch artifact outside the qwen state and output dirs.
"""

from __future__ import annotations

import os
import unittest
import unittest.mock as mock
from pathlib import Path

from tests.worker_tests.qwen_fixtures import GIB, QwenHandlerCase
from worker.qwen import contract as qwen_contract
from worker.qwen import deferral as qwen_deferral
from worker.qwen import generation as qwen_generation
from worker.qwen import jobfiles as qwen_jobfiles
from worker.qwen import pinning as qwen_pinning

UNSAFE_IDS = (
    "../escape",
    "..",
    ".",
    "",
    "a/b",
    "a\\b",
    "/abs",
    ".hidden",
    "-leading-dash",
    "x" * 129,
    "id\n",
    "nul\x00byte",
)
SAFE_IDS = ("qwen-test-job", "0b1c2d3e4f", "job_1.retry-2", "x" * 128)


class QwenJobIdValidatorTests(unittest.TestCase):
    def test_validator_accepts_only_single_safe_components(self) -> None:
        for job_id in UNSAFE_IDS:
            with self.subTest(job_id=job_id):
                self.assertFalse(qwen_jobfiles.is_safe_job_id(job_id))
        for job_id in SAFE_IDS:
            with self.subTest(job_id=job_id):
                self.assertTrue(qwen_jobfiles.is_safe_job_id(job_id))
        self.assertFalse(qwen_jobfiles.is_safe_job_id(None))


class QwenJobIdPathTests(QwenHandlerCase):
    def test_every_job_id_path_builder_refuses_an_unsafe_id(self) -> None:
        builders = (
            ("deferral", lambda job_id: qwen_deferral._record_deferral(job_id, "low-memory")),
            ("patch", qwen_jobfiles.patch_path_for_job),
            ("patch-write", lambda job_id: qwen_generation._write_patch_file(job_id, "diff\n")),
        )
        for name, build in builders:
            for job_id in ("../escape", "..", "a/b"):
                with (
                    self.subTest(builder=name, job_id=job_id),
                    self.assertRaises(qwen_contract.QwenGuardError) as ctx,
                ):
                    build(job_id)
                self.assertEqual(str(ctx.exception), qwen_contract.INVALID_JOB_ID_OUTCOME)
        self.assertEqual(sorted(p.name for p in Path(self.tmpdir).iterdir() if p.is_file()), [])

    def test_clearing_deferral_state_never_deletes_outside_the_state_dir(self) -> None:
        victim = Path(self.tmpdir) / "victim.json"
        victim.write_text("{}", encoding="utf-8")
        self.deferral_dir.mkdir(parents=True)

        qwen_deferral._clear_deferral_state("../victim")

        self.assertTrue(victim.exists(), "an unsafe id reached unlink outside the deferral dir")

    def test_deferral_cleanup_failure_masks_a_credential_shaped_job_id(self) -> None:
        """A valid job id can look like a token; the cleanup warning must mask it."""
        job_id = "ghp_" + "a1b2c3d4e5" * 4  # nosec B105 - fake token-shaped id planted to prove masking
        self.assertTrue(qwen_jobfiles.is_safe_job_id(job_id))
        self.deferral_dir.mkdir(parents=True)

        with (
            mock.patch("pathlib.Path.unlink", side_effect=OSError(f"cannot remove {job_id}.json")),
            self.assertLogs("worker.qwen", level="WARNING") as logs,
        ):
            qwen_deferral._clear_deferral_state(job_id)

        joined = "\n".join(logs.output)
        self.assertNotIn(job_id, joined)
        self.assertNotIn("Traceback", joined)

    def test_symlink_at_the_job_file_name_is_refused(self) -> None:
        """Defence in depth: even a safe id may not write through a planted symlink."""
        outside = Path(self.tmpdir) / "outside.json"
        self.deferral_dir.mkdir(parents=True)
        os.symlink(outside, self.deferral_dir / "planted.json")

        with self.assertRaises(qwen_contract.QwenGuardError):
            qwen_deferral._record_deferral("planted", "low-memory")

        self.assertFalse(outside.exists())


class QwenNoFollowReadTests(QwenHandlerCase):
    """job_scoped_path refuses a name that is already a symlink, but a link
    planted after that check must not be followed by the read either. Each
    test hands the reader a symlink directly, as if the check had passed."""

    def _link_to(self, target_name: str, content: str) -> Path:
        target = Path(self.tmpdir) / target_name
        target.write_text(content, encoding="utf-8")
        link = Path(self.tmpdir) / f"{target_name}.link"
        os.symlink(target, link)
        return link

    def test_deferral_state_read_does_not_follow_a_symlink(self) -> None:
        link = self._link_to("other-job.json", '{"count": 99, "reasons": {"qwen-busy": 99}}')

        with mock.patch.object(qwen_deferral, "_deferral_path", return_value=link):
            self.assertEqual(qwen_deferral._load_deferral_state("some-job"), {})

    def test_recorded_digest_read_does_not_follow_a_symlink(self) -> None:
        link = self._link_to("planted_digest.json", '{"qwen2.5-coder:14b": "sha256:planted"}')

        with (
            mock.patch.object(qwen_pinning, "recorded_digest_path", return_value=link),
            self.assertLogs("worker.qwen", level="WARNING"),
        ):
            self.assertIsNone(qwen_pinning._load_recorded_digest("qwen2.5-coder:14b"))

    def test_valid_json_that_is_not_an_object_reads_as_empty(self) -> None:
        """A corrupt side-channel must not raise TypeError out of dict()."""
        target = Path(self.tmpdir) / "corrupt.json"
        for content in ("null", "[]", "[1, 2]", "42", '"text"', "true"):
            with self.subTest(content=content):
                target.write_text(content, encoding="utf-8")
                with mock.patch.object(qwen_deferral, "_deferral_path", return_value=target):
                    self.assertEqual(qwen_deferral._load_deferral_state("some-job"), {})

    def test_regular_files_still_read(self) -> None:
        target = Path(self.tmpdir) / "real.json"
        target.write_text('{"count": 3}', encoding="utf-8")

        with mock.patch.object(qwen_deferral, "_deferral_path", return_value=target):
            self.assertEqual(qwen_deferral._load_deferral_state("some-job"), {"count": 3})


class QwenSameDirSymlinkTests(QwenHandlerCase):
    """job-a's file name planted as a symlink to job-b's file in the SAME
    directory resolves inside the dir, so a resolved-parent check admits it.
    Every job-scoped write must refuse it and leave job-b's file untouched."""

    OLD_MTIME_NS = 1_000_000_000 * 1_000_000_000

    def _plant(self, directory: Path, suffix: str) -> tuple[Path, Path, bytes]:
        directory.mkdir(parents=True, exist_ok=True)
        victim = directory / f"job-b{suffix}"
        content = b'{"count": 1, "reasons": {"low-disk": 1}, "first_deferred_at": 1.0}'
        victim.write_bytes(content)
        os.utime(victim, ns=(self.OLD_MTIME_NS, self.OLD_MTIME_NS))
        link = directory / f"job-a{suffix}"
        os.symlink(victim.name, link)  # relative: resolves to a sibling in the same dir
        return link, victim, content

    def _assert_untouched(self, victim: Path, content: bytes) -> None:
        self.assertEqual(
            victim.read_bytes(), content, "job-b's file was written through job-a's link"
        )
        self.assertEqual(victim.stat().st_mtime_ns, self.OLD_MTIME_NS)

    def test_deferral_write_through_a_same_dir_link_is_refused(self) -> None:
        link, victim, content = self._plant(self.deferral_dir, ".json")

        with self.assertRaises(qwen_contract.QwenGuardError) as ctx:
            qwen_deferral._record_deferral("job-a", "low-memory")

        self.assertEqual(str(ctx.exception), qwen_contract.INVALID_JOB_ID_OUTCOME)
        self._assert_untouched(victim, content)
        self.assertTrue(link.is_symlink())

    def test_patch_write_through_a_same_dir_link_is_refused(self) -> None:
        link, victim, content = self._plant(self.patch_dir, ".patch")

        with self.assertRaises(qwen_contract.QwenGuardError) as ctx:
            qwen_generation._write_patch_file("job-a", "diff\n")

        self.assertEqual(str(ctx.exception), qwen_contract.INVALID_JOB_ID_OUTCOME)
        self._assert_untouched(victim, content)
        self.assertTrue(link.is_symlink())

    def test_handler_refuses_and_clearing_removes_only_the_link(self) -> None:
        """End to end: a deferral under a planted link is terminal, and the
        terminal-exit cleanup unlinks the link itself, never its target."""
        link, victim, content = self._plant(self.deferral_dir, ".json")

        with mock.patch("worker.qwen.guards._available_memory_bytes", return_value=GIB):
            ok, out = self.run_handler(id="job-a")

        self.assertEqual((ok, out), (False, qwen_contract.INVALID_JOB_ID_OUTCOME))
        self._assert_untouched(victim, content)
        self.assertFalse(os.path.lexists(link), "the planted link was left in place")

    def test_successful_job_refuses_a_patch_link(self) -> None:
        _, victim, content = self._plant(self.patch_dir, ".patch")

        ok, out = self.run_handler(id="job-a")

        self.assertEqual((ok, out), (False, qwen_contract.INVALID_JOB_ID_OUTCOME))
        self._assert_untouched(victim, content)

    def test_link_planted_after_the_check_is_replaced_not_followed(self) -> None:
        """The check-to-write race: the atomic write renames over the name,
        so a link that appears after job_scoped_path ran is swapped out for a
        regular file and its target is never opened."""
        link, victim, content = self._plant(self.deferral_dir, ".json")

        qwen_jobfiles._write_job_file(link, '{"count": 1}')

        self._assert_untouched(victim, content)
        self.assertFalse(link.is_symlink())
        self.assertEqual(link.read_text(encoding="utf-8"), '{"count": 1}')
        self.assertEqual(
            sorted(p.name for p in self.deferral_dir.iterdir()), ["job-a.json", "job-b.json"]
        )

    def test_job_file_is_0600_new_or_existing(self) -> None:
        path = self.deferral_dir / "job-mode.json"
        qwen_jobfiles._write_job_file(path, "{}")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        path.chmod(0o644)
        qwen_jobfiles._write_job_file(path, '{"n": 2}')
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.read_text(encoding="utf-8"), '{"n": 2}')


class QwenJobIdHandlerTests(QwenHandlerCase):
    def test_unsafe_job_id_is_terminal_before_any_path_is_built(self) -> None:
        """Low memory would otherwise record a deferral under ../escape.json."""
        escaped = Path(self.tmpdir) / "escape.json"
        for job_id in UNSAFE_IDS:
            with self.subTest(job_id=job_id):
                with mock.patch("worker.qwen.guards._available_memory_bytes", return_value=GIB):
                    ok, out = self.run_handler(id=job_id)
                self.assertEqual((ok, out), (False, qwen_contract.INVALID_JOB_ID_OUTCOME))
        self.assertFalse(escaped.exists())
        self.assertFalse(self.deferral_dir.exists())
        self.assertEqual(self.patch_files(), [])
        self.assertEqual(self.generate_requests(), [])

    def test_safe_job_id_still_succeeds(self) -> None:
        ok, result = self.run_handler(id="job_1.retry-2")

        self.assertTrue(ok)
        self.assertEqual(Path(str(self.as_dict(result)["patch_path"])).name, "job_1.retry-2.patch")


if __name__ == "__main__":
    unittest.main()
