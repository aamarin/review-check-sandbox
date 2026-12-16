"""What reaches the user's terminal without passing through wfctl, and what the
store contacts on its own (#1175).

A program git starts can open the terminal itself, so capturing what git prints
doesn't stop it. Git's password question holds the remote's address, and a
password program or a login helper is given it too.
"""
from __future__ import annotations

import http.server
import os
import pty
import sys
import threading
import traceback
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from tests.state_repo import OLD, PRIVATE, Env, make_env
from tests.test_review import git
from wfctl import _review
from wfctl.cli import app
from wfctl.session._state_store import Run, _git_in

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


def lacks(repository: Path, blob: str, address: str) -> None:
    """Make `repository` a partial clone of `address` that lacks `blob`."""
    held = Path(git(repository, "rev-parse", "--path-format=absolute", "--git-common-dir"),
                "objects", blob[:2], blob[2:])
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


@pytest.mark.parametrize("setting", [_review.FILE_FINDINGS, _review.SYNC_FINDINGS])
def test_every_reader_of_a_trunk_setting_contacts_nothing(
    unread_trunk: Env, server: Server, asks: str, setting: _review.TrunkSetting,
) -> None:
    """`wfctl issue --security` and the review commands ask the same function
    (C94)."""
    seen = on_a_terminal(lambda: _review.trunk_allows(unread_trunk.repo, setting, 5))

    assert seen == ""
    assert server.visits == []
    assert not _review.trunk_allows(unread_trunk.repo, setting, 5).allowed


@pytest.mark.real_remote
def test_a_network_call_gives_no_program_the_terminal(
    env: Env, server: Server, asks: str,
) -> None:
    """The state repository's own calls have to reach the remote, so what they
    start can't have a terminal to write to (C95)."""
    git(env.state, "config", "remote.origin.url", server.address)
    env.handoff()

    seen = on_a_terminal(lambda: env.store())

    assert server.visits
    assert SECRET not in seen and "127.0.0.1" not in seen


@pytest.mark.real_remote
def test_ssh_and_a_push_hook_get_no_terminal(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """Git gives both the address (C95)."""
    ssh = env.tmp / "ssh"
    ssh.write_text('#!/bin/sh\necho "$@" > /dev/tty\nexit 255\n')
    ssh.chmod(0o755)
    monkeypatch.setenv("GIT_SSH_COMMAND", str(ssh))
    hook = env.state / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text('#!/bin/sh\necho "$@" > /dev/tty\n')
    hook.chmod(0o755)
    env.handoff()
    pushed = on_a_terminal(lambda: env.store())
    git(env.state, "config", "remote.origin.url", f"ssh://{SECRET}@127.0.0.1/o/r.git")
    env.handoff("more\n")
    refused = on_a_terminal(lambda: env.store())

    assert str(env.remote) not in pushed
    assert SECRET not in refused and "127.0.0.1" not in refused


# --- a download nobody asked for --------------------------------------------------------


def test_a_partial_state_repository_contacts_nothing_by_itself(
    env: Env, server: Server, asks: str,
) -> None:
    """Git downloads a missing file from the address in the config, which the
    store hasn't checked yet (C96)."""
    blob = git(env.state, "rev-parse", "HEAD:README.md")
    lacks(env.state, blob, server.address)
    top = str(env.state)

    def read() -> None:
        run = Run(_git_in(top), top, top)
        for done in (run("cat-file", "-p", blob), run.plumbing("cat-file", "-p", blob)):
            assert done.returncode
            assert "partial clone" in run.reason(done)
        assert not isinstance(run.paths("cat-file", "-p", blob), list)

    assert on_a_terminal(read) == ""
    assert server.visits == []


def test_a_commit_hook_keeps_the_network_in_an_ordinary_repository(env: Env) -> None:
    """A user's hook can push or fetch by itself. A control for C96."""
    hook = env.state / ".git" / "hooks" / "post-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f'#!/bin/sh\necho "${{GIT_ALLOW_PROTOCOL-unset}}" > "{env.tmp}/allowed"\n')
    hook.chmod(0o755)
    env.handoff()

    assert env.store().code == 0
    assert (env.tmp / "allowed").read_text() == "unset\n"


def test_every_git_call_in_a_store_is_one_that_cant_ask(env: Env) -> None:
    """A new call added without the store's environment would bring the question
    back. The commands listed read only refs and settings, so git downloads
    nothing for them (C94 to C96)."""
    env.sync()
    env.review()
    env.handoff()
    log = env.tmp / "calls"

    stored = env.store(PRIVATE, wrapper=(
        f'echo "${{GIT_TERMINAL_PROMPT-on}} ${{GIT_ALLOW_PROTOCOL-any}} $*" >> {log}'))

    assert stored.code == 0, stored.text
    local = {"rev-parse", "symbolic-ref", "show-ref", "config"}
    asks = [line for line in log.read_text().splitlines()
            if line.startswith("on any ") and not local & set(line.split())]
    assert asks == []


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
    from tests.test_review import push_to_main
    push_to_main(env.tmp, env.repo, "wfctl.json", '{"trunk": "develop"}')
    env.handoff()

    stored = env.store(PRIVATE, wrapper=(
        'case "$*" in *"show refs/remotes/origin/develop:"*) echo broken >&2; exit 128;; esac'))

    assert "run `git show refs/remotes/origin/develop:wfctl.json` in the project" in stored.text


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
