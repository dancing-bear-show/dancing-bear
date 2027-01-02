"""Tests for whatsapp.attachments: media listing and copy-only extraction.

The ZWAMEDIAITEM schema is an ASSUMPTION (see the module and README); these
tests build it with the shared fixtures. Everything lives under a temp
directory, and no real media or database is touched.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

from core.cli_errors import ExitCode, NotFoundError, UsageError
from core.fileutil import NoClobberRaceLost, file_sha256
from tests.fixtures import TempDirMixin, capture_stderr, capture_stdout
from tests.whatsapp_tests.fixtures import (
    SAMPLE_ALICE_NAME,
    apple_ts,
    build_sample_db,
    create_chat_db,
    create_chat_db_with_media_missing_path_column,
    create_chat_db_without_media_size,
    insert_media,
    insert_message,
    insert_session,
)
from whatsapp import attachments
from whatsapp.attachments import (
    ALL_REFUSED_NOTE,
    ATTACHMENT_HEADERS,
    DEFAULT_ATTACHMENT_LIMIT,
    EXTRACT_HEADERS,
    MEDIA_MESSAGE_COL,
    MEDIA_PATH_COL,
    MEDIA_SIZE_COL,
    MEDIA_TABLE,
    AttachmentRow,
    AttachmentsOutcome,
    AttachmentsRequest,
    ExtractRow,
    MediaSchema,
    all_media_refused,
    detect_media_schema,
    extract_attachments,
    plan_extraction,
    resolve_extract_dir,
    resolve_media_path,
    run_attachments,
)
from whatsapp.pipeline import (
    ListAttachmentsProcessor,
    ListAttachmentsProducer,
    ListAttachmentsRequest,
)
from whatsapp.search import open_readonly
from whatsapp.timewindow import parse_time_window

NOW = datetime(2024, 3, 1, tzinfo=UTC)
OPEN_WINDOW = parse_time_window(None, None, now=NOW)

PHOTO = b"\xff\xd8photo-bytes"
DOC = b"%PDF-doc-bytes"
OUTSIDE = b"outside the media root"
SECRET = b"escaped through a symlink"

# message pk -> (ZMEDIALOCALPATH, size)
PRESENT_ID, MISSING_ID, TRAVERSAL_ID, ABSOLUTE_ID, SYMLINK_ID, NOPATH_ID, DOC_ID = (
    201,
    202,
    203,
    204,
    205,
    206,
    207,
)


class AttachmentsCase(TempDirMixin, unittest.TestCase):
    """Container dir holds the DB; its Message/ subdirectory (holding Media/) is the default media root."""

    def setUp(self) -> None:
        super().setUp()
        self.container = Path(self.tmpdir) / "container"
        self.container.mkdir()
        self.db = str(self.container / "ChatStorage.sqlite")
        self.message = self.container / "Message"
        self.media = self.message / "Media"
        (self.media / "a").mkdir(parents=True)
        (self.media / "a" / "photo.jpg").write_bytes(PHOTO)
        (self.media / "b").mkdir()
        (self.media / "b" / "doc.pdf").write_bytes(DOC)
        self.outside_file = Path(self.tmpdir) / "outside.txt"
        self.outside_file.write_bytes(OUTSIDE)
        self.outside_dir = Path(self.tmpdir) / "outside_dir"
        self.outside_dir.mkdir()
        (self.outside_dir / "secret.txt").write_bytes(SECRET)
        os.symlink(self.outside_dir, self.media / "link")
        self.extract = Path(self.tmpdir).resolve() / "extract"
        self._build_db()

    def _build_db(self) -> None:
        build_sample_db(self.db, with_media=True)
        conn = sqlite3.connect(self.db)
        try:
            rows = (
                (PRESENT_ID, "see photo", "Media/a/photo.jpg", len(PHOTO)),
                (MISSING_ID, "gone", "Media/a/gone.jpg", 5),
                (TRAVERSAL_ID, "sneaky", "../../outside.txt", 9),
                (ABSOLUTE_ID, "abs", "/nonexistent-abs/secret.jpg", 4),
                (SYMLINK_ID, "link", "Media/link/secret.txt", 3),
                (NOPATH_ID, "no path", None, None),
                (DOC_ID, None, "Media/b/doc.pdf", len(DOC)),
            )
            for offset, (pk, text, path, size) in enumerate(rows):
                insert_message(conn, pk, 1, text, offset % 2, apple_ts(2024, 1, 10 + offset, 9))
                insert_media(conn, pk, pk, path, size)
            conn.commit()
        finally:
            conn.close()

    def request(self, **overrides) -> AttachmentsRequest:
        fields: dict[str, Any] = {
            "chat": SAMPLE_ALICE_NAME,
            "window": OPEN_WINDOW,
            "db_path": self.db,
        }
        return AttachmentsRequest(**{**fields, **overrides})

    def listing(self, **overrides) -> dict[int, AttachmentRow]:
        outcome = run_attachments(self.request(**overrides))
        return {row.message_id: row for row in outcome.rows}

    def tree_snapshot(self, root: Path) -> list[str]:
        return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


class TestConstants(unittest.TestCase):
    def test_assumed_schema_names_and_headers(self):
        self.assertEqual(
            (MEDIA_TABLE, MEDIA_MESSAGE_COL, MEDIA_PATH_COL, MEDIA_SIZE_COL),
            ("ZWAMEDIAITEM", "ZMESSAGE", "ZMEDIALOCALPATH", "ZFILESIZE"),
        )
        self.assertEqual(
            ATTACHMENT_HEADERS, ["message_id", "ts", "sender", "local_path", "status", "size"]
        )
        self.assertEqual(EXTRACT_HEADERS, ["message_id", "source", "dest", "status"])
        self.assertEqual(DEFAULT_ATTACHMENT_LIMIT, 500)

    def test_headers_match_row_fields(self):
        self.assertEqual(list(AttachmentRow.__dataclass_fields__), ATTACHMENT_HEADERS)
        self.assertEqual(list(ExtractRow.__dataclass_fields__), EXTRACT_HEADERS)


class TestDetectMediaSchema(TempDirMixin, unittest.TestCase):
    def detect(self, path: str) -> MediaSchema:
        with open_readonly(path) as conn:
            return detect_media_schema(conn)

    def test_full_schema_has_size(self):
        db = os.path.join(self.tmpdir, "full.sqlite")
        create_chat_db(db, with_media=True)
        self.assertEqual(self.detect(db), MediaSchema(has_size=True))

    def test_size_column_is_optional(self):
        db = os.path.join(self.tmpdir, "nosize.sqlite")
        create_chat_db_without_media_size(db)
        self.assertEqual(self.detect(db), MediaSchema(has_size=False))

    def test_table_absent_is_usage_error_naming_the_table(self):
        db = os.path.join(self.tmpdir, "nomedia.sqlite")
        create_chat_db(db)
        with self.assertRaises(UsageError) as ctx:
            self.detect(db)
        self.assertEqual(ctx.exception.code, ExitCode.USAGE)
        self.assertIn(MEDIA_TABLE, str(ctx.exception))

    def test_required_column_missing_is_usage_error(self):
        db = os.path.join(self.tmpdir, "nopath.sqlite")
        create_chat_db_with_media_missing_path_column(db)
        with self.assertRaises(UsageError) as ctx:
            self.detect(db)
        self.assertIn(MEDIA_PATH_COL, str(ctx.exception))


class TestResolveMediaPath(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.root = Path(self.tmpdir) / "root"
        (self.root / "sub").mkdir(parents=True)
        (self.root / "sub" / "file.bin").write_bytes(b"x")
        self.outside = Path(self.tmpdir) / "outside.bin"
        self.outside.write_bytes(b"y")

    def test_present(self):
        path, status = resolve_media_path(self.root, "sub/file.bin")
        self.assertEqual(status, "present")
        self.assertEqual(path, (self.root / "sub" / "file.bin").resolve())

    def test_missing(self):
        path, status = resolve_media_path(self.root, "sub/none.bin")
        self.assertEqual(status, "missing")
        self.assertFalse(path is not None and path.exists())

    def test_parent_traversal_is_outside_root(self):
        path, status = resolve_media_path(self.root, "../outside.bin")
        self.assertEqual(status, "outside-root")
        self.assertIsNone(path)

    def test_traversal_that_stays_inside_is_present(self):
        """Counterpart of the escape case: 'sub/../sub/file.bin' normalises inside the root."""
        path, status = resolve_media_path(self.root, "sub/../sub/file.bin")
        self.assertEqual(status, "present")
        self.assertIsNotNone(path)

    def test_escaping_symlink_is_outside_root(self):
        os.symlink(self.tmpdir, self.root / "escape")
        path, status = resolve_media_path(self.root, "escape/outside.bin")
        self.assertEqual(status, "outside-root")
        self.assertIsNone(path)

    def test_nul_byte_is_outside_root_without_touching_the_filesystem(self):
        path, status = resolve_media_path(self.root, "sub/fi\x00le.bin")
        self.assertEqual(status, "outside-root")
        self.assertIsNone(path)

    def test_path_without_nul_byte_is_not_rejected_as_outside_root(self):
        """Counterpart: the same name minus the NUL byte resolves normally (missing here)."""
        path, status = resolve_media_path(self.root, "sub/file2.bin")
        self.assertEqual(status, "missing")
        self.assertIsNone(path)

    def test_overlong_component_is_outside_root_not_a_crash(self):
        path, status = resolve_media_path(self.root, "x" * 5000)
        self.assertEqual(status, "outside-root")
        self.assertIsNone(path)

    def test_symlink_loop_is_outside_root_not_a_crash(self):
        os.symlink(self.root / "loop", self.root / "loop")
        path, status = resolve_media_path(self.root, "loop/x")
        self.assertEqual(status, "outside-root")
        self.assertIsNone(path)

    def test_dangling_symlink_out_of_root_is_outside_root(self):
        os.symlink(self.outside.parent / "nonexistent-target", self.root / "dangling")
        path, status = resolve_media_path(self.root, "dangling")
        self.assertEqual(status, "outside-root")
        self.assertIsNone(path)

    def test_dangling_symlink_inside_root_is_missing(self):
        os.symlink(self.root / "nonexistent-target", self.root / "dangling-in")
        path, status = resolve_media_path(self.root, "dangling-in")
        self.assertEqual(status, "missing")
        self.assertIsNone(path)

    def test_absolute_path_is_classified_before_any_file_access(self):
        path, status = resolve_media_path(self.root, str(self.outside))
        self.assertEqual(status, "absolute-path")
        self.assertIsNone(path)


class TestRunAttachmentsListing(AttachmentsCase):
    def test_statuses(self):
        rows = self.listing()
        self.assertEqual(rows[PRESENT_ID].status, "present")
        self.assertEqual(rows[MISSING_ID].status, "missing")
        self.assertEqual(rows[TRAVERSAL_ID].status, "outside-root")
        self.assertEqual(rows[ABSOLUTE_ID].status, "absolute-path")
        self.assertEqual(rows[SYMLINK_ID].status, "outside-root")
        self.assertEqual(rows[NOPATH_ID].status, "no-path")
        self.assertEqual(rows[DOC_ID].status, "present")

    def test_hostile_paths_do_not_abort_the_listing(self):
        os.symlink(self.media / "loop", self.media / "loop")
        conn = sqlite3.connect(self.db)
        try:
            for pk, path in ((901, "Media/" + "x" * 5000), (902, "Media/loop/x")):
                insert_message(conn, pk, 1, "odd", 0, apple_ts(2024, 1, 20))
                insert_media(conn, pk, pk, path, 1)
            conn.commit()
        finally:
            conn.close()
        rows = self.listing()
        self.assertEqual((rows[901].status, rows[902].status), ("outside-root", "outside-root"))
        self.assertEqual(rows[PRESENT_ID].status, "present")

    def test_absolute_path_is_not_reported_as_outside_root(self):
        self.assertNotEqual(self.listing()[ABSOLUTE_ID].status, "outside-root")

    def test_row_fields(self):
        row = self.listing()[PRESENT_ID]
        self.assertIsInstance(row, AttachmentRow)
        self.assertEqual(row.local_path, "Media/a/photo.jpg")
        self.assertEqual(row.size, len(PHOTO))
        self.assertTrue(row.ts.startswith("2024-01-10T09:00:00"))
        self.assertTrue(row.ts.endswith("Z"))

    def test_media_only_message_without_text_is_listed(self):
        self.assertIn(DOC_ID, self.listing())

    def test_other_chats_media_not_listed(self):
        conn = sqlite3.connect(self.db)
        try:
            insert_message(conn, 900, 3, "other chat", 0, apple_ts(2024, 1, 20))
            insert_media(conn, 900, 900, "Media/a/photo.jpg", 1)
            conn.commit()
        finally:
            conn.close()
        self.assertNotIn(900, self.listing())

    def test_window_filters_rows(self):
        window = parse_time_window("2024-01-12", "2024-01-13", now=NOW)
        rows = self.listing(window=window)
        self.assertEqual(set(rows), {TRAVERSAL_ID, ABSOLUTE_ID})

    def test_limit_bounds_rows(self):
        outcome = run_attachments(self.request(limit=2))
        self.assertEqual(len(outcome.rows), 2)

    def test_listing_only_has_no_extraction_and_not_applied(self):
        outcome = run_attachments(self.request())
        self.assertIsInstance(outcome, AttachmentsOutcome)
        self.assertIsNone(outcome.extraction)
        self.assertFalse(outcome.applied)

    def test_default_media_root_is_message_directory_beside_database(self):
        self.assertEqual(self.listing()[PRESENT_ID].status, "present")

    def test_file_beside_database_instead_of_under_message_is_missing(self):
        (self.container / "Media" / "a").mkdir(parents=True)
        (self.container / "Media" / "a" / "beside.jpg").write_bytes(PHOTO)
        with sqlite3.connect(self.db) as conn:
            insert_message(conn, 950, 1, "beside", 0, apple_ts(2024, 2, 1, 9))
            insert_media(conn, 950, 950, "Media/a/beside.jpg", len(PHOTO))
        self.assertEqual(self.listing()[950].status, "missing")

    def test_explicit_media_root_overrides_default(self):
        other = Path(self.tmpdir) / "elsewhere"
        other.mkdir()
        self.assertEqual(self.listing(media_root=str(other))[PRESENT_ID].status, "missing")

    def test_size_none_when_column_absent(self):
        db = str(self.container / "nosize.sqlite")
        create_chat_db_without_media_size(db)
        conn = sqlite3.connect(db)
        try:
            insert_session(conn, 1, SAMPLE_ALICE_NAME)
            insert_message(conn, 1, 1, "photo", 0, apple_ts(2024, 1, 1))
            insert_media(conn, 1, 1, "Media/a/photo.jpg")
            conn.commit()
        finally:
            conn.close()
        rows = run_attachments(self.request(db_path=db)).rows
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0].size)
        self.assertEqual(rows[0].status, "present")

    def test_database_and_media_unchanged(self):
        db_before = file_sha256(self.db)
        media_before = self.tree_snapshot(self.media)
        run_attachments(self.request())
        self.assertEqual(file_sha256(self.db), db_before)
        self.assertEqual(self.tree_snapshot(self.media), media_before)


class TestRunAttachmentsErrors(AttachmentsCase):
    def test_no_media_table_is_usage_error_exit_2(self):
        db = str(self.container / "plain.sqlite")
        build_sample_db(db)
        with self.assertRaises(UsageError) as ctx:
            run_attachments(self.request(db_path=db))
        self.assertEqual(int(ctx.exception.code), 2)

    def test_missing_required_column_is_usage_error(self):
        db = str(self.container / "nopath.sqlite")
        create_chat_db_with_media_missing_path_column(db)
        conn = sqlite3.connect(db)
        try:
            insert_session(conn, 1, SAMPLE_ALICE_NAME)
            conn.commit()
        finally:
            conn.close()
        with self.assertRaises(UsageError):
            run_attachments(self.request(db_path=db))

    def test_unknown_chat_is_not_found(self):
        with self.assertRaises(NotFoundError):
            run_attachments(self.request(chat="nobody here"))

    def test_missing_database_is_not_found(self):
        with self.assertRaises(NotFoundError):
            run_attachments(self.request(db_path=str(self.container / "absent.sqlite")))


class TestEveryRowRefusedNote(AttachmentsCase):
    def _only_refused_rows_db(self) -> str:
        db = str(self.container / "refused.sqlite")
        build_sample_db(db, with_media=True)
        conn = sqlite3.connect(db)
        try:
            insert_message(conn, 501, 1, "abs", 0, apple_ts(2024, 1, 20))
            insert_media(conn, 501, 501, "/nonexistent-abs/a.jpg", 1)
            insert_message(conn, 502, 1, "out", 0, apple_ts(2024, 1, 21))
            insert_media(conn, 502, 502, "../escape.jpg", 1)
            conn.commit()
        finally:
            conn.close()
        return db

    def _produce(self, request: AttachmentsRequest) -> tuple[str, str]:
        envelope = ListAttachmentsProcessor().process(ListAttachmentsRequest(request))
        self.assertTrue(envelope.ok())
        with capture_stdout() as out, capture_stderr() as err:
            ListAttachmentsProducer().produce(envelope)
        return out.getvalue(), err.getvalue()

    def test_note_on_stderr_when_every_row_is_absolute_or_outside(self):
        db = self._only_refused_rows_db()
        outcome = run_attachments(self.request(db_path=db))
        self.assertEqual({r.status for r in outcome.rows}, {"absolute-path", "outside-root"})
        out, err = self._produce(self.request(db_path=db))
        self.assertEqual(err.strip(), ALL_REFUSED_NOTE)
        self.assertNotIn(ALL_REFUSED_NOTE, out)

    def test_run_attachments_itself_prints_nothing(self):
        db = self._only_refused_rows_db()
        with capture_stdout() as out, capture_stderr() as err:
            run_attachments(self.request(db_path=db))
        self.assertEqual((out.getvalue(), err.getvalue()), ("", ""))

    def test_no_note_when_some_row_resolves(self):
        outcome = run_attachments(self.request())
        self.assertNotEqual({r.status for r in outcome.rows}, set())
        self.assertFalse(all_media_refused(outcome.rows))
        _, err = self._produce(self.request())
        self.assertEqual(err, "")


class TestAllMediaRefused(unittest.TestCase):
    @staticmethod
    def _row(status: str) -> AttachmentRow:
        return AttachmentRow(
            message_id=1,
            ts="2024-01-01T00:00:00Z",
            sender="me",
            local_path="x",
            status=status,
            size=None,
        )

    def test_empty_is_false(self):
        self.assertIs(all_media_refused([]), False)

    def test_mixed_is_false(self):
        rows = [self._row("absolute-path"), self._row("present")]
        self.assertIs(all_media_refused(rows), False)

    def test_all_absolute_or_outside_is_true(self):
        rows = [self._row("absolute-path"), self._row("outside-root")]
        self.assertIs(all_media_refused(rows), True)

    def test_missing_only_is_false(self):
        self.assertIs(all_media_refused([self._row("missing")]), False)


class TestResolveExtractDir(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.root = Path(self.tmpdir) / "Media"
        self.root.mkdir()
        self.dest = Path(self.tmpdir) / "dest"

    def test_new_directory_outside_root_allowed_and_not_created(self):
        resolved = resolve_extract_dir(str(self.dest), self.root)
        self.assertEqual(resolved.resolve(), self.dest.resolve())
        self.assertFalse(self.dest.exists())

    def test_existing_directory_outside_root_allowed(self):
        self.dest.mkdir()
        resolved = resolve_extract_dir(str(self.dest), self.root)
        self.assertEqual(resolved.resolve(), self.dest.resolve())

    def test_equal_to_media_root_refused(self):
        with self.assertRaises(UsageError):
            resolve_extract_dir(str(self.root), self.root)

    def test_inside_media_root_refused(self):
        with self.assertRaises(UsageError):
            resolve_extract_dir(str(self.root / "sub"), self.root)

    def test_not_yet_existing_deep_path_inside_root_refused(self):
        with self.assertRaises(UsageError):
            resolve_extract_dir(str(self.root / "new" / "deeper"), self.root)
        self.assertFalse((self.root / "new").exists())

    def test_existing_file_refused(self):
        target = Path(self.tmpdir) / "afile"
        target.write_text("x", encoding="utf-8")
        with self.assertRaises(UsageError):
            resolve_extract_dir(str(target), self.root)

    def test_symlink_into_media_root_refused(self):
        link = Path(self.tmpdir) / "alias"
        os.symlink(self.root, link)
        with self.assertRaises(UsageError):
            resolve_extract_dir(str(link / "x"), self.root)

    def test_case_variant_of_media_root_refused_by_identity(self):
        variant = Path(self.tmpdir) / "MEDIA"
        if not variant.exists():
            self.skipTest("case-sensitive filesystem: no case-variant alias of the media root")
        with self.assertRaises(UsageError):
            resolve_extract_dir(str(variant), self.root)
        with self.assertRaises(UsageError):
            resolve_extract_dir(str(variant / "newdir"), self.root)


def _row(message_id: int, local_path: str | None, status: str = "present") -> AttachmentRow:
    return AttachmentRow(
        message_id=message_id,
        ts="2024-01-10T09:00:00Z",
        sender="me",
        local_path=local_path or "",
        status=status,
        size=None,
    )


class TestPlanExtraction(AttachmentsCase):
    def plan(self, rows, dest: Path | None = None) -> list[ExtractRow]:
        return plan_extraction(rows, self.message, dest or self.extract)

    def test_present_row_planned_with_id_prefixed_name_and_writes_nothing(self):
        plan = self.plan([_row(PRESENT_ID, "Media/a/photo.jpg")])
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0].status, "planned")
        self.assertEqual(plan[0].message_id, PRESENT_ID)
        self.assertEqual(
            Path(plan[0].dest).resolve(), (self.extract / f"{PRESENT_ID}_photo.jpg").resolve()
        )
        self.assertEqual(Path(plan[0].source), (self.media / "a" / "photo.jpg").resolve())
        self.assertFalse(self.extract.exists())

    def test_same_basename_from_two_messages_gets_distinct_destinations(self):
        plan = self.plan([_row(1, "Media/a/photo.jpg"), _row(2, "Media/a/photo.jpg")])
        self.assertEqual(len({p.dest for p in plan}), 2)

    def test_unfit_rows_are_skipped_with_matching_labels(self):
        rows = [
            _row(MISSING_ID, "Media/a/gone.jpg", "missing"),
            _row(TRAVERSAL_ID, "../../outside.txt", "outside-root"),
            _row(ABSOLUTE_ID, "/nonexistent-abs/secret.jpg", "absolute-path"),
        ]
        statuses = {p.message_id: p.status for p in self.plan(rows)}
        self.assertEqual(
            statuses,
            {
                MISSING_ID: "skipped-missing",
                TRAVERSAL_ID: "skipped-outside-root",
                ABSOLUTE_ID: "skipped-absolute-path",
            },
        )

    def test_destination_never_leaves_dest_dir(self):
        rows = [_row(PRESENT_ID, "Media/a/photo.jpg"), _row(DOC_ID, "Media/b/doc.pdf")]
        for item in self.plan(rows):
            self.assertEqual(Path(item.dest).parent.resolve(), self.extract.resolve())

    def test_symlink_planted_at_destination_is_refused_not_followed(self):
        self.extract.mkdir()
        victim = Path(self.tmpdir) / "victim.jpg"
        victim.write_bytes(b"precious")
        os.symlink(victim, self.extract / f"{PRESENT_ID}_photo.jpg")
        plan = self.plan([_row(PRESENT_ID, "Media/a/photo.jpg")])
        self.assertIn(plan[0].status, {"refused-escape", "exists"})
        done = extract_attachments(plan, self.extract, self.message)
        self.assertNotEqual(done[0].status, "copied")
        self.assertEqual(victim.read_bytes(), b"precious")


class TestExtractAttachments(AttachmentsCase):
    def planned(self, *rows: AttachmentRow) -> list[ExtractRow]:
        self.extract.mkdir(exist_ok=True)
        return plan_extraction(list(rows), self.message, self.extract)

    def test_copies_identical_bytes_and_leaves_source_untouched(self):
        source = self.media / "a" / "photo.jpg"
        digest = file_sha256(source)
        done = extract_attachments(
            self.planned(_row(PRESENT_ID, "Media/a/photo.jpg")), self.extract, self.message
        )
        self.assertEqual([d.status for d in done], ["copied"])
        dest = Path(done[0].dest)
        self.assertEqual(dest.read_bytes(), PHOTO)
        self.assertEqual(file_sha256(dest), digest)
        self.assertEqual(file_sha256(source), digest)
        self.assertTrue(source.exists())

    def test_copied_file_mode_is_owner_only_under_umask_022(self):
        old = os.umask(0o022)
        try:
            done = extract_attachments(
                self.planned(_row(PRESENT_ID, "Media/a/photo.jpg")), self.extract, self.message
            )
        finally:
            os.umask(old)
        self.assertEqual(stat.S_IMODE(os.stat(done[0].dest).st_mode), 0o600)

    def test_existing_destination_not_overwritten(self):
        plan = self.planned(_row(PRESENT_ID, "Media/a/photo.jpg"))
        Path(plan[0].dest).write_bytes(b"already here")
        done = extract_attachments(plan, self.extract, self.message)
        self.assertEqual(done[0].status, "exists")
        self.assertEqual(Path(plan[0].dest).read_bytes(), b"already here")

    def test_destination_created_between_plan_and_apply_is_exists_and_unchanged(self):
        plan = self.planned(_row(PRESENT_ID, "Media/a/photo.jpg"))
        self.assertEqual(plan[0].status, "planned")
        Path(plan[0].dest).write_bytes(b"raced in")
        done = extract_attachments(plan, self.extract, self.message)
        self.assertEqual(done[0].status, "exists")
        self.assertEqual(Path(plan[0].dest).read_bytes(), b"raced in")

    def test_skipped_rows_are_not_copied(self):
        plan = self.planned(
            _row(MISSING_ID, "Media/a/gone.jpg", "missing"),
            _row(TRAVERSAL_ID, "../../outside.txt", "outside-root"),
        )
        done = extract_attachments(plan, self.extract, self.message)
        self.assertEqual([d.status for d in done], ["skipped-missing", "skipped-outside-root"])
        self.assertEqual(os.listdir(self.extract), [])

    def test_per_file_failure_marks_failed_and_continues(self):
        plan = self.planned(_row(PRESENT_ID, "Media/a/photo.jpg"), _row(DOC_ID, "Media/b/doc.pdf"))
        real = attachments.publish_once
        calls: list[str] = []

        def flaky(name, source, **kwargs):
            calls.append(name)
            if name.endswith("photo.jpg"):
                raise PermissionError("denied")
            real(name, source, **kwargs)

        with patch.object(attachments, "publish_once", side_effect=flaky):
            done = extract_attachments(plan, self.extract, self.message)
        self.assertEqual(len(calls), 2)
        statuses = {d.message_id: d.status for d in done}
        self.assertEqual(statuses, {PRESENT_ID: "failed", DOC_ID: "copied"})
        self.assertEqual(Path(plan[1].dest).read_bytes(), DOC)

    def test_no_clobber_race_lost_marks_failed_keeps_rival_and_continues(self):
        plan = self.planned(_row(PRESENT_ID, "Media/a/photo.jpg"), _row(DOC_ID, "Media/b/doc.pdf"))
        real = attachments.publish_once

        def racing(name, source, **kwargs):
            if name.endswith("photo.jpg"):
                Path(plan[0].dest).write_bytes(b"rival")
                raise NoClobberRaceLost(name)
            real(name, source, **kwargs)

        with patch.object(attachments, "publish_once", side_effect=racing):
            done = extract_attachments(plan, self.extract, self.message)
        statuses = {d.message_id: d.status for d in done}
        self.assertEqual(statuses, {PRESENT_ID: "failed", DOC_ID: "copied"})
        self.assertEqual(Path(plan[0].dest).read_bytes(), b"rival")

    def test_destination_mkdir_permission_error_is_failed_not_refused(self):
        plan = self.planned(_row(PRESENT_ID, "Media/a/photo.jpg"))
        self.extract.rmdir()
        with patch("whatsapp.attachments.os.mkdir", side_effect=PermissionError(13, "denied")):
            done = extract_attachments(plan, self.extract, self.message)
        self.assertEqual([d.status for d in done], ["failed"])

    def test_missing_destination_is_created_when_openable(self):
        plan = self.planned(_row(PRESENT_ID, "Media/a/photo.jpg"))
        self.extract.rmdir()
        done = extract_attachments(plan, self.extract, self.message)
        self.assertEqual([d.status for d in done], ["copied"])

    def test_copy_goes_through_publish_once_create_only(self):
        plan = self.planned(_row(PRESENT_ID, "Media/a/photo.jpg"))
        with patch.object(attachments, "publish_once", wraps=attachments.publish_once) as spy:
            extract_attachments(plan, self.extract, self.message)
        self.assertEqual(spy.call_count, 1)

    def test_media_tree_unchanged_after_extraction(self):
        before = self.tree_snapshot(self.media)
        extract_attachments(
            self.planned(_row(DOC_ID, "Media/b/doc.pdf")), self.extract, self.message
        )
        self.assertEqual(self.tree_snapshot(self.media), before)


class TestExtractionRaces(AttachmentsCase):
    """A path swapped between plan and apply is refused, never followed."""

    def planned(self, *rows: AttachmentRow) -> list[ExtractRow]:
        self.extract.mkdir(exist_ok=True)
        return plan_extraction(list(rows), self.message, self.extract)

    def test_source_directory_swapped_for_escaping_symlink_is_refused(self):
        plan = self.planned(_row(PRESENT_ID, "Media/a/photo.jpg"))
        (self.outside_dir / "photo.jpg").write_bytes(SECRET)
        shutil.rmtree(self.media / "a")
        os.symlink(self.outside_dir, self.media / "a")
        done = extract_attachments(plan, self.extract, self.message)
        self.assertEqual(done[0].status, "refused-escape")
        self.assertEqual(os.listdir(self.extract), [])

    def test_source_file_swapped_for_escaping_symlink_is_refused(self):
        plan = self.planned(_row(PRESENT_ID, "Media/a/photo.jpg"))
        (self.media / "a" / "photo.jpg").unlink()
        os.symlink(self.outside_file, self.media / "a" / "photo.jpg")
        done = extract_attachments(plan, self.extract, self.message)
        self.assertEqual(done[0].status, "refused-escape")
        self.assertEqual(os.listdir(self.extract), [])
        self.assertEqual(self.outside_file.read_bytes(), OUTSIDE)

    def test_destination_dir_swapped_for_symlink_into_media_root_is_refused(self):
        """Fails if extraction follows the swapped directory and writes into the media tree."""
        plan = self.planned(_row(PRESENT_ID, "Media/a/photo.jpg"))
        shutil.rmtree(self.extract)
        os.symlink(self.media, self.extract)
        before = self.tree_snapshot(self.media)
        done = extract_attachments(plan, self.extract, self.message)
        self.assertEqual(done[0].status, "refused-escape")
        self.assertEqual(self.tree_snapshot(self.media), before)

    def test_missing_nested_destination_directories_are_created(self):
        deep = self.extract / "one" / "two"
        plan = plan_extraction([_row(PRESENT_ID, "Media/a/photo.jpg")], self.message, deep)
        done = extract_attachments(plan, deep, self.message)
        self.assertEqual([d.status for d in done], ["copied"])
        self.assertEqual(Path(done[0].dest).read_bytes(), PHOTO)

    def test_destination_dir_created_concurrently_is_reused_not_failed(self):
        """Fails if mkdir losing a creation race (EEXIST) marks the batch failed."""
        deep = self.extract / "raced"
        plan = plan_extraction([_row(PRESENT_ID, "Media/a/photo.jpg")], self.message, deep)
        real_mkdir = os.mkdir

        def rival_wins(path, mode=0o777, *, dir_fd=None):
            real_mkdir(path, mode, dir_fd=dir_fd)  # the rival creates it first
            real_mkdir(path, mode, dir_fd=dir_fd)  # ours then raises EEXIST

        with patch("whatsapp.attachments.os.mkdir", side_effect=rival_wins):
            done = extract_attachments(plan, deep, self.message)
        self.assertEqual([d.status for d in done], ["copied"])
        self.assertEqual(Path(done[0].dest).read_bytes(), PHOTO)

    def test_symlinked_destination_ancestor_creates_nothing_in_the_media_root(self):
        """Fails if missing directories are made with a path-based mkdir that follows the link."""
        hop = Path(self.tmpdir).resolve() / "hop"
        os.symlink(self.media, hop)
        dest_dir = hop / "created"
        plan = plan_extraction([_row(PRESENT_ID, "Media/a/photo.jpg")], self.message, dest_dir)
        before = self.tree_snapshot(self.media)
        done = extract_attachments(plan, dest_dir, self.message)
        self.assertEqual(done[0].status, "refused-escape")
        self.assertEqual(self.tree_snapshot(self.media), before)
        self.assertFalse((self.media / "created").exists())

    def test_unopenable_media_root_leaves_no_destination_directory(self):
        plan = self.planned(_row(PRESENT_ID, "Media/a/photo.jpg"))
        shutil.rmtree(self.extract)
        done = extract_attachments(plan, self.extract, Path(self.tmpdir) / "no-such-root")
        self.assertEqual(done[0].status, "failed")
        self.assertFalse(self.extract.exists())

    def test_failed_write_leaves_no_partial_and_keeps_foreign_file(self):
        """Fails if cleanup removes a destination by name instead of only its own temp file."""
        plan = self.planned(_row(PRESENT_ID, "Media/a/photo.jpg"))
        dest = Path(plan[0].dest)

        def fail_after_foreign_file(*args, **kwargs):
            dest.write_bytes(b"someone else")
            raise OSError(28, "no space")

        with patch("core.fileutil.os.link", side_effect=fail_after_foreign_file):
            done = extract_attachments(plan, self.extract, self.message)
        self.assertEqual(done[0].status, "failed")
        self.assertEqual(os.listdir(self.extract), [dest.name])
        self.assertEqual(dest.read_bytes(), b"someone else")

    def test_non_regular_source_is_not_copied(self):
        plan = self.planned(_row(PRESENT_ID, "Media/a/photo.jpg"))
        (self.media / "a" / "photo.jpg").unlink()
        os.mkfifo(self.media / "a" / "photo.jpg")
        done = extract_attachments(plan, self.extract, self.message)
        self.assertEqual(done[0].status, "refused-escape")

    def test_large_source_streams_in_bounded_chunks(self):
        big = b"z" * 5000
        (self.media / "a" / "photo.jpg").write_bytes(big)
        plan = self.planned(_row(PRESENT_ID, "Media/a/photo.jpg"))
        with patch("core.fileutil._COPY_CHUNK", 1024):
            done = extract_attachments(plan, self.extract, self.message)
        self.assertEqual(done[0].status, "copied")
        self.assertEqual(Path(done[0].dest).read_bytes(), big)


class TestAttachmentsTruncation(AttachmentsCase):
    def test_limit_below_match_count_flags_truncation(self):
        outcome = run_attachments(self.request(limit=2))
        self.assertTrue(outcome.truncated)
        self.assertEqual(len(outcome.rows), 2)

    def test_limit_at_or_above_match_count_is_complete(self):
        total = len(run_attachments(self.request(limit=500)).rows)
        for limit in (total, total + 1):
            with self.subTest(limit=limit):
                outcome = run_attachments(self.request(limit=limit))
                self.assertFalse(outcome.truncated)
                self.assertEqual(len(outcome.rows), total)

    def test_truncated_extraction_plan_covers_only_listed_rows(self):
        outcome = run_attachments(self.request(limit=1, extract_to=str(self.extract)))
        self.assertTrue(outcome.truncated)
        self.assertLessEqual(len(outcome.extraction), 1)


class TestRunAttachmentsExtraction(AttachmentsCase):
    def test_extract_to_without_apply_plans_and_writes_nothing(self):
        outcome = run_attachments(self.request(extract_to=str(self.extract)))
        self.assertFalse(outcome.applied)
        self.assertIsNotNone(outcome.extraction)
        by_id = {e.message_id: e.status for e in outcome.extraction}
        self.assertEqual(by_id[PRESENT_ID], "planned")
        self.assertEqual(by_id[DOC_ID], "planned")
        self.assertEqual(by_id[MISSING_ID], "skipped-missing")
        self.assertEqual(by_id[TRAVERSAL_ID], "skipped-outside-root")
        self.assertEqual(by_id[ABSOLUTE_ID], "skipped-absolute-path")
        self.assertFalse(self.extract.exists(), "plan must not even create the directory")

    def test_apply_copies_planned_rows(self):
        outcome = run_attachments(self.request(extract_to=str(self.extract), apply=True))
        self.assertTrue(outcome.applied)
        by_id = {e.message_id: e for e in outcome.extraction}
        self.assertEqual(by_id[PRESENT_ID].status, "copied")
        self.assertEqual(Path(by_id[PRESENT_ID].dest).read_bytes(), PHOTO)
        self.assertEqual(Path(by_id[DOC_ID].dest).read_bytes(), DOC)
        self.assertEqual(
            sorted(os.listdir(self.extract)),
            sorted([f"{PRESENT_ID}_photo.jpg", f"{DOC_ID}_doc.pdf"]),
        )

    def test_apply_without_extract_to_copies_nothing(self):
        outcome = run_attachments(self.request(apply=True))
        self.assertIsNone(outcome.extraction)
        self.assertFalse(self.extract.exists())

    def test_apply_twice_reports_exists_and_keeps_content(self):
        run_attachments(self.request(extract_to=str(self.extract), apply=True))
        again = run_attachments(self.request(extract_to=str(self.extract), apply=True))
        by_id = {e.message_id: e.status for e in again.extraction}
        self.assertEqual(by_id[PRESENT_ID], "exists")
        self.assertEqual((self.extract / f"{PRESENT_ID}_photo.jpg").read_bytes(), PHOTO)

    def test_extract_to_inside_media_root_refused_before_any_write(self):
        target = self.media / "export"
        with self.assertRaises(UsageError):
            run_attachments(self.request(extract_to=str(target), apply=True))
        self.assertFalse(target.exists())

    def test_extract_to_default_media_root_refused(self):
        with self.assertRaises(UsageError):
            run_attachments(self.request(extract_to=str(self.message), apply=True))

    def test_extract_to_media_root_itself_refused(self):
        with self.assertRaises(UsageError):
            run_attachments(
                self.request(extract_to=str(self.media), media_root=str(self.media), apply=True)
            )

    def test_escaping_symlink_source_never_copied(self):
        outcome = run_attachments(self.request(extract_to=str(self.extract), apply=True))
        by_id = {e.message_id: e.status for e in outcome.extraction}
        self.assertEqual(by_id[SYMLINK_ID], "skipped-outside-root")
        for name in os.listdir(self.extract):
            self.assertNotEqual((self.extract / name).read_bytes(), SECRET)

    def test_per_file_failure_surfaces_in_outcome(self):
        def deny(name, source, **kwargs):
            raise PermissionError("denied")

        with patch.object(attachments, "publish_once", side_effect=deny):
            outcome = run_attachments(self.request(extract_to=str(self.extract), apply=True))
        statuses = {e.status for e in outcome.extraction if e.message_id in {PRESENT_ID, DOC_ID}}
        self.assertEqual(statuses, {"failed"})

    def test_database_unchanged_after_apply(self):
        before = file_sha256(self.db)
        run_attachments(self.request(extract_to=str(self.extract), apply=True))
        self.assertEqual(file_sha256(self.db), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
