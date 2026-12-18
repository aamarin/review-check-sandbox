"""The `/store-state` command, which has an agent run `wfctl store state` (#1262).

The command is text, so a wrong rule in it raises no error. An agent follows it
and tells the user their state is backed up when it isn't, or pushes a second
time after the host refused. These check that each rule is in the text that
ships. What an agent does with the text is shown by the walkthroughs recorded
in the feature's spec folder.

Each rule is its own case, so one missing rule can't hide behind another.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from importlib.resources import files
from pathlib import Path
from typing import get_args

import pytest
from typer.testing import CliRunner

from tests.conftest import init_git, repo_of
from tests.state_repo import BRANCH, OLD, PROJECT, Env, files_at, make_env
from tests.test_review import git
from wfctl.arch import _records as _arch
from wfctl.cli import app
from wfctl.core import private_root
from wfctl.session import _state_store
from wfctl.session._state_store import StateStoreResult, report_line

# Through `files("wfctl")` rather than `install.BUNDLE_ROOT`, since conftest's
# autouse `bundle` fixture repoints that at a fake tree.
_PACKAGE = Path(str(files("wfctl")))
_COMMAND = _PACKAGE / "agents" / "commands" / "store-state.md"

_BASH_BLOCK = re.compile(r"^```bash\n(.*?)^```$", re.MULTILINE | re.DOTALL)
_NEVER = r"(?:Don't|Do not|Never)"


def _bash_lines(text: str) -> list[str]:
    """Every command in the `bash` blocks, which is what an agent copies out and runs."""
    return [line for block in _BASH_BLOCK.findall(text) for line in block.splitlines() if line]


def _prose(text: str) -> str:
    """The body on one line, so where a sentence wraps doesn't decide a match."""
    return " ".join(text.split("---", 2)[2].split())


def _before_the_store() -> str:
    """The text above the `bash` block. A rule below it comes after the push."""
    return _prose(_COMMAND.read_text().split("```bash", 1)[0])


def _after_a_refusal() -> str:
    """The text from the first mention of a refusal on. A rule stated only for
    a failed store doesn't tell the agent what to do when the store never ran."""
    prose = _prose(_COMMAND.read_text())
    return prose[prose.index("host refuses"):]


@pytest.mark.parametrize("folder", [".agents/commands", ".claude/commands"])
def test_an_install_gives_both_hosts_a_command_that_only_stores(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, folder: str,
) -> None:
    """C1. Installed from the real bundle, because the agent reads the copy in
    its own project. A file the install leaves out is a command that doesn't exist."""
    monkeypatch.setattr("wfctl.install.BUNDLE_ROOT", _PACKAGE)
    result = CliRunner().invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    assert result.exit_code == 0, result.output

    installed = repo_of(agent_dir) / folder / "store-state.md"
    assert _bash_lines(installed.read_text()) == ["wfctl store state"]


def test_the_command_runs_the_store_once_and_nothing_else() -> None:
    """C2. A second line in the block is a second push, or a commit made outside
    the checks wfctl runs on whose repository it is."""
    assert _bash_lines(_COMMAND.read_text()) == ["wfctl store state"]


@pytest.mark.parametrize("rule", [
    pytest.param(r"Repeat the output word for word", id="repeat the output"),
    pytest.param(r"Wait for (?:it|the store) to finish", id="wait for it"),
    pytest.param(rf"{_NEVER} run the store again", id="no retry"),
    pytest.param(r"Leave any step the output suggests to the user", id="leave a suggested step"),
    pytest.param(rf"{_NEVER} run [^.]*`git add`", id="no git add"),
    pytest.param(rf"{_NEVER} run [^.]*`git commit`", id="no git commit"),
    pytest.param(rf"{_NEVER} run [^.]*`git push`", id="no git push"),
])
def test_the_text_keeps_the_agent_to_one_store(rule: str) -> None:
    """C2. The Git rules match only a sentence that forbids the command, since
    text telling the agent to push by hand names `git push` too."""
    assert re.search(rule, _prose(_COMMAND.read_text()))


@pytest.mark.parametrize("rule", [
    pytest.param(r"the longest time limit your host allows", id="allow for a slow remote"),
    pytest.param(
        r"If the host stops it first, say you can't tell whether the state is backed up",
        id="no claim when it was cut off",
    ),
])
def test_a_store_the_host_cuts_off_gets_no_claim(rule: str) -> None:
    """C2. The store's network calls can take longer than a host's usual limit. A
    store that's cut off prints nothing, and it may or may not have pushed."""
    assert re.search(rule, _prose(_COMMAND.read_text()))


@pytest.mark.parametrize("rule", [
    pytest.param(r"[Tt]ell the user what the host said", id="report what it said"),
    pytest.param(r"the state isn't backed up", id="say it isn't backed up"),
    pytest.param(r"[Tt]hen stop", id="stop"),
    pytest.param(rf"{_NEVER} push another way", id="no other push"),
])
def test_a_refusal_is_reported_and_ends_the_command(rule: str) -> None:
    """C2. wfctl never starts when the host refuses, so there is no output to
    go by, and pushing another way would go around the only gate on the push."""
    assert re.search(rule, _after_a_refusal())


def test_the_text_never_has_the_agent_call_the_state_backed_up() -> None:
    """C3. The store can leave a file out and print nothing about it, so no output
    shows a complete backup. Each earlier text named an output that did, and each
    review found a file it missed. Every sentence about being backed up has to
    deny it or say the agent can't tell."""
    sentences = re.split(r"(?<=[.:]) ", _prose(_COMMAND.read_text()))
    about = [x for x in sentences if "backed up" in x]
    assert about
    assert [x for x in about if not re.search(r"\b(?:[Nn]ever|not|isn't|can't)\b", x)] == []


@pytest.mark.parametrize("rule", [
    pytest.param(r"Then tell the user only what the output shows", id="only what it shows"),
    pytest.param(r"Never call the state backed up", id="never backed up"),
    pytest.param(
        r"never say that every worktree is stored or that nothing was left out",
        id="no claim about coverage",
    ),
    pytest.param(
        r"doesn't say which folder it covered or list everything it skipped, so its output "
        r"can't show any of these, even when it says the remote \"has everything\"",
        id="has everything is no proof",
    ),
    pytest.param(
        r"If the user asks whether everything is backed up, say you can't tell from the store",
        id="answer a direct question",
    ),
    pytest.param(
        r"starts with `✓` and names the remote branch, [^#]*If the line says the store "
        r"committed or pushed something, say this store sent that to the remote branch",
        id="something was sent",
    ),
    pytest.param(
        r"If it says \"state is stored\", say the store found nothing new to send",
        id="nothing new",
    ),
    pytest.param(
        r"If the command exits 1, say it also reported a problem", id="sent, with a problem",
    ),
    pytest.param(
        r"For outcome 1, add that this doesn't show a complete backup", id="which outcome gets the limit",
    ),
    pytest.param(
        r"never sends wfctl's private folder, which holds review reports and held security "
        r"findings", id="the private folder",
    ),
    pytest.param(
        r"leaves out files Git ignores and files in a folder that's its own Git repository, and "
        r"it prints nothing about either one", id="ignored files and a repository inside",
    ),
    pytest.param(
        r"names no remote branch\. [^#]*claim nothing about a backup or a remote",
        id="no claim without a remote branch",
    ),
    pytest.param(
        r"starts with anything else, including output you don't recognize\. The state isn't "
        r"backed up, even when the command exits 0", id="exit 0 is not enough",
    ),
    pytest.param(
        r"If the output says there was nothing to store or nothing was committed, say nothing "
        r"was stored", id="nothing was stored",
    ),
    pytest.param(
        r"Whichever it is, tell the user what every later line means",
        id="explain every later line",
    ),
])
def test_the_text_reports_only_what_the_store_shows(rule: str) -> None:
    """C3. Three outcomes exit 0 with nothing on a remote, and one `✓` line names
    no remote, so the agent can go by neither alone. Each pattern includes when its
    rule applies, since a pattern with only the words to say still passed after a
    fix made the condition unclear."""
    assert re.search(rule, _prose(_COMMAND.read_text()))


@pytest.mark.parametrize("key", ["allowed-tools", "disable-model-invocation"])
def test_the_command_leaves_out_a_key_that_would_change_who_decides(key: str) -> None:
    """C4. `allowed-tools` would approve the push for the user, and
    `disable-model-invocation` would stop a request made in plain words."""
    assert key not in _arch._frontmatter(_COMMAND.read_text())


def test_the_description_is_the_only_key() -> None:
    """C4. Any other key is a setting nobody decided on, and hosts don't agree
    on what an unknown one does."""
    assert set(_arch._frontmatter(_COMMAND.read_text())) == {"description"}


@pytest.mark.parametrize("rule", [
    pytest.param(r"Use only when the user asks", id="only on request"),
    pytest.param(rf"{_NEVER} start it on your own", id="never on its own"),
])
def test_the_description_limits_the_command_to_a_request(rule: str) -> None:
    """C4. An agent reads only the description when it decides whether to start
    a command, so a limit in the body comes too late."""
    assert re.search(rule, _arch._frontmatter(_COMMAND.read_text())["description"])


@pytest.mark.parametrize("name", ["wfctl report-block", "speckit-orchestrate"])
def test_the_text_names_no_pipeline_command(name: str) -> None:
    """C5. `store-specs` uses both, so a copy of its text would bring them along.
    Here a block would hold a pipeline step that has nothing to do with the state."""
    assert name not in _COMMAND.read_text()


@pytest.mark.parametrize("rule", [
    pytest.param(r"every worktree on this machine", id="covers every worktree"),
    pytest.param(
        r"If `WFCTL_STATE_DIR` is set, or this branch's state dir is its own repository, it "
        r"covers only that folder", id="covers one folder",
    ),
    pytest.param(
        r"If you don't know whether either one applies, say it can push every worktree's state",
        id="the most it can push when unsure",
    ),
    pytest.param(
        r"asked for a backup and set no limit on it\. Tell them what the store covers, then run "
        r"it without waiting for a reply", id="goes ahead for a general request",
    ),
])
def test_the_coverage_comes_before_the_store(rule: str) -> None:
    """C11. The push can't be taken back, so the user hears what it covers before
    it runs. A general request already approves all of it, so the agent doesn't
    wait for an answer."""
    assert re.search(rule, _before_the_store())


@pytest.mark.parametrize("rule", [
    pytest.param(
        rf"only one worktree's state[^.]*\. {_NEVER} run the store yet", id="no store yet",
    ),
    pytest.param(r"it can push more than they asked for", id="why it waits"),
    pytest.param(r"ask whether to store all of it, and stop", id="ask and stop"),
    pytest.param(r"Run the store only after the user says yes", id="only after a yes"),
    pytest.param(r"wfctl's auto-approve isn't that yes", id="auto-approve is no answer"),
    pytest.param(
        rf"{_NEVER} suggest another way to push only that part, such as setting "
        r"`WFCTL_STATE_DIR` to that worktree's folder", id="no way around it",
    ),
])
def test_a_request_for_one_worktree_waits_for_a_yes(rule: str) -> None:
    """C11. The store can't pick out one worktree, so running it pushes state the
    user left out of the request. Explaining that first isn't their approval."""
    before = _before_the_store()
    assert re.search(rule, before[before.index("only one worktree's state"):])


def test_the_command_passes_on_what_the_user_typed() -> None:
    """C11. Without the block, a host drops the words after `/store-state`, and
    the agent never learns the user wanted only one worktree's state."""
    assert "```text\n$ARGUMENTS\n```" in _COMMAND.read_text()


# The outcomes that leave the state on a remote, each with an upstream to name.
_ON_A_REMOTE = {"stored", "pushed", "up_to_date"}


def _result(outcome: _state_store.Outcome, upstream: str | None) -> StateStoreResult:
    return StateStoreResult(
        outcome, path="/s", top="/s", files=1, pushed=1, sha="a1b2c3d",
        upstream=upstream, file="f.md", reason="nope",
    )


@pytest.mark.parametrize("upstream", ["origin/main", None])
@pytest.mark.parametrize("outcome", get_args(_state_store.Outcome))
def test_a_check_mark_and_a_remote_branch_mean_the_state_is_on_a_remote(
    outcome: _state_store.Outcome, upstream: str | None,
) -> None:
    """C21. The text and `report_line` have to agree, and nothing else compares
    them. A new outcome that prints both without reaching a remote fails here."""
    line = report_line(_result(outcome, upstream))[0]
    reads_as_sent = line.startswith("✓") and "origin/main" in line
    assert reads_as_sent == (outcome in _ON_A_REMOTE and upstream is not None)


@pytest.mark.parametrize("outcome", sorted(_ON_A_REMOTE))
def test_the_line_tells_a_store_that_sent_something_from_one_that_didnt(outcome: _state_store.Outcome) -> None:
    """C21. The text tells the two apart by words in the line, so the words it
    names have to be the ones wfctl prints. A user who hears that something was
    sent when nothing was thinks a change they expected to store is there."""
    line = report_line(_result(outcome, "origin/main"))[0]
    new = "committed" in line or "pushed" in line
    assert new == (outcome != "up_to_date")
    assert ("state is stored" in line) == (outcome == "up_to_date")


def test_a_check_mark_alone_names_no_remote() -> None:
    """C21. This is the line that makes the remote branch part of the rule. If
    it stops printing `✓`, the rule in the text can be simpler."""
    line = report_line(_result("up_to_date", None))[0]
    assert line.startswith("✓")
    assert "origin/" not in line


# --- a store that leaves something on the machine ------------------------------------


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    return make_env(tmp_path, monkeypatch)


def _reports_with_sync_on(env: Env) -> None:
    env.sync()
    env.review()


def _a_file_that_could_be_a_report(env: Env) -> None:
    env.write(f"{PROJECT}/{BRANCH}/reviews/r1.md")


def _an_edit_from_an_interrupted_store(env: Env) -> None:
    env.committed(OLD)
    env.push()
    env.write(OLD, "my edit\n")
    with env.elsewhere() as other:
        (other / "notes.md").write_text("theirs\n")
    env.handoff()
    env.killed_store('*" rebase "*')
    env.write(OLD, "a newer edit\n")


def _old_reports_line() -> str:
    """The words the text gives for the one later line about files that can be on
    the remote already."""
    found = re.search(r'Review reports "([^"]+)" are the opposite case', _prose(_COMMAND.read_text()))
    assert found, "the text doesn't name the line about old reports"
    return found[1]


@pytest.mark.usefixtures("ask_rules_installed")
@pytest.mark.parametrize("left", [
    _reports_with_sync_on, _a_file_that_could_be_a_report, _an_edit_from_an_interrupted_store,
])
def test_a_store_that_left_something_prints_a_line_to_explain(
    env: Env, left: Callable[[Env], None],
) -> None:
    """C21. The first line says the remote has everything, and the file that
    stayed can be the only copy. The last case also prints the line about old
    reports, which doesn't count, since those can be on the remote already."""
    left(env)
    env.handoff()

    stored = env.store()

    assert stored.lines[0].startswith("✓") and "origin/main" in stored.lines[0], stored.text
    assert [x for x in stored.lines[1:] if _old_reports_line() not in x], stored.text


@pytest.mark.usefixtures("ask_rules_installed")
@pytest.mark.parametrize("waiting", [True, False])
def test_the_line_about_old_reports_can_mean_the_remote_has_them(env: Env, waiting: bool) -> None:
    """C21. Every other later line about a file means it stayed on this machine.
    This one doesn't, so the text has to tell the two apart, or the agent says a
    pushed report is the only copy."""
    env.committed(OLD)
    env.push()
    if waiting:
        env.handoff()

    stored = env.store()

    assert stored.lines[0].startswith("✓") and "origin/main" in stored.lines[0], stored.text
    [old] = stored.lines[1:]
    assert stored.code == 0 and _old_reports_line() in old, stored.text
    assert git(env.state, "status", "--short") == ""
    assert git(env.state, "rev-list", "--count", "origin/main..main") == "0"


def test_the_text_knows_the_name_of_a_remote_wfctl_wont_print(env: Env) -> None:
    """C21. wfctl prints "the upstream branch" when the remote's name could be
    an address. An agent looking only for a name like `origin/main` would then
    say nothing about a backup that did happen."""
    git(env.state, "config", "remote.user@host.url", str(env.remote))
    git(env.state, "config", "remote.user@host.fetch", "+refs/heads/*:refs/remotes/user@host/*")
    git(env.state, "config", "branch.main.remote", "user@host")
    env.handoff()

    stored = env.store()

    assert "the upstream branch" in stored.lines[0], stored.text
    assert '"the upstream branch"' in _prose(_COMMAND.read_text())


@pytest.mark.usefixtures("ask_rules_installed")
@pytest.mark.parametrize(("left", "code"), [
    (_reports_with_sync_on, 1), (_a_file_that_could_be_a_report, 0),
])
def test_something_can_stay_when_the_store_names_no_remote(
    env: Env, left: Callable[[Env], None], code: int,
) -> None:
    """C21. This output names no remote, so the agent claims no push. What stayed
    still has to be explained, which is why that rule comes after the list and
    covers every outcome."""
    left(env)
    env.store()  # so nothing is waiting once the branch has no upstream
    git(env.state, "branch", "--unset-upstream")

    stored = env.store()

    assert stored.lines[0] == "✓ state is stored; nothing is waiting to be pushed", stored.text
    assert stored.code == code, stored.text
    assert any("stayed on this machine" in line for line in stored.lines[1:]), stored.text
    text = _prose(_COMMAND.read_text())
    assert "Whichever it is, tell the user what every later line means" in text[text.index(" 3. "):]


@pytest.mark.usefixtures("ask_rules_installed")
def test_the_store_keeps_the_private_folder_without_saying_so_by_default(env: Env) -> None:
    """C21. The agent can't learn this from the output, so the text has to have it
    say what the store never sends. It names the folder, so a new kind of file
    kept there needs no new rule."""
    report = env.review() / "s1.md"
    saved = CliRunner().invoke(app, ["review", "hold", "--title", "A leak"], input="details\n")
    assert saved.exit_code == 0, saved.output
    held = Path(saved.output.strip().split(": ", 1)[1])
    handoff = env.handoff()

    stored = env.store()

    assert stored.code == 0 and len(stored.lines) == 1, stored.text
    there = files_at(env.remote)
    assert handoff in there
    for kept in (report, held):
        assert kept.is_relative_to(private_root()) and kept.is_file()
        assert kept.relative_to(private_root()).as_posix() not in there


ONLY_COPY = "only-copy.md"


def _own_repository(env: Env, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    init_git(folder)
    (folder / "README.md").write_text("handoffs\n")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "init")


def _in_a_repository_inside(env: Env) -> None:
    other = env.branch_state.parent / "638-y"
    _own_repository(env, other)
    (other / ONLY_COPY).write_text("x\n")
    git(other, "add", "-A")
    git(other, "commit", "-q", "-m", "handoff")


def _ignored_by_git(env: Env) -> None:
    env.write(".gitignore", f"{ONLY_COPY}\n")
    env.write(f"{PROJECT}/{BRANCH}/{ONLY_COPY}")


def _in_another_worktree(env: Env) -> None:
    _own_repository(env, env.branch_state)
    git(env.branch_state, "remote", "add", "origin", str(env.bare("one-branch.git")))
    git(env.branch_state, "push", "-q", "-u", "origin", "main")
    env.write(f"{PROJECT}/638-y/{ONLY_COPY}")


@pytest.mark.usefixtures("ask_rules_installed")
@pytest.mark.parametrize("left", [_in_a_repository_inside, _ignored_by_git, _in_another_worktree])
def test_the_store_can_leave_a_file_out_and_print_nothing_about_it(
    env: Env, left: Callable[[Env], None],
) -> None:
    """C21. This is why the text never calls the state backed up. Each store
    prints its ordinary `✓` line, and a file in the state dir is on no remote.
    #1288 and its follow-up have the store say so. Once it does, this fails, and
    the text can go by the output instead."""
    left(env)
    env.handoff()

    stored, again = env.store(), env.store()

    for said in (stored, again):
        assert said.code == 0 and len(said.lines) == 1, said.text
        assert said.lines[0].startswith("✓") and "origin/main" in said.lines[0], said.text
    assert "committed" in stored.lines[0] and "has everything" in again.lines[0]
    assert list(env.state.rglob(ONLY_COPY))
    for remote in (env.remote, env.tmp / "one-branch.git"):
        if remote.is_dir():
            assert not [x for x in files_at(remote) if x.endswith(ONLY_COPY)]
