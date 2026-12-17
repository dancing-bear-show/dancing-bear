"""DOCX resume writer.

Renders resume data to DOCX format using templates and styling configuration.

This module provides backward-compatible entry points for resume generation.
For new code, prefer using the class-based API:

    from resume.docx_base import create_resume_writer
    writer = create_resume_writer(data, template)
    writer.write(out_path)
"""

from __future__ import annotations

from typing import Any

from .docx_base import get_contact_field
from .docx_links import (
    normalize_link_url,
)
from .docx_links import (
    render_contact_runs as _render_contact_runs,
)
from .docx_standard import (
    SECTION_RENDERERS,
    SECTIONS_WITH_KEYWORDS,
    _section_has_data,
)
from .docx_styles import (
    _apply_paragraph_shading,
    _flush_left,
    _format_link_display,
    _format_phone_display,
    _parse_hex_color,
    _tight_paragraph,
)
from .io_utils import safe_import
from .schema import Resume

SECTION_SYNONYMS = {
    "summary": {"summary", "profile", "about"},
    "skills": {"skills", "technical skills"},
    "technologies": {"technologies", "technology", "tools"},
    "experience": {"experience", "work history", "employment"},
    "education": {"education", "academics"},
}


def _match_section_key(title: str) -> str | None:
    t = title.strip().lower()
    for key, names in SECTION_SYNONYMS.items():
        if t in names:
            return key
    return None


def _get_header_level(sec: dict[str, Any] | None, page_cfg: dict[str, Any] | None) -> int:
    try:
        if sec:
            sec_level = sec.get("header_level")
            if isinstance(sec_level, int):
                return int(sec_level)
        if page_cfg:
            page_level = page_cfg.get("header_level")
            if isinstance(page_level, int):
                return int(page_level)
    except Exception:  # nosec B110 - invalid header_level
        pass
    return 1


def _extract_experience_locations(resume: Resume) -> list[str]:
    """Extract unique location strings from experience entries.

    ``location`` is declared ``str`` but the schema stores whatever the source
    file supplied, so an explicit ``"location": null`` survives as ``None``.
    Coerce before stripping, as the pre-migration dict read did.
    """
    locs = [str(e.location or "").strip() for e in resume.experience]
    return list(dict.fromkeys([loc for loc in locs if loc]))


def _get_contact_field(resume: Resume, field: str) -> Any:
    """Get a contact field from the resume or its nested contact dict."""
    return get_contact_field(resume, field)


def _collect_link_extras(resume: Resume) -> list[str]:
    """Collect formatted link extras (website, linkedin, github, links list)."""
    return [display for display, _url in _collect_link_extra_items(resume)]


def _collect_link_extra_items(resume: Resume) -> list[tuple[str, str]]:
    """Collect link extras as (display, url) pairs for hyperlink rendering."""
    items: list[tuple[str, str]] = []
    for field in ["website", "linkedin", "github"]:
        val = _get_contact_field(resume, field)
        if val:
            items.append((_format_link_display(val), normalize_link_url(val)))
    links_list = _get_contact_field(resume, "links") or []
    for val in links_list if isinstance(links_list, list) else []:
        if isinstance(val, str) and val.strip():
            items.append((_format_link_display(val), normalize_link_url(val)))
    return items


def _apply_page_styles(doc, page_cfg: dict[str, Any]) -> None:
    """Apply compact page styles (margins and fonts)."""
    from .docx_base import apply_page_styles_to_doc

    apply_page_styles_to_doc(doc, page_cfg)


def _set_document_metadata(doc, resume: Resume, template: dict[str, Any]) -> None:
    """Set document core properties (title, author, keywords)."""
    from .docx_base import set_document_metadata_on_doc

    page_cfg = template.get("page") or {}
    set_document_metadata_on_doc(doc, resume, page_cfg)


def _center_paragraph(para) -> None:
    """Center a paragraph and remove indents."""
    from .docx_styles import StyleManager

    StyleManager.center_paragraph(para)


def _render_document_header(doc, resume: Resume) -> None:
    """Render the name, headline, and contact line at the top of the resume."""
    name = _get_contact_field(resume, "name")
    headline = _get_contact_field(resume, "headline")
    email = _get_contact_field(resume, "email")
    phone = _get_contact_field(resume, "phone")
    display_phone = _format_phone_display(phone) if phone else ""
    location = _get_contact_field(resume, "location")

    if name:
        doc.add_heading(name, level=0)
        _tight_paragraph(doc.paragraphs[-1], after_pt=2)
        _center_paragraph(doc.paragraphs[-1])

    if headline:
        p_head = doc.add_paragraph(str(headline))
        _tight_paragraph(p_head, after_pt=2)
        _center_paragraph(p_head)

    # Contact line: email (mailto: hyperlink) | phone | location | link extras
    plain_parts = [p for p in [display_phone, location] if p]
    link_items = _collect_link_extra_items(resume)

    has_content = email or plain_parts or link_items
    if has_content:
        p = doc.add_paragraph()
        _tight_paragraph(p, after_pt=6)
        _center_paragraph(p)
        _render_contact_runs(p, email, plain_parts, link_items)


def _resolve_sections(
    template: dict[str, Any], structure: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """Resolve section order and configuration from template/structure."""
    sections = template.get("sections") or []

    if structure and isinstance(structure.get("order"), list):
        order_keys: list[str] = structure.get("order", [])
        key_to_title: dict[str, str] = structure.get("titles", {})
        tpl_by_key = {sec.get("key"): sec for sec in sections if sec.get("key")}
        sections = [
            {**tpl_by_key.get(k, {"key": k, "title": key_to_title.get(k, k.title())})}
            for k in order_keys
            if k in tpl_by_key or key_to_title.get(k)
        ]

    return sections


def _render_section_heading(doc, title: str, template: dict[str, Any]) -> None:
    """Render a section heading with optional shading."""
    if not title:
        return
    doc.add_heading(str(title), level=1)
    _tight_paragraph(doc.paragraphs[-1], before_pt=6, after_pt=2)
    _flush_left(doc.paragraphs[-1])
    page_h1_bg = (template.get("page") or {}).get("h1_bg") or (template.get("page") or {}).get(
        "heading_bg"
    )
    bg_rgb = _parse_hex_color(page_h1_bg)
    if bg_rgb:
        _apply_paragraph_shading(doc.paragraphs[-1], bg_rgb)


def write_resume_docx(
    resume: Resume,
    template: dict[str, Any],
    out_path: str,
    seed: dict[str, Any] | None = None,
    structure: dict[str, Any] | None = None,
) -> None:
    """Write resume to DOCX format.

    This is the main entry point for backward compatibility.
    For new code, prefer using create_resume_writer() from docx_base.

    Takes a typed ``Resume`` and passes it straight down: every render module
    on this path now reads candidate data as attributes, so nothing below needs
    a lowered dict. Typing the entry point rather than each caller means the
    CLI, the golden harness, and the tests all hand over the same object, so a
    caller can no longer feed the renderer a dict that never went through the
    schema.

    Args:
        resume: Typed candidate data (name, experience, education, etc.)
        template: Template configuration (sections, page styles, etc.)
        out_path: Output file path
        seed: Optional seed data (keywords, etc.)
        structure: Optional structure override for section order
    """
    # Check for sidebar layout and delegate to appropriate writer
    layout_cfg = template.get("layout") or {}
    if layout_cfg.get("type") == "sidebar":
        from .docx_sidebar import write_resume_docx_sidebar

        return write_resume_docx_sidebar(resume, template, out_path, seed)

    # Standard single-column layout
    docx = safe_import("docx")
    if not docx:
        raise RuntimeError("Rendering DOCX requires python-docx; install python-docx.")

    from docx import Document

    doc = Document()
    page_cfg = template.get("page") or {}

    # Apply page styles, metadata, and header
    _apply_page_styles(doc, page_cfg)
    _set_document_metadata(doc, resume, template)
    _render_document_header(doc, resume)

    # Extract keywords from seed
    keywords = []
    if seed and isinstance(seed.get("keywords"), list):
        keywords = [str(k) for k in seed.get("keywords", [])]

    sections = _resolve_sections(template, structure)
    _render_sections(doc, template, resume, sections, keywords)
    doc.save(out_path)
    return None


def _render_sections(
    doc,
    template: dict[str, Any],
    resume: Resume,
    sections: list[dict[str, Any]],
    keywords: list[str] | None,
) -> None:
    """Render all sections into the document, skipping unrenderable or empty ones.

    Section renderers take the typed ``Resume`` and read candidate data as
    attributes; none of them lower it back to a mapping.

    The heading is emitted only after both skip checks pass, so a section that
    draws no body never leaves a bare heading behind. This mirrors
    ``StandardResumeWriter._render_section`` exactly: the two entry points build
    the same layout, so a guard on only one of them means the CLI
    (``cmd_render`` -> ``write_resume_docx`` -> here) renders differently from
    the factory path that the class-based API and most tests exercise.
    """
    page_cfg = template.get("page") or {}
    for sec in sections:
        key = sec.get("key")
        if not key:
            continue

        # Skip sections with no registered renderer (e.g. "unknown_key").
        renderer_class = SECTION_RENDERERS.get(key)
        if renderer_class is None:
            continue

        # Skip sections whose data is absent or empty.
        if not _section_has_data(key, resume):
            continue

        title = sec.get("title") or (key.title() if isinstance(key, str) else "")
        _render_section_heading(doc, title, template)
        renderer = renderer_class(doc, page_cfg)
        if key in SECTIONS_WITH_KEYWORDS:
            renderer.render(resume, sec, keywords)
        else:
            renderer.render(resume, sec)
