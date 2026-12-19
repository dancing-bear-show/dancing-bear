"""Shared envelope helpers for the mail config_cli command tests."""

from __future__ import annotations

from tests.mail_tests.fixtures import make_error_envelope, make_success_envelope


def _make_ok_envelope(payload=None):
    return make_success_envelope(payload=payload)


def _make_error_envelope(message="error", code=1):
    return make_error_envelope(diagnostics={"message": message, "code": code})
