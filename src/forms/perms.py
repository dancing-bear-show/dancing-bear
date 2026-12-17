"""Owner-only file creation for artifacts that hold filled values."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

PRIVATE_FILE = 0o600  # files holding filled values: owner read/write only
PRIVATE_DIR = 0o700


@contextmanager
def owner_only() -> Iterator[None]:
    """Create files owner-only inside the block (PyMuPDF's save re-creates the file with the umask mode)."""
    old = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(old)
