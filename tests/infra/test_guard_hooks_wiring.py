"""The guard hooks must be wired into the harness, not merely present and passing.

Split out of the guard-hook wrapper (see ``test_guard_hooks_suites.py`` for why the
shell suites run under unittest discovery at all). The suites exercise each hook
script by piping payloads at it directly; that proves the script works and says
nothing about whether the harness invokes it. ``block-destructive-bash.sh`` and
``block-protected-paths.sh`` once shipped with suites, a README and no
``PreToolUse`` entry in any settings file, so every guard was dormant while the
suites stayed green. These tests assert the wiring itself.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess  # nosec B404 - runs trusted in-repo shell suites
import unittest
from pathlib import Path

from tests.fixtures import repo_root
from tests.infra.guard_hooks_helpers import HOOKS_DIR


class TestGuardHooksAreWired(unittest.TestCase):
    """The guards must be WIRED, not merely present and passing their suites.

    Everything else in this file exercises the hook scripts by piping payloads at
    them directly. That proves each SCRIPT works. It says nothing about whether
    the harness ever invokes them -- and the two are independent.

    That gap was not hypothetical. ``block-destructive-bash.sh`` and
    ``block-protected-paths.sh`` shipped with suites, a README, and **no
    ``PreToolUse`` entry in any settings file**. Every protection in them was
    dormant, while this suite reported green, because a passing script test and a
    live hook are different claims. Deleting the settings block today would
    reproduce exactly that state: all hook cases green, all guards off.

    So these tests assert the wiring itself.
    """

    SETTINGS = repo_root() / ".claude" / "settings.json"

    # Test-only seam. The executing test below has to be provable -- the way to
    # show it can tell an enforcing hook from a swallowed one is to point it at a
    # settings file with `|| true` appended and watch it go red. Editing the real
    # .claude/settings.json to do that is not an option: a guard hook blocks
    # writes to it, and a probe that mutates the file it is validating can leave
    # the repo in the broken state if it dies mid-run. So the path is overridable
    # for a probe, and the override is deliberately NOT read from anywhere in the
    # normal path -- unset, every test reads the real file.
    SETTINGS_ENV_OVERRIDE = "DANCING_BEAR_GUARD_SETTINGS"

    # Every hook script that must be reachable from a PreToolUse entry, with the
    # tools its matcher has to cover. Keyed by script name so a renamed script
    # fails here rather than silently dropping its coverage.
    REQUIRED_HOOKS = {
        "block-destructive-bash.sh": {"Bash"},
        "block-protected-paths.sh": {"Write", "Edit"},
        "block-readonly-role-writes.sh": {"Write", "Edit", "Bash"},
        "fill-drafter-guard.sh": {"Write", "Bash"},
    }

    def _settings_path(self) -> Path:
        override = os.environ.get(self.SETTINGS_ENV_OVERRIDE)
        return Path(override) if override else self.SETTINGS

    def _pre_tool_use(self) -> list[dict]:
        settings = self._settings_path()
        self.assertTrue(settings.is_file(), f"missing {settings}")
        data = json.loads(settings.read_text(encoding="utf-8"))
        hooks = data.get("hooks", {})
        entries = hooks.get("PreToolUse")
        self.assertIsInstance(
            entries,
            list,
            msg=(
                "no PreToolUse block in .claude/settings.json -- the guard hooks are "
                "dormant. Their own suites will still pass; that is the point of this "
                "test."
            ),
        )
        return entries

    # A command counts as invoking a guard only if it runs THAT script: `bash` (or a
    # path ending in it) followed by a path whose basename is the script, optionally
    # quoted, with $CLAUDE_PROJECT_DIR or another prefix in front.
    #
    # A substring test is what this replaced, and it was too weak in three separate
    # ways -- all three demonstrated against the real settings file rather than
    # reasoned about. It accepted a hook whose `type` was not "command", a command
    # that merely MENTIONED the filename while running `echo`, and a command pointing
    # at a copy of the script somewhere else entirely. Each of those is a dormant
    # guard reported as active, which is the exact failure this class exists to catch.
    # Shell operators that end one command and begin another, so the token after
    # them is a command word again rather than an argument.
    _SEPARATORS = frozenset({";", "&&", "||", "|", "&", "(", ")", "{", "}"})

    def _invocations(self, command: str) -> list[tuple[str, str]]:
        """Return (interpreter, operand) pairs where the operand is being RUN.

        Tokenised with ``shlex`` rather than matched with a regex, because the
        question -- "is this token a command word or an argument?" -- is
        structural, and a regex cannot answer it. The previous version matched
        ``bash`` anywhere after whitespace, so ``echo bash <path>`` counted as an
        invocation even though it only prints the path. Demonstrated against the
        real settings file, along with a commented-out command and a path
        mentioned inside an echo string; all three reported a dormant guard as
        wired.

        Position is what decides it: a token is a command word only at the start
        of the command or immediately after a separator. ``bash`` sitting in
        argument position is an argument.
        """
        try:
            tokens = shlex.split(command, comments=True)
        except ValueError:
            # Unbalanced quotes -- treat as running nothing rather than guessing.
            return []

        pairs: list[tuple[str, str]] = []
        for index in self._command_word_positions(tokens):
            token = tokens[index]
            if Path(token).name not in {"bash", "sh", "zsh"}:
                continue
            operand = self._first_operand(tokens[index + 1 :])
            if operand is not None:
                pairs.append((token, operand))
        return pairs

    def _command_word_positions(self, tokens: list[str]) -> list[int]:
        """Indices of tokens in command position (start, or after a separator)."""
        positions: list[int] = []
        at_command_position = True
        for index, token in enumerate(tokens):
            if token in self._SEPARATORS:
                at_command_position = True
                continue
            if at_command_position:
                # Env-var assignments (FOO=bar cmd) keep the NEXT token in
                # command position rather than consuming it.
                if "=" in token and not token.startswith("="):
                    continue
                positions.append(index)
            at_command_position = False
        return positions

    def _first_operand(self, rest: list[str]) -> str | None:
        """First non-flag token before the next separator, or None."""
        for token in rest:
            if token in self._SEPARATORS:
                return None
            if token.startswith("-"):
                continue
            return token
        return None

    def _invoked_scripts(self, hook: dict) -> set[str]:
        """Return the guard scripts a hook actually invokes, or an empty set.

        Empty for a non-command hook, for a command that does not run a script at
        all, for one that only mentions a script's path, and for one that runs a
        script from outside this repo's hooks dir.
        """
        if hook.get("type") != "command":
            return set()
        command = hook.get("command", "")
        if not isinstance(command, str):
            return set()
        found: set[str] = set()
        for _interpreter, operand in self._invocations(command):
            script = Path(operand).name
            if script not in self.REQUIRED_HOOKS:
                continue
            # The invoked path must resolve to the repo's own hooks directory. A
            # command running a same-named script from elsewhere leaves this guard
            # dormant while looking wired.
            expanded = operand.replace("$CLAUDE_PROJECT_DIR", str(repo_root()))
            expanded = expanded.replace("${CLAUDE_PROJECT_DIR}", str(repo_root()))
            parent = Path(expanded).parent
            if str(parent) in {"", "."}:
                continue
            if parent.resolve() != HOOKS_DIR.resolve():
                continue
            found.add(script)
        return found

    def test_every_guard_script_is_wired(self) -> None:
        """Each guard is actually INVOKED by a command hook, not merely named."""
        entries = self._pre_tool_use()
        wired = {
            script
            for entry in entries
            for hook in entry.get("hooks", [])
            for script in self._invoked_scripts(hook)
        }
        missing = set(self.REQUIRED_HOOKS) - wired
        self.assertEqual(
            missing,
            set(),
            msg=(
                f"these guard scripts are not invoked by any PreToolUse command hook: "
                f"{sorted(missing)}. Naming a script in a non-command hook, in a "
                f"command that runs something else, or at a path outside "
                f"{HOOKS_DIR} all leave the guard dormant."
            ),
        )

    def test_each_matcher_covers_the_tools_its_guard_needs(self) -> None:
        """A wired hook whose matcher omits a tool is half-dormant.

        ``block-readonly-role-writes.sh`` was wired as ``Write`` only while its
        Bash branch existed, so `echo x > src/mail/cli.py` walked straight past a
        guard that was, by the previous test's standard, correctly wired.
        """
        entries = self._pre_tool_use()
        # Accumulate per script: a guard may legitimately be wired by more than one
        # entry, and it is covered if the union of those matchers covers its tools.
        covered: dict[str, set[str]] = {s: set() for s in self.REQUIRED_HOOKS}
        for entry in entries:
            matcher = entry.get("matcher", "")
            tools = set(matcher.split("|")) if matcher else set()
            for hook in entry.get("hooks", []):
                for script in self._invoked_scripts(hook):
                    covered[script] |= tools

        for script, needed in self.REQUIRED_HOOKS.items():
            if not covered[script]:
                continue  # not wired at all -- the other test reports that
            self.assertLessEqual(
                needed,
                covered[script],
                msg=(
                    f"{script} is wired with matcher coverage "
                    f"{sorted(covered[script])}, which does not cover "
                    f"{sorted(needed - covered[script])}. The guard would be "
                    f"silently inactive for those tools."
                ),
            )

    def test_wired_commands_point_at_files_that_exist(self) -> None:
        """A wired path that does not resolve is a guard that cannot run."""
        entries = self._pre_tool_use()
        for entry in entries:
            for hook in entry.get("hooks", []):
                for script in self._invoked_scripts(hook):
                    self.assertTrue(
                        (HOOKS_DIR / script).is_file(),
                        msg=f"{script} is wired but missing from {HOOKS_DIR}",
                    )

    # A payload each guard must BLOCK, i.e. must make the configured command exit 2.
    #
    # Every one of these was verified by piping it at the hook directly before being
    # written down -- none is inferred from reading the script. They are also the
    # shapes the hooks' own suites use, so a hook change that invalidates a payload
    # fails that suite too rather than silently turning this test into a no-op.
    #
    # `{repo_root}` is substituted at call time. block-readonly-role-writes.sh judges
    # a relative file_path against the payload's own `cwd`, so the field is load-
    # bearing: without it the path is unresolvable and the hook may not block.
    _BLOCKING_PAYLOADS = {
        "block-destructive-bash.sh": {
            "tool_name": "Bash",
            "tool_input": {"command": "rm -rf /"},
        },
        "block-protected-paths.sh": {
            "tool_name": "Write",
            "tool_input": {"file_path": "{home}/.ssh/id_rsa", "content": "x"},
        },
        "block-readonly-role-writes.sh": {
            "agent_type": "researcher",
            "cwd": "{repo_root}",
            "tool_name": "Write",
            "tool_input": {"file_path": "src/mail/cli.py", "content": "x"},
        },
        "fill-drafter-guard.sh": {
            "agent_type": "fill-drafter",
            "cwd": "{repo_root}",
            "tool_name": "Bash",
            "tool_input": {"command": "ls"},
        },
    }

    @staticmethod
    def _substitute(value: object, repo: str, home: str) -> object:
        """Fill {repo_root}/{home} placeholders through a nested payload."""
        if isinstance(value, str):
            return value.format(repo_root=repo, home=home)
        if isinstance(value, dict):
            return {k: TestGuardHooksAreWired._substitute(v, repo, home) for k, v in value.items()}
        return value

    def test_wired_commands_actually_block(self) -> None:
        """Run each configured command for real and assert it exits 2.

        WHY EXECUTION AND NOT ANOTHER PARSE
        -----------------------------------
        Every other test in this class inspects the settings TEXT. That proves a
        command naming a guard is configured; it proves nothing about whether the
        guard's decision survives to the harness. Claude reads exit status 2 as
        "blocked", and a status-swallowing wrapper erases it without touching the
        command's text at all::

            bash "$CLAUDE_PROJECT_DIR/.claude/hooks/block-readonly-role-writes.sh" || true

        That command passes every textual check above -- correct interpreter,
        correct operand, resolving inside the repo's hooks dir, matcher intact --
        and exits 0 on a payload the hook blocked. The guard is dormant and the
        wiring suite is green, which is precisely the state this whole class was
        written after discovering. Measured, not reasoned about: piping the
        researcher payload through that wrapper exits 0 while the bare hook exits
        2.

        A blacklist of swallowing constructs would be the wrong fix -- `|| true`,
        `; true`, `| cat`, `set +e`, a wrapper script, and `exit 0` at the end of a
        multi-command hook all have the same effect and no finite pattern list
        catches them. Running the command is the only check that covers the class
        rather than the instances.

        SCOPE: every guard in REQUIRED_HOOKS has a verified blocking payload, so
        all three are executed. A future guard added without one would be caught
        by the assertion below rather than silently skipped.
        """
        missing = shutil.which("bash") is None or shutil.which("jq") is None
        self.assertFalse(
            missing,
            msg="bash and jq are required to execute the configured hook commands",
        )

        repo = str(repo_root())
        home = str(Path.home())
        executed: set[str] = set()

        for entry in self._pre_tool_use():
            for hook in entry.get("hooks", []):
                for script in self._invoked_scripts(hook):
                    payload = self._BLOCKING_PAYLOADS.get(script)
                    self.assertIsNotNone(
                        payload,
                        msg=(
                            f"{script} is wired but has no verified blocking payload "
                            f"in _BLOCKING_PAYLOADS, so its exit status is never "
                            f"checked. Add one -- and verify it blocks by piping it "
                            f"at the hook -- rather than leaving the guard unproven."
                        ),
                    )
                    self._assert_command_blocks(
                        script,
                        hook["command"],
                        json.dumps(self._substitute(payload, repo, home)),
                        repo,
                    )
                    executed.add(script)

        # Guards the guard: an empty settings block, or _invoked_scripts returning
        # nothing, would satisfy the loop above by never entering it.
        self.assertEqual(
            executed,
            set(self.REQUIRED_HOOKS),
            msg=(
                f"only {sorted(executed)} were executed; "
                f"{sorted(set(self.REQUIRED_HOOKS) - executed)} never ran, so their "
                f"exit status is unproven"
            ),
        )

    def _assert_command_blocks(self, script: str, command: str, payload: str, repo: str) -> None:
        """Run the command string AS CONFIGURED and require exit 2.

        Run through the shell rather than tokenised and exec'd, because the point
        is to exercise the command exactly as the harness would -- including any
        `|| true`, pipeline, or subshell that a tokenised re-execution would
        discard along with the bug it hides.
        """
        env = dict(os.environ)
        env["CLAUDE_PROJECT_DIR"] = repo
        # B602: the command comes from this repo's own settings.json, which is the
        # artifact under test. Running it through the shell is the whole point --
        # see the docstring. No external input reaches it.
        proc = subprocess.run(  # nosec B602 - in-repo settings command, executed deliberately
            command,
            shell=True,
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=repo,
            env=env,
            timeout=60,
        )
        self.assertEqual(
            proc.returncode,
            2,
            msg=(
                f"the configured command for {script} exited {proc.returncode} on a "
                f"payload the hook blocks when run directly. Exit 2 is how a block "
                f"reaches Claude; any other status leaves the guard dormant while "
                f"the textual wiring tests stay green.\n"
                f"  command: {command}\n"
                f"  payload: {payload}\n"
                f"  stdout:  {proc.stdout}\n"
                f"  stderr:  {proc.stderr}"
            ),
        )


if __name__ == "__main__":
    unittest.main()
