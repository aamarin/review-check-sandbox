"""An unpushed commit that holds a review report stops the store's push (#1175).

An earlier wfctl committed reports with the rest of the state, so one can be
waiting in a commit nobody pushed. Nothing that reached a remote can be taken
back, and wfctl doesn't rewrite the user's commits, so the store pushes nothing
and says which commit it found.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.state_repo import (
    BRANCH, OLD, PRIVATE, PROJECT, PUBLIC, Env, files_at, make_env, tip,
)
from tests.test_review import git
from wfctl.session import Visibility, _state_store

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

STOPPED = "⚠ nothing was pushed, because unpushed commits hold review reports"
LEFT = "  wfctl doesn't rewrite commits, and pushing them without wfctl would send the reports"
RUNS = f"{PROJECT}/{BRANCH}/reviews/security/runs"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    return make_env(tmp_path, monkeypatch)


def assert_stopped(env: Env, named: str, answer: Visibility = PRIVATE) -> None:
    """The store stops, names `named`, and leaves the branch and the remote as
    they were, having asked GitHub nothing."""
    branch, remote = env.head, tip(env.remote)
    stored = env.store(answer)
    assert stored.lines == [STOPPED, f"  {named}", LEFT]
    assert stored.code == 1
    assert (env.head, tip(env.remote)) == (branch, remote)
    assert env.asked == []


def ever_sent(env: Env) -> set[str]:
    """Every path in any commit on the upstream's branch."""
    return set(git(env.remote, "log", "--name-only", "--format=", "main").split())


@pytest.mark.parametrize(("sync", "answer"), [(False, PRIVATE), (True, PUBLIC), (True, PRIVATE)])
def test_an_unpushed_commit_with_a_report_stops_the_push(
    env: Env, sync: bool, answer: Visibility,
) -> None:
    """Every answer stops it, since the check on the remote was never made for
    the commit an earlier wfctl left (C16)."""
    env.sync(sync)
    env.committed(OLD)

    assert_stopped(env, f"{PROJECT}: 1 report, such as {OLD}", answer)


def test_a_report_a_later_commit_deleted_still_stops_the_push(env: Env) -> None:
    """The push sends every commit, and the report is in one of them (C16)."""
    env.committed(OLD)
    git(env.state, "rm", "-q", OLD)
    git(env.state, "commit", "-q", "-m", "take it back")

    assert_stopped(env, f"{PROJECT}: 1 report, such as {OLD}")


def test_another_projects_report_stops_the_push_and_is_named(env: Env) -> None:
    """One state repository holds every project's state. The lines don't say to
    run the store from the other project, since no project can send it (C16,
    C30)."""
    theirs = "other/7-y/reviews/code/runs/002/c1.md"
    env.committed(theirs, "other/7-y/reviews/code/runs/002/c2.md")

    assert_stopped(env, f"other: 2 reports, such as {theirs}")


def test_a_pinned_state_dir_names_the_commit(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its paths start at `reviews/` and name no project (C16)."""
    monkeypatch.setenv("WFCTL_STATE_DIR", str(env.state))
    path = "reviews/security/runs/001/s1.md"
    sha = env.committed(path)

    assert_stopped(env, f"{sha[:7]}: 1 report, such as {path}")


def test_an_unpushed_commit_with_no_report_is_pushed(env: Env) -> None:
    """The control for every case above (C16)."""
    env.committed(f"{RUNS}/001/run.json", text="{}\n")

    stored = env.store()

    assert stored.code == 0, stored.text
    assert tip(env.remote) == env.head


# --- doing what the store says ---------------------------------------------------------


def undo_a_rebase(env: Env) -> Callable[[], object]:
    with env.elsewhere() as other:
        (other / "notes.md").write_text("theirs\n")
    env.committed("notes.md")
    git(env.state, "fetch", "-q")
    with pytest.raises(subprocess.CalledProcessError):
        git(env.state, "rebase", "-q", "origin/main")
    return lambda: git(env.state, "rebase", "--abort")


def delete_a_lock(env: Env) -> Callable[[], object]:
    lock = env.state / ".git" / "index.lock"
    lock.touch()
    env.handoff()
    return lock.unlink


def give_the_branch_an_upstream(env: Env) -> Callable[[], object]:
    git(env.state, "branch", "-q", "--unset-upstream")
    return lambda: git(env.state, "branch", "-q", "--set-upstream-to=origin/main")


@pytest.mark.parametrize("arrange", [
    undo_a_rebase, delete_a_lock, give_the_branch_an_upstream,
], ids=lambda f: f.__name__)
def test_a_step_the_store_prints_leaves_every_check_in_place(
    env: Env, arrange: Callable[[Env], Callable[[], object]],
) -> None:
    """A user who follows the line and runs the store again must not send a
    report the first store kept (C85)."""
    env.committed(OLD)
    step = arrange(env)
    first = env.store()
    assert STOPPED not in first.lines, first.text

    step()
    stored = env.store()

    assert (stored.lines[0], stored.code) == (STOPPED, 1)
    assert OLD not in ever_sent(env)


# --- reports the remote already has ------------------------------------------------


@pytest.mark.parametrize("sync", [False, True])
def test_reports_already_pushed_are_counted_while_sync_is_off(env: Env, sync: bool) -> None:
    """A user who leaves sync off could take the new default to mean the old
    reports are gone. Only this project's are counted, since the setting is this
    project's (C21)."""
    env.sync(sync)
    env.committed(OLD, f"{RUNS}/001/s2.md", "other/7-y/reviews/code/runs/001/c1.md")
    env.push()
    env.handoff()

    stored = env.store()

    assert stored.code == 0, stored.text
    line = (f"ℹ 2 review reports from {PROJECT} are still in the state repository. "
            "The setting doesn't take them back")
    assert (line in stored.lines) is not sync
    assert {OLD, "other/7-y/reviews/code/runs/001/c1.md"} <= files_at(env.remote)


def test_deleting_an_old_report_is_committed_and_pushed(env: Env) -> None:
    """Leaving a deletion out with the rest would leave a tracked file changed,
    and git refuses to rebase over one (C28)."""
    env.committed(OLD)
    env.push()
    with env.elsewhere() as other:
        (other / "notes.md").write_text("theirs\n")
    (env.state / OLD).unlink()

    stored = env.store()

    assert stored.code == 0, stored.text
    assert stored.lines[1:] == []
    assert OLD not in files_at(env.remote) and "notes.md" in files_at(env.remote)


def test_the_commits_keep_their_ids_when_the_remote_moved(env: Env) -> None:
    """A rebase would give the refused commits new ids, and a user who noted
    one to remove couldn't find it (C33)."""
    sha = env.committed(OLD)
    with env.elsewhere() as other:
        (other / "notes.md").write_text("theirs\n")

    stored = env.store()

    assert (stored.lines[0], stored.code) == (STOPPED, 1)
    assert env.head == sha
    assert OLD not in files_at(env.remote)


# --- commits git's defaults don't list -----------------------------------------------


def first_push(env: Env) -> None:
    """The root commit holds the report, and the remote is empty."""
    git(env.state, "config", "log.showRoot", "false")
    git(env.state, "checkout", "-q", "--orphan", "fresh")
    env.write(OLD)
    git(env.state, "add", "-f", OLD)
    git(env.state, "commit", "-q", "-m", "store state")
    git(env.state, "branch", "-q", "-f", "main", "fresh")
    git(env.state, "checkout", "-q", "main")
    git(env.state, "branch", "-q", "-D", "fresh")
    git(env.state, "update-ref", "-d", "refs/remotes/origin/main")
    env.recreate_remote()


def side_branch(env: Env, path: str) -> None:
    """`main` and `side` each have a commit, and `side`'s adds `path`."""
    git(env.state, "checkout", "-q", "-b", "side")
    env.committed(path)
    git(env.state, "checkout", "-q", "main")
    env.committed("notes.md")


def merge_adds_one(env: Env) -> None:
    side_branch(env, "side.md")
    git(env.state, "merge", "-q", "--no-commit", "--no-ff", "side")
    env.committed(OLD)


def merged_side_branch(env: Env) -> None:
    side_branch(env, OLD)
    git(env.state, "merge", "-q", "--no-edit", "side")


def renamed(env: Env) -> None:
    env.committed("notes.md")
    env.push()
    (env.state / OLD).parent.mkdir(parents=True)
    git(env.state, "mv", "notes.md", OLD)
    git(env.state, "commit", "-q", "-m", "move it")


def replaced(env: Env) -> None:
    """A replace ref makes every ordinary git command read a clean commit. It
    isn't the tip, since the store would commit the difference from that one."""
    clean = env.committed("notes.md")
    git(env.state, "reset", "-q", "--hard", "HEAD~1")
    report = env.committed(OLD)
    git(env.state, "rm", "-q", OLD)
    env.committed("notes.md")
    git(env.state, "replace", report, clean)


def signed(env: Env) -> None:
    """With `log.showSignature`, git prints the check among the paths."""
    gpg = env.tmp / "gpg"
    gpg.write_text(
        '#!/bin/sh\ncase "$*" in\n'
        '*--verify*) echo "gpg: Good signature" >&2; echo "[GNUPG:] GOODSIG 1 Test";;\n'
        '*) cat >/dev/null; echo "[GNUPG:] SIG_CREATED " >&2\n'
        'echo "-----BEGIN PGP SIGNATURE-----"; echo; echo x\n'
        'echo "-----END PGP SIGNATURE-----";;\nesac\n'
    )
    gpg.chmod(0o755)
    for key, value in (("gpg.program", str(gpg)), ("commit.gpgSign", "true"),
                       ("user.signingKey", "1"), ("log.showSignature", "true")):
        git(env.state, "config", key, value)
    env.committed(OLD)


@pytest.mark.parametrize("arrange", [
    first_push, merge_adds_one, merged_side_branch, renamed, replaced, signed,
], ids=lambda f: f.__name__)
def test_a_report_git_log_leaves_out_by_default_stops_the_push(env: Env, arrange: object) -> None:
    """Each of these hid a report from a plain `git log --name-only` (C37)."""
    arrange(env)  # type: ignore[operator]

    assert_stopped(env, f"{PROJECT}: 1 report, such as {OLD}")


@pytest.mark.parametrize("deletes", [False, True])
def test_merging_an_upstream_that_holds_a_report_is_pushed(env: Env, deletes: bool) -> None:
    """The remote already has what the merge brought in. Listing it made every
    store after a `git pull` push nothing, for good (C48)."""
    with env.elsewhere() as other:
        (other / OLD).parent.mkdir(parents=True)
        (other / OLD).write_text("theirs\n")
    env.committed("notes.md")
    git(env.state, "fetch", "-q")
    git(env.state, "merge", "-q", "--no-commit", "--no-ff", "origin/main")
    if deletes:
        git(env.state, "rm", "-q", "-f", OLD)
    git(env.state, "commit", "-q", "-m", "merge")

    stored = env.store()

    assert stored.code == 0, stored.text
    assert tip(env.remote) == env.head


# --- which files count ------------------------------------------------------------------

SENSITIVE = [
    f"{RUNS}/s1-scratch/probe.py",
    f"{PROJECT}/{BRANCH}/reviews/security/scratch-s1/x",
    f"{RUNS}/s1-scratch/run.json",
    f"{RUNS}/001/sign-off.json",
    f"{PROJECT}/{BRANCH}/reviews/r1.md",
]
HELD = f"{PROJECT}/{BRANCH}/held-findings/001-3fa9c2.md"
# Review files whose project, branch, or saved folder has a name the rule reads.
AWKWARD = [
    "reviews/637-x/reviews/security/runs/001/s1.md",
    f"{PROJECT}/reviews/x/reviews/security/runs/001/s1.md",
    f"{PROJECT}/unsaved/reviews/r1.md",
    f"{PROJECT}/{BRANCH}/unsaved/reviews/security/runs/001/s1.md",
    f"{PROJECT}/{BRANCH}/unsaved/held-findings/001-3fa9c2.md",
]
# Files that can't be told from a review file by their path. A saved file's folder
# is usually source code, and a branch can be called `a/reviews/b`.
UNSURE = [
    f"{PROJECT}/{BRANCH}/unsaved/src/reviews/index.ts",
    f"{PROJECT}/{BRANCH}/unsaved/reviews/index.ts",
    f"{PROJECT}/{BRANCH}/unsaved.staging/src/reviews/index.ts",
    f"{PROJECT}/{BRANCH}/unsaved-20261215T101010123456Z/src/reviews/index.ts",
    f"{PROJECT}/feat/unsaved/reviews/r1.md",
    f"{PROJECT}/a/reviews/b/session-summary.md",
    f"{PROJECT}/a/held-findings/b/session-summary.md",
    f"{PROJECT}/a/reviews/session-summary.md",
    f"{PROJECT}/{BRANCH}/unsaved/src/Reviews/index.ts",
    "reviews/637-x/session-summary.md",
    f"{PROJECT}/reviews/x/session-summary.md",
]
ORDINARY = [
    f"{PROJECT}/{BRANCH}/unsaved/src/x.py",
    f"{PROJECT}/{BRANCH}/reviews/security/runs/001/run.json",
    "shared/reviews/security/runs/001/run.json",
    "reviews/sign-off.json",
    "shared/session-summary.md",
    "session-summary.md",
]
# Every place wfctl has kept a branch's state in this repository. The last four
# come from a `WFCTL_STATE_DIR`, whose path has no project or branch.
LAYOUTS = {
    "default": f"{PROJECT}/{BRANCH}/",
    "branch-with-a-slash": f"{PROJECT}/feat/x/",
    "project-called-reviews": "reviews/637-x/",
    "branch-called-reviews": f"{PROJECT}/reviews/x/",
    "saved-from-a-worktree": f"{PROJECT}/{BRANCH}/unsaved/",
    "pinned-at-the-top": "",
    "pinned-one-folder-in": "shared/",
    "pinned-two-folders-in": "shared/state/",
    "pinned-deeper": "shared/state/of/mine/",
}
# What a review leaves in a branch's state.
LEFT_BY_A_REVIEW = [
    "reviews/security/runs/001/s1.md",
    "reviews/security/runs/001/findings.json",
    "reviews/security/runs/s1-scratch/probe.py",
    "reviews/r1.md",
    "Reviews/security/runs/001/s1.md",
    "held-findings/001-3fa9c2.md",
]


def listed(*folders: str) -> list[str]:
    """The lines that name the files a store kept, one in each of `folders`."""
    n = len(folders)
    what = ("1 file stayed on this machine, because wfctl can't tell it from a review finding:"
            if n == 1 else
            f"{n} files stayed on this machine, because wfctl can't tell them from review findings:")
    return [f"ℹ {what}", *(f"  {folder}: 1 file" for folder in sorted(folders))]


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("left", LEFT_BY_A_REVIEW)
@pytest.mark.parametrize(("sync", "answer"), [(False, PUBLIC), (True, PRIVATE)])
def test_a_review_file_in_any_layout_is_never_sent(
    env: Env, layout: str, left: str, sync: bool, answer: Visibility,
) -> None:
    """An earlier wfctl could leave a report anywhere `WFCTL_STATE_DIR` pointed,
    so the rule has to hold for more than the folders wfctl uses today (C87)."""
    path = LAYOUTS[layout] + left
    env.sync(sync)
    env.write(path)
    handoff = env.handoff()

    kept = env.store(answer)

    assert kept.code == 0, kept.text
    assert handoff in files_at(env.remote) and path not in ever_sent(env)
    assert (env.state / path).exists()
    assert kept.lines[1:3] == listed(os.path.dirname(path))

    env.committed(path)
    stopped = env.store(answer)

    assert (stopped.lines[0], stopped.code) == (STOPPED, 1)
    assert path in stopped.text and path not in ever_sent(env)


@pytest.mark.parametrize("left", LEFT_BY_A_REVIEW)
def test_a_review_file_in_a_dir_still_pinned_is_never_sent(
    env: Env, monkeypatch: pytest.MonkeyPatch, left: str,
) -> None:
    """The same files while `WFCTL_STATE_DIR` is still set (C87)."""
    monkeypatch.setenv("WFCTL_STATE_DIR", str(env.state))
    env.write(left)
    env.write("session-summary.md")

    kept = env.store(PUBLIC)

    assert kept.code == 0, kept.text
    assert "session-summary.md" in files_at(env.remote) and left not in ever_sent(env)

    env.committed(left)

    assert env.store(PUBLIC).code == 1
    assert left not in ever_sent(env)


@pytest.mark.parametrize("path", [*SENSITIVE, HELD, *AWKWARD])
@pytest.mark.parametrize("staged", [False, True])
def test_a_sensitive_file_stays_out_of_the_commit(env: Env, path: str, staged: bool) -> None:
    """A probe script a reviewer leaves can hold the exploit it tried, and one
    named `run.json` isn't a run's record (C39, C40)."""
    env.write(path)
    if staged:
        git(env.state, "add", "-f", path)
    handoff = env.handoff()

    stored = env.store()

    assert stored.code == 0, stored.text
    assert handoff in files_at(env.remote) and path not in files_at(env.remote)
    assert git(env.state, "diff", "--cached", "--name-only") == ""
    assert (env.state / path).exists()


@pytest.mark.parametrize("path", [*SENSITIVE, HELD, *AWKWARD])
def test_a_sensitive_file_in_an_unpushed_commit_stops_the_push(env: Env, path: str) -> None:
    """C39 and C40."""
    env.committed(path)

    assert_stopped(env, f"{path.split('/')[0]}: 1 report, such as {path}")


@pytest.mark.parametrize("path", ORDINARY)
@pytest.mark.parametrize("unpushed", [False, True])
def test_a_file_outside_any_review_folder_still_syncs(env: Env, path: str, unpushed: bool) -> None:
    """The control for the files that stay. This machine has the only copy of a
    removed worktree's saved files (C82)."""
    env.write(f"{PROJECT}/{BRANCH}/events.jsonl", "{}\n")
    if unpushed:
        env.committed(path)
    else:
        env.write(path)

    stored = env.store()

    assert stored.code == 0, stored.text
    assert path in files_at(env.remote)


@pytest.mark.parametrize("path", UNSURE)
@pytest.mark.parametrize("events", [False, True])
def test_a_file_wfctl_cant_tell_from_a_report_stays_and_is_listed(
    env: Env, path: str, events: bool,
) -> None:
    """Nothing is lost while the file is still here, and a pushed report can't
    be taken back. The usual line alone would say the remote has everything
    (C82)."""
    if events:
        above = re.split("(?:^|/)(?:reviews|held-findings)/", path, flags=re.IGNORECASE)[0]
        env.write(f"{above}/events.jsonl".removeprefix("/"), "{}\n")
    env.write(path)
    handoff = env.handoff()

    stored = env.store()

    assert stored.code == 0, stored.text
    there = files_at(env.remote)
    assert handoff in there and path not in there
    assert stored.lines[-2:] == listed(os.path.dirname(path))


@pytest.mark.parametrize("path", UNSURE)
def test_a_file_wfctl_cant_tell_from_a_report_stops_the_push(env: Env, path: str) -> None:
    """The same files, in a commit the push would send."""
    env.committed(path)

    assert_stopped(env, f"{path.split('/')[0]}: 1 report, such as {path}")


@pytest.mark.parametrize(("gone", "left", "path"), [
    ("a", "a/reviews", "a/reviews/r1.md"),
    ("feat/unsaved", "feat", "feat/unsaved/reviews/r1.md"),
    ("feat/unsaved", "feat", "feat/unsaved/reviews/security/runs/s1-scratch/probe.py"),
])
def test_an_unpushed_report_stays_when_the_state_on_disk_changes(
    env: Env, gone: str, left: str, path: str,
) -> None:
    """The commit doesn't change when a branch's folder is deleted, so the
    store's answer about it can't either (C77)."""
    path = f"{PROJECT}/{path}"
    env.committed(f"{PROJECT}/{gone}/events.jsonl", path)
    assert env.store().code == 1
    shutil.rmtree(env.state / PROJECT / gone)
    env.write(f"{PROJECT}/{left}/events.jsonl", "{}\n")

    stored = env.store()

    assert (stored.lines[0], stored.code) == (STOPPED, 1)
    assert path not in ever_sent(env)


@pytest.mark.parametrize("branch", ["feat/unsaved", "feat/unsaved/x", "feat/unsaved.staging"])
@pytest.mark.parametrize("file", ["reviews/r1.md", "reviews/security/runs/s1-scratch/probe.py"])
@pytest.mark.parametrize("unpushed", [False, True])
def test_a_branch_named_like_a_save_keeps_its_review_files(
    env: Env, branch: str, file: str, unpushed: bool,
) -> None:
    """The store took `feat/unsaved` for files saved from a worktree of `feat`,
    where a `reviews` folder is usually source code, and pushed the branch's
    reports with sync off."""
    events = f"{PROJECT}/{branch}/events.jsonl"
    path = f"{PROJECT}/{branch}/{file}"
    if unpushed:
        env.committed(events, path)
        assert_stopped(env, f"{PROJECT}: 1 report, such as {path}")
        return
    env.write(events, "{}\n")
    env.write(path)
    handoff = env.handoff()

    stored = env.store()

    assert stored.code == 0, stored.text
    assert handoff in files_at(env.remote) and path not in files_at(env.remote)


def test_a_branch_that_ends_in_held_findings_stays_and_is_listed(env: Env) -> None:
    """Its handoff stays with its other state. The lines are how the user finds
    out."""
    branch = f"{PROJECT}/a/held-findings"
    env.write(f"{branch}/events.jsonl", "{}\n")
    env.write(f"{branch}/session-summary.md")

    stored = env.store()

    assert f"{branch}/session-summary.md" not in files_at(env.remote)
    assert f"  {branch}: 2 files" in stored.lines, stored.text


@pytest.mark.parametrize("also", [
    f"{PROJECT}/a/events.jsonl", f"{PROJECT}/a/reviews/security/runs/001/run.json",
])
def test_a_reviewers_own_state_dir_isnt_taken_for_a_branch(env: Env, also: str) -> None:
    """A reviewer's probe can run wfctl, which leaves an `events.jsonl` beside
    what the probe tried. Branch `a` has its own state, or a review run, so
    the folder is its review folder."""
    env.write(also, "{}\n")
    env.write(f"{PROJECT}/a/reviews/scratch-s1/events.jsonl", "{}\n")
    probe = f"{PROJECT}/a/reviews/scratch-s1/probe.py"
    env.write(probe)

    assert env.store().code == 0

    assert probe not in files_at(env.remote)


@pytest.mark.parametrize("folder", ["reviews/security/runs/001", "held-findings"])
def test_an_events_file_beside_a_report_doesnt_hide_it(env: Env, folder: str) -> None:
    """The search for the branch's `events.jsonl` went past the review folder
    and took the run's folder for the branch."""
    folder = f"{PROJECT}/a/reviews/b/{folder}"
    env.write(f"{folder}/events.jsonl", "{}\n")
    env.write(f"{folder}/s1.md")

    assert env.store().code == 0

    assert f"{folder}/s1.md" not in files_at(env.remote)


def test_a_report_in_a_branch_with_the_folders_name_still_stops_the_push(env: Env) -> None:
    """The control for an unpushed commit. The branch's log counts too, since
    its path doesn't show that it isn't a report."""
    branch = f"{PROJECT}/a/reviews/b"
    env.committed(f"{branch}/events.jsonl", f"{branch}/reviews/security/runs/001/s1.md")

    assert_stopped(env, f"{PROJECT}: 2 reports, such as {branch}/events.jsonl")


def test_every_folder_with_a_file_that_stayed_is_listed(env: Env) -> None:
    """An older wfctl's report in the state dir is named too. With one path and
    a count, the user couldn't tell which files aren't backed up (C82)."""
    for path in (OLD, UNSURE[0], f"{PROJECT}/a/reviews/b/session-summary.md"):
        env.write(path)

    stored = env.store()

    assert stored.code == 0, stored.text
    assert stored.lines[-4:] == listed(
        os.path.dirname(OLD), os.path.dirname(UNSURE[0]), f"{PROJECT}/a/reviews/b",
    )


def test_commits_counts_and_sign_offs_still_sync(env: Env) -> None:
    """The next machine reads the round count and the last reviewed commit from
    these, and none of them holds a word from a report (C40)."""
    kept = [f"{RUNS}/001/run.json", f"{PROJECT}/{BRANCH}/reviews/sign-off.json",
            f"{PROJECT}/{BRANCH}/reviews/security/last-reviewed.json"]
    for path in kept:
        env.write(path, "{}\n")

    assert env.store().code == 0

    assert set(kept) <= files_at(env.remote)


def test_a_state_repository_with_no_commits_leaves_a_report_out(env: Env) -> None:
    """Supplemental to C40. Before the first commit there's no version of a file
    to unstage it back to."""
    git(env.state, "update-ref", "-d", "refs/heads/main")
    git(env.state, "update-ref", "-d", "refs/remotes/origin/main")
    git(env.state, "rm", "-q", "-r", "--cached", ".")
    env.recreate_remote()
    env.write(OLD)

    stored = env.store()

    assert stored.code == 0, stored.text
    assert files_at(env.remote) == {"README.md"}


# --- when git can't list them -------------------------------------------------------------


@pytest.mark.parametrize(("body", "said"), [
    ('echo "fatal: bad object" >&2; exit 128', "`git log` failed"),
    (r"""printf '/%040d\0\nZ\0notes.md\0' 1; exit 0""", "Z"),
], ids=["log fails", "unknown status"])
def test_a_list_of_unpushed_files_wfctl_cant_read_stops_the_push(
    env: Env, body: str, said: str,
) -> None:
    """A failed `git log` prints nothing, which reads the same as no reports
    (C61)."""
    sha = env.committed(OLD)
    before = tip(env.remote)

    stored = env.store(wrapper=f'case " $* " in *" log "*) {body};; esac')

    assert stored.code == 1
    assert stored.lines[0].startswith("⚠ nothing was pushed, because ") and said in stored.lines[0]
    assert (env.head, tip(env.remote)) == (sha, before)


def test_the_list_gives_the_commit_that_changed_each_file(env: Env) -> None:
    """A pinned state dir's line names the commit, so it has to be the right
    one. A name that isn't UTF-8 raised before the store could say anything
    (C61)."""
    start = env.head
    latin = os.fsdecode(b"caf\xe9.md")
    (env.state / latin).write_text("x\n")
    git(env.state, "add", "-A")
    git(env.state, "commit", "-q", "-m", "a name in latin-1")
    ordinary = env.head
    side_branch(env, "side.md")
    git(env.state, "merge", "-q", "--no-commit", "--no-ff", "side")
    merge = env.committed(OLD)
    run = _state_store.Run(_state_store._git_in(str(env.state)), str(env.state), str(env.state))

    found = _state_store._outgoing_files(run, start, merge)

    assert isinstance(found, list)
    assert {(latin, ordinary), (OLD, merge)} <= set(found)


# --- review commit bundles (#1121) --------------------------------------------------------

BUNDLES = [
    f"{PROJECT}/{BRANCH}/kept-review-heads/heads.bundle",
    f"{PROJECT}/{BRANCH}/kept-review-heads/heads.bundle.lock",
    "kept-review-heads/heads.bundle",
    # The state dir can be pinned onto `kept-review-heads/` itself.
    "heads.bundle", "heads.bundle.tmp",
]


@pytest.mark.parametrize("path", BUNDLES)
def test_a_review_commit_bundle_stays_out_of_the_commit(env: Env, path: str) -> None:
    """A bundle holds the commits a rebase discarded, which the user may have
    discarded because of what's in them."""
    env.write(path)
    git(env.state, "add", "-f", path)
    handoff = env.handoff()

    stored = env.store()

    assert stored.code == 0, stored.text
    assert handoff in files_at(env.remote)
    assert path not in git(env.state, "ls-tree", "-r", "--name-only", "main").splitlines()


@pytest.mark.parametrize("path", BUNDLES)
def test_a_bundle_in_an_unpushed_commit_stops_the_push(env: Env, path: str) -> None:
    """The same rule as for a report, since a push can't be taken back."""
    before = tip(env.remote)
    env.committed(path)

    stored = env.store()

    assert stored.code == 1 and path in stored.text
    assert tip(env.remote) == before


@pytest.mark.parametrize("path", [
    f"{PROJECT}/{BRANCH}/heads.bundle", f"{PROJECT}/{BRANCH}/kept-review-heads/note.md",
])
def test_other_files_near_a_bundle_still_sync(env: Env, path: str) -> None:
    """The control: the rule names the bundle, not the folder or the name
    anywhere."""
    env.write(path)

    assert env.store().code == 0

    assert path in files_at(env.remote)
