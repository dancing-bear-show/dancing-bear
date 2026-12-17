"""Agentic capsule builders for the drive CLI."""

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
    # Import inside the function so a broken parser cannot poison module import.
    from .cli import app

    return app.build_parser()


_get_parser = _cached_parser_loader(_load_parser)


def _cli_tree() -> str:
    return _core_build_cli_tree(_get_parser())


def build_agentic_capsule() -> str:
    commands = [
        "plan an upload: ./bin/drive upload resume.pdf --folder Resumes --dry-run",
        "upload as-is: ./bin/drive upload resume.pdf resume.docx --folder Resumes",
        "re-upload, same link: ./bin/drive upload resume.pdf --folder Resumes --overwrite",
        "upload + view link: ./bin/drive upload resume.pdf --share anyone",
        "make a folder: ./bin/drive mkdir Resumes",
        "share by link: ./bin/drive share FILE_ID --anyone",
        "share with a person: ./bin/drive share FILE_ID --email a@b.com --role reader",
        "list: ./bin/drive list --folder-id FOLDER_ID --limit 20",
    ]
    notes_body = "\n".join(
        [
            "- Uploads keep the original format. --convert docs|sheets|slides is opt-in.",
            "- --overwrite updates the newest same-name file in the target folder (same link).",
            "- mkdir is idempotent: an existing folder with that name is returned.",
            "- Default role is reader. --anyone is a view-only link; writer is refused for it.",
            "- Scope is drive.file: list/overwrite/mkdir see only files created or opened via",
            "  this OAuth client (credentials.json), including by other tools using that client.",
            "  Config: [drive.<name>] credentials/token in credentials.ini.",
            "- --folder NAME only finds folders created via that client; for one made in the",
            "  Drive UI use --folder-id.",
            "- --no-notify (share --email, upload --share EMAIL) skips Drive's notification email.",
            "- A failed upload stops the batch; earlier rows print plus an action=error row; exit != 0.",
            "- --dry-run prints the plan and makes no API calls (no auth either).",
            "- Output rows: --format json (default) | table | csv | yaml.",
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
        "- bin/drive — CLI wrapper (routed through _router.py)\n"
        "- drive/cli.py — CLIApp commands (upload, mkdir, share, list)\n"
        "- drive/client.py — Drive v3 operations over an injected service; DriveFile dataclasses\n"
        "- drive/auth.py — [drive.<name>] profile paths, drive.file scope token handling",
        _cli_tree(),
        None,
    )


def emit_agentic_context(_fmt: str = "text", _compact: bool = False) -> int:
    """Emit agentic capsule. Format/compact params for API consistency."""
    print(build_agentic_capsule())
    return 0
