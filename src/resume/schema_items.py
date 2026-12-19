"""Item dataclasses for the typed resume schema.

Every section entry type (summary/experience bullets, skills, education,
presentations, projects, ...) built on :class:`resume.schema_base._Item`.
:class:`resume.schema.Resume` composes them; see that module for the
round-trip contract.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, ClassVar

from .schema_base import _Item, _as_items

__all__ = [
    "PriorityItem",
    "SkillGroupItem",
    "SkillGroup",
    "NamedLevelItem",
    "NamedDescItem",
    "CourseworkItem",
    "CertificationItem",
    "Education",
    "Presentation",
    "ExperienceEntry",
    "Project",
]

# Alternate historical spellings, reconciled at from_dict time rather than by
# field names. Order matters: the first key present in the input wins.
_TEXT_KEYS = ("text", "line", "name")
_NAME_KEYS = ("name", "title", "label")

# Section-specific name spellings. The DOCX renderers accept a domain-specific
# key per section (docx_sections_simple.py), and each tuple below mirrors that
# renderer's own ``name_keys`` for the section, extended with ``label`` for
# consistency with _NAME_KEYS. They are deliberately NOT folded into
# _NAME_KEYS: that would make "language" a valid name for a skills-group item,
# and would let a certification be named by "course".
_LANGUAGE_NAME_KEYS = ("name", "language", "title", "label")
_COURSEWORK_NAME_KEYS = ("name", "course", "title", "label")
_CERTIFICATION_NAME_KEYS = ("name", "title", "label", "cert")


@dataclass
class PriorityItem(_Item):
    """Summary items, experience bullets, interests."""

    text: str = ""
    priority: float = 1.0
    desc: str = ""

    _ALIASES: ClassVar[dict[str, tuple[str, ...]]] = {"text": _TEXT_KEYS}

    @classmethod
    def _primary_field(cls) -> str:
        return "text"


@dataclass
class SkillGroupItem(_Item):
    """An entry inside a skills group, or a ``technologies`` entry.

    Primary display key is ``name``, not ``text`` -- the skills renderers key
    on ``name|title|label`` and never on ``text``.

    ``desc`` accepts the long spelling ``description`` because
    ``_labeled_item`` reads ``desc`` or ``description``
    (docx_sections_skills.py). Undeclared it would sit in ``extra`` and read
    back empty, dropping the description from every item that used the long
    form.

    ``name`` and ``desc`` stay distinct all the way to the renderer rather
    than being flattened into one display string: the skills renderer bolds
    the name half and leaves the description plain, so it needs the boundary
    these two fields draw.
    """

    name: str = ""
    desc: str = ""
    priority: float = 1.0

    _ALIASES: ClassVar[dict[str, tuple[str, ...]]] = {
        "name": _NAME_KEYS,
        "desc": ("desc", "description"),
    }

    @classmethod
    def _primary_field(cls) -> str:
        return "name"


@dataclass
class SkillGroup(_Item):
    """A titled group of skill items."""

    title: str = ""
    items: list[SkillGroupItem] = field(default_factory=list)

    @classmethod
    def _primary_field(cls) -> str:
        return "title"

    @classmethod
    def _convert(cls, name: str, value: Any) -> Any:
        if name == "items":
            return _as_items(value, SkillGroupItem, "SkillGroup.items")
        return value


@dataclass
class NamedLevelItem(_Item):
    """A ``languages`` entry.

    Accepts ``language`` as a name spelling, matching
    ``LanguagesSectionRenderer``. Without it a ``{"language": "Spanish"}``
    entry resolves to an empty ``name`` and renders as nothing.
    """

    name: str = ""
    level: str = ""

    _ALIASES: ClassVar[dict[str, tuple[str, ...]]] = {"name": _LANGUAGE_NAME_KEYS}


@dataclass
class NamedDescItem(_Item):
    """Base for the ``name``/``desc`` sections.

    Subclassed rather than used directly for ``coursework`` and
    ``certifications``, because those two renderers accept *disjoint* domain
    keys. It remains the declared type of both sections' items, so an
    ``isinstance`` check against it still matches either.
    """

    name: str = ""
    desc: str = ""

    _ALIASES: ClassVar[dict[str, tuple[str, ...]]] = {"name": _NAME_KEYS}


@dataclass
class CourseworkItem(NamedDescItem):
    """A ``coursework`` entry.

    Accepts ``course``, matching ``CourseworkSectionRenderer``. Kept distinct
    from :class:`CertificationItem` because a single shared tuple would invent
    aliases neither renderer honours: coursework never accepts ``cert``, and
    certifications never accept ``course``.
    """

    _ALIASES: ClassVar[dict[str, tuple[str, ...]]] = {"name": _COURSEWORK_NAME_KEYS}


@dataclass
class CertificationItem(NamedDescItem):
    """A ``certifications`` entry.

    Accepts ``cert``, matching ``CertificationsSectionRenderer``.

    Declares ``year`` because that renderer reads it as the entry's
    description (``desc_key="year"`` in docx_sections_simple.py). Left
    undeclared it survived only in ``extra``, which round-tripped fine but read
    back as an empty attribute -- so a typed render path would drop the year
    from every certification while still rendering the name. Like
    ``Presentation.year`` it is annotated ``str`` and stored uncoerced, so real
    data's integer years are emitted unchanged.
    """

    year: str = ""

    _ALIASES: ClassVar[dict[str, tuple[str, ...]]] = {"name": _CERTIFICATION_NAME_KEYS}


@dataclass
class Education(_Item):
    """An education entry."""

    degree: str = ""
    institution: str = ""
    year: str = ""


@dataclass
class Presentation(_Item):
    """A talk or publication.

    Superset of both renderers' field sets: ``authors``/``note`` are sidebar
    only, ``link`` is standard-renderer only. Neither field set loses.

    ``title`` accepts ``name`` because ``PresentationsSectionRenderer`` reads
    ``title`` or ``name`` (docx_sections_simple.py). Without the alias a
    ``{"name": ...}`` presentation resolves to an empty ``title`` and renders
    as nothing once the render path reads attributes -- the same silent-loss
    case the language/course/cert spellings were added to close.
    """

    title: str = ""
    event: str = ""
    year: str = ""
    authors: str = ""
    note: str = ""
    link: str = ""
    priority: float = 1.0

    _ALIASES: ClassVar[dict[str, tuple[str, ...]]] = {"title": ("title", "name")}


@dataclass
class ExperienceEntry(_Item):
    """One position. Flat by design -- no ``roles`` nesting, no ``group_id``."""

    title: str = ""
    company: str = ""
    start: str = ""
    end: str = ""
    location: str = ""
    priority: float = 1.0
    bullets: list[PriorityItem] = field(default_factory=list)

    @classmethod
    def _convert(cls, name: str, value: Any) -> Any:
        if name == "bullets":
            return _as_items(value, PriorityItem, "ExperienceEntry.bullets")
        return value


@dataclass
class Project(_Item):
    """A project entry.

    ``bullets`` follows the same coercion as :class:`ExperienceEntry`: bare
    strings in the list are upgraded to :class:`PriorityItem` items.
    """

    name: str = ""
    desc: str = ""
    bullets: list[PriorityItem] = field(default_factory=list)
    tech: str = ""
    link: str = ""
    priority: float = 1.0

    @classmethod
    def _convert(cls, name: str, value: Any) -> Any:
        if name == "bullets":
            return _as_items(value, PriorityItem, "Project.bullets")
        return value
