"""The private folder, where wfctl keeps files that must not sync (#1121, #1175).

A bundle of discarded review commits can hold a credential someone removed, so
these tests check the folder the file goes in, with real repositories above it.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from tests.test_archive_unsaved import make_repo
from wfctl.core import PrivateFolderRefused, open_private_folder, private_dir, private_root

BUNDLE = "kept-review-heads/heads.bundle"


def _git(folder: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@t", *args],
        cwd=folder, check=True, capture_output=True, text=True,
    ).stdout


def _init(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    _git(folder, "init", "-q")
    return folder


def _tree(*folders: Path) -> set[str]:
    """Every path below `folders`, outside Git's own folders."""
    return {
        str(p) for folder in folders if folder.exists()
        for p in folder.rglob("*") if ".git" not in p.relative_to(folder).parts
    }


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder above `XDG_STATE_HOME`, as `$HOME` is."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "xdg"))
    return home


@pytest.fixture
def folder(home: Path) -> Path:
    """The folder a bundle goes in, which doesn't exist yet."""
    return private_root() / "api" / "40-feature" / "kept-review-heads"


def _tracked(home: Path, folder: Path) -> None:
    """Make `home` a repository that tracks a bundle in `folder`, and delete
    the folder, so a refusal that creates it again is visible."""
    _init(home)
    folder.mkdir(parents=True)
    (folder / "heads.bundle").write_text("an earlier bundle\n")
    _git(home, "add", "-f", str(folder / "heads.bundle"))
    shutil.rmtree(private_root())


def test_working_out_the_path_creates_nothing(home: Path, tmp_path: Path) -> None:
    """The worktree guard reads this folder on every `gh pr create`, and a
    reader that created it would leave one behind for every branch (C61)."""
    repo = make_repo(tmp_path)
    expected = home / "xdg" / "wfctl-private" / "main" / repo.branch

    assert private_dir(repo.worktree, repo.branch) == expected
    assert _tree(home) == set()

    expected.mkdir(parents=True)
    (expected / "kept").write_text("x\n")
    before = _tree(home)
    assert private_dir(repo.worktree, repo.branch) == expected
    assert _tree(home) == before


def test_a_repository_only_git_dir_names_keeps_its_folder(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Some people keep their dotfiles in a repository with no `.git` in the
    folder, and set `GIT_DIR` to find it. Ignoring the variable there would
    give the project another name, and its saved state would look lost."""
    _init(tmp_path / "dotfiles")
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "dotfiles" / ".git"))

    assert private_dir(work, "main") == home / "xdg" / "wfctl-private" / "dotfiles" / "main"


def test_the_first_write_under_a_home_repository_is_accepted(
    home: Path, folder: Path, tmp_path: Path,
) -> None:
    """Many people keep `$HOME` in Git. If the check ran before the ignore file
    existed, the first bundle on each of those machines would be refused (C62)."""
    _init(home)

    open_private_folder(folder, tmp_path / "state", timeout=10)
    (folder / "heads.bundle").write_text("commits\n")

    assert _git(home, "status", "--porcelain", "--untracked-files=all") == ""


def test_a_second_spelling_of_the_state_repository_is_refused(
    home: Path, folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On a disk that ignores case, as macOS has by default, `HOME/XDG` and
    `home/xdg` are one folder, and resolving a path keeps the case it was given.
    This disk tells them apart, so the comparison stands in for one that doesn't."""
    (home / "xdg").mkdir()
    state = tmp_path / "HOME" / "XDG"
    state.mkdir(parents=True)
    monkeypatch.setattr(
        os.path, "samefile", lambda a, b: str(a).casefold() == str(b).casefold())
    before = _tree(tmp_path)

    with pytest.raises(PrivateFolderRefused) as refused:
        open_private_folder(folder, state, timeout=10)

    assert refused.value.code == "inside-state-repo"
    assert _tree(tmp_path) == before

    open_private_folder(folder, tmp_path / "HOME" / "elsewhere", timeout=10)
    assert folder.is_dir()


@pytest.mark.parametrize(("setup", "code"), [
    ("linked into the state repository", "inside-state-repo"),
    ("already tracked", "not-ignored"),
    ("broken repository", "git-failed"),
])
def test_a_refusal_leaves_no_folder_behind(
    setup: str, code: str, home: Path, folder: Path, tmp_path: Path,
) -> None:
    """A refusal that had already created the folder, or written the ignore
    file through a link, would leave files in the repository it protects (C62)."""
    state = _init(tmp_path / "state")
    if setup == "linked into the state repository":
        (home / "xdg").mkdir()
        (state / "elsewhere").mkdir()
        private_root().symlink_to(state / "elsewhere")
    else:
        _tracked(home, folder)
    if setup == "broken repository":
        (home / ".git" / "HEAD").write_text("not a ref\n")
    before = _tree(state)

    with pytest.raises(PrivateFolderRefused) as refused:
        open_private_folder(folder, state, timeout=10)

    assert refused.value.code == code
    assert not folder.exists()
    assert _tree(state) == before


@pytest.mark.parametrize("inherited", ["index", "dir and work tree"])
def test_an_inherited_git_variable_never_turns_a_refusal_into_a_yes(
    inherited: str, home: Path, folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Git hook exports these variables. With either one set, the check asked
    another clone about the file and passed, and Git then committed it (C66)."""
    _tracked(home, folder)
    other = _init(tmp_path / "other")
    (other / "a").write_text("a\n")
    _git(other, "add", "a")
    if inherited == "index":
        monkeypatch.setenv("GIT_INDEX_FILE", str(other / ".git" / "index"))
    else:
        monkeypatch.setenv("GIT_DIR", str(other / ".git"))
        monkeypatch.setenv("GIT_WORK_TREE", str(home))

    with pytest.raises(PrivateFolderRefused) as refused:
        open_private_folder(folder, tmp_path / "state", timeout=10)

    assert refused.value.code == "not-ignored"


def test_a_stalled_git_call_is_refused_at_the_callers_limit(
    home: Path, folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Git can hang on a network mount, and a worktree removal is waiting. The
    home folder ignores the file, so only the time limit can refuse it (C66)."""
    _init(home)
    open_private_folder(folder, tmp_path / "state", timeout=10)
    slow = tmp_path / "bin" / "git"
    slow.parent.mkdir()
    slow.write_text("#!/bin/sh\nexec sleep 20\n")
    slow.chmod(0o755)
    monkeypatch.setenv("PATH", f"{slow.parent}{os.pathsep}{os.environ['PATH']}")

    started = time.monotonic()
    with pytest.raises(PrivateFolderRefused) as refused:
        open_private_folder(folder, tmp_path / "state", timeout=0.2)

    assert refused.value.code == "timed-out"
    assert time.monotonic() - started < 10
