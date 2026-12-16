"""Where the store pushes, and what it works out about each address first (#1175).

A remote can push to several addresses, to one it doesn't fetch from, and to one
that changes while the store runs. A push sends an address every commit it
lacks, so an old report can reach one that never had it.
"""
from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.state_repo import (
    OLD, PRIVATE, Env, files_at, make_env, tip,
)
from tests.test_review import git
from wfctl.session import StateStoreResult, report_line

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

CHANGED = (
    "⚠ nothing was pushed: the state repository's push addresses changed while the store "
    "was running"
)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    return make_env(tmp_path, monkeypatch)


@pytest.fixture(params=[False, True], ids=["sync off", "sync on"])
def either(request: pytest.FixtureRequest, env: Env) -> Env:
    """With sync on there's also a report to send, and a lookup that would
    answer private, so nothing but the check on the history can stop it."""
    if request.param:
        env.sync()
        env.review()
    return env


def push_to(env: Env, *addresses: str) -> None:
    """Make `addresses` the only ones the state repository pushes to."""
    subprocess.run(["git", "-C", str(env.state), "config", "--unset-all", "remote.origin.pushurl"])
    for address in addresses:
        git(env.state, "config", "--add", "remote.origin.pushurl", address)


def old_report(env: Env) -> None:
    """A report the fetch address already has."""
    env.committed(OLD)
    env.push()


def assert_nothing_sent(env: Env, *remotes: Path, says: str, names: str = "") -> None:
    before = [tip(r) for r in remotes]
    env.handoff()
    stored = env.store(PRIVATE)
    assert stored.lines[0].startswith("⚠ nothing was pushed"), stored.text
    assert says in stored.lines[0]
    assert names in stored.text
    assert stored.code == 1
    assert [tip(r) for r in remotes] == before
    assert env.asked == []


# --- an address that lacks an old report ----------------------------------------------


@pytest.mark.parametrize("both", [False, True])
def test_an_old_report_doesnt_reach_an_address_that_lacks_it(either: Env, both: bool) -> None:
    """Adding a mirror sends it the whole history, old reports included.
    `git remote set-url --add --push` run once replaces the fetch address
    rather than adding to it (C56)."""
    env = either
    old_report(env)
    new = env.bare("mirror.git")
    push_to(env, *[str(env.remote)] * both, str(new))

    assert_nothing_sent(
        env, env.remote, new, names=OLD,
        says=f"because unpushed commits hold review reports that {new} doesn't have",
    )


@pytest.mark.parametrize("addresses", [["file"], ["plain", "file"]])
def test_another_form_of_the_fetch_address_already_has_the_report(
    env: Env, addresses: list[str],
) -> None:
    """Fetching over HTTPS and pushing over SSH is common, and both reach one
    repository. A control for C56."""
    old_report(env)
    forms = {"plain": str(env.remote), "file": f"file://{env.remote}"}
    push_to(env, *[forms[a] for a in addresses])
    handoff = env.handoff()

    stored = env.store()

    assert stored.code == 0, stored.text
    assert handoff in files_at(env.remote)


def test_every_address_gets_the_state_when_no_report_goes_with_it(env: Env) -> None:
    """A control for C56. Today's `git push` sends to every address, and that
    stays."""
    new = env.bare("mirror.git")
    push_to(env, str(env.remote), str(new))
    handoff = env.handoff()

    stored = env.store()

    assert stored.code == 0, stored.text
    assert handoff in files_at(env.remote) and handoff in files_at(new)


@pytest.mark.parametrize("why", ["missing", "ahead"])
def test_an_address_wfctl_cant_judge_stops_the_push(env: Env, why: str) -> None:
    """What the address lacks can't be worked out, and a guess could publish a
    report (C57)."""
    old_report(env)
    if why == "missing":
        other = env.tmp / "missing.git"
        remotes = [env.remote]
    else:
        other = env.bare("mirror.git")
        remotes = [env.remote, other]
        push_to(env, str(env.remote), str(other))
        git(env.state, "push", "-q", "origin", "main")
        with env.elsewhere(other) as machine:
            (machine / "notes.md").write_text("theirs\n")
    push_to(env, str(env.remote), str(other))

    assert_nothing_sent(
        env, *remotes,
        says="because the history holds review reports and wfctl couldn't tell what "
             f"{other} already has: ",
    )


def test_an_unreadable_address_alone_stops_the_push(env: Env) -> None:
    """C57, with sync on, a report to send, and GitHub ready to say private."""
    env.sync()
    env.review()
    old_report(env)
    missing = env.tmp / "missing.git"
    push_to(env, str(missing))

    assert_nothing_sent(env, env.remote, says=f"wfctl couldn't tell what {missing} already has: ")


def test_an_address_git_would_rewrite_twice_is_reached_as_it_was_checked(env: Env) -> None:
    """`git remote get-url` applies the user's rewrite rules, and git applies
    them again to an address on its command line, so a push to the address the
    store checked could go to a third repository (C57)."""
    old_report(env)
    second, third = env.bare("b/second.git"), env.bare("c/second.git")
    push_to(env, str(env.remote), str(second))
    git(env.state, "push", "-q", "origin", "main")
    push_to(env, str(env.remote), "alias:second.git")
    git(env.state, "config", f"url.{second.parent}/.insteadOf", "alias:")
    git(env.state, "config", f"url.{third.parent}/.insteadOf", f"{second.parent}/")
    handoff = env.handoff()

    stored = env.store()

    assert stored.code == 0, stored.text
    assert handoff in files_at(env.remote) and handoff in files_at(second)
    assert tip(third) == ""


@pytest.mark.parametrize("both", [False, True])
def test_a_report_the_fetch_brings_in_doesnt_reach_an_address_that_lacks_it(
    either: Env, both: bool,
) -> None:
    """The rebase puts another machine's report in the history, after the check
    that found none (C63)."""
    env = either
    with env.elsewhere() as other:
        (other / OLD).parent.mkdir(parents=True)
        (other / OLD).write_text("theirs\n")
    new = env.bare("mirror.git")
    push_to(env, *[str(env.remote)] * both, str(new))

    assert_nothing_sent(env, env.remote, new, says=f"that {new} doesn't have", names=OLD)


def test_a_report_the_fetch_brings_in_is_already_at_the_fetch_address(env: Env) -> None:
    """The control for C63."""
    with env.elsewhere() as other:
        (other / OLD).parent.mkdir(parents=True)
        (other / OLD).write_text("theirs\n")
    handoff = env.handoff()

    stored = env.store()

    assert stored.code == 0, stored.text
    assert {handoff, OLD} <= files_at(env.remote)


def without_the_report(env: Env) -> None:
    """Another machine rewrites the upstream's branch to leave the report out."""
    with env.elsewhere() as other:
        git(other, "reset", "-q", "--hard", "HEAD~1")
        (other / "notes.md").write_text("theirs\n")


@pytest.mark.parametrize("how", ["recreated", "rewritten"])
def test_a_report_the_user_removed_from_the_remote_isnt_sent_again(either: Env, how: str) -> None:
    """The local tracking branch still says the remote has it. A user recreates
    a repository or rewrites its branch exactly to take reports back (C69)."""
    env = either
    old_report(env)
    env.recreate_remote() if how == "recreated" else without_the_report(env)

    assert_nothing_sent(
        env, env.remote, says="because unpushed commits hold review reports", names=OLD,
    )


def test_a_recreated_remote_gets_the_whole_state(env: Env) -> None:
    """The control for C69."""
    env.recreate_remote()
    handoff = env.handoff()

    stored = env.store()

    assert stored.code == 0, stored.text
    assert {"README.md", handoff} <= files_at(env.remote)


# --- an address that changes while the store runs ------------------------------------------


@pytest.mark.parametrize("when", ["before", "after"])
def test_an_address_changed_around_the_fetch_gets_nothing(env: Env, when: str) -> None:
    """The store read what the first address holds. The new one is empty, and
    would get the old report (C68)."""
    old_report(env)
    new = env.bare("new.git")
    env.handoff()
    change = f'"$REAL" -C {env.state} remote set-url origin {new}'
    body = change if when == "before" else f'"$REAL" "$@"; code=$?; {change}; exit $code'
    before = tip(env.remote)

    stored = env.store(wrapper=f'case " $* " in *" ls-remote "*) {body};; esac')

    assert (stored.lines[0], stored.code) == (CHANGED, 1)
    assert (tip(env.remote), tip(new)) == (before, "")


def test_an_address_that_stays_the_same_gets_the_state(env: Env) -> None:
    """The control for C68."""
    old_report(env)
    handoff = env.handoff()

    assert env.store(wrapper=":").code == 0

    assert handoff in files_at(env.remote)


def test_an_address_added_after_the_first_push_gets_nothing(env: Env) -> None:
    """The state did reach both addresses the store checked, so the line can't
    say nothing was pushed (C71)."""
    second, third = env.bare("second.git"), env.bare("third.git")
    push_to(env, str(env.remote), str(second))
    handoff = env.handoff()
    add = f'"$REAL" -C {env.state} config --add remote.origin.pushurl {third}'

    stored = env.store(
        wrapper=f'case " $* " in *" push "*) "$REAL" "$@"; code=$?; {add}; exit $code;; esac'
    )

    assert stored.code == 0, stored.text
    assert "nothing was pushed" not in stored.text
    assert handoff in files_at(env.remote) and handoff in files_at(second)
    assert tip(third) == ""


@pytest.mark.parametrize("refuses", [0, 1])
def test_one_address_that_refuses_doesnt_stop_the_other(env: Env, refuses: int) -> None:
    """Git tries every address today, and one mirror that's down shouldn't
    leave the state on the machine (C71)."""
    remotes = [env.remote, env.bare("second.git")]
    push_to(env, *map(str, remotes))
    hook = remotes[refuses] / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    handoff = env.handoff()

    stored = env.store()

    assert stored.code == 1
    assert "the push failed" in stored.lines[0] and str(remotes[refuses]) in stored.lines[0]
    assert "nothing was pushed" not in stored.text
    assert handoff in files_at(remotes[1 - refuses])
    assert handoff not in files_at(remotes[refuses])


# --- the tracking branch and the user's settings ----------------------------------------------


def test_a_second_store_with_nothing_new_reaches_no_remote(env: Env) -> None:
    """Pushing to an address rather than the remote's name leaves the tracking
    branch behind, and every later store would ask the network again (C67)."""
    env.handoff()
    assert env.store().code == 0
    assert git(env.state, "rev-parse", "refs/remotes/origin/main") == env.head

    log = env.tmp / "calls"
    stored = env.store(wrapper=f'echo "$*" >> {log}')

    assert stored.code == 0, stored.text
    assert not [line for line in log.read_text().splitlines()
                if {"ls-remote", "fetch", "push"} & set(line.split())]


def test_settings_the_user_passes_in_the_environment_still_apply(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The store adds its own to `GIT_CONFIG_COUNT`, and starting again at 0
    would drop the user's (C67)."""
    hooks = env.tmp / "hooks"
    hooks.mkdir()
    (hooks / "pre-push").write_text(f"#!/bin/sh\ntouch {env.tmp}/pushed\n")
    (hooks / "pre-push").chmod(0o755)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.hooksPath")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(hooks))
    env.handoff()

    stored = env.store()

    assert stored.code == 0, stored.text
    assert (env.tmp / "pushed").exists()


def test_a_tracking_branch_that_is_the_checked_out_branch_isnt_moved(env: Env) -> None:
    """`git fetch` refuses to move the branch that's checked out. Moving the
    ref directly would drop the local commit from it (C67)."""
    git(env.state, "config", "remote.origin.fetch", "+refs/heads/*:refs/heads/*")
    with env.elsewhere() as other:
        (other / "notes.md").write_text("theirs\n")
    handoff = env.handoff()
    before = tip(env.remote)

    stored = env.store()

    assert stored.code == 1
    assert "committed 1 file" in stored.lines[0] and "the push failed" in stored.lines[0]
    assert git(env.state, "ls-tree", "-r", "--name-only", env.head, "--", handoff) == handoff
    assert tip(env.remote) == before


# --- what a line prints about an address ----------------------------------------------------------

SECRET = "ghp_secret"
WITH_TOKEN = f"https://someone:{SECRET}@127.0.0.1:1/state.git"


@pytest.mark.parametrize("outcome", ["push_failed", "reports_held", "commit_failed", "rebase_stopped"])
def test_no_line_prints_a_credential(outcome: str) -> None:
    """Git repeats the address in its own error, token and all, and the store's
    output ends up in agent logs (C62)."""
    result = StateStoreResult(
        outcome, sha="a1b2c3d", files=1, top="/state", address=WITH_TOKEN,  # type: ignore[arg-type]
        reason=f"unable to access '{WITH_TOKEN}/': Connection refused",
    )

    text = "\n".join(report_line(result))

    assert SECRET not in text and "someone" not in text
    assert "127.0.0.1" in text


@pytest.mark.real_remote
def test_a_store_that_cant_reach_an_address_prints_no_credential(env: Env) -> None:
    """The same through the store, with an address that refuses the connection
    on this machine (C62)."""
    old_report(env)
    push_to(env, WITH_TOKEN)
    env.handoff()
    before = tip(env.remote)

    stored = env.store()

    assert stored.code == 1
    assert "127.0.0.1" in stored.text
    assert SECRET not in stored.text and "someone" not in stored.text
    assert tip(env.remote) == before


# Each holds a character that ends or splits an address, so git can take part of
# the password for the host and print it alone. `qzkv` and `wjx2` are the halves.
AWKWARD_ADDRESSES = [
    *(f"https://someone:qzkv{c}wjx2@127.0.0.1:1/state.git" for c in "'\"/?#\\ @:,;)"),
    "https://someone:qzkv':wjx2@127.0.0.1:1/state.git",
    "https://someone:qzkv' wjx2@127.0.0.1:1/state.git",
    "https://qzkv/wjx2@127.0.0.1:1/state.git",
    "https://qzkv?wjx2@127.0.0.1:1/state.git",
    "https://qzkv#wjx2@127.0.0.1:1/state.git",
    "https://127.0.0.1:1/state.git?private_token=qzkvwjx2",
    "https://127.0.0.1:1/state.git#qzkvwjx2",
    "https://someone:qzkv@127.0.0.1:1/state.git?private_token=wjx2",
    "ssh://qzkv'wjx2@127.0.0.1:1/state.git",
]


def fetch_from(env: Env, address: str) -> None:
    """The address is both where the store fetches and where it pushes."""
    git(env.state, "config", "remote.origin.url", address)


def upstream_is(env: Env, address: str) -> None:
    """The branch names an address as its remote, so it's also in the upstream's
    name."""
    git(env.state, "config", "branch.main.remote", address)


def push_only(env: Env, address: str) -> None:
    push_to(env, address)


def one_of_two(env: Env, address: str) -> None:
    push_to(env, str(env.remote), address)


@pytest.mark.real_remote
@pytest.mark.parametrize("address", AWKWARD_ADDRESSES)
@pytest.mark.parametrize("place", [push_only, fetch_from, upstream_is, one_of_two],
                         ids=lambda f: f.__name__)
@pytest.mark.parametrize("sync", [False, True])
def test_no_part_of_an_awkward_password_is_printed(
    env: Env, address: str, place: Callable[[Env, str], None], sync: bool,
) -> None:
    """The store once looked for a password by its shape alone, and some
    passwords don't have it (C88). `Visibility` is private, so the reports get
    as far as the push."""
    if sync:
        env.sync()
        env.review()
    place(env, address)
    env.handoff()

    stored = env.store(PRIVATE)

    assert stored.code == 1, stored.text
    for part in ("qzkv", "wjx2", "someone"):
        assert part not in stored.text, stored.text


@pytest.mark.real_remote
def test_an_address_with_no_password_is_printed_whole(env: Env) -> None:
    """The control: hiding every address would pass the cases above, and the user
    couldn't tell which one failed (C88)."""
    push_to(env, "https://127.0.0.1:1/a'b/state.git")
    env.handoff()

    stored = env.store()

    assert "https://127.0.0.1:1/a'b/state.git" in stored.text
    assert "Failed to connect" in stored.text or "refused" in stored.text
