"""Agentic capsule builders for the WhatsApp Assistant CLI."""

from __future__ import annotations

from core.agentic import (
    build_capsule as _build_capsule,
)
from core.agentic import (
    build_cli_tree as _build_cli_tree,
)
from core.agentic import (
    build_domain_map as _core_build_domain_map,
)
from core.agentic import (
    cached_parser_loader as _cached_parser_loader,
)
from core.agentic import (
    cli_path_exists as _cli_path_exists,
)
from core.agentic import (
    tree_and_flow_sections as _tree_and_flow_sections,
)

from .meta import META


def _load_parser():
    # Import the CLIApp from cli.main directly. __main__ exposes no
    # build_parser(), so the old call raised AttributeError, which
    # _cached_parser_loader swallowed -- leaving _get_parser() None and
    # _cli_tree()/_flow_map() silently empty.
    from .cli.main import app

    return app.build_parser()


_get_parser = _cached_parser_loader(_load_parser)


def _cli_tree() -> str:
    return _build_cli_tree(_get_parser())


def _flow_map() -> str:
    parser = _get_parser()
    sections = [
        (
            "search",
            [
                "- Local search",
                "  - Search ChatStorage: ./bin/whatsapp search --contains school --limit 20",
            ],
        ),
        (
            "threads",
            [
                "- Chats",
                "  - List chats: ./bin/whatsapp threads --limit 20",
            ],
        ),
        (
            "export",
            [
                "- Export",
                "  - Plan export (writes nothing): ./bin/whatsapp export --chat Family --since 7d --dry-run",
            ],
        ),
        (
            "attachments",
            [
                "- Attachments",
                "  - List media: ./bin/whatsapp attachments --chat Family --since 7d",
                "  - Plan copy (writes nothing): ./bin/whatsapp attachments --chat Family --since 7d --extract-to DIR",
                "  - Output with --extract-to: json/yaml one {attachments, extraction} mapping; csv extraction only",
            ],
        ),
        (
            "summarize",
            [
                "- Summarize",
                "  - Stats only: ./bin/whatsapp summarize --chat Family --since 7d --no-llm",
                "  - Plan job: ./bin/whatsapp summarize --chat Family --since 7d --dry-run",
            ],
        ),
    ]
    lines = [line for path, block in sections if _cli_path_exists(parser, [path]) for line in block]
    return "\n".join(lines)


def build_agentic_capsule() -> str:
    commands = [
        "help: ./bin/whatsapp --help",
        "search text: ./bin/whatsapp search --contains school --limit 20",
        "search contact: ./bin/whatsapp search --contact 'Teacher' --since-days 30",
        "list chats: ./bin/whatsapp threads --limit 20",
        "export chat: ./bin/whatsapp export --chat Family --since 7d --dry-run",
        "list attachments: ./bin/whatsapp attachments --chat Family --since 7d",
        "summarize chat: ./bin/whatsapp summarize --chat Family --since 7d --no-llm",
    ]
    return _build_capsule(
        META.app_id,
        META.purpose,
        commands,
        _tree_and_flow_sections(_cli_tree(), _flow_map()),
    )


def build_domain_map() -> str:
    return _core_build_domain_map(
        "Top-Level\n"
        "- whatsapp/search.py — ChatStorage search helpers, read-only opener\n"
        "- whatsapp/timewindow.py — UTC --since/--until parsing\n"
        "- whatsapp/common.py — shared SENDER_ME/SENDER_THEM, utc_iso\n"
        "- whatsapp/threads.py — chat listing, resolution, transcript loading\n"
        "- whatsapp/export.py — chat export (md/json/csv)\n"
        "- whatsapp/attachments.py — media listing and copy-only extraction\n"
        "- whatsapp/summarize.py — chat stats and summary job",
        _cli_tree(),
        _flow_map(),
    )


def emit_agentic_context(_fmt: str = "text", _compact: bool = False) -> int:
    """Emit the agentic capsule (fmt/compact best-effort)."""
    # Currently only text output is supported; fmt/compact ignored.
    print(build_agentic_capsule())
    return 0
