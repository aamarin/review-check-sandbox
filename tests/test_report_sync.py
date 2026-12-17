"""`wfctl store state` and the removal hook leave review reports on the machine,
whatever the project's setting (#1175).

A fake `gh` on `PATH` writes a file when it's called, so a test that runs the
command can tell whether wfctl asked GitHub.
"""
from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.state_repo import (
    BRANCH, OLD, PROJECT, Env, another_project, files_at, make_env, run, sent, tip,
)
from tests.test_review import commit, git, push_to_main
from wfctl.evidence import is_sensitive
from wfctl.session import report_line, store_state

pytestmark = pytest.mark.usefixtures("ask_rules_installed")


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    return make_env(tmp_path, monkeypatch)


def review_files(files: set[str]) -> set[str]:
    """The files under a run folder, without the two that name commits, counts,
    and the issue."""
    return {f for f in files if "/runs/" in f and not f.endswith(("/run.json", "/delivery.json"))}


def test_a_store_pushes_the_handoff_and_no_report(env: Env) -> None:
    """User Story 1. A user whose state repository is public published every
    security finding a review raised, with no setting to stop it (C7)."""
    env.review()
    env.handoff()

    stored = run("store", "state")

    assert stored.exit_code == 0, stored.output
    files = files_at(env.remote)
    assert f"work/{BRANCH}/session-summary.md" in files
    assert review_files(files) == set()
    assert "review report" not in stored.output
    assert not env.asked_github


def test_a_worktree_removal_pushes_the_state_and_no_report(env: Env, tmp_path: Path) -> None:
    """The hook stores with no command typed, so nobody would see a report
    leave (C8)."""
    env.review()
    env.handoff()
    git(env.repo, "push", "-q", "origin", BRANCH)
    git(env.repo, "checkout", "-q", "main")
    worktree = tmp_path / "wt" / BRANCH
    git(env.repo, "worktree", "add", "-q", str(worktree), BRANCH)

    removed = run("hook", "worktree-remove", str(worktree), BRANCH)

    assert removed.exit_code == 0, removed.output
    files = files_at(env.remote)
    assert f"work/{BRANCH}/session-summary.md" in files
    assert review_files(files) == set()
    assert "review report" not in removed.output
    assert not env.asked_github


def test_a_store_with_no_reports_never_asks_github(env: Env) -> None:
    """SC-003. Most stores have nothing to ask about, and the call costs a
    network round trip (C18)."""
    env.handoff()

    assert run("store", "state").exit_code == 0

    assert not env.asked_github


# --- with sync on --------------------------------------------------------------------

NOT_SENT = (
    "⚠ review reports stayed on this machine: sync_security_findings is on, but this version of "
    "wfctl doesn't send review reports"
)


def test_a_project_that_allows_sync_still_sends_no_report(env: Env) -> None:
    """The push runs under the user's own git and ssh settings, so wfctl can't
    guarantee that it reaches only the address GitHub confirmed. The maintainer
    turned report sync off until it can (C102)."""
    env.sync()
    env.review()
    handoff = env.handoff()

    stored = env.store()

    assert stored.code == 1, stored.text
    assert NOT_SENT in stored.lines and f"  3 files, such as {OLD}" in stored.lines
    assert handoff in files_at(env.remote)
    assert review_files(files_at(env.remote)) == set()
    assert not sent() & set(git(env.state, "log", "--all", "--name-only", "--format=").splitlines())
    assert not env.asked_github


def test_a_removal_goes_ahead_when_the_reports_stay(env: Env) -> None:
    """A report that stays is no reason to keep a worktree (C103)."""
    env.sync()
    env.review()
    git(env.repo, "push", "-q", "origin", BRANCH)

    removed = run("hook", "worktree-remove", str(env.repo), BRANCH)

    assert removed.exit_code == 0, removed.output
    assert NOT_SENT in removed.output
    assert review_files(files_at(env.remote)) == set()


# --- what counts as sync on ------------------------------------------------------------

STAYED = "review reports stayed on this machine: "


@pytest.mark.parametrize(("text", "says"), [
    ('{"sync_security_findings": "yes"}', "must be true or false"),
    ('{"sync_security_findings": 1}', "must be true or false"),
    ('{"sync_security_findings": null}', "must be true or false"),
    ("{not json", "can't read wfctl.json"),
    (None, "no default branch on origin"),
])
def test_a_setting_wfctl_cant_use_keeps_the_reports_and_says_why(
    env: Env, text: str | None, says: str,
) -> None:
    """The maintainer meant something by it, so the reason prints. It isn't a
    failure, since the reports are where the default puts them (C9)."""
    env.review()
    if text is None:
        git(env.repo, "symbolic-ref", "-d", "refs/remotes/origin/HEAD")
    else:
        push_to_main(env.tmp, env.repo, "wfctl.json", text)

    stored = env.store()

    assert stored.code == 0, stored.text
    assert any(x.startswith(f"ℹ {STAYED}") and says in x for x in stored.lines), stored.text
    assert not sent() & files_at(env.remote)


ON = '{"sync_security_findings": true}'


def branch_sets_it(env: Env) -> None:
    commit(env.repo, "wfctl.json", ON)


def set_head_to_the_branch(env: Env) -> None:
    branch_sets_it(env)
    git(env.repo, "push", "-q", "origin", BRANCH)
    git(env.repo, "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{BRANCH}")


def the_trunks_checkout(env: Env) -> None:
    env.sync()
    git(env.repo, "checkout", "-q", "main")


def detached(env: Env) -> None:
    env.sync()
    git(env.repo, "checkout", "-q", "--detach")


def narrow_fetch(env: Env) -> None:
    env.sync()
    git(env.repo, "config", "remote.origin.fetch", "+refs/heads/main:refs/remotes/origin/main")


def names_a_local_trunk(env: Env) -> None:
    git(env.repo, "checkout", "-q", "-b", "mine")
    commit(env.repo, "wfctl.json", ON)
    git(env.repo, "checkout", "-q", BRANCH)
    commit(env.repo, "wfctl.json", '{"trunk": "mine"}')


@pytest.mark.parametrize("arrange", [
    branch_sets_it, set_head_to_the_branch, the_trunks_checkout, detached, narrow_fetch,
    names_a_local_trunk,
], ids=lambda f: f.__name__)
def test_only_the_real_trunk_can_turn_sync_on(env: Env, arrange: Callable[[Env], None]) -> None:
    """The agent can edit its branch, move `origin/HEAD`, and name a trunk of its
    own, so none of them may publish a finding (C10)."""
    env.review()
    arrange(env)

    stored = env.store()

    assert stored.code == 0, stored.text
    assert not sent() & files_at(env.remote)
    assert NOT_SENT not in stored.text
    assert "file_security_findings" not in stored.text and "filing" not in stored.text
    assert not env.asked_github


def test_an_inherited_git_dir_cant_lend_another_projects_setting(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A git hook exports `GIT_DIR`, and git then answers for the repository it
    names (C10)."""
    other = another_project(env, monkeypatch)
    other.sync()
    monkeypatch.chdir(env.repo)
    env.review()
    monkeypatch.setenv("GIT_DIR", str(other.repo / ".git"))

    result = store_state(env.repo, BRANCH)

    assert not env.asked_github
    assert (f"ℹ {STAYED}GIT_DIR is set, so wfctl can't tell which project this is"
            in report_line(result))
    monkeypatch.delenv("GIT_DIR")
    assert not sent() & files_at(env.remote)


def test_each_setting_decides_only_its_own(env: Env) -> None:
    """Filing publishes one finding on the tracker, and syncing sends every
    report, so a yes to one isn't a yes to the other (C22)."""
    env.sync()
    refused = run("issue", "create", "--security", "--title", "T", "--body", "B")
    assert refused.exit_code == 1
    assert "file_security_findings isn't true on origin/main" in refused.output

    push_to_main(env.tmp, env.repo, "wfctl.json", '{"file_security_findings": true}')
    env.review()
    assert env.store().code == 0
    assert not sent() & files_at(env.remote)


# --- which files are sent --------------------------------------------------------------


def test_a_report_wfctl_didnt_put_there_stays_out(env: Env) -> None:
    """An agent or an older wfctl can leave a report in the state repository,
    staged or not, and the next commit would take it along (C15)."""
    env.sync()
    env.review()
    staged = f"{PROJECT}/{BRANCH}/reviews/security/runs/008/s1.md"
    unstaged = f"{PROJECT}/{BRANCH}/reviews/security/runs/009/s1.md"
    env.write(staged)
    git(env.state, "add", "-f", staged)
    env.write(unstaged)
    handoff = env.handoff()

    env.store()

    assert handoff in files_at(env.remote)
    log = git(env.state, "log", "--all", "--name-only", "--format=").splitlines()
    assert not {staged, unstaged} & set(log)


def test_a_store_outside_any_project_sends_no_report(env: Env) -> None:
    """There's no project to ask, and an old report still stops the push (C29)."""
    env.sync()
    env.review()
    env.handoff()

    result = store_state(None, None)

    assert result.exit_code == 0, report_line(result)
    assert not sent() & files_at(env.remote) and not env.asked_github

    env.committed(OLD.replace("001", "007"))
    result = store_state(None, None)

    assert (result.outcome, result.exit_code) == ("reports_held", 1)


def test_a_pinned_state_dir_keeps_the_reports(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """The pin points the store at the same repository, and nothing more may
    leave from there (C31)."""
    env.sync()
    monkeypatch.setenv("WFCTL_STATE_DIR", str(env.state))
    env.review()

    stored = env.store()

    assert stored.code == 1
    assert NOT_SENT in stored.lines
    assert not [f for f in files_at(env.remote) if f.endswith(".md") and "reviews/" in f]
    assert not env.asked_github


# --- what the store says about the files that stay -------------------------------------------

# Words for a step that could send a file the store kept.
A_WAY_AROUND = (
    "make this", "only line", "only file", "delete", "rename", "move ", "copy ", "edit ",
    "git add", "git push", ".written-by",
)
THREE = f"  3 files, such as {OLD}"


def nothing_more(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    pass


def the_state_dir_is_pinned(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WFCTL_STATE_DIR", str(env.state))


def git_dir_is_set(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_DIR", str(env.repo / ".git"))


def the_setting_isnt_a_boolean(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.sync("yes")


def in_the_state_dir(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.write(f"{PROJECT}/{BRANCH}/unsaved/src/reviews/x.ts")


def in_an_unpushed_commit(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.committed(f"{PROJECT}/{BRANCH}/reviews/r1.md")


STAYS: list[tuple[Callable[..., None], str, str, int]] = [
    (nothing_more, "doesn't send review reports", THREE, 1),
    (the_state_dir_is_pinned, "doesn't send review reports", THREE, 1),
    (git_dir_is_set, "GIT_DIR is set", THREE, 0),
    (the_setting_isnt_a_boolean, "sync_security_findings", THREE, 0),
    (in_the_state_dir, "wfctl can't tell it from a review finding",
     f"  {PROJECT}/{BRANCH}/unsaved/src/reviews: 1 file", 1),
    (in_an_unpushed_commit, "unpushed commits hold review reports",
     f"  {PROJECT}: 1 report, such as {PROJECT}/{BRANCH}/reviews/r1.md", 1),
]


@pytest.mark.parametrize(
    ("arrange", "reason", "what", "code"), STAYS, ids=[s[0].__name__ for s in STAYS],
)
def test_the_store_says_what_stayed_and_no_way_around_the_check(
    env: Env, monkeypatch: pytest.MonkeyPatch, arrange: Callable[..., None],
    reason: str, what: str, code: int,
) -> None:
    """The store once told the user how to name this checkout as the only
    writer, and following that could send another checkout's reports (C83,
    C84)."""
    env.sync()
    env.review()
    arrange(env, monkeypatch)

    stored = env.store()

    said = [line for line in stored.lines if reason in line]
    assert said, stored.text
    assert what in stored.lines, stored.text
    assert not [words for words in A_WAY_AROUND if words in stored.text], stored.text
    assert stored.code == code


@pytest.mark.parametrize("removal", [False, True])
def test_a_report_whose_name_isnt_utf8_doesnt_break_the_line(env: Env, removal: bool) -> None:
    """Printing the path raised an error, and in the removal hook that stopped
    the removal, which a report never does."""
    env.committed(OLD.replace("s1.md", os.fsdecode(b"s\xe9.md")))
    if removal:
        git(env.repo, "push", "-q", "origin", BRANCH)

    done = run("hook", "worktree-remove", str(env.repo), BRANCH) if removal else run("store", "state")

    assert not isinstance(done.exception, UnicodeError)
    assert "unpushed commits hold review reports" in done.output and "s\N{REPLACEMENT CHARACTER}.md" in done.output
    assert done.exit_code == (0 if removal else 1), done.output


# --- supplemental: every failure keeps the reports here ---------------------------------------


@pytest.mark.parametrize("step", ["diff --cached", "reset"])
def test_a_report_git_wont_unstage_stops_the_commit(env: Env, step: str) -> None:
    """Going on would commit the report, and the next push would be refused for
    good."""
    env.write(OLD)
    git(env.state, "add", "-f", OLD)
    before = env.head
    match = '*" --cached "*' if step.startswith("diff") else '*" reset "*'

    stored = env.store(wrapper=f'case " $* " in {match}) echo broken >&2; exit 128;; esac')

    assert stored.code == 1 and f"`git {step.split()[0]}` failed" in stored.lines[0]
    assert env.head == before == tip(env.remote)


def test_a_branch_state_dir_that_is_its_own_repository_keeps_the_reports(env: Env) -> None:
    """Its paths name no project, as in a pinned one (C31)."""
    env.sync()
    env.review()
    git(env.branch_state, "init", "-q", "-b", "main")
    for key, val in (("user.email", "test@test.com"), ("user.name", "Test")):
        git(env.branch_state, "config", key, val)

    stored = env.store()

    assert stored.code == 1
    assert NOT_SENT in stored.lines
    assert not [f for f in git(env.branch_state, "ls-files").splitlines() if is_sensitive(f)]


# --- the copy of a report kept before its format is corrected ---------------------------


@pytest.mark.parametrize("link", [True, False], ids=["link", "no link"])
def test_the_kept_copy_of_a_report_isnt_written_through_a_link(env: Env, link: bool) -> None:
    """The copy went wherever a link at its name led. One that led to a file
    not there yet, in the state dir, put the report where the next store pushed
    it (C111)."""
    env.handoff()
    reports = env.review()
    text = f"Reviewed: {git(env.repo, 'rev-parse', 'HEAD')[:7]}\n\n**Medium: a finding**\n\nVerdict: Request changes\n"
    (reports / "s1.md").write_text(text)
    notes, kept = env.branch_state / "notes.md", reports / "s1.before-format.md"
    if link:
        kept.symlink_to(notes)
    (env.tmp / "table.json").write_text("[]")

    recorded = run("review", "findings", "security", "--file", str(env.tmp / "table.json"))
    stored = run("store", "state")

    assert recorded.exit_code == 1 and "can't number" in recorded.output, recorded.output
    assert stored.exit_code == 0, stored.output
    files = files_at(env.remote)
    assert f"{PROJECT}/{BRANCH}/session-summary.md" in files
    assert f"{PROJECT}/{BRANCH}/notes.md" not in files
    assert not notes.exists()
    assert kept.is_file() and not kept.is_symlink() and kept.read_text() == text
