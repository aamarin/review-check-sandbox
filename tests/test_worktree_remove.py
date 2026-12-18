"""Tests for `wfctl hook worktree-remove`, the command workmux runs before it deletes a worktree.

Every test builds a real repository and worktree, since what the hook decides
comes from what git reports.
"""
from __future__ import annotations

import shlex
import types
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.test_archive_unsaved import Repo, make_repo
from tests.test_spec_copy import make_bare_worktree
from tests.test_spec_store import BRANCH, _git, _remote_files, _store_setup, _write
from tests.test_spec_store import _store as store_once
from wfctl.cli import app
from wfctl.core import resolve_agent_dir

runner = CliRunner()


@pytest.fixture
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The branch's state dir, outside the worktree being removed."""
    # `make_repo` builds the repository after this, so the path is spelled out.
    d = tmp_path / "state" / "main" / "40-feature"
    d.mkdir(parents=True)
    monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)
    monkeypatch.delenv("WM_WORKTREE_PATH", raising=False)
    monkeypatch.delenv("WM_HANDLE", raising=False)
    return d


def _spec(worktree: Path, **files: str) -> Path:
    spec_dir = worktree / "specs" / "40-feature"
    spec_dir.mkdir(parents=True)
    for name, text in files.items():
        (spec_dir / name).write_text(text)
    return spec_dir


def _remove(repo: Repo, *extra: str, name: str = "worktree-remove") -> tuple[int, str]:
    args = ["hook", name] if name == "worktree-remove" else [name]
    result = runner.invoke(app, [*args, str(repo.worktree), repo.branch, *extra])
    return result.exit_code, result.output


def test_a_clean_worktree_copies_its_spec_files_and_saves_untracked_files(
    tmp_path: Path, state_dir: Path
) -> None:
    """The ordinary removal: both copies are made and the hook lets workmux go on (FR-001)."""
    repo = make_repo(tmp_path)
    _spec(repo.worktree, **{"spec.md": "s\n"})
    (repo.worktree / "notes.md").write_text("notes\n")

    code, out = _remove(repo)

    assert code == 0, out
    assert (repo.main / "specs" / "40-feature" / "spec.md").read_text() == "s\n"
    assert (state_dir / "unsaved" / "notes.md").read_text() == "notes\n"
    assert "✓ copied 1 spec file" in out
    assert "✓ saved" in out


def test_differing_spec_files_and_an_uncommitted_edit_are_both_listed(
    tmp_path: Path, state_dir: Path
) -> None:
    """A person who fixes the first finding and reruns to meet the second has been refused twice."""
    repo = make_repo(tmp_path)
    _spec(repo.worktree, **{"spec.md": "mine\n", "plan.md": "p\n"})
    dest = repo.main / "specs" / "40-feature"
    dest.mkdir(parents=True)
    (dest / "spec.md").write_text("theirs\n")
    (repo.worktree / "README.md").write_text("edited\n")
    (repo.worktree / "notes.md").write_text("notes\n")

    code, out = _remove(repo)

    assert code == 1
    assert "uncommitted edits:" in out and "README.md" in out
    assert "holds different spec files:" in out
    assert "wfctl store specs --overwrite" in out
    assert "git worktree remove --force" in out
    assert not (dest / "plan.md").exists(), "a stopped removal must copy nothing (FR-002)"
    assert not (state_dir / "unsaved").exists()


def test_the_stop_block_names_differing_files_whatever_store_specs_prints(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The hook once built this block by trimming the lines `store specs` prints.

    Rewording those lines then changed what the hook printed when it stopped a
    removal, and no test of the hook noticed (#610). The block is now built from
    the result's fields, so reworded lines must leave it as it was.
    """
    from wfctl.session import _spec_copy

    real = _spec_copy.copy_out

    def reworded(*args: object, **kwargs: object) -> _spec_copy.CopyResult:
        result = real(*args, **kwargs)  # type: ignore[arg-type]
        result.lines = ["✗ something else entirely"]
        return result

    # The package, not `_spec_copy`: the removal command calls `copy_out`
    # through `wfctl.session`, which keeps its own reference once read, so a
    # patch on the module would be skipped here and outlive this test there.
    monkeypatch.setattr("wfctl.session.copy_out", reworded)
    repo = make_repo(tmp_path)
    _spec(repo.worktree, **{"spec.md": "mine\n"})
    dest = repo.main / "specs" / "40-feature"
    dest.mkdir(parents=True)
    (dest / "spec.md").write_text("theirs\n")

    code, out = _remove(repo)

    assert code == 1
    assert f"  {dest} holds different spec files:" in out
    assert "\n    spec.md\n" in out
    assert "      -theirs" in out and "      +mine" in out
    assert "something else entirely" not in out


def test_an_empty_spec_dir_is_not_reported_as_already_copied(
    tmp_path: Path, state_dir: Path
) -> None:
    """Nothing was copied because there was nothing to copy, and "already" claimed a copy nobody made (#612)."""
    repo = make_repo(tmp_path)
    spec_dir = _spec(repo.worktree)

    code, out = _remove(repo)

    assert code == 0, out
    assert f"ℹ spec dir {spec_dir} is empty, nothing to copy" in out
    assert "already" not in out


def test_an_uncommitted_edit_alone_copies_no_spec_files(tmp_path: Path, state_dir: Path) -> None:
    """Copying before the other checks run would leave files behind for a removal that never happened (FR-002)."""
    repo = make_repo(tmp_path)
    _spec(repo.worktree, **{"spec.md": "s\n"})
    (repo.worktree / "README.md").write_text("edited\n")

    code, out = _remove(repo)

    assert code == 1
    assert "wfctl store specs --overwrite" not in out, "the keep route is for differing spec files only"
    assert not (repo.main / "specs").exists()


def test_a_layout_with_no_main_checkout_saves_the_spec_dir_under_unsaved(
    tmp_path: Path, state_dir: Path
) -> None:
    """With nowhere to copy to, the spec files travel with the unsaved work (FR-032)."""
    worktree = make_bare_worktree(tmp_path)
    # A bare repository has no checkout, so the project takes its parent's name.
    state_dir = resolve_agent_dir(worktree, "40-feature")
    _spec(worktree, **{"spec.md": "s\n"})
    repo = Repo(remote=tmp_path, main=tmp_path, worktree=worktree, branch="40-feature")

    code, out = _remove(repo)

    assert code == 0, out
    assert (state_dir / "unsaved" / "specs" / "40-feature" / "spec.md").read_text() == "s\n"


def test_a_listed_specs_folder_leaves_the_spec_dir_to_the_copy_out(
    tmp_path: Path, state_dir: Path
) -> None:
    """The spec dir goes to the main checkout, and the rest of `specs/` to `unsaved/` (#611).

    Leaving it out of `unsaved/` is safe only because the copy-out puts it in
    the main checkout first, so the two halves are asserted together.
    """
    repo = make_repo(tmp_path)
    (repo.worktree / "wfctl.json").write_text('{"save_on_remove": ["specs/"]}')
    (repo.worktree / ".gitignore").write_text("specs/\n")
    _git(repo.worktree, "add", "wfctl.json", ".gitignore")
    _git(repo.worktree, "commit", "-m", "chore: declare save_on_remove")
    _git(repo.worktree, "push", "origin", repo.branch)
    _spec(repo.worktree, **{"spec.md": "s\n"})
    (repo.worktree / "specs" / "scratch.md").write_text("scratch\n")

    code, out = _remove(repo)

    assert code == 0, out
    assert (repo.main / "specs" / "40-feature" / "spec.md").read_text() == "s\n"
    assert (state_dir / "unsaved" / "specs" / "scratch.md").read_text() == "scratch\n"
    assert not (state_dir / "unsaved" / "specs" / "40-feature").exists()


def test_a_listed_specs_folder_keeps_the_spec_dir_when_there_is_no_main_checkout(
    tmp_path: Path, state_dir: Path
) -> None:
    """A listed `specs/` leaves the spec dir out of its copy, since the spec dir is saved separately (#611).

    With no main checkout, that separate save is this same `unsaved/` copy, so
    leaving it out of both would delete the spec files with the worktree.
    """
    worktree = make_bare_worktree(tmp_path)
    # A bare repository has no checkout, so the project takes its parent's name.
    state_dir = resolve_agent_dir(worktree, "40-feature")
    _spec(worktree, **{"spec.md": "s\n"})
    (worktree / "specs" / "scratch.md").write_text("scratch\n")
    (worktree / "wfctl.json").write_text('{"save_on_remove": ["specs/"]}')
    repo = Repo(remote=tmp_path, main=tmp_path, worktree=worktree, branch="40-feature")

    code, out = _remove(repo)

    assert code == 0, out
    assert (state_dir / "unsaved" / "specs" / "40-feature" / "spec.md").read_text() == "s\n"
    assert (state_dir / "unsaved" / "specs" / "scratch.md").read_text() == "scratch\n"


@pytest.mark.parametrize("name", ["archive-specs", "archive-story"])
def test_the_former_names_do_the_same_work(tmp_path: Path, state_dir: Path, name: str) -> None:
    """Repositories whose `.workmux.yaml` predates the rename must still be able to remove a worktree."""
    repo = make_repo(tmp_path)
    _spec(repo.worktree, **{"spec.md": "s\n"})
    (repo.worktree / "notes.md").write_text("notes\n")

    code, out = _remove(repo, name=name)

    assert code == 0, out
    assert (repo.main / "specs" / "40-feature" / "spec.md").is_file()
    assert (state_dir / "unsaved" / "notes.md").is_file()
    assert ("invoked as `archive-story`" in out) == (name == "archive-story")
    assert "wfctl hook worktree-remove" in out or name == "archive-specs"


def test_archive_specs_prints_no_notice(tmp_path: Path, state_dir: Path) -> None:
    repo = make_repo(tmp_path)

    _, out = _remove(repo, name="archive-specs")

    assert "invoked as" not in out


def test_an_unexpected_error_warns_and_lets_the_removal_go_on(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bug here must not strand a worktree, since a failing hook is what aborts a removal."""
    repo = make_repo(tmp_path)

    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("disk on fire")

    monkeypatch.setattr("wfctl.session.check_unsaved", boom)

    code, out = _remove(repo)

    assert code == 0
    assert "worktree-remove failed (disk on fire) — continuing so the removal is not blocked" in out


def test_a_state_dir_that_cannot_be_created_stops_the_removal(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Creating the state dir ran outside the save's `try`, so a failure there fell into the catch-all.

    The catch-all exits 0, which let the removal delete untracked files that had
    not been saved.
    """
    repo = make_repo(tmp_path)
    (repo.worktree / "notes.md").write_text("notes\n")

    def unwritable(*_a: object, **_k: object) -> Path:
        raise OSError("read-only file system")

    monkeypatch.setattr("wfctl.cli.resolve_agent_dir", unwritable)

    code, out = _remove(repo)

    assert code == 1, out
    assert "couldn't save unsaved files (read-only file system)" in out
    assert "continuing so the removal is not blocked" not in out


def test_a_manifest_that_will_not_parse_does_not_skip_the_checks(
    tmp_path: Path, state_dir: Path
) -> None:
    """Looking up the spec dir reads the manifest, and it raised before any check ran.

    The catch-all exits 0, so a worktree with an uncommitted edit was removed
    unchecked because of a lookup the checks don't need.
    """
    repo = make_repo(tmp_path)
    (repo.worktree / ".wf-skills-manifest.json").write_text("{not json")
    (repo.worktree / "README.md").write_text("edited, never committed\n")

    code, out = _remove(repo)

    assert code == 1, out
    assert "couldn't find the spec dir" in out
    assert "uncommitted edits:" in out
    assert "README.md" in out


def test_a_comparison_that_fails_is_listed_beside_the_refusals_already_found(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An exception from the dry-run copy-out reached the catch-all and threw the refusals away."""
    repo = make_repo(tmp_path)
    (repo.worktree / "README.md").write_text("edited, never committed\n")

    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("cannot compare")

    monkeypatch.setattr("wfctl.session.copy_out", boom)

    code, out = _remove(repo)

    assert code == 1, out
    assert "uncommitted edits:" in out
    assert "couldn't compare spec files:" in out
    assert "cannot compare" in out


def test_a_non_git_checkout_still_exits_zero(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`get_repo_root` raises SystemExit, which `except Exception` alone does not catch."""

    def not_a_repo() -> Path:
        raise SystemExit("wfctl: not a git repository")

    monkeypatch.setattr("wfctl.cli.get_repo_root", not_a_repo)

    result = runner.invoke(app, ["hook", "worktree-remove"])

    assert result.exit_code == 0
    assert "worktree-remove failed" in result.output


def test_a_missing_worktree_is_reported_and_does_not_fail(tmp_path: Path, state_dir: Path) -> None:
    result = runner.invoke(app, ["hook", "worktree-remove", str(tmp_path / "gone")])

    assert result.exit_code == 0
    assert "no worktree" in result.output


def test_explicit_arguments_win_over_the_environment(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """workmux passes both positionally, and they must beat `WM_*` and the current directory."""
    repo = make_repo(tmp_path)
    (tmp_path / "other").mkdir()
    other = make_repo(tmp_path / "other")
    _spec(repo.worktree, **{"spec.md": "s\n"})
    monkeypatch.setenv("WM_WORKTREE_PATH", str(other.worktree))
    monkeypatch.setenv("WM_HANDLE", "999-other")

    code, out = _remove(repo)

    assert code == 0, out
    assert (repo.main / "specs" / "40-feature" / "spec.md").is_file()


def test_the_manual_route_survives_a_path_with_spaces(tmp_path: Path, state_dir: Path) -> None:
    """The route is meant to be pasted, so a space in the path has to arrive as one argument."""
    spaced = tmp_path / "a dir with spaces"
    spaced.mkdir()
    repo = make_repo(spaced)
    (repo.worktree / "README.md").write_text("edited\n")

    _, out = _remove(repo)

    line = next(ln for ln in out.splitlines() if "git worktree remove" in ln)
    parsed = shlex.split(line.split("git worktree remove --force", 1)[1].split("&&")[0])
    assert parsed == [str(repo.worktree)]


def test_a_path_with_brackets_is_printed_intact(tmp_path: Path, state_dir: Path) -> None:
    """`[draft]` is legal in a file name, and rich would read it as a style tag and drop it."""
    repo = make_repo(tmp_path)
    (repo.worktree / "[draft] notes.md").write_text("n\n")

    code, out = _remove(repo)

    assert code == 0, out
    assert "[draft] notes.md" in out


def test_a_numbered_archive_from_an_earlier_removal_is_left_alone(
    tmp_path: Path, state_dir: Path
) -> None:
    """The old `archive/` folder is history now, and nothing reads or rewrites it (FR-033)."""
    repo = make_repo(tmp_path)
    old = state_dir / "archive"
    old.mkdir()
    (old / "2-spec.md").write_text("old\n")

    code, _ = _remove(repo)

    assert code == 0
    assert (old / "2-spec.md").read_text() == "old\n"


def test_neither_former_name_is_listed_but_the_hook_group_lists_worktree_remove() -> None:
    """The aliases are a compatibility shim, not a second supported spelling (FR-008)."""
    top = runner.invoke(app, ["--help"]).output
    hook = runner.invoke(app, ["hook", "--help"]).output

    assert "archive-specs" not in top
    assert "archive-story" not in top
    assert "worktree-remove" in hook


# --- Removal stores a spec dir that lives outside the worktree ----------------
#
# The fixtures are a real spec store with a bare remote, from
# `test_spec_store.py`, and a code repository beside it. Everything sits under
# `tmp_path`, and the worktree is passed by path, so the spec store is outside
# it without leaving the directory the remote guard in `conftest.py` allows.


def _removal(monkeypatch: pytest.MonkeyPatch, env: types.SimpleNamespace) -> tuple[int, str]:
    """The removal hook run the way `pre_remove` runs it, with the worktree and
    handle as arguments and the spec store pinned."""
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(env.here))
    monkeypatch.setenv("WFCTL_BRANCH", BRANCH)
    result = runner.invoke(app, ["hook", "worktree-remove", str(env.project), BRANCH])
    return result.exit_code, result.output


def test_removal_stores_what_the_branch_wrote_after_its_last_store(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-022 and User Story 2. Removal used to call a spec dir outside the
    worktree durable without asking git, so a review report written after the
    last store was left uncommitted and the output said it was safe."""
    env = _store_setup(tmp_path)
    _write(env.spec_dir, "spec.md")
    assert store_once(env).outcome == "stored"
    _write(env.spec_dir, "reviews/panel-1.md")

    code, out = _removal(monkeypatch, env)

    sha = _git(env.here, "rev-parse", "--short", "HEAD").strip()
    assert code == 0, out
    assert f"✓ stored 1 file → origin/specs-trunk ({sha})" in out
    assert f"{BRANCH}/reviews/panel-1.md" in _remote_files(env.remote)
    assert "durable" not in out.lower()


def test_removal_of_a_stored_spec_dir_says_so_and_pushes_nothing(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """User Story 2, scenario 2. Most removals come after `/store-specs` ran,
    and one that committed or pushed again would add an empty commit to the
    spec store's history every time a worktree goes."""
    env = _store_setup(tmp_path)
    _write(env.spec_dir, "spec.md")
    store_once(env)
    remote_head = _git(env.remote, "rev-parse", "specs-trunk")

    code, out = _removal(monkeypatch, env)

    assert code == 0, out
    assert "✓ spec dir already stored on origin/specs-trunk" in out
    assert _git(env.remote, "rev-parse", "specs-trunk") == remote_head


def test_a_failed_push_at_removal_warns_and_lets_removal_go_ahead(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-021. `store specs` exits 1 here, and the `pre_remove` hook stops a
    removal on any non-zero exit. The commit stays in the spec store on disk,
    so stopping the removal would protect nothing and strand the worktree."""
    env = _store_setup(tmp_path)
    _write(env.spec_dir, "spec.md")
    env.remote.rename(env.remote.with_name("remote-away.git"))

    code, out = _removal(monkeypatch, env)

    assert code == 0, out
    assert "⚠ committed 1 file, not pushed — origin/specs-trunk is unreachable" in out
    assert _git(env.here, "log", "-1", "--format=%s").startswith("specs(359):")


def test_a_merge_refused_at_removal_warns_and_leaves_the_local_edit(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-021. Another branch's unstored edit to a file the remote changed
    stops the merge, which no retry of this removal can fix. The edit is that
    branch's work, so the store must leave it exactly as it was."""
    env = _store_setup(tmp_path)
    (env.there / "100" / "spec.md").write_text("100 as edited there\n")
    _git(env.there, "commit", "-am", "specs(100): there")
    _git(env.there, "push")
    (env.here / "100" / "spec.md").write_text("100, not stored yet\n")
    _write(env.spec_dir, "spec.md")

    code, out = _removal(monkeypatch, env)

    assert code == 0, out
    assert any(line.startswith("✗ ") for line in out.splitlines()), out
    assert (env.here / "100" / "spec.md").read_text() == "100, not stored yet\n"
    assert not (env.here / ".git" / "MERGE_HEAD").exists()


def test_a_lock_timeout_at_removal_warns_and_lets_removal_go_ahead(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-021. Another store holding the lock is the ordinary case when two
    worktrees are removed together, and the files wait in the spec store for
    the next store either way. The result is built by hand, since this test
    is about what removal does with a `locked` outcome and not about the lock."""
    from wfctl import _spec_store

    env = _store_setup(tmp_path)
    _write(env.spec_dir, "spec.md")
    found = _spec_store.layout(env.here, env.project)

    def locked(spec_dir: object, branch: str, repo_root: object) -> _spec_store.StoreResult:
        return _spec_store.StoreResult("locked", branch, str(spec_dir), False, found)

    monkeypatch.setattr(_spec_store, "store", locked)

    code, out = _removal(monkeypatch, env)

    assert code == 0, out
    assert locked(env.spec_dir, BRANCH, env.project).exit_code == 1
    assert any(line.startswith("✗ ") for line in out.splitlines()), out


def test_a_stored_spec_dir_still_leaves_the_untracked_files_saved(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The store and the save of untracked files both run on one removal. A
    later edit that moved the save under the copy-out branch would leave a
    spec store user's untracked files to be deleted with the worktree."""
    env = _store_setup(tmp_path)
    state_dir = resolve_agent_dir(env.project, BRANCH)
    _write(env.spec_dir, "spec.md")
    (env.project / "notes.md").write_text("notes\n")

    code, out = _removal(monkeypatch, env)

    assert code == 0, out
    assert "✓ stored 1 file → origin/specs-trunk" in out
    assert (state_dir / "unsaved" / "notes.md").read_text() == "notes\n"
    assert not (state_dir / "unsaved" / "specs").exists()


def test_a_store_that_raises_still_saves_the_untracked_files(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The store runs git and the network before the save. An exception it
    does not catch, such as a decode error on a file name, reached the hook's
    catch-all, which exits 0 without saving, and workmux then deleted the
    untracked files."""
    from wfctl import _spec_store

    env = _store_setup(tmp_path)
    state_dir = resolve_agent_dir(env.project, BRANCH)
    _write(env.spec_dir, "spec.md")
    (env.project / "notes.md").write_text("notes\n")

    def raises(spec_dir: object, branch: str, repo_root: object) -> _spec_store.StoreResult:
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(_spec_store, "store", raises)

    code, out = _removal(monkeypatch, env)

    assert code == 0, out
    assert f"⚠ couldn't store {env.spec_dir}" in out
    assert (state_dir / "unsaved" / "notes.md").read_text() == "notes\n"


def test_a_removal_run_in_the_main_checkout_goes_ahead(tmp_path: Path, state_dir: Path) -> None:
    """The main checkout is never removed, so its own spec dir is safe. The
    copy-out and the store once disagreed about it, and the hook stopped with
    a route ending in `git branch -D main`."""
    repo = make_repo(tmp_path)
    _spec(repo.main, **{"spec.md": "s\n"})

    result = runner.invoke(app, ["hook", "worktree-remove", str(repo.main), repo.branch])

    assert result.exit_code == 0, result.output
    assert "git worktree remove" not in result.output


def test_the_spec_dir_line_survives_a_path_containing_markup(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`[` is legal in a directory name, and rich reads it as a style tag. The
    line exists to name a location, so a silently truncated path is worse
    than no line at all."""
    repo = make_repo(tmp_path)
    outside = tmp_path / "outside[bold]root"
    spec_dir = outside / repo.branch
    _write(spec_dir, "spec.md")
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(outside))

    code, out = _remove(repo)

    assert code == 0, out
    assert str(spec_dir) in out, "the path was mangled by markup parsing"


def test_a_plain_folder_outside_the_worktree_is_copied_whole_into_the_state_dir(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#56. A spec root that is no git repository survives the removal, but no
    other copy of it exists. The copy keeps the folder's structure so it can be
    copied back, and the line names the path so it can't be told apart from a
    failed lookup (FR-022)."""
    repo = make_repo(tmp_path)
    outside = tmp_path / "outside-specs"
    spec_dir = outside / repo.branch
    _write(spec_dir, "spec.md")
    _write(spec_dir, "checklists/review.md")
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(outside))

    code, out = _remove(repo)

    assert code == 0, out
    assert f"ℹ {spec_dir} is not in a spec store — copying it with the unsaved work" in out
    assert "not backed up anywhere" not in out
    assert "durable" not in out.lower()
    saved = state_dir / "unsaved" / repo.branch
    assert (saved / "spec.md").read_text() == (spec_dir / "spec.md").read_text()
    assert (saved / "checklists" / "review.md").is_file()
    assert (spec_dir / "spec.md").is_file(), "the copy must leave the original where it was"


def test_a_plain_folder_that_cannot_be_copied_stops_the_removal(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#56. The copy is a local step, so a failure means something is wrong on
    this machine. It also shares one save with the untracked files, which the
    removal would delete, so letting it go ahead loses them too."""
    repo = make_repo(tmp_path)
    outside = tmp_path / "outside-specs"
    spec_dir = outside / repo.branch
    _write(spec_dir, "spec.md")
    (repo.worktree / "notes.md").write_text("notes\n")
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(outside))
    (spec_dir / "spec.md").chmod(0)
    try:
        code, out = _remove(repo)
    finally:
        (spec_dir / "spec.md").chmod(0o644)

    assert code == 1, out
    assert "couldn't save unsaved files" in out and "removal stopped" in out
    assert not (state_dir / "unsaved").exists()


def test_a_relative_spec_root_is_copied_into_unsaved_and_nowhere_else(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`WFCTL_SPEC_DIR` is used as written, so `../specs` gives a relative spec
    dir. The save read it as a path inside the worktree and copied it beside
    `unsaved/`, where the next removal of the branch failed on the folder it
    left behind."""
    repo = make_repo(tmp_path)
    spec_dir = tmp_path / "outside-specs" / repo.branch
    _write(spec_dir, "spec.md")
    monkeypatch.chdir(repo.worktree)
    monkeypatch.setenv("WFCTL_SPEC_DIR", "../outside-specs")

    code, out = _remove(repo)

    assert code == 0, out
    assert (state_dir / "unsaved" / repo.branch / "spec.md").is_file()
    assert not (state_dir / "outside-specs").exists()


def test_an_unreadable_plain_folder_stops_the_removal(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`os.walk` skips a folder it can't read, so without a check the folder
    reads as empty and is left out of the save with nothing said."""
    repo = make_repo(tmp_path)
    outside = tmp_path / "outside-specs"
    spec_dir = outside / repo.branch
    _write(spec_dir, "spec.md")
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(outside))
    spec_dir.chmod(0)
    try:
        code, out = _remove(repo)
    finally:
        spec_dir.chmod(0o755)

    assert code == 1, out
    assert "removal stopped" in out


def test_an_empty_plain_folder_saves_nothing(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An `unsaved/` holding one empty folder reads as a save, and writing it
    moves the branch's earlier save aside (FR-022)."""
    repo = make_repo(tmp_path)
    outside = tmp_path / "outside-specs"
    (outside / repo.branch / "checklists").mkdir(parents=True)
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(outside))

    code, out = _remove(repo)

    assert code == 0, out
    assert "no unsaved files to keep" in out
    assert not (state_dir / "unsaved").exists()


def test_a_state_dir_under_a_symlink_loop_still_stops_the_removal(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Before Python 3.13 `resolve()` raises RuntimeError on a symlink loop.
    Raised from the overlap check, it reached the hook's catch-all, which let
    the removal go ahead and delete the untracked files the save never got to."""
    repo = make_repo(tmp_path)
    outside = tmp_path / "outside-specs"
    _write(outside / repo.branch, "spec.md")
    (repo.worktree / "notes.md").write_text("notes\n")
    (tmp_path / "loop-a").symlink_to(tmp_path / "loop-b")
    (tmp_path / "loop-b").symlink_to(tmp_path / "loop-a")
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(outside))
    monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "loop-a" / "state"))

    code, out = _remove(repo)

    assert code == 1, out
    assert "removal stopped" in out


def test_a_state_dir_inside_the_plain_folder_is_named_and_not_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The copy would land inside the folder it is copying."""
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.delenv("WM_WORKTREE_PATH", raising=False)
    monkeypatch.delenv("WM_HANDLE", raising=False)
    repo = make_repo(tmp_path)
    outside = tmp_path / "outside-specs"
    spec_dir = outside / repo.branch
    _write(spec_dir, "spec.md")
    state = spec_dir / "state"
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(outside))
    monkeypatch.setenv("WFCTL_STATE_DIR", str(state))

    code, out = _remove(repo)

    assert code == 0, out
    assert f"⚠ {spec_dir} is not backed up anywhere, and no copy is saved" in out
    assert not list(state.rglob("unsaved"))


def test_a_plain_folder_inside_the_state_dir_is_named_and_not_copied(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#56. The save clears `unsaved.staging/` and moves `unsaved/` aside, so a
    spec dir under either would be deleted or moved by its own backup. The line
    says why nothing was copied, so the folder is not mistaken for backed up."""
    repo = make_repo(tmp_path)
    outside = state_dir / "specs"
    spec_dir = outside / repo.branch
    _write(spec_dir, "spec.md")
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(outside))

    code, out = _remove(repo)

    assert code == 0, out
    assert f"⚠ {spec_dir} is not backed up anywhere, and no copy is saved" in out
    assert not (state_dir / "unsaved").exists()


@pytest.mark.parametrize("folder", ["unsaved", "unsaved.staging"])
def test_a_plain_folder_inside_the_save_folders_stops_the_removal(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch, folder: str,
) -> None:
    """#56, from review. Leaving the spec dir out of the save was not enough:
    the worktree's untracked files still run the save, which clears
    `unsaved.staging/` and moves `unsaved/` aside, taking the spec dir with it
    while the hook said no copy was saved."""
    repo = make_repo(tmp_path)
    outside = state_dir / folder / "specs"
    spec_dir = outside / repo.branch
    _write(spec_dir, "spec.md")
    (repo.worktree / "notes.md").write_text("notes\n")
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(outside))

    code, out = _remove(repo)

    assert code == 1, out
    assert f"✗ {spec_dir} is inside the folder wfctl saves into" in out
    assert (spec_dir / "spec.md").is_file()


def test_a_spec_dir_inside_the_worktree_is_copied_out_and_never_committed(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Research R11. A spec dir inside the worktree is #40's copy-out. A commit
    there would find the code repository and land on the code's branch, so the
    spec store must never run for it."""
    from wfctl import _spec_store

    def no_store(*args: object) -> None:
        pytest.fail("removal ran the store for a spec dir inside the worktree")

    monkeypatch.setattr(_spec_store, "store", no_store)
    repo = make_repo(tmp_path)
    _spec(repo.worktree, **{"spec.md": "s\n"})

    code, out = _remove(repo)

    assert code == 0, out
    assert (repo.main / "specs" / "40-feature" / "spec.md").read_text() == "s\n"


# --- the worktree-span event (#828) -------------------------------------------

def _spans(state: Path) -> list[dict]:
    import json

    log = state / "events.jsonl"
    if not log.exists():
        return []
    lines = [json.loads(line) for line in log.read_text().splitlines()]
    return [e for e in lines if e["event"] == "worktree-span"]


def _creation(repo: Repo) -> str:
    """The worktree's `commondir` modified time, floored, in the event's format."""
    from datetime import datetime, timezone

    admin = Path(_git(repo.worktree, "rev-parse", "--absolute-git-dir").strip())
    stamp = int((admin / "commondir").stat().st_mtime)
    return datetime.fromtimestamp(stamp, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_an_allowed_removal_writes_one_span(tmp_path: Path, state_dir: Path) -> None:
    """A removal that goes ahead records when the worktree was made and when it left.

    Without the span, nothing in a consumer repo says how long a feature kept its
    worktree open, since no wfctl code runs at creation (#828).
    """
    repo = make_repo(tmp_path)

    code, out = _remove(repo)

    assert code == 0, out
    (span,) = _spans(state_dir)
    assert span["created"] == _creation(repo)
    assert span["removed"] == span["ts"]
    # `wfctl timings` groups events by this field, so a span without it lands
    # under a nameless branch.
    assert span["branch"] == repo.branch


def test_an_unexpected_error_still_writes_the_span(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The catch-all lets the removal go ahead, so it has to record it too (FR-007)."""
    import wfctl.cli as cli

    repo = make_repo(tmp_path)

    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(cli, "_save_unsaved", boom)

    code, out = _remove(repo)

    assert code == 0
    assert "worktree-remove failed (disk on fire)" in out
    assert len(_spans(state_dir)) == 1


def test_a_refused_removal_writes_no_span(tmp_path: Path, state_dir: Path) -> None:
    """A span for a removal the hook stopped would describe a worktree still there."""
    repo = make_repo(tmp_path)
    (repo.worktree / "README.md").write_text("edited\n")

    code, _ = _remove(repo)

    assert code == 1
    assert _spans(state_dir) == []


def test_the_main_checkout_writes_no_span(tmp_path: Path, state_dir: Path) -> None:
    """The main checkout has no `commondir`, so it has no creation time to record."""
    repo = make_repo(tmp_path)

    result = runner.invoke(app, ["hook", "worktree-remove", str(repo.main), "main"])

    assert result.exit_code == 0, result.output
    assert _spans(state_dir) == []


def test_an_error_before_the_branch_is_known_writes_no_span_and_no_name_error(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The catch-all runs when `branch` was never assigned, and must not raise on it (PR-008)."""
    import wfctl.cli as cli

    repo = make_repo(tmp_path)

    def fail(*args: object, **kwargs: object) -> str:
        raise SystemExit("not a git repository")

    monkeypatch.setattr(cli, "resolve_branch", fail)

    code, out = _remove(repo)

    assert code == 0
    assert "NameError" not in out and "UnboundLocalError" not in out
    assert "worktree-remove failed" in out
    assert _spans(state_dir) == []


@pytest.mark.parametrize("path", ["success", "catch-all"])
def test_a_span_failure_warns_and_changes_nothing_else(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """A bug in the span code can't strand a worktree, so it warns and exits as before (FR-010).

    Run on both paths that write a span, and compared against a run with no
    failure, so any other line the hook prints would show up as a difference.
    """
    import wfctl.cli as cli
    import wfctl.evidence as evidence

    def make(sub: str) -> Repo:
        (tmp_path / sub).mkdir()
        return make_repo(tmp_path / sub)

    if path == "catch-all":
        def boom(*args: object, **kwargs: object) -> None:
            raise RuntimeError("disk on fire")

        monkeypatch.setattr(cli, "_save_unsaved", boom)

    baseline_code, baseline_out = _remove(make("one"))

    def fail(*args: object, **kwargs: object) -> bool:
        raise OSError("no space left")

    monkeypatch.setattr(evidence, "record_worktree_span", fail)
    code, out = _remove(make("two"))

    warning = "⚠ couldn't record this worktree's lifetime (no space left)"
    assert code == baseline_code == 0
    assert warning in out
    assert [ln for ln in out.splitlines() if warning not in ln] == [
        ln for ln in baseline_out.splitlines()
    ]


def test_a_detached_worktree_writes_its_span_beside_its_other_saves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A worktree detached mid-rebase has no branch, so `resolve_branch` names it by short SHA.

    The span follows the hook's other writes into that folder. `wfctl timings`
    matches a span to an open worktree by creation time alone, so the folder's
    name doesn't affect the drop (PR-009).
    """
    from wfctl.core._paths import resolve_agent_dir
    from wfctl.cli import resolve_branch

    state_root = tmp_path / "xdg"
    monkeypatch.setenv("XDG_STATE_HOME", str(state_root))
    monkeypatch.delenv("WFCTL_STATE_DIR", raising=False)
    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)
    monkeypatch.delenv("WM_WORKTREE_PATH", raising=False)
    monkeypatch.delenv("WM_HANDLE", raising=False)
    monkeypatch.setenv("NO_COLOR", "1")

    repo = make_repo(tmp_path)
    _git(repo.worktree, "checkout", "--detach", "-q")
    (repo.worktree / "notes.md").write_text("notes\n")
    folder = resolve_agent_dir(repo.worktree, resolve_branch(repo.worktree))

    code, out = _remove(repo)

    assert code == 0, out
    assert len(_spans(folder)) == 1
    assert (folder / "unsaved" / "notes.md").exists()


# --- storing the state dir (#982) ---------------------------------------------


def _state_repo(tmp_path: Path, state_dir: Path) -> Path:
    """Make the shared state folder a Git repository with a bare remote, the way a
    user who syncs their state sets it up."""
    folder = tmp_path / "state"
    remote = tmp_path / "state-remote.git"
    _git(tmp_path, "init", "--bare", "-b", "main", str(remote))
    _git(folder, "init", "-b", "main")
    for key, val in (("user.email", "test@test.com"), ("user.name", "Test")):
        _git(folder, "config", key, val)
    _write(state_dir, "session-summary.md")
    _git(folder, "add", "-A")
    _git(folder, "commit", "-m", "init")
    _git(folder, "remote", "add", "origin", str(remote))
    _git(folder, "push", "-u", "origin", "main")
    return remote


def test_removal_stores_the_state_after_the_span_event(tmp_path: Path, state_dir: Path) -> None:
    """User Story 1 and FR-009. `workmux remove` can end the session before
    Claude's `SessionEnd` push runs, so the hook pushes the state itself, after
    its last write, so the span event reaches the remote too."""
    repo = make_repo(tmp_path)
    remote = _state_repo(tmp_path, state_dir)

    code, out = _remove(repo)

    assert code == 0, out
    assert "✓ committed 1 file in the state dir and pushed it to origin/main" in out
    log = _git(remote, "show", "main:main/40-feature/events.jsonl")
    assert '"worktree-span"' in log
    assert out.rstrip().splitlines()[-1].startswith("✓ committed")


@pytest.mark.parametrize("outcome", sorted(
    ["not_repo", "foreign_repo", "up_to_date", "pushed", "stored", "no_upstream",
     "push_failed", "conflict", "rebase_stopped", "unfinished", "detached", "busy",
     "commit_failed"]
))
def test_no_store_outcome_changes_the_removals_exit_code(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch, outcome: str,
) -> None:
    """FR-009 and SC-003. A failed push exits 1 from `wfctl store state`, and
    the hook printing that line must not pass the 1 on, since a failing
    `pre_remove` hook stops the removal."""
    from wfctl.session import StateStoreResult, report_line

    repo = make_repo(tmp_path)
    result = StateStoreResult(outcome, path=str(state_dir), top=str(state_dir), sha="a1b2c3d",  # type: ignore[arg-type]
                              upstream="origin/main", files=1, reason="r", file="f")
    monkeypatch.setattr("wfctl.session.store_state", lambda *_a: result)

    code, out = _remove(repo)

    assert code == 0, out
    assert report_line(result)[0] in out


def test_a_store_that_raises_warns_and_the_removal_goes_on(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Research R5. The store runs git, and an error it doesn't expect must not
    be the reason a worktree is stranded or the unsaved files are lost."""
    repo = make_repo(tmp_path)
    (repo.worktree / "notes.md").write_text("notes\n")

    def boom(*_a: object) -> None:
        raise RuntimeError("git vanished")

    monkeypatch.setattr("wfctl.session.store_state", boom)

    code, out = _remove(repo)

    assert code == 0, out
    assert "⚠ couldn't store the state dir (git vanished)" in out
    assert (state_dir / "unsaved" / "notes.md").read_text() == "notes\n"
    assert "worktree-remove failed" not in out


def test_the_catch_all_still_stores_the_state(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Research R5. A hook that failed for another reason still lets the
    removal go ahead, so it still backs up what it wrote."""
    import wfctl.cli as cli

    repo = make_repo(tmp_path)
    remote = _state_repo(tmp_path, state_dir)

    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(cli, "_save_unsaved", boom)

    code, out = _remove(repo)

    assert code == 0
    assert "worktree-remove failed (disk on fire)" in out
    assert '"worktree-span"' in _git(remote, "show", "main:main/40-feature/events.jsonl")


def _dropped_head(repo: Repo, state_dir: Path) -> str:
    """A commit a review read, which the branch then dropped (#1121)."""
    (repo.worktree / "dropped").write_text("x\n")
    _git(repo.worktree, "add", "dropped")
    _git(repo.worktree, "commit", "-q", "-m", "dropped")
    head = _git(repo.worktree, "rev-parse", "HEAD").strip()
    run = state_dir / "reviews" / "code" / "runs" / "001"
    run.mkdir(parents=True)
    (run / "run.json").write_text(f'{{"head": "{head}"}}')
    _git(repo.worktree, "reset", "-q", "--hard", "origin/main")
    return head


def test_a_refused_removal_keeps_no_review_commits(tmp_path: Path, state_dir: Path) -> None:
    """The worktree is still there, so a list of what its removal kept would
    describe something that didn't happen (#1121)."""
    from wfctl.core import private_root

    repo = make_repo(tmp_path)
    _dropped_head(repo, state_dir)
    (repo.worktree / "README.md").write_text("edited\n")

    code, _ = _remove(repo)

    assert code == 1
    assert not (state_dir / "kept-review-heads.json").exists()
    assert not private_root().exists()


@pytest.mark.parametrize("catch_all", [False, True])
def test_an_error_while_keeping_review_commits_costs_nothing_else(
    tmp_path: Path, state_dir: Path, monkeypatch: pytest.MonkeyPatch, catch_all: bool,
) -> None:
    """A bug in this step can't be the reason a worktree is stranded or the
    files every removal already saves are lost (#1121)."""
    import wfctl.cli as cli

    repo = make_repo(tmp_path)
    remote = _state_repo(tmp_path, state_dir)
    (repo.worktree / "notes.md").write_text("notes\n")

    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("[red]disk on fire")

    monkeypatch.setattr("wfctl.evidence.keep_review_heads", boom)
    if catch_all:
        monkeypatch.setattr(cli, "_save_unsaved", boom)

    code, out = _remove(repo)

    assert code == 0, out
    assert "⚠ couldn't keep the review commits ([red]disk on fire)" in out
    assert (state_dir / "unsaved" / "notes.md").exists() is not catch_all
    assert '"worktree-span"' in _git(remote, "show", "main:main/40-feature/events.jsonl")


def test_a_list_that_cant_be_written_is_reported(tmp_path: Path, state_dir: Path) -> None:
    """Without the line, a removal that kept the commits and lost the list of
    them looks the same as one that worked (#1121)."""
    repo = make_repo(tmp_path)
    _dropped_head(repo, state_dir)
    in_the_way = state_dir / "kept-review-heads.json"
    in_the_way.mkdir()

    code, out = _remove(repo)

    assert code == 0, out
    assert "✓ kept 1 discarded review commit in " in out
    assert f"⚠ couldn't write {in_the_way}, so nothing records what was kept" in out
