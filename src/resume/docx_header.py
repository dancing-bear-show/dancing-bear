"""Header rendering for resume DOCX output.

Provides HeaderRenderer for experience and education entry headers.
"""

from __future__ import annotations

from typing import Any

from docx.enum.text import WD_TAB_ALIGNMENT

from .docx_styles import StyleManager
from .render_config import HeaderLineConfig, MetaRunConfig, config_flag

# ``header_layout`` value that right-aligns dates; anything else is inline.
DATES_RIGHT_LAYOUT = "dates_right"


class HeaderRenderer:
    """Renders header lines for experience and education entries."""

    def __init__(self, doc):
        self.doc = doc
        self.styles = StyleManager()

    def _parse_meta_pt(self, cfg: dict[str, Any]) -> float | None:
        """Parse meta_pt from config, returning None if invalid."""
        val = cfg.get("meta_pt")
        if not val:
            return None
        try:
            return float(val)
        except (ValueError, TypeError):
            return None

    def _add_bold_colored_run(self, p, text: str, color: str | None):
        """Add a bold run with an optional color applied."""
        r = p.add_run(text)
        r.bold = True
        self.styles.apply_run_color(r, color)
        return r

    def _add_meta_run(self, p, text: str, cfg: MetaRunConfig):
        """Add a metadata run (location or duration) with optional brackets."""
        p.add_run(" — ")
        if cfg.brackets:
            p.add_run(cfg.open_br)
        r = p.add_run(text)
        if cfg.italic:
            r.italic = True
        self.styles.apply_run_size(r, cfg.meta_pt)
        self.styles.apply_run_color(r, cfg.color)
        if cfg.brackets:
            p.add_run(cfg.close_br)

    def _text_width(self):
        """Width between the left and right margins of the first section.

        Resumes are single-section today. A multi-section document (say, a
        landscape page) would need the section the paragraph lands in instead.
        """
        sec = self.doc.sections[0]
        return sec.page_width - sec.left_margin - sec.right_margin

    def _fill_dates_right(
        self,
        p,
        c: HeaderLineConfig,
        item_color: str | None,
        dur_color: str | None,
        meta_pt: float | None,
    ) -> None:
        """Fill ``p`` as ``Title, Company<TAB>Dates`` with dates at the right margin.

        Location is not shown and dates carry no brackets. Without dates no
        tab or tab stop is emitted.
        """
        if c.title_text:
            self._add_bold_colored_run(p, c.title_text, item_color)
        if c.title_text and c.company_text:
            p.add_run(", ")
        if c.company_text:
            self._add_bold_colored_run(p, c.company_text, item_color)
        if not c.span_text:
            return
        p.paragraph_format.tab_stops.add_tab_stop(self._text_width(), WD_TAB_ALIGNMENT.RIGHT)
        p.add_run("\t")
        r = p.add_run(c.span_text)
        self.styles.apply_run_size(r, meta_pt)
        self.styles.apply_run_color(r, dur_color)

    def add_header_line(
        self,
        content: HeaderLineConfig | None = None,
        *,
        sec: dict[str, Any] | None = None,
    ):
        """Add a formatted header line.

        Format: Title at Company — [Location] — (Duration)

        Args:
            content: Text and style fields for the header. Defaults to HeaderLineConfig().
            sec: Section config dict (colors, bracket flags, etc.).
        """
        c = content or HeaderLineConfig()
        cfg = sec or {}
        p = self.doc.add_paragraph(style=c.style)
        self.styles.tight_paragraph(p, before_pt=c.space_before_pt, after_pt=0)
        self.styles.flush_left(p)

        item_color = cfg.get("item_color") or cfg.get("header_color")
        loc_color = cfg.get("location_color") or item_color
        dur_color = cfg.get("duration_color") or cfg.get("location_color") or item_color
        meta_pt = self._parse_meta_pt(cfg)

        if c.layout == DATES_RIGHT_LAYOUT:
            self._fill_dates_right(p, c, item_color, dur_color, meta_pt)
            return p

        # Title
        if c.title_text:
            self._add_bold_colored_run(p, c.title_text, item_color)

        # Company
        if c.title_text and c.company_text:
            p.add_run(" at ")
        if c.company_text:
            self._add_bold_colored_run(p, c.company_text, item_color)

        # Location
        if c.loc_text:
            self._add_meta_run(
                p,
                c.loc_text,
                MetaRunConfig(
                    brackets=config_flag(cfg, "location_brackets", True),
                    open_br="[",
                    close_br="]",
                    meta_pt=meta_pt,
                    color=loc_color,
                    italic=True,
                ),
            )

        # Duration
        if c.span_text:
            self._add_meta_run(
                p,
                c.span_text,
                MetaRunConfig(
                    brackets=config_flag(cfg, "duration_brackets", True),
                    open_br="(",
                    close_br=")",
                    meta_pt=meta_pt,
                    color=dur_color,
                ),
            )

        return p

    def add_group_title(
        self,
        title: str,
        sec: dict[str, Any] | None = None,
    ):
        """Add a group/category title with optional background."""
        title = (title or "").strip()
        if not title:
            return None

        cfg = sec or {}
        p = self.doc.add_paragraph()
        self.styles.tight_paragraph(p, after_pt=0)
        self.styles.flush_left(p)

        gt_color = cfg.get("group_title_color")
        gt_bg = cfg.get("group_title_bg") or cfg.get("title_bg")

        r = p.add_run(title)
        r.bold = True

        # Apply background shading
        bg_rgb = self.styles.parse_hex_color(gt_bg)
        if bg_rgb:
            self.styles.apply_shading(p, bg_rgb)
            if not gt_color:
                gt_color = self.styles.auto_contrast_color(bg_rgb)

        # Apply text color
        txt_color = gt_color or cfg.get("item_color") or cfg.get("title_color")
        self.styles.apply_run_color(r, txt_color)

        return p
