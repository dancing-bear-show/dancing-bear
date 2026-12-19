"""Simple one-field list section renderers for DOCX resume output.

Provides renderers for sections that delegate directly to render_simple_list:
  - InterestsSectionRenderer, TeachingSectionRenderer, LanguagesSectionRenderer
  - CourseworkSectionRenderer, CertificationsSectionRenderer
  - PresentationsSectionRenderer
"""

from __future__ import annotations

from .docx_links import add_hyperlink, display_url, normalize_link_url
from .docx_list_sections import ListSectionRenderer
from .schema import Resume
from .schema_items import Presentation, PriorityItem, Project


class InterestsSectionRenderer(ListSectionRenderer):
    """Renders interests section."""

    def render(self, resume: Resume, sec: dict | None = None) -> list[str]:
        return self.render_simple_list(resume.interests, sec)


class TeachingSectionRenderer(ListSectionRenderer):
    """Renders teaching/instruction section."""

    def render(self, resume: Resume, sec: dict | None = None) -> list[str]:
        # ``teaching`` is deliberately untyped (schema-design.md §1), so its
        # entries stay raw strings/dicts and take _extract_item_text's dict path.
        return self.render_simple_list(resume.teaching, sec)


class LanguagesSectionRenderer(ListSectionRenderer):
    """Renders languages section with proficiency levels."""

    def render(self, resume: Resume, sec: dict | None = None) -> list[str]:
        # NamedLevelItem resolves the "language" spelling onto `name` at
        # from_dict time; name_keys still declares which spellings this
        # section accepts. See ListSectionRenderer._item_name.
        return self.render_simple_list(
            resume.languages,
            sec,
            name_keys=("name", "language", "title", "label"),
            desc_key="level",
            desc_sep=" — ",
        )


class CourseworkSectionRenderer(ListSectionRenderer):
    """Renders coursework section."""

    def render(self, resume: Resume, sec: dict | None = None) -> list[str]:
        return self.render_simple_list(
            resume.coursework,
            sec,
            name_keys=("name", "course", "title", "label"),
            desc_key="desc",
            desc_sep=" — ",
        )


class CertificationsSectionRenderer(ListSectionRenderer):
    """Renders certifications section."""

    def render(self, resume: Resume, sec: dict | None = None) -> list[str]:
        # ``year`` is the desc field here and is an int in real data;
        # _extract_item_text stringifies it, as the dict path did.
        return self.render_simple_list(
            resume.certifications,
            sec,
            name_keys=("name", "title", "cert", "label"),
            desc_key="year",
            desc_sep=" — ",
        )


class PresentationsSectionRenderer(ListSectionRenderer):
    """Renders presentations/talks section."""

    @staticmethod
    def _format_presentation(pres: Presentation) -> tuple[str, str]:
        """Return (display_line, link_url) for a presentation entry.

        display_line is the plain text (title, event, year). link_url is the
        resolved URL from the `link` field, or empty string if absent.

        The old ``it.get("title") or it.get("name")`` fallback is gone because
        ``Presentation`` now aliases ``name`` onto ``title``, so the spelling
        is resolved once at ``from_dict`` time rather than at every read.
        """
        title = str(pres.title or "").strip()
        event = str(pres.event or "").strip()
        year = str(pres.year or "").strip()
        link = str(pres.link or "").strip()
        parts = [p for p in [title or event, event if title else "", year] if p]
        line = " — ".join(parts)
        url = normalize_link_url(link) if link else ""
        return line, url

    def _render_presentation(self, pres: Presentation, glyph: str) -> str | None:
        """Render a single presentation entry; return display text or None."""
        line, url = self._format_presentation(pres)
        cleaned = self.text.clean_inline(line) if line else ""
        if not cleaned and not url:
            return None
        if cleaned:
            # Normal case: render the title/event/year line, append link if present.
            p = self.bullets.add_bullet_line(cleaned, glyph=glyph)
            if url:
                p.add_run(" ")
                add_hyperlink(p, url, display_url(url))
            return cleaned
        # Link-only: no title/event/year text — render a single hyperlink run
        # (cleaned display of URL) without duplicating the raw URL as plain text.
        #
        # This goes through ``new_bullet_paragraph`` rather than
        # ``add_bullet_line("")`` because it is the minimal primitive that says
        # what is wanted here: a glyph-prefixed paragraph and nothing else.
        # ``add_bullet_line`` is that same primitive plus a text pass, and
        # passing it an empty string asks that pass to do nothing -- which
        # makes the output depend on how the text path treats "", a detail
        # that has already changed once. ``new_bullet_paragraph`` does not
        # depend on it at all.
        link_display = display_url(url)
        p = self.bullets.new_bullet_paragraph(glyph)
        add_hyperlink(p, url, link_display)
        return link_display

    def render(self, resume: Resume, sec: dict | None = None) -> list[str]:
        """Render every presentation entry.

        The pre-migration split between a dict branch and a bare-string branch
        is gone: ``Resume.from_dict`` upgrades a bare string into a
        ``Presentation`` carrying it as ``title``, and that entry formats to
        the same single-part line the string branch produced.
        """
        glyph = self.bullets.resolve_glyph(sec)
        lines: list[str] = []

        for pres in resume.presentations:
            if display := self._render_presentation(pres, glyph):
                lines.append(display)

        return lines


class ProjectsSectionRenderer(ListSectionRenderer):
    """Renders projects section.

    Per project: a bold name line with an optional hyperlink, an optional
    ``desc`` paragraph, optional bullets (keyword-bolded), and an optional
    italic tech line.  Projects whose ``name`` is empty are silently skipped.
    """

    def _normalize_bullets(self, bullets: list[PriorityItem]) -> list[str]:
        """Return non-empty bullet texts, normalized for display."""
        return [
            self.text.normalize_bullet(str(b.text or "").strip())
            for b in bullets
            if str(b.text or "").strip()
        ]

    def _render_project(
        self,
        proj: Project,
        glyph: str,
        keywords: list[str] | None,
    ) -> list[str]:
        """Render one project entry; return display lines (may be empty)."""
        name = str(proj.name or "").strip()
        if not name:
            return []

        lines: list[str] = [name]

        # Name paragraph: bold run + optional hyperlink run.
        link = str(proj.link or "").strip()
        url = normalize_link_url(link) if link else ""
        p = self.doc.add_paragraph()
        name_run = p.add_run(name)
        name_run.bold = True
        if url:
            p.add_run(" ")
            add_hyperlink(p, url, display_url(url))

        # Optional desc paragraph (plain prose).
        desc = str(proj.desc or "").strip()
        if desc:
            cleaned = self.text.clean_inline(desc)
            if cleaned:
                self.doc.add_paragraph(cleaned)

        # Optional bullets with keyword bolding.
        bullet_texts = self._normalize_bullets(proj.bullets)
        if bullet_texts:
            self.bullets.add_bullets(bullet_texts, keywords=keywords, glyph=glyph)

        # Optional tech line (italic).
        tech = str(proj.tech or "").strip()
        if tech:
            tech_p = self.doc.add_paragraph(f"Tech: {tech}")
            for run in tech_p.runs:
                run.italic = True

        return lines

    def render(
        self,
        resume: Resume,
        sec: dict | None = None,
        keywords: list[str] | None = None,
    ) -> list[str]:
        """Render every project entry."""
        glyph = self.bullets.resolve_glyph(sec)
        lines: list[str] = []
        for proj in resume.projects:
            lines.extend(self._render_project(proj, glyph, keywords))
        return lines
