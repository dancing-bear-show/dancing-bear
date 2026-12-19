"""Repository-path trust rules and id helpers for review-body findings."""

from __future__ import annotations

import hashlib
import posixpath
import re

ZERO_WIDTH_SPACE = "​"


def strip_zwsp(text: str) -> str:
    """Remove the zero-width spaces GitHub injects into rendered paths."""
    return text.replace(ZERO_WIDTH_SPACE, "")


#: Reason a path was refused because it leaves the repository (or can't be
#: trusted to stay in it): absolute, home-relative, backslashed, control
#: characters, or climbing out with "..".
ESCAPES_REPO = "escapes-repo"
#: Reason a path was refused although it is inside the repository: it names
#: infrastructure an unattended fixer must never edit.
PROTECTED_PATH = "protected-path"

#: Any path segment equal to one of these is protected. ``.git`` anywhere
#: covers submodule git dirs too; a ``.git/hooks`` edit runs code on the next
#: git command. ``.envrc`` anywhere, because direnv sources the file in
#: whichever directory a shell enters.
_PROTECTED_ANY_SEGMENT = frozenset({".git", ".envrc"})
#: Top-level directories holding CI and agent configuration and hooks.
_PROTECTED_TOP_LEVEL = frozenset({".github", ".claude"})


def _normalise_in_repo(candidate: str) -> str | None:
    """Normalise ``candidate``, or None when it is not a safe relative path."""
    if not candidate or "\\" in candidate:
        return None
    if any(ord(ch) < 32 for ch in candidate):
        return None
    if candidate.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", candidate):
        return None
    normalised = posixpath.normpath(candidate)
    if normalised in (".", "..") or ".." in normalised.split("/"):
        return None
    return normalised


def _is_protected(normalised: str) -> bool:
    # casefold: macOS's default filesystem is case-insensitive, so `.GIT/hooks`
    # is the same directory as `.git/hooks`.
    parts = [p.casefold() for p in normalised.split("/")]
    return parts[0] in _PROTECTED_TOP_LEVEL or any(p in _PROTECTED_ANY_SEGMENT for p in parts)


def classify_repo_path(path: str) -> tuple[str | None, str | None]:
    """Return ``(normalised, reason)`` for a reviewer-cited path.

    ``reason`` is None for a path a fixer may edit, ESCAPES_REPO when the path
    cannot be trusted at all (``normalised`` is then None), or PROTECTED_PATH
    when it is inside the repo but names infrastructure — ``normalised`` is
    kept so the finding keeps a stable id and the report can say where.
    """
    normalised = _normalise_in_repo(strip_zwsp(path).strip())
    if normalised is None:
        return None, ESCAPES_REPO
    if _is_protected(normalised):
        return normalised, PROTECTED_PATH
    return normalised, None


def safe_repo_path(path: str) -> str | None:
    """Return ``path`` normalised if a fixer may be pointed at it, else None.

    An unlinked finding's path is parsed out of review-body HTML, and the
    workflow hands it to a fixer agent that can edit files — and whose edits
    are committed and pushed before verification runs. Treat it as
    adversarial: refuse anything that escapes the repository and anything
    protected inside it (see classify_repo_path). A refused path is reported,
    never dispatched.
    """
    normalised, reason = classify_repo_path(path)
    return normalised if reason is None else None


def file_id(finding_id: str) -> str:
    """A filename-safe id that stays unique.

    Character replacement alone is not injective: ``unlinked:a/b.py:10`` and
    ``unlinked:a-b.py:10`` would collide and silently overwrite each other's
    result files, so a hash of the original is appended.
    """
    safe = re.sub(r"[^A-Za-z0-9._-]", "-", finding_id)
    digest = hashlib.sha1(finding_id.encode("utf-8")).hexdigest()[:8]  # nosec B324 - filename uniqueness, not security
    return f"{safe}-{digest}"
