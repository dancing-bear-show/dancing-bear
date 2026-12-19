"""Resolution of the directories generated artifacts and user config live in.

Output defaulted to a relative path ("out", "_out"), which resolves against the
current working directory — so running a command from the repo wrote generated
files, including resumes carrying a name, phone number, and email, inside the
checkout. Those paths are gitignored, which stops an accidental commit but not
an accidental deletion: `git clean -fdx` removes ignored files, and the user's
only copy goes with them.

Artifacts now land outside the checkout by default. Resolution order:

  1. an explicit path passed by the caller (a CLI's ``--out-dir``)
  2. ``DANCING_BEAR_DATA_HOME``
  3. ``XDG_DATA_HOME``/dancing-bear
  4. ``~/.local/share/dancing-bear``

This mirrors the credential lookup in ``core.constants``, which reads
``CREDENTIALS`` then ``XDG_CONFIG_HOME`` then ``~/.config``. Generated output
goes under the DATA root rather than the CONFIG one: ``~/.config`` is for
settings a user writes, and a rendered DOCX is not that.

Relative paths a caller passes are honoured as-is, resolved against the working
directory, so ``--out-dir out`` still writes to ./out for anyone who wants the
old behaviour or is scripting against it.

Config the user writes resolves the same way against the CONFIG root
(``DANCING_BEAR_CONFIG_HOME``, ``XDG_CONFIG_HOME``/dancing-bear,
``~/.config/dancing-bear``). Mail filter rules live there rather than in the
checkout: a filter set enumerates the sender domains someone receives mail from
and the addresses they forward to, which is personal data that should not be
committed — least of all to a public repository.
"""

from __future__ import annotations

import functools
import os
import re
from pathlib import Path

# Env var overriding the data root for this project specifically. Checked before
# XDG_DATA_HOME so a user can relocate this project's output without moving
# every XDG-aware program's.
ENV_DATA_HOME = "DANCING_BEAR_DATA_HOME"

# Env var overriding the config root, mirroring ENV_DATA_HOME.
ENV_CONFIG_HOME = "DANCING_BEAR_CONFIG_HOME"

# Directory created under the XDG data root.
APP_DIR_NAME = "dancing-bear"

_XDG_DATA_HOME = "XDG_DATA_HOME"
_DEFAULT_DATA_HOME = "~/.local/share"

_XDG_CONFIG_HOME = "XDG_CONFIG_HOME"
_DEFAULT_CONFIG_HOME = "~/.config"


def _xdg_root(project_env: str, xdg_env: str, default: str) -> Path:
    """Resolve an XDG-style root: project override, then XDG, then the default.

    The project override names the root itself; the other two get the app
    subdirectory appended, since those roots are shared with other programs.
    """
    override = os.environ.get(project_env)
    if override:
        return Path(os.path.expanduser(override))

    xdg = os.environ.get(xdg_env)
    if xdg:
        return Path(os.path.expanduser(xdg)) / APP_DIR_NAME

    return Path(os.path.expanduser(default)) / APP_DIR_NAME


def data_home() -> Path:
    """Return the root directory generated artifacts are written under.

    Does not create the directory; callers that write to it should mkdir with
    ``parents=True``.
    """
    return _xdg_root(ENV_DATA_HOME, _XDG_DATA_HOME, _DEFAULT_DATA_HOME)


def claude_home() -> Path:
    """Return ``~/.claude``, resolved at call time so a patched home takes effect."""
    return Path.home() / ".claude"


def claude_projects_dir() -> Path:
    """Return ``~/.claude/projects``, where Claude Code keeps per-project transcripts."""
    return claude_home() / "projects"


def config_home() -> Path:
    """Return the root directory user-authored configuration is read from.

    Resolution mirrors :func:`data_home` but against the CONFIG root, matching
    the credential lookup in ``core.constants``. Does not create the directory.
    """
    return _xdg_root(ENV_CONFIG_HOME, _XDG_CONFIG_HOME, _DEFAULT_CONFIG_HOME)


def config_file(name: str, override: str | os.PathLike[str] | None = None) -> Path:
    """Return the path to config file ``name`` ("filters_unified.yaml", ...).

    ``override`` wins when set — that is the CLI's ``--config``/``--in``, and a
    user who names a path means it. Otherwise the file is read from
    :func:`config_home`.

    Config holding a user's own mail rules stays outside the checkout: the
    sender domains and forwarding addresses in a filter set describe who someone
    banks with, where their kids go to school, and who they email, which is not
    something a clone of this repo should carry.
    """
    if override:
        return Path(os.path.expanduser(str(override)))
    return config_home() / name


def output_dir(domain: str, override: str | os.PathLike[str] | None = None) -> Path:
    """Return the output directory for ``domain`` ("resume", "charts", ...).

    ``override`` wins when set — that is the CLI's ``--out-dir``, and a user who
    names a path means it, relative or not. Otherwise the domain gets its own
    subdirectory under :func:`data_home`, so one domain's output cannot collide
    with another's.
    """
    if override:
        return Path(os.path.expanduser(str(override)))
    return data_home() / domain


_PROJECT_NAME_RE = re.compile(r'^name\s*=\s*"personal-assistants"\s*$', re.MULTILINE)


def _names_this_project(pyproject: Path) -> bool:
    try:
        return _PROJECT_NAME_RE.search(pyproject.read_text(encoding="utf-8")) is not None
    except OSError:
        return False


@functools.lru_cache(maxsize=1)
def repo_root() -> Path:
    """This checkout's root: the nearest ancestor whose pyproject.toml names this project.

    Walks up from this file instead of counting ``parents[N]``, so moving a
    module cannot leave callers one level short. Outside a checkout (no such
    ancestor) falls back to the source-tree layout, ``<root>/src/core/paths.py``.
    """
    here = Path(__file__).resolve()
    for parent in here.parents:
        if _names_this_project(parent / "pyproject.toml"):
            return parent
    return here.parents[2]
