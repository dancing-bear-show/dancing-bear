"""Test harness: in-process forms CLI runner, spec text helpers and the FormsCase base class.

Synthetic AcroForm fixtures for the forms domain.

Every PDF, name, label and value here is invented. PDFs are built with
PyMuPDF (imported lazily inside functions) so importing this module is free.

"""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests.forms_tests.fixtures_build import (
    Fixture,
    write_fixture,
)

SENTINEL_PREFIX = "QZXQ7"


def patch_used(user: str, name: str, defined_in: str, **kwargs: Any) -> Any:
    """``mock.patch`` for ``name`` where it is USED: in ``user`` if that module bound it, else where defined.

    The engine may import a collaborator at module level (so the name lives in the user module) or lazily
    inside a function (so the defining module is the one looked up at call time). Patching the wrong one is
    a silent no-op, so pick by what the user module actually holds.
    """
    import importlib
    import unittest.mock as mock

    holder = importlib.import_module(user)
    target = user if hasattr(holder, name) else defined_in
    return mock.patch(f"{target}.{name}", **kwargs)


def sentinel(n: int) -> str:
    """A unique 8-char alphanumeric value (valid as a comb id) that cannot occur in report text."""
    return f"{SENTINEL_PREFIX}k{n:02d}"


def leaked(text: str, sentinels: list[str], window: int = 4) -> list[str]:
    """Every sentinel (or 4+ char fragment of one) found in ``text``."""
    hits = []
    for s in sentinels:
        for i in range(len(s) - window + 1):
            if s[i : i + window] in text:
                hits.append(s[i : i + window])
                break
    return hits


# ---------------------------------------------------------------------------
# CLI/test harness
# ---------------------------------------------------------------------------


@dataclass
class CliResult:
    """Outcome of one in-process ``forms`` invocation."""

    rc: int
    out: str
    err: str

    def json(self) -> dict[str, Any]:
        return json.loads(self.out)

    def findings(self) -> list[dict[str, str]]:
        return list(self.json()["findings"])

    def codes(self) -> list[str]:
        return [f["code"] for f in self.findings()]

    def find(self, code: str) -> list[dict[str, str]]:
        return [f for f in self.findings() if f["code"] == code]


def _exit_code(code: object) -> int:
    """SystemExit.code as a process exit status (None is success, a message is failure)."""
    if code is None:
        return 0
    return code if isinstance(code, int) else 1


def run_forms(*argv: str) -> CliResult:
    """Invoke ``forms.cli.main`` in-process; capture streams and the exit code."""
    from forms.cli import main

    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            rc = main(list(argv))
        except SystemExit as exc:  # NOSONAR S5754 - observing the exit code is the point
            rc = _exit_code(exc.code)
    return CliResult(int(rc or 0), out.getvalue(), err.getvalue())


ZERO_SHA = "0" * 64


def mini(fields: str, extra: str = "", match: str = "full") -> str:
    """A minimal spec around ``fields`` (YAML text, indented under ``fields:``)."""
    match_line = "" if match == "full" else f"match: {match}\n"
    return (
        f"form: mini\ntemplate: {{path: t.pdf, sha256: {ZERO_SHA}}}\n{match_line}"
        f"fields:\n{fields}\n{extra}"
    )


def swap(text: str, old: str, new: str) -> str:
    """str.replace that refuses to silently do nothing."""
    if old not in text:
        raise AssertionError(f"{old!r} not in spec text")
    return text.replace(old, new, 1)


class FormsCase(unittest.TestCase):
    """Base case: private temp dir plus fixture/CLI helpers."""

    def setUp(self) -> None:
        import tempfile

        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmpdir = self._tmp.name

    def fixture(self, name: str, subdir: str | None = None, **kwargs: Any) -> Fixture:
        return write_fixture(Path(self.tmpdir) / (subdir or name), name, **kwargs)

    def validate(self, fx: Fixture, *extra: str) -> CliResult:
        return run_forms(
            "validate", str(fx.fill), "--spec", str(fx.spec), "--format", "json", *extra
        )

    def build(self, fx: Fixture, *extra: str, out: Path | None = None) -> CliResult:
        target = out or fx.out()
        return run_forms(
            "build",
            str(fx.fill),
            "--spec",
            str(fx.spec),
            "--out",
            str(target),
            "--format",
            "json",
            *extra,
        )

    def preflight(self, fx: Fixture, *extra: str) -> CliResult:
        return run_forms("preflight", str(fx.spec), "--format", "json", *extra)

    def post(self, fx: Fixture, pdf: Path | None = None, *extra: str) -> CliResult:
        return run_forms(
            "validate",
            str(fx.fill),
            str(pdf or fx.out()),
            "--spec",
            str(fx.spec),
            "--format",
            "json",
            *extra,
        )
