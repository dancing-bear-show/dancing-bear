"""Agentic capsule builders for the forms CLI."""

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
        "list widgets: ./bin/forms inspect blank.pdf --format json",
        "draft a spec: ./bin/forms inspect blank.pdf --starter-spec --out-dir ~/forms",
        "check spec vs template: ./bin/forms preflight spec.yaml --strict",
        "check a fill: ./bin/forms validate fill.yaml --strict --format json",
        "check a fill vs output: ./bin/forms validate fill.yaml out.pdf",
        "fill a form: ./bin/forms build fill.yaml --out out.pdf --strict",
    ]
    notes_body = "\n".join(
        [
            "- Spec = one YAML per blank template; fill = one YAML per instance (quote every value).",
            "- No widgets: spec uses inject: (text|comb|checkbox|choice; rects [x0,y0,x1,y1] pt, top-left origin) + pages: [n,..] to keep/reorder template pages; not combinable with fields:. inspect --starter-spec lists page sizes.",
            "- Spec key accept_warnings: [W_NO_LABEL, W_NO_MAX_LEN] keeps those warnings from failing --strict.",
            "- Reports name fields only and never print a fill value.",
            "- Exit: 0 ok, 1 findings, 2 usage, 3 internal. --strict promotes warnings (not W_XFA*).",
            "- build writes only --out, its .forms.json sidecar, .bak/.failed pairs, --render-dir PNGs.",
            "- Outputs and render PNGs contain filled values: handle like the fill file.",
            "- Local only. No network.",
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
        "- bin/forms — CLI wrapper (routed through _router.py)\n"
        "- forms/cli.py — CLIApp commands (inspect, preflight, validate, build)\n"
        "- forms/spec.py — spec parse/load/find/dump + cross-checks; forms/fillfile.py — fill loader\n"
        "- forms/spec_model.py — spec dataclasses; spec_readers.py — YAML readers; spec_builders.py — builders\n"
        "- forms/formats.py — value parse/render; forms/rules.py — PRE checks + rules\n"
        "- forms/report.py — findings, message registry, exit codes\n"
        "- forms/{inspect,names,labels,preflight,writer,readback,build}.py — PDF engine\n"
        "- forms/inject_plan.py — fill -> overlay plan; forms/inject.py — draw, target checks, readback; textmetrics.py — helv widths",
        _cli_tree(),
        None,
    )


def emit_agentic_context(_fmt: str = "text", _compact: bool = False) -> int:
    """Emit agentic capsule. Format/compact params for API consistency."""
    print(build_agentic_capsule())
    return 0
