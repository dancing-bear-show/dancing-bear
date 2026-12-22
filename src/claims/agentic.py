"""Agentic capsule builders for the claims CLI."""

from __future__ import annotations

import argparse

from core.agentic import (
    build_capsule as _build_capsule,
)
from core.agentic import (
    build_cli_tree as _core_build_cli_tree,
)
from core.agentic import (
    build_domain_map as _core_build_domain_map,
)
from core.agentic import (
    cached_parser_loader as _cached_parser_loader,
)
from core.agentic import (
    tree_and_flow_sections as _tree_and_flow_sections,
)

from .meta import META


def _load_parser() -> argparse.ArgumentParser:
    from .cli import app

    return app.build_parser()


_get_parser = _cached_parser_loader(_load_parser)


def _cli_tree() -> str:
    return _core_build_cli_tree(_get_parser())


def build_agentic_capsule() -> str:
    commands = [
        "preview import: ./bin/claims statements import --from ~/Downloads --dry-run",
        "import statements: ./bin/claims statements import --from ~/Downloads",
        "reconcile: ./bin/claims reconcile --format json",
        "reconcile to a path: ./bin/claims reconcile --out /tmp/claims-tracker.xlsx",
        "cap usage: ./bin/claims caps --format json",
        "round.yaml from legacy: ./bin/claims round from-legacy 3 [--intake DIR] [--signed YYYY-MM-DD]",
        "plan intake sweep: ./bin/claims round sweep 3 --since 2026-12-01 --folder ~/Downloads --whatsapp",
        "apply intake sweep: ./bin/claims round sweep 3 --since 2026-12-01 --gmail-profile P --apply",
        "preview claim forms: ./bin/claims build-round 3 --dry-run",
        "build claim forms + packets: ./bin/claims build-round 3 --format json",
    ]
    notes_body = "\n".join(
        [
            "- Config: ~/.config/dancing-bear/claims.yaml (--config or $DANCING_BEAR_CLAIMS_CONFIG);",
            "  template config/claims.example.yaml. All personal data lives there, not in the repo.",
            "- Statements: .pdf (needs pdftotext/poppler) or pre-extracted .txt in statements_dir.",
            "- A statement whose per-person total does not tie aborts reconcile (exit 1);",
            "  nothing is written, so no receipt is reported missing off a partial set.",
            "- Matching never crosses groups; amount-differs fallback only for amount_fallback groups.",
            "- Round source of truth: <round dir>/round.yaml (else legacy rows.csv/xlsx).",
            "- build-round needs claim_form: in claims.yaml. Builds in a private staging dir and",
            "  swaps in only if every form verifies; the previous outputs (build-manifest.json)",
            "  are zipped to <round dir>-as-of-<stamp>.zip. Errors give codes/fields, never values.",
            "- round sweep: plan by default; --apply copies new files (sha256-deduped against",
            "  every round's Receipts/, intake/, round.yaml files and sweep.yaml) into",
            "  <round dir>/intake/<PROVIDER>-<date>-<a..>.ext and records them in sweep.yaml",
            "  (guesses unverified). It never writes round.yaml.",
            "- Local only, except round sweep --gmail-profile (Gmail read-only).",
        ]
    )
    return _build_capsule(
        META.app_id,
        META.purpose,
        commands,
        [("Notes", notes_body)] + _tree_and_flow_sections(_cli_tree(), None),
    )


def build_domain_map() -> str:
    return _core_build_domain_map(
        "Top-Level\n"
        "- bin/claims — CLI wrapper (routed through _router.py)\n"
        "- claims/cli.py — CLIApp commands (statements import, reconcile, caps, build-round, round from-legacy/sweep)\n"
        "- claims/config.py — claims.yaml loading + strict validation (config_types/checks/form/sweep)\n"
        "- claims/statements.py — statement text parser, integrity gate, identity dedupe\n"
        "- claims/store.py — statement PDF import (content-hash dedupe)\n"
        "- claims/receipts.py — round.yaml / rows.csv / legacy xlsx loading, grouping\n"
        "- claims/round.py — round.yaml validation; claims/legacy.py — round from-legacy\n"
        "- claims/sweep.py — round sweep (dedupe, intake naming, sweep.yaml);"
        " claims/sweep_sources.py — folder/WhatsApp/Gmail sources\n"
        "- claims/build.py — build-round; claims/swap.py — staging + swap; claims/summary.py\n"
        "- claims/match.py — ordered match passes; claims/status.py — receipt statuses\n"
        "- claims/caps.py — calendar-year cap usage; claims/report.py — reconciliation\n"
        "- claims/tracker.py — workbook writer",
        _cli_tree(),
        None,
    )


def emit_agentic_context(_fmt: str = "text", _compact: bool = False) -> int:
    """Emit agentic capsule. Format/compact params for API consistency."""
    print(build_agentic_capsule())
    return 0
