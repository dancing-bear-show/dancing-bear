"""Main-column section rendering for the DOCX sidebar resume layout.

Provides:
  - _render_main_education, _render_exp_entry, _render_main_experience
  - _render_main_teaching, _render_pres_entry, _render_main_presentations
  - _render_proj_entry, _render_main_projects
  - _item_text: a sidebar item's display text, shared with the writer
The two-column writer class lives in docx_sidebar_sections.
"""

from __future__ import annotations

from typing import Any

from docx.shared import Inches, Pt, RGBColor

from .docx_bullets import bold_text_in_paragraph
from .docx_links import add_hyperlink, display_url, normalize_link_url
from .docx_sidebar_cells import _add_indented_run, _render_edu_meta
from .docx_styles import TextFormatter, _parse_hex_color, _tight_paragraph
from .render_config import IndentedRunStyle
from .schema import Resume
from .schema_base import _Item
from .schema_items import ExperienceEntry, Presentation, PriorityItem, Project


def _add_colored_bullet_run(p, bullet_color: str) -> None:
    """Add a bullet glyph run to a paragraph, colored if a valid hex color is given."""
    bullet_run = p.add_run("• ")
    bullet_rgb = _parse_hex_color(bullet_color)
    if bullet_rgb:
        bullet_run.font.color.rgb = RGBColor(*bullet_rgb)


def _item_text(item: _Item) -> str:
    """Return a sidebar item's display text: its own primary field.

    These renderers do not share one primary field -- summary entries and
    experience bullets are ``PriorityItem`` and carry their prose in ``text``,
    while skill items are ``SkillGroupItem`` and carry it in ``name`` -- so the
    field is read off the item's own type rather than hardcoded.

    Reading the resolved field is what makes alias-keyed entries render. The
    pre-migration code was ``x.get("text", x)``: it honoured ONE literal key and
    otherwise fell back to the whole mapping, which python-docx stringified by
    iterating -- yielding the concatenation of exactly the keys that entry
    carried, in input order. So the garbage string identifies the whole input
    shape, not just the alias::

        {"line": "prose", "priority": 2}     -> "linepriority"
        {"line": "prose"}                    -> "line"
        {"label": "Cloud", "desc": "x"}      -> "labeldesc"
        {"label": "Cloud"}                   -> "label"

    Canonical spellings broke identically once the keyed read missed --
    ``{"name": "Cloud", "desc": "x"}`` on a skill item rendered "namedesc" --
    so this was never alias-specific. What the aliases add is that the schema
    already resolves them (``line``/``name`` onto ``PriorityItem.text``,
    ``title``/``label`` onto ``SkillGroupItem.name``) and the old replay threw
    that resolution away. An item with no resolved text yields ``""`` rather
    than a repr.
    """
    primary = type(item)._primary_field()
    if not primary:
        return ""
    return str(getattr(item, primary, "") or "")


def _render_main_education(cell, resume: Resume, page_cfg: dict[str, Any], sec: dict[str, Any] | None = None) -> None:  # nosec - sec kept for API compatibility  # fmt: skip
    """Render education in main column."""
    bullet_color = page_cfg.get("main_bullet_color", "#4A90A4")

    for edu in resume.education:
        degree = edu.degree
        institution = edu.institution
        year = edu.year

        p = cell.add_paragraph()
        _add_colored_bullet_run(p, bullet_color)

        deg_run = p.add_run(degree)
        deg_run.bold = True
        deg_run.font.size = Pt(page_cfg.get("body_pt", 10))
        _tight_paragraph(p, after_pt=0)
        _render_edu_meta(cell, institution, year, page_cfg)


def _render_exp_entry(
    cell, exp: ExperienceEntry, page_cfg: dict[str, Any], bullet_color: str, max_bullets: int
) -> None:
    """Render a single experience entry."""
    title = exp.title
    company = exp.company
    start = exp.start
    end = exp.end
    # Open-ended roles read "Start – Present", matching the rest of the render
    # path. This used to hardcode the Spanish "presente": the sidebar's Spanish
    # section titles are overridable defaults, but that word was not, so an
    # English resume rendered one untranslatable Spanish token. Reusing
    # TextFormatter also normalizes end values like "now"/"current".
    span = TextFormatter.format_date_span(start, end)
    bullets = exp.bullets

    p = cell.add_paragraph()
    _add_colored_bullet_run(p, bullet_color)
    title_run = p.add_run(title)
    title_run.bold = True
    title_run.font.size = Pt(page_cfg.get("body_pt", 10))
    if span:
        span_run = p.add_run(f"  {span}")
        span_run.font.size = Pt(page_cfg.get("meta_pt", 9))
        span_rgb = _parse_hex_color("#666666")
        if span_rgb:
            span_run.font.color.rgb = RGBColor(*span_rgb)
    _tight_paragraph(p, after_pt=0)

    if company:
        p2 = cell.add_paragraph()
        p2.paragraph_format.left_indent = Inches(0.25)
        comp_run = p2.add_run(company)
        comp_run.italic = True
        comp_run.font.size = Pt(page_cfg.get("meta_pt", 9))
        comp_rgb = _parse_hex_color("#666666")
        if comp_rgb:
            comp_run.font.color.rgb = RGBColor(*comp_rgb)
        _tight_paragraph(p2, after_pt=2)

    for b in bullets[:max_bullets]:
        text = _item_text(b)
        p3 = cell.add_paragraph()
        p3.paragraph_format.left_indent = Inches(0.25)
        run = p3.add_run(text)
        run.font.size = Pt(page_cfg.get("body_pt", 10) - 1)
        _tight_paragraph(p3, after_pt=1)


def _render_main_experience(
    cell, resume: Resume, page_cfg: dict[str, Any], sec: dict[str, Any]
) -> None:
    """Render experience in main column."""
    bullet_color = page_cfg.get("main_bullet_color", "#4A90A4")
    max_bullets = sec.get("recent_max_bullets", 3)
    for exp in resume.experience:
        _render_exp_entry(cell, exp, page_cfg, bullet_color, max_bullets)


def _render_main_teaching(cell, resume: Resume, page_cfg: dict[str, Any], sec: dict[str, Any] | None = None) -> None:  # nosec - sec kept for API compatibility  # fmt: skip
    """Render teaching in main column (uppercase titles with institution below)."""
    teaching = resume.teaching

    for item in teaching:
        text = item.get("text", item) if isinstance(item, dict) else item
        if "(" in text and text.endswith(")"):
            parts = text.rsplit("(", 1)
            title = parts[0].strip()
            institution = parts[1].rstrip(")")
        else:
            title = text
            institution = ""

        p = cell.add_paragraph()
        run = p.add_run(title.upper())
        run.bold = True
        run.font.size = Pt(page_cfg.get("body_pt", 10))
        _tight_paragraph(p, after_pt=0)

        if institution:
            p2 = cell.add_paragraph()
            run2 = p2.add_run(institution)
            run2.italic = True
            run2.font.size = Pt(page_cfg.get("meta_pt", 9))
            inst_rgb = _parse_hex_color("#666666")
            if inst_rgb:
                run2.font.color.rgb = RGBColor(*inst_rgb)
            _tight_paragraph(p2, after_pt=6)


def _render_pres_entry(
    cell, pres: Presentation, page_cfg: dict[str, Any], bullet_color: str
) -> None:
    """Render a single presentation entry."""
    title = pres.title
    authors = pres.authors
    event = pres.event
    note = pres.note

    p = cell.add_paragraph()
    _add_colored_bullet_run(p, bullet_color)
    title_run = p.add_run(title)
    title_run.bold = True
    title_run.font.size = Pt(page_cfg.get("body_pt", 10))
    _tight_paragraph(p, after_pt=0)

    p2 = (
        _add_indented_run(cell, authors, page_cfg, IndentedRunStyle(italic=True))
        if authors
        else None
    )
    p3 = (
        _add_indented_run(cell, event, page_cfg, IndentedRunStyle(size_offset=-1, color="#888888"))
        if event
        else None
    )

    if note:
        _add_indented_run(
            cell, note, page_cfg, IndentedRunStyle(italic=True, size_offset=-1, after_pt=4)
        )
    else:
        if p3:
            p3.paragraph_format.space_after = Pt(4)
        elif p2:
            p2.paragraph_format.space_after = Pt(4)


def _render_main_presentations(cell, resume: Resume, page_cfg: dict[str, Any], sec: dict[str, Any] | None = None) -> None:  # nosec - sec kept for API compatibility  # fmt: skip
    """Render presentations/publications in main column."""
    bullet_color = page_cfg.get("main_bullet_color", "#4A90A4")
    for pres in resume.presentations:
        _render_pres_entry(cell, pres, page_cfg, bullet_color)


def _render_proj_bullets(
    cell, bullets: list[PriorityItem], keywords: list[str] | None, body_pt: float
) -> None:
    """Render normalised, keyword-bolded bullet paragraphs for a project entry."""
    for b in bullets:
        text = TextFormatter.normalize_bullet(str(b.text or "").strip())
        if not text:
            continue
        p = cell.add_paragraph()
        p.paragraph_format.left_indent = Inches(0.25)
        bold_text_in_paragraph(p, text, keywords)
        for run in p.runs:
            run.font.size = Pt(body_pt - 1)
        _tight_paragraph(p, after_pt=1)


def _render_proj_entry(
    cell,
    proj: Project,
    page_cfg: dict[str, Any],
    bullet_color: str,
    keywords: list[str] | None = None,
) -> None:
    """Render a single project entry in the sidebar main column.

    Brought to parity with :class:`~resume.docx_sections_simple.ProjectsSectionRenderer`:
    the ``link`` field is rendered as a hyperlink, bullets are normalised before
    display, and keyword bolding is applied when *keywords* are provided.
    """
    name = str(proj.name or "").strip()
    if not name:
        return

    body_pt: float = page_cfg.get("body_pt", 10)

    # Name paragraph: bold run + optional hyperlink (mirrors standard renderer).
    p = cell.add_paragraph()
    _add_colored_bullet_run(p, bullet_color)
    name_run = p.add_run(name)
    name_run.bold = True
    name_run.font.size = Pt(body_pt)
    link = str(proj.link or "").strip()
    url = normalize_link_url(link) if link else ""
    if url:
        p.add_run(" ")
        add_hyperlink(p, url, display_url(url))
    _tight_paragraph(p, after_pt=0)

    desc = str(proj.desc or "").strip()
    if desc:
        _add_indented_run(cell, desc, page_cfg, IndentedRunStyle())

    _render_proj_bullets(cell, proj.bullets, keywords, body_pt)

    tech = str(proj.tech or "").strip()
    if tech:
        _add_indented_run(
            cell,
            f"Tech: {tech}",
            page_cfg,
            IndentedRunStyle(italic=True, size_offset=-1, after_pt=4),
        )


def _render_main_projects(cell, resume: Resume, page_cfg: dict[str, Any], sec: dict[str, Any] | None = None, keywords: list[str] | None = None) -> None:  # nosec - sec kept for API compatibility  # fmt: skip
    """Render projects in main column with optional keyword bolding."""
    bullet_color = page_cfg.get("main_bullet_color", "#4A90A4")
    for proj in resume.projects:
        _render_proj_entry(cell, proj, page_cfg, bullet_color, keywords=keywords)
