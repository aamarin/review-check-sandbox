"""Tests for the state store: `wfctl store state` and the code the removal hook runs.

Every test builds real repositories under `tmp_path`, a bare remote and one or
two clones of it, since what the store decides comes from what git reports.
The state dir is pinned with `WFCTL_STATE_DIR` unless the test is about how the
store finds it.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import types
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from tests.conftest import git_repo, init_git
from wfctl.cli import app
from wfctl.session import _state_store
from wfctl.session._state_store import StateStoreResult, report_line, store_state

runner = CliRunner()


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True,
    ).stdout


def _identity(path: Path) -> Path:
    for key, val in (("user.email", "test@test.com"), ("user.name", "Test")):
        _git(path, "config", key, val)
    return path


def _clone(remote: Path, path: Path) -> Path:
    subprocess.run(["git", "clone", str(remote), str(path)], check=True, capture_output=True)
    return _identity(path)


def _write(folder: Path, name: str, text: str = "x\n") -> None:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _short(repo: Path) -> str:
    return _git(repo, "rev-parse", "--short", "HEAD").strip()


def _status(repo: Path) -> tuple[str, str]:
    """`HEAD` and the porcelain status, which together say whether anything moved."""
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "-q", "--verify", "HEAD"],
        capture_output=True, text=True,
    ).stdout
    return head, _git(repo, "status", "--porcelain", "--untracked-files=all")


@pytest.fixture(autouse=True)
def _no_inherited_git_location(monkeypatch: pytest.MonkeyPatch) -> None:
    """A suite started from a git hook inherits `GIT_DIR`, and the `env`
    fixture's own git calls would then configure and commit in that
    repository. The store strips these variables, but the fixture doesn't.
    A test that sets one on purpose does so after this runs."""
    for name in (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE",
        "GIT_PREFIX",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> types.SimpleNamespace:
    """A bare remote on `main`, the state repository cloned from it, and a
    second machine's clone. The state dir is pinned to the state repository."""
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(remote)], check=True, capture_output=True)
    seed = init_git(tmp_path / "seed")
    _write(seed, ".gitattributes", "*.jsonl merge=union\n")
    _write(seed, "wfctl/40-x/session-summary.md", "summary\n")
    _write(seed, "wfctl/40-x/events.jsonl", '{"e": 0}\n')
    _git(seed, "add", "-A")
    _git(seed, "commit", "-m", "init")
    _git(seed, "remote", "add", "origin", str(remote))
    _git(seed, "push", "-u", "origin", "main")
    state = _clone(remote, tmp_path / "state")
    there = _clone(remote, tmp_path / "there")
    monkeypatch.setenv("WFCTL_STATE_DIR", str(state))
    monkeypatch.setenv("NO_COLOR", "1")
    return types.SimpleNamespace(remote=remote, state=state, there=there, tmp=tmp_path)


def _run(**kw: Any) -> StateStoreResult:
    return store_state(kw.get("repo_root"), kw.get("branch"))


def _lines(result: StateStoreResult) -> str:
    return "\n".join(report_line(result))


def _record(monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[str], dict[str, Any]]]:
    real = subprocess.run
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def record(args: list[str], *a: Any, **kw: Any) -> Any:
        if args[:1] == ["git"]:
            calls.append((list(args), kw))
        return real(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", record)
    return calls


def _verb(args: list[str]) -> str:
    """The git verb in `git -C <root> -c <key>=<value> <verb> …`, where both
    options are optional."""
    rest = args[3:] if len(args) > 3 and args[1] == "-C" else args[1:]
    while len(rest) > 2 and rest[0] == "-c":
        rest = rest[2:]
    return rest[0]


def _store_calls(calls: list[tuple[list[str], dict[str, Any]]]) -> list[tuple[list[str], dict[str, Any]]]:
    """The calls the state store makes, leaving out the `core.sshCommand` read
    in the spec store's `Git` constructor. That read reaches no remote and its
    output is never matched against git's text, so it needs neither the locale
    nor the timeout."""
    return [(a, kw) for a, kw in calls if _verb(a) != "config" or "core.sshCommand" not in a]


# The lines -------------------------------------------------------------------

_R = StateStoreResult


@pytest.mark.parametrize(("result", "expected", "code"), [
    (_R("not_repo", path="/s"),
     "ℹ state dir isn't a Git repository, so there's nothing to store\n  /s", 0),
    (_R("foreign_repo", path="/h/s", top="/h"),
     "⚠ state dir is inside /h, a repository wfctl doesn't own, so nothing was committed", 0),
    (_R("up_to_date", path="/s", upstream="origin/main"),
     "✓ state is stored; origin/main has everything", 0),
    (_R("up_to_date", path="/s"),
     "✓ state is stored; nothing is waiting to be pushed", 0),
    (_R("pushed", path="/s", pushed=2, sha="a1b2c3d", upstream="origin/main"),
     "✓ pushed 2 commits to origin/main (a1b2c3d)", 0),
    (_R("stored", path="/s", files=3, sha="a1b2c3d", upstream="origin/main"),
     "✓ committed 3 files in the state dir and pushed them to origin/main (a1b2c3d)", 0),
    (_R("stored", path="/s", files=1, sha="a1b2c3d", upstream="origin/main"),
     "✓ committed 1 file in the state dir and pushed it to origin/main (a1b2c3d)", 0),
    (_R("no_upstream", path="/s", files=3, sha="a1b2c3d"),
     "⚠ committed 3 files (a1b2c3d), but the state dir's branch has no upstream, "
     "so they aren't backed up", 0),
    (_R("no_upstream", path="/s", unpushed=2, sha="a1b2c3d"),
     "⚠ 2 unpushed commits (a1b2c3d), but the state dir's branch has no upstream, "
     "so they aren't backed up", 0),
    (_R("push_failed", path="/s", files=3, sha="a1b2c3d", reason="Could not resolve host"),
     "⚠ committed 3 files (a1b2c3d) but the push failed (Could not resolve host). "
     "They're still in the state dir", 1),
    (_R("conflict", path="/s", top="/s", files=3, sha="a1b2c3d", upstream="origin/main",
        file="pfms/42-x/session-summary.md"),
     "⚠ committed 3 files (a1b2c3d), but origin changed pfms/42-x/session-summary.md too. "
     "The rebase was undone and nothing was pushed", 1),
    (_R("conflict", path="/s", top="/s", files=3, sha="a1b2c3d", upstream="origin/main",
        file="f.md", abort_failed=True),
     "⚠ committed 3 files (a1b2c3d), but origin changed f.md too. "
     "Run git rebase --abort in /s and nothing was pushed", 1),
    (_R("rebase_stopped", path="/s", top="/s", unpushed=1, sha="a1b2c3d", reason="cannot rebase"),
     "⚠ 1 unpushed commit (a1b2c3d), but the rebase stopped (cannot rebase). "
     "It was undone and nothing was pushed", 1),
    (_R("unfinished", path="/s"),
     "⚠ the state dir has an unfinished rebase, merge, or conflict, so wfctl didn't touch it", 1),
    (_R("detached", path="/s"),
     "⚠ the state dir isn't on a branch, so wfctl didn't touch it", 1),
    (_R("busy", path="/s", lock_file="/s/.git/index.lock"),
     "⚠ another Git process is using the state dir, so nothing was stored. "
     "Run `wfctl store state` again in a moment\n"
     "  If no Git process is running, delete /s/.git/index.lock", 1),
    (_R("busy", path="/s", files=2, sha="a1b2c3d"),
     "⚠ committed 2 files (a1b2c3d), but another Git process is using the state dir, "
     "so nothing was pushed. Run `wfctl store state` again in a moment", 1),
    (_R("commit_failed", path="/s", reason="nope"),
     "⚠ couldn't commit in the state dir: nope", 1),
])
def test_every_outcome_has_its_line_and_exit_code(
    result: StateStoreResult, expected: str, code: int,
) -> None:
    """FR-004. The removal hook and `wfctl store state` print the same lines,
    so the wording lives in one function, and a person reading either one sees
    the same sentence for the same outcome."""
    assert _lines(result) == expected
    assert result.exit_code == code


# Finding the repository and owning it ----------------------------------------


@pytest.mark.parametrize("exists", [True, False])
def test_a_plain_folder_prints_the_not_a_repository_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exists: bool,
) -> None:
    """FR-004 and P10. Most users never make the state dir a repository, and
    a mistyped `WFCTL_STATE_DIR` must read the same way rather than crash."""
    folder = tmp_path / "plain"
    if exists:
        folder.mkdir()
    monkeypatch.setenv("WFCTL_STATE_DIR", str(folder))

    result = _run()

    assert result.outcome == "not_repo"
    assert result.exit_code == 0
    assert str(folder) in _lines(result)


def test_a_state_dir_inside_someone_elses_repository_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-002 and US3. A dotfiles repository at `$HOME` holding the state dir
    would otherwise get every file in it committed and pushed to a remote
    chosen for something else."""
    home = git_repo(tmp_path / "home")
    state = home / ".local" / "state" / "wfctl"
    _write(state, "wfctl/40-x/session-summary.md")
    monkeypatch.setenv("WFCTL_STATE_DIR", str(state))
    before = _status(home)

    result = _run()

    assert result.outcome == "foreign_repo"
    assert result.exit_code == 0
    assert f"inside {home}," in _lines(result)
    assert _status(home) == before


def test_an_empty_dot_git_folder_inside_an_outer_repository_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P3. A `.git` folder's presence isn't a repository: git skips an empty
    one and finds the outer repository, which wfctl doesn't own."""
    home = git_repo(tmp_path / "home")
    state = home / "state"
    (state / ".git").mkdir(parents=True)
    _write(state, "note.md")
    monkeypatch.setenv("WFCTL_STATE_DIR", str(state))
    before = _status(home)

    assert _run().outcome == "foreign_repo"
    assert _status(home) == before


def test_a_sibling_folder_starting_with_wfctl_is_refused() -> None:
    """P1. A prefix comparison would let `wfctl-old` through as `wfctl`."""
    assert not _state_store._allowed("/x/wfctl-old", ["/x/wfctl"])
    assert _state_store._allowed("/x/wfctl", ["/x/wfctl"])


def test_a_repository_rooted_at_the_state_dir_commits_even_through_a_symlink(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-002. The top folder is compared after resolving links, so a state
    dir reached through a symlink is still the state dir."""
    link = env.tmp / "link"
    link.symlink_to(env.state)
    monkeypatch.setenv("WFCTL_STATE_DIR", str(link))
    _write(env.state, "wfctl/40-x/verify.json")

    assert _run().outcome == "stored"


@pytest.mark.parametrize("xdg_set", [True, False])
def test_a_repository_rooted_at_xdg_wfctl_commits_with_xdg_set_and_unset(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch, xdg_set: bool,
) -> None:
    """FR-002 and P4. The store finds `$XDG_STATE_HOME/wfctl` the way
    `wfctl state-dir` does, including the `~/.local/state` default."""
    monkeypatch.delenv("WFCTL_STATE_DIR")
    if xdg_set:
        base = env.tmp / "xdg"
        monkeypatch.setenv("XDG_STATE_HOME", str(base))
    else:
        monkeypatch.delenv("XDG_STATE_HOME", raising=False)
        monkeypatch.setenv("HOME", str(env.tmp / "home"))
        base = env.tmp / "home" / ".local" / "state"
    base.mkdir(parents=True)
    env.state.rename(base / "wfctl")
    _write(base / "wfctl", "wfctl/40-x/verify.json")

    assert _run().outcome == "stored"


def test_a_pinned_state_dir_below_xdg_wfctl_is_refused(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-002 and P6. With `WFCTL_STATE_DIR` pinned, only that folder is
    wfctl's, so the store doesn't fall back to `$XDG_STATE_HOME/wfctl`."""
    base = env.tmp / "xdg"
    base.mkdir()
    env.state.rename(base / "wfctl")
    monkeypatch.setenv("XDG_STATE_HOME", str(base))
    monkeypatch.setenv("WFCTL_STATE_DIR", str(base / "wfctl" / "wfctl" / "40-x"))

    assert _run().outcome == "foreign_repo"


def test_a_repository_git_refuses_to_open_is_not_read_as_no_repository(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Research R3 step 1. Git's "dubious ownership" refusal is a repository
    git won't open, and reading it as none would print "nothing to store"
    on every removal while the state goes unbacked."""
    real = subprocess.run

    def refuse(args: list[str], *a: Any, **kw: Any) -> Any:
        if "--show-toplevel" in args:
            return subprocess.CompletedProcess(
                args, 128, "", f"fatal: detected dubious ownership in repository at '{env.state}'\n",
            )
        return real(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", refuse)
    result = _run()

    assert result.outcome == "commit_failed"
    assert "dubious ownership" in _lines(result)


# Committing and pushing -------------------------------------------------------


def test_an_inherited_git_dir_commits_to_the_state_repo_and_leaves_the_other_alone(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With `GIT_DIR` naming another repository and `GIT_WORK_TREE` unset,
    git reports the state dir as the top folder, so the ownership check
    passed and every later step ran in the other repository: `add -A` staged
    the state dir's files there, and the store committed and pushed to that
    repository's upstream. The two security reviewers on #982 each found it."""
    other = git_repo(env.tmp / "other")
    before = _status(other)
    _write(env.state, "wfctl/40-x/session-summary.md", "changed\n")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))

    result = _run()

    monkeypatch.delenv("GIT_DIR")
    assert result.outcome == "stored", _lines(result)
    assert _status(other) == before
    assert _git(env.remote, "rev-parse", "main").strip() == _git(env.state, "rev-parse", "HEAD").strip()


def test_no_git_call_carries_an_inherited_git_dir(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first fix stripped the variables from the store's runner, but the
    spec store's `Git` constructor still read `core.sshCommand` with `GIT_DIR`
    set, so the push used the other repository's ssh command. Two code
    reviewers on #982 found it. Every call is checked here, that read too.
    The run names a checkout so the commit message's branch read runs, since
    that read has its own environment and a run with no checkout skips it."""
    other = git_repo(env.tmp / "other")
    _write(env.state, "wfctl/40-x/session-summary.md", "changed\n")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    calls = _record(monkeypatch)

    _run(repo_root=other)

    assert any("core.sshCommand" in a for a, _ in calls)
    assert any(str(other) in a and "symbolic-ref" in a for a, _ in calls)
    for args, kw in calls:
        assert "env" in kw, args
        assert "GIT_DIR" not in kw["env"], args


def test_changed_files_in_two_folders_and_an_untracked_file_are_committed_and_pushed(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-003 and issue #982 Decision 1. The store commits the whole
    repository, as the user's sync script does, so both paths produce the
    same history."""
    project = git_repo(env.tmp / "project")
    _git(project, "checkout", "-q", "-b", "40-x")
    monkeypatch.setattr(_state_store.socket, "gethostname", lambda: "box")
    _write(env.state, "wfctl/40-x/session-summary.md", "changed\n")
    _write(env.state, "wfctl/41-y/session-summary.md", "new\n")
    _write(env.state, "wfctl/40-x/unsaved/notes.txt", "untracked\n")

    result = _run(repo_root=project, branch="40-x")

    sha = _short(env.state)
    assert result.outcome == "stored", _lines(result)
    assert _lines(result) == (
        f"✓ committed 3 files in the state dir and pushed them to origin/main ({sha})"
    )
    assert _git(env.remote, "log", "-1", "--format=%s", "main").strip() == "store state from box (40-x)"
    assert _git(env.remote, "rev-parse", "--short", "main").strip() == sha


def test_nothing_changed_prints_the_up_to_date_line(env: types.SimpleNamespace) -> None:
    """FR-004. Most removals come after a session's own sync, and one that
    committed again would add an empty commit to the history every time."""
    before = _git(env.remote, "rev-parse", "main")

    result = _run()

    assert _lines(result) == "✓ state is stored; origin/main has everything"
    assert _git(env.remote, "rev-parse", "main") == before


def test_nothing_unpushed_makes_no_network_call(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-006. An offline removal with nothing to send would otherwise warn
    about a failed fetch every time."""
    env.remote.rename(env.tmp / "gone.git")
    calls = _record(monkeypatch)

    result = _run()

    assert result.outcome == "up_to_date"
    assert result.exit_code == 0
    assert not [a for a, _ in calls if _verb(a) in ("fetch", "push")]


def test_an_earlier_unpushed_commit_is_pushed_and_says_so(env: types.SimpleNamespace) -> None:
    """FR-006 and issue #982 Decision 2. A commit an earlier failed push left
    behind is sent by the next run, and the line says something was pushed."""
    _write(env.state, "wfctl/40-x/verify.json")
    _git(env.state, "add", "-A")
    _git(env.state, "commit", "-m", "earlier")

    result = _run()

    assert _lines(result) == f"✓ pushed 1 commit to origin/main ({_short(env.state)})"
    assert _git(env.remote, "rev-parse", "main") == _git(env.state, "rev-parse", "HEAD")


def test_a_tag_named_like_the_branch_still_finds_the_upstream(env: types.SimpleNamespace) -> None:
    """With a tag `main` beside the branch, `symbolic-ref --short` printed
    `heads/main`, so the store read `branch.heads/main.remote`, found no
    upstream, and never pushed. CodeRabbit found it on PR #1000."""
    _git(env.state, "tag", "main")
    _write(env.state, "wfctl/40-x/verify.json")

    result = _run()

    assert result.outcome == "stored", _lines(result)
    assert _git(env.remote, "rev-parse", "main") == _git(env.state, "rev-parse", "HEAD")


def test_a_custom_fetch_refspec_still_rebases_onto_the_upstream(env: types.SimpleNamespace) -> None:
    """The store built the tracking ref as `refs/remotes/<remote>/<branch>`.
    A fetch refspec that maps branches elsewhere leaves that ref missing, so
    the store skipped the rebase and every push was rejected. Codex and
    CodeRabbit found it on PR #1000."""
    _git(env.state, "config", "remote.origin.fetch", "+refs/heads/*:refs/custom/origin/*")
    _git(env.state, "update-ref", "-d", "refs/remotes/origin/main")
    _git(env.state, "fetch", "-q")
    _write(env.there, "wfctl/41-y/a.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push")
    _write(env.state, "wfctl/40-x/verify.json")

    result = _run()

    assert result.outcome == "stored", _lines(result)
    assert _git(env.remote, "rev-parse", "main") == _git(env.state, "rev-parse", "HEAD")
    assert (env.state / "wfctl/41-y/a.md").exists()


def test_a_commit_another_remote_holds_is_still_pushed_to_the_upstream(
    env: types.SimpleNamespace,
) -> None:
    """With no tracking ref for the upstream, the store counted the commits
    no remote-tracking ref held, so a commit a second remote held counted as
    pushed. The store printed the up-to-date line, and the upstream never
    got the commit. CodeRabbit found it on PR #1000."""
    _write(env.state, "wfctl/40-x/verify.json")
    _git(env.state, "add", "-A")
    _git(env.state, "commit", "-m", "earlier")
    mirror = env.tmp / "mirror.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(mirror)], check=True, capture_output=True)
    _git(env.state, "remote", "add", "mirror", str(mirror))
    _git(env.state, "push", "-q", "mirror", "main")
    _git(env.state, "config", "remote.origin.fetch", "+refs/heads/*:refs/custom/origin/*")

    result = _run()

    assert result.outcome == "pushed", _lines(result)
    assert _git(env.remote, "rev-parse", "main") == _git(env.state, "rev-parse", "HEAD")


def test_a_commit_another_branch_of_the_upstream_remote_holds_is_still_pushed(
    env: types.SimpleNamespace,
) -> None:
    """With no tracking ref for the upstream, the store counted only the
    upstream remote's refs, so a commit another branch on that remote held
    counted as pushed, and the upstream branch never got it. Two code
    reviewers on #982 found it."""
    _write(env.state, "wfctl/40-x/verify.json")
    _git(env.state, "add", "-A")
    _git(env.state, "commit", "-m", "earlier")
    _git(env.state, "push", "-q", "origin", "HEAD:backup")
    _git(env.state, "update-ref", "-d", "refs/remotes/origin/main")

    result = _run()

    assert result.outcome == "pushed", _lines(result)
    assert _git(env.remote, "rev-parse", "main") == _git(env.state, "rev-parse", "HEAD")


def test_a_file_the_upstream_added_then_changed_conflicts(env: types.SimpleNamespace) -> None:
    """The rebase reapplies a local commit whose change matches an upstream
    one, so a file the upstream added with the same text and later changed
    conflicts, the same as any other change both machines made to one file.
    A code reviewer on #982 pinned it, since a plain rebase skipped the
    commit and kept the upstream's text."""
    name = "wfctl/40-x/verify.json"
    _write(env.there, name, "same\n")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "add")
    _write(env.there, name, "later\n")
    _git(env.there, "commit", "-qam", "change")
    _git(env.there, "push")
    _write(env.state, name, "same\n")

    result = _run()

    assert result.outcome == "conflict", _lines(result)
    assert result.file == name


def test_a_rebase_started_after_the_commit_isnt_read_as_no_upstream(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The store read the branch a second time after its commit. A rebase
    another process started in between detached `HEAD`, so the store found
    no branch, printed the no-upstream line, and exited 0. Two code reviewers
    on #982 found it."""
    _write(env.state, "wfctl/40-x/verify.json")
    real = subprocess.run

    def rebase_elsewhere_after_the_commit(args: list[str], *a: Any, **kw: Any) -> Any:
        out = real(args, *a, **kw)
        if args[:1] == ["git"] and _verb(args) == "commit":
            real(["git", "-C", str(env.state), "checkout", "-q", "--detach", "HEAD"],
                 check=True, capture_output=True)
            (env.state / ".git" / "rebase-merge").mkdir()
        return out

    monkeypatch.setattr(subprocess, "run", rebase_elsewhere_after_the_commit)
    result = _run()

    assert result.outcome == "unfinished", _lines(result)


def test_a_file_the_upstream_added_and_removed_is_still_stored(env: types.SimpleNamespace) -> None:
    """The rebase skips a local commit whose change matches one already
    upstream, even when a later upstream commit removed it again. The branch
    then lost the file, and the store still printed the stored line.
    CodeRabbit found it on PR #1000."""
    name = "wfctl/40-x/verify.json"
    _write(env.there, name)
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "add")
    _git(env.there, "rm", "-q", name)
    _git(env.there, "commit", "-m", "remove")
    _git(env.there, "push")
    _write(env.state, name)

    result = _run()

    assert result.outcome == "stored", _lines(result)
    assert name in _git(env.remote, "ls-tree", "-r", "--name-only", "main")


def test_a_rebase_started_during_the_fetch_stops_the_push_when_nothing_is_behind(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The store looked for another process's rebase only when the upstream
    had moved. When it hadn't, the store pushed `HEAD` while that rebase was
    in progress, which could send the other process's half-finished work.
    CodeRabbit found it on PR #1000."""
    _write(env.state, "wfctl/40-x/verify.json")
    before = _git(env.remote, "rev-parse", "main")
    folder = env.state / ".git" / "rebase-merge"
    real = subprocess.run

    def rebase_elsewhere_during_fetch(args: list[str], *a: Any, **kw: Any) -> Any:
        out = real(args, *a, **kw)
        if args[:1] == ["git"] and _verb(args) == "ls-remote":
            folder.mkdir()
        return out

    monkeypatch.setattr(subprocess, "run", rebase_elsewhere_during_fetch)
    result = _run()

    assert result.outcome == "unfinished", _lines(result)
    assert _git(env.remote, "rev-parse", "main") == before
    assert folder.exists()


def test_a_rebase_started_after_the_check_doesnt_change_what_is_pushed(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The store pushed `HEAD`, and a rebase another process started after
    the check that follows asking the remote moves `HEAD` before the push.
    The store then pushed that rebase's partial state and reported its own
    commit stored. Two code reviewers on #982 found it."""
    _write(env.state, "wfctl/40-x/verify.json")
    real = subprocess.run
    listed: list[bool] = []

    def rebase_elsewhere_after_the_check(args: list[str], *a: Any, **kw: Any) -> Any:
        if args[:1] == ["git"] and _verb(args) == "ls-remote":
            listed.append(True)
        elif listed and args[:1] == ["git"] and _verb(args) == "rev-list" and len(listed) == 1:
            listed.append(True)
            real(["git", "-C", str(env.state), "checkout", "-q", "--detach", "HEAD~1"],
                 check=True, capture_output=True)
            (env.state / ".git" / "rebase-merge").mkdir()
        return real(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", rebase_elsewhere_after_the_check)
    result = _run()

    assert len(listed) == 2, _lines(result)
    assert _git(env.remote, "rev-parse", "main") == _git(env.state, "rev-parse", "refs/heads/main")


def test_a_branch_switched_during_the_fetch_isnt_rebased(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The count and the push name the branch the store read, but `git
    rebase` rebases whatever is checked out. A process that switched the
    checkout during the fetch had its branch rewritten, and the push of the
    store's branch was then rejected. CodeRabbit found it on PR #1000."""
    _git(env.state, "branch", "other")
    _write(env.there, "wfctl/40-x/notes.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push", "-q", "origin", "main")
    _write(env.state, "wfctl/40-x/verify.json")
    other = _git(env.state, "rev-parse", "other")
    real = subprocess.run

    def switch_during_fetch(args: list[str], *a: Any, **kw: Any) -> Any:
        out = real(args, *a, **kw)
        if args[:1] == ["git"] and _verb(args) == "fetch":
            real(["git", "-C", str(env.state), "checkout", "-q", "other"],
                 check=True, capture_output=True)
        return out

    monkeypatch.setattr(subprocess, "run", switch_during_fetch)
    result = _run()

    assert result.outcome == "busy", _lines(result)
    assert _git(env.state, "rev-parse", "other") == other


def _unmapped(env: types.SimpleNamespace) -> None:
    """Leave `origin` fetching only tags, so no tracking ref ever
    shows the upstream `main`."""
    _git(env.state, "config", "remote.origin.fetch", "+refs/tags/*:refs/tags/*")
    _git(env.state, "update-ref", "-d", "refs/remotes/origin/main")


def test_an_upstream_no_fetch_refspec_maps_is_up_to_date_when_nothing_changed(
    env: types.SimpleNamespace,
) -> None:
    """With no tracking ref, the store fetched and pushed on every run, and
    counted the branch's whole history as pushed, so the removal hook said
    `pushed 1 commit` on every removal. All three code reviewers on #982
    found it."""
    _unmapped(env)

    result = _run()

    assert result.outcome == "up_to_date", _lines(result)


def test_an_upstream_no_fetch_refspec_maps_is_rebased_onto_when_it_moved(
    env: types.SimpleNamespace,
) -> None:
    """With no tracking ref, the store never rebased, so once the upstream
    moved every later push was rejected. A code reviewer on #982 found it."""
    _unmapped(env)
    _write(env.there, "wfctl/40-x/notes.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push", "-q", "origin", "main")
    _write(env.state, "wfctl/40-x/verify.json")

    result = _run()

    assert result.outcome == "stored", _lines(result)
    tree = _git(env.remote, "ls-tree", "-r", "--name-only", "main")
    assert "wfctl/40-x/notes.md" in tree and "wfctl/40-x/verify.json" in tree


def test_an_upstream_no_fetch_refspec_maps_is_created_by_the_first_push(
    env: types.SimpleNamespace,
) -> None:
    """When the remote has no such branch, the first push creates it. Nothing
    tested that path, so misreading the remote's answer would have broken
    every first push in this setup unseen. `ls-remote` also matches the end
    of a ref name, so a remote branch `a/refs/heads/feature` answered for
    `refs/heads/feature`, and the named fetch then failed on every run. Two
    code reviewers on #982 found the gap, and one found the match."""
    _git(env.there, "push", "-q", "origin", "main:a/refs/heads/feature")
    _git(env.state, "checkout", "-q", "-b", "feature")
    _git(env.state, "config", "branch.feature.remote", "origin")
    _git(env.state, "config", "branch.feature.merge", "refs/heads/feature")
    _unmapped(env)
    _write(env.state, "wfctl/40-x/verify.json")

    result = _run()

    assert result.outcome == "stored", _lines(result)
    assert _git(env.remote, "rev-parse", "feature") == _git(env.state, "rev-parse", "feature")
    assert _run().outcome == "up_to_date"


def test_an_upstream_no_fetch_refspec_maps_isnt_counted_as_unpushed_when_unreachable(
    env: types.SimpleNamespace,
) -> None:
    """With no tracking ref, the store counted the branch's whole history as
    unpushed, so an offline run with nothing new said `⚠ 1 unpushed commit`
    though the remote held it. Two code reviewers on #982 found it."""
    _unmapped(env)
    _git(env.state, "remote", "set-url", "origin", str(env.tmp / "gone.git"))

    result = _run()

    assert result.outcome == "push_failed", _lines(result)
    assert "unpushed" not in _lines(result)
    assert _lines(result).startswith(f"⚠ the state dir's branch ({_short(env.state)}) but the push failed")


def test_a_first_push_that_fails_counts_the_branch_it_would_create(
    env: types.SimpleNamespace,
) -> None:
    """A branch whose upstream the remote lacks is sent even when nothing is
    ahead of the remote's other refs, and a failed push then said `0 unpushed
    commits`. A code reviewer on #982 found it."""
    _git(env.state, "checkout", "-q", "-b", "feature")
    _git(env.state, "config", "branch.feature.remote", "origin")
    _git(env.state, "config", "branch.feature.merge", "refs/heads/feature")
    _git(env.state, "remote", "set-url", "--push", "origin", str(env.tmp / "gone.git"))

    result = _run()

    assert result.outcome == "push_failed", _lines(result)
    assert _lines(result).startswith(f"⚠ 1 unpushed commit ({_short(env.state)}) but the push failed")


def test_a_fetch_from_another_remote_during_the_run_doesnt_change_the_upstream(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no tracking ref, the store read the upstream from `FETCH_HEAD`,
    which another process's fetch from a different remote rewrites. The store
    then rebased onto that remote's commit. A code reviewer on #982 found it."""
    _unmapped(env)
    other = init_git(env.tmp / "other")
    _write(other, "unrelated.md")
    _git(other, "add", "-A")
    _git(other, "commit", "-m", "unrelated")
    _git(env.state, "remote", "add", "other", str(other))
    _write(env.there, "wfctl/40-x/notes.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push", "-q", "origin", "main")
    _write(env.state, "wfctl/40-x/verify.json")
    real = subprocess.run

    def fetch_other_after_each_fetch(args: list[str], *a: Any, **kw: Any) -> Any:
        out = real(args, *a, **kw)
        if args[:1] == ["git"] and _verb(args) == "fetch" and "other" not in args:
            real(["git", "-C", str(env.state), "fetch", "-q", "other"], check=True, capture_output=True)
        return out

    monkeypatch.setattr(subprocess, "run", fetch_other_after_each_fetch)
    result = _run()

    assert result.outcome == "stored", _lines(result)
    tree = _git(env.remote, "ls-tree", "-r", "--name-only", "main")
    assert "wfctl/40-x/notes.md" in tree and "unrelated.md" not in tree


def test_a_rebase_started_while_asking_about_an_unmapped_upstream_stops_the_push(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no tracking ref, the store asked the remote after its check for
    another process's rebase, so a rebase started during that call went
    unseen and the store pushed. All three code reviewers on #982 found it."""
    _unmapped(env)
    _write(env.state, "wfctl/40-x/verify.json")
    before = _git(env.remote, "rev-parse", "main")
    folder = env.state / ".git" / "rebase-merge"
    real = subprocess.run

    def rebase_elsewhere_during_ls_remote(args: list[str], *a: Any, **kw: Any) -> Any:
        out = real(args, *a, **kw)
        if args[:1] == ["git"] and _verb(args) == "ls-remote":
            folder.mkdir(exist_ok=True)
        return out

    monkeypatch.setattr(subprocess, "run", rebase_elsewhere_during_ls_remote)
    result = _run()

    assert result.outcome == "unfinished", _lines(result)
    assert _git(env.remote, "rev-parse", "main") == before
    assert folder.exists()


def test_a_conflicting_stash_applied_during_the_fetch_isnt_read_as_the_remotes_change(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A `git stash apply` that conflicts leaves unmerged files and no marker
    file. The store checked for those only before its commit, so one applied
    during the fetch made git refuse the rebase, and the store reported that
    origin changed a file origin never touched. A code reviewer on #982
    found it."""
    _write(env.state, "a.md", "1\n")
    _git(env.state, "add", "-A")
    _git(env.state, "commit", "-q", "-m", "a")
    _git(env.state, "push", "-q", "origin", "main")
    _write(env.state, "a.md", "2\n")
    _git(env.state, "stash", "push", "-q")
    _write(env.state, "a.md", "3\n")
    _write(env.there, "wfctl/40-x/notes.md")
    _git(env.there, "pull", "-q", "--rebase", "origin", "main")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push", "-q", "origin", "main")
    real = subprocess.run

    def stash_apply_during_fetch(args: list[str], *a: Any, **kw: Any) -> Any:
        out = real(args, *a, **kw)
        if args[:1] == ["git"] and _verb(args) == "fetch":
            real(["git", "-C", str(env.state), "stash", "apply", "-q"], capture_output=True)
        return out

    monkeypatch.setattr(subprocess, "run", stash_apply_during_fetch)
    result = _run()

    assert result.outcome == "unfinished", _lines(result)


def test_the_sha_after_a_rebase_is_the_branchs_not_heads(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The line named the commit `HEAD` pointed at after the rebase, and a
    rebase another process started in that moment moves `HEAD` but not the
    branch. A code reviewer on #982 noted c7378a6 changed this without a test."""
    _write(env.there, "wfctl/40-x/notes.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push", "-q", "origin", "main")
    _write(env.state, "wfctl/40-x/verify.json")
    real = subprocess.run

    def detach_after_the_rebase(args: list[str], *a: Any, **kw: Any) -> Any:
        out = real(args, *a, **kw)
        if args[:1] == ["git"] and _verb(args) == "rebase" and out.returncode == 0:
            real(["git", "-C", str(env.state), "checkout", "-q", "--detach", "HEAD~1"],
                 check=True, capture_output=True)
        return out

    monkeypatch.setattr(subprocess, "run", detach_after_the_rebase)
    result = _run()

    assert result.sha == _git(env.state, "rev-parse", "--short", "refs/heads/main").strip(), _lines(result)


def test_a_rebase_leaves_other_branches_alone_with_update_refs_on(
    env: types.SimpleNamespace,
) -> None:
    """With `rebase.updateRefs` set, git moves any local branch that points
    at a commit the rebase replays. The store rebases only to send its own
    branch, so it moved a branch the user kept on an earlier unpushed
    commit. CodeRabbit found it on PR #1000."""
    _git(env.state, "config", "rebase.updateRefs", "true")
    _write(env.state, "wfctl/40-x/earlier.md")
    _git(env.state, "add", "-A")
    _git(env.state, "commit", "-m", "earlier")
    _git(env.state, "branch", "keep")
    keep = _git(env.state, "rev-parse", "keep")
    _write(env.there, "wfctl/40-x/notes.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push", "-q", "origin", "main")
    _write(env.state, "wfctl/40-x/verify.json")

    result = _run()

    assert result.outcome == "stored", _lines(result)
    assert _git(env.state, "rev-parse", "keep") == keep


def test_a_push_with_follow_tags_on_sends_only_the_branch(env: types.SimpleNamespace) -> None:
    """With `push.followTags` set, git also pushes an annotated tag on a
    pushed commit, so the store sent a `refs/tags/` ref when it should push
    only to `refs/heads/`. CodeRabbit found it on PR #1000."""
    _git(env.state, "config", "push.followTags", "true")
    _write(env.state, "wfctl/40-x/earlier.md")
    _git(env.state, "add", "-A")
    _git(env.state, "commit", "-m", "earlier")
    _git(env.state, "tag", "-a", "-m", "tag", "local-only")
    _write(env.state, "wfctl/40-x/verify.json")

    result = _run()

    assert result.outcome == "stored", _lines(result)
    assert _git(env.remote, "tag", "--list").strip() == ""


def test_an_upstream_deleted_on_the_remote_isnt_recreated_from_the_stale_tracking_ref(
    env: types.SimpleNamespace,
) -> None:
    """A fetch keeps a remote-tracking ref after its branch is deleted, so
    the store rebased onto the deleted branch's old tip and pushed commits
    the state dir never had. CodeRabbit found it on PR #1000."""
    _write(env.there, "wfctl/40-x/notes.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push", "-q", "origin", "main")
    gone = _git(env.there, "rev-parse", "HEAD").strip()
    _git(env.state, "fetch", "-q", "origin")
    _git(env.remote, "update-ref", "-d", "refs/heads/main")
    _write(env.state, "wfctl/40-x/verify.json")

    result = _run()

    assert result.outcome == "stored", _lines(result)
    pushed = _git(env.remote, "rev-list", "main").split()
    assert gone not in pushed


@pytest.mark.parametrize("settings", [
    [("fetch.prune", "true"), ("--add", "remote.origin.fetch", "+refs/tags/*:refs/tags/*")],
    [("fetch.prune", "true"), ("fetch.pruneTags", "true")],
])
def test_a_store_keeps_tags_the_remote_doesnt_have(
    env: types.SimpleNamespace, settings: list[tuple[str, ...]],
) -> None:
    """The fetch pruned every ref the remote's refspecs map, so a tag
    refspec or `fetch.pruneTags` made the store delete a local tag the
    remote never had, with no reflog to get it back. Two code reviewers on
    #982 found it. Git reads `fetch.pruneTags` only when it prunes, so each
    case also sets the user's own `fetch.prune`."""
    for setting in settings:
        _git(env.state, "config", *setting)
    _git(env.state, "tag", "-a", "-m", "tag", "local-only")
    _write(env.there, "wfctl/40-x/notes.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push", "-q", "origin", "main")
    _write(env.state, "wfctl/40-x/verify.json")

    result = _run()

    assert result.outcome == "stored", _lines(result)
    assert _git(env.state, "tag", "--list").split() == ["local-only"]


def test_an_upstream_a_negative_refspec_excludes_is_rebased_onto(
    env: types.SimpleNamespace,
) -> None:
    """With `^refs/heads/main` beside the branch wildcard, git still maps the
    upstream to `refs/remotes/origin/main`, but a fetch never updates it, and
    the clone's copy stays where it was. The store took that stale commit as
    the upstream, skipped the rebase, and every push was rejected. CodeRabbit
    found it with the tracking ref deleted, and a code reviewer on #982
    found it with the clone's ref kept."""
    _git(env.state, "config", "--add", "remote.origin.fetch", "^refs/heads/main")
    _write(env.there, "wfctl/40-x/notes.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push", "-q", "origin", "main")
    _write(env.state, "wfctl/40-x/verify.json")

    result = _run()

    assert result.outcome == "stored", _lines(result)
    assert (env.state / "wfctl/40-x/notes.md").exists()


def test_a_reset_during_the_fetch_isnt_reported_as_stored(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The push names the branch, so a reset during the fetch pushed the
    branch's older commit, and the store reported this run's commit as
    stored when the remote never got it. CodeRabbit found it on PR #1000."""
    _write(env.state, "wfctl/40-x/verify.json")
    real = subprocess.run

    def reset_during_fetch(args: list[str], *a: Any, **kw: Any) -> Any:
        out = real(args, *a, **kw)
        if args[:1] == ["git"] and _verb(args) == "ls-remote":
            real(["git", "-C", str(env.state), "reset", "-q", "--soft", "HEAD~1"],
                 check=True, capture_output=True)
        return out

    monkeypatch.setattr(subprocess, "run", reset_during_fetch)
    result = _run()

    assert result.outcome == "busy", _lines(result)


def test_a_reset_during_the_fetch_is_caught_when_the_upstream_moved(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The check that the branch still holds this run's commit ran after the
    rebase, which set the commit to the rebased tip, so it always passed.
    A reset during the fetch then fast-forwarded onto the upstream and the
    line reported a file the remote never got. A code reviewer on #982
    found it."""
    _write(env.there, "wfctl/40-x/notes.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push", "-q", "origin", "main")
    _write(env.state, "wfctl/40-x/verify.json")
    real = subprocess.run

    def reset_during_fetch(args: list[str], *a: Any, **kw: Any) -> Any:
        out = real(args, *a, **kw)
        if args[:1] == ["git"] and _verb(args) == "ls-remote":
            real(["git", "-C", str(env.state), "reset", "-q", "--hard", "HEAD~1"],
                 check=True, capture_output=True)
        return out

    monkeypatch.setattr(subprocess, "run", reset_during_fetch)
    result = _run()

    assert result.outcome == "busy", _lines(result)


def test_a_checkout_switched_after_the_branch_check_isnt_rebased(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The store checked the checkout was still its branch and then ran
    `git rebase`, which rewrites whatever is checked out. A switch between
    the two calls rebased the other branch. A code reviewer on #982 found
    it."""
    _git(env.state, "branch", "other")
    _write(env.there, "wfctl/40-x/notes.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push", "-q", "origin", "main")
    _write(env.state, "wfctl/40-x/verify.json")
    other = _git(env.state, "rev-parse", "other")
    real = subprocess.run
    checks = []

    def switch_after_check(args: list[str], *a: Any, **kw: Any) -> Any:
        out = real(args, *a, **kw)
        if args[:1] == ["git"] and _verb(args) == "symbolic-ref":
            checks.append(args)
            if len(checks) == 2:
                real(["git", "-C", str(env.state), "checkout", "-q", "other"],
                     check=True, capture_output=True)
        return out

    monkeypatch.setattr(subprocess, "run", switch_after_check)
    result = _run()

    assert result.outcome == "stored", _lines(result)
    assert _git(env.state, "rev-parse", "other") == other


def test_a_branch_named_like_an_option_isnt_read_as_one_by_the_rebase(
    env: types.SimpleNamespace,
) -> None:
    """The rebase names the branch, and git accepts a branch such as
    `-xtrue>pwned` that `git rebase` reads as `--exec`, so the store ran the
    command in it. Two security reviewers on #982 found it."""
    name = "-xtrue>pwned"
    _git(env.state, "update-ref", f"refs/heads/{name}", "HEAD")
    _git(env.state, "symbolic-ref", "HEAD", f"refs/heads/{name}")
    _git(env.state, "config", f"branch.{name}.remote", "origin")
    _git(env.state, "config", f"branch.{name}.merge", "refs/heads/main")
    _write(env.there, "wfctl/40-x/notes.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push", "-q", "origin", "main")
    _write(env.state, "wfctl/40-x/verify.json")

    result = _run()

    assert result.outcome == "stored", _lines(result)
    assert not (env.state / "pwned").exists()


def test_a_rebase_with_auto_stash_on_leaves_another_sessions_edit_alone(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With `rebase.autoStash` set, git stashed a file another session edited
    during the fetch, rebased, and reapplied it. When the remote changed that
    file too, the reapply conflicted and git still exited 0, so the store
    pushed and reported `stored` over conflict markers. CodeRabbit found it
    on PR #1000."""
    _git(env.state, "config", "rebase.autoStash", "true")
    _write(env.there, "wfctl/40-x/session-summary.md", "there\n")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push", "-q", "origin", "main")
    _write(env.state, "wfctl/40-x/verify.json")
    real = subprocess.run

    def edit_during_fetch(args: list[str], *a: Any, **kw: Any) -> Any:
        out = real(args, *a, **kw)
        if args[:1] == ["git"] and _verb(args) == "fetch":
            _write(env.state, "wfctl/40-x/session-summary.md", "other session\n")
        return out

    monkeypatch.setattr(subprocess, "run", edit_during_fetch)
    result = _run()

    assert result.outcome == "rebase_stopped", _lines(result)
    assert (env.state / "wfctl/40-x/session-summary.md").read_text() == "other session\n"
    assert _git(env.state, "stash", "list").strip() == ""


def test_a_tag_named_like_the_checkouts_branch_leaves_the_commit_message_plain(
    env: types.SimpleNamespace,
) -> None:
    """The commit message's branch came from `symbolic-ref --short`, which
    prints `heads/main` when a tag `main` exists. Two code reviewers on #982
    found it."""
    checkout = git_repo(env.tmp / "checkout")
    _git(checkout, "tag", _git(checkout, "symbolic-ref", "--short", "HEAD").strip())
    branch = _git(checkout, "symbolic-ref", "-q", "HEAD").strip().removeprefix("refs/heads/")
    _write(env.state, "wfctl/40-x/verify.json")

    _run(repo_root=checkout)

    assert _git(env.state, "log", "-1", "--format=%s").strip().endswith(f"({branch})")


def _push_by_url(env: types.SimpleNamespace) -> None:
    """Push the state repository's branch to the remote's URL, leaving
    `origin/main` where it was. Git 2.43 leaves the tracking ref behind after
    a push to a URL, and git 2.56 moves it when the URL matches `origin`'s,
    so these tests passed locally and failed in CI until the ref was put
    back by hand."""
    before = _git(env.state, "rev-parse", "refs/remotes/origin/main").strip()
    _git(env.state, "push", str(env.remote), "HEAD:main")
    _git(env.state, "update-ref", "refs/remotes/origin/main", before)


def test_a_commit_the_fetch_shows_already_pushed_prints_the_up_to_date_line(
    env: types.SimpleNamespace,
) -> None:
    """FR-004. A commit pushed by URL leaves the remote-tracking branch behind,
    so the store counted one commit to send. After the fetch the upstream had
    it, and the line said "✓ pushed 0 commits". A code reviewer on #982
    found it."""
    _write(env.state, "wfctl/40-x/verify.json")
    _git(env.state, "add", "-A")
    _git(env.state, "commit", "-m", "earlier")
    _push_by_url(env)

    result = _run()

    assert result.outcome == "up_to_date", _lines(result)
    assert _lines(result) == "✓ state is stored; origin/main has everything"


def test_a_tracking_ref_left_behind_is_brought_level_so_an_offline_run_is_quiet(
    env: types.SimpleNamespace,
) -> None:
    """FR-006. The store fetched by name only when the upstream's commit
    wasn't local, and that fetch was the only thing that moved a stale
    tracking ref. After a push by URL every later run reached the remote,
    and an offline one warned that a commit the remote had was unpushed.
    Two code reviewers on #982 found it."""
    _write(env.state, "wfctl/40-x/verify.json")
    _git(env.state, "add", "-A")
    _git(env.state, "commit", "-m", "earlier")
    _push_by_url(env)
    _run()
    env.remote.rename(env.tmp / "gone.git")

    result = _run()

    assert result.outcome == "up_to_date", _lines(result)


def _failed_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    real = subprocess.run

    def fail_fetch(args: list[str], *a: Any, **kw: Any) -> Any:
        if args[:1] == ["git"] and _verb(args) == "fetch":
            return subprocess.CompletedProcess(args, 128, "", "fatal: the remote hung up unexpectedly\n")
        return real(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", fail_fetch)


def test_a_failed_fetch_of_a_commit_already_here_is_a_failed_push(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-007. When the upstream's commit was already local, the store let a
    failed fetch through and reported the file stored, which FR-007 doesn't
    allow, and the tracking ref stayed behind. Three code reviewers on #982
    found the case untested."""
    _write(env.state, "wfctl/40-x/verify.json")
    _git(env.state, "add", "-A")
    _git(env.state, "commit", "-m", "earlier")
    _push_by_url(env)
    _write(env.state, "wfctl/40-x/notes.md")
    _failed_fetch(monkeypatch)

    result = _run()

    assert result.outcome == "push_failed", _lines(result)
    assert "the remote hung up unexpectedly" in _lines(result)


def test_a_failed_fetch_of_a_commit_not_here_is_a_failed_push(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-007. No test made the named fetch fail, so its failure line ran in
    no test. Three code reviewers on #982 found it."""
    _write(env.there, "wfctl/40-x/notes.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push", "-q", "origin", "main")
    _write(env.state, "wfctl/40-x/verify.json")
    _failed_fetch(monkeypatch)

    result = _run()

    assert result.outcome == "push_failed", _lines(result)
    assert "the remote hung up unexpectedly" in _lines(result)


def test_a_reset_after_the_branch_check_is_caught_before_the_push(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The store checked that the branch held this run's commit before the
    rebase, and after it compared the rebased tip with itself. A reset
    between the check and the rebase dropped the commit, the rebase
    fast-forwarded onto the upstream, and the line reported a file the
    remote never got. A code reviewer on #982 found it."""
    _write(env.there, "wfctl/40-x/notes.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push", "-q", "origin", "main")
    _write(env.state, "wfctl/40-x/verify.json")
    real = subprocess.run
    checks = []

    def reset_after_check(args: list[str], *a: Any, **kw: Any) -> Any:
        out = real(args, *a, **kw)
        if args[:1] == ["git"] and _verb(args) == "symbolic-ref":
            checks.append(args)
            if len(checks) == 2:
                real(["git", "-C", str(env.state), "reset", "-q", "--hard", "HEAD~1"],
                     check=True, capture_output=True)
        return out

    monkeypatch.setattr(subprocess, "run", reset_after_check)
    result = _run()

    assert len(checks) == 2, _lines(result)
    assert result.outcome == "busy", _lines(result)


def test_a_reset_to_the_upstream_tip_before_the_rebase_isnt_reported_as_stored(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reset to the upstream's tip writes this run's commit to `ORIG_HEAD`,
    and the rebase then finds nothing to do and leaves `ORIG_HEAD` alone. The
    check after the rebase passed, the store pushed the upstream's own tip,
    and the line reported a file the remote never got. CodeRabbit found it
    on #982."""
    _write(env.there, "wfctl/40-x/notes.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push", "-q", "origin", "main")
    _write(env.state, "wfctl/40-x/verify.json")
    real = subprocess.run
    reset: list[bool] = []

    def reset_to_upstream(args: list[str], *a: Any, **kw: Any) -> Any:
        if args[:1] == ["git"] and _verb(args) == "rebase" and not reset:
            reset.append(True)
            real(["git", "-C", str(env.state), "reset", "-q", "--hard", "origin/main"],
                 check=True, capture_output=True)
        return real(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", reset_to_upstream)
    result = _run()

    assert reset, _lines(result)
    assert result.outcome == "busy", _lines(result)


def test_a_reset_right_after_the_commit_isnt_reported_as_stored(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The store read the commit it had made from the branch after `git
    commit`. A reset between the two dropped the commit, the store read the
    older commit as its own, and the line reported a file the remote never
    got. A code reviewer on #982 found it."""
    _write(env.state, "wfctl/40-x/verify.json")
    real = subprocess.run
    committed: list[bool] = []

    def reset_after_commit(args: list[str], *a: Any, **kw: Any) -> Any:
        out = real(args, *a, **kw)
        if args[:1] == ["git"] and _verb(args) == "commit" and not committed:
            committed.append(True)
            real(["git", "-C", str(env.state), "reset", "-q", "--hard", "HEAD~1"],
                 check=True, capture_output=True)
        return out

    monkeypatch.setattr(subprocess, "run", reset_after_commit)
    result = _run()

    assert committed, _lines(result)
    assert result.outcome == "busy", _lines(result)


def test_a_reset_between_the_reads_after_the_rebase_isnt_reported_as_stored(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After the rebase, the store read `ORIG_HEAD` and then the branch. A
    reset between the two reads passed the check, and the store pushed the
    reset commit and reported a file the remote never got. Three code
    reviewers on #982 found it."""
    _write(env.there, "wfctl/40-x/notes.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push", "-q", "origin", "main")
    _write(env.state, "wfctl/40-x/verify.json")
    real = subprocess.run
    rebased: list[bool] = []

    def reset_after_the_first_read(args: list[str], *a: Any, **kw: Any) -> Any:
        out = real(args, *a, **kw)
        if args[:1] == ["git"] and _verb(args) == "rebase":
            rebased.append(True)
        elif rebased == [True] and args[:1] == ["git"] and _verb(args) == "rev-parse":
            rebased.append(True)
            real(["git", "-C", str(env.state), "reset", "-q", "--hard", "HEAD~1"],
                 check=True, capture_output=True)
        return out

    monkeypatch.setattr(subprocess, "run", reset_after_the_first_read)
    result = _run()

    assert len(rebased) == 2, _lines(result)
    assert result.outcome == "busy", _lines(result)


def test_an_earlier_commit_the_upstream_moved_past_is_up_to_date(
    env: types.SimpleNamespace,
) -> None:
    """FR-006. The rebase only fast-forwards when the branch's commits are
    already on the remote with more on top. The check after the rebase reads
    where it started from, and this run has to read that as this store's own
    rebase rather than another process's reset."""
    _write(env.state, "wfctl/40-x/verify.json")
    _git(env.state, "add", "-A")
    _git(env.state, "commit", "-m", "earlier")
    _push_by_url(env)
    _git(env.there, "pull", "-q", "origin", "main")
    _write(env.there, "wfctl/40-x/notes.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push", "-q", "origin", "main")

    result = _run()

    assert result.outcome == "up_to_date", _lines(result)
    assert _git(env.state, "rev-parse", "main") == _git(env.remote, "rev-parse", "main")


def test_a_branch_with_no_upstream_commits_and_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FR-004. A repository with no upstream still keeps a history on this
    machine, and the line says it isn't backed up."""
    state = git_repo(tmp_path / "state")
    monkeypatch.setenv("WFCTL_STATE_DIR", str(state))
    _write(state, "wfctl/40-x/verify.json")

    result = _run()

    assert result.outcome == "no_upstream"
    assert result.exit_code == 0
    assert _lines(result).startswith(f"⚠ committed 1 file ({_short(state)}), but")


@pytest.mark.parametrize("merge", [
    "refs/notes/wfctl-review",
    "refs/heads/x:refs/notes/wfctl-review",
])
def test_an_upstream_outside_branches_is_never_pushed_to(env: types.SimpleNamespace, merge: str) -> None:
    """The push sent the branch to whatever ref `branch.<name>.merge` names.
    The worktree guard refuses a push that names `refs/notes/`, and the
    store runs inside wfctl where the guard can't see it, so an agent that
    set the state repository's upstream to the review notes ref could push
    a note by way of the store. A security reviewer on #982 found it.

    The first fix checked only the `refs/heads/` prefix. Git splits a push
    refspec at its last colon, so a value with a colon in it still named the
    notes ref, and its source became a path in the branch, which can hold a
    commit the agent built. All three security reviewers of that fix found it."""
    _git(env.state, "config", "branch.main.merge", merge)
    _write(env.state, "wfctl/40-x/verify.json")

    result = _run()

    assert result.outcome == "no_upstream", _lines(result)
    assert subprocess.run(
        ["git", "-C", str(env.remote), "rev-parse", "-q", "--verify", "refs/notes/wfctl-review"],
        capture_output=True,
    ).returncode != 0


def test_a_clone_of_an_empty_remote_pushes_its_first_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Research R3 step 7. `@{u}` doesn't resolve in a clone of an empty
    remote, though the upstream is configured, and that clone must push."""
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(remote)], check=True, capture_output=True)
    state = _clone(remote, tmp_path / "state")
    monkeypatch.setenv("WFCTL_STATE_DIR", str(state))
    _write(state, "wfctl/40-x/verify.json")

    result = _run()

    assert result.outcome == "stored", _lines(result)
    assert "wfctl/40-x/verify.json" in _git(remote, "ls-tree", "-r", "--name-only", "main")


def test_no_upstream_and_nothing_to_push_says_nothing_is_waiting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Research R3 step 8. With no upstream to name, the up-to-date line
    can't name one, and a repository with no commit yet counts nothing."""
    state = init_git(tmp_path / "state")
    monkeypatch.setenv("WFCTL_STATE_DIR", str(state))

    assert _lines(_run()) == "✓ state is stored; nothing is waiting to be pushed"

    _write(state, "a.md")
    _git(state, "add", "-A")
    _git(state, "commit", "-m", "local")
    assert _lines(_run()).startswith(f"⚠ 1 unpushed commit ({_short(state)}), but the state dir's branch")


def test_an_unreachable_remote_prints_the_push_failed_line(env: types.SimpleNamespace) -> None:
    """FR-007. The commit stays in the state dir, and git's own reason says
    what went wrong."""
    env.remote.rename(env.tmp / "gone.git")
    _write(env.state, "wfctl/40-x/verify.json")

    result = _run()

    assert result.outcome == "push_failed"
    assert result.exit_code == 1
    line = _lines(result)
    assert line.startswith(f"⚠ committed 1 file ({_short(env.state)}) but the push failed (")
    assert line.endswith("It's still in the state dir")
    assert "store state from" in _git(env.state, "log", "-1", "--format=%s")


def test_every_git_call_runs_without_a_prompt_and_network_calls_time_out(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-008 and SC-004. The store runs from a removal hook where nobody is
    at the terminal, and a credential or host-key prompt there hangs with no
    output. A dead network hangs the same way without a timeout."""
    _write(env.there, "wfctl/41-y/a.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push")
    _write(env.state, "wfctl/40-x/verify.json")
    calls = _record(monkeypatch)

    assert _run().outcome == "stored"

    verbs = {_verb(a) for a, _ in calls}
    assert {"add", "commit", "fetch", "rebase", "push"} <= verbs
    for args, kw in _store_calls(calls):
        env_ = kw.get("env")
        assert isinstance(env_, dict), args
        assert env_.get("GIT_TERMINAL_PROMPT") == "0", args
        assert env_.get("GIT_SSH_COMMAND", "").endswith("-o BatchMode=yes"), args
        assert env_.get("LC_ALL") == "C", args
        if _verb(args) in ("fetch", "push"):
            assert kw.get("timeout") == _state_store.NETWORK_TIMEOUT, args


def test_a_remote_that_refuses_access_prints_the_push_failed_line(env: types.SimpleNamespace) -> None:
    """FR-007. Refused access gets the same line as an unreachable remote,
    carrying git's reason, which says which it was."""
    env.remote.chmod(0)
    try:
        _write(env.state, "wfctl/40-x/verify.json")
        result = _run()
    finally:
        env.remote.chmod(0o755)

    assert result.outcome == "push_failed"
    assert "the push failed (" in _lines(result)


def test_a_push_that_times_out_is_a_failed_push(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Research R3. A timeout leaves the commit local, the same as an
    unreachable remote."""
    real = subprocess.run

    def hang(args: list[str], *a: Any, **kw: Any) -> Any:
        if args[:1] == ["git"] and _verb(args) == "push":
            raise subprocess.TimeoutExpired(args, kw.get("timeout") or 0)
        return real(args, *a, **kw)

    _write(env.state, "wfctl/40-x/verify.json")
    monkeypatch.setattr(subprocess, "run", hang)
    result = _run()

    assert result.outcome == "push_failed"
    assert "(timed out after 60s)" in _lines(result)


def test_a_translated_git_still_reads_as_no_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Research R3. The store matches git's English text, so it runs git in
    the C locale whatever the user's locale says."""
    folder = tmp_path / "plain"
    folder.mkdir()
    monkeypatch.setenv("WFCTL_STATE_DIR", str(folder))
    monkeypatch.setenv("LANG", "de_DE.UTF-8")
    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    calls = _record(monkeypatch)

    assert _run().outcome == "not_repo"
    store_calls = _store_calls(calls)
    assert store_calls and all(kw["env"]["LC_ALL"] == "C" for _, kw in store_calls)


def test_a_failure_after_the_commit_is_a_failed_push(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Research R3 failure order. Once the commit exists only the sending
    failed, so "couldn't commit" would send the user looking at the wrong
    step."""
    real = subprocess.run

    def no_url(args: list[str], *a: Any, **kw: Any) -> Any:
        if args[:1] == ["git"] and "get-url" in args:
            return subprocess.CompletedProcess(args, 2, "", "error: No such remote 'origin'\n")
        return real(args, *a, **kw)

    _write(env.state, "wfctl/40-x/verify.json")
    monkeypatch.setattr(subprocess, "run", no_url)
    result = _run()

    assert result.outcome == "push_failed"
    assert "No such remote" in _lines(result)


def test_a_remote_change_to_another_file_is_rebased_and_pushed(env: types.SimpleNamespace) -> None:
    """State-commit-needs-own-repo Consequence 1. The Mac and each codespace
    push to one branch, so the store takes in the other machine's commit and
    keeps the history a straight line."""
    _write(env.there, "wfctl/41-y/a.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push")
    _write(env.state, "wfctl/40-x/verify.json")

    assert _run().outcome == "stored"

    assert _git(env.remote, "rev-list", "--merges", "main").strip() == ""
    files = _git(env.remote, "ls-tree", "-r", "--name-only", "main")
    assert "wfctl/41-y/a.md" in files and "wfctl/40-x/verify.json" in files


def test_two_clones_appending_one_jsonl_keep_both_lines(env: types.SimpleNamespace) -> None:
    """Design.md Key Assumptions. Two machines append to the same event log,
    and `merge=union` has to hold during a rebase or the store conflicts on
    every busy day."""
    log = "wfctl/40-x/events.jsonl"
    (env.there / log).write_text('{"e": 0}\n{"e": "there"}\n')
    _git(env.there, "commit", "-am", "there")
    _git(env.there, "push")
    (env.state / log).write_text('{"e": 0}\n{"e": "here"}\n')

    assert _run().outcome == "stored"

    text = _git(env.remote, "show", f"main:{log}")
    assert '"there"' in text and '"here"' in text


def test_a_conflicting_remote_edit_aborts_the_rebase(env: types.SimpleNamespace) -> None:
    """FR-005. A conflict is undone, the local commit is kept, and the
    repository is left with no rebase in progress for the next run."""
    name = "wfctl/40-x/session-summary.md"
    (env.there / name).write_text("there\n")
    _git(env.there, "commit", "-am", "there")
    _git(env.there, "push")
    remote_head = _git(env.remote, "rev-parse", "main")
    (env.state / name).write_text("here\n")

    result = _run()

    assert result.outcome == "conflict"
    assert result.exit_code == 1
    assert f"origin changed {name} too. The rebase was undone" in _lines(result)
    assert _git(env.remote, "rev-parse", "main") == remote_head
    assert not (env.state / ".git" / "rebase-merge").exists()
    assert (env.state / name).read_text() == "here\n"


def test_a_conflicted_file_name_with_a_space_is_named_whole(env: types.SimpleNamespace) -> None:
    """FR-005. The conflict line names the first conflicted file. The names
    were split on whitespace, so a file called `my notes.md` was named as
    `wfctl/40-x/my`. A code reviewer on #982 noted the read had no test."""
    name = "wfctl/40-x/my notes.md"
    _write(env.state, name, "base\n")
    _git(env.state, "add", "-A")
    _git(env.state, "commit", "-m", "base")
    _git(env.state, "push")
    _git(env.there, "pull", "-q")
    (env.there / name).write_text("there\n")
    _git(env.there, "commit", "-am", "there")
    _git(env.there, "push")
    (env.state / name).write_text("here\n")

    result = _run()

    assert result.outcome == "conflict", _lines(result)
    assert f"origin changed {name} too" in _lines(result)


def test_a_rebase_stopped_for_another_reason_is_aborted(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-005 and plan review PR-002. Another session writing a tracked file
    during the fetch makes git refuse the rebase, which isn't a failed
    commit, since the commit worked."""
    _write(env.there, "wfctl/41-y/a.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push")
    _write(env.state, "wfctl/40-x/verify.json")
    real = subprocess.run

    def write_during_fetch(args: list[str], *a: Any, **kw: Any) -> Any:
        out = real(args, *a, **kw)
        if args[:1] == ["git"] and _verb(args) == "fetch":
            (env.state / "wfctl/40-x/session-summary.md").write_text("mid-write\n")
        return out

    monkeypatch.setattr(subprocess, "run", write_during_fetch)
    result = _run()

    assert result.outcome == "rebase_stopped", _lines(result)
    assert "but the rebase stopped (" in _lines(result)
    assert not (env.state / ".git" / "rebase-merge").exists()


def test_a_lock_taken_partway_through_a_rebase_still_aborts_it(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-005. A rebase replaying two commits can start, then meet another
    process's index lock. The store returned `busy` before it looked for a
    rebase in progress, so the rebase stayed, and every later run stopped at
    `unfinished` while the line said to run it again."""
    _write(env.there, "wfctl/41-y/a.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push")
    _write(env.state, "wfctl/40-x/verify.json")
    folder = env.state / ".git" / "rebase-merge"
    real = subprocess.run
    aborted: list[bool] = []

    def lock_mid_rebase(args: list[str], *a: Any, **kw: Any) -> Any:
        if args[:1] == ["git"] and _verb(args) == "rebase":
            if "--abort" in args:
                aborted.append(True)
                folder.rmdir()
                return subprocess.CompletedProcess(args, 0, "", "")
            folder.mkdir()
            lock = env.state / ".git" / "index.lock"
            return subprocess.CompletedProcess(
                args, 1, "", f"fatal: Unable to create '{lock}': File exists.\n",
            )
        return real(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", lock_mid_rebase)
    result = _run()

    assert aborted, _lines(result)
    assert not folder.exists()
    assert result.outcome == "busy", _lines(result)


def test_a_rebase_another_process_starts_during_the_fetch_is_left_alone(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-004 and FR-005. The check for an unfinished rebase runs before the
    fetch, so another process, such as a sync script pushing the same state
    dir, can start a rebase while the fetch runs. Git then refuses the store's
    rebase, and the store aborted the other process's rebase as if it were its
    own. A code reviewer on #982 found it."""
    _write(env.there, "wfctl/41-y/a.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push")
    _write(env.state, "wfctl/40-x/verify.json")
    folder = env.state / ".git" / "rebase-merge"
    real = subprocess.run
    aborted: list[bool] = []

    def rebase_elsewhere_during_fetch(args: list[str], *a: Any, **kw: Any) -> Any:
        if args[:1] == ["git"] and "--abort" in args:
            aborted.append(True)
        out = real(args, *a, **kw)
        if args[:1] == ["git"] and _verb(args) == "fetch":
            folder.mkdir()
        return out

    monkeypatch.setattr(subprocess, "run", rebase_elsewhere_during_fetch)
    result = _run()

    assert not aborted, _lines(result)
    assert folder.exists()
    assert result.outcome == "unfinished", _lines(result)
    assert "another process started a rebase" in _lines(result)
    assert "nothing was pushed" in _lines(result)


def test_a_rebase_another_process_starts_just_before_the_stores_is_left_alone(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-005. The folder check before the rebase leaves a gap until git runs.
    A rebase another process starts in that gap makes git refuse the store's
    with "already a rebase-merge directory", and that folder isn't the
    store's to abort."""
    _write(env.there, "wfctl/41-y/a.md")
    _git(env.there, "add", "-A")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push")
    _write(env.state, "wfctl/40-x/verify.json")
    folder = env.state / ".git" / "rebase-merge"
    real = subprocess.run
    aborted: list[bool] = []

    def rebase_elsewhere_first(args: list[str], *a: Any, **kw: Any) -> Any:
        if args[:1] == ["git"] and _verb(args) == "rebase":
            if "--abort" in args:
                aborted.append(True)
            else:
                folder.mkdir()
        return real(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", rebase_elsewhere_first)
    result = _run()

    assert not aborted, _lines(result)
    assert folder.exists()
    assert result.outcome == "unfinished", _lines(result)


def test_a_push_beaten_by_another_machine_names_gits_reason_and_the_rebased_commit(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-007. When another machine pushes between the store's fetch and its
    push, git's first line with `push -q` is `To <url>`, so the line said
    "push failed (To /path)" and not why. The sha was read before the rebase,
    so the line also named a commit no longer on the branch. Both were found
    by the code reviewers on #982."""
    for name in ("wfctl/41-y/a.md", "wfctl/41-y/b.md"):
        _write(env.there, name)
    _git(env.there, "add", "wfctl/41-y/a.md")
    _git(env.there, "commit", "-m", "there")
    _git(env.there, "push")
    _write(env.state, "wfctl/40-x/verify.json")
    real = subprocess.run

    def push_from_there_first(args: list[str], *a: Any, **kw: Any) -> Any:
        if args[:3] == ["git", "-C", str(os.path.realpath(env.state))] and _verb(args) == "push":
            _git(env.there, "add", "-A")
            _git(env.there, "commit", "-m", "there again")
            _git(env.there, "push")
        return real(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", push_from_there_first)
    result = _run()

    assert result.outcome == "push_failed", _lines(result)
    assert "[rejected]" in _lines(result)
    assert "(To " not in _lines(result)
    assert f"({_short(env.state)})" in _lines(result)


def test_every_push_url_goes_through_the_remote_guard(
    env: types.SimpleNamespace,
) -> None:
    """FR-011. `git push` sends to every `pushurl` a remote lists, and the
    store checked only the first. A test whose remote also pushed outside
    `tmp_path` would have reached it. The code reviewers on #982 found it."""
    _git(env.state, "remote", "set-url", "--add", "--push", "origin", str(env.remote))
    _git(env.state, "remote", "set-url", "--add", "--push", "origin", "/outside/remote.git")
    _write(env.state, "wfctl/40-x/verify.json")

    with pytest.raises(pytest.fail.Exception):
        _run()


def test_a_failed_abort_tells_the_user_to_run_it(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-005. If the abort itself fails, the line says how to finish it
    rather than claiming the rebase was undone."""
    name = "wfctl/40-x/session-summary.md"
    (env.there / name).write_text("there\n")
    _git(env.there, "commit", "-am", "there")
    _git(env.there, "push")
    (env.state / name).write_text("here\n")
    real = subprocess.run

    def fail_abort(args: list[str], *a: Any, **kw: Any) -> Any:
        if args[:1] == ["git"] and "--abort" in args:
            return subprocess.CompletedProcess(args, 1, "", "error: could not abort\n")
        return real(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", fail_abort)
    result = _run()

    assert result.outcome == "conflict"
    assert f"Run git rebase --abort in {os.path.realpath(env.state)}" in _lines(result)


@pytest.mark.parametrize(
    "marker", ["rebase-merge", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "sequencer"],
)
def test_an_unfinished_rebase_or_merge_is_left_as_found(
    env: types.SimpleNamespace, marker: str,
) -> None:
    """FR-004. A rebase, merge, cherry-pick, or revert someone left open
    belongs to them, and committing on top of it would bury their
    half-finished work. The store checked only for a rebase or a merge until
    a code reviewer on #982 named the other three."""
    path = env.state / ".git" / marker
    if marker.endswith("_HEAD"):
        path.write_text(_git(env.state, "rev-parse", "HEAD"))
    else:
        path.mkdir()
    _write(env.state, "wfctl/40-x/verify.json")
    before = _status(env.state)

    result = _run()

    assert result.outcome == "unfinished"
    assert result.exit_code == 1
    assert _status(env.state) == before


def test_a_conflict_with_no_marker_file_is_left_as_found(env: types.SimpleNamespace) -> None:
    """A conflicting `git stash apply`, or `git pull --rebase --autostash`,
    leaves conflicted files and none of git's marker files. The store staged
    the conflict markers, committed them, and pushed them. A code reviewer on
    #982 found it."""
    name = "wfctl/40-x/session-summary.md"
    (env.state / name).write_text("stashed\n")
    _git(env.state, "stash", "-q")
    (env.state / name).write_text("committed\n")
    _git(env.state, "commit", "-qam", "edit")
    subprocess.run(["git", "-C", str(env.state), "stash", "apply"], capture_output=True)
    before = _status(env.state)
    remote = _git(env.remote, "rev-parse", "main")

    result = _run()

    assert result.outcome == "unfinished", _lines(result)
    assert _status(env.state) == before
    assert _git(env.remote, "rev-parse", "main") == remote


def test_a_detached_head_is_left_as_found(env: types.SimpleNamespace) -> None:
    """FR-004 and clarify Q4. A commit on a detached `HEAD` belongs to no
    branch and has nowhere to push."""
    _git(env.state, "checkout", "-q", "--detach", "HEAD")
    _write(env.state, "wfctl/40-x/verify.json")
    before = _status(env.state)

    result = _run()

    assert result.outcome == "detached"
    assert _status(env.state) == before


def test_a_rejected_commit_prints_gits_message(env: types.SimpleNamespace) -> None:
    """FR-004. A `pre-commit` hook in the state repository can refuse the
    commit, and its message is the only useful thing to show."""
    hook = env.state / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho 'state is frozen' >&2\nexit 1\n")
    hook.chmod(0o755)
    _write(env.state, "wfctl/40-x/verify.json")

    result = _run()

    assert result.outcome == "commit_failed"
    assert "state is frozen" in _lines(result)


def test_a_held_index_lock_prints_the_busy_line(
    env: types.SimpleNamespace,
) -> None:
    """FR-012 and clarify Q1. `sync.sh push` can hold the repository at the
    moment of removal, and git fails the same way on a lock a crashed git
    left behind, so the line says how to clear it."""
    lock = env.state / ".git" / "index.lock"
    lock.write_text("")
    _write(env.state, "wfctl/40-x/verify.json")

    result = _run()

    assert result.outcome == "busy"
    assert result.exit_code == 1
    assert f"If no Git process is running, delete {lock}" in _lines(result)
    assert not (env.state / ".git" / "wfctl-store.lock").exists()


@pytest.mark.parametrize("case", ["no_upstream", "push_failed", "conflict"])
def test_each_failure_with_only_earlier_commits_uses_the_unpushed_form(
    tmp_path: Path, env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch, case: str,
) -> None:
    """FR-004 and plan review PR-001. "committed 0 files" would be false when
    the run committed nothing and an earlier commit is what's unpushed."""
    name = "wfctl/40-x/session-summary.md"
    if case == "no_upstream":
        _git(env.state, "branch", "--unset-upstream")
    if case == "conflict":
        (env.there / name).write_text("there\n")
        _git(env.there, "commit", "-am", "there")
        _git(env.there, "push")
    (env.state / name).write_text("here\n")
    _git(env.state, "commit", "-am", "earlier")
    if case == "push_failed":
        env.remote.rename(tmp_path / "gone.git")

    result = _run()

    assert result.outcome == case
    assert _lines(result).startswith(f"⚠ 1 unpushed commit ({_short(env.state)})")


def test_no_branch_and_no_host_fall_back_in_the_commit_message(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-013. On a detached checkout `resolve_branch` would name a short sha,
    and a hostname lookup can fail on a misconfigured machine."""
    project = git_repo(env.tmp / "project")
    _git(project, "checkout", "-q", "--detach", "HEAD")

    def no_host() -> str:
        raise OSError("no hostname")

    monkeypatch.setattr(_state_store.socket, "gethostname", no_host)
    _write(env.state, "wfctl/40-x/verify.json")

    assert _run(repo_root=project, branch="40-x").outcome == "stored"
    assert _git(env.state, "log", "-1", "--format=%s").strip() == "store state from unknown host (no branch)"


# The test guards --------------------------------------------------------------


def test_a_state_repo_outside_tmp_path_fails_the_test_before_any_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-011. A test that forgot to pin the state dir would run `git add -A`
    in the developer's real state repository before any remote is asked."""
    outside = Path(tempfile.mkdtemp())
    try:
        state = git_repo(outside / "state")
        monkeypatch.setenv("WFCTL_STATE_DIR", str(state))
        _write(state, "a.md")
        with pytest.raises(pytest.fail.Exception):
            _run()
        assert _git(state, "log", "--oneline").count("\n") == 1
    finally:
        subprocess.run(["rm", "-rf", str(outside)], check=False)


@pytest.mark.real_state_repo
def test_the_real_repo_check_lets_every_folder_through() -> None:
    """Outside the suite the store commits in the user's own state
    repository. A check left in the shipped code would refuse every real
    store. The code reviewers on #982 noted that the marker was registered
    and no test used it."""
    assert _state_store.check_repo(str(Path.home() / ".local" / "state" / "wfctl")) is None


def test_a_remote_outside_tmp_path_fails_through_the_remote_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-011. The state store asks `_spec_store.check_remote`, so conftest's
    one patch covers both stores."""
    outside = Path(tempfile.mkdtemp())
    try:
        remote = outside / "remote.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(remote)], check=True, capture_output=True)
        state = _clone(remote, tmp_path / "state")
        monkeypatch.setenv("WFCTL_STATE_DIR", str(state))
        _write(state, "a.md")
        with pytest.raises(pytest.fail.Exception):
            _run()
        assert _git(remote, "rev-list", "--all").strip() == ""
    finally:
        subprocess.run(["rm", "-rf", str(outside)], check=False)


# The command -------------------------------------------------------------------


def test_store_is_listed_under_store_help() -> None:
    """FR-001. The command sits beside `store specs` and `store reviews`,
    where the removal hook's warning sends the user."""
    listed = runner.invoke(app, ["store", "--help"])
    assert listed.exit_code == 0
    assert "state" in listed.output
    assert runner.invoke(app, ["store", "state", "--help"]).exit_code == 0


def test_store_state_prints_the_line_and_exits_with_its_code(
    env: types.SimpleNamespace,
) -> None:
    """FR-004. The command prints the same line the hook would, and a failed
    push exits 1 so a script can tell."""
    env.remote.rename(env.tmp / "gone.git")
    _write(env.state, "wfctl/40-x/verify.json")

    result = runner.invoke(app, ["store", "state"])

    assert result.exit_code == 1
    assert "but the push failed (" in result.output


# An unfixed security finding (`private-findings-stay-local`) ------------------


def test_a_private_file_outside_the_state_repository_never_reaches_the_upstream(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """I1, I2 and L3. A state repository's upstream can be public, and the
    store pushes every file in it, so an unfixed security finding kept in the
    state dir was published by the next backup (PR #1174). The private file
    sits outside the repository, one per branch, and the handoff beside it is
    still stored."""
    xdg = env.tmp / "xdg"
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg))
    _write(xdg, "wfctl-private/wfctl/40-x/security-findings.md", "the exploit\n")
    _write(xdg, "wfctl-private/wfctl/41-y/security-findings.md", "another\n")
    _write(env.state, "wfctl/40-x/session-summary.md", "pointer only\n")

    result = _run()

    assert result.outcome == "stored", _lines(result)
    assert result.files == 1
    history = _git(env.remote, "log", "--all", "-p", "--format=")
    assert "the exploit" not in history and "another" not in history
    assert (xdg / "wfctl-private/wfctl/40-x/security-findings.md").read_text() == "the exploit\n"


def test_a_state_folder_named_private_is_stored(env: types.SimpleNamespace) -> None:
    """L2. The first version left every folder named `private` out of the
    store, so a project or a branch with that name silently wasn't backed up,
    and one tracked match stopped every project's store (code run 009)."""
    _write(env.state, "private/40-x/session-summary.md", "a project named private\n")
    _git(env.state, "add", "-A")
    _git(env.state, "commit", "-q", "-m", "an earlier store")
    _write(env.state, "private/40-x/session-summary.md", "changed\n")
    _write(env.state, "wfctl/private/session-summary.md", "a branch named private\n")

    result = _run()

    assert result.outcome == "stored", _lines(result)
    pushed = _git(env.remote, "ls-tree", "-r", "--name-only", "main")
    assert "private/40-x/session-summary.md" in pushed
    assert "wfctl/private/session-summary.md" in pushed
    assert _git(env.remote, "show", "main:private/40-x/session-summary.md") == "changed\n"


def test_a_state_dir_pinned_above_the_private_folders_refuses_the_whole_store(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """I3. If `WFCTL_STATE_DIR` pins the state repository to `$XDG_STATE_HOME`,
    the private folders sit inside it and the next store would push them. So
    the store commits and pushes nothing, whether or not a private file exists
    yet, and says which folder is in the way."""
    monkeypatch.setenv("XDG_STATE_HOME", str(env.state))
    _write(env.state, "wfctl/40-x/session-summary.md", "changed\n")
    remote_before = _git(env.remote, "rev-parse", "main")
    local_before = _status(env.state)

    result = _run()

    assert result.outcome == "private_inside", _lines(result)
    assert result.exit_code == 1
    assert _git(env.remote, "rev-parse", "main") == remote_before
    assert _status(env.state) == local_before
    line = _lines(result)
    assert str(env.state / "wfctl-private") in line
    assert "WFCTL_STATE_DIR" in line


def test_a_private_folder_linked_into_the_state_repository_refuses_the_whole_store(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """I4. A link from the private folders into the state repository puts
    every finding written there into the next commit, so the store compares
    the folders' real location, not the path it was given."""
    xdg = env.tmp / "xdg"
    xdg.mkdir()
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg))
    (env.state / "kept").mkdir()
    (xdg / "wfctl-private").symlink_to(env.state / "kept")
    _write(xdg, "wfctl-private/wfctl/40-x/security-findings.md", "the exploit\n")

    result = _run()

    assert result.outcome == "private_inside", _lines(result)
    assert "the exploit" not in _git(env.remote, "log", "--all", "-p", "--format=")


def test_a_state_dir_pinned_inside_the_private_folders_refuses_the_whole_store(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """I3. A pin to a project's private folder makes the state repository hold
    every branch's findings for that project, and the check that looked only
    for the private root inside the repository let it through (security run
    010, s1)."""
    xdg = env.tmp / "xdg"
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg))
    inside = xdg / "wfctl-private" / "wfctl"
    inside.parent.mkdir(parents=True)
    env.state.rename(inside)
    monkeypatch.setenv("WFCTL_STATE_DIR", str(inside))
    _write(inside, "40-x/security-findings.md", "the exploit\n")

    result = _run()

    assert result.outcome == "private_inside", _lines(result)
    assert "the exploit" not in _git(env.remote, "log", "--all", "-p", "--format=")


@pytest.mark.parametrize("link", [
    "wfctl-private/wfctl",
    "wfctl-private/wfctl/40-x",
    "wfctl-private/wfctl/40-x/security-findings.md",
])
def test_a_link_below_the_private_root_into_the_state_repository_refuses_the_whole_store(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch, link: str,
) -> None:
    """I4. `private_dir` follows a link at the project or branch level, so the
    agent writes the finding into the state repository while the private root
    itself sits outside it. The check resolved only the root, and the next
    store pushed the file (security run 010, s1, s2, and s3)."""
    xdg = env.tmp / "xdg"
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg))
    target = env.state / "kept"
    (xdg / link).parent.mkdir(parents=True, exist_ok=True)
    if link.endswith(".md"):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("the exploit\n")
    else:
        target.mkdir()
        _write(target, "40-x/security-findings.md" if link.endswith("wfctl") else "security-findings.md",
               "the exploit\n")
    (xdg / link).symlink_to(target)

    result = _run()

    assert result.outcome == "private_inside", _lines(result)
    assert "the exploit" not in _git(env.remote, "log", "--all", "-p", "--format=")


def test_a_link_below_the_private_root_that_points_elsewhere_is_let_through(
    env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L3. A user can keep the private folders on another disk through a
    link, and only a link into the state repository puts a finding where the
    store pushes it."""
    xdg = env.tmp / "xdg"
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg))
    elsewhere = env.tmp / "other-disk"
    _write(elsewhere, "security-findings.md", "the exploit\n")
    (xdg / "wfctl-private" / "wfctl").mkdir(parents=True)
    (xdg / "wfctl-private" / "wfctl" / "40-x").symlink_to(elsewhere)
    _write(env.state, "wfctl/40-x/session-summary.md", "pointer only\n")

    result = _run()

    assert result.outcome == "stored", _lines(result)
