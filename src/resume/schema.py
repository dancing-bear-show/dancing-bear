"""Typed resume schema: dataclasses for every candidate-data section.

Shape and field names follow the approved design (schema-design.md §1). Field
names match the spellings that appear in real ``data.json`` files; alternate
historical spellings (``text|line|name``, ``name|title|label``) are reconciled
in :meth:`from_dict`, never by the field names themselves.

Round-trip contract
-------------------
``Resume.from_dict(d).to_dict() == d`` key-for-key, including key order, for
any dict whose sections are already in their canonical shape.

It is deliberately NOT the identity for input that is malformed or in a legacy
shape. ``from_dict`` normalizes those on the way in, and the normalized form is
what ``to_dict`` emits -- these are one-directional upgrades, not losses:

* a scalar ``summary`` becomes a single-item list;
* ``bullets`` given as ``list[str]`` become ``PriorityItem`` entries;
* a section given as ``None`` becomes ``[]`` (typed list sections only --
  the deliberately-untyped ``skills``/``teaching``/``contact`` pass ``None``
  through unchanged);
* a section of the wrong type becomes ``[]`` with a warning, and a non-dict
  list item degrades to an item with default values.

Each is idempotent: re-reading the emitted document yields the same document,
so a save never drifts further. Callers needing a byte-exact echo of arbitrary
input must not rely on this method for that.

Two mechanisms make the canonical-shape case exact rather than approximate:

``extra``
    Unknown keys -- at the top level and inside every nested item -- are kept
    verbatim in an ``extra`` dict and re-emitted in their original position.
    Dropping them would silently discard user data.

``_present``
    The set of *declared* fields that were actually present in the input.
    Dataclass defaults would otherwise invent keys on output that the input
    never had (real data has ``skills_groups`` items both with and without
    ``priority``), and coercion would rewrite values that were legitimately
    another type (``presentations[].year`` is an ``int`` in real data while
    the renderers stringify it at display time). Absent stays absent, and a
    present value is stored exactly as given.

Validation of *values* is **advisory**: shape violations inside a document are
reported through the ``resume.schema`` logger at WARNING level and never
raise. A malformed input still yields a usable object, because a resume that renders
with a warning beats one that will not render at all.

The sole exception is the *argument type* of :meth:`Resume.from_dict`, which
raises ``TypeError`` on a non-dict. That is a programming error at an API
boundary rather than candidate data -- there is no document to salvage and no
section to default -- and returning an empty ``Resume`` instead let a truncated
data file render a blank document with nothing reporting a failure. Item types
are unaffected: ``_Item.from_dict`` still coerces a bare string onto the item's
primary field, which is the legacy ``bullets: list[str]`` path.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .schema_base import _ALIAS_MARK, _as_items, _Item, _warn
from .schema_items import (
    CertificationItem,
    CourseworkItem,
    Education,
    ExperienceEntry,
    NamedLevelItem,
    Presentation,
    PriorityItem,
    Project,
    SkillGroup,
    SkillGroupItem,
)

__all__ = [
    "CandidateData",
    "Resume",
]

# Type alias for the unified candidate/resume data dictionary produced by
# merge_profiles() and consumed by pipeline, summarizer, and renderer stages.
CandidateData = dict[str, Any]

# Recorded in a summary item's ``_present`` when the whole ``summary`` arrived
# as a bare string. Shares the ``_ALIAS_MARK`` prefix, so the generic to_dict
# never mistakes it for a declared field: only declared names are emitted.
_SCALAR_SUMMARY = f"{_ALIAS_MARK}scalar_summary"


#: Contact keys promoted to top-level scalars. ``name`` is included, fixing the
#: audited asymmetry where only email/phone/location were promoted.
_CONTACT_PROMOTED = ("name", "email", "phone", "location")

#: Element type for each typed list section of Resume.
_LIST_ITEM_TYPES: dict[str, type[_Item]] = {
    "summary": PriorityItem,
    "interests": PriorityItem,
    "skills_groups": SkillGroup,
    "experience": ExperienceEntry,
    "presentations": Presentation,
    "projects": Project,
    "technologies": SkillGroupItem,
    "languages": NamedLevelItem,
    "coursework": CourseworkItem,
    "certifications": CertificationItem,
    "education": Education,
}


def _as_summary(value: Any) -> list[PriorityItem]:
    """Normalize ``summary`` into a list of items.

    A scalar string is **not** converted. It is stored as a single item so the
    typed API is uniform, but ``_SCALAR_SUMMARY`` records the original shape and
    ``to_dict`` replays the bare string, because the conversion is observable
    and lossy:

    * it does not round-trip -- a scalar and a one-item list both emitted
      ``[{"text": ...}]``, so a save rewrote the user's file; and
    * it silently changes rendering. ``SummarySectionRenderer`` routes a scalar
      summary to a prose paragraph and a list to bullets, and the bullet path
      strips the terminal period. Converting the shape moved a scalar summary
      onto the bullet path, dropping the period from rendered output.

    Scalar summaries are ordinary parser output (``parsing_linkedin`` and
    ``parsing_experience_pdf`` both emit one), not a legacy shape, so this path
    is mainstream rather than a compatibility fallback.
    """
    if isinstance(value, str):
        return [PriorityItem(text=value, _present={"text", _SCALAR_SUMMARY})]
    return _as_items(value, PriorityItem, "Resume.summary")


@dataclass
class Resume(_Item):
    """The full candidate-data document."""

    # scalar identity
    name: str = ""
    headline: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""

    # optional-input-only contact-derived scalars
    website: str = ""
    linkedin: str = ""
    github: str = ""
    links: list[str] = field(default_factory=list)

    # priority-scored content
    summary: list[PriorityItem] = field(default_factory=list)
    skills_groups: list[SkillGroup] = field(default_factory=list)
    experience: list[ExperienceEntry] = field(default_factory=list)
    interests: list[PriorityItem] = field(default_factory=list)
    presentations: list[Presentation] = field(default_factory=list)

    # priority-filterable, empty in current production data
    projects: list[Project] = field(default_factory=list)
    technologies: list[SkillGroupItem] = field(default_factory=list)
    languages: list[NamedLevelItem] = field(default_factory=list)
    coursework: list[CourseworkItem] = field(default_factory=list)
    certifications: list[CertificationItem] = field(default_factory=list)

    education: list[Education] = field(default_factory=list)

    # deliberately untyped (schema-design.md §1)
    skills: list[str] = field(default_factory=list)
    teaching: list[Any] = field(default_factory=list)
    contact: dict[str, Any] | None = None

    @classmethod
    def _convert(cls, name: str, value: Any) -> Any:
        if name == "summary":
            return _as_summary(value)
        item_cls = _LIST_ITEM_TYPES.get(name)
        if item_cls is not None:
            return _as_items(value, item_cls, f"Resume.{name}")
        return value

    @classmethod
    def from_dict(cls, data: Any) -> Resume:
        """Build a Resume from raw candidate data.

        Beyond the generic behaviour, this applies two one-directional legacy
        upgrades and one bugfix:

        * a scalar-string ``summary`` becomes a single-item list;
        * ``bullets`` given as ``list[str]`` become items with ``priority=1.0``;
        * ``contact`` values for name/email/phone/location are promoted to the
          matching top-level scalar when that scalar is not already set.

        Validation of candidate *values* is advisory: a section of the wrong
        type, a null section, or a malformed item warns via :mod:`logging` and
        falls back to a default rather than raising, because a resume that
        renders with a warning beats one that will not render at all.

        The *argument type* is the one exception, and it is not user data. A
        non-dict ``data`` is a programming error at an API boundary -- there is
        no document to salvage and no section to default -- so it raises. The
        contract is ``dict`` specifically, not :class:`collections.abc.Mapping`:
        the generic :meth:`from_dict` this delegates to gates on ``isinstance(
        data, dict)`` too, and routes anything else to ``_from_scalar``. A
        ``mappingproxy`` admitted here would clear that guard and then silently
        default every section, which is the blank-document failure below. This
        matches the guard in :meth:`resume.docx_base.ResumeWriterBase.__init__`
        for the same reason: silently returning an empty ``Resume`` let a
        truncated or malformed data file render a blank document with nothing
        reporting a failure.

        Raises:
            TypeError: If ``data`` is not a dict.
        """
        if not isinstance(data, dict):
            raise TypeError(
                f"Resume.from_dict requires a dict of resume sections, got "
                f"{type(data).__name__}. Candidate data must be a dict -- not "
                f"merely a Mapping; fix the caller or the source document that "
                f"produced it."
            )

        resume: Resume = super().from_dict(data)
        resume._promote_contact()
        return resume

    def to_dict(self) -> dict[str, Any]:
        """Inverse of :meth:`from_dict`, replaying a scalar ``summary`` as-is.

        A summary that arrived as a bare string is emitted as that same bare
        string rather than as a one-item list. Emitting the list instead would
        rewrite the user's file on save and would reroute the DOCX renderer from
        its prose branch to its bullet branch; see :func:`_as_summary`.
        """
        out = super().to_dict()
        if self.summary_is_scalar and "summary" in out:
            out["summary"] = self.summary[0].text
        return out

    @property
    def summary_is_scalar(self) -> bool:
        """True when ``summary`` was given as a bare string, not a list.

        Consumers that render a summary need this because normalization makes a
        scalar and a genuine one-item list otherwise indistinguishable, and the
        two render differently.
        """
        return len(self.summary) == 1 and _SCALAR_SUMMARY in self.summary[0]._present

    def _promote_contact(self) -> None:
        """Fill unset identity scalars from a nested ``contact`` dict."""
        if not isinstance(self.contact, dict):
            if self.contact is not None:
                _warn(
                    "Resume.contact: expected dict, got %s",
                    type(self.contact).__name__,
                )
            return
        # Gate on absence, not falsiness: a present-but-falsy top-level key
        # ("name": "") is a value the input genuinely had. Promoting over it
        # would both substitute the value and, via discard(), drop the key
        # from to_dict() -- breaking the round-trip contract.
        for key in _CONTACT_PROMOTED:
            value = self.contact.get(key)
            if value and key not in self._present:
                setattr(self, key, value)
                # A promoted value is derived, not an original top-level key;
                # replaying it would add a key the input never had.
                self._present.discard(key)
        links = self.contact.get("links")
        if isinstance(links, list) and "links" not in self._present:
            self.links = links
            self._present.discard("links")
