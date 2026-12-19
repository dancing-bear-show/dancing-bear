"""Patch validation: ``git apply --check`` and the file/line/target caps.

``diff_stats`` parses unified-diff headers (including git's C-style quoted
names) independently of git, because ``git apply --check`` happily validates
a patch that rewrites a denied path.
"""

from __future__ import annotations

import os
import posixpath
import re
from pathlib import Path

from worker.qwen import confinement, contract
from worker.qwen.contract import ALLOWLIST_DIRS, DENIED_PATCH_PREFIXES


def _ensure_trailing_newline(text: str) -> str:
    """A unified diff file must end with a newline; git apply reports 'corrupt patch'
    on the final hunk line otherwise, even when the content itself is well-formed."""
    return text if text.endswith("\n") else text + "\n"


def _git_apply_check(patch_text: str, repo_root: Path) -> bool:
    """Validate patch_text with git apply --check against repo_root. True = applies cleanly."""
    import subprocess  # nosec B404 - subprocess imported deliberately for git apply; call site below carries its own review
    import tempfile

    fd, tmp_path = tempfile.mkstemp(suffix=".patch")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(_ensure_trailing_newline(patch_text))
        result = subprocess.run(  # nosec B603 B607 - fixed argv, no shell; patch content flows through a temp file, not the command line
            ["git", "apply", "--check", tmp_path],
            cwd=str(repo_root),
            capture_output=True,
            timeout=30,
        )
        return result.returncode == 0
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:  # nosec B110 - best-effort temp file cleanup
            pass


class UnsupportedPatchError(ValueError):
    """A patch the caps check cannot vouch for: a binary patch, or a
    path-bearing header whose paths cannot be parsed. Always
    terminal-patch-too-broad (fail closed)."""


# git's C-style name quoting (quote.c: sq_lookup / unquote_c_style).
_GIT_QUOTE_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


_OCTAL_DIGITS = frozenset("01234567")


def _unescape_git_char(text: str, i: int, out: bytearray) -> int:
    """Decode the escape starting at text[i] (just past the backslash) into
    out; return the index after it."""
    esc = text[i : i + 1]
    if esc in _GIT_QUOTE_ESCAPES:
        out.append(_GIT_QUOTE_ESCAPES[esc])
        return i + 1
    digits = text[i : i + 3]
    if len(digits) == 3 and digits[0] in "0123" and set(digits) <= _OCTAL_DIGITS:
        out.append(int(digits, 8))
        return i + 3
    raise UnsupportedPatchError(f"bad escape in quoted name: {text!r}")


def _parse_git_quoted(text: str) -> tuple[str, int]:
    """Parse the git-quoted name that opens text (text[0] == '"').

    Returns (unquoted name, index just past the closing quote). Octal
    escapes are raw bytes (\\303\\251 is UTF-8 for an accented e), so the
    name is built as bytes and decoded once at the end.
    """
    out = bytearray()
    i = 1
    while i < len(text):
        ch = text[i]
        if ch == '"':
            return out.decode("utf-8", errors="replace"), i + 1
        if ch == "\\":
            i = _unescape_git_char(text, i + 1, out)
        else:
            out += ch.encode("utf-8")
            i += 1
    raise UnsupportedPatchError(f"unterminated quoted name: {text!r}")


def _header_name(raw: str) -> str:
    """Decode one header name: git-quoted when it opens with a double quote, else literal."""
    if not raw.startswith('"'):
        return raw
    name, end = _parse_git_quoted(raw)
    if end != len(raw):
        raise UnsupportedPatchError(f"trailing text after quoted name: {raw!r}")
    return name


def _strip_patch_prefix(name: str) -> str:
    """Drop the leading path component, exactly as git apply's default -p1 does.

    Not just a/ and b/: git apply strips whatever the first component is, so
    +++ x/bin/qwen writes bin/qwen. A name with nothing left after the strip
    is unparseable.
    """
    _, sep, rest = name.partition("/")
    if not sep or not rest:
        raise UnsupportedPatchError(f"no path after the -p1 prefix: {name!r}")
    return rest


def _parse_diff_header_target(line: str) -> str | None:
    """Parse a +++/--- header line into a bare target path, or None for /dev/null.

    A traditional diff may append a tab and a timestamp after the path.
    """
    raw = line[4:].split("\t", 1)[0].strip()
    if raw == "/dev/null":
        return None
    return _strip_patch_prefix(_header_name(raw))


_RENAME_COPY_PREFIXES = ("rename from ", "rename to ", "copy from ", "copy to ")


_GIT_DIFF_HEADER = "diff --git "


def _split_git_diff_header(rest: str) -> tuple[str, str]:
    """Split the two (possibly quoted) names of a diff --git header."""
    if rest.startswith('"'):
        _, end = _parse_git_quoted(rest)
        if rest[end : end + 1] != " ":
            raise UnsupportedPatchError(f"malformed diff --git header: {rest!r}")
        return rest[:end], rest[end + 1 :]
    if rest.endswith('"'):
        left, sep, right = rest.partition(' "')
        if not sep:
            raise UnsupportedPatchError(f"malformed diff --git header: {rest!r}")
        return left, f'"{right}'
    left, sep, right = rest.partition(" b/")
    if not sep:
        raise UnsupportedPatchError(f"unparseable diff --git header: {rest!r}")
    return left, f"b/{right}"


def _extended_header_targets(line: str) -> list[str]:
    """Paths named by git's extended headers, which a pure rename or copy
    carries with no ---/+++ lines at all.

    rename/copy names carry no a/ b/ prefix (git apply strips p_value - 1
    components from them, i.e. none), so only the diff --git names are
    prefix-stripped.
    """
    for prefix in _RENAME_COPY_PREFIXES:
        if line.startswith(prefix):
            return [_header_name(line[len(prefix) :].strip())]
    left, right = _split_git_diff_header(line[len(_GIT_DIFF_HEADER) :].strip())
    return [_strip_patch_prefix(_header_name(left)), _strip_patch_prefix(_header_name(right))]


def _header_targets(line: str) -> list[str] | None:
    """Return the paths a diff header line names, or None when line is not a header.

    Raises UnsupportedPatchError when line is a path-bearing header whose
    paths cannot be parsed.
    """
    if line.startswith(("+++ ", "--- ")):
        target = _parse_diff_header_target(line)
        return [target] if target else []
    if line.startswith((_GIT_DIFF_HEADER, *_RENAME_COPY_PREFIXES)):
        return _extended_header_targets(line)
    return None


_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


_BINARY_PATCH_RE = re.compile(r"^(?:GIT binary patch|Binary files .* differ)$")


def _hunk_line_counts(line: str) -> tuple[int, int] | None:
    """(old, new) line counts from a hunk header, or None when line is not one."""
    match = _HUNK_HEADER_RE.match(line)
    if match is None:
        return None
    old, new = match.group(1), match.group(2)
    try:
        return int(old if old is not None else 1), int(new if new is not None else 1)
    except ValueError as exc:
        # The diff is model output: an overlong count must fail closed as an
        # unparseable patch, not escape as a bare ValueError.
        raise UnsupportedPatchError(f"unparseable hunk header: {line[:80]!r}") from exc


def _consume_hunk_line(line: str, remaining: tuple[int, int]) -> tuple[int, int, int] | None:
    """Account for one hunk body line: (old left, new left, changed), or None
    when line cannot belong to the hunk (it then ends the hunk early)."""
    old, new = remaining
    marker = line[:1]
    if marker in (" ", ""):
        return old - 1, new - 1, 0
    if marker == "-":
        return old - 1, new, 1
    if marker == "+":
        return old, new - 1, 1
    if marker == "\\":  # "\ No newline at end of file"
        return old, new, 0
    return None


def diff_stats(patch_text: str) -> tuple[list[str], int]:
    """Return (target paths, added+removed line count) parsed from a unified diff.

    Hunk bodies are consumed by their @@ line counts, as git apply does, so
    a removed line that reads "-- x" (shown as "--- x") is counted as a
    change rather than mistaken for a file header. Raises
    UnsupportedPatchError for a binary patch or an unparseable path header.
    """
    paths: list[str] = []
    lines_changed = 0
    remaining = (0, 0)
    for line in patch_text.splitlines():
        if remaining[0] > 0 or remaining[1] > 0:
            consumed = _consume_hunk_line(line, remaining)
            if consumed is not None:
                remaining = consumed[:2]
                lines_changed += consumed[2]
                continue
            remaining = (0, 0)
        counts = _hunk_line_counts(line)
        if counts is not None:
            remaining = counts
            continue
        if _BINARY_PATCH_RE.match(line):
            raise UnsupportedPatchError("binary patch")
        targets = _header_targets(line)
        if targets is not None:
            paths.extend(t for t in targets if t and t not in paths)
        elif line.startswith(("+", "-")):
            lines_changed += 1
    return paths, lines_changed


def _normalise_patch_target(target: str) -> str | None:
    """Return target as a normalised, casefolded repo-relative path.

    Returns None when the path is absolute or escapes the repo root. The
    comparison is casefolded because git apply on a case-insensitive volume
    writes Bin/qwen straight onto bin/qwen; ./ and inner .. segments are
    collapsed so ./bin/x and src/../bin/x cannot slip past a prefix check.
    """
    slashed = target.replace("\\", "/")
    if slashed.startswith("/"):
        return None
    norm = posixpath.normpath(slashed)
    if norm == ".." or norm.startswith("../"):
        return None
    return norm.casefold()


def _is_denied_patch_target(target: str) -> bool:
    """True when the patch may not write target.

    Output gets the same policy as input: a target must sit under an
    allowlisted source directory, and the sensitive-name denylist
    (credentials.ini, .env*, *token*.json, keys, certificates) applies to
    what the model writes just as it applies to what it reads. The
    write-only DENIED_PATCH_PREFIXES then narrow it further (bin/ is
    readable as context but never writable).
    """
    norm = _normalise_patch_target(target)
    if norm is None:
        return True
    if ".git" in norm.split("/"):
        return True
    if not any(norm.startswith(allowed.casefold()) for allowed in ALLOWLIST_DIRS):
        return True
    if confinement._is_denied_name(Path(norm)):
        return True
    return any(f"{norm}/".startswith(prefix) for prefix in DENIED_PATCH_PREFIXES)


def check_patch_caps(patch_text: str) -> str | None:
    """Check patch_text against max_files/max_lines/denied prefixes.

    Returns None when the patch is within caps, else the exact terminal
    outcome string. git apply --check happily validates a patch that
    rewrites a denied path, so this is parsed independently. Denied
    prefixes are matched after normalisation and case folding, and any
    path with a .git segment is denied as well. A binary patch, or any
    path-bearing header that cannot be parsed, is too broad by definition:
    the check cannot see where it writes (fail closed).
    """
    try:
        paths, lines_changed = diff_stats(patch_text)
    except UnsupportedPatchError:
        return "terminal-patch-too-broad"
    if len(paths) > contract.THRESHOLDS.max_files or lines_changed > contract.THRESHOLDS.max_lines:
        return "terminal-patch-too-broad"
    if any(_is_denied_patch_target(target) for target in paths):
        return "terminal-patch-too-broad"
    return None
