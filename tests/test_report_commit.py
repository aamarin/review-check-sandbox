"""How reports reach the remote, and what's left when a push fails (#1175).

The state repository's branch never holds a report that wasn't sent. The store
builds the commit that holds them beside the branch, pushes it by its ID, and
moves the branch only after the push works.
"""
from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.conftest import as_another_program
from tests.state_repo import (
    OLD, PRIVATE, PUBLIC, Env, Stored, another_project, files_at, make_env, sent, tip,
)
from tests.test_review import git, push_to_main
from wfctl.session import Visibility

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

STAYED = "⚠ review reports stayed on this machine: "
UNSURE = "⚠ couldn't tell whether the review reports were sent: "
CHANGED = (
    "⚠ nothing was pushed: the state repository's push addresses changed while the store "
    "was running"
)
# An older report that's tracked, in a group whose runs don't number the others.
TRACKED = "work/637-x/reviews/code/runs/001/c1.md"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    """Sync is on, and there's a report to send."""
    env = make_env(tmp_path, monkeypatch)
    env.sync()
    env.review()
    return env


@pytest.fixture
def edited(env: Env) -> Env:
    """The same, with an edit to a report the upstream already has."""
    env.committed(TRACKED)
    env.push()
    (env.state / TRACKED).write_text("my edit\n")
    return env


def assert_untouched(env: Env) -> None:
    """The branch holds no new report, nothing is staged, and the edit is there."""
    tracked = set(git(env.state, "ls-tree", "-r", "--name-only", "main").splitlines())
    assert not sent() & tracked
    assert git(env.state, "diff", "--cached", "--name-only") == ""
    assert (env.state / TRACKED).read_text() == "my edit\n"


def answers(*each: Visibility | Callable[[], Visibility]) -> Callable[[str], Visibility]:
    """A lookup that gives the next of `each` on every call."""
    left = iter(each)

    def ask(_address: str) -> Visibility:
        answer = next(left)
        return answer() if callable(answer) else answer
    return ask


def on_push(body: str) -> str:
    """A git wrapper that runs `body` in place of the store's first push."""
    return (
        'case " $* " in *" push "*) '
        'if [ ! -e "$PUSHED" ]; then touch "$PUSHED"; ' + body + "; fi;; esac"
    )


@pytest.fixture(autouse=True)
def pushed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PUSHED", str(tmp_path / "pushed-once"))
    return tmp_path / "pushed-once"


# --- a push that works ------------------------------------------------------------------


def test_a_private_remote_gets_the_reports_and_the_rest(env: Env) -> None:
    """One push carries both, and the branch moves to it (C17)."""
    handoff = env.handoff()

    stored = env.store(PRIVATE)

    assert stored.code == 0, stored.text
    assert sent() | {handoff} <= files_at(env.remote)
    assert env.head == tip(env.remote)
    short = git(env.state, "rev-parse", "--short", "main")
    assert stored.lines[0].startswith("✓ committed ")
    assert f"✓ pushed 3 review reports to origin/main ({short})" in stored.lines
    assert env.asked == [str(env.remote)] * 2
    assert git(env.state, "status", "--porcelain") == ""


def test_a_second_store_has_nothing_to_do(env: Env) -> None:
    """It runs at every worktree removal, so it shouldn't reach the network for
    reports it already sent (C49)."""
    assert env.store(PRIVATE).code == 0
    assert sent() <= files_at(env.remote)
    env.asked.clear()
    log = env.tmp / "calls"

    stored = env.store(PRIVATE, wrapper=f'echo "$*" >> {log}')

    assert stored.code == 0, stored.text
    assert env.asked == []
    assert not [line for line in log.read_text().splitlines()
                if {"ls-remote", "fetch", "push"} & set(line.split())]


def test_a_branch_git_wont_move_catches_up_next_time(env: Env) -> None:
    """The reports arrived, so it isn't a failure (C55)."""
    stored = env.store(PRIVATE, wrapper='case " $* " in *" merge "*) exit 1;; esac')

    assert stored.code == 0, stored.text
    assert sent() <= files_at(env.remote)
    arrived = tip(env.remote)
    assert env.head != arrived

    assert env.store(PRIVATE).code == 0

    assert env.head == tip(env.remote) == arrived


SIGNS = """#!/bin/sh
cat > /dev/null
echo "[GNUPG:] SIG_CREATED " >&2
printf -- '-----BEGIN PGP SIGNATURE-----\\nfake\\n-----END PGP SIGNATURE-----\\n'
"""


@pytest.mark.parametrize("works", [True, False])
def test_the_report_commit_is_signed_when_the_user_signs(env: Env, works: bool) -> None:
    """`git commit-tree` ignores `commit.gpgSign`. A remote can refuse an
    unsigned commit, and the user would see one commit of theirs unsigned
    (C58)."""
    handoff = env.handoff()
    git(env.state, "add", "-A")
    git(env.state, "commit", "-q", "-m", "the rest")
    program = env.tmp / "sign"
    program.write_text(SIGNS if works else "#!/bin/sh\necho 'no secret key' >&2\nexit 1\n")
    program.chmod(0o755)
    git(env.state, "config", "commit.gpgSign", "true")
    git(env.state, "config", "gpg.program", str(program))

    stored = env.store(PRIVATE)

    assert handoff in files_at(env.remote), stored.text
    if works:
        assert stored.code == 0 and sent() <= files_at(env.remote)
        assert "gpgsig" in git(env.remote, "cat-file", "commit", "main")
    else:
        assert stored.code == 1 and not sent() & files_at(env.remote)
        assert any(x.startswith(STAYED) and "sign" in x for x in stored.lines), stored.text


# --- an answer that changes ----------------------------------------------------------------


@pytest.mark.parametrize("what", ["GitHub's answer", "the setting"])
def test_an_answer_that_changes_before_the_push_stops_it(edited: Env, what: str) -> None:
    """A repository can go public between the first question and the push
    (C13)."""
    env = edited
    handoff = env.handoff()
    before = tip(env.remote)

    def off() -> Visibility:
        with as_another_program():
            push_to_main(env.tmp, env.repo, "wfctl.json", '{"sync_security_findings": false}')
        return PRIVATE

    second = answers(PRIVATE, PUBLIC) if what == "GitHub's answer" else answers(off, PRIVATE)
    stored = env.store(second)

    assert stored.code == 1
    assert stored.lines[0].startswith("⚠ nothing was pushed: "), stored.text
    assert ("public" if what == "GitHub's answer" else "sync_security_findings") in stored.lines[0]
    assert tip(env.remote) == before
    assert_untouched(env)

    env.store(PUBLIC)

    assert handoff in files_at(env.remote) and not sent() & files_at(env.remote)


# --- a push that fails ------------------------------------------------------------------------


def refuse(env: Env, body: str) -> Path:
    hook = env.remote / "hooks" / "pre-receive"
    hook.write_text(f"#!/bin/sh\n{body}\n")
    hook.chmod(0o755)
    return hook


NO_REPORTS = (
    "while read old new ref; do "
    'if git ls-tree -r --name-only "$new" | grep -q "security/runs/.*/s1.md"; then exit 1; fi; done'
)


def test_a_remote_that_refuses_the_reports_still_gets_the_rest(edited: Env) -> None:
    """A secret scanner can refuse a commit that quotes a finding (C53)."""
    env = edited
    hook = refuse(env, NO_REPORTS)
    handoff = env.handoff()

    stored = env.store(PRIVATE)

    assert stored.code == 1
    assert handoff in files_at(env.remote) and not sent() & files_at(env.remote)
    assert any(x.startswith(STAYED + "the push failed (") and "the remote refused the push" in x
               for x in stored.lines), stored.text
    assert_untouched(env)

    hook.unlink()
    assert env.store(PRIVATE).code == 0

    assert sent() <= files_at(env.remote)


def test_a_remote_that_refuses_both_pushes_prints_the_usual_failure(edited: Env) -> None:
    """(C53)"""
    env = edited
    hook = refuse(env, "exit 1")
    env.handoff()

    stored = env.store(PRIVATE)

    assert stored.code == 1
    assert "the push failed" in stored.lines[0] and STAYED in stored.text
    assert_untouched(env)

    hook.unlink()
    assert env.store(PRIVATE).code == 0

    assert sent() <= files_at(env.remote)


def timed_out(env: Env, monkeypatch: pytest.MonkeyPatch, body: str, also: str = "") -> Stored:
    """A store whose push runs `body` and then never answers."""
    with monkeypatch.context() as patched:
        patched.setattr("wfctl.session._state_store.NETWORK_TIMEOUT", 3)
        return env.store(PRIVATE, wrapper=also + on_push(f"{body}; exec sleep 60"))


def test_a_push_that_timed_out_before_it_arrived_leaves_the_reports(
    edited: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(C53)"""
    before = tip(edited.remote)

    stored = timed_out(edited, monkeypatch, ":")

    assert stored.code == 1 and STAYED in stored.text and "timed out" in stored.text
    assert tip(edited.remote) == before
    assert_untouched(edited)


def test_a_push_that_arrived_before_it_timed_out_counts_as_sent(
    edited: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Saying the reports stayed would be false, and they'd be published
    (C53)."""
    stored = timed_out(edited, monkeypatch, '"$REAL" "$@"')

    assert stored.code == 0, stored.text
    assert "✓ pushed 3 review reports to origin/main" in stored.text
    assert sent() <= files_at(edited.remote)
    assert edited.head == tip(edited.remote)
    assert (edited.state / TRACKED).read_text() == "my edit\n"


@pytest.mark.parametrize("why", ["unreadable", "moved on"])
def test_a_push_nobody_can_check_says_so(
    edited: Env, monkeypatch: pytest.MonkeyPatch, why: str,
) -> None:
    """Neither "sent" nor "stayed" would be known to be true (C53)."""
    env = edited
    log = env.tmp / "calls"
    count = f'case " $* " in *" push "*) echo push >> {log};; esac; '
    if why == "unreadable":
        body = ":"
        also = count + 'case " $* " in *" ls-remote "*) [ -e "$PUSHED" ] && exit 1;; esac; '
    else:
        other = env.tmp / "another-machine"
        body = (
            f'"$REAL" "$@"; "$REAL" clone -q {env.remote} {other}; '
            f'"$REAL" -C {other} -c user.name=T -c user.email=t@t commit -q --allow-empty -m x; '
            f'"$REAL" -C {other} push -q origin main'
        )
        also = count

    stored = timed_out(env, monkeypatch, body, also)

    assert stored.code == 1
    assert UNSURE in stored.text and STAYED not in stored.text
    # A clone's own push in the second run goes through the real git.
    assert log.read_text().splitlines() == ["push"]
    assert_untouched(env)


def test_one_projects_failed_push_doesnt_stop_another(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both use one state repository, so a commit left on its branch would hold
    up everybody's state (C50)."""
    other = another_project(env, monkeypatch)
    other.sync()
    other.review()
    away = env.remote.rename(env.tmp / "away.git")
    assert env.store(PRIVATE).code == 1
    assert other.store(PRIVATE).code == 1
    away.rename(env.remote)

    stored = other.store(PRIVATE)
    assert stored.code == 0, stored.text
    assert sent(project="other") <= files_at(env.remote)
    assert not sent() & files_at(env.remote)

    stored = env.store(PRIVATE)
    assert stored.code == 0, stored.text
    assert sent() <= files_at(env.remote)


# --- more than one address, and one that changes ---------------------------------------------------


def push_to(env: Env, *addresses: Path) -> None:
    subprocess.run(["git", "-C", str(env.state), "config", "--unset-all", "remote.origin.pushurl"])
    for address in addresses:
        git(env.state, "config", "--add", "remote.origin.pushurl", str(address))


def test_reports_go_to_a_remote_with_one_push_address_only(env: Env) -> None:
    """The maintainer chose one, since each more is another repository that can
    go public (C60)."""
    second = env.bare("second.git")
    push_to(env, env.remote, second)
    handoff = env.handoff()

    stored = env.store(PRIVATE)

    assert stored.code == 1
    assert (STAYED + "the state repository pushes to 2 addresses, and wfctl sends reports to "
            "only one") in stored.lines
    for remote in (env.remote, second):
        assert handoff in files_at(remote) and not sent() & files_at(remote)
    assert env.asked == []

    push_to(env, second)
    stored = env.store(PRIVATE)

    assert stored.code == 0, stored.text
    assert sent() <= files_at(second)


@pytest.mark.parametrize("first", ["private", "public"])
def test_an_address_added_while_github_answers_gets_nothing(env: Env, first: str) -> None:
    """Nobody asked about the new address. With a public answer, the rest of the
    state would go out alone, and take an old report to the new address
    (C65)."""
    if first == "public":
        env.committed(TRACKED)
        env.push()
    env.handoff()
    added = env.bare("added.git")
    before = tip(env.remote)

    def add() -> Visibility:
        push_to(env, env.remote, added)
        return PRIVATE if first == "private" else PUBLIC

    stored = env.store(answers(add, PRIVATE))

    assert (stored.lines[0], stored.code) == (CHANGED, 1)
    assert (tip(env.remote), tip(added)) == (before, "")


def test_addresses_that_stay_the_same_get_the_reports(env: Env) -> None:
    """The control for C65."""
    assert env.store(answers(PRIVATE, PRIVATE)).code == 0

    assert sent() <= files_at(env.remote)


def redirect(env: Env, how: str, other: Path) -> str:
    """Shell that makes an ordinary push by the remote's name reach `other`."""
    config = f'"$REAL" -C {env.state} config'
    if how == "adds an address":
        return f"{config} --add remote.origin.pushurl {other}"
    return (f"{config} url.{other}.insteadOf {env.remote}; "
            f"{config} url.{other}.pushInsteadOf {env.remote}")


@pytest.mark.parametrize("sync", [True, False])
@pytest.mark.parametrize("how", ["adds an address", "rewrites the address"])
def test_a_config_change_as_the_push_starts_cant_redirect_it(
    env: Env, how: str, sync: bool,
) -> None:
    """Git reads the config when it runs, after the store's last look at it
    (C66)."""
    if not sync:
        env.sync(False)
    other = env.bare("other.git")
    handoff = env.handoff()

    stored = env.store(PRIVATE, wrapper=on_push(redirect(env, how, other)))

    assert stored.code == 0, stored.text
    assert handoff in files_at(env.remote)
    assert (sent() <= files_at(env.remote)) is sync
    assert tip(other) == ""


@pytest.mark.parametrize("how", ["adds an address", "rewrites the address"])
def test_a_plain_push_would_be_redirected(env: Env, how: str) -> None:
    """The control for C66: the change does redirect git itself."""
    other = env.bare("other.git")
    env.committed(OLD.replace("reviews", "notes"))

    with env.wrapped(on_push(redirect(env, how, other))):
        subprocess.run(["git", "-C", str(env.state), "push", "-q", "origin", "main"], check=True)

    assert tip(other) == env.head
