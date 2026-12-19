"""DOCX sidebar layout resume writer.

Provides two-column sidebar layout with repeating header.

Implementation lives in:
  - docx_sidebar_cells: cell-level formatting primitives
  - docx_sidebar_main: main-column section renderers
  - docx_sidebar_sections: SidebarResumeWriter

This module holds only the ``write_resume_docx_sidebar`` entry point.
"""

from __future__ import annotations

from typing import Any

from .docx_sidebar_sections import SidebarResumeWriter
from .schema import Resume


def write_resume_docx_sidebar(
    resume: Resume,
    template: dict[str, Any],
    out_path: str,
    seed: dict[str, Any] | None = None,
) -> None:
    """Write resume with two-column sidebar layout.

    This function is provided for backward compatibility.
    Prefer using SidebarResumeWriter directly.

    Hands the typed ``Resume`` to ``SidebarResumeWriter``, which keeps only the
    typed object; the sidebar section renderers read candidate data as
    attributes.
    """
    writer = SidebarResumeWriter(resume, template)
    writer.write(out_path, seed)
