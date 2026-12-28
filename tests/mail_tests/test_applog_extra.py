"""Additional coverage tests for mail/applog.py.

Covers branches and paths not hit by tests/mail/test_applog.py:
- AppLogger.__init__ with a flat filename (no directory component)
- AppLogger._write exception silencing (lines 27-28)
- AppLogger.start with no argv
- AppLogger.end with no duration_ms and no error
- AppLogger.info and AppLogger.error full record contents
"""

from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

from mail.applog import AppLogger
from tests.fixtures import TempDirMixin


class _AppLoggerTestBase(TempDirMixin, unittest.TestCase):
    """Shared setUp: build an AppLogger writing to a scratch app.log."""

    def setUp(self):
        super().setUp()
        self.log_path = os.path.join(self.tmpdir, "app.log")
        self.logger = AppLogger(self.log_path)


class AppLoggerInitNoDirTests(TempDirMixin, unittest.TestCase):
    """__init__ with a flat filename — dirname() returns '' so makedirs is skipped."""

    def setUp(self):
        super().setUp()
        self._orig_dir = os.getcwd()
        os.chdir(self.tmpdir)

    def tearDown(self):
        os.chdir(self._orig_dir)
        super().tearDown()

    def test_init_no_directory_component(self):
        # os.path.dirname("app.log") == "" — the `if d:` branch must not call makedirs
        with patch("mail.applog.os.makedirs") as mock_makedirs:
            logger = AppLogger("app.log")
        self.assertEqual(logger.path, "app.log")
        mock_makedirs.assert_not_called()


class AppLoggerInitNestedDirTests(TempDirMixin, unittest.TestCase):
    """__init__ with a directory component creates missing parents."""

    def test_init_creates_missing_nested_dir_and_tolerates_existing(self):
        nested = os.path.join(self.tmpdir, "a", "b")
        self.assertFalse(os.path.isdir(nested))
        logger = AppLogger(os.path.join(nested, "app.log"))
        self.assertTrue(os.path.isdir(nested))
        # Second construction over the existing dir must not raise (exist_ok=True)
        AppLogger(os.path.join(nested, "app.log"))
        sid = logger.start("cmd")
        with open(os.path.join(nested, "app.log"), encoding="utf-8") as fh:
            self.assertEqual(json.loads(fh.readline())["session_id"], sid)


class AppLoggerWriteExceptionTests(_AppLoggerTestBase):
    """_write must swallow exceptions silently (lines 27-28)."""

    def test_write_exception_is_silenced(self):
        # Patch open() inside applog to raise so the except branch is exercised
        with patch("builtins.open", side_effect=OSError("disk full")):
            # Must not raise; logging must never crash the app
            try:
                self.logger._write({"event": "test"})
            except OSError:
                self.fail("_write raised an exception instead of silencing it")


class AppLoggerStartTests(_AppLoggerTestBase):
    """start() with and without argv."""

    def _read_records(self):
        with open(self.log_path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def test_start_no_argv_writes_none(self):
        sid = self.logger.start("mycmd")
        rec = self._read_records()[0]
        self.assertEqual(rec["event"], "start")
        self.assertEqual(rec["cmd"], "mycmd")
        self.assertIsNone(rec["argv"])
        self.assertEqual(rec["session_id"], sid)
        self.assertIn("ts", rec)
        self.assertIn("pid", rec)

    def test_start_with_argv(self):
        sid = self.logger.start("mycmd", argv=["--dry-run"])
        rec = self._read_records()[0]
        self.assertEqual(rec["argv"], ["--dry-run"])
        self.assertEqual(rec["session_id"], sid)

    def test_start_returns_unique_ids(self):
        sid1 = self.logger.start("cmd")
        sid2 = self.logger.start("cmd")
        self.assertNotEqual(sid1, sid2)


class AppLoggerEndTests(_AppLoggerTestBase):
    """end() optional fields: duration_ms and error."""

    def _read_records(self):
        with open(self.log_path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def test_end_default_status_no_duration_no_error(self):
        sid = self.logger.start("cmd")
        self.logger.end(sid)
        rec = self._read_records()[1]
        self.assertEqual(rec["event"], "end")
        self.assertEqual(rec["status"], "ok")
        self.assertNotIn("duration_ms", rec)
        self.assertNotIn("error", rec)

    def test_end_with_duration_ms_cast_to_int(self):
        sid = self.logger.start("cmd")
        self.logger.end(sid, duration_ms=99.9)
        rec = self._read_records()[1]
        self.assertEqual(rec["duration_ms"], 99)

    def test_end_with_error_string(self):
        sid = self.logger.start("cmd")
        self.logger.end(sid, status="error", error="boom")
        rec = self._read_records()[1]
        self.assertEqual(rec["status"], "error")
        self.assertEqual(rec["error"], "boom")

    def test_end_error_none_not_included(self):
        # error=None (default) must not add the key
        sid = self.logger.start("cmd")
        self.logger.end(sid, status="ok", error=None)
        rec = self._read_records()[1]
        self.assertNotIn("error", rec)

    def test_end_zero_duration_kept_and_empty_error_omitted(self):
        # duration_ms=0 is not None so it is recorded; error="" is falsy so it is dropped
        sid = self.logger.start("cmd")
        self.logger.end(sid, duration_ms=0, error="")
        self.logger.end(sid, duration_ms=0, error="boom")
        _, empty_err, real_err = self._read_records()
        self.assertEqual(empty_err["duration_ms"], 0)
        self.assertNotIn("error", empty_err)
        self.assertEqual(real_err["error"], "boom")


class AppLoggerInfoTests(_AppLoggerTestBase):
    """info() record structure."""

    def _read_records(self):
        with open(self.log_path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def test_info_record_fields(self):
        sid = self.logger.start("cmd")
        self.logger.info(sid, {"count": 7, "label": "inbox"})
        rec = self._read_records()[1]
        self.assertEqual(rec["event"], "info")
        self.assertEqual(rec["session_id"], sid)
        self.assertEqual(rec["data"], {"count": 7, "label": "inbox"})
        self.assertIn("ts", rec)


class AppLoggerErrorTests(_AppLoggerTestBase):
    """error() record structure with and without extra."""

    def _read_records(self):
        with open(self.log_path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def test_error_record_with_extra(self):
        sid = self.logger.start("cmd")
        self.logger.error(sid, "bad thing", extra={"code": 503})
        rec = self._read_records()[1]
        self.assertEqual(rec["event"], "error")
        self.assertEqual(rec["session_id"], sid)
        self.assertEqual(rec["message"], "bad thing")
        self.assertEqual(rec["extra"], {"code": 503})
        self.assertIn("ts", rec)

    def test_error_record_without_extra(self):
        sid = self.logger.start("cmd")
        self.logger.error(sid, "oops")
        rec = self._read_records()[1]
        self.assertEqual(rec["event"], "error")
        self.assertIsNone(rec["extra"])


if __name__ == "__main__":
    unittest.main()
