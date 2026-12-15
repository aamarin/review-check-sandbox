"""A project, its state repository, and a run of the store, for the tests of what
the store sends (#1175).

The state repository is at `$XDG_STATE_HOME/wfctl`, where wfctl looks with
nothing pinned, with a bare upstream. Every remote is a folder under the test's
`tmp_path`.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from tests.conftest import init_git
from tests.test_review import commit, git, push_to_main, report, review_repo
from wfctl.cli import app
from wfctl.core import private_dir
from wfctl.session import Visibility, report_line, store_state

BRANCH = "637-x"
PROJECT = "work"
OLD = f"{PROJECT}/{BRANCH}/reviews/security/runs/001/s1.md"
PRIVATE = Visibility(True)
PUBLIC = Visibility(False, "the repository is public")


def run(*args: str) -> Result:
    return CliRunner().invoke(app, list(args))


@dataclass(frozen=True)
class Stored:
    lines: list[str]
    code: int

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


@dataclass
class Env:
    tmp: Path
    repo: Path
    state: Path  # the state repository
    remote: Path  # its upstream
    asked: list[str] = field(default_factory=list)

    # --- the project -----------------------------------------------------------

    @property
    def branch_state(self) -> Path:
        return self.state / PROJECT / BRANCH

    @property
    def private(self) -> Path:
        return private_dir(self.repo, BRANCH)

    @property
    def asked_github(self) -> bool:
        return (self.tmp / "gh-called").exists()

    def sync(self, value: object = True) -> None:
        """Set `sync_security_findings` on the trunk."""
        push_to_main(self.tmp, self.repo, "wfctl.json",
                     json.dumps({"sync_security_findings": value}))

    def handoff(self, text: str = "handoff\n") -> str:
        """Write something that always syncs, and return its path in the repository."""
        self.write(f"{PROJECT}/{BRANCH}/session-summary.md", text)
        return f"{PROJECT}/{BRANCH}/session-summary.md"

    def review(self, group: str = "security") -> Path:
        """Run one complete review, and return the folder its reports are in."""
        started = run("review", "start", group)
        assert started.exit_code == 0, started.output
        line = next(x for x in started.output.splitlines() if x.startswith("reports: "))
        folder = Path(line.removeprefix("reports: "))
        for n in (1, 2, 3):
            (folder / f"{group[0]}{n}.md").write_text(report(git(self.repo, "rev-parse", "HEAD")))
        checked = run("review", "check", group)
        assert checked.exit_code == 0, checked.output
        return folder

    def new_review(self, name: str = "more") -> Path:
        """Another complete run, on a new commit."""
        commit(self.repo, name)
        return self.review()

    # --- the state repository ----------------------------------------------------

    def write(self, path: str, text: str = "x\n") -> Path:
        full = self.state / path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(text)
        return full

    def committed(self, *paths: str, text: str = "a finding\n") -> str:
        """Commit `paths` as an earlier wfctl would, and return the commit."""
        for path in paths:
            self.write(path, text)
            git(self.state, "add", "-f", path)
        git(self.state, "commit", "-q", "-m", "store state")
        return self.head

    def push(self) -> None:
        git(self.state, "push", "-q", "origin", "main")

    @property
    def head(self) -> str:
        return git(self.state, "rev-parse", "refs/heads/main")

    def bare(self, name: str) -> Path:
        path = self.tmp / name
        path.parent.mkdir(exist_ok=True)
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(path)], check=True)
        return path

    def recreate_remote(self) -> None:
        """Replace the upstream with an empty repository at the same address."""
        shutil.rmtree(self.remote)
        self.bare(self.remote.name)

    @contextmanager
    def elsewhere(self, remote: Path | None = None) -> Iterator[Path]:
        """Another machine's clone, whose commits are pushed on the way out."""
        other = self.tmp / f"machine-{len(list(self.tmp.glob('machine-*')))}"
        subprocess.run(["git", "clone", "-q", str(remote or self.remote), str(other)], check=True)
        for key, val in (("user.email", "test@test.com"), ("user.name", "Test")):
            git(other, "config", key, val)
        yield other
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "from another machine")
        git(other, "push", "-q", "--force", "origin", "HEAD:main")

    # --- a store --------------------------------------------------------------------

    def lookup(self, answer: Visibility | Callable[[str], Visibility]) -> Callable[[str], Visibility]:
        def ask(address: str) -> Visibility:
            self.asked.append(address)
            return answer(address) if callable(answer) else answer
        return ask

    def store(
        self, answer: Visibility | Callable[[str], Visibility] = PRIVATE, *, wrapper: str = "",
    ) -> Stored:
        """Run the store in this process, with `answer` in place of GitHub's.

        `wrapper` is shell that runs before each of the store's git calls, with
        the call in `$*` and the real git in `$REAL`.
        """
        with self.wrapped(wrapper):
            result = store_state(self.repo, BRANCH, self.lookup(answer))
        return Stored(report_line(result), result.exit_code)

    @contextmanager
    def wrapped(self, body: str) -> Iterator[None]:
        with pytest.MonkeyPatch.context() as patched:
            if body:
                real = shutil.which("git")
                folder = self.tmp / "wrapped"
                folder.mkdir(exist_ok=True)
                (folder / "git").write_text(f'#!/bin/sh\nREAL="{real}"\n{body}\nexec "$REAL" "$@"\n')
                (folder / "git").chmod(0o755)
                patched.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
            yield

    def killed_store(self, when: str) -> None:
        """Run the store in its own process, and kill it as it makes the git
        call that `when`, a shell pattern, matches."""
        with self.wrapped(f'case " $* " in {when}) kill -9 $PPID; exit 1;; esac'):
            done = subprocess.run(
                [sys.executable, "-c", "from wfctl.cli import app; app(['store', 'state'])"],
                cwd=self.repo, capture_output=True, text=True,
            )
        assert done.returncode == -9, done.stdout + done.stderr


def make_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    repo = review_repo(tmp_path, monkeypatch)
    commit(repo, "change")
    remote = tmp_path / "state-remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    state = init_git(tmp_path / "xdg" / "wfctl")
    (state / "README.md").write_text("state\n")
    git(state, "add", "-A")
    git(state, "commit", "-q", "-m", "init")
    git(state, "remote", "add", "origin", str(remote))
    git(state, "push", "-q", "-u", "origin", "main")
    # Fails, so a store that did ask would also keep the reports local.
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir()
    gh.write_text(f"#!/bin/sh\ntouch '{tmp_path}/gh-called'\nexit 1\n")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{gh.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.chdir(repo)
    return Env(tmp_path, repo, state, remote)


def another_project(env: Env, monkeypatch: pytest.MonkeyPatch, name: str = "other") -> Env:
    """A second project on this machine, whose checkout's folder is `name`. It
    uses the same state repository, and the test is left in its checkout."""
    home = os.environ["XDG_STATE_HOME"]
    tmp = env.tmp / f"home-of-{name}-{len(list(env.tmp.glob('home-of-*')))}"
    tmp.mkdir()
    repo = review_repo(tmp, monkeypatch)
    repo = repo.rename(tmp / name)
    monkeypatch.setenv("XDG_STATE_HOME", home)
    monkeypatch.chdir(repo)
    commit(repo, "change")
    return Env(tmp, repo, env.state, env.remote)


def sent(number: int = 1, *, project: str = PROJECT, branch: str = BRANCH) -> set[str]:
    """The paths `Env.review`'s reports have in the state repository."""
    return {f"{project}/{branch}/reviews/security/runs/{number:03d}/s{n}.md" for n in (1, 2, 3)}


def files_at(repository: Path) -> set[str]:
    """Every file on `main` in a bare repository, or none when it has no branch."""
    if not git(repository, "for-each-ref", "refs/heads/main"):
        return set()
    return set(git(repository, "ls-tree", "-r", "--name-only", "main").splitlines())


def tip(repository: Path) -> str:
    return git(repository, "for-each-ref", "--format=%(objectname)", "refs/heads/main")
