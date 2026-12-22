"""Shared round-trip assertion mixin for the schema round-trip test modules."""

from __future__ import annotations

import unittest
from typing import TYPE_CHECKING

from resume.schema import Resume

__all__ = ["RoundTripMixin", "WARN_LOGGER"]


WARN_LOGGER = "resume.schema"


# Type the mixin as a TestCase for mypy only; at runtime it stays a plain
# object so unittest never collects the mixin itself.
if TYPE_CHECKING:
    _MixinBase = unittest.TestCase
else:
    _MixinBase = object


class RoundTripMixin(_MixinBase):
    """Shared assertion for the exact round-trip contract.

    Intended to be mixed into unittest.TestCase subclasses.
    """

    def assert_round_trips(self, data: dict) -> Resume:
        """Assert ``from_dict -> to_dict`` reproduces ``data`` exactly."""
        resume = Resume.from_dict(data)
        self.assertEqual(resume.to_dict(), data)
        return resume

    def assert_tolerates(self, data: dict) -> Resume:
        """Assert malformed input yields a usable Resume without raising."""
        resume = Resume.from_dict(data)
        self.assertIsInstance(resume, Resume)
        return resume
