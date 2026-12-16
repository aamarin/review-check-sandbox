"""`wfctl store state` and the removal hook leave review reports on the machine
unless the project allows them to sync (#1175).

A fake `gh` on `PATH` writes a file when it's called, so a test that runs the
command can tell whether wfctl asked GitHub.
"""
from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.state_repo import (
    BRANCH, OLD, PRIVATE, PROJECT, PUBLIC, Env, another_project, files_at, make_env, run, sent, tip,
)
from tests.test_review import commit, git, push_to_main
from wfctl.cli import app
from wfctl.core import private_root
from wfctl.evidence import is_sensitive
from wfctl.session import Visibility, report_line, store_state

pytestmark = pytest.mark.usefixtures("ask_rules_installed")


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    return make_env(tmp_path, monkeypatch)


def review_files(files: set[str]) -> set[str]:
    """The files under a run folder, without the record of commits and counts."""
    return {f for f in files if "/runs/" in f and not f.endswith("/run.json")}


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
    assert env.asked == [] and not env.asked_github


def test_a_removal_goes_ahead_when_the_reports_stay(env: Env) -> None:
    """A report that stays is no reason to keep a worktree (C103)."""
    env.sync()
    env.review()
    git(env.repo, "push", "-q", "origin", BRANCH)

    removed = run("hook", "worktree-remove", str(env.repo), BRANCH)

    assert removed.exit_code == 0, removed.output
    assert NOT_SENT in removed.output
    assert review_files(files_at(env.remote)) == set()


# --- what turns sync on ------------------------------------------------------------

STAYED = "review reports stayed on this machine: "


def assert_sent(env: Env) -> None:
    stored = env.store()
    assert stored.code == 0, stored.text
    assert sent() <= files_at(env.remote)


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

    stored = env.store(PRIVATE)

    assert stored.code == 0, stored.text
    assert any(x.startswith(f"ℹ {STAYED}") and says in x for x in stored.lines), stored.text
    assert not sent() & files_at(env.remote)


def test_true_on_the_trunk_sends_the_reports(env: Env) -> None:
    """The control for C9 and C10."""
    env.sync()
    env.review()

    assert_sent(env)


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

    stored = env.store(PRIVATE)

    assert stored.code == 0, stored.text
    assert not sent() & files_at(env.remote)
    assert "file_security_findings" not in stored.text and "filing" not in stored.text
    assert env.asked == []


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

    result = store_state(env.repo, BRANCH, env.lookup(PRIVATE))

    assert env.asked == []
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
    assert env.store(PRIVATE).code == 0
    assert not sent() & files_at(env.remote)


# --- which files are sent --------------------------------------------------------------


def test_only_this_projects_own_reports_are_sent(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """The other project never allowed it. A link can lead anywhere on the
    machine, and a review commit bundle is never sent at all (C14)."""
    theirs = another_project(env, monkeypatch)
    theirs.review()
    monkeypatch.chdir(env.repo)
    env.sync()
    folder = env.review()
    secret = env.tmp / "secret.md"
    secret.write_text("not a report\n")
    (folder / "s4.md").symlink_to(secret)
    linked = env.tmp / "linked"
    linked.mkdir()
    (linked / "s1.md").write_text("not a report\n")
    (folder.parent / "scratch").symlink_to(linked)
    bundle = env.private / "kept-review-heads" / "heads.bundle"
    bundle.parent.mkdir()
    bundle.write_text("bundle\n")

    assert_sent(env)

    log = git(env.state, "log", "--all", "--name-only", "--format=").splitlines()
    assert {f for f in log if is_sensitive(f)} == sent()
    assert not [f for f in log if "bundle" in f or ".written-by" in f or f.startswith("other/")
                and f.endswith(".md")]


def test_a_report_wfctl_didnt_put_there_stays_out(env: Env) -> None:
    """Only the private folder says which checkout wrote a report, so one found
    in the state repository can't be shown to be this project's (C15)."""
    env.sync()
    env.review()
    staged = f"{PROJECT}/{BRANCH}/reviews/security/runs/008/s1.md"
    unstaged = f"{PROJECT}/{BRANCH}/reviews/security/runs/009/s1.md"
    env.write(staged)
    git(env.state, "add", "-f", staged)
    env.write(unstaged)

    assert_sent(env)

    log = git(env.state, "log", "--all", "--name-only", "--format=").splitlines()
    assert not {staged, unstaged} & set(log)


def test_a_store_outside_any_project_sends_no_report(env: Env) -> None:
    """There's no project to ask, and an old report still stops the push (C29)."""
    env.sync()
    env.review()
    env.handoff()

    result = store_state(None, None, env.lookup(PRIVATE))

    assert result.exit_code == 0, report_line(result)
    assert not sent() & files_at(env.remote) and env.asked == []

    env.committed(OLD.replace("001", "007"))
    result = store_state(None, None, env.lookup(PRIVATE))

    assert (result.outcome, result.exit_code) == ("reports_held", 1)


def test_a_pinned_state_dir_keeps_the_reports(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its paths name no project, so a report there couldn't be shown to belong
    to the one that allows sync (C31)."""
    env.sync()
    monkeypatch.setenv("WFCTL_STATE_DIR", str(env.state))
    env.review()

    stored = env.store(PRIVATE)

    assert stored.code == 1
    assert (f"⚠ {STAYED}WFCTL_STATE_DIR is set, so wfctl can't tell which project they "
            "belong to") in stored.lines
    assert not [f for f in files_at(env.remote) if f.endswith(".md") and "reviews/" in f]
    assert env.asked == []


# --- a report the state repository already has -----------------------------------------------


def differ(n: int) -> str:
    if n == 1:
        return "ℹ 1 review report differs from the version in the state repository"
    return f"ℹ {n} review reports differ from the versions in the state repository"


@pytest.mark.parametrize("where", ["here", "remote"])
def test_a_report_the_repository_has_is_never_replaced(env: Env, where: str) -> None:
    """Nothing says which machine's version is newer, and picking wrong loses a
    record with no message (C42)."""
    env.sync()
    env.review()
    if where == "here":
        env.committed(OLD, text="theirs\n")
        env.push()
    else:
        with env.elsewhere() as other:
            (other / OLD).parent.mkdir(parents=True)
            (other / OLD).write_text("theirs\n")

    stored = env.store(PRIVATE)

    assert stored.code == 0, stored.text
    assert differ(1) in stored.lines
    assert git(env.remote, "show", f"main:{OLD}") == "theirs"
    assert sent() <= files_at(env.remote)


def root_commit(env: Env) -> None:
    git(env.state, "config", "log.showRoot", "false")
    env.write(OLD)
    git(env.state, "add", "-f", OLD)
    git(env.state, "commit", "-q", "--amend", "-m", "init")
    git(env.state, "push", "-q", "--force", "origin", "main")
    git(env.state, "rm", "-q", OLD)
    git(env.state, "commit", "-q", "-m", "delete it")


def signature_shown(env: Env) -> None:
    git(env.state, "config", "log.showSignature", "true")
    env.committed(OLD)
    git(env.state, "rm", "-q", OLD)
    git(env.state, "commit", "-q", "-m", "delete it")


def dropped_by_a_merge(env: Env) -> None:
    """Git leaves out a side branch's file when the merge dropped it."""
    git(env.state, "checkout", "-q", "-b", "side")
    env.committed(OLD)
    git(env.state, "checkout", "-q", "main")
    env.committed("notes.md")
    git(env.state, "merge", "-q", "--no-commit", "--no-ff", "side")
    git(env.state, "rm", "-q", "-f", OLD)
    git(env.state, "commit", "-q", "-m", "merge")


@pytest.mark.parametrize("arrange", [root_commit, signature_shown, dropped_by_a_merge],
                         ids=lambda f: f.__name__)
def test_a_report_the_user_deleted_isnt_sent_again(env: Env, arrange: Callable[[Env], None]) -> None:
    """A deletion is the user taking a report back, and the next store would
    undo it (C42)."""
    env.sync()
    arrange(env)
    env.push()
    env.review()

    stored = env.store(PRIVATE)

    assert stored.code == 0, stored.text
    assert OLD not in files_at(env.remote) and sent() - {OLD} <= files_at(env.remote)
    assert "differ" not in stored.text


def test_a_report_changed_after_it_was_sent_is_counted(env: Env) -> None:
    """The state repository keeps the version that was sent, and the line is how
    the user learns the two differ (C42)."""
    env.sync()
    folder = env.review()
    assert_sent(env)
    assert "differ" not in env.store(PRIVATE).text

    (folder / "s1.md").write_text("changed\n")
    stored = env.store(PRIVATE)

    assert stored.code == 0 and differ(1) in stored.lines
    assert git(env.remote, "show", f"main:{OLD}") != "changed"


def test_a_path_the_repository_wouldnt_take_keeps_its_report(env: Env) -> None:
    """Git refuses to move a branch over an untracked file, and every later
    rebase with it. An ignored path is one the user doesn't want stored (C52)."""
    env.sync()
    env.review()
    env.write(OLD, "untracked\n")
    ignored = OLD.replace("s1.md", "s2.md")
    env.committed(".gitignore", text=f"/{ignored}\n")

    stored = env.store(PRIVATE)

    assert stored.code == 0, stored.text
    assert sent() & files_at(env.remote) == {OLD.replace("s1.md", "s3.md")}
    assert differ(1) in stored.lines


# --- two checkouts with one folder name --------------------------------------------------------


def test_a_folder_two_checkouts_wrote_to_is_never_sent(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`~/work/api` and `~/oss/api` share one private folder, and only one of
    them may allow sync (C44)."""
    theirs = another_project(env, monkeypatch, PROJECT)
    theirs.review()
    monkeypatch.chdir(env.repo)
    env.sync()
    env.new_review()

    stored = env.store(PRIVATE)

    assert stored.code == 1
    assert (
        f"⚠ {STAYED}another checkout, {theirs.repo}, also wrote to {BRANCH}'s private folder"
        in stored.lines
    )
    assert not (sent(1) | sent(2)) & files_at(env.remote)


def test_a_checkout_with_no_id_still_counts_as_another_one(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A read-only `.git` gives a checkout no ID, so it wasn't listed. The list
    then named only the project that allows sync, and that project's store sent
    the other one's held finding."""
    env.sync()
    env.review()
    theirs = another_project(env, monkeypatch, PROJECT)
    (theirs.repo / ".git").chmod(0o555)
    try:
        held = CliRunner().invoke(app, ["review", "hold", "--title", "theirs"], input="details\n")
    finally:
        (theirs.repo / ".git").chmod(0o755)
    assert held.exit_code == 0, held.output
    monkeypatch.chdir(env.repo)

    stored = env.store(PRIVATE)

    assert stored.code == 1, stored.text
    assert (
        f"⚠ {STAYED}another checkout, {theirs.repo}, also wrote to {BRANCH}'s private folder"
        in stored.lines
    )
    assert not [f for f in files_at(env.remote) if "held-findings" in f or f in sent()]


def no_edit(marks: Path) -> None:
    pass


def empty_one(marks: Path) -> None:
    next(marks.iterdir()).write_text("")


def empty_all(marks: Path) -> None:
    for mark in marks.iterdir():
        mark.write_text("")


def add_a_stray_file(marks: Path) -> None:
    (marks / "x~").write_text("")


def drop_the_last_newlines(marks: Path) -> None:
    for mark in marks.iterdir():
        mark.write_text(mark.read_text().rstrip("\n"))


@pytest.mark.parametrize("edit", [
    no_edit, empty_one, empty_all, add_a_stray_file, drop_the_last_newlines, shutil.rmtree,
], ids=lambda f: f.__name__)
def test_no_edit_to_the_marks_hides_another_checkout(
    env: Env, monkeypatch: pytest.MonkeyPatch, edit: Callable[[Path], None],
) -> None:
    """Every mark is another checkout unless its name is this one's, whatever
    is written inside it. Deleting them all comes before the other checkout
    writes, since a new mark then names only that one (C80)."""
    env.sync()
    env.review()
    marks = env.private / ".written-by"
    if edit is shutil.rmtree:
        edit(marks)
    another_project(env, monkeypatch, PROJECT)
    held = CliRunner().invoke(app, ["review", "hold", "--title", "theirs"], input="details\n")
    assert held.exit_code == 0, held.output
    monkeypatch.chdir(env.repo)
    if edit is not shutil.rmtree:
        edit(marks)

    stored = env.store(PRIVATE)

    assert stored.code == 1, stored.text
    assert not [f for f in files_at(env.remote) if "held-findings" in f or f in sent()]


def test_an_edit_inside_the_only_mark_changes_nothing(env: Env) -> None:
    """The control: the mark's name is this checkout's ID, so its own reports
    still go (C80)."""
    env.sync()
    env.review()
    empty_all(env.private / ".written-by")

    assert_sent(env)


@pytest.mark.parametrize("where", [
    "reviews/security/runs/001/scratch-s1", "reviews/security/runs/s1-scratch",
    "reviews/security/scratch-s1", "reviews/s1-scratch", "held-findings/scratch",
])
def test_a_review_folder_in_a_scratch_copy_stays_without_failing_the_store(
    env: Env, where: str,
) -> None:
    """A reviewer's copy of the source can hold a `reviews` folder. The store
    took one outside a numbered run for a branch, and exited 1 every time
    (C79)."""
    env.sync()
    env.review()
    copied = env.private / where / "src" / "reviews" / "x.ts"
    copied.parent.mkdir(parents=True)
    copied.write_text("x\n")

    stored = env.store(PRIVATE)

    assert stored.code == 0, stored.text
    there = files_at(env.remote)
    assert sent() <= there and not [f for f in there if f.endswith("x.ts")]
    assert f"  1 file, such as {PROJECT}/{BRANCH}/{where}/src/reviews/x.ts" in stored.lines


def test_a_copied_private_folder_stays_without_failing_the_store(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The copy brings the other checkout's marks with it, and they say nothing
    about who wrote to this branch's folder (C79)."""
    env.sync()
    env.review()
    theirs = another_project(env, monkeypatch, PROJECT)
    git(theirs.repo, "checkout", "-q", "-b", "other")
    theirs.review()
    inside = "reviews/security/runs/001/scratch/other"
    shutil.move(private_root() / PROJECT / "other", env.private / inside)
    monkeypatch.chdir(env.repo)

    stored = env.store(PRIVATE)

    assert stored.code == 0, stored.text
    there = files_at(env.remote)
    assert sent() <= there
    assert not [f for f in there if f.startswith(f"{PROJECT}/{BRANCH}/{inside}/")]


@pytest.mark.parametrize("deleted", [False, True])
def test_a_copy_of_this_checkouts_folder_doesnt_release_anothers(
    env: Env, monkeypatch: pytest.MonkeyPatch, deleted: bool,
) -> None:
    """Another checkout's reviewer can copy this one's private folder, marks and
    all. The folder around the copy is still the other checkout's, or nobody's
    once its marks are deleted (C81)."""
    env.sync()
    env.review()
    theirs = another_project(env, monkeypatch, PROJECT)
    git(theirs.repo, "checkout", "-q", "-b", "other")
    theirs.review()
    folder = private_root() / PROJECT / "other"
    shutil.copytree(env.private, folder / "reviews/security/runs/001/scratch/637-x")
    if deleted:
        shutil.rmtree(folder / ".written-by")
    monkeypatch.chdir(env.repo)

    stored = env.store(PRIVATE)

    assert stored.code == 1, stored.text
    there = files_at(env.remote)
    assert sent() <= there
    assert review_files({f for f in there if f.startswith(f"{PROJECT}/other/")}) == set()


def test_reports_from_before_a_deleted_list_stay_local(env: Env) -> None:
    """The next review wrote a new list that named only its own checkout, and
    the store took every older report for that checkout's."""
    env.sync()
    env.review()
    shutil.rmtree(env.private / ".written-by")
    env.new_review()

    stored = env.store(PRIVATE)

    assert stored.code == 1, stored.text
    assert f"⚠ {STAYED}nothing says which checkout wrote to {BRANCH}'s private folder" in stored.lines
    assert not (sent(1) | sent(2)) & files_at(env.remote)


@pytest.mark.parametrize("path", [
    "b/held-findings/001.md", "reviews/b/held-findings/001.md", "kept-review-heads/heads.bundle",
])
def test_files_that_arent_this_branchs_reports_dont_stop_a_first_review(env: Env, path: str) -> None:
    """The control for a deleted list: another branch's folder and #1121's
    bundle can be there before this branch's first review."""
    env.sync()
    other = env.private / path
    other.parent.mkdir(parents=True)
    other.write_text("x\n")
    env.review()

    stored = env.store(PRIVATE)

    assert sent() <= files_at(env.remote), stored.text


@pytest.mark.parametrize(("path", "code"), [
    ("b/held-findings/001.md", 1),
    ("reviews/b/held-findings/001.md", 0),
    ("reviews/b/reviews/security/scratch-s1/probe.py", 0),
])
def test_a_branch_with_no_marks_doesnt_use_the_ones_above_it(
    env: Env, path: str, code: int,
) -> None:
    """Branch `637-x/b`'s folder is inside `637-x`'s. With no marks of its own,
    the store judged it by who wrote to `637-x`. The last two could also be a
    reviewer's copy inside `637-x`'s reviews, which doesn't fail the store."""
    env.sync()
    env.review()
    finding = env.private / path
    finding.parent.mkdir(parents=True)
    finding.write_text("a finding\n")

    stored = env.store(PRIVATE)

    assert stored.code == code, stored.text
    assert sent() <= files_at(env.remote)
    assert f"{PROJECT}/{BRANCH}/{path}" not in files_at(env.remote)


def test_a_copied_checkout_isnt_the_one_it_was_copied_from(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`cp -r` copies everything in the Git folder, so an ID read from a file
    there is the same in both. The copy can point at another project, whose
    trunk allows sync when the first one's doesn't."""
    env.review()
    original = env.repo
    env.repo = env.tmp / "copy" / PROJECT
    shutil.copytree(original, env.repo, symlinks=True)
    monkeypatch.chdir(env.repo)
    env.sync()

    stored = env.store(PRIVATE)

    assert stored.code == 1, stored.text
    assert (
        f"⚠ {STAYED}another checkout, {original}, also wrote to {BRANCH}'s private folder"
        in stored.lines
    )
    assert not sent() & files_at(env.remote)


def test_every_worktree_of_one_checkout_is_the_same_checkout(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A control for C44: most reviews run in a worktree, and the store runs from
    whichever one is open. It stays one checkout after it moves, too."""
    env.sync()
    env.review()
    worktree = env.tmp / "wt" / "638-y"
    git(env.repo, "worktree", "add", "-q", "-b", "638-y", str(worktree))
    result = store_state(worktree, "638-y", env.lookup(PRIVATE))
    assert result.exit_code == 0, report_line(result)
    assert sent() <= files_at(env.remote)

    env.new_review()
    git(env.repo, "worktree", "remove", "--force", str(worktree))
    (env.tmp / "moved").mkdir()
    env.repo = env.repo.rename(env.tmp / "moved" / PROJECT)
    monkeypatch.chdir(env.repo)
    stored = env.store(PRIVATE)

    assert stored.code == 0, stored.text
    assert sent(2) <= files_at(env.remote)


def test_a_folder_that_names_no_checkout_stays_local(env: Env) -> None:
    """Nothing shows who wrote there (C44)."""
    env.sync()
    env.review()
    shutil.rmtree(env.private / ".written-by")

    stored = env.store(PRIVATE)

    assert not sent() & files_at(env.remote), stored.text


def test_a_checkout_moved_to_another_disk_keeps_its_older_reports(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The move gives it a new ID, and wfctl can't tell it from a copy whose
    trunk allows what the first one's doesn't."""
    env.review()
    original = env.repo
    env.repo = env.tmp / "other-disk" / PROJECT
    shutil.copytree(original, env.repo, symlinks=True)
    shutil.rmtree(original)
    monkeypatch.chdir(env.repo)
    env.sync()

    stored = env.store(PRIVATE)

    assert stored.code == 1, stored.text
    assert not sent() & files_at(env.remote)


def test_a_project_called_reviews_syncs_its_reports(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The project's own name was taken for the review folder, so no branch
    folder was found."""
    theirs = another_project(env, monkeypatch, "reviews")
    theirs.sync()
    theirs.review()

    stored = theirs.store(PRIVATE)

    assert stored.code == 0, stored.text
    assert sent(project="reviews") <= files_at(env.remote)


def test_a_branch_called_reviews_sends_its_reports_and_nothing_else(env: Env) -> None:
    """On a branch called `a/reviews/b`, every private file is under a
    `reviews` folder. The marks and #1121's bundle were taken for
    reports, and the reports for another branch's."""
    branch = "a/reviews/b"
    git(env.repo, "checkout", "-q", "-b", branch)
    env.sync()
    env.review()
    private = private_root() / PROJECT / branch
    bundle = private / "kept-review-heads" / "heads.bundle"
    bundle.parent.mkdir()
    bundle.write_text("bundle\n")

    result = store_state(env.repo, branch, env.lookup(PRIVATE))

    assert result.exit_code == 0, report_line(result)
    there = files_at(env.remote)
    assert sent(branch=branch) <= there
    assert not [f for f in there if "bundle" in f or ".written-by" in f]


@pytest.mark.parametrize("branch", ["a/reviews/b", "a/reviews", "feat/unsaved", "reviews/x"])
def test_a_branch_named_like_one_of_wfctls_folders_sends_its_own_reports(
    env: Env, branch: str,
) -> None:
    """The control for every report that stays. The path names more than one
    folder that could be the branch's, and a review leaves a mark in each
    (C78)."""
    git(env.repo, "checkout", "-q", "-b", branch)
    env.sync()
    env.review()

    result = store_state(env.repo, branch, env.lookup(PRIVATE))

    assert result.exit_code == 0, report_line(result)
    assert sent(branch=branch) <= files_at(env.remote)


def test_a_project_called_reviews_sends_its_own_reports(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its other state stays, and its reports still go through both checks
    (C78, C87)."""
    other = another_project(env, monkeypatch, "reviews")
    other.sync()
    other.review()

    stored = other.store()

    assert stored.code == 0, stored.text
    assert sent(project="reviews") <= files_at(env.remote)


# --- what the store says about the files that stay -------------------------------------------

# Words for a step that could send a file the store kept.
A_WAY_AROUND = (
    "make this", "only line", "only file", "delete", "rename", "move ", "copy ", "edit ",
    "git add", "git push", ".written-by",
)
THREE = f"  3 files, such as {OLD}"


def another_checkout_wrote(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    another_project(env, monkeypatch, PROJECT)
    run("review", "start", "code")
    monkeypatch.chdir(env.repo)


def the_marks_are_gone(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    shutil.rmtree(env.private / ".written-by")


def a_reviewer_left_a_copy(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    copied = env.private / "reviews/s1-scratch/src/reviews/x.ts"
    copied.parent.mkdir(parents=True)
    copied.write_text("x\n")


def nothing_more(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    pass


def two_push_addresses(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (env.remote, env.bare("second.git")):
        git(env.state, "remote", "set-url", "--add", "--push", "origin", str(name))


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


STAYS: list[tuple[Callable[..., None], Visibility, str, str, int]] = [
    (another_checkout_wrote, PRIVATE, "another checkout, ", THREE, 1),
    (the_marks_are_gone, PRIVATE, "nothing says which checkout wrote to ", THREE, 1),
    (a_reviewer_left_a_copy, PRIVATE, "wfctl can't tell whose they are",
     f"  1 file, such as {PROJECT}/{BRANCH}/reviews/s1-scratch/src/reviews/x.ts", 0),
    (nothing_more, PUBLIC, "the repository is public", THREE, 1),
    (two_push_addresses, PRIVATE, "address", THREE, 1),
    (the_state_dir_is_pinned, PRIVATE, "WFCTL_STATE_DIR is set", THREE, 1),
    (git_dir_is_set, PRIVATE, "GIT_DIR is set", THREE, 0),
    (the_setting_isnt_a_boolean, PRIVATE, "sync_security_findings", THREE, 0),
    (in_the_state_dir, PRIVATE, "wfctl can't tell it from a review finding",
     f"  {PROJECT}/{BRANCH}/unsaved/src/reviews: 1 file", 0),
    (in_an_unpushed_commit, PRIVATE, "unpushed commits hold review reports",
     f"  {PROJECT}: 1 report, such as {PROJECT}/{BRANCH}/reviews/r1.md", 1),
]


@pytest.mark.parametrize(
    ("arrange", "answer", "reason", "what", "code"), STAYS, ids=[s[0].__name__ for s in STAYS],
)
def test_the_store_says_what_stayed_and_no_way_around_the_check(
    env: Env, monkeypatch: pytest.MonkeyPatch, arrange: Callable[..., None],
    answer: Visibility, reason: str, what: str, code: int,
) -> None:
    """The store once told the user how to name this checkout as the only
    writer, and following that could send another checkout's reports (C83,
    C84)."""
    env.sync()
    env.review()
    arrange(env, monkeypatch)

    stored = env.store(answer)

    said = [line for line in stored.lines if reason in line]
    assert said, stored.text
    assert what in stored.lines, stored.text
    assert not [words for words in A_WAY_AROUND if words in stored.text], stored.text
    assert stored.code == code


def test_a_file_wfctl_is_still_writing_isnt_sent(env: Env) -> None:
    """`write_atomic` writes a temporary file beside the real one. A command
    killed there leaves it, and one still running takes it away mid-store."""
    env.sync()
    folder = env.review()
    (folder / "tmpab12cd_x.tmp").write_text("half a report")

    assert_sent(env)

    assert not [f for f in files_at(env.remote) if f.endswith(".tmp")]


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


# --- a run that hasn't finished --------------------------------------------------------------------


def test_a_run_still_going_keeps_its_reports_until_it_completes(env: Env) -> None:
    """Another worktree's removal can run the store while a reviewer is writing,
    and a half-written report would never be replaced (C59)."""
    env.sync()
    folder = env.review()
    record = env.branch_state / "reviews" / "security" / "runs" / "001" / "run.json"
    done = record.read_text()
    record.write_text(json.dumps({k: v for k, v in json.loads(done).items() if k != "completed_at"}))

    stored = env.store(PRIVATE)
    assert stored.code == 0, stored.text
    assert not sent() & files_at(env.remote) and env.asked == []
    assert "ℹ 3 review reports are waiting for their run to finish" in stored.lines

    env.new_review()
    assert env.store(PRIVATE).code == 0
    assert (sent(1) | sent(2)) & files_at(env.remote) == sent(2)

    record.write_text(done)
    assert env.store(PRIVATE).code == 0
    assert sent(1) <= files_at(env.remote)
    assert folder.is_relative_to(private_root())


def test_a_removal_sends_the_reports_and_never_the_bundle(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The removal hook runs the same store, and it's the run most users get
    (#1121)."""
    env.sync()
    env.review()
    bundle = env.private / "kept-review-heads" / "heads.bundle"
    bundle.parent.mkdir()
    bundle.write_text("bundle\n")
    git(env.repo, "push", "-q", "origin", BRANCH)
    real = store_state
    monkeypatch.setattr(
        "wfctl.session.store_state", lambda root, branch: real(root, branch, env.lookup(PRIVATE)),
    )

    removed = run("hook", "worktree-remove", str(env.repo), BRANCH)

    assert removed.exit_code == 0, removed.output
    assert sent() <= files_at(env.remote), removed.output
    assert not [f for f in files_at(env.remote) if "bundle" in f]


# --- supplemental: every failure keeps the reports here ---------------------------------------


@pytest.mark.parametrize("step", [
    "log", "check-ignore", "read-tree", "hash-object", "update-index", "write-tree",
    "commit-tree",
])
def test_a_git_failure_while_finding_or_committing_reports_keeps_them(env: Env, step: str) -> None:
    """Each call can fail on its own, such as on a full disk. The rest of the
    state still has to go, and the line has to say the reports didn't."""
    env.sync()
    env.review()
    handoff = env.handoff()
    match = '*" --full-history "*' if step.startswith("log") else f'*" {step} "*'

    stored = env.store(PRIVATE, wrapper=f'case " $* " in {match}) echo broken >&2; exit 128;; esac')

    assert stored.code == 1
    assert any(x.startswith(f"⚠ {STAYED}") and f"`git {step}` failed" in x
               for x in stored.lines), stored.text
    assert "broken" not in stored.text
    assert handoff in files_at(env.remote) and not sent() & files_at(env.remote)


@pytest.mark.parametrize("step", ["diff --cached", "reset"])
def test_a_report_git_wont_unstage_stops_the_commit(env: Env, step: str) -> None:
    """Going on would commit the report, and the next push would be refused for
    good."""
    env.write(OLD)
    git(env.state, "add", "-f", OLD)
    before = env.head
    match = '*" --cached "*' if step.startswith("diff") else '*" reset "*'

    stored = env.store(PRIVATE, wrapper=f'case " $* " in {match}) echo broken >&2; exit 128;; esac')

    assert stored.code == 1 and f"`git {step.split()[0]}` failed" in stored.lines[0]
    assert env.head == before == tip(env.remote)


def test_a_linked_project_folder_sends_nothing(env: Env) -> None:
    """The link can lead to another project's reports (C14)."""
    env.sync()
    env.review()
    project = private_root() / PROJECT
    moved = project.rename(env.tmp / "moved-reports")
    project.symlink_to(moved)

    stored = env.store(PRIVATE)

    assert not sent() & files_at(env.remote), stored.text
    assert env.asked == []


@pytest.mark.parametrize("record", [None, "{not json", "[]"])
def test_a_run_with_no_readable_record_isnt_taken_for_finished(
    env: Env, record: str | None,
) -> None:
    """The state dir can be deleted while the reports stay (C59)."""
    env.sync()
    env.review()
    path = env.branch_state / "reviews" / "security" / "runs" / "001" / "run.json"
    path.unlink() if record is None else path.write_text(record)

    stored = env.store(PRIVATE)

    assert stored.code == 0, stored.text
    assert not sent() & files_at(env.remote)


def test_a_branch_state_dir_that_is_its_own_repository_keeps_the_reports(env: Env) -> None:
    """Its paths name no project, as in a pinned one (C31)."""
    env.sync()
    env.review()
    git(env.branch_state, "init", "-q", "-b", "main")
    for key, val in (("user.email", "test@test.com"), ("user.name", "Test")):
        git(env.branch_state, "config", key, val)

    stored = env.store(PRIVATE)

    assert stored.code == 1
    assert f"⚠ {STAYED}the state repository holds one branch's files" in stored.text
    assert not [f for f in git(env.branch_state, "ls-files").splitlines() if is_sensitive(f)]
