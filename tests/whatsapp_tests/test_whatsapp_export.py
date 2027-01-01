"""Tests for whatsapp.export: renderers, filenames and run_export.

Synthetic database only. Every write lands under a temp directory: either an
explicit out_dir or a patched DANCING_BEAR_DATA_HOME.
"""

from __future__ import annotations

import csv
import io
import json
import os
import stat
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

from core.cli_errors import ExitCode, NotFoundError, UsageError
from core.fileutil import NoClobberRaceLost, atomic_write_text, file_sha256, publish_once
from tests.fixtures import TempDirMixin
from tests.whatsapp_tests.fixtures import (
    SAMPLE_ALICE_ID,
    SAMPLE_ALICE_NAME,
    SAMPLE_NON_LATIN_ID,
    SAMPLE_NON_LATIN_NAME,
    SAMPLE_QUIET_NAME,
    build_sample_db,
)
from whatsapp import export
from whatsapp.export import (
    DEFAULT_EXPORT_LIMIT,
    EXPORT_FORMATS,
    ExportRequest,
    ExportResult,
    export_filename,
    render_csv,
    render_json,
    render_markdown,
    run_export,
)
from whatsapp.threads import ChatRef, TranscriptRow
from whatsapp.timewindow import parse_time_window

NOW = datetime(2024, 3, 1, tzinfo=UTC)
OPEN_WINDOW = parse_time_window(None, None, now=NOW)
ALICE = ChatRef(chat_id=SAMPLE_ALICE_ID, name=SAMPLE_ALICE_NAME)

ROWS = [
    TranscriptRow(message_id=1, ts="2024-01-01T10:00:00Z", sender="Alice Example", text="hello"),
    TranscriptRow(
        message_id=2, ts="2024-01-02T10:00:00Z", sender="me", text='say "hi", ok\nnext line'
    ),
]


class TestConstants(unittest.TestCase):
    def test_formats_and_default_limit(self):
        self.assertEqual(EXPORT_FORMATS, ("md", "json", "csv"))
        self.assertEqual(DEFAULT_EXPORT_LIMIT, 100000)


class TestRenderers(unittest.TestCase):
    def test_markdown_contains_chat_sender_ts_and_text(self):
        text = render_markdown(ALICE, ROWS, OPEN_WINDOW)
        for fragment in ("Alice Example", "2024-01-01T10:00:00Z", "me", "hello", "next line"):
            self.assertIn(fragment, text)
        self.assertLess(text.index("hello"), text.index("next line"))

    def test_markdown_empty_rows_still_names_chat(self):
        text = render_markdown(ALICE, [], OPEN_WINDOW)
        self.assertIn("Alice Example", text)
        self.assertNotIn("hello", text)

    def test_csv_round_trips_quotes_commas_and_newlines(self):
        reader = csv.DictReader(io.StringIO(render_csv(ROWS)))
        self.assertEqual(reader.fieldnames, ["message_id", "ts", "sender", "text"])
        parsed = list(reader)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[1]["text"], 'say "hi", ok\nnext line')
        self.assertEqual(parsed[0]["ts"], "2024-01-01T10:00:00Z")

    def test_csv_neutralizes_formula_cells(self):
        """Fails if sender-controlled text beginning with = + - @ is exported verbatim."""
        rows = [
            TranscriptRow(1, "2024-01-01T10:00:00Z", "=SUM(A1)", '=HYPERLINK("http://x")'),
            TranscriptRow(2, "2024-01-01T10:00:01Z", "+bob", "-2+3"),
            TranscriptRow(3, "2024-01-01T10:00:02Z", "@cmd", "\tTAB"),
            TranscriptRow(4, "2024-01-01T10:00:03Z", "ok", "plain = text"),
        ]
        parsed = list(csv.DictReader(io.StringIO(render_csv(rows))))
        self.assertEqual(parsed[0]["sender"], "'=SUM(A1)")
        self.assertEqual(parsed[0]["text"], '\'=HYPERLINK("http://x")')
        self.assertEqual((parsed[1]["sender"], parsed[1]["text"]), ("'+bob", "'-2+3"))
        self.assertEqual((parsed[2]["sender"], parsed[2]["text"]), ("'@cmd", "'\tTAB"))
        self.assertEqual((parsed[3]["sender"], parsed[3]["text"]), ("ok", "plain = text"))

    def test_csv_empty_is_header_only(self):
        reader = csv.DictReader(io.StringIO(render_csv([])))
        self.assertEqual(reader.fieldnames, ["message_id", "ts", "sender", "text"])
        self.assertEqual(list(reader), [])

    def test_json_rows_carry_utc_ts_and_fields(self):
        data = json.loads(render_json(ROWS))
        self.assertEqual(
            data[0],
            {
                "message_id": 1,
                "ts": "2024-01-01T10:00:00Z",
                "sender": "Alice Example",
                "text": "hello",
            },
        )
        self.assertEqual(data[1]["text"], 'say "hi", ok\nnext line')

    def test_json_empty_is_empty_list(self):
        self.assertEqual(json.loads(render_json([])), [])

    def test_json_keeps_non_ascii_text(self):
        row = TranscriptRow(message_id=3, ts="2024-01-03T00:00:00Z", sender="me", text="café 日本")
        self.assertEqual(json.loads(render_json([row]))[0]["text"], "café 日本")

    def test_json_rows_carry_exactly_the_transcript_fields(self):
        """Transcript rows have no search-row fields such as 'partner' or 'from_me'."""
        data = json.loads(render_json(ROWS))
        self.assertEqual(set(data[0]), {"message_id", "ts", "sender", "text"})
        self.assertEqual(data[0]["ts"], "2024-01-01T10:00:00Z")


class TestExportFilename(unittest.TestCase):
    def test_slug_id_and_window(self):
        window = parse_time_window("2024-01-01", "2024-02-01T00:00:00Z", now=NOW)
        self.assertEqual(
            export_filename(ALICE, window, "md"),
            "alice_example_1_20240101T000000Z_20240201T000000Z.md",
        )

    def test_open_window(self):
        self.assertEqual(export_filename(ALICE, OPEN_WINDOW, "csv"), "alice_example_1_all_all.csv")

    def test_non_latin_name_falls_back_to_chat_slug(self):
        name = export_filename(ChatRef(5, SAMPLE_NON_LATIN_NAME), OPEN_WINDOW, "json")
        self.assertEqual(name, "chat_5_all_all.json")

    def test_long_slug_truncated_but_id_keeps_names_distinct(self):
        long_name = "a" * 60
        one = export_filename(ChatRef(3, long_name), OPEN_WINDOW, "md")
        two = export_filename(ChatRef(4, long_name), OPEN_WINDOW, "md")
        self.assertEqual(one, "a" * 40 + "_3_all_all.md")
        self.assertNotEqual(one, two)

    def test_same_name_different_ids_do_not_collide(self):
        self.assertNotEqual(
            export_filename(ChatRef(1, "Same"), OPEN_WINDOW, "md"),
            export_filename(ChatRef(2, "Same"), OPEN_WINDOW, "md"),
        )

    def test_hostile_name_cannot_inject_path(self):
        name = export_filename(ChatRef(9, "../../etc/passwd"), OPEN_WINDOW, "md")
        self.assertNotIn("/", name)
        self.assertNotIn("..", name)


class ExportCase(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.db = os.path.join(self.tmpdir, "ChatStorage.sqlite")
        build_sample_db(self.db)
        self.out = os.path.join(self.tmpdir, "out")

    def request(self, **overrides) -> ExportRequest:
        fields: dict[str, Any] = {
            "chat": SAMPLE_ALICE_NAME,
            "window": OPEN_WINDOW,
            "db_path": self.db,
            "out_dir": self.out,
        }
        return ExportRequest(**{**fields, **overrides})


class TestRunExportWrites(ExportCase):
    def test_markdown_written_under_out_dir_exports(self):
        result = run_export(self.request())
        self.assertIsInstance(result, ExportResult)
        self.assertTrue(result.written)
        self.assertEqual(result.fmt, "md")
        self.assertEqual(result.messages, 3)
        self.assertFalse(result.truncated)
        self.assertEqual(result.chat_id, SAMPLE_ALICE_ID)
        self.assertEqual(result.chat, SAMPLE_ALICE_NAME)
        path = Path(result.path)
        self.assertEqual(path.parent, Path(self.out) / "exports")
        self.assertEqual(path.name, export_filename(ALICE, OPEN_WINDOW, "md"))
        body = path.read_text(encoding="utf-8")
        self.assertIn("hello from alice", body)
        self.assertEqual(result.bytes, len(body.encode("utf-8")))

    def test_json_export_has_utc_rows(self):
        result = run_export(self.request(fmt="json"))
        rows = json.loads(Path(result.path).read_text(encoding="utf-8"))
        self.assertEqual(
            [r["text"] for r in rows], ["hello from alice", "reply from me", "see you, bye"]
        )
        self.assertEqual(rows[0]["ts"], "2024-01-01T10:00:00Z")
        self.assertEqual(rows[1]["sender"], "me")

    def test_csv_export(self):
        result = run_export(self.request(fmt="csv"))
        parsed = list(csv.DictReader(io.StringIO(Path(result.path).read_text(encoding="utf-8"))))
        self.assertEqual(len(parsed), 3)
        self.assertEqual(parsed[2]["text"], "see you, bye")

    def test_window_filters_rows_both_sides(self):
        window = parse_time_window("2024-01-02", "2024-01-02", now=NOW)
        result = run_export(self.request(fmt="json", window=window))
        rows = json.loads(Path(result.path).read_text(encoding="utf-8"))
        self.assertEqual([r["text"] for r in rows], ["reply from me"])
        self.assertEqual(result.messages, 1)

    def test_window_with_no_rows_exports_empty_valid_json(self):
        window = parse_time_window("2030-01-01", None, now=NOW)
        result = run_export(self.request(fmt="json", window=window))
        self.assertEqual(json.loads(Path(result.path).read_text(encoding="utf-8")), [])
        self.assertEqual(result.messages, 0)

    def test_empty_chat_json_and_csv_are_valid(self):
        as_json = run_export(self.request(chat=SAMPLE_QUIET_NAME, fmt="json"))
        self.assertEqual(json.loads(Path(as_json.path).read_text(encoding="utf-8")), [])
        as_csv = run_export(self.request(chat=SAMPLE_QUIET_NAME, fmt="csv"))
        reader = csv.DictReader(io.StringIO(Path(as_csv.path).read_text(encoding="utf-8")))
        self.assertEqual(reader.fieldnames, ["message_id", "ts", "sender", "text"])
        self.assertEqual(list(reader), [])
        self.assertEqual(as_csv.messages, 0)

    def test_chat_resolved_by_id(self):
        result = run_export(self.request(chat=str(SAMPLE_NON_LATIN_ID), fmt="json"))
        self.assertEqual(result.chat, SAMPLE_NON_LATIN_NAME)
        self.assertEqual(Path(result.path).name, f"chat_{SAMPLE_NON_LATIN_ID}_all_all.json")

    def test_file_is_owner_only(self):
        result = run_export(self.request())
        self.assertEqual(stat.S_IMODE(os.stat(result.path).st_mode), 0o600)

    def test_source_database_unchanged(self):
        before = file_sha256(self.db)
        run_export(self.request())
        self.assertEqual(file_sha256(self.db), before)


class TestRunExportDefaultLocation(ExportCase):
    def test_default_path_is_under_data_home_not_cwd(self):
        data_home = os.path.join(self.tmpdir, "data-home")
        with patch.dict(os.environ, {"DANCING_BEAR_DATA_HOME": data_home}):
            result = run_export(self.request(out_dir=None))
        expected_dir = Path(data_home) / "whatsapp" / "exports"
        self.assertEqual(Path(result.path).parent, expected_dir)
        self.assertTrue(Path(result.path).is_file())


class TestRunExportTruncation(ExportCase):
    def test_limit_marks_truncated_and_counts_returned_rows(self):
        result = run_export(self.request(fmt="json", limit=2))
        self.assertTrue(result.truncated)
        self.assertEqual(result.messages, 2)
        self.assertEqual(len(json.loads(Path(result.path).read_text(encoding="utf-8"))), 2)

    def test_limit_equal_to_row_count_is_not_truncated(self):
        result = run_export(self.request(limit=3))
        self.assertFalse(result.truncated)
        self.assertEqual(result.messages, 3)


class TestRunExportDryRun(ExportCase):
    def test_dry_run_writes_nothing_but_reports(self):
        result = run_export(self.request(dry_run=True))
        self.assertFalse(result.written)
        self.assertEqual(result.messages, 3)
        self.assertFalse(os.path.exists(result.path))
        self.assertFalse(os.path.exists(self.out))

    def test_dry_run_with_existing_file_reports_exists_and_does_not_touch_it(self):
        real = run_export(self.request())
        before = Path(real.path).read_bytes()
        result = run_export(self.request(dry_run=True))
        self.assertTrue(result.exists)
        self.assertFalse(result.written)
        self.assertEqual(result.path, real.path)
        self.assertEqual(Path(real.path).read_bytes(), before)

    def test_dry_run_without_existing_file_reports_not_exists(self):
        self.assertFalse(run_export(self.request(dry_run=True)).exists)

    def test_real_run_on_existing_file_is_still_refused(self):
        run_export(self.request())
        with self.assertRaises(UsageError) as ctx:
            run_export(self.request())
        self.assertEqual(ctx.exception.code, ExitCode.USAGE)


class TestRunExportOverwrite(ExportCase):
    def test_existing_file_refused_and_unchanged(self):
        first = run_export(self.request())
        Path(first.path).write_text("hand edited", encoding="utf-8")
        with self.assertRaises(UsageError) as ctx:
            run_export(self.request())
        self.assertEqual(ctx.exception.code, ExitCode.USAGE)
        self.assertEqual(Path(first.path).read_text(encoding="utf-8"), "hand edited")

    def test_overwrite_replaces_file(self):
        first = run_export(self.request())
        Path(first.path).write_text("hand edited", encoding="utf-8")
        result = run_export(self.request(overwrite=True))
        self.assertTrue(result.written)
        self.assertIn("hello from alice", Path(result.path).read_text(encoding="utf-8"))

    def test_overwrite_uses_atomic_write_text_with_symlink_refusal(self):
        run_export(self.request())
        with patch.object(export, "atomic_write_text", wraps=atomic_write_text) as atomic:
            run_export(self.request(overwrite=True))
        self.assertEqual(atomic.call_count, 1)
        self.assertIs(atomic.call_args.kwargs.get("refuse_symlink"), True)

    def test_create_only_write_does_not_use_atomic_replace(self):
        with patch.object(export, "atomic_write_text") as atomic:
            run_export(self.request())
        self.assertEqual(atomic.call_count, 0)

    def test_overwrite_refuses_symlink_destination(self):
        first = run_export(self.request())
        target = Path(self.tmpdir) / "victim.txt"
        target.write_text("precious", encoding="utf-8")
        os.unlink(first.path)
        os.symlink(target, first.path)
        with self.assertRaises((OSError, UsageError)):
            run_export(self.request(overwrite=True))
        self.assertEqual(target.read_text(encoding="utf-8"), "precious")


class TestRunExportRace(ExportCase):
    def test_destination_created_after_precheck_is_not_replaced(self):
        planted: list[str] = []

        def racing_publish_once(path, data):
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text("created by someone else", encoding="utf-8")
            planted.append(str(path))
            publish_once(path, data)  # real create-only publish now sees the existing file

        with patch.object(export, "publish_once", side_effect=racing_publish_once) as mocked:
            with self.assertRaises(UsageError):
                run_export(self.request())
        self.assertEqual(mocked.call_count, 1)
        self.assertEqual(Path(planted[0]).read_text(encoding="utf-8"), "created by someone else")

    def test_no_clobber_race_lost_is_a_usage_error(self):
        with patch.object(export, "publish_once", side_effect=NoClobberRaceLost("x")):
            with self.assertRaises(UsageError) as ctx:
                run_export(self.request())
        self.assertIn("replaced concurrently", str(ctx.exception))

    def test_failed_write_leaves_no_partial_file_and_retry_succeeds(self):
        """Fails if a write error leaves a partial transcript at the final path."""
        with patch("core.fileutil.os.write", side_effect=OSError(28, "no space")):
            with self.assertRaises(OSError):
                run_export(self.request())
        leftovers = [p for p in Path(self.out).rglob("*") if p.is_file()]
        self.assertEqual(leftovers, [])
        result = run_export(self.request())
        self.assertTrue(Path(result.path).is_file())

    def test_dangling_symlink_destination_is_refused(self):
        first = run_export(self.request())
        os.unlink(first.path)
        target = Path(self.tmpdir) / "planted-target.txt"
        os.symlink(target, first.path)
        with self.assertRaises(UsageError):
            run_export(self.request())
        self.assertFalse(target.exists())


class TestRunExportErrors(ExportCase):
    def test_unknown_chat_is_not_found(self):
        with self.assertRaises(NotFoundError):
            run_export(self.request(chat="nobody here"))
        self.assertFalse(os.path.exists(self.out))

    def test_missing_database_is_not_found(self):
        with self.assertRaises(NotFoundError):
            run_export(self.request(db_path=os.path.join(self.tmpdir, "absent.sqlite")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
