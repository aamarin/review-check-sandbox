"""Where wfctl keeps review reports, and when it refuses to (#1175).

A report in the state repository is pushed by the next store, or by the user's
own sync script, so wfctl refuses to write one anywhere a repository would pick
it up. The agent never chooses the folder.
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from tests.conftest import folders_of
from tests.test_review import SECURITY, commit, report, review_repo
from wfctl import _review
from wfctl.cli import app
from wfctl.core import (
    PrivateFolderRefused, open_private_folder, private_dir, private_root, resolve_agent_dir,
    resolve_round_dir,
)

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

COMMANDS = ("start", "relay", "findings", "hold")


def git(folder: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@t", *args],
        cwd=folder, check=True, capture_output=True, text=True,
    ).stdout


def init(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    git(folder, "init", "-q")
    return folder


def tree(*folders: Path) -> set[str]:
    """Every path below `folders`, outside Git's own folders."""
    return {
        str(p) for folder in folders if folder.exists()
        for p in folder.rglob("*") if ".git" not in p.relative_to(folder).parts
    }


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder above `XDG_STATE_HOME`, as `$HOME` is."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "xdg"))
    return home


# --- the writer function --------------------------------------------------------


def test_the_folder_is_the_users_alone_and_a_repository_above_sees_nothing(
    home: Path, tmp_path: Path,
) -> None:
    """Many people keep `$HOME` in a repository, and `git add -A` there would
    commit every report (C3)."""
    init(home)
    folder = private_root() / "work" / "637-x" / "reviews"

    open_private_folder(folder, tmp_path / "state", timeout=10)
    (folder / "s1.md").write_text("finding\n")

    assert mode(private_root()) == 0o700
    assert mode(folder) == 0o700
    assert git(home, "status", "--porcelain", "--untracked-files=all") == ""


def test_a_root_someone_opened_up_is_closed_again(home: Path, tmp_path: Path) -> None:
    """A folder restored from a backup or made by hand has the umask's mode."""
    private_root().mkdir(parents=True)
    private_root().chmod(0o755)

    open_private_folder(private_root() / "work", tmp_path / "state", timeout=10)

    assert mode(private_root()) == 0o700


def tracking(home: Path, folder: Path) -> None:
    """Make `home` a repository that tracks a report in `folder`."""
    open_private_folder(folder, home.parent / "state", timeout=10)
    (folder / "s1.md").write_text("finding\n")
    init(home)
    git(home, "add", "-f", str(folder / "s1.md"))


@pytest.mark.parametrize("inherited", ["clean", "index", "dir and work tree"])
def test_a_folder_a_repository_tracks_is_refused_whatever_git_inherits(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, inherited: str,
) -> None:
    """Git ignores no file it already tracks, so the next `git add -u` commits
    the new version. A hook exports `GIT_INDEX_FILE` and `GIT_DIR`, and with
    either one pointing elsewhere the check asked another repository and passed
    (#1121, git 2.43.0)."""
    folder = private_root() / "work" / "637-x"
    tracking(home, folder)
    other = init(tmp_path / "other")
    (other / "a").write_text("a\n")
    git(other, "add", "a")
    if inherited == "index":
        monkeypatch.setenv("GIT_INDEX_FILE", str(other / ".git" / "index"))
    elif inherited == "dir and work tree":
        monkeypatch.setenv("GIT_DIR", str(other / ".git"))
        monkeypatch.setenv("GIT_WORK_TREE", str(home))

    # The reason too, since a check that git rejects outright also refuses.
    with pytest.raises(PrivateFolderRefused, match="doesn't ignore it") as refused:
        open_private_folder(folder, tmp_path / "state", timeout=10)
    assert refused.value.code == "not-ignored"


def test_a_check_that_runs_out_of_time_is_a_refusal(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Git can hang on a network mount. Writing the report anyway would skip
    the check on the one machine where it can't be answered."""
    init(home)
    slow = tmp_path / "bin" / "git"
    slow.parent.mkdir()
    slow.write_text("#!/bin/sh\nexec sleep 30\n")
    slow.chmod(0o755)
    monkeypatch.setenv("PATH", f"{slow.parent}{os.pathsep}{os.environ['PATH']}")
    folder = private_root() / "work"

    with pytest.raises(PrivateFolderRefused, match="didn't answer within 0.2s") as refused:
        open_private_folder(folder, tmp_path / "state", timeout=0.2)
    assert refused.value.code == "timed-out"

    assert not folder.exists()


def test_a_refusal_names_its_reason_with_a_fixed_code(home: Path, tmp_path: Path) -> None:
    """#1121 saves the reason, and the message can be reworded. A repository git
    can't read isn't one that answered "not ignored"."""
    with pytest.raises(PrivateFolderRefused) as refused:
        open_private_folder(private_root() / "work", private_root(), timeout=10)
    assert refused.value.code == "inside-state-repo"

    (home / ".git").mkdir()
    with pytest.raises(PrivateFolderRefused) as refused:
        open_private_folder(private_root() / "work", tmp_path / "state", timeout=10)
    assert refused.value.code == "git-failed"


# --- the commands ----------------------------------------------------------------


@pytest.fixture
def repo(tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = review_repo(tmp_path, monkeypatch)
    # `review_repo` sets its own, with no folder above it to make a repository of.
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "xdg"))
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.chdir(repo)
    commit(repo, "a")
    return repo


def branch_folder(repo: Path) -> Path:
    return private_dir(repo, git(repo, "branch", "--show-current").strip())


def recorded(repo: Path, state: Path, *, complete: bool) -> None:
    """Security run 001, with its record and any reports in the state dir, where
    a run from before #1175 keeps both."""
    # Its private folder is under another state home, so the run can be made
    # before the test's own root exists, or where that root would be refused.
    with pytest.MonkeyPatch.context() as patched:
        patched.setenv("XDG_STATE_HOME", str(repo.parent / "earlier"))
        folders = folders_of(state)
        started = _review.start(repo, folders, SECURITY, cap=9)
        assert started.run is not None
        if complete:
            for rid in started.expected:
                (folders.run_dir("security", started.run.number) / f"{rid}.md").write_text(report(started.head))
            assert _review.check(folders, "security").complete


def command(name: str, repo: Path, tmp_path: Path) -> Callable[[], Result]:
    """Prepare what `name` reads, and return a call that runs it."""
    state = resolve_agent_dir(repo, git(repo, "branch", "--show-current").strip())
    source = tmp_path / "source"
    if name == "start":
        recorded(repo, state, complete=True)
        # The CLI makes this folder for the issue's round count before it starts
        # a run, so a branch with an earlier run already has it.
        resolve_round_dir(repo, git(repo, "branch", "--show-current").strip())
        commit(repo, "b")
        args = ["review", "start", "security"]
    elif name == "relay":
        recorded(repo, state, complete=False)
        source.write_text(report(git(repo, "rev-parse", "HEAD").strip()))
        args = ["relay", "s1", "--reason", "blocked", "--from", str(source)]
    elif name == "hold":
        return lambda: CliRunner().invoke(
            app, ["review", "hold", "--title", "A token is logged"], input="details\n",
        )
    else:
        recorded(repo, state, complete=True)
        source.write_text(json.dumps([]))
        args = ["review", "findings", "security", "--file", str(source)]
    return lambda: CliRunner().invoke(app, args)


def written_to(name: str, repo: Path) -> Path:
    """The folder `name` writes its file in."""
    if name == "hold":
        return branch_folder(repo) / "held-findings"
    return branch_folder(repo) / "reviews" / "security" / "runs" / ("002" if name == "start" else "001")


def assert_refused(call: Callable[[], Result], *watched: Path) -> None:
    before = tree(*watched)
    result = call()
    assert result.exit_code == 1, result.output
    assert result.output.startswith("✗ the private folder for review reports is in"), result.output
    assert tree(*watched) == before


@pytest.mark.parametrize("name", COMMANDS)
@pytest.mark.parametrize("how", ["pinned", "link"])
def test_a_private_folder_inside_the_state_repository_is_refused(
    name: str, how: str, repo: Path, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The state repository is what the store pushes, so a report written there
    would leave the machine whatever the setting says (C4)."""
    if how == "pinned":
        state = init(home / "xdg")
    else:
        state = init(tmp_path / "state")
        (home / "xdg").mkdir()
        (state / "elsewhere").mkdir()
        private_root().symlink_to(state / "elsewhere")
    monkeypatch.setenv("WFCTL_STATE_DIR", str(state))

    assert_refused(command(name, repo, tmp_path), state, home)


@pytest.mark.parametrize("name", COMMANDS)
@pytest.mark.parametrize("setup", ["state below", "link below", "root is a link"])
def test_the_exact_folder_is_checked_and_not_only_the_branchs(
    name: str, setup: str, repo: Path, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A state repository or a link below the branch's folder passed a check of
    the branch's folder alone, and the report was written into it (C70)."""
    branch = branch_folder(repo)
    top = "held-findings" if name == "hold" else "reviews"
    if setup == "state below":
        state = init(branch / top)
    else:
        state = init(tmp_path / "state")
        (state / "elsewhere").mkdir()
        link = branch / top if setup == "link below" else private_root()
        link.parent.mkdir(parents=True)
        link.symlink_to(state / "elsewhere")
    monkeypatch.setenv("WFCTL_STATE_DIR", str(state))

    assert_refused(command(name, repo, tmp_path), state)


@pytest.mark.parametrize("name", COMMANDS)
@pytest.mark.parametrize("level", ["project", "branch", "top", "exact"])
def test_a_link_out_of_the_private_folder_is_refused(
    name: str, level: str, repo: Path, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the private folder itself is closed to other users, so a report
    written through a link to an open folder could be read by anyone on the
    machine (C108)."""
    monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "state"))
    call = command(name, repo, tmp_path)
    branch = branch_folder(repo)
    top = branch / ("held-findings" if name == "hold" else "reviews")
    # `start` checks the folder above the new run's, which doesn't exist yet.
    exact = written_to(name, repo).parent if name == "start" else written_to(name, repo)
    link = {"project": branch.parent, "branch": branch, "top": top, "exact": exact}[level]
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o755)
    link.parent.mkdir(parents=True)
    link.symlink_to(shared)

    result = call()

    assert result.exit_code == 1, result.output
    assert result.output.startswith("✗ a link takes the private folder for review reports "), (
        result.output)
    assert tree(shared) == set()


def test_a_link_that_stays_in_the_private_folder_is_used(home: Path, tmp_path: Path) -> None:
    """The control for C108: the folder it leads to is closed off too."""
    open_private_folder(private_root() / "work" / "637-x", tmp_path / "state", timeout=10)
    (private_root() / "old-name").symlink_to(private_root() / "work")

    open_private_folder(private_root() / "old-name" / "638-y", tmp_path / "state", timeout=10)

    assert (private_root() / "work" / "638-y").is_dir()


def test_the_private_folder_can_be_a_link_and_is_closed_to_others(
    home: Path, tmp_path: Path,
) -> None:
    """A user can keep the whole folder on another disk. wfctl closes the folder
    it leads to, whatever mode it had (C108)."""
    disk = tmp_path / "disk"
    disk.mkdir()
    disk.chmod(0o755)
    private_root().parent.mkdir(parents=True)
    private_root().symlink_to(disk)

    open_private_folder(private_root() / "work" / "637-x", tmp_path / "state", timeout=10)

    assert (disk / "work" / "637-x").is_dir()
    assert mode(disk) == 0o700


@pytest.mark.parametrize("name", COMMANDS)
def test_a_gitignore_the_user_wrote_isnt_overwritten(
    name: str, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A user can move the private folder to one they already use, and wfctl
    replaced the `.gitignore` there with its own (C110)."""
    monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "state"))
    call = command(name, repo, tmp_path)
    disk = tmp_path / "disk"
    disk.mkdir()
    disk.chmod(0o755)
    (disk / ".gitignore").write_text("*.log\n")
    private_root().parent.mkdir(parents=True, exist_ok=True)
    private_root().symlink_to(disk)

    result = call()

    assert (disk / ".gitignore").read_text() == "*.log\n"
    assert result.exit_code == 1, result.output
    assert "has a .gitignore wfctl didn't write" in result.output.replace("\n", " ")
    assert tree(disk) == {str(disk / ".gitignore")} and mode(disk) == 0o755


@pytest.mark.parametrize("before", ["", "*\n"])
def test_an_empty_gitignore_or_wfctls_own_is_used(
    before: str, home: Path, tmp_path: Path,
) -> None:
    """The control for C110. An interrupted write leaves an empty file."""
    private_root().mkdir(parents=True)
    (private_root() / ".gitignore").write_text(before)

    open_private_folder(private_root() / "work", tmp_path / "state", timeout=10)

    assert (private_root() / ".gitignore").read_text() == "*\n"


@pytest.mark.parametrize("name", COMMANDS)
@pytest.mark.parametrize("setup", ["project is a repository", "file is tracked", "repository is broken"])
def test_a_repository_that_wouldnt_ignore_the_report_is_refused(
    name: str, setup: str, repo: Path, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`.gitignore` in the private folder doesn't reach a repository below it or
    a file already tracked, and a repository git can't read answers nothing
    (C70)."""
    state = tmp_path / "state"
    monkeypatch.setenv("WFCTL_STATE_DIR", str(state))
    call = command(name, repo, tmp_path)
    private_root().mkdir(parents=True)
    (private_root() / ".gitignore").write_text("*\n")
    if setup == "project is a repository":
        init(branch_folder(repo).parent)
    else:
        init(home)
        folder = written_to(name, repo)
        folder.mkdir(parents=True)
        # The name a held finding gets, which is random otherwise.
        monkeypatch.setattr("secrets.token_hex", lambda _n: "3fa9c2")
        tracked = folder / ("001-3fa9c2.md" if name == "hold" else "s1.md")
        tracked.write_text("an earlier report\n")
        git(home, "add", "-f", str(tracked))
        tracked.unlink()
        if setup == "repository is broken":
            (home / ".git" / "HEAD").write_text("not a ref\n")

    assert_refused(call, home)


@pytest.mark.parametrize("name", COMMANDS)
@pytest.mark.parametrize("above", [True, False])
def test_the_report_is_written_where_nothing_would_commit_it(
    name: str, above: bool, repo: Path, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The controls for every refusal above: `$HOME` in a repository with no
    private folder yet, and no repository at all (C70)."""
    if above:
        init(home)
    monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "state"))

    result = command(name, repo, tmp_path)()

    assert result.exit_code == 0, result.output
    assert written_to(name, repo).is_dir()
    if above:
        assert git(home, "status", "--porcelain", "--untracked-files=all") == ""


@pytest.mark.parametrize("name", COMMANDS)
def test_a_checkout_that_cant_be_recorded_doesnt_stop_the_write(
    name: str, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only sync reads the ID, and the store keeps reports from a folder that
    names no checkout. A read-only `.git` stopped a review and lost a held
    finding."""
    monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "state"))
    call = command(name, repo, tmp_path)
    (repo / ".git" / "wfctl-checkout-id").unlink(missing_ok=True)
    (repo / ".git").chmod(0o555)
    try:
        result = call()
    finally:
        (repo / ".git").chmod(0o755)

    assert result.exit_code == 0, (result.output, result.exception)
    assert written_to(name, repo).is_dir()


@pytest.mark.parametrize("name", COMMANDS)
def test_a_private_folder_that_cant_be_written_is_a_printed_line(
    name: str, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`relay` is what a reviewer that couldn't write falls back on, so its own
    failure has to be readable."""
    monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "state"))
    call = command(name, repo, tmp_path)
    project = branch_folder(repo).parent
    project.mkdir(parents=True)
    project.chmod(0o500)
    try:
        result = call()
    finally:
        project.chmod(0o700)

    assert result.exit_code == 1
    assert result.output.startswith("✗ ") and "Permission denied" in result.output, result.exception
