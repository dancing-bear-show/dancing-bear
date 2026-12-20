#!/usr/bin/env bash
# PreToolUse hook -- wired to confine the `fill-drafter` agent (forms-prep-fill's
# draft-fill stage) when PreToolUse hooks are active.
#
# STATUS: a `disableAllHooks` setting (or no hooks running) disables this guard
# entirely. Treat the confinement as unverified until a live probe shows this hook
# firing. The always-on limit is the agent frontmatter `tools:`
# allowlist (Read, Write, Grep, Glob; no Bash).
#
# Contract: exit 2 blocks the tool call and shows stderr to Claude. Exit 0 allows.
#
# WHY A SEPARATE HOOK
# -------------------
# Stage-level `tools:`/`access:` in a workflow are lint-only; nothing enforces them at
# runtime. The gates that do are the agent frontmatter (`tools:` allowlist in
# .claude/agents/fill-drafter.md) and PreToolUse hooks, which receive `agent_type`.
# block-readonly-role-writes.sh only refuses paths inside ONE checkout and allows any
# other outside write; this agent handles PII-bearing values, so it needs the stricter
# rule below. Other agent types (and the main session) are untouched: exit 0.
#
# THE RULE
# --------
# For agent_type == "fill-drafter":
#   Read, Grep, Glob  -> allow.
#   Write             -> allow only when ALL hold:
#     1. file_path is absolute and has no `..` segment (refused, not resolved).
#     2. The target is not itself a symlink, and its resolved location (the nearest
#        existing ancestor resolved with `pwd -P`, plus the not-yet-existing tail) is
#        not inside ANY checkout: not under $CLAUDE_PROJECT_DIR, not under a
#        `.claude/worktrees/` path, and no resolved ancestor directory holds a `.git`
#        entry (a file for worktrees, a directory for the main checkout). A symlink
#        pointing into a checkout therefore lands inside it and is refused.
#     3. It is one of three shapes (the hook cannot be told the workflow params, so the
#        allowed shapes are derived from what check-output-path / the prompt create):
#          a. the reserved fill file: an EXISTING regular file, mode 0600, named
#             *.yaml / *.yml, that is empty or already holds a top-level `form:` key.
#             check-output-path creates it with `umask 077 && : > {fill_out}`, so
#             "pre-existing and owner-only" is exactly the reservation. An agent
#             cannot create a new file elsewhere, and an arbitrary 0600 non-YAML file
#             (credentials.ini, keys) does not qualify.
#          b. the workspace result files: exactly `unknowns.txt` or
#             `draft-result.json` directly inside a directory named `draft`.
#          c. the stage result file: exactly `NNN-draft-fill.json` (three digits)
#             directly inside a directory named `stages`.
#   Anything else (Bash, Edit, NotebookEdit, WebFetch, WebSearch, Agent, MCP, ...) -> block.
#
# Pure bash + jq. Fails closed on an unparsable payload.

PAYLOAD=$(cat)

if ! AGENT=$(jq -er '.agent_type // ""' <<< "$PAYLOAD" 2>/dev/null); then
  echo "Blocked: could not parse the PreToolUse payload." >&2
  exit 2
fi
if [ "$(jq -r '.agent_type | type' <<< "$PAYLOAD" 2>/dev/null || echo unknown)" != "string" ] \
  && [ "$(jq -r '.agent_type | type' <<< "$PAYLOAD" 2>/dev/null || echo unknown)" != "null" ]; then
  echo "Blocked: .agent_type is not a string." >&2
  exit 2
fi

[ "$AGENT" = "fill-drafter" ] || exit 0

TOOL=$(jq -r '.tool_name // ""' <<< "$PAYLOAD" 2>/dev/null || echo "")

deny() { echo "Blocked (fill-drafter): $1" >&2; exit 2; }

case "$TOOL" in
  Read|Grep|Glob) exit 0 ;;
  Write) ;;
  *) deny "tool '$TOOL' is not permitted; only Read, Grep, Glob and a restricted Write" ;;
esac

TARGET=$(jq -r '.tool_input.file_path // ""' <<< "$PAYLOAD" 2>/dev/null || echo "")
[ -n "$TARGET" ] || deny "Write without a file_path"
case "$TARGET" in
  /*) ;;
  *) deny "file_path must be absolute" ;;
esac
case "/$TARGET/" in
  */../*) deny "'..' segments are not allowed" ;;
esac
[ ! -L "$TARGET" ] || deny "target is a symlink"

# Collapse repeated separators and `/./` so textual and physical forms agree.
while [ "$TARGET" != "${TARGET//\/\//\/}" ]; do TARGET="${TARGET//\/\//\/}"; done
while [ "$TARGET" != "${TARGET//\/.\//\/}" ]; do TARGET="${TARGET//\/.\//\/}"; done

# Resolve: nearest existing ancestor via `pwd -P`, then re-append the missing tail.
ANCESTOR=$(dirname "$TARGET")
TAIL=$(basename "$TARGET")
while [ ! -d "$ANCESTOR" ] && [ "$ANCESTOR" != "/" ]; do
  TAIL="$(basename "$ANCESTOR")/$TAIL"
  ANCESTOR=$(dirname "$ANCESTOR")
done
RESOLVED_DIR=$(cd -P "$ANCESTOR" 2>/dev/null && pwd -P) || deny "cannot resolve the target's directory"
RESOLVED="${RESOLVED_DIR%/}/$TAIL"

# The checkout this hook guards ($CLAUDE_PROJECT_DIR first, script location second).
if [ -n "${CLAUDE_PROJECT_DIR:-}" ] && [ -d "${CLAUDE_PROJECT_DIR}" ]; then
  REPO_ROOT=$(cd -P "$CLAUDE_PROJECT_DIR" 2>/dev/null && pwd -P) || REPO_ROOT=""
else
  REPO_ROOT=$(cd -P "$(dirname "${BASH_SOURCE[0]}")/../.." 2>/dev/null && pwd -P) || REPO_ROOT=""
fi
[ -n "$REPO_ROOT" ] || deny "cannot determine the checkout root"

case "$RESOLVED/" in
  "$REPO_ROOT"/*) deny "path is inside the checkout" ;;
  */.claude/worktrees/*) deny "path is inside a worktree checkout" ;;
esac

# Any checkout of this (or any) repo: an ancestor holding a `.git` entry.
walk="$RESOLVED_DIR"
while :; do
  if [ -e "$walk/.git" ]; then
    deny "path is inside a git checkout ($walk)"
  fi
  [ "$walk" = "/" ] && break
  walk=$(dirname "$walk")
done

# Shape (b): workspace result files.
base=$(basename "$RESOLVED")
parent=$(basename "$(dirname "$RESOLVED")")
if [ "$parent" = "draft" ] && { [ "$base" = "unknowns.txt" ] || [ "$base" = "draft-result.json" ]; }; then
  exit 0
fi

# Shape (c): the stage result file, exactly NNN-draft-fill.json directly inside `stages`.
case "$base" in
  [0-9][0-9][0-9]-draft-fill.json)
    [ "$parent" = "stages" ] && exit 0
    ;;
esac

# Shape (a): the reserved fill file.
case "$base" in
  *.yaml|*.yml) ;;
  *) deny "not a reserved fill file (.yaml/.yml) or a draft/ result file" ;;
esac
[ -f "$RESOLVED" ] || deny "fill file must already exist (reserved by check-output-path)"
# Mode: GNU stat -c, BSD stat -f.
MODE=$(stat -c '%a' "$RESOLVED" 2>/dev/null || stat -f '%Lp' "$RESOLVED" 2>/dev/null || echo "")
[ "$MODE" = "600" ] || deny "fill file is not owner-only (mode 0600)"
if [ -s "$RESOLVED" ] && ! grep -Eq '^"?form"?:' "$RESOLVED" 2>/dev/null; then
  deny "existing file is not empty and is not a fill file"
fi
exit 0
