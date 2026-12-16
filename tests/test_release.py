"""When review reports may leave the machine (#1175).

The trunk has to allow it, the state repository has to push to one address, and
GitHub has to say that address is private. Any other answer keeps the reports
where they are, and the rest of the state still syncs.
"""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from tests.state_repo import BRANCH, PRIVATE, PUBLIC, Env, files_at, make_env, run, sent
from tests.test_review import git
from wfctl._spec_store import NETWORK_TIMEOUT
from wfctl.session import StateStoreResult, Visibility, report_line
from wfctl.session._release import github_visibility

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

STAYED = "⚠ review reports stayed on this machine: "


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    """Sync is on, and there's a report to send."""
    env = make_env(tmp_path, monkeypatch)
    env.sync()
    env.review()
    return env


# --- the store -----------------------------------------------------------------------


@pytest.mark.parametrize("why", [
    "the repository is public", "the repository is internal", "gh timed out after 60s",
    "gh isn't installed",
])
def test_an_address_github_doesnt_confirm_gets_the_rest(env: Env, why: str) -> None:
    """The user asked for sync and didn't get it, so it exits 1 and says why
    (C11)."""
    handoff = env.handoff()

    stored = env.store(Visibility(False, why))

    assert stored.code == 1
    assert handoff in files_at(env.remote) and not sent() & files_at(env.remote)
    assert any(
        line.startswith(STAYED + "GitHub didn't confirm that ") and why in line
        for line in stored.lines
    ), stored.text


def test_with_no_upstream_the_reports_stay(env: Env) -> None:
    """There's no address to ask about (C38)."""
    git(env.state, "branch", "--unset-upstream")
    env.handoff()

    stored = env.store(PRIVATE)

    assert stored.code == 1
    assert STAYED + "the state dir's branch has no upstream" in stored.lines
    assert env.asked == []
    assert not [f for f in git(env.state, "ls-files").splitlines() if f in sent()]


@pytest.mark.parametrize("private", ["fetch", "push"])
def test_github_is_asked_about_the_address_git_pushes_to(env: Env, private: str) -> None:
    """A remote can fetch from a private repository and push to a public one
    (C64)."""
    push = env.bare("push.git")
    git(env.state, "config", "remote.origin.pushurl", str(push))
    private_address = str(env.remote if private == "fetch" else push)
    handoff = env.handoff()

    stored = env.store(lambda address: PRIVATE if address == private_address else PUBLIC)

    assert set(env.asked) == {str(push)}
    assert handoff in files_at(push)
    if private == "push":
        assert stored.code == 0, stored.text
        assert sent() <= files_at(push)
    else:
        assert stored.code == 1 and STAYED in stored.text
        assert not sent() & files_at(push)


def test_a_removal_goes_ahead_when_the_reports_stay(env: Env) -> None:
    """The user is deleting the worktree, and the reports are safe in the
    private folder (C19)."""
    git(env.repo, "push", "-q", "origin", BRANCH)
    removed = run("hook", "worktree-remove", str(env.repo), BRANCH)

    assert removed.exit_code == 0, removed.output
    assert STAYED in removed.output
    assert not sent() & files_at(env.remote)


# --- no credential in a line ------------------------------------------------------------


@pytest.mark.parametrize("address", [
    "https://someone:hunter2@example.com/o/r.git",
    "https://hunter2@example.com/o/r.git",
    "ssh://hunter2@example.com/o/r.git",
    "hunter2@example.com:o/r.git",
    "https://someone:it's-hunter2@example.com/o/r.git",
    "https://someone:'hunter2'@example.com/o/r.git",
    'https://someone:a"hunter2@example.com/o/r.git',
])
def test_every_address_form_is_printed_without_its_user(address: str) -> None:
    """An address can carry a token in either place (C20)."""
    result = StateStoreResult("reports_held", address=address, reason=f"can't read '{address}'")

    text = "\n".join(report_line(result))

    assert "hunter2" not in text and "someone" not in text
    assert "example.com" in text


@pytest.mark.real_remote
def test_the_command_prints_no_credential_when_github_cant_confirm(env: Env) -> None:
    """The whole command with the real lookup. The address refuses connections
    on this machine, so nothing leaves it (C20)."""
    git(env.state, "config", "remote.origin.pushurl",
        "https://someone:hunter2@127.0.0.1:1/o/r.git")
    env.handoff()

    stored = run("store", "state")

    assert stored.exit_code == 1
    assert STAYED + "GitHub didn't confirm that " in stored.output
    assert "hunter2" not in stored.output and "someone" not in stored.output
    assert not env.asked_github


# --- the real lookup, with a fake gh -------------------------------------------------------


@pytest.fixture
def gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fake `gh` that says private and records how it was called."""
    folder = tmp_path / "fake"
    folder.mkdir()
    says(folder / "gh", "echo private")
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    return folder / "gh"


def says(gh: Path, body: str) -> None:
    gh.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{gh.parent}/args"\n{body}\n')
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)


@pytest.mark.parametrize("address", [
    "https://github.com/o/r", "https://github.com/o/r.git", "https://user:token@github.com/o/r.git",
    "https://GitHub.com/o/r/", "git@github.com:o/r.git", "ssh://git@github.com/o/r",
])
def test_a_private_github_repository_is_confirmed(gh: Path, address: str) -> None:
    """Every form git accepts for one repository (C12)."""
    assert github_visibility(address) == Visibility(True)
    args = (gh.parent / "args").read_text().splitlines()
    assert "repos/o/r" in args
    assert args[args.index("--hostname") + 1] == "github.com"
    assert "token" not in " ".join(args)


@pytest.mark.parametrize("address", [
    "https://github.com/octocat_acme/state.git", "git@github.com:octocat_acme/state.git",
])
def test_an_enterprise_login_is_confirmed(gh: Path, address: str) -> None:
    """GitHub puts a `_` in the logins a company manages, and the store said
    their repositories weren't on github.com."""
    assert github_visibility(address) == Visibility(True)
    assert "repos/octocat_acme/state" in (gh.parent / "args").read_text().splitlines()


@pytest.mark.parametrize("address", [
    "https://gitlab.com/o/r.git", "git@github-work:o/r.git", "https://github.com.example.com/o/r",
    "https://example.com/github.com/o/r", "https://github.com@example.com/o/r",
    "https://github.com:8443/o/r", "http://github.com/o/r", "ssh://git@ssh.github.com:443/o/r",
    "https://github.com/o/r/extra", "https://github.com/o", "https://github.com/../user",
    "https://github.com/o/r?x=1", "/srv/github.com/o/r.git", "",
    # Git contacts the host before the `?` or `#`, not github.com.
    "https://example.com?@github.com/o/r", "https://example.com#@github.com/o/r",
    "https://user:token@example.com?@github.com/o/r", "https://example.com\\@github.com/o/r",
    # Another domain, whose dotless or dotted i Python matches to `i` when it ignores case.
    "https://g\N{LATIN SMALL LETTER DOTLESS I}thub.com/o/r",
    "git@g\N{LATIN SMALL LETTER DOTLESS I}thub.com:o/r.git",
    "https://G\N{LATIN CAPITAL LETTER I WITH DOT ABOVE}THUB.com/o/r",
])
def test_any_other_address_isnt_confirmed(gh: Path, address: str) -> None:
    """GitHub can only answer for its own repositories, and an SSH alias can lead
    anywhere (C12)."""
    answer = github_visibility(address)

    assert not answer.private and answer.reason
    assert not (gh.parent / "args").exists()


@pytest.mark.parametrize("body", [
    "echo public", "echo internal", ":", "echo PRIVATE", "printf 'private\\npublic\\n'",
    "echo private; exit 1", "echo 'HTTP 404: Not Found' >&2; exit 1",
])
def test_only_the_word_private_confirms_it(gh: Path, body: str) -> None:
    """A repository the user can't see answers 404, and that isn't a yes (C35)."""
    says(gh, body)

    answer = github_visibility("https://github.com/o/r")

    assert not answer.private and answer.reason


def test_no_answer_isnt_a_yes(gh: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither a missing `gh` nor one that times out confirms anything, and the
    call has the store's own time limit (C35)."""
    limits = []

    def slow(*args: object, **kwargs: object) -> None:
        limits.append(kwargs.get("timeout"))
        raise subprocess.TimeoutExpired("gh", NETWORK_TIMEOUT)

    with monkeypatch.context() as patched:
        patched.setattr(subprocess, "run", slow)
        answer = github_visibility("https://github.com/o/r")
    assert not answer.private and "timed out" in answer.reason
    assert limits == [NETWORK_TIMEOUT]

    monkeypatch.setenv("PATH", str(gh.parent / "empty"))
    answer = github_visibility("https://github.com/o/r")
    assert not answer.private and "gh" in answer.reason
