"""Complex entry section renderers for DOCX resume output.

Extracted from docx_sections. Provides:
  - _ExperienceRenderOpts: bundled rendering options dataclass
  - ExperienceSectionRenderer: experience/work history renderer
  - EducationSectionRenderer: education section renderer
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from .docx_header import DATES_RIGHT_LAYOUT, HeaderRenderer
from .docx_list_sections import ListSectionRenderer
from .render_config import HeaderLineConfig, config_flag
from .schema import Resume
from .schema_items import ExperienceEntry, PriorityItem

_logger = logging.getLogger(__name__)


def _warn(msg: str) -> None:
    """Emit a renderer warning.

    Keeps the ``resume:`` prefix the CLI has always printed, so the text a
    user sees is unchanged now that these go through logging.
    """
    _logger.warning("resume: %s", msg)


INLINE_LAYOUT = "inline"

_MONTH_YEAR = re.compile(
    r"^(January|February|March|April|May|June|July|August|September|October|November|December)"
    r"\s+(\d{4})$"
)


def abbreviate_month(text: str) -> str:
    """Abbreviate ``"<FullMonth> <Year>"`` to ``"<Mon> <Year>"``.

    Anything else (``"Present"``, bare years, already-short months) is
    returned unchanged.
    """
    m = _MONTH_YEAR.match(text.strip())
    if not m:
        return text
    return f"{m.group(1)[:3]} {m.group(2)}"


@dataclass
class _ExperienceRenderOpts:
    """Bundled rendering options for experience entries."""

    role_style: str = "Normal"
    max_bullets: int = 999
    recent_roles_count: int = 0
    recent_max_bullets: int = 999
    prior_max_bullets: int = 999
    header_layout: str = INLINE_LAYOUT
    abbreviate_months: bool = False
    bullet_hanging_indent: bool = False
    role_space_before_pt: float = 0

    @classmethod
    def from_cfg(cls, cfg: dict[str, Any]) -> _ExperienceRenderOpts:
        """Build from a section config dict.

        ``bullet_style`` is deliberately not read. It used to name a Word list
        style for experience bullets, which is what let this section render at
        a different left edge from the rest of the document; there is now one
        bullet mechanism and no style to choose. The key is ignored rather than
        rejected so existing templates keep loading.
        """
        max_bullets = int(cfg.get("max_bullets", 999))
        layout = str(cfg.get("header_layout") or INLINE_LAYOUT)
        if layout not in (INLINE_LAYOUT, DATES_RIGHT_LAYOUT):
            _warn(f"template header_layout={layout!r} is not supported; using inline")
            layout = INLINE_LAYOUT
        return cls(
            role_style=str(cfg.get("role_style", "Normal")),
            max_bullets=max_bullets,
            recent_roles_count=int(cfg.get("recent_roles_count", 0) or 0),
            recent_max_bullets=int(cfg.get("recent_max_bullets", max_bullets)),
            prior_max_bullets=int(cfg.get("prior_max_bullets", max_bullets)),
            header_layout=layout,
            abbreviate_months=config_flag(cfg, "abbreviate_months", False),
            bullet_hanging_indent=config_flag(cfg, "bullet_hanging_indent", False),
            role_space_before_pt=float(cfg.get("role_space_before_pt", 0) or 0),
        )


class ExperienceSectionRenderer(ListSectionRenderer):
    """Renders experience/work history section."""

    def __init__(self, doc, page_cfg: dict[str, Any] | None = None):
        super().__init__(doc, page_cfg)
        self.headers = HeaderRenderer(doc)
        self._headers_printed = 0

    def render(
        self,
        resume: Resume,
        sec: dict[str, Any] | None = None,
        keywords: list[str] | None = None,
    ) -> None:
        items = resume.experience
        cfg = sec or {}
        max_items = int(cfg.get("max_items", 999))
        opts = _ExperienceRenderOpts.from_cfg(cfg)

        if len(items) > max_items:
            dropped = items[max_items:]
            names = ", ".join(
                str(e.company or e.title or f"entry {max_items + i + 1}")
                for i, e in enumerate(dropped)
            )
            _warn(
                f"template max_items={max_items} dropped {len(dropped)} of"
                f" {len(items)} experience entries: {names}"
            )

        # Spacing goes before every printed header except the first. Counting
        # printed headers, not entries, keeps a header-less first entry from
        # pushing space onto the top of the section.
        self._headers_printed = 0
        for idx, e in enumerate(items[:max_items]):
            self._render_experience_entry(e, idx, cfg, keywords, opts)

    def _render_experience_entry(
        self,
        e: ExperienceEntry,
        idx: int,
        cfg: dict[str, Any],
        keywords: list[str] | None,
        opts: _ExperienceRenderOpts,
    ):
        """Render a single experience entry."""
        title = str(e.title or "").strip()
        company = str(e.company or "").strip()
        loc_txt = str(e.location or "").strip()
        span = self._format_date_span(e, abbreviate=opts.abbreviate_months)

        if title or company:
            self.headers.add_header_line(
                HeaderLineConfig(
                    title_text=title,
                    company_text=company,
                    loc_text=loc_txt,
                    span_text=span,
                    style=opts.role_style,
                    layout=opts.header_layout,
                    space_before_pt=opts.role_space_before_pt if self._headers_printed else 0,
                ),
                sec=cfg,
            )
            self._headers_printed += 1

        # Determine per-role bullet limit
        per_role_limit = self._calculate_bullet_limit(
            idx,
            opts.max_bullets,
            opts.recent_roles_count,
            opts.recent_max_bullets,
            opts.prior_max_bullets,
        )

        # Warn when bullets will be truncated. Name the setting that actually
        # applied to THIS role — recent roles are capped by recent_max_bullets
        # and older ones by prior_max_bullets, so reporting a fixed name would
        # send someone editing the wrong knob.
        raw_bullets = e.bullets
        if len(raw_bullets) > per_role_limit:
            role_name = company or title or f"role at index {idx}"
            limit_name = (
                "recent_max_bullets" if idx < opts.recent_roles_count else "prior_max_bullets"
            )
            _warn(
                f"template {limit_name}={per_role_limit} truncated"
                f" {role_name} from {len(raw_bullets)} to {per_role_limit} bullets"
            )

        # Render bullets
        bullets = self._normalize_bullets(raw_bullets, per_role_limit)
        if bullets:
            self.bullets.add_bullets(
                bullets,
                keywords=keywords,
                glyph=self.bullets.resolve_glyph(cfg),
                hanging_indent=opts.bullet_hanging_indent,
            )

    def _format_date_span(self, e: ExperienceEntry, *, abbreviate: bool = False) -> str:
        """Format the date span for an experience entry."""
        start_txt = str(e.start or "")
        end_txt = str(e.end or "")
        if abbreviate:
            start_txt = abbreviate_month(start_txt)
            end_txt = abbreviate_month(end_txt)

        if start_txt and end_txt:
            return f"{self._normalize_present(start_txt)} – {self._normalize_present(end_txt)}"
        if start_txt:
            return f"{self._normalize_present(start_txt)} – Present"
        if end_txt:
            return self._normalize_present(end_txt)
        return ""

    def _normalize_present(self, text: str) -> str:
        """Normalize 'present' variants to consistent format."""
        if text.lower() in ("present", "current", "now"):
            return "Present"
        return text

    def _calculate_bullet_limit(
        self,
        idx: int,
        max_bullets: int,
        recent_roles_count: int,
        recent_max_bullets: int,
        prior_max_bullets: int,
    ) -> int:
        """Calculate the bullet limit for this role based on recency."""
        if not recent_roles_count:
            return max_bullets
        if idx < recent_roles_count:
            return min(max_bullets, recent_max_bullets)
        return min(max_bullets, prior_max_bullets)

    def _normalize_bullets(self, bullets: list[PriorityItem], limit: int) -> list[str]:
        """Normalize bullet items to strings, dropping blanks.

        All three spellings the dict path searched -- ``text``, ``line`` and
        ``name`` -- are ``PriorityItem``'s aliases for ``text``, so the schema
        resolves them at from_dict time and only the canonical field is read.
        """
        result: list[str] = []
        for b in bullets[:limit]:
            bt = str(b.text or "").strip()
            if bt:
                result.append(self.text.normalize_bullet(bt))
        return result


class EducationSectionRenderer(ListSectionRenderer):
    """Renders education section."""

    def __init__(self, doc, page_cfg: dict[str, Any] | None = None):
        super().__init__(doc, page_cfg)
        self.headers = HeaderRenderer(doc)

    def render(self, resume: Resume, sec: dict[str, Any] | None = None):
        for ed in resume.education:
            degree = str(ed.degree or "").strip()
            institution = str(ed.institution or "").strip()
            # `year` is an int in real data; str() here matches the dict path,
            # and the schema stores it uncoerced so the value is unchanged.
            year = str(ed.year or "").strip()

            if degree or institution or year:
                self.headers.add_header_line(
                    HeaderLineConfig(
                        title_text=degree,
                        company_text=institution,
                        span_text=year,
                    ),
                    sec=sec,
                )
