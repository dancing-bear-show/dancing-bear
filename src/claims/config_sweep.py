"""Parse the ``sweep:`` section of the claims config."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .config_checks import (
    as_mapping,
    as_patterns,
    as_str,
    as_str_list,
    fail,
    resolve_path,
)
from .config_types import UNKNOWN_PROVIDER, SweepConfig, SweepProvider

_SWEEP_KEYS = {"providers", "whatsapp_db"}
_SWEEP_PROVIDER_KEYS = {"whatsapp_chats", "gmail_from", "gmail_query", "file_patterns"}
# A provider key prefixes intake file names (APR-2026-12-16-a.pdf): no '-' or separators.
PROVIDER_KEY_RE = re.compile(r"[A-Za-z0-9]{1,16}")
# A gmail_from entry is spliced into from:(a OR b); keep it to address characters.
GMAIL_FROM_RE = re.compile(r"[A-Za-z0-9._%+@-]+")


def _claim_values(
    path: Path, where: str, owners: dict[str, str], key: str, values: tuple[str, ...]
) -> None:
    """Each value (case-insensitive) belongs to one provider, so the guess is unambiguous."""
    for v in values:
        owner = owners.setdefault(v.lower(), key)
        if owner != key:
            raise fail(path, where, f"already listed under provider {owner!r}")


def _sweep_provider_key(path: Path, key: Any) -> str:
    where = f"sweep.providers.{key}"
    if not isinstance(key, str) or not PROVIDER_KEY_RE.fullmatch(key):
        raise fail(path, where, "provider key must be 1-16 letters or digits")
    if key == UNKNOWN_PROVIDER:
        raise fail(path, where, f"{UNKNOWN_PROVIDER!r} is reserved for unmatched files")
    return key


def _parse_sweep_provider(
    path: Path, key: str, raw: Any, owners: dict[str, dict[str, str]]
) -> SweepProvider:
    where = f"sweep.providers.{key}"
    raw = as_mapping(path, where, raw, _SWEEP_PROVIDER_KEYS)
    if not raw:
        raise fail(path, where, f"set at least one of {', '.join(sorted(_SWEEP_PROVIDER_KEYS))}")
    chats = as_str_list(path, f"{where}.whatsapp_chats", raw.get("whatsapp_chats"))
    senders = as_str_list(path, f"{where}.gmail_from", raw.get("gmail_from"))
    for i, sender in enumerate(senders):
        if not GMAIL_FROM_RE.fullmatch(sender):
            raise fail(path, f"{where}.gmail_from[{i}]", "expected an address or domain")
    _claim_values(path, f"{where}.whatsapp_chats", owners["chats"], key, chats)
    _claim_values(path, f"{where}.gmail_from", owners["from"], key, senders)
    patterns = raw.get("file_patterns")
    return SweepProvider(
        key=key,
        whatsapp_chats=chats,
        gmail_from=senders,
        gmail_query=as_str_list(path, f"{where}.gmail_query", raw.get("gmail_query")),
        file_patterns=as_patterns(path, f"{where}.file_patterns", patterns) if patterns else (),
    )


def parse_sweep(path: Path, raw: Any) -> SweepConfig | None:
    if raw is None:
        return None
    raw = as_mapping(path, "sweep", raw, _SWEEP_KEYS)
    providers_raw = raw.get("providers")
    if not isinstance(providers_raw, dict) or not providers_raw:
        raise fail(path, "sweep.providers", "expected a non-empty mapping of key -> sources")
    owners: dict[str, dict[str, str]] = {"chats": {}, "from": {}}
    providers: dict[str, SweepProvider] = {}
    for k, v in providers_raw.items():
        key = _sweep_provider_key(path, k)
        providers[key] = _parse_sweep_provider(path, key, v, owners)
    db = raw.get("whatsapp_db")
    return SweepConfig(
        providers=providers,
        whatsapp_db=resolve_path(path.parent, as_str(path, "sweep.whatsapp_db", db))
        if db
        else None,
    )
