"""DOCX sidebar layout resume writer.

Provides two-column sidebar layout with repeating header.

This module is a re-export shim. Implementation lives in:
  - docx_sidebar_cells: cell-level formatting primitives
  - docx_sidebar_main: main-column section renderers
  - docx_sidebar_sections: SidebarResumeWriter
"""

from __future__ import annotations

from typing import Any

from .docx_sidebar_cells import (  # noqa: F401
    _remove_cell_borders,
    _render_main_section_heading,
    _render_sidebar_section,
    _set_cell_shading,
)
from .docx_sidebar_main import (  # noqa: F401
    _render_exp_entry,
    _render_main_education,
    _render_main_experience,
    _render_main_presentations,
    _render_main_teaching,
    _render_pres_entry,
)
from .docx_sidebar_sections import SidebarResumeWriter  # noqa: F401
from .schema import Resume


# Backward-compatible function defined here so that
# `@patch("resume.docx_sidebar.SidebarResumeWriter")` resolves correctly.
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
