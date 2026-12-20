"""Shared CLI test case and helpers for the WhatsApp threads/export/attachments/summarize tests."""

from __future__ import annotations

import json
import os
import sqlite3
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.fixtures import TempDirMixin, capture_stderr, capture_stdout
from tests.whatsapp_tests.fixtures import build_sample_db, insert_media
from whatsapp.cli.main import main

OLLAMA_PATH = "worker.qwen.ollama.ollama_available"


def parse_documents(text: str) -> list[Any]:
    """Parse concatenated JSON documents (attachments prints one per table)."""
    decoder = json.JSONDecoder()
    docs: list[Any] = []
    index = 0
    while index < len(text):
        if text[index].isspace():
            index += 1
            continue
        doc, index = decoder.raw_decode(text, index)
        docs.append(doc)
    return docs


class CliCase(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.container = Path(self.tmpdir) / "container"
        self.container.mkdir()
        self.db = str(self.container / "ChatStorage.sqlite")
        build_sample_db(self.db, with_media=True)
        self.out = os.path.join(self.tmpdir, "out")
        data_home = os.path.join(self.tmpdir, "data-home")
        env = patch.dict(os.environ, {"DANCING_BEAR_DATA_HOME": data_home})
        env.start()
        self.addCleanup(env.stop)

    def invoke(self, *argv: str) -> tuple[int, str, str]:
        with capture_stdout() as out, capture_stderr() as err:
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def add_media(self) -> None:
        (self.container / "Media").mkdir()
        (self.container / "Media" / "photo.jpg").write_bytes(b"jpeg-bytes")
        conn = sqlite3.connect(self.db)
        try:
            insert_media(conn, 1, 101, "Media/photo.jpg", 10)
            insert_media(conn, 2, 102, "Media/missing.jpg", 4)
            conn.commit()
        finally:
            conn.close()
