"""Tests for core.fileutil."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from core.cli_errors import CLIError
from core.fileutil import (
    NoClobberRaceLost,
    SymlinkDestinationError,
    atomic_copy,
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    file_sha256,
    load_json_object,
    load_json_or_exit,
    publish_once,
    safe_basename,
    safe_load_json,
    write_once,
)


class TestAtomicWriteJson(unittest.TestCase):
    def test_creates_file_with_correct_content(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "out.json"
            atomic_write_json(p, {"key": "val"})
            self.assertEqual(json.loads(p.read_text()), {"key": "val"})

    def test_creates_parent_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a" / "b" / "out.json"
            atomic_write_json(p, [1, 2, 3])
            self.assertTrue(p.exists())
            self.assertEqual(json.loads(p.read_text()), [1, 2, 3])

    def test_overwrites_existing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "out.json"
            atomic_write_json(p, {"v": 1})
            atomic_write_json(p, {"v": 2})
            self.assertEqual(json.loads(p.read_text())["v"], 2)

    def test_no_tmp_file_left_on_success(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "out.json"
            atomic_write_json(p, {})
            tmp_files = list(Path(td).glob("*.tmp"))
            self.assertEqual(tmp_files, [])

    def test_respects_indent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "out.json"
            atomic_write_json(p, {"a": 1}, indent=4)
            text = p.read_text()
            self.assertIn("    ", text)

    def test_no_tmp_file_left_on_serialization_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "out.json"
            with self.assertRaises(TypeError):
                atomic_write_json(p, {"bad": object()})
            self.assertEqual(list(Path(td).glob("*.tmp")), [])


class TestAtomicWriteJsonMode(unittest.TestCase):
    """atomic_write_json output is 0600 whether the file is new or pre-existing."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_new_file_is_0600(self) -> None:
        p = self.dir / "token.json"
        atomic_write_json(p, {"t": 1})
        self.assertEqual(p.stat().st_mode & 0o777, 0o600)

    def test_existing_world_readable_file_is_narrowed_to_0600(self) -> None:
        p = self.dir / "token.json"
        p.write_text("{}")
        p.chmod(0o644)
        atomic_write_json(p, {"t": 2})
        self.assertEqual(p.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(p.read_text()), {"t": 2})

    def test_output_matches_json_dumps(self) -> None:
        p = self.dir / "out.json"
        data = {"café": [1, None]}
        atomic_write_json(p, data, indent=None)
        self.assertEqual(p.read_text(encoding="utf-8"), json.dumps(data, ensure_ascii=False))


class TestAtomicWriteBytesOptions(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_keep_existing_mode_false_narrows_existing_file(self) -> None:
        p = self.dir / "f.bin"
        p.write_bytes(b"old")
        p.chmod(0o644)
        atomic_write_bytes(p, b"new", new_file_mode=0o600, keep_existing_mode=False)
        self.assertEqual(p.stat().st_mode & 0o777, 0o600)

    def test_keep_existing_mode_default_preserves_existing_file(self) -> None:
        p = self.dir / "f.bin"
        p.write_bytes(b"old")
        p.chmod(0o644)
        atomic_write_bytes(p, b"new", new_file_mode=0o600)
        self.assertEqual(p.stat().st_mode & 0o777, 0o644)

    def test_fsync_true_syncs_before_replace(self) -> None:
        p = self.dir / "f.bin"
        with unittest.mock.patch("core.fileutil.os.fsync") as fsync:
            atomic_write_bytes(p, b"data", fsync=True)
        fsync.assert_called_once()
        self.assertEqual(p.read_bytes(), b"data")

    def test_fsync_default_does_not_sync(self) -> None:
        p = self.dir / "f.bin"
        with unittest.mock.patch("core.fileutil.os.fsync") as fsync:
            atomic_write_bytes(p, b"data")
        fsync.assert_not_called()


class TestLoadJsonObject(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def _file(self, text: str) -> Path:
        p = self.dir / "f.json"
        p.write_text(text, encoding="utf-8")
        return p

    def test_object_is_returned(self) -> None:
        self.assertEqual(load_json_object(self._file('{"a": 1}')), {"a": 1})

    def test_empty_object_is_returned_not_none(self) -> None:
        self.assertEqual(load_json_object(self._file("{}")), {})

    def test_non_object_json_is_none(self) -> None:
        for text in ("null", "[]", "[1, 2]", '"s"', "3"):
            with self.subTest(text=text):
                self.assertIsNone(load_json_object(self._file(text)))

    def test_garbage_is_none(self) -> None:
        self.assertIsNone(load_json_object(self._file("{not json")))

    def test_missing_is_none(self) -> None:
        self.assertIsNone(load_json_object(self.dir / "absent.json"))


class TestWriteOnce(unittest.TestCase):
    def test_creates_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "new.txt"
            write_once(p, "hello")
            self.assertEqual(p.read_bytes(), b"hello")

    def test_accepts_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bytes.bin"
            write_once(p, b"\x00\x01")
            self.assertEqual(p.read_bytes(), b"\x00\x01")

    def test_raises_file_exists_error_on_second_call(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "once.txt"
            write_once(p, "first")
            with self.assertRaises(FileExistsError):
                write_once(p, "second")

    def test_original_content_unchanged_after_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "once.txt"
            write_once(p, "first")
            with self.assertRaises(FileExistsError):
                write_once(p, "second")
            self.assertEqual(p.read_bytes(), b"first")

    def test_short_os_write_still_produces_full_file(self) -> None:
        real_write = os.write
        calls: list[int] = []

        def short_write(fd: int, data) -> int:
            calls.append(len(data))
            return real_write(fd, bytes(data[:3]))  # write at most 3 bytes per call

        payload = b"0123456789"
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "big.bin"
            with unittest.mock.patch("core.fileutil.os.write", side_effect=short_write):
                write_once(p, payload)
            self.assertEqual(p.read_bytes(), payload)
        # 10 bytes at 3 per call -> 4 calls; a single-write implementation would make 1
        self.assertEqual(len(calls), 4)

    def test_file_mode_is_owner_only(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "mode.txt"
            write_once(p, "x")
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)


class TestPublishOnce(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()

    def names(self) -> list[str]:
        return sorted(q.name for q in self.dir.iterdir())

    def test_writes_text_bytes_and_stream_with_mode_0600(self) -> None:
        old = os.umask(0o022)
        try:
            publish_once(self.dir / "t", "text")
            publish_once(self.dir / "b", b"\x00\x01")
            with open(self.dir / "t", "rb") as src:
                publish_once(self.dir / "s", src)
        finally:
            os.umask(old)
        self.assertEqual((self.dir / "t").read_text(), "text")
        self.assertEqual((self.dir / "b").read_bytes(), b"\x00\x01")
        self.assertEqual((self.dir / "s").read_bytes(), b"text")
        self.assertEqual((self.dir / "s").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.names(), ["b", "s", "t"])

    def test_existing_file_is_never_replaced_and_no_temp_is_left(self) -> None:
        (self.dir / "f").write_text("first")
        with self.assertRaises(FileExistsError):
            publish_once(self.dir / "f", "second")
        self.assertEqual((self.dir / "f").read_text(), "first")
        self.assertEqual(self.names(), ["f"])

    def test_existing_symlink_destination_is_not_followed(self) -> None:
        victim = self.dir / "victim"
        victim.write_text("precious")
        os.symlink(victim, self.dir / "link")
        with self.assertRaises(FileExistsError):
            publish_once(self.dir / "link", "x")
        self.assertEqual(victim.read_text(), "precious")

    def test_write_failure_leaves_no_partial_file(self) -> None:
        with unittest.mock.patch("core.fileutil.os.write", side_effect=OSError(28, "full")):
            with self.assertRaises(OSError):
                publish_once(self.dir / "f", "data")
        self.assertEqual(self.names(), [])

    def test_stream_is_read_in_bounded_chunks(self) -> None:
        src = self.dir / "src"
        src.write_bytes(b"q" * 2500)
        with unittest.mock.patch("core.fileutil._COPY_CHUNK", 1000):
            with open(src, "rb") as handle:
                publish_once(self.dir / "dst", handle)
        self.assertEqual((self.dir / "dst").read_bytes(), b"q" * 2500)

    def test_dir_fd_publishes_inside_the_pinned_directory(self) -> None:
        fd = os.open(self.dir, os.O_RDONLY | os.O_DIRECTORY)
        try:
            publish_once("pinned", "data", dir_fd=fd)
            with self.assertRaises(FileExistsError):
                publish_once("pinned", "again", dir_fd=fd)
        finally:
            os.close(fd)
        self.assertEqual((self.dir / "pinned").read_text(), "data")
        self.assertEqual(self.names(), ["pinned"])


class TestPublishOnceWithoutHardLinks(unittest.TestCase):
    """publish_once on a filesystem whose link(2) fails (exFAT/FAT, some SMB mounts)."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()

    def names(self) -> list[str]:
        return sorted(q.name for q in self.dir.iterdir())

    def _no_links(self, code: int = errno.EPERM):
        return unittest.mock.patch("core.fileutil.os.link", side_effect=OSError(code, "no links"))

    def test_creates_file_via_rename_for_each_unsupported_errno(self) -> None:
        # ENOTSUP == EOPNOTSUPP on Linux; dedupe so each target name is fresh.
        codes = (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS, errno.EXDEV)
        for code in dict.fromkeys(codes):
            with self.subTest(errno=errno.errorcode[code]):
                target = self.dir / f"f{code}"
                with self._no_links(code):
                    publish_once(target, "data")
                self.assertEqual(target.read_text(), "data")
                self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertFalse([n for n in self.names() if n.startswith(".publish-")])

    def test_dir_fd_and_stream_work_without_links(self) -> None:
        src = self.dir / "src"
        src.write_bytes(b"z" * 2500)
        fd = os.open(self.dir, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with self._no_links(), unittest.mock.patch("core.fileutil._COPY_CHUNK", 1000):
                with open(src, "rb") as handle:
                    publish_once("pinned", handle, dir_fd=fd)
        finally:
            os.close(fd)
        self.assertEqual((self.dir / "pinned").read_bytes(), b"z" * 2500)

    def test_existing_file_is_refused_not_replaced(self) -> None:
        (self.dir / "f").write_text("first")
        with self._no_links(), self.assertRaises(FileExistsError):
            publish_once(self.dir / "f", "second")
        self.assertEqual((self.dir / "f").read_text(), "first")
        self.assertEqual(self.names(), ["f"])

    def test_existing_symlink_is_refused_even_when_dangling(self) -> None:
        os.symlink(self.dir / "nowhere", self.dir / "link")
        with self._no_links(), self.assertRaises(FileExistsError):
            publish_once(self.dir / "link", "x")
        self.assertFalse((self.dir / "nowhere").exists())
        self.assertEqual(self.names(), ["link"])

    def test_other_link_errors_still_raise_and_leave_nothing(self) -> None:
        for code in (errno.EIO, errno.EACCES, errno.ENOSPC):
            with self.subTest(errno=errno.errorcode[code]):
                with self._no_links(code), self.assertRaises(OSError) as ctx:
                    publish_once(self.dir / "f", "data")
                self.assertEqual(ctx.exception.errno, code)
        self.assertEqual(self.names(), [])

    def test_rival_landing_after_the_rename_is_reported(self) -> None:
        real_replace = os.replace

        def rival_after(
            src: str, dst: str, *, src_dir_fd: int | None, dst_dir_fd: int | None
        ) -> None:
            real_replace(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
            Path(dst).write_text("rival")

        with (
            self._no_links(),
            unittest.mock.patch("core.fileutil.os.replace", rival_after),
            self.assertRaises(NoClobberRaceLost),
        ):
            publish_once(self.dir / "f", "mine")
        self.assertEqual(self.names(), ["f"])

    def test_fifo_swapped_in_after_the_rename_is_reported_not_hung(self) -> None:
        real_replace = os.replace

        def fifo_after(
            src: str, dst: str, *, src_dir_fd: int | None, dst_dir_fd: int | None
        ) -> None:
            real_replace(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
            os.unlink(dst)
            os.mkfifo(dst)

        real_open, real_close = os.open, os.close
        opened: list[tuple[int, int]] = []
        closed: list[int] = []

        def spy_open(path: str, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if flags & os.O_NONBLOCK:
                # fd numbers are reused: only closes after this open count.
                opened.append((fd, len(closed)))
            return fd

        def spy_close(fd: int) -> None:
            closed.append(fd)
            real_close(fd)

        with (
            self._no_links(),
            unittest.mock.patch("core.fileutil.os.replace", fifo_after),
            unittest.mock.patch("core.fileutil.os.open", spy_open),
            unittest.mock.patch("core.fileutil.os.close", spy_close),
            self.assertRaises(NoClobberRaceLost),
        ):
            publish_once(self.dir / "f", "mine")
        self.assertEqual(self.names(), ["f"])
        self.assertEqual(len(opened), 1)
        fifo_fd, closes_before = opened[0]
        self.assertIn(fifo_fd, closed[closes_before:])


class TestSafeBasename(unittest.TestCase):
    def test_strips_unix_path_separators(self) -> None:
        self.assertEqual(safe_basename("some/path/file.pdf"), "file.pdf")

    def test_strips_windows_path_separators(self) -> None:
        self.assertEqual(safe_basename("some\\path\\file.pdf"), "file.pdf")

    def test_passthrough_plain_filename(self) -> None:
        self.assertEqual(safe_basename("report.pdf"), "report.pdf")

    def test_path_traversal_attempt(self) -> None:
        self.assertEqual(safe_basename("../../etc/passwd"), "passwd")

    def test_dotdot_falls_back_to_placeholder(self) -> None:
        self.assertEqual(safe_basename(".."), "attachment")

    def test_single_dot_falls_back_to_placeholder(self) -> None:
        self.assertEqual(safe_basename("."), "attachment")

    def test_empty_falls_back_to_placeholder(self) -> None:
        self.assertEqual(safe_basename(""), "attachment")

    def test_trailing_separator_falls_back_to_placeholder(self) -> None:
        self.assertEqual(safe_basename("foo/"), "attachment")

    def test_whitespace_only_falls_back_to_placeholder(self) -> None:
        self.assertEqual(safe_basename("   "), "attachment")

    def test_custom_fallback_used_for_degenerate_names(self) -> None:
        self.assertEqual(safe_basename("..", fallback="attachment-7"), "attachment-7")
        self.assertEqual(safe_basename("dir/", fallback="x"), "x")

    def test_custom_fallback_ignored_for_valid_name(self) -> None:
        self.assertEqual(safe_basename("a/b.txt", fallback="x"), "b.txt")


class TestSafeLoadJson(unittest.TestCase):
    def test_returns_data_on_success(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "data.json"
            p.write_text('{"x": 42}', encoding="utf-8")
            result = safe_load_json(p)
            self.assertEqual(result["x"], 42)

    def test_returns_none_default_on_missing_file(self) -> None:
        result = safe_load_json("/nonexistent/path/file.json")
        self.assertIsNone(result)

    def test_returns_custom_default_on_missing_file(self) -> None:
        result = safe_load_json("/nonexistent/path/file.json", default={})
        self.assertEqual(result, {})

    def test_returns_default_on_bad_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.json"
            p.write_text("not json {{", encoding="utf-8")
            result = safe_load_json(p, default="fallback")
            self.assertEqual(result, "fallback")

    def test_returns_list_data(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "list.json"
            p.write_text("[1, 2, 3]", encoding="utf-8")
            result = safe_load_json(p)
            self.assertEqual(result, [1, 2, 3])


class TestLoadJsonOrExit(unittest.TestCase):
    def test_returns_data_on_success(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cfg.json"
            p.write_text('{"ok": true}', encoding="utf-8")
            result = load_json_or_exit(p)
            self.assertTrue(result["ok"])

    def test_exits_on_missing_file(self) -> None:
        with self.assertRaises(CLIError) as cm:
            load_json_or_exit("/nonexistent/missing.json")
        self.assertIn("missing.json", str(cm.exception))

    def test_exits_on_invalid_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.json"
            p.write_text("{bad json", encoding="utf-8")
            with self.assertRaises(CLIError) as cm:
                load_json_or_exit(p)
        self.assertIn("bad.json", str(cm.exception))

    def test_exit_message_mentions_path(self) -> None:
        with self.assertRaises(CLIError) as cm:
            load_json_or_exit("/no/such/file.json")
        self.assertIn("file.json", str(cm.exception))


class TestAtomicWriteText(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def _leftovers(self):
        return [p.name for p in self.dir.iterdir() if p.name.endswith(".tmp")]

    def test_creates_parent_dirs_and_writes_utf8(self):
        target = self.dir / "a" / "b.txt"
        atomic_write_text(target, "caf\u00e9\n")
        self.assertEqual(target.read_text(encoding="utf-8"), "caf\u00e9\n")

    def test_new_file_mode_respects_requested_bits(self):
        target = self.dir / "secret.md"
        atomic_write_text(target, "x", new_file_mode=0o600)
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_overwrite_preserves_existing_mode(self):
        target = self.dir / "keep.txt"
        target.write_text("old")
        target.chmod(0o640)
        atomic_write_text(target, "new", new_file_mode=0o600)
        self.assertEqual(target.read_text(), "new")
        self.assertEqual(target.stat().st_mode & 0o777, 0o640)

    def test_symlink_replaced_not_written_through(self):
        real = self.dir / "real.txt"
        real.write_text("untouched")
        link = self.dir / "link.txt"
        link.symlink_to(real)
        atomic_write_text(link, "replaced")
        self.assertFalse(link.is_symlink())
        self.assertEqual(link.read_text(), "replaced")
        self.assertEqual(real.read_text(), "untouched")

    def test_symlink_refused_when_requested(self):
        real = self.dir / "real.txt"
        real.write_text("untouched")
        link = self.dir / "link.txt"
        link.symlink_to(real)
        with self.assertRaises(SymlinkDestinationError):
            atomic_write_text(link, "nope", refuse_symlink=True)
        self.assertTrue(link.is_symlink())
        self.assertEqual(real.read_text(), "untouched")

    def test_directory_destination_rejected(self):
        target = self.dir / "adir"
        target.mkdir()
        with self.assertRaises(IsADirectoryError):
            atomic_write_text(target, "x")
        self.assertEqual(self._leftovers(), [])

    def test_failed_write_removes_temp_and_keeps_old_content(self):
        target = self.dir / "t.txt"
        target.write_text("old")
        with self.assertRaises(UnicodeEncodeError):
            atomic_write_text(target, "\ud800")  # lone surrogate cannot encode
        self.assertEqual(target.read_text(), "old")
        self.assertEqual(self._leftovers(), [])


class TestAtomicBytesAndCopy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_write_bytes_roundtrip(self):
        target = self.dir / "sub" / "b.bin"
        atomic_write_bytes(target, b"\x00\xff")
        self.assertEqual(target.read_bytes(), b"\x00\xff")

    def test_copy_preserves_destination_mode(self):
        src = self.dir / "src.md"
        src.write_text("new")
        dest = self.dir / "dest.md"
        dest.write_text("old")
        dest.chmod(0o644)
        atomic_copy(src, dest)
        self.assertEqual(dest.read_text(), "new")
        self.assertEqual(dest.stat().st_mode & 0o777, 0o644)

    def test_copy_new_file_is_not_0600(self):
        src = self.dir / "src.md"
        src.write_text("x")
        dest = self.dir / "dest.md"
        atomic_copy(src, dest)
        mask = os.umask(0)
        os.umask(mask)
        self.assertEqual(dest.stat().st_mode & 0o777, 0o666 & ~mask)

    def test_copy_failure_removes_temp_file(self):
        src = self.dir / "src.md"
        src.write_text("x")
        dest = self.dir / "dest.md"
        with unittest.mock.patch("core.fileutil.os.replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                atomic_copy(src, dest)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["src.md"])

    def test_file_sha256(self):
        f = self.dir / "f"
        f.write_bytes(b"abc")
        self.assertEqual(
            file_sha256(f),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
        )

    def test_file_sha256_multi_chunk_matches_hashlib(self):
        f = self.dir / "big"
        data = bytes(range(256)) * 600  # 153,600 bytes: more than two 64 KiB chunks
        f.write_bytes(data)
        self.assertGreater(len(data), 2 * 65536)
        self.assertEqual(file_sha256(f), hashlib.sha256(data).hexdigest())


class TestAtomicWriteBytesFailures(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_replace_failure_removes_temp_and_keeps_old_content(self) -> None:
        p = self.dir / "f.bin"
        p.write_bytes(b"old")
        with unittest.mock.patch("core.fileutil.os.replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                atomic_write_bytes(p, b"new")
        self.assertEqual(p.read_bytes(), b"old")
        self.assertEqual([q.name for q in self.dir.iterdir()], ["f.bin"])

    def test_fsync_failure_removes_temp_and_leaves_target_absent(self) -> None:
        p = self.dir / "f.bin"
        with unittest.mock.patch("core.fileutil.os.fsync", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                atomic_write_bytes(p, b"data", fsync=True)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_empty_data_writes_empty_file(self) -> None:
        p = self.dir / "empty.bin"
        atomic_write_bytes(p, b"")
        self.assertEqual(p.read_bytes(), b"")


class TestFileSha256Edges(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_empty_file_hashes_to_empty_digest(self) -> None:
        f = self.dir / "empty"
        f.write_bytes(b"")
        self.assertEqual(file_sha256(f), hashlib.sha256(b"").hexdigest())


if __name__ == "__main__":
    unittest.main()
