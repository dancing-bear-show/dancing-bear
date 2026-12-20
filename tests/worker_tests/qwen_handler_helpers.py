"""Constants shared by the split worker.qwen.handler test modules."""

from __future__ import annotations

from worker.qwen import contract as qwen_contract

__all__ = ["_FAKE_TOKEN", "_PLAIN"]

_PLAIN = qwen_contract.TRANSIENT_OUTCOME_PREFIX
_FAKE_TOKEN = "ghp_abcdefghijklmnopqrstuvwxyz0123456789"  # nosec B105 - fixture value asserted as masked, not a real credential
