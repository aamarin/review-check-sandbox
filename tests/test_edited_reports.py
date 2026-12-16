"""A report that's tracked and then edited doesn't stop a rebase or lose its edit
(#1175).

The store leaves the edit out of its commit, and git refuses to rebase over a
changed file. So the store sets the edit aside for the rebase and puts it back.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.state_repo import OLD, Env, Stored, files_at, make_env
from tests.test_review import git
from wfctl.core import private_root

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

EDIT = "my edit\n"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    env = make_env(tmp_path, monkeypatch)
    env.committed(OLD, "shared.md")
    env.push()
    (env.state / OLD).write_text(EDIT)
    return env


def saved() -> list[Path]:
    """Every copy of an edit the store has set aside."""
    folder = private_root() / ".edits"
    return sorted(p for p in folder.rglob("*") if p.is_file()) if folder.exists() else []


def the_saved_copy() -> Path:
    copies = saved()
    assert len(copies) == 1
    return copies[0]


def moved(env: Env, path: str = "notes.md") -> None:
    """Another machine changes `path` on the remote."""
    with env.elsewhere() as other:
        (other / path).write_text("theirs\n")


def edited(env: Env) -> bool:
    """Whether git still lists the report as changed."""
    return OLD in git(env.state, "diff", "--name-only").splitlines()


def saved_line(path: Path) -> str:
    return f"ℹ an edit to {OLD} from an interrupted run is saved at {path}"


@pytest.mark.parametrize("theirs", ["notes.md", OLD])
def test_an_edited_report_survives_a_rebase(env: Env, theirs: str) -> None:
    """With the remote changed elsewhere, and with the same report changed there
    (C41)."""
    moved(env, theirs)
    handoff = env.handoff()

    stored = env.store()

    assert stored.code == 0, stored.text
    assert handoff in files_at(env.remote)
    assert (env.state / OLD).read_text() == EDIT
    assert edited(env) and saved() == []


def test_an_edited_report_survives_a_rebase_the_store_undoes(env: Env) -> None:
    """A conflict in another file stops the rebase, and undoing it resets every
    tracked file (C41)."""
    moved(env, "shared.md")
    env.write("shared.md", "mine\n")

    stored = env.store()

    assert stored.code == 1 and "shared.md" in stored.lines[0]
    assert (env.state / OLD).read_text() == EDIT
    assert edited(env) and saved() == []


def test_a_store_killed_before_the_rebase_leaves_the_edit_for_the_next_one(env: Env) -> None:
    """Between setting the edit aside and the rebase, the only copy is the saved
    one (C47)."""
    moved(env)
    env.handoff()
    env.killed_store('*" rebase "*')
    copy = the_saved_copy()
    assert copy.read_text() == EDIT and not edited(env)

    stored = env.store()

    assert stored.code == 0, stored.text
    assert (env.state / OLD).read_text() == EDIT
    assert edited(env) and saved() == []


def test_a_new_edit_isnt_replaced_by_an_older_saved_one(env: Env) -> None:
    """Both are the user's, and only the user can choose, so the store keeps
    both and says where the older one is (C47)."""
    moved(env)
    env.handoff()
    env.killed_store('*" rebase "*')
    copy = the_saved_copy()
    (env.state / OLD).write_text("a newer edit\n")

    stored = env.store()

    assert stored.code == 0, stored.text
    assert (env.state / OLD).read_text() == "a newer edit\n"
    assert saved() == [copy] and copy.read_text() == EDIT
    assert saved_line(copy) in stored.lines


def test_an_edit_isnt_put_back_over_a_link(env: Env, tmp_path: Path) -> None:
    """Anyone who can push to the state repository could pick a file on this
    machine, and the store would overwrite it with the report."""
    outside = tmp_path / "outside.txt"
    outside.write_text("not a report\n")
    with env.elsewhere() as other:
        (other / OLD).unlink()
        (other / OLD).symlink_to(outside)
    env.handoff()

    stored = env.store()

    assert outside.read_text() == "not a report\n"
    copy = the_saved_copy()
    assert copy.read_text() == EDIT
    assert saved_line(copy) in stored.lines


def test_an_edit_isnt_put_back_through_a_linked_folder(env: Env) -> None:
    """The report would land outside `reviews/`, where the next store takes it
    for an ordinary file and pushes it with sync off."""
    reviews = next(p for p in Path(OLD).parents if p.name == "reviews")
    notes = reviews.with_name("notes")
    inside = Path(OLD).relative_to(reviews)
    with env.elsewhere() as other:
        shutil.rmtree(other / reviews)
        (other / notes / inside).parent.mkdir(parents=True)
        (other / notes / inside).with_name("keep.md").write_text("theirs\n")
        (other / reviews).symlink_to("notes")
    env.handoff()

    stored = env.store()
    env.handoff()
    env.store()

    assert not (env.state / notes / inside).exists()
    assert str(notes / inside) not in files_at(env.remote)
    copy = the_saved_copy()
    assert copy.read_text() == EDIT
    assert saved_line(copy) in stored.lines


def edits_folder(env: Env) -> Path:
    """Where the store saves this state repository's edits."""
    top = git(env.state, "rev-parse", "--show-toplevel").strip()
    return private_root() / ".edits" / hashlib.sha256(os.fsencode(top)).hexdigest()[:16]


@pytest.mark.parametrize("level", ["all edits", "one repository", "one save", "one file"])
def test_files_behind_a_link_arent_taken_for_saved_edits(
    level: str, env: Env, tmp_path: Path,
) -> None:
    """The store deletes each saved copy it puts back. Through a link, it moved
    files it never saved into the state repository, pushed them, and deleted
    the originals (C109)."""
    own = edits_folder(env)
    save = own / "0001-a"
    diary = save / "diary.txt"
    link = {"all edits": own.parent, "one repository": own, "one save": save, "one file": diary}[level]
    outside = tmp_path / "outside"
    original = outside / ("diary.txt" if level == "one file" else diary.relative_to(link))
    original.parent.mkdir(parents=True)
    original.write_text("not an edit\n")
    link.parent.mkdir(parents=True)
    link.symlink_to(original if level == "one file" else outside)

    env.handoff()
    env.store()

    assert original.read_text() == "not an edit\n"
    assert not (env.state / "diary.txt").exists()
    assert "diary.txt" not in files_at(env.remote)


def test_an_edit_isnt_set_aside_behind_a_link(env: Env) -> None:
    """The store doesn't read saved edits through a link, so one saved there
    would never come back (C109)."""
    moved(env)
    env.handoff()
    (private_root() / "other").mkdir(parents=True)
    (private_root() / ".edits").symlink_to(private_root() / "other")

    stored = env.store()

    assert stored.code == 1 and "a link is in the way" in stored.text
    assert (env.state / OLD).read_text() == EDIT
    assert edited(env) and list((private_root() / "other").iterdir()) == []


def stuck(env: Env, how: str) -> Stored | None:
    """Leave the state repository partway through a rebase that conflicts."""
    moved(env, "shared.md")
    env.write("shared.md", "mine\n")
    if how == "killed":
        env.killed_store('*" rebase --abort "*')
        return None
    return env.store(wrapper='case " $* " in *" rebase --abort "*) exit 1;; esac')


@pytest.mark.parametrize("how", ["abort fails", "killed"])
def test_an_edit_waits_until_an_unfinished_rebase_is_over(env: Env, how: str) -> None:
    """Undoing the rebase later resets the report, so an edit put back too early
    would be lost (C51)."""
    stored = stuck(env, how)
    copy = the_saved_copy()
    assert copy.read_text() == EDIT
    assert stored is None or saved_line(copy) in stored.lines

    during = env.store()

    assert during.code == 1 and "unfinished" in during.lines[0]
    assert saved_line(copy) in during.lines and saved() == [copy]

    subprocess.run(["git", "-C", str(env.state), "rebase", "--abort"], check=True)
    env.store()

    assert (env.state / OLD).read_text() == EDIT
    assert edited(env) and saved() == []


def test_an_edit_that_cant_be_set_aside_stops_before_the_rebase(env: Env) -> None:
    """Putting the committed version back without a saved copy would lose the
    edit (supplemental to C41)."""
    moved(env)
    env.handoff()
    private_root().mkdir(parents=True, exist_ok=True)
    (private_root() / ".edits").write_text("not a folder\n")

    stored = env.store()

    assert stored.code == 1 and "rebase" in stored.lines[0]
    assert (env.state / OLD).read_text() == EDIT
    assert edited(env)
