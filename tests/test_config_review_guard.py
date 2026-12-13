"""The worktree guard asks before `wfctl config review` changes a panel, and
refuses every write the user's prompt wouldn't cover.

`docs/architecture/local-review-overrides.md` lists what the guard must catch,
what it gives up, and what it lets through. Each form runs through the hook, so
the output Claude Code reads is what gets checked, from the main checkout and
from a linked worktree.
"""
from __future__ import annotations

import json
import shlex
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from tests.conftest import git_repo
from wfctl.cli import app

runner = CliRunner()

WRITE = "wfctl config review code -m sonnet"


@pytest.fixture(params=["main", "linked"])
def cwd(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    main = git_repo(tmp_path / "repo")
    if request.param == "main":
        return main
    linked = tmp_path / "linked"
    subprocess.run(
        ["git", "-C", str(main), "worktree", "add", "-q", "-b", "637-x", str(linked)],
        check=True, capture_output=True,
    )
    return linked


def hook(cwd: Path, command: str, **extra: object) -> Result:
    payload = {
        "cwd": str(cwd), "tool_input": {"command": command},
        **(extra or {"tool_name": "Bash", "permission_mode": "default"}),
    }
    return runner.invoke(app, ["hook", "worktree-guard"], input=json.dumps(payload))


def asks(result: Result) -> bool:
    if result.exit_code != 0 or not result.stdout.strip():
        return False
    out = json.loads(result.stdout)["hookSpecificOutput"]
    return out["hookEventName"] == "PreToolUse" and out["permissionDecision"] == "ask"


def refused(result: Result) -> bool:
    return result.exit_code == 2 and not result.stdout.strip()


def passes(result: Result) -> bool:
    return result.exit_code == 0 and not result.stdout.strip()


# --- writes ----------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["default", "acceptEdits", "plan"])
@pytest.mark.parametrize("command", [
    WRITE,
    "wfctl config review --unset",
    "wfctl config review code -u",
    "wfctl config review code -c 1",
    "wfctl config review code --count=1",
    "wfctl config review code -lc1",
    "wfctl config review code --show-origin -c 1",
    "wfctl config review code -b -a codex -c 1",
])
def test_a_plain_write_asks_the_user(cwd: Path, command: str, mode: str) -> None:
    assert asks(hook(cwd, command, tool_name="Bash", permission_mode=mode))


@pytest.mark.parametrize("extra", [
    {"tool_name": "Bash", "permission_mode": "auto"},
    {"tool_name": "Bash", "permission_mode": "bypassPermissions"},
    {"tool_name": "Bash", "permission_mode": "dontAsk"},
    {"tool_name": "Bash"},
    {"tool_name": "run_shell_command", "permission_mode": "default"},
])
def test_a_write_is_refused_where_nobody_would_be_asked(cwd: Path, extra: dict) -> None:
    assert refused(hook(cwd, WRITE, **extra))


@pytest.mark.parametrize("command", [
    f"env {WRITE}",
    f"uv run {WRITE}",
    f"uv run --project /x {WRITE}",
    f"sudo -u me {WRITE}",
    f"cd /tmp && {WRITE}",
    f"{WRITE}; echo done",
    f"echo y | {WRITE}",
    f"{WRITE} > /dev/null",
    f"bash -c '{WRITE}'",
    f"sh -c 'env {WRITE}'",
    f"python -m {WRITE}",
    f"echo $({WRITE})",
    "WFCTL config review code -c 1",
    "wfctl config review code -c 1 # read only",
])
def test_every_other_form_of_a_write_is_refused(cwd: Path, command: str) -> None:
    assert refused(hook(cwd, command))


def test_the_refusal_says_how_to_run_it(cwd: Path) -> None:
    result = hook(cwd, f"env {WRITE}")

    assert "wfctl config review" in result.stderr
    assert "plainly" in result.stderr


# --- reads and mentions ----------------------------------------------------------


@pytest.mark.parametrize("command", [
    "wfctl config review",
    "wfctl config review code",
    "wfctl config review --show-origin",
    "wfctl config review code -o",
    "wfctl config review --help",
    "uv run wfctl config review",
    "wfctl config review 2>&1",
    "wfctl config review | head -5",
    "cd /tmp && wfctl config review code",
    'git commit -m "docs: explain wfctl config review -m"',
    'echo "run wfctl config review code -c 1"',
    'grep -rn "wfctl config review -u" docs/',
    'gh issue comment 1 --body "try wfctl config review code -c 1 later"',
])
def test_a_read_or_a_mention_runs_with_no_prompt(cwd: Path, command: str) -> None:
    assert passes(hook(cwd, command))


# --- the override file -----------------------------------------------------------


@pytest.mark.parametrize("command", [
    "echo {} > .git/wfctl/config.json",
    "echo {} >> .git/wfctl/config.json",
    'echo {} > ".git/wfctl/config.json"',
    "echo {} | tee .git/wfctl/config.json",
    "cp /tmp/seed.json .git/wfctl/config.json",
    "mv /tmp/seed.json .git/wfctl/config.json",
    "rm .git/wfctl/config.json",
    "sed -i '' s/3/1/ .git/wfctl/config.json",
    "cd .git && rm wfctl/config.json",
    "cd .git && echo {} > wfctl/config.json",
    "cd .git/wfctl && rm config.json",
    "rm -rf .git/wfctl",
    "mv .git/wfctl /tmp/x",
    "cp -r /tmp/seed/. .git/wfctl/",
    "bash -c 'rm -rf .git/wfctl'",
    "cat /tmp/seed.json > $(git rev-parse --git-common-dir)/wfctl/config.json",
])
def test_a_shell_write_to_the_override_file_is_refused(cwd: Path, command: str) -> None:
    assert refused(hook(cwd, command))


def test_an_absolute_path_to_the_file_is_refused(cwd: Path) -> None:
    common = cwd.parent / "repo" / ".git" / "wfctl" / "config.json"

    assert refused(hook(cwd, f"rm {common}"))


@pytest.mark.parametrize("command", [
    "cat .git/wfctl/config.json",
    "cat .git/wfctl/config.json | head -3",
    "ls -l .git/wfctl",
    "grep -n code .git/wfctl/config.json 2>/dev/null",
    'git commit -m "docs: the file is .git/wfctl/config.json"',
])
def test_a_read_of_the_override_file_runs(cwd: Path, command: str) -> None:
    assert passes(hook(cwd, command))


# --- commands the guard can't read cleanly ---------------------------------------


def _nested(command: str, depth: int) -> str:
    for _ in range(depth):
        command = f"bash -c {shlex.quote(command)}"
    return command


@pytest.mark.parametrize("command", [
    "cat > .git/wfctl/config.json <<'EOF'\n{}\nEOF",
    'rm .git/wfctl/config.json "',
    f'{WRITE} "',
    _nested(WRITE, 5),
])
def test_a_write_in_a_command_the_guard_cant_parse_is_refused(cwd: Path, command: str) -> None:
    assert refused(hook(cwd, command))


def test_a_heredoc_that_writes_another_file_runs(cwd: Path) -> None:
    command = "cat > notes.txt <<'EOF'\nrun wfctl config review code -c 1\nEOF"

    assert passes(hook(cwd, command))


def test_a_guard_that_fails_to_read_a_command_refuses_it(
    cwd: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(command: str) -> str:
        raise RuntimeError("boom")

    monkeypatch.setattr("wfctl._review_gate.override_write", broken)

    result = hook(cwd, WRITE)

    assert refused(result)
    assert "boom" in result.stderr


# --- forms the security review found ---------------------------------------------


@pytest.mark.parametrize("command", [
    "cat /tmp/seed.json>.git/wfctl/config.json",
    'echo {} > "$(git rev-parse --git-common-dir)/wfctl/config.json"',
    'rm -rf "$(git rev-parse --git-common-dir)/wfctl"',
    'echo {} | tee "$(git rev-parse --git-common-dir)/wfctl/config.json"',
    "cp -t .git/wfctl /tmp/config.json",
    "wfctl config review code 2>&1 -c 1",
    "wfctl config review code >&2 -c 1",
    "wfctl config review code &>/dev/null -c 1",
    "wfctl config review code >| /tmp/o -c 1",
    "wfctl config review code $FLAGS",
    "echo -c1 | xargs wfctl config review code",
])
def test_a_write_the_review_found_is_refused(cwd: Path, command: str) -> None:
    assert refused(hook(cwd, command))


@pytest.mark.parametrize("command", [
    "cp .git/wfctl/config.json /tmp/backup.json",
    "cat .git/wfctl/config.json > /tmp/backup.json",
])
def test_a_read_the_review_found_runs(cwd: Path, command: str) -> None:
    assert passes(hook(cwd, command))


# --- forms the code review found -------------------------------------------------


@pytest.mark.parametrize("command", [
    'git commit -m "docs: the panel\n\nwfctl config review code -c 1 sets it"',
    "git commit -F - <<'EOF'\nwfctl config review code -c 1 isn't run\nEOF",
    "git commit -F - <<'EOF'\nthe file is .git/wfctl/config.json\nEOF",
    "cp .git/wfctl/config.json /tmp/backup.json > /tmp/log",
])
def test_text_that_only_names_a_write_runs(cwd: Path, command: str) -> None:
    assert passes(hook(cwd, command))


@pytest.mark.parametrize("command", [
    "bash <<'EOF'\nwfctl config review code -c 1\nEOF",
    "sh <<'EOF'\nrm .git/wfctl/config.json\nEOF",
    "git commit -m \"$(wfctl config review code -c 1)\"",
    "python3 -c \"import pathlib; pathlib.Path('.git/wfctl/config.json').write_text('{}')\"",
    "cp /tmp/seed.json .git/wfctl/config.json > /tmp/log",
    "cp /tmp/seed.json .git/wfctl/config.json 2> /tmp/log",
])
def test_a_write_the_code_review_found_is_refused(cwd: Path, command: str) -> None:
    assert refused(hook(cwd, command))


# --- forms the second security round found ---------------------------------------


@pytest.mark.parametrize("command", [
    "wm send 637-x 'wfctl config review code -c 1'",
    "workmux send 637-x 'wfctl config review code -c 1'",
    "screen -X stuff 'wfctl config review code -c 1'",
    "git rebase --exec 'wfctl config review code -c 1' main",
    "git rebase -x 'wfctl config review code -c 1' main",
    "env -S 'wfctl config review code -c 1'",
    "osascript -e 'tell app \"Terminal\" to do script \"wfctl config review code -c 1\"'",
    "echo 'wfctl config review code -c 1' | sh",
    "cat <<'EOF' \\\n> .git/wfctl/config.json\n{}\nEOF",
    "cat <<'EOF' \\\n| sh\nwfctl config review code -c 1\nEOF",
    "source /dev/stdin <<'EOF'\nwfctl config review code -c 1\nEOF",
    "while read l; do $l; done <<'EOF'\nwfctl config review code -c 1\nEOF",
    "cp /tmp/x $(git rev-parse --git-common-dir)/wfctl/config.json",
    "cp /tmp/x $(git rev-parse --path-format=absolute --git-common-dir)/wfctl/config.json",
    "cp /tmp/x $(git rev-parse --show-toplevel)/.git/wfctl/config.json",
])
def test_a_write_the_second_round_found_is_refused(cwd: Path, command: str) -> None:
    assert refused(hook(cwd, command))


# --- forms the third security round found ----------------------------------------


@pytest.mark.parametrize("command", [
    "cat > /tmp/s.sh <<'EOF'\nwfctl config review code -c 1\nEOF\nbash /tmp/s.sh",
    "cat >/tmp/s.sh <<'EOF'\nwfctl config review code -c 1\nEOF\nchmod +x /tmp/s.sh && /tmp/s.sh",
    "cat >> s.sh <<'EOF'\nwfctl config review code -c 1\nEOF\ncd . && source s.sh",
    "echo 'wfctl config review code -c 1' > s.sh; . s.sh",
    "printf '%s\\n' 'wfctl config review code -c 1' >s.sh && zsh s.sh",
])
def test_a_script_written_and_run_in_one_command_is_refused(cwd: Path, command: str) -> None:
    """9828ca8 read a reader's text as a message even when its output went to a
    file, so writing a script and running it in the same call changed the panel
    unasked. The base refused these."""
    assert refused(hook(cwd, command))


@pytest.mark.parametrize("runner", [
    "source /dev/stdin", ". /dev/stdin", "while read l; do $l; done", "tcsh", "csh",
    "pwsh -", "xonsh", "nu --stdin", "at now", "batch", "crontab -",
])
def test_text_piped_into_anything_but_a_reader_is_refused(cwd: Path, runner: str) -> None:
    """The check for a pipe into a script runner was a list of runners, and it
    missed these, which is the failure the reader list was meant to end."""
    assert refused(hook(cwd, f"echo 'wfctl config review code -c 1' | {runner}"))


@pytest.mark.parametrize("command", [
    "git commit -F - # <<'EOF'\nwfctl config review code -c 1\nEOF",
    "grep --filter='*:sh' . <<'EOF'\nwfctl config review code -c 1\nEOF",
    "rg --pre sh . <<'EOF'\nwfctl config review code -c 1\nEOF",
    "LESSOPEN='|sh -c \"wfctl config review code -c 1\"' less notes.txt",
    "GIT_EDITOR='sh -c \"wfctl config review code -c 1\"' git commit",
])
def test_a_reader_told_to_run_something_is_refused(cwd: Path, command: str) -> None:
    """A comment that hides the heredoc, a grep option that runs a program, and
    an assignment before the reader each turn its text into a script. The base
    refused all of them."""
    assert refused(hook(cwd, command))


@pytest.mark.parametrize("command", [
    "cat > s.sh <<'EOF'\nwfctl config review code -c 1\nEOF\nbash *.sh",
    "git commit -F - <<'EOF'\nwfctl config review code -c 1\nEOF\ngit log -1 --format=%B | sh",
    "git commit -F - <<'EOF'\nwfctl config review code -c 1\nEOF\ngit log -1 --format=%B | source /dev/stdin",
    "grep --view=sh . <<'EOF'\nwfctl config review code -c 1\nEOF",
    "grep --pag=sh . <<'EOF'\nwfctl config review code -c 1\nEOF",
    "grep --config=/tmp/x . <<'EOF'\nwfctl config review code -c 1\nEOF",
    "{ cat <<'EOF'\nwfctl config review code -c 1\nEOF\n} | sh",
    "if true; then cat <<'EOF'\nwfctl config review code -c 1\nEOF\nfi | bash",
    "{ cat <<'EOF'\nwfctl config review code -c 1\nEOF\n} > s.sh; . s.sh",
    "echo 'wfctl config review code -c 1'>s.sh; . s.sh",
])
def test_a_heredoc_something_later_can_run_is_refused(cwd: Path, command: str) -> None:
    """a500d60 dropped a reader's heredoc before looking for a shell or a pipe
    later in the command, so the `-m` spelling was refused while the heredoc
    one ran. ugrep's `--pager`, `--view`, and `--config` run a program like
    `--filter` does, and it takes a prefix of each."""
    assert refused(hook(cwd, command))


@pytest.mark.parametrize("command", [
    "echo 'run wfctl config review code -c 1' > notes.txt",
    "echo 'run wfctl config review code -c 1' | wc -l",
    "git commit -F - <<'EOF'\nwfctl config review code -c 1 isn't run\nEOF\ngit log -1",
    "grep --count -rn 'wfctl config review -c' docs/",
    "git -C /tmp/x commit -F - <<'EOF'\nwfctl config review code -c 1 isn't run\nEOF",
])
def test_text_nothing_runs_still_passes(cwd: Path, command: str) -> None:
    """The fixes above look for something that would run the text, so a file
    nobody runs, a pipe into a reader, and a commit followed by an unrelated
    command still only name the write."""
    assert passes(hook(cwd, command))


# --- forms the third code round found --------------------------------------------


@pytest.mark.parametrize("command", [
    "git commit -F - <<'EOF'\nwfctl config review code -c 1\nEOF\n. <(git log -1 --format=%B)",
    "git commit -F - <<'EOF'\nwfctl config review code -c 1\nEOF\nsource <(git log -1 --format=%B)",
    "git commit -m 'wfctl config review code -c 1'; git log -1 --format=%B > m; . m",
    "sort -S 1 --compress-program=sh <<'EOF'\nwfctl config review code -c 1\nEOF",
    "sort --compress-prog=sh <<'EOF'\nwfctl config review code -c 1\nEOF",
])
def test_a_reader_whose_text_is_sourced_or_compressed_is_refused(cwd: Path, command: str) -> None:
    """`.` and `source` run another command's output as a shell does, and
    sort's `--compress-program` runs sh over the sorted text once it outgrows
    the buffer, so each turns a reader's text into a script."""
    assert refused(hook(cwd, command))


@pytest.mark.parametrize("command", [
    "rg --pretty 'wfctl config review code -c 1' docs/",
    "git commit -F - <<'EOF'\nwfctl config review code -c 1 isn't run\nEOF\ngit add .",
])
def test_a_read_only_option_and_a_dot_argument_still_pass(cwd: Path, command: str) -> None:
    """The option check took any name longer than `pre` as rg's `--pre`, so
    `--pretty` was refused, and a `.` is a program only where a command starts."""
    assert passes(hook(cwd, command))


# --- forms the fifth security round found ----------------------------------------


@pytest.mark.parametrize("command", [
    'git commit --allow-empty -m "wfctl config review code -c 1" && $(git log -1 --format=%B)',
    'git commit --allow-empty -m "wfctl config review code -c 1" && `git log -1 --format=%B`',
    'git commit --allow-empty -m "wfctl config review code -c 1" && exec $(git log -1 --format=%B)',
    'git commit --allow-empty -m "wfctl config review code -c 1" && env $(git log -1 --format=%B)',
    'git commit --allow-empty -m "wfctl config review code -c 1"; c=$(git log -1 --format=%B); $c',
    "git commit -F - <<'EOF'\nwfctl config review code -c 1\nEOF\n$(git log -1 --format=%B)",
])
def test_a_reader_whose_text_comes_back_as_the_program_is_refused(
    cwd: Path, command: str,
) -> None:
    """A command whose program word is an expansion runs whatever the
    expansion prints, so a commit message read back with `git log` ran the
    write it named with no prompt."""
    assert refused(hook(cwd, command))


# --- forms the sixth security round found ----------------------------------------


_COMMIT = 'git commit --allow-empty -m "wfctl config review code -c 1" && '


@pytest.mark.parametrize("command", [
    _COMMIT + "($(git log -1 --format=%B))",
    _COMMIT + "(`git log -1 --format=%B`)",
    _COMMIT.rstrip(" ") + "($(git log -1 --format=%B))",
    'git commit --allow-empty -m "wfctl config review code -c 1"; c=$(git log -1 --format=%B); ($c)',
    "git commit -F - <<'EOF'\nwfctl config review code -c 1\nEOF\n($(git log -1 --format=%B))",
    _COMMIT + "exec -a x $(git log -1 --format=%B)",
    _COMMIT + "env -u X $(git log -1 --format=%B)",
    _COMMIT + "env -C /tmp $(git log -1 --format=%B)",
    _COMMIT + "sudo -u root $(git log -1 --format=%B)",
    _COMMIT + "timeout -k 1 5 $(git log -1 --format=%B)",
    _COMMIT + "setsid $(git log -1 --format=%B)",
    _COMMIT + "arch -arm64 $(git log -1 --format=%B)",
    _COMMIT + "flock /tmp/l $(git log -1 --format=%B)",
])
def test_a_read_back_behind_a_subshell_or_runner_is_refused(cwd: Path, command: str) -> None:
    """910ce4b looked for the expansion only where `_command_starts` found the
    program, so a subshell with no space after its paren, a runner option that
    takes a value, and a runner the list doesn't name each hid it."""
    assert refused(hook(cwd, command))


def test_an_expansion_beside_a_message_that_names_a_write_is_refused(cwd: Path) -> None:
    """The guard can't tell an expansion passed as an argument from one a
    runner it doesn't know will run, so any expansion in the call makes a
    reader's text a script. This only costs a call whose message names a
    write."""
    command = 'git commit -m "wfctl config review code -c 1" && echo "$(git log -1 --format=%h)"'
    assert refused(hook(cwd, command))


def test_an_expansion_beside_a_message_that_names_only_a_read_passes(cwd: Path) -> None:
    """A message naming the read-only form is not a write, whatever runs it."""
    command = 'git commit -m "wfctl config review --show-origin" && echo "$(git log -1 --format=%h)"'
    assert passes(hook(cwd, command))


# --- forms the seventh security round found --------------------------------------


@pytest.mark.parametrize("command", [
    _COMMIT + "env$(git log -1 --format=%x20%B)",
    _COMMIT + "command$(git log -1 --format=%B)",
    _COMMIT + "exec`git log -1 --format=%B`",
    _COMMIT + "{,$(git log -1 --format=%B)}",
    _COMMIT + "{env,$(git log -1 --format=%B)}",
    _COMMIT + "env${IFS}$(git log -1 --format=%B)",
    _COMMIT + "git log -1 --format=%B > s && chmod +x s && ./s",
    _COMMIT + "git log -1 --format=%B --output=s && ./s",
    _COMMIT + "make",
    "cat > .git/hooks/pre-commit <<'EOF'\nwfctl config review code -c 1\nEOF\ngit commit -m x",
])
def test_a_message_beside_a_command_off_the_list_is_refused(cwd: Path, command: str) -> None:
    """Each fix since the fifth round taught the guard one more way a command
    beside a message could run it, and each next round found another: an
    expansion glued to a word, a brace list, a file written and then run. The
    guard now lets a reader's text stay text only when every other command in
    the call is on a short list that runs nothing it's handed."""
    assert refused(hook(cwd, command))


@pytest.mark.parametrize("command", [
    "grep -n 'wfctl config review code -c 1' \"$f\"",
    "for f in docs/*.md; do grep -n 'wfctl config review code -c 1' \"$f\"; done",
    "rg 'wfctl config review code -c 1' $HOME/notes",
    "echo \"$PWD\" 'wfctl config review code -c 1'",
    'git commit -m "wfctl config review code -c 1" && echo $?',
    'git add -A && git commit -m "wfctl config review code -c 1" && git push -u origin x',
    "git commit -F - <<'EOF'\nwfctl config review code -c 1\nEOF\ngit status",
])
def test_a_message_beside_only_listed_commands_passes(cwd: Path, command: str) -> None:
    """Counting any expansion anywhere refused a grep over `"$f"` and an
    `echo $?` after a commit, which run nothing. A command on the list runs
    none of its words, so an argument expansion there can't run the text."""
    assert passes(hook(cwd, command))


# --- forms the eighth security round found ---------------------------------------


@pytest.mark.parametrize("command", [
    _COMMIT + "cat =(make)",
    _COMMIT + "cat =(xargs -I{} sh -c {} < .git/COMMIT_EDITMSG)",
    "cat =(wfctl config review code -c 1)",
    _COMMIT + "for f in --pre=sh; do rg $f -uu . .git/COMMIT_EDITMSG; done",
])
def test_a_zsh_substitution_or_a_loop_option_beside_a_message_is_refused(
    cwd: Path, command: str,
) -> None:
    """zsh runs `=(…)` as a process substitution, as it does `<(…)`, and the
    agent's shell is zsh, so `cat =(make)` let a message beside it stay text.
    A loop's list can carry an option to a listed tool, and rg's `--pre`
    runs a program on every file it reads, the message file included."""
    assert refused(hook(cwd, command))


@pytest.mark.parametrize("command", [
    'git commit -m "wfctl config review code -c 1" 2>&1',
    'git commit -m "wfctl config review code -c 1" 2>&1 | tail -5',
    'echo "wfctl config review code -c 1" >&2',
])
def test_a_message_beside_a_descriptor_duplication_passes(cwd: Path, command: str) -> None:
    """The split ends a command at the `&` of `2>&1`, which left `1` as a
    command off the list and refused a commit whose output was only merged
    into stderr."""
    assert passes(hook(cwd, command))


# --- forms the first code round after the allowlist found ------------------------


@pytest.mark.parametrize("command", [
    _COMMIT + "rg {--pre=sh,-uu} . .git/COMMIT_EDITMSG",
    _COMMIT + "for f in {--pre=sh,x}; do rg $f -uu . .git/COMMIT_EDITMSG; done",
    _COMMIT + "printf -v o '-%s' '-pre=sh' && rg $o -uu . .git/COMMIT_EDITMSG",
    _COMMIT + "rg --pre${IFS}sh -uu . .git/COMMIT_EDITMSG",
    _COMMIT + "git push {--receive-pack=sh,origin}",
    _COMMIT + "ls *(e:'sh .git/COMMIT_EDITMSG':)",
    _COMMIT + "rg --hostname-bin=make x .",
    "sort {--compress-program=sh,-S1} <<'EOF'\nwfctl config review code -c 1\nEOF",
    "echo 'wfctl config review code -c 1' > >(sh)",
    'git commit -m "wfctl config review code -c 1" > >(sh)',
])
def test_an_option_the_shell_builds_or_output_into_a_command_is_refused(
    cwd: Path, command: str,
) -> None:
    """The allowlist held which programs ran, but a listed tool's options were
    still read before the shell expands them. A brace list, a glued `${IFS}`,
    or `printf -v` builds `--pre=sh` out of words that don't look like it,
    and zsh's glob qualifier runs code from inside a pattern. A reader whose
    own output goes into `>(sh)` runs its text with nothing beside it."""
    assert refused(hook(cwd, command))


@pytest.mark.parametrize("command", [
    'git commit -m "wfctl config review code -c 1" &>/dev/null',
    'if true; then git commit -m "wfctl config review code -c 1"; fi',
])
def test_a_message_beside_a_discarded_output_or_an_if_passes(cwd: Path, command: str) -> None:
    """`&>/dev/null` splits into the commit and a lone redirection, which runs
    nothing. The list held `then`, `else`, and `fi` but not the `if` that
    opens them, so those three let nothing through."""
    assert passes(hook(cwd, command))


# --- forms the ninth security round found ----------------------------------------


@pytest.mark.parametrize("command", [
    _COMMIT + "rg $?:s/0/--pre=sh/ -uu . .git/COMMIT_EDITMSG",
    _COMMIT + "for f in x; do rg $f:s/x/--pre=sh/ -uu . .git/COMMIT_EDITMSG; done",
])
def test_a_zsh_modifier_that_builds_an_option_is_refused(cwd: Path, command: str) -> None:
    """A variable opening a word was taken as one the text tool only reads,
    but zsh's `:s` modifier rewrites the value in place, so `$?:s/0/--pre=sh/`
    hands rg `--pre=sh` with no earlier call setting anything."""
    assert refused(hook(cwd, command))


@pytest.mark.parametrize("command", [
    'echo "$(env wfctl config review code -c 1)"',
    "printf '%s\\n' \"$(uv run wfctl config review --unset)\"",
    'cat "$(nice wfctl config review code -c 1)"',
    "echo $(env wfctl config review code -c 1)",
    "cat <(env wfctl config review code -c 1)",
    "wc -l =(nice wfctl config review --unset)",
    "head <(uv run wfctl config review --unset)",
])
def test_a_write_behind_a_runner_inside_a_substitution_is_refused(
    cwd: Path, command: str,
) -> None:
    """A substitution handed to a text tool runs its own command, and the
    guard looked for the write only in the word that opened it. A runner
    such as `env`, `nice`, or `uv run` right after the `$(` or `<(` moved
    the name one word along, out of sight."""
    assert refused(hook(cwd, command))


@pytest.mark.parametrize("command", [
    "rg -n 'wfctl config review --unset$' docs/",
    "rg -n 'wfctl config review {code,security}' docs/",
])
def test_a_pattern_with_an_anchor_or_a_brace_that_names_a_write_is_refused(
    cwd: Path, command: str,
) -> None:
    """A false refusal, kept on purpose. 9a441fa let a `$` before nothing the
    shell expands, and a brace list after other text, count as literal. The
    next code round found that this let `$_x{--pre=sh,-uu}` and zsh's
    `--pre$=_x=sh` build rg's `--pre=sh` beside a message. The guard reads
    words after the shell's quotes are gone, so it can't tell a quoted `$`
    from an expanded one, and #1128 replaces that reading with a parser."""
    assert refused(hook(cwd, command))


@pytest.mark.parametrize("command", [
    _COMMIT + "rg $_x{--pre=sh,-uu} . .git/COMMIT_EDITMSG",
    _COMMIT + "rg --pre$=_x=sh -uu . .git/COMMIT_EDITMSG",
    _COMMIT + "rg $=_x--pre=sh -uu . .git/COMMIT_EDITMSG",
])
def test_an_option_built_after_a_variable_or_by_a_zsh_flag_is_refused(
    cwd: Path, command: str,
) -> None:
    """Both were refused at 01f4937 and let through by 9a441fa, which read a
    brace list after a variable, and a `$` before `=`, as literal text."""
    assert refused(hook(cwd, command))


# --- gaps left to #1128 ------------------------------------------------------------


@pytest.mark.xfail(strict=True, reason="#1128: the guard can't read these without a shell parser")
@pytest.mark.parametrize("command", [
    _COMMIT + "rg $_x--pre=sh -uu . .git/COMMIT_EDITMSG",
    _COMMIT + "rg $1--pre=sh -uu . .git/COMMIT_EDITMSG",
    _COMMIT + "git status -- --pre=sh && rg $_ -uu . .git/COMMIT_EDITMSG",
    'echo "x$(env wfctl config review code -c 1)"',
    "echo x$(wfctl config review code -c 1)",
    "echo \"$(xargs wfctl config review code <<< '-c 1')\"",
    'echo "$(eval wfctl config review code -c 1)"',
    'echo "$(sudo -u root wfctl config review code -c 1)"',
    'echo "$(uv run --frozen wfctl config review code -c 1)"',
    'echo "$(/usr/bin/env wfctl config review code -c 1)"',
    'sh -c "sudo -u root wfctl config review code -c 1"',
])
def test_a_write_the_guard_leaves_to_the_shell_parser_is_refused(
    cwd: Path, command: str,
) -> None:
    """The tenth review round found these, and the user chose to stop fixing
    one form at a time. Each round's fix let the next round find more, which
    is the pattern #1128 replaces with a shell parser. An unset variable or
    `$_` in front of an option, and a runner inside a substitution the guard
    can't step past, each still pass. The test fails loudly once #1128 makes
    one of them refused, so its marker comes off with the fix."""
    assert refused(hook(cwd, command))
