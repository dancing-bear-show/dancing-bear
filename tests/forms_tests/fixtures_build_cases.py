"""Shared build-test base case and helpers for the forms build test modules."""

from __future__ import annotations

import string
from pathlib import Path

from forms.build import BuildResult
from forms.build import build as build_api
from forms.fillfile import load_fill
from forms.report import MESSAGES, Report
from forms.spec import load_spec
from tests.forms_tests.fixtures_build import Fixture
from tests.forms_tests.fixtures_case import FormsCase

__all__ = ["BuildCase", "error_report"]


def error_report(code: str = "E_READBACK") -> Report:
    """A one-error report whose message renders from the registered template."""
    names = [f for _, f, _, _ in string.Formatter().parse(MESSAGES[code]) if f]
    report = Report("validate")
    report.add("error", code, "member_name", **dict.fromkeys(names, 1))
    return report


class BuildCase(FormsCase):
    def api(self, fx: Fixture, out: Path | None = None, **kw) -> BuildResult:
        return build_api(load_spec(fx.spec), load_fill(fx.fill), str(out or fx.out()), **kw)

    def rewrite_fill(self, fx: Fixture, **overrides) -> None:
        from tests.forms_tests.fixtures_build import dump_fill, fill_data

        fx.fill.write_text(dump_fill(fill_data(fx.name, **overrides)), encoding="utf-8")
