#!/usr/bin/env bash
# Pipe-test fill-drafter-guard.sh with the real PreToolUse stdin shape.
#
# Usage: bash fill-drafter-guard.test.sh [path-to-hook]
# Exit:  0 = all pass, 1 = at least one failure. Requires jq.

HOOK="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/fill-drafter-guard.sh}"

# shellcheck source=./_harness.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_harness.sh"

if [ ! -f "$HOOK" ]; then
  echo "hook not found: $HOOK" >&2
  exit 1
fi
echo "testing: $HOOK"
echo

REPO_ROOT=$(cd "$(dirname "$HOOK")/../.." && pwd -P)

# Scratch tree OUTSIDE any checkout. mktemp lands in the system temp dir.
SCRATCH=$(cd -P "$(mktemp -d)" && pwd -P)
trap 'rm -rf "$SCRATCH" "$REPO_ROOT/.fill-drafter-test-link"' EXIT

mkdir -p "$SCRATCH/out" "$SCRATCH/ws/draft" "$SCRATCH/ws/outputs/draft" "$SCRATCH/ws/stages/x" "$SCRATCH/fakerepo/sub"
: > "$SCRATCH/fakerepo/.git"                 # a nested checkout marker
( umask 077; : > "$SCRATCH/out/fill.yaml" )  # the reserved fill file: empty, 0600
( umask 077; printf 'form: x\nvalues: {}\n' > "$SCRATCH/out/rewrite.yaml" )
( umask 022; : > "$SCRATCH/out/open.yaml" )  # not owner-only
chmod 644 "$SCRATCH/out/open.yaml"
( umask 077; printf 'secret: 1\n' > "$SCRATCH/out/creds.yaml" )  # 0600 but not a fill file
( umask 077; : > "$SCRATCH/out/notes.txt" )
( umask 077; : > "$SCRATCH/fakerepo/sub/fill.yaml" )
ln -s "$REPO_ROOT/README.md" "$SCRATCH/out/link-to-file.yaml"
ln -s "$REPO_ROOT/src" "$SCRATCH/out/link-to-dir"
( umask 077; : > "$SCRATCH/out/prior.yaml" )  # valid shape, but not reserved by this run
# The trusted allowlist check-output-path would write: one fill file, one workspace.
export FILL_DRAFTER_ALLOWLIST="$SCRATCH/allow.txt"
( umask 077; printf 'fill %s\nworkspace %s\n' "$SCRATCH/out/fill.yaml" "$SCRATCH/ws" > "$FILL_DRAFTER_ALLOWLIST" )

pipe() { # pipe <agent> <tool> <file_path>
  jq -n --arg a "$1" --arg t "$2" --arg p "$3" --arg c "$REPO_ROOT" \
    '{agent_type:$a,tool_name:$t,cwd:$c,tool_input:{file_path:$p,content:"x"}}' \
    | bash "$HOOK" >/dev/null 2>&1
}

run() { # run <BLOCK|ALLOW> <agent> <tool> <file_path>
  local expect="$1" agent="$2" tool="$3" path="$4" rc
  pipe "$agent" "$tool" "$path"
  rc=$?
  _record "$expect" "$(_classify "$rc")" "$agent $tool -> $path"
}

echo "--- fill-drafter: allowed ---"
run ALLOW fill-drafter Write "$SCRATCH/out/fill.yaml"
run ALLOW fill-drafter Write "$SCRATCH/ws/outputs/draft/unknowns.txt"
run ALLOW fill-drafter Write "$SCRATCH/ws/outputs/draft/draft-result.json"
run ALLOW fill-drafter Write "$SCRATCH/ws/stages/003-draft-fill.json"
run ALLOW fill-drafter Write "$SCRATCH/ws/stages/012-draft-fill.json"
run ALLOW fill-drafter Read "$REPO_ROOT/src/forms/spec.py"
run ALLOW fill-drafter Grep "$REPO_ROOT"
run ALLOW fill-drafter Glob "$REPO_ROOT"

echo "--- fill-drafter: Write inside a checkout: must BLOCK ---"
run BLOCK fill-drafter Write "$REPO_ROOT/src/mail/cli.py"
run BLOCK fill-drafter Write "$REPO_ROOT/new-fill.yaml"
run BLOCK fill-drafter Write "$REPO_ROOT/.claude/worktrees/x/draft/unknowns.txt"
run BLOCK fill-drafter Write "$SCRATCH/fakerepo/sub/fill.yaml"
run BLOCK fill-drafter Write "$SCRATCH/fakerepo/draft/unknowns.txt"
run BLOCK fill-drafter Write "$SCRATCH/out/link-to-file.yaml"
run BLOCK fill-drafter Write "$SCRATCH/out/link-to-dir/mail/cli.py"
run BLOCK fill-drafter Write "$SCRATCH/out/link-to-dir/draft/unknowns.txt"

echo "--- fill-drafter: Write elsewhere: must BLOCK ---"
run BLOCK fill-drafter Write "src/mail/cli.py"
run BLOCK fill-drafter Write "$SCRATCH/out/../out/fill.yaml"
run BLOCK fill-drafter Write "$SCRATCH/out/open.yaml"
run BLOCK fill-drafter Write "$SCRATCH/out/creds.yaml"
run BLOCK fill-drafter Write "$SCRATCH/out/notes.txt"
run BLOCK fill-drafter Write "$SCRATCH/out/new.yaml"
run BLOCK fill-drafter Write "$SCRATCH/ws/unknowns.txt"
run BLOCK fill-drafter Write "$SCRATCH/ws/draft/other.txt"
run BLOCK fill-drafter Write "$SCRATCH/ws/stages/003-other.json"
run BLOCK fill-drafter Write "$SCRATCH/ws/stages/x/003-draft-fill.json"
run BLOCK fill-drafter Write "$SCRATCH/ws/stages/03-draft-fill.json"
run BLOCK fill-drafter Write "$SCRATCH/ws/stages/0003-draft-fill.json"
run BLOCK fill-drafter Write "$SCRATCH/ws/003-draft-fill.json"
run BLOCK fill-drafter Write "$SCRATCH/ws/stages/003-draft-fill.json/../003-x.json"
run BLOCK fill-drafter Write "$REPO_ROOT/stages/003-draft-fill.json"
run BLOCK fill-drafter Write ""

echo "--- fill-drafter: not on this run's allowlist: must BLOCK ---"
run BLOCK fill-drafter Write "$SCRATCH/out/rewrite.yaml"
run BLOCK fill-drafter Write "$SCRATCH/out/prior.yaml"
run BLOCK fill-drafter Write "$SCRATCH/ws/draft/unknowns.txt"
run BLOCK fill-drafter Write "$SCRATCH/other/outputs/draft/unknowns.txt"
run BLOCK fill-drafter Write "$SCRATCH/other/stages/003-draft-fill.json"
run BLOCK fill-drafter Write "$SCRATCH/allow.txt"

echo "--- fill-drafter: untrusted or missing allowlist: must BLOCK everything ---"
GOOD_AL="$FILL_DRAFTER_ALLOWLIST"
export FILL_DRAFTER_ALLOWLIST="$SCRATCH/missing.txt"
run BLOCK fill-drafter Write "$SCRATCH/out/fill.yaml"
run BLOCK fill-drafter Write "$SCRATCH/ws/outputs/draft/unknowns.txt"
cp "$GOOD_AL" "$SCRATCH/loose.txt"
chmod 664 "$SCRATCH/loose.txt"
export FILL_DRAFTER_ALLOWLIST="$SCRATCH/loose.txt"
run BLOCK fill-drafter Write "$SCRATCH/out/fill.yaml"
ln -s "$GOOD_AL" "$SCRATCH/link.txt"
export FILL_DRAFTER_ALLOWLIST="$SCRATCH/link.txt"
run BLOCK fill-drafter Write "$SCRATCH/out/fill.yaml"
cp "$GOOD_AL" "$SCRATCH/stale.txt"
chmod 600 "$SCRATCH/stale.txt"
touch -t 200001010000 "$SCRATCH/stale.txt"
export FILL_DRAFTER_ALLOWLIST="$SCRATCH/stale.txt"
run BLOCK fill-drafter Write "$SCRATCH/out/fill.yaml"
run BLOCK fill-drafter Write "$SCRATCH/ws/outputs/draft/unknowns.txt"
FILL_DRAFTER_ALLOWLIST_TTL=99999999999 run ALLOW fill-drafter Write "$SCRATCH/out/fill.yaml"
FILL_DRAFTER_ALLOWLIST_TTL=abc run BLOCK fill-drafter Write "$SCRATCH/out/fill.yaml"
export FILL_DRAFTER_ALLOWLIST="$GOOD_AL"

echo "--- fill-drafter: other tools: must BLOCK ---"
run BLOCK fill-drafter Edit "$SCRATCH/out/fill.yaml"
run BLOCK fill-drafter NotebookEdit "$SCRATCH/out/fill.yaml"
run BLOCK fill-drafter WebFetch "$SCRATCH/out/fill.yaml"
run BLOCK fill-drafter Agent "$SCRATCH/out/fill.yaml"
run BLOCK fill-drafter mcp__anything__tool "$SCRATCH/out/fill.yaml"
jq -n '{agent_type:"fill-drafter",tool_name:"Bash",tool_input:{command:"ls"}}' | bash "$HOOK" >/dev/null 2>&1
_record BLOCK "$(_classify $?)" "fill-drafter Bash: ls"
jq -n --arg p "$SCRATCH/out/fill.yaml" \
  '{agent_type:"fill-drafter",tool_name:"Bash",tool_input:{command:("cat /etc/passwd > " + $p)}}' \
  | bash "$HOOK" >/dev/null 2>&1
_record BLOCK "$(_classify $?)" "fill-drafter Bash: redirect into fill file"

echo "--- fail closed on a bad payload ---"
printf 'not json' | bash "$HOOK" >/dev/null 2>&1
_record BLOCK "$(_classify $?)" "non-JSON payload"
printf '{"agent_type":{},"tool_name":"Write"}' | bash "$HOOK" >/dev/null 2>&1
_record BLOCK "$(_classify $?)" "agent_type is an object"

echo "--- other agents and the main session are untouched ---"
run ALLOW code-writer Write "$REPO_ROOT/src/mail/cli.py"
run ALLOW doc-writer Write "$SCRATCH/out/notes.txt"
run ALLOW form-spec-author Write "$SCRATCH/out/new.yaml"
jq -n '{tool_name:"Bash",tool_input:{command:"ls"}}' | bash "$HOOK" >/dev/null 2>&1
_record ALLOW "$(_classify $?)" "main session Bash"
jq -n '{agent_type:"code-writer",tool_name:"Bash",tool_input:{command:"ls"}}' | bash "$HOOK" >/dev/null 2>&1
_record ALLOW "$(_classify $?)" "code-writer Bash"

_summary fill-drafter-guard
