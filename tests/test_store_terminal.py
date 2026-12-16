"""What reaches the user's terminal and the network while the store runs (#1175).

wfctl answers for what it prints, for the addresses it contacts, and for Ctrl-C.
A login helper, ssh, or a hook is the user's own program, so it keeps the
terminal. The record accepts that it can write an address there
(`review-report-single-destination`, I16).

The tests that record every call list no exceptions, so a call added later is
covered without anyone remembering to add it.
"""
from __future__ import annotations

import http.server
import os
import pty
import shutil
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from tests.state_repo import OLD, PRIVATE, PUBLIC, Env, files_at, make_env
from tests.test_review import git, push_to_main
from wfctl import _review
from wfctl.cli import app
from wfctl.session._release import github_visibility

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

SECRET = "qzkvwjx2"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    return make_env(tmp_path, monkeypatch)


class Server:
    """A remote on this machine that asks for a login and counts its visitors."""

    def __init__(self) -> None:
        self.visits = visits = []  # type: list[str]

        class Ask(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                visits.append(self.path)
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="x"')
                self.end_headers()

            def log_message(self, *args: object) -> None:
                pass

        self.http = http.server.HTTPServer(("127.0.0.1", 0), Ask)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    @property
    def address(self) -> str:
        return f"http://{SECRET}@127.0.0.1:{self.http.server_port}/o/r.git"


@pytest.fixture
def server() -> Iterator[Server]:
    found = Server()
    yield found
    found.http.shutdown()
    found.http.server_close()


def on_a_terminal(act: Callable[[], object]) -> str:
    """Run `act` in a process with a terminal of its own, and return all that
    reached that terminal."""
    pid, fd = pty.fork()
    if pid == 0:
        code = 1
        try:
            act()
            code = 0
        except BaseException:
            traceback.print_exc()
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(code)
    seen = b""
    while True:
        try:
            some = os.read(fd, 4096)
        except OSError:
            break
        if not some:
            break
        seen += some
    os.close(fd)
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0, seen
    return seen.decode(errors="replace")


@pytest.fixture(params=["git asks", "password program", "login helper"])
def asks(request: pytest.FixtureRequest, env: Env, monkeypatch: pytest.MonkeyPatch) -> str:
    """Each way git has of asking for a login. Turning off git's own question
    leaves the other two."""
    if request.param == "password program":
        program = env.tmp / "askpass"
        program.write_text('#!/bin/sh\necho "$1" > /dev/tty\n')
        program.chmod(0o755)
        monkeypatch.setenv("GIT_ASKPASS", str(program))
    if request.param == "login helper":
        for repository in (env.repo, env.state):
            git(repository, "config", "credential.helper", "!f() { cat > /dev/tty; }; f")
    return str(request.param)


def lacks(repository: Path, held_id: str, address: str) -> None:
    """Make `repository` a partial clone of `address` that lacks one object."""
    held = Path(git(repository, "rev-parse", "--path-format=absolute", "--git-common-dir"),
                "objects", held_id[:2], held_id[2:])
    held.unlink()
    for key, value in (
        ("core.repositoryformatversion", "1"), ("extensions.partialClone", "origin"),
        ("remote.origin.promisor", "true"), ("remote.origin.url", address),
    ):
        git(repository, "config", key, value)


@pytest.fixture(params=[False, True], ids=["sync off", "sync on"])
def unread_trunk(request: pytest.FixtureRequest, env: Env, server: Server) -> Env:
    """A project whose trunk's `wfctl.json` git would have to download."""
    env.sync(request.param)
    env.review()
    env.handoff()
    lacks(env.repo, git(env.repo, "rev-parse", "refs/remotes/origin/main:wfctl.json"),
          server.address)
    return env


# --- the terminal ---------------------------------------------------------------------


def test_reading_the_trunk_contacts_nothing(
    unread_trunk: Env, server: Server, asks: str,
) -> None:
    """The store reads its setting from the trunk, and in a partial clone that
    read downloaded the file and asked for a login on the terminal (C94)."""
    seen = on_a_terminal(lambda: unread_trunk.store(PRIVATE))

    assert SECRET not in seen and "127.0.0.1" not in seen
    assert server.visits == []


def test_a_trunk_git_hasnt_downloaded_names_the_command_that_does(unread_trunk: Env) -> None:
    """The reports stay, and the user can get the file themselves (C94)."""
    stored = unread_trunk.store(PRIVATE)

    assert ("this clone hasn't downloaded the trunk's wfctl.json, and wfctl doesn't download it "
            "here, so run `git show refs/remotes/origin/main:wfctl.json`") in stored.text
    assert SECRET not in stored.text


@pytest.mark.parametrize("missing", ["", "^{tree}", ":wfctl.json"], ids=["commit", "tree", "file"])
@pytest.mark.parametrize("detached", [False, True], ids=["on a branch", "detached"])
def test_no_missing_object_makes_a_trunk_read_contact_anything(
    env: Env, server: Server, asks: str, missing: str, detached: bool,
) -> None:
    """Git downloads whichever part of the trunk the clone lacks. A check that
    the branch exists did it for the commit, after only the calls that read the
    file were kept off the network (C94)."""
    env.sync()
    lost = git(env.repo, "rev-parse", f"refs/remotes/origin/main{missing}")
    if detached:
        git(env.repo, "checkout", "-q", "--detach")
    lacks(env.repo, lost, server.address)

    for setting in (_review.FILE_FINDINGS, _review.SYNC_FINDINGS):
        assert on_a_terminal(lambda: _review.trunk_allows(env.repo, setting, 5)) == ""
        assert not _review.trunk_allows(env.repo, setting, 5).allowed
    assert server.visits == []


def test_every_trunk_read_is_offline(env: Env) -> None:
    """C94, for a call that no missing object above happens to reach."""
    env.sync()
    log = env.tmp / "calls"

    with env.wrapped(f'echo "${{GIT_ALLOW_PROTOCOL-any}}|$*" >> {log}'):
        assert _review.trunk_allows(env.repo, _review.SYNC_FINDINGS, 5).allowed

    calls = log.read_text().splitlines()
    assert calls and [call for call in calls if not call.startswith("|")] == []


def test_only_the_stores_own_fetch_and_push_can_use_the_network(env: Env) -> None:
    """Git can download a file in the middle of any other call, and no call lets
    it ask for a login (C94 to C96)."""
    env.sync()
    env.review()
    env.handoff()
    with env.elsewhere() as other:
        (other / "theirs.txt").write_text("x\n")
    log = env.tmp / "calls"

    stored = env.store(PRIVATE, wrapper=(
        f'echo "${{GIT_TERMINAL_PROMPT-on}}|${{GIT_ALLOW_PROTOCOL-any}}|$*" >> {log}'))

    assert stored.code == 0, stored.text
    calls = [line.split("|", 2) for line in log.read_text().splitlines()]
    assert [call for call in calls if call[0] != "0"] == []
    online = [args.removeprefix(f"-C {env.state} ").split() for _, protocols, args in calls
              if protocols]
    assert {args[0] for args in online} == {"ls-remote", "fetch", "push"}
    for args in online:
        assert any(a.startswith("wfctl-") for a in args), args
        assert args[0] == "ls-remote" or "--no-recurse-submodules" in args, args


@pytest.mark.real_remote
def test_git_doesnt_ask_for_a_login_on_the_terminal(env: Env, server: Server) -> None:
    """Git's question holds the remote's address (C95)."""
    git(env.state, "config", "remote.origin.url", server.address)
    env.handoff()

    seen = on_a_terminal(lambda: env.store())

    assert server.visits
    assert seen == ""


def test_a_hook_can_still_use_the_terminal(env: Env) -> None:
    """A signing key or a hook can have to ask the user something. The cost is
    that it can also write an address there, which the record accepts (C95)."""
    hook = env.state / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho 'sign this?' > /dev/tty\n")
    hook.chmod(0o755)
    env.handoff()

    assert "sign this?" in on_a_terminal(lambda: env.store())


# --- an address the store hasn't checked ------------------------------------------------


@pytest.mark.real_remote
@pytest.mark.parametrize(("key", "value"), [
    ("extensions.partialClone", "origin"), ("remote.origin.promisor", "true"),
    ("remote.other.partialclonefilter", "blob:none"),
])
def test_a_partial_state_repository_is_refused(
    env: Env, server: Server, key: str, value: str,
) -> None:
    """Git downloads a file such a repository lacks, from the address in the
    config, in the middle of any call (C96)."""
    git(env.state, "config", "core.repositoryformatversion", "1")
    git(env.state, "config", key, value)
    git(env.state, "config", "remote.origin.url", server.address)
    env.handoff()
    before = env.head

    stored = env.store()

    assert stored.code == 1 and "is a partial clone" in stored.lines[0], stored.text
    assert server.visits == [] and env.head == before


def test_the_steps_the_refusal_names_make_the_repository_usable(env: Env) -> None:
    """Otherwise the user's state stays unsaved with no way out (C96)."""
    env.committed("notes.txt", text="one\n")
    env.committed("notes.txt", text="two\n")
    env.push()
    git(env.remote, "config", "uploadpack.allowFilter", "true")
    shutil.rmtree(env.state)
    subprocess.run(
        ["git", "clone", "-q", "--filter=blob:none", f"file://{env.remote}", str(env.state)],
        check=True)
    for key, value in (("user.email", "test@test.com"), ("user.name", "Test")):
        git(env.state, "config", key, value)
    env.handoff()
    refused = env.store()
    for step in ("git fetch --refetch --no-filter", "git config --get-regexp 'promisor|partialclone'"):
        assert f"`{step}`" in refused.text

    git(env.state, "fetch", "-q", "--refetch", "--no-filter")
    for line in git(env.state, "config", "--get-regexp", "promisor|partialclone").splitlines():
        git(env.state, "config", "--unset", line.split()[0])

    assert env.store().code == 0
    git(env.state, "-c", "protocol.allow=never", "fsck", "--full")


@pytest.fixture
def submodule(env: Env) -> Path:
    """A submodule of the state repository, and the repository it's pushed to."""
    source = env.bare("submodule.git")
    with env.elsewhere(source) as other:
        (other / "notes.txt").write_text("x\n")
    git(env.state, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "old")
    git(env.state, "commit", "-q", "-m", "add a submodule")
    env.push()
    for key, value in (("user.email", "test@test.com"), ("user.name", "Test")):
        git(env.state / "old", "config", key, value)
    return source


@pytest.mark.parametrize("setting", ["submodule.recurse=true", "push.recurseSubmodules=on-demand"])
def test_a_push_sends_nothing_from_a_submodule(env: Env, submodule: Path, setting: str) -> None:
    """Git can push a submodule's commits first, to the submodule's own remote.
    The store's checks don't look inside one, so a report there went out with
    sync off (C99)."""
    report = "reviews/security/runs/001/s1.md"
    inside = env.state / "old"
    (inside / report).parent.mkdir(parents=True)
    (inside / report).write_text("a finding\n")
    git(inside, "add", "-A")
    git(inside, "commit", "-q", "-m", "a report")
    git(env.state, "config", *setting.split("="))

    stored = env.store(PUBLIC)

    assert stored.code == 0, stored.text
    assert report not in files_at(submodule)


@pytest.mark.real_remote
def test_a_fetch_doesnt_contact_a_submodules_remote(
    env: Env, server: Server, submodule: Path,
) -> None:
    """Git does this by default when the fetched commits move the submodule (C99)."""
    with env.elsewhere(submodule) as other:
        (other / "notes.txt").write_text("y\n")
    moved = git(submodule, "rev-parse", "main")
    other = env.tmp / "another-machine"
    subprocess.run(["git", "clone", "-q", str(env.remote), str(other)], check=True)
    git(other, "update-index", "--cacheinfo", f"160000,{moved},old")
    git(other, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "move it")
    git(other, "push", "-q", "origin", "main")
    git(env.state / "old", "config", "remote.origin.url", server.address)
    env.handoff()

    stored = env.store()

    assert server.visits == [], stored.text


@pytest.mark.real_remote
@pytest.mark.parametrize("missing", ["HEAD", "HEAD^{tree}"], ids=["commit", "tree"])
def test_a_submodule_that_lacks_a_file_contacts_nothing(
    env: Env, server: Server, submodule: Path, missing: str,
) -> None:
    """`git add` looks inside a submodule, and a partial clone there downloads
    what it lacks from its own remote (C99)."""
    inside = env.state / "old"
    lacks(inside, git(inside, "rev-parse", missing), server.address)
    env.handoff()

    stored = env.store()

    assert server.visits == []
    assert "check the state repository's hooks and submodules" in stored.text


@pytest.mark.parametrize("allowed", [None, "file"])
def test_the_stores_own_calls_keep_the_users_protocols(
    env: Env, monkeypatch: pytest.MonkeyPatch, allowed: str | None,
) -> None:
    """The user can limit git to some protocols, and the store's offline setting
    uses the same variable. A commit hook sees the store's, and a push hook the
    user's (C96)."""
    monkeypatch.delenv("GIT_ALLOW_PROTOCOL", raising=False)
    if allowed:
        monkeypatch.setenv("GIT_ALLOW_PROTOCOL", allowed)
    for name in ("post-commit", "pre-push"):
        hook = env.state / ".git" / "hooks" / name
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f'#!/bin/sh\necho "${{GIT_ALLOW_PROTOCOL-unset}}" > "{env.tmp}/{name}"\n')
        hook.chmod(0o755)
    env.handoff()

    assert env.store().code == 0
    assert (env.tmp / "post-commit").read_text() == "\n"
    assert (env.tmp / "pre-push").read_text() == f"{allowed or 'unset'}\n"
    assert os.environ.get("GIT_ALLOW_PROTOCOL") == allowed


# --- Ctrl-C -----------------------------------------------------------------------------


def test_ctrl_c_reaches_every_program_the_store_starts(env: Env) -> None:
    """The terminal sends Ctrl-C to wfctl's process group. Git outside it was
    killed instead, and left its lock behind (C100)."""
    env.sync()
    env.review()
    env.handoff()
    with env.elsewhere() as other:
        (other / "theirs.txt").write_text("x\n")
    log = env.tmp / "groups"
    note = f'echo "$(ps -o pgid= -p $$) $*" >> {log}'
    gh = env.tmp / "bin" / "gh"
    gh.write_text(f"#!/bin/sh\n{note}\nexit 1\n")

    stored = env.store(PRIVATE, wrapper=note)
    github_visibility("https://github.com/o/r.git")

    assert stored.code == 0, stored.text
    calls = [line.split(maxsplit=1) for line in log.read_text().splitlines()]
    assert any(args.startswith("api ") for _, args in calls)
    assert any(" rebase " in args for _, args in calls)
    assert [args for group, args in calls if int(group) != os.getpgrp()] == []


@pytest.mark.parametrize("during", ["add", "rebase"])
def test_a_store_stopped_by_ctrl_c_leaves_no_lock(env: Env, during: str) -> None:
    """A lock left behind stopped every later store, for every project (C100)."""
    started = env.tmp / "started"
    (env.state / ".git" / "info").mkdir(exist_ok=True)
    (env.state / ".git" / "info" / "attributes").write_text("*.slow filter=slow\n")
    if during == "rebase":
        with env.elsewhere() as other:
            (other / "theirs.slow").write_text("x\n")
        env.handoff()
    else:
        env.write("mine.slow")
    way = "smudge" if during == "rebase" else "clean"
    git(env.state, "config", f"filter.slow.{way}", f"touch {started}; sleep 2; cat")

    pid, fd = pty.fork()
    if pid == 0:
        try:
            env.store()
        except BaseException:
            pass
        finally:
            os._exit(0)
    until = time.monotonic() + 20
    while not started.exists() and time.monotonic() < until:
        time.sleep(0.02)
    assert started.exists()
    os.write(fd, b"\x03")
    os.waitpid(pid, 0)
    os.close(fd)
    time.sleep(0.5)

    assert list((env.state / ".git").rglob("*.lock")) == []
    if during == "add":
        git(env.state, "config", "--unset", "filter.slow.clean")
        assert env.store().code == 0


# --- what wfctl prints ------------------------------------------------------------------


@pytest.mark.parametrize("sync", [False, True], ids=["sync off", "sync on"])
def test_no_failed_call_prints_what_git_said(
    env: Env, capfd: pytest.CaptureFixture[str], sync: bool,
) -> None:
    """Fails each git call of a store in turn, and looks for its error in all
    that's printed (C101)."""
    env.sync(sync)
    env.review()
    env.handoff()
    with env.elsewhere() as other:
        (other / "theirs.txt").write_text("x\n")
    kept = env.tmp / "kept"
    places = [env.tmp / "xdg", env.remote]
    for place in places:
        shutil.copytree(place, kept / place.name, symlinks=True)
    made, fails = env.tmp / "made", env.tmp / "fails"
    wrapper = (
        f'n=$(($(cat {made}) + 1)); echo $n > {made}; if [ $n = "$(cat {fails})" ]; then '
        f'echo "fatal: unable to access https://u:{SECRET}@{SECRET}.example/r" >&2; exit 128; fi')
    number = 0
    while True:
        number += 1
        for place in places:
            shutil.rmtree(place)
            shutil.copytree(kept / place.name, place, symlinks=True)
        made.write_text("0\n")
        fails.write_text(f"{number}\n")
        stored = env.store(PRIVATE, wrapper=wrapper)
        assert SECRET not in stored.text, number
        if int(made.read_text()) < number:
            break

    assert number > 40
    assert SECRET not in "".join(capfd.readouterr())


def test_a_crash_prints_no_variables() -> None:
    """Typer can print every local variable after an unexpected error, and the
    store's hold each address. The setting is wfctl's own, whatever the
    installed Typer's default is (C97)."""
    assert app.pretty_exceptions_show_locals is False


# --- a command that shows the cause -----------------------------------------------------


def test_the_trunk_line_names_the_file_wfctl_read(env: Env) -> None:
    """The default branch can name another trunk, and showing the default
    branch's file then succeeds and explains nothing (C98)."""
    env.sync()
    env.review()
    git(env.repo, "update-ref", "refs/remotes/origin/develop", "refs/remotes/origin/main")
    push_to_main(env.tmp, env.repo, "wfctl.json", '{"trunk": "develop"}')
    env.handoff()

    stored = env.store(PRIVATE, wrapper=(
        'case "$*" in *"show refs/remotes/origin/develop:"*) echo broken >&2; exit 128;; esac'))

    assert "run `git show refs/remotes/origin/develop:wfctl.json` in the project" in stored.text


def test_a_trunk_name_that_reads_like_a_login_names_no_wrong_branch(env: Env) -> None:
    """The last check for a login in a line cut `release@2` down to `2`, and the
    command then named a branch that doesn't exist (C98)."""
    env.sync()
    env.review()
    git(env.repo, "update-ref", "refs/remotes/origin/release@2", "refs/remotes/origin/main")
    push_to_main(env.tmp, env.repo, "wfctl.json", '{"trunk": "release@2"}')
    env.handoff()

    stored = env.store(PRIVATE, wrapper=(
        'case "$*" in *"show refs/remotes/origin/release@2:"*) echo broken >&2; exit 128;; esac'))

    assert "(`git show` failed)" in stored.text
    assert "origin/2:" not in stored.text
    assert "a name in it could be read as a login" in stored.text


@pytest.mark.parametrize("call", ["branch --show-current", "show-ref --verify --quiet"])
def test_the_trunk_line_names_the_call_that_failed(env: Env, call: str) -> None:
    """C98, for a call other than the one that reads the file."""
    env.sync()
    env.review()
    env.handoff()

    stored = env.store(PRIVATE, wrapper=(
        f'case "$*" in "--no-replace-objects {call}"*) echo broken >&2; exit 128;; esac'))

    assert f"To look for the cause, run `git {call}" in stored.text


def test_a_trunk_read_that_takes_too_long_says_so(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Python's own words for it name no command to run (C98)."""
    env.sync()
    env.review()
    env.handoff()
    monkeypatch.setattr("wfctl.session._reports._LOCAL_TIMEOUT", 1)

    stored = env.store(PRIVATE, wrapper='case "$*" in *" show "*) exec sleep 3;; esac')

    assert "`git show` took longer than 1s" in stored.text
    assert "run `git show refs/remotes/origin/main:wfctl.json` in the project" in stored.text
    assert "Command '" not in stored.text


def test_a_folder_git_cant_write_to_is_a_cause_wfctl_names(env: Env) -> None:
    """`git add --dry-run` writes nothing, so it succeeds and shows nothing (C98)."""
    env.handoff("new\n")
    objects = env.state / ".git" / "objects"
    folders = [objects, *(p for p in objects.iterdir() if p.is_dir())]
    for folder in folders:
        folder.chmod(0o500)
    try:
        stored = env.store()
    finally:
        for folder in folders:
            folder.chmod(0o700)

    assert "check the permissions of `.git/objects`" in stored.lines[0], stored.text


def test_a_failed_report_commit_names_no_command_that_hides_it(env: Env) -> None:
    """`git push --dry-run` doesn't make a commit, so it would succeed (C98)."""
    env.sync()
    env.review()

    stored = env.store(PRIVATE, wrapper='case "$*" in *" commit-tree "*) echo x >&2; exit 1;; esac')

    assert "`git commit-tree` failed, and wfctl can't tell why" in stored.text
    assert "no single command shows" in stored.lines[-1]
    assert "git push" not in stored.lines[-1]


@pytest.mark.parametrize(("step", "command"), [
    ("ls-remote", "git fetch --dry-run"), ("push", "git push --dry-run"),
])
def test_a_failed_call_names_the_command_for_that_address(
    env: Env, step: str, command: str,
) -> None:
    """A remote can fetch from one address and push to another, and a push shows
    nothing about the first (C98)."""
    env.committed(OLD)
    env.push()
    env.handoff()

    stored = env.store(wrapper=f'case "$*" in *" {step} "*) echo broken >&2; exit 128;; esac')

    assert f"run `{command}` in" in stored.lines[-1], stored.text
