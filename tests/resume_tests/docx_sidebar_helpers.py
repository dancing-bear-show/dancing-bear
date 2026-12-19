"""Shared cell and writer factories for the docx sidebar coverage tests."""

from __future__ import annotations

from unittest.mock import MagicMock

from resume.schema import Resume


def _make_cell():
    """Return (cell_mock, paragraphs_list) with a tracking add_paragraph."""
    cell = MagicMock()
    paragraphs = []

    def _add_paragraph():
        p = MagicMock()
        runs = []

        def _add_run(text=""):
            r = MagicMock()
            r.text = text
            r.font = MagicMock()
            r.bold = False
            r.italic = False
            runs.append(r)
            return r

        p.add_run = _add_run
        p.paragraph_format = MagicMock()
        p.runs = runs
        paragraphs.append(p)
        return p

    cell.add_paragraph = _add_paragraph
    cell.paragraphs = paragraphs
    return cell, paragraphs


def _make_writer(data=None, template=None):
    """Return a SidebarResumeWriter with a MagicMock doc (no I/O)."""
    from resume.docx_sidebar_sections import SidebarResumeWriter

    if data is None:
        data = {"name": "Jane Doe", "email": "jane@example.com"}
    if template is None:
        template = {"page": {}, "layout": {}, "sections": []}
    writer = SidebarResumeWriter(Resume.from_dict(data), template)
    writer.doc = MagicMock()
    return writer
