"""Each checkout that writes a private report leaves a mark beside it (#1175).

The store sends no report, so nothing reads the marks yet. A report written
today with no mark, or with a wrong one, couldn't be told apart from another
project's once reports can sync, so the writers still have to leave them.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.state_repo import PROJECT, Env, another_project, make_env
from tests.test_review import git
from wfctl.cli import app
from wfctl.core import checkout_id, private_root, recorded_checkouts

pytestmark = pytest.mark.usefixtures("ask_rules_installed")


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    return make_env(tmp_path, monkeypatch)


def hold() -> None:
    held = CliRunner().invoke(app, ["review", "hold", "--title", "t"], input="details\n")
    assert held.exit_code == 0, held.output


def marks(folder: Path) -> set[str]:
    return {name for name, _ in recorded_checkouts(folder)}


def test_two_checkouts_with_one_folder_name_each_leave_a_mark(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`~/work/api` and `~/oss/api` share one private folder, and only one of
    them may allow sync (C44)."""
    env.review()
    theirs = another_project(env, monkeypatch, PROJECT)
    hold()

    ids = {checkout_id(env.repo), checkout_id(theirs.repo)}
    assert len(ids) == 2 and None not in ids
    assert marks(env.private) == ids


def test_a_checkout_with_no_id_is_marked_as_unknown(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A read-only `.git` gives a checkout no ID. With no mark at all, its
    finding was taken for the other checkout's."""
    env.review()
    theirs = another_project(env, monkeypatch, PROJECT)
    (theirs.repo / ".git").chmod(0o555)
    try:
        hold()
    finally:
        (theirs.repo / ".git").chmod(0o755)

    assert marks(env.private) == {checkout_id(env.repo), "unknown"}


def test_reports_from_before_the_marks_were_deleted_are_marked_as_unknown(env: Env) -> None:
    """The next review's mark named only its own checkout, which claimed every
    older report."""
    env.review()
    shutil.rmtree(env.private / ".written-by")
    env.new_review()

    assert marks(env.private) == {checkout_id(env.repo), "unknown"}


@pytest.mark.parametrize("path", [
    "b/held-findings/001.md", "reviews/b/held-findings/001.md", "kept-review-heads/heads.bundle",
])
def test_another_branchs_files_dont_make_a_first_review_unknown(env: Env, path: str) -> None:
    """The control for deleted marks: another branch's folder and #1121's
    bundle can be there before this branch's first review."""
    other = env.private / path
    other.parent.mkdir(parents=True)
    other.write_text("x\n")
    env.review()

    assert marks(env.private) == {checkout_id(env.repo)}


def test_a_copied_checkout_has_an_id_of_its_own(env: Env) -> None:
    """`cp -r` copies the file the ID is read from, and the copy can point at
    another project."""
    env.review()
    copy = env.tmp / "copy" / PROJECT
    shutil.copytree(env.repo, copy, symlinks=True)

    assert checkout_id(copy) not in (None, checkout_id(env.repo))


def test_every_worktree_of_one_checkout_shares_its_id(env: Env) -> None:
    """Most reviews run in a worktree, and the ID stays when the checkout
    moves on the same disk."""
    env.review()
    own = checkout_id(env.repo)
    worktree = env.tmp / "wt" / "638-y"
    git(env.repo, "worktree", "add", "-q", "-b", "638-y", str(worktree))
    assert own is not None and checkout_id(worktree) == own

    (env.tmp / "moved").mkdir()
    assert checkout_id(env.repo.rename(env.tmp / "moved" / PROJECT)) == own


@pytest.mark.parametrize(("branch", "folders"), [
    ("a/reviews/b", ["a", "a/reviews/b"]), ("a/reviews", ["a", "a/reviews"]),
    ("feat/unsaved", ["feat/unsaved"]), ("reviews/x", ["reviews/x"]),
])
def test_a_mark_is_left_in_every_folder_that_could_be_the_branchs(
    env: Env, branch: str, folders: list[str],
) -> None:
    """The path alone can name more than one (C78)."""
    git(env.repo, "checkout", "-q", "-b", branch)
    env.review()

    for folder in folders:
        assert marks(private_root() / PROJECT / folder) == {checkout_id(env.repo)}, folder
