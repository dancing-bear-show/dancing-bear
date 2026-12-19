"""Delete and sweep processors for Outlook rules pipelines.

The sync processor is in processors_rules_sync.py; the plan (dry-run preview)
processor is in processors_rules_plan.py.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.pipeline import Processor, ResultEnvelope

from .consumers import OutlookRulesDeletePayload, OutlookRulesSweepPayload
from .processors_rules_helpers import (
    _build_search_query,
    _has_explicit_destination,
    _resolve_destination_folder,
)


@dataclass
class OutlookRulesDeleteResult:
    """Result of rules delete."""

    rule_id: str = ""


@dataclass
class OutlookRulesSweepResult:
    """Result of rules sweep."""

    moved: int = 0


# Processor classes


class OutlookRulesDeleteProcessor(
    Processor[OutlookRulesDeletePayload, ResultEnvelope[OutlookRulesDeleteResult]]
):
    """Delete an Outlook inbox rule."""

    def process(
        self, payload: OutlookRulesDeletePayload
    ) -> ResultEnvelope[OutlookRulesDeleteResult]:
        try:
            payload.client.delete_filter(payload.rule_id)
            return ResultEnvelope(
                status="success",
                payload=OutlookRulesDeleteResult(rule_id=payload.rule_id),
            )
        except Exception as exc:
            return ResultEnvelope(
                status="error",
                payload=None,
                diagnostics={"error": str(exc), "code": 3},
            )


class OutlookRulesSweepProcessor(
    Processor[OutlookRulesSweepPayload, ResultEnvelope[OutlookRulesSweepResult]]
):
    """Sweep inbox messages based on rules."""

    def process(self, payload: OutlookRulesSweepPayload) -> ResultEnvelope[OutlookRulesSweepResult]:
        try:
            from core.yamlio import load_config

            from ..dsl import normalize_filters_for_outlook

            client = payload.client
            self._clear_cache_if_needed(client, payload.clear_cache)

            doc = load_config(payload.config_path)
            desired = normalize_filters_for_outlook(doc.get("filters") or [])
            # Same condition as the plan processor, and for a sharper reason:
            # `_resolve_destination_folder` reads the map only on the dry-run
            # branch and calls ensure_folder_path() on the live one. Gating on
            # move_to_folders alone left the map empty under --categories-only,
            # so a rule with an explicit `moveToFolder` resolved None in dry-run
            # and a real id live — `sweep --dry-run` reported zero moves while
            # the real run moved mail. A dry run that under-reports is worse
            # than no dry run at all.
            folder_paths = (
                client.get_folder_path_map(clear_cache=payload.clear_cache)
                if payload.move_to_folders or _has_explicit_destination(desired)
                else {}
            )

            total_moves = self._process_sweep_rules(desired, folder_paths, client, payload)

            return ResultEnvelope(
                status="success",
                payload=OutlookRulesSweepResult(moved=total_moves),
            )
        except Exception as exc:
            return ResultEnvelope(
                status="error",
                payload=None,
                diagnostics={"error": str(exc), "code": 1},
            )

    def _clear_cache_if_needed(self, client: Any, clear_cache: bool) -> None:
        """Clear client cache if requested."""
        if clear_cache:
            try:
                client.cfg_clear()
            except Exception:  # nosec B110 - non-critical cache clear
                pass

    def _process_sweep_rules(
        self,
        desired: list[dict[str, Any]],
        folder_paths: dict[str, str],
        client: Any,
        payload: OutlookRulesSweepPayload,
    ) -> int:
        """Process all sweep rules and return count of moved messages."""
        total_moves = 0
        for spec in desired:
            m = spec.get("match") or {}
            a_act = spec.get("action") or {}
            srch = _build_search_query(m)
            if not srch:
                continue

            dest_id = _resolve_destination_folder(
                a_act, payload.move_to_folders, folder_paths, client, payload.dry_run
            )
            if not dest_id:
                continue

            ids = self._search_messages(client, srch, payload)
            if not ids:
                continue

            total_moves += self._move_messages(client, ids, dest_id, payload.dry_run)

        return total_moves

    def _search_messages(
        self, client: Any, query: str, payload: OutlookRulesSweepPayload
    ) -> list[str]:
        """Search for messages matching query.

        ``query`` is a RAW, unquoted KQL term -- ``_build_search_url`` owns the
        quoting and percent-encoding.
        """
        from core.outlook.models import SearchParams

        return client.search_inbox_messages(
            SearchParams(
                search_query=query,
                days=payload.days,
                top=payload.top,
                pages=payload.pages,
                use_cache=not payload.clear_cache,
            )
        )

    def _move_messages(
        self, client: Any, message_ids: list[str], dest_id: str, dry_run: bool
    ) -> int:
        """Move messages to destination folder."""
        if dry_run:
            return len(message_ids)

        moved = 0
        for mid in message_ids:
            try:
                client.move_message(mid, dest_id)
                moved += 1
            except Exception:  # nosec B110 - individual move failure
                pass
        return moved
