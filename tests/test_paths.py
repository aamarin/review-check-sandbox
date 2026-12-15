"""Tests for wfctl.core._paths — path resolution."""
from __future__ import annotations

import json
import shutil
import types
from pathlib import Path

import pytest

from tests.conftest import repo_of
from wfctl.core._paths import (
    DECLARATIONS_DIR,
    STEP_CLAIMS_DIR,
    claim_conflicts,
    delivery_issue_keys,
    non_record_subtrees,
    project_name,
    resolve_agent_dir,
    resolve_branch,
    resolve_spec_dir,
    state_root,
    worktree_branches,
)


def test_resolve_branch_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WFCTL_BRANCH", "999-my-feature")
    assert resolve_branch(tmp_path) == "999-my-feature"


def test_resolve_branch_from_git(repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WFCTL_BRANCH", raising=False)
    import subprocess
    subprocess.run(["git", "-C", str(repo_root), "checkout", "-b", "422-test-branch"],
                   check=True, capture_output=True)
    result = resolve_branch(repo_root)
    assert result == "422-test-branch"


def test_resolve_spec_dir_finds_prefix_match(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    specs = tmp_path / "specs"
    target = specs / "422-foo-bar"
    target.mkdir(parents=True)
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(specs))
    result = resolve_spec_dir("422-something", tmp_path)
    assert result == target


def test_resolve_spec_dir_exact_match(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    specs = tmp_path / "specs"
    target = specs / "422-something"
    target.mkdir(parents=True)
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(specs))
    result = resolve_spec_dir("422-something", tmp_path)
    assert result == target


def test_resolve_spec_dir_returns_none_when_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    specs = tmp_path / "specs"
    specs.mkdir()
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(specs))
    result = resolve_spec_dir("422-missing", tmp_path)
    assert result is None


def _init_commit(repo_root: Path) -> None:
    """First commit on the repo_root fixture's unborn HEAD, giving it a real branch."""
    import subprocess

    (repo_root / "README.md").write_text("test\n")
    subprocess.run(["git", "-C", str(repo_root), "add", "README.md"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_root), "commit", "-m", "init"], check=True, capture_output=True
    )


def test_resolve_spec_dir_does_not_inherit_an_undecomposed_ancestor(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#263: this tree used to resolve to the ancestor, and it is the tree the
    bug was reported on — a worktree cut with the wrong `--base` reported three
    of another feature's steps as done and handed the agent `/speckit.analyze`
    on a pipeline it had not entered.

    It is also, byte for byte, the epic-planning-branch convention the ancestor
    walk was written for. The two are indistinguishable from the tree, which is
    why `a-branch-is-claimed-not-inherited` retired the walk rather than
    narrowing it: nothing an implementation can read separates a base that was
    chosen from one that was mistyped."""
    import subprocess

    _init_commit(repo_root)
    subprocess.run(
        ["git", "-C", str(repo_root), "checkout", "-b", "330-epic-not-yet-decomposed"],
        check=True, capture_output=True,
    )
    specs = repo_root / "specs" / "330-epic-not-yet-decomposed"
    specs.mkdir(parents=True)
    (specs / "tasks.md").write_text("x")
    subprocess.run(["git", "-C", str(repo_root), "add", "specs"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_root), "commit", "-m", "spec"],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_root), "checkout", "-b", "464-period-nav-pill"],
        check=True, capture_output=True,
    )
    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)

    assert resolve_spec_dir("464-period-nav-pill", repo_root) is None


def test_resolve_spec_dir_ignores_unrelated_branches(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A same-named specs/ dir on a branch that isn't an ancestor must not match."""
    import subprocess

    _init_commit(repo_root)
    base = subprocess.run(
        ["git", "-C", str(repo_root), "branch", "--show-current"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()

    subprocess.run(
        ["git", "-C", str(repo_root), "checkout", "-b", "999-unrelated"],
        check=True, capture_output=True,
    )
    specs = repo_root / "specs" / "999-unrelated"
    specs.mkdir(parents=True)
    (specs / "tasks.md").write_text("x")
    subprocess.run(["git", "-C", str(repo_root), "add", "specs"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_root), "commit", "-m", "unrelated spec"],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_root), "checkout", base],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_root), "checkout", "-b", "464-no-relation"],
        check=True, capture_output=True,
    )
    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)

    result = resolve_spec_dir("464-no-relation", repo_root)
    assert result is None


def _delivery_map(*rows: str) -> str:
    """A delivery.md whose Issue Grouping Map claims `rows`, and nothing else.

    Rows are passed as the literal first cell, not as bare keys: the real files
    write `**#575** — the invariant`, `[#45](url)` and `Issue A (#461)`, and a
    parser tested only against `| #575 |` read every one of them as claiming
    nothing — which is #120's own `delivery.md` among them.
    """
    body = "\n".join(f"| {r} | T001-T005 | `[x] group` | S | PR #1 |" for r in rows)
    return (
        "# Delivery Plan\n\n## Issue Grouping Map\n\n"
        "| Issue | Tasks | Title | Estimate | Closes With |\n"
        "|-------|-------|-------|----------|-------------|\n"
        f"{body}\n\n## Parallelization Opportunities\n\n| Wave | Tasks |\n"
        "|------|-------|\n| 1 | T001 |\n"
    )


_CLAIMS_OTHERS = object()


def _stacked_repo(repo_root: Path, delivery: object = _CLAIMS_OTHERS) -> Path:
    """#120's shape: branch `567-…` stacked on a sibling of a *finished* feature.

    `562-transaction-balance` is decomposed — its delivery.md claims 575 and 576,
    never 567 — and its tasks.md is complete. Its planning branch is an ancestor
    of `567-…` because worktrees branch off the branch below them in the stack.
    A finished foreign feature is what makes the failure say "ship it".

    `delivery` is the one axis worth varying: str writes that text, bytes write
    those bytes, None writes no delivery.md at all. One builder rather than two
    keeps the tree that reads as "#120's shape" from drifting between the test
    that names it and the one that sweeps it.
    """
    import subprocess

    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-C", str(repo_root), *args], check=True, capture_output=True
        )

    _init_commit(repo_root)
    git("checkout", "-b", "562-transaction-balance")
    foreign = repo_root / "specs" / "562-transaction-balance"
    foreign.mkdir(parents=True)
    (foreign / "tasks.md").write_text("- [x] T001 done\n")
    if delivery is _CLAIMS_OTHERS:
        (foreign / "delivery.md").write_text(
            _delivery_map("**#575** — the invariant", "**#576** — entry form")
        )
    elif isinstance(delivery, bytes):
        (foreign / "delivery.md").write_bytes(delivery)
    elif delivery is not None:
        (foreign / "delivery.md").write_text(str(delivery))
    git("add", "specs")
    git("commit", "-m", "spec")
    git("checkout", "-b", "576-transaction-entry-form")
    git("checkout", "-b", "567-readers-to-chart-accounts")
    return foreign


@pytest.mark.parametrize(
    "delivery",
    [
        pytest.param(None, id="never-decomposed"),
        pytest.param(_CLAIMS_OTHERS, id="decomposed-claiming-other-issues"),
        pytest.param(
            "## Issue Grouping Map\n\n| Issue | Number |\n|---|---|\n| Wave 0 | 575 |\n",
            id="map-the-parser-cannot-read",
        ),
        pytest.param(b"\xff\xfe## Issue Grouping Map\n", id="delivery-md-not-utf8"),
    ],
)
def test_resolve_spec_dir_never_inherits_from_an_ancestor(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch, delivery: object
) -> None:
    """#120 and #263, as one constraint: ancestry never claims a branch.

    Each case is a foreign feature whose planning branch is an ancestor of a
    branch with no artifacts of its own, and they differ only in what the
    ancestor's delivery.md says. Inheriting any of them counted a finished
    feature's 46/46 as this story's and told a session with no work done to open
    a PR.

    They pin different strengths, which is why all four are kept. Only
    `never-decomposed` failed against the code before #263 — the other three
    were already skipped by the guard #120 added, so they catch a restoration
    that is *less* careful than the leg that was deleted. And they are not idle
    in the meantime: the claimant scan reads every delivery.md under the spec
    root, so the last three still reach the parser through that leg, and
    `delivery-md-not-utf8` is what keeps an undecodable file from raising
    `UnicodeDecodeError` out of `resolve_spec_dir` itself.
    """
    _stacked_repo(repo_root, delivery)
    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)

    assert resolve_spec_dir("567-readers-to-chart-accounts", repo_root) is None


def test_resolve_spec_dir_ignores_a_merged_sibling_feature(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A merged feature branch is an ancestor of every branch cut after it, and
    its specs/ dir is still in the tree — so this was the shape that made plain
    ancestry hand a brand-new branch a completed story's pipeline. It resolves
    to nothing now for the same reason every ancestor does, but the tree is kept
    because it is the one a reader expects ancestry to reach."""
    import subprocess

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(repo_root), *args],
            check=True, capture_output=True, text=True,
        ).stdout.strip()

    _init_commit(repo_root)
    trunk = git("branch", "--show-current")

    git("checkout", "-b", "install-config-workmux")
    specs = repo_root / "specs" / "install-config-workmux"
    specs.mkdir(parents=True)
    (specs / "tasks.md").write_text("x")
    git("add", "specs")
    git("commit", "-m", "spec")

    git("checkout", trunk)
    git("merge", "--no-ff", "-m", "merge", "install-config-workmux")
    git("checkout", "-b", "005-brand-new")
    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)

    assert resolve_spec_dir("005-brand-new", repo_root) is None


def test_resolve_spec_dir_prefers_the_feature_whose_delivery_claims_the_key(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sub-issue's real feature is found by the key its delivery.md claims.
    Neither the branch name nor ancestry relates `567-…` to
    `555-taxonomy-redesign`, and the ancestor it does have carries a different
    feature — so this pins that a claim reaches across a stack, which is the
    resolution left standing once ancestry stopped being one."""
    _stacked_repo(repo_root)
    real = repo_root / "specs" / "555-taxonomy-redesign"
    real.mkdir(parents=True)
    (real / "delivery.md").write_text(_delivery_map("#566", "#567"))
    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)

    assert resolve_spec_dir("567-readers-to-chart-accounts", repo_root) == real


def test_resolve_spec_dir_keeps_a_branchs_own_dir_over_a_later_epic_claim(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order the two legs run in, which nothing pinned before.

    A child of an epic that had not decomposed gets `<spec root>/<branch>` from
    `feature-paths` and starts writing there. When the epic decomposes later and
    its grouping map names that key, resolution stays on the child's own
    directory — the name legs run ahead of the claimant scan.

    Reported against the record on #269 as a recovery path that does not exist,
    and it does not; the record was wrong rather than the code. Moving the claim
    ahead would hand a branch holding its own spec.md the epic's task range
    instead, which loses the artifacts somebody wrote — worse than the failure
    #263 removed, not a repair of it.
    """
    specs = repo_root / "specs"
    own = specs / "200-child"
    own.mkdir(parents=True)
    (own / "spec.md").write_text("# the child's own work\n")
    epic = specs / "100-parent"
    epic.mkdir(parents=True)
    (epic / "delivery.md").write_text(_delivery_map("**#200** — the child"))
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(specs))

    assert resolve_spec_dir("200-child", repo_root) == own


def test_resolve_spec_dir_refuses_a_key_two_features_both_claim(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A parent epic and a sub-feature that later grew its own dir can both list
    the same key. Taking the first sorted match makes the answer depend on
    directory names, which is a silent arbitrary verdict about who owns a
    branch — the shape of answer #120 is about, arriving from the other leg."""
    _init_commit(repo_root)
    specs = repo_root / "specs"
    for name in ("539-coa-taxonomy", "543-chart-consolidation"):
        (specs / name).mkdir(parents=True)
        (specs / name / "delivery.md").write_text(_delivery_map("#544"))
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(specs))

    assert resolve_spec_dir("544-account-tiers", repo_root) is None


def test_delivery_issue_keys_separates_no_map_from_an_unreadable_one(
    tmp_path: Path
) -> None:
    """Two answers that mean different things: a feature nobody has decomposed
    said nothing, and one whose map nobody can parse left a question open. No
    caller separates them today — `resolve_spec_dir` asks only whether a key is
    claimed, and neither claims — so this is where the contract is pinned rather
    than at a call site, which is what an un-underscored name promises
    (`the-underscore-is-the-module-contract`)."""
    absent = tmp_path / "no-delivery"
    absent.mkdir()
    assert delivery_issue_keys(absent, r"\d+") is None

    no_map = tmp_path / "no-map"
    no_map.mkdir()
    (no_map / "delivery.md").write_text("# Delivery Plan\n\nNot decomposed yet.\n")
    assert delivery_issue_keys(no_map, r"\d+") is None

    unreadable = tmp_path / "unreadable"
    unreadable.mkdir()
    (unreadable / "delivery.md").write_text(
        "## Issue Grouping Map\n\n| Issue |\n|---|\n| Child A |\n"
    )
    assert delivery_issue_keys(unreadable, r"\d+") == set()


def test_delivery_issue_keys_reads_a_tracker_whose_keys_carry_no_hash(
    tmp_path: Path
) -> None:
    """`#` is GitHub's convention, not every tracker's, and the second parse
    tier requires one. A `PROJ-123` repo therefore gets the leading-position
    tier only — which is the position its own template mandates, but it means
    the tier that rescues `Child #304` does not exist for it."""
    (tmp_path / "delivery.md").write_text(
        "## Issue Grouping Map\n\n| Issue |\n|---|\n| PROJ-123 |\n| Child PROJ-9 |\n"
    )

    assert delivery_issue_keys(tmp_path, r"[A-Z]+-\d+") == {"PROJ-123"}


def test_delivery_issue_keys_stops_at_the_end_of_the_first_table(
    tmp_path: Path
) -> None:
    """A second table under the same heading is not more issues. A real
    delivery.md tallies acceptance criteria `1`, `3`, `4`, `5` in a table below
    its map, and reading those as claims made one feature answer for four
    branches it had nothing to do with."""
    (tmp_path / "delivery.md").write_text(
        "## Issue Grouping Map\n\n| Issue |\n|---|\n| #5 |\n\n"
        "Corrections needed before the PR lands:\n\n"
        "| Criterion | Says | Built |\n|---|---|---|\n| 1 | a | b |\n| 3 | c | d |\n"
    )

    assert delivery_issue_keys(tmp_path, r"\d+") == {"5"}


def test_delivery_issue_keys_fails_closed_on_a_delivery_md_it_cannot_decode(
    tmp_path: Path
) -> None:
    """Two ways to fail this, and the first fix landed on the second.

    `UnicodeDecodeError` is a ValueError, not an OSError, so uncaught it left
    `status`, `resume` and `feature-paths` raising over one unreadable file
    nobody had asked about — and the claimant scan reads every delivery.md under
    the spec root, so one such file anywhere reaches every caller. Caught
    alongside a missing file it would answer None, which says the feature made
    no claim; the file is present, so it is the unanswered question, not the
    absent one.
    """
    (tmp_path / "delivery.md").write_bytes(b"\xff\xfe## Issue Grouping Map\n")

    assert delivery_issue_keys(tmp_path, r"\d+") == set()


def test_delivery_issue_keys_returns_none_when_there_is_no_delivery_md(
    tmp_path: Path
) -> None:
    """The other side of that split, and the only case that reaches None: a
    feature with no delivery.md has not been decomposed, so it made no claim.
    Every read failure answers with the empty set instead, because a file that
    exists and cannot be read is not the same as one that was never written."""
    assert delivery_issue_keys(tmp_path, r"\d+") is None


def test_delivery_issue_keys_reads_a_heading_that_carries_a_suffix(
    tmp_path: Path
) -> None:
    """A heading the exact-line match missed — `## Issue Grouping Map (revised)`
    — reads as a map claiming nothing, so every sub-issue the map names loses
    its only route to its epic. A typo turning a decomposed feature back into an
    unresolved one."""
    (tmp_path / "delivery.md").write_text(
        _delivery_map("#575").replace("## Issue Grouping Map", "## Issue Grouping Map (revised)")
    )

    assert delivery_issue_keys(tmp_path, r"\d+") == {"575"}


def test_delivery_issue_keys_ignores_cells_that_are_not_the_issue_column(
    tmp_path: Path
) -> None:
    """Two scopes at once, both load-bearing. Column: the hand-rolled scan this
    replaces searched the whole row, so `T001-T005` and `PR #1` became claims.
    Section: the wave table below the map is not more issues. A claim invented
    for the wrong feature is exactly the bug being fixed."""
    (tmp_path / "delivery.md").write_text(_delivery_map("#575"))

    assert delivery_issue_keys(tmp_path, r"\d+") == {"575"}


@pytest.mark.parametrize("branch", ["422-branch", "release/v0.30.0"])
@pytest.mark.parametrize("setting", ["set", "unset", "empty"])
def test_each_lookup_sits_under_the_folder_the_variable_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setting: str, branch: str,
) -> None:
    """The variable used to name one folder for every branch, so one branch's
    approvals and reviews counted on the others (#1212). It now moves the whole
    layout, and an empty one counts as unset."""
    from wfctl.core._paths import project_state_dir, resolve_round_dir

    repo = tmp_path / "myrepo"
    repo.mkdir()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    if setting == "set":
        monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "shared"))
        project = tmp_path / "shared" / "myrepo"
    else:
        monkeypatch.setenv("WFCTL_STATE_DIR", "")
        if setting == "unset":
            monkeypatch.delenv("WFCTL_STATE_DIR")
        project = tmp_path / "xdg" / "wfctl" / "myrepo"

    assert project_state_dir(repo) == project
    assert state_root(repo) == project
    assert resolve_agent_dir(repo, branch) == project / branch
    assert (project / branch).is_dir()
    rounds = project / ".issues" / "422" if branch == "422-branch" else project / branch
    assert resolve_round_dir(repo, branch, create=False) == rounds


def test_resolve_agent_dir_creates_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    override = tmp_path / "nonexistent" / "deep" / "dir"
    monkeypatch.setenv("WFCTL_STATE_DIR", str(override))
    result = resolve_agent_dir(tmp_path, "422-branch")
    assert result.exists()


@pytest.mark.parametrize("override", [True, False], ids=["env-override", "xdg"])
def test_resolve_agent_dir_without_create_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, override: bool
) -> None:
    """The session-restart hook resolves the state dir on reply ends in repos
    wfctl may never have run in. Creating it there leaves a directory per branch
    anyone replied on, which nothing ever cleans up."""
    repo = tmp_path / "myrepo"
    repo.mkdir()
    if override:
        monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "custom-state"))
        expected = tmp_path / "custom-state" / "myrepo" / "123-feature"
    else:
        monkeypatch.delenv("WFCTL_STATE_DIR", raising=False)
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
        expected = tmp_path / "xdg" / "wfctl" / "myrepo" / "123-feature"

    assert resolve_agent_dir(repo, "123-feature", create=False) == expected
    assert not expected.exists()
    assert not (tmp_path / "xdg").exists()


def test_resolve_agent_dir_xdg_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WFCTL_STATE_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    repo = tmp_path / "myrepo"
    repo.mkdir()
    result = resolve_agent_dir(repo, "123-feature")
    assert result == tmp_path / "xdg" / "wfctl" / "myrepo" / "123-feature"
    assert result.exists()


def test_resolve_agent_dir_keys_on_main_checkout_not_worktree(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A linked worktree's directory is named after its branch, so keying state on
    it would fabricate a repo per branch and split one project's state across all
    of them. The main checkout's name is the project's name from anywhere."""
    import subprocess

    def git(*args: str, cwd: Path | None = None) -> str:
        return subprocess.run(
            ["git", "-C", str(cwd or repo_root), *args],
            check=True, capture_output=True, text=True,
        ).stdout.strip()

    _init_commit(repo_root)
    monkeypatch.delenv("WFCTL_STATE_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    wt = tmp_path / "wt" / "330-epic-not-yet-decomposed"
    git("worktree", "add", "-b", "330-epic-not-yet-decomposed", str(wt))

    from_main = resolve_agent_dir(repo_root, "330-epic-not-yet-decomposed")
    from_worktree = resolve_agent_dir(wt, "330-epic-not-yet-decomposed")

    assert from_main == from_worktree
    assert from_worktree.parent.name == repo_root.name


def test_every_state_dir_sits_under_the_state_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worktree guard exempts `state_root`, and a session writes to
    `resolve_agent_dir`. If the two layouts drift apart, a handoff is refused
    again with nothing in the guard's own tests to say so."""
    monkeypatch.delenv("WFCTL_STATE_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    repo = tmp_path / "myrepo"
    repo.mkdir()

    for branch in ("123-feature", "124-child-not-yet-created"):
        assert resolve_agent_dir(repo, branch, create=False).parent == state_root(repo)

    monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "override"))
    for branch in ("123-feature", "124-child-not-yet-created"):
        assert resolve_agent_dir(repo, branch, create=False).parent == state_root(repo)


def test_project_name_from_a_worktree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The project's name, not the worktree's directory name.

    `--show-toplevel` returns the *worktree* path, so its basename is the branch
    handle. Deriving the name that way would write `window_prefix:
    '9-align-node-versions__'` into a committed file from a seed-once command.
    `--git-common-dir` points at the main checkout's .git from anywhere in the
    repo, which is what makes both call sites below agree.

    This is the regression guard the helper never had — it shipped with one
    caller and zero tests.
    """
    import subprocess

    # Not the `repo_root` fixture: this test needs the checkout directory to have
    # a name distinguishable from the worktree's, which is the whole point.
    repo_root = tmp_path / "myproject"
    repo_root.mkdir()
    subprocess.run(["git", "init", str(repo_root)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_root), "config", "user.email", "test@test.com"],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_root), "config", "user.name", "Test"],
        check=True, capture_output=True,
    )
    _init_commit(repo_root)

    wt = tmp_path / "myproject" / "wt" / "9-align-node-versions"
    subprocess.run(
        ["git", "-C", str(repo_root), "worktree", "add", "-b", "9-align-node-versions", str(wt)],
        check=True, capture_output=True,
    )

    assert project_name(repo_root) == "myproject"
    assert project_name(wt) == "myproject"
    assert project_name(wt) != wt.name, "would be the branch handle, not the project"


# --- spec_root: where a repo's specs live (issue #18) ------------------------


def _write_manifest(repo_root: Path, **keys: str) -> None:
    """Write a manifest carrying a realistic layer entry plus the given keys."""
    import json
    payload: dict = {"base": {"repo": "x", "ref": "main", "commit": "c", "items": []}}
    payload.update(keys)
    (repo_root / ".wf-skills-manifest.json").write_text(json.dumps(payload))


def test_spec_root_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Precedence: env override > manifest > repo_root/specs.

    The env var stays a per-invocation escape hatch — it is process-global, so
    exporting it from a shell profile would redirect every repo wfctl touches.
    That is why the persistent setting lives in the manifest instead.
    """
    from wfctl.core._paths import spec_root

    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)
    assert spec_root(tmp_path) == tmp_path / "specs"

    _write_manifest(tmp_path, spec_root=str(tmp_path / "from-manifest"))
    assert spec_root(tmp_path) == tmp_path / "from-manifest"

    monkeypatch.setenv("WFCTL_SPEC_DIR", str(tmp_path / "from-env"))
    assert spec_root(tmp_path) == tmp_path / "from-env"


def test_spec_root_empty_value_is_not_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty string means "not recorded", not "resolve to the repo root"."""
    from wfctl.core._paths import spec_root

    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)
    _write_manifest(tmp_path, spec_root="")
    assert spec_root(tmp_path) == tmp_path / "specs"


def test_spec_root_never_creates_the_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A root that does not exist yet is the case that broke the create
    path — `resolve_spec_dir` returned None for it and the hardcoded fallback
    took over. Resolving must never validate or create it."""
    from wfctl.core._paths import spec_root

    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)
    target = tmp_path / "not-created-yet"
    _write_manifest(tmp_path, spec_root=str(target))
    assert spec_root(tmp_path) == target
    assert not target.exists()


def test_spec_root_path_forms(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Absolute as-is; `~` expanded at read time; relative anchored to
    the manifest's own directory, never cwd — so one relative value declared
    once means one shared location from every worktree."""
    from wfctl.core._paths import spec_root

    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)

    _write_manifest(tmp_path, spec_root="/srv/specs")
    assert spec_root(tmp_path) == Path("/srv/specs")

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    _write_manifest(tmp_path, spec_root="~/Development/pfms-specs")
    assert spec_root(tmp_path) == home / "Development" / "pfms-specs"

    _write_manifest(tmp_path, spec_root="../shared-specs")
    monkeypatch.chdir(home)  # cwd must not influence the result
    assert spec_root(tmp_path) == (tmp_path / ".." / "shared-specs").resolve()


def test_feature_paths_uses_spec_root_when_no_spec_dir_exists(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The core regression.

    `resolve_spec_dir` honored WFCTL_SPEC_DIR, but `feature-paths` hardcoded
    `repo_root/specs/<branch>` when nothing existed yet — so reads were
    redirectable and creates were not. Every speckit script routes through this
    command, so that one line decided where every new spec was written.
    """
    from typer.testing import CliRunner

    from wfctl.cli import app

    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)
    monkeypatch.setenv("WFCTL_REPO_ROOT", str(repo_root))
    monkeypatch.setenv("WFCTL_BRANCH", "18-spec-root")
    monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "state"))
    elsewhere = tmp_path / "outside-the-repo"
    _write_manifest(repo_root, spec_root=str(elsewhere))

    result = CliRunner().invoke(app, ["feature-paths"])

    assert result.exit_code == 0, result.output
    assert f"FEATURE_DIR='{elsewhere / '18-spec-root'}'" in result.output
    assert str(repo_root / "specs") not in result.output


def test_recorded_root_does_not_fall_back_to_in_repo_specs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The recorded root is the only root.

    Falling back would let one feature's artifacts split across two locations —
    spec.md found in the old root while plan.md is written to the new one.
    """
    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)
    (tmp_path / "specs" / "18-legacy").mkdir(parents=True)
    _write_manifest(tmp_path, spec_root=str(tmp_path / "configured"))

    assert resolve_spec_dir("18-legacy", tmp_path) is None


def test_spec_root_matches_by_issue_key_under_the_configured_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the root moves. Exact-name and issue-key matching are
    unchanged, and still apply under a configured root."""
    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)
    configured = tmp_path / "configured"
    target = configured / "18-recorded-name"
    target.mkdir(parents=True)
    _write_manifest(tmp_path, spec_root=str(configured))

    assert resolve_spec_dir("18-different-slug", tmp_path) == target


def test_unparseable_manifest_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A malformed manifest is a broken repo, not a missing setting.

    Defaulting silently would put specs back inside the worktree with no signal
    — the exact failure this feature removes.
    """
    from wfctl.core._paths import spec_root

    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)
    (tmp_path / ".wf-skills-manifest.json").write_text("{not json")

    with pytest.raises(json.JSONDecodeError):
        spec_root(tmp_path)


def _worktree_project(tmp_path: Path) -> tuple[Path, Path]:
    """A real main checkout plus a linked worktree. Returns (main, worktree).

    Real git, no mocking: the fallback keys on `git rev-parse --git-common-dir`,
    and the layout it must distinguish (`.git` file in a worktree pointing at the
    main checkout's `.git` dir) is not something a fake reproduces faithfully.
    """
    import subprocess

    main = tmp_path / "myproject"
    main.mkdir()
    subprocess.run(["git", "init", str(main)], check=True, capture_output=True)
    for key, val in (("user.email", "test@test.com"), ("user.name", "Test")):
        subprocess.run(["git", "-C", str(main), "config", key, val],
                       check=True, capture_output=True)
    _init_commit(main)

    wt = main / "wt" / "18-spec-root"
    subprocess.run(
        ["git", "-C", str(main), "worktree", "add", "-b", "18-spec-root", str(wt)],
        check=True, capture_output=True,
    )
    return main, wt


def test_worktree_inherits_spec_root_from_main_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole reason the fallback exists.

    The manifest is gitignored and `install-skills` regenerates it in every
    fresh worktree, so a worktree-local spec_root cannot exist at the moment the
    pipeline first runs there. Without this, specs fall back into the worktree
    and die with it — the failure this feature removes.
    """
    from wfctl.core._paths import spec_root

    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)
    main, wt = _worktree_project(tmp_path)
    _write_manifest(main, spec_root=str(tmp_path / "shared-specs"))
    _write_manifest(wt)  # what install-skills writes: layers, no spec_root

    assert spec_root(wt) == tmp_path / "shared-specs"


def test_worktree_own_spec_root_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The fallback is a fallback: a worktree that declares its own is not
    overridden by the main checkout's."""
    from wfctl.core._paths import spec_root

    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)
    main, wt = _worktree_project(tmp_path)
    _write_manifest(main, spec_root=str(tmp_path / "main-specs"))
    _write_manifest(wt, spec_root=str(tmp_path / "worktree-specs"))

    assert spec_root(wt) == tmp_path / "worktree-specs"


def test_no_main_checkout_reads_no_outside_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard on reading a manifest outside this repo.

    In a bare or separate-gitdir layout the common dir is `<name>.git`, and its
    parent is a container directory that may hold an unrelated project's
    manifest. Reading that would silently apply another repo's spec root, so a
    common dir not named exactly `.git` gets no fallback at all.
    """
    import subprocess

    from wfctl.core._paths import spec_root

    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)
    container = tmp_path / "container"
    container.mkdir()
    # The sibling manifest that must NOT be read.
    _write_manifest(container, spec_root=str(tmp_path / "someone-elses-specs"))

    repo = container / "checkout"
    repo.mkdir()
    gitdir = container / "myproject.git"
    subprocess.run(
        ["git", "init", "--separate-git-dir", str(gitdir), str(repo)],
        check=True, capture_output=True,
    )
    _write_manifest(repo)  # layers only, no spec_root

    assert spec_root(repo) == repo / "specs"


def test_unparseable_main_checkout_manifest_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Raising covers both manifests. The current-repo half is pinned above;
    this is the half that only exists once the fallback does."""
    from wfctl.core._paths import spec_root

    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)
    main, wt = _worktree_project(tmp_path)
    (main / ".wf-skills-manifest.json").write_text("{not json")
    _write_manifest(wt)  # the worktree's own is fine and declares nothing

    with pytest.raises(json.JSONDecodeError):
        spec_root(wt)


def test_relative_spec_root_in_main_checkout_is_one_shared_location(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Relative values across worktrees: one anchors to the manifest that
    declared it, so main checkout and worktree resolve to the same directory —
    the property that makes `../pfms-specs` usable at all."""
    from wfctl.core._paths import spec_root

    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)
    main, wt = _worktree_project(tmp_path)
    _write_manifest(main, spec_root="../shared-specs")
    _write_manifest(wt)

    assert spec_root(wt) == spec_root(main) == (main / ".." / "shared-specs").resolve()


def test_issue_key_match_ignores_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The key glob returns a spec *directory*, never a file that shares the key.

    The exact-name branch has always checked `is_dir()`; the glob branch took
    `matches[0]` blind. A stray `42-notes.md` beside `42-feature/` sorts first
    and was handed back as the feature dir, making FEATURE_SPEC a path *inside*
    a file: `specs/42-notes.md/spec.md`.
    """
    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)
    specs = tmp_path / "specs"
    real = specs / "42-feature"
    real.mkdir(parents=True)
    (specs / "42-aaa-notes.md").write_text("stray")

    # Branch name differs from the dir name, so resolution goes through the glob.
    assert resolve_spec_dir("42-renamed", tmp_path) == real


def test_issue_key_match_with_no_matching_directory_is_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Files alone are not a match — better no spec dir than a bogus one."""
    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)
    specs = tmp_path / "specs"
    specs.mkdir()
    (specs / "42-notes.md").write_text("stray")

    assert resolve_spec_dir("42-renamed", tmp_path) is None


def test_worktree_branches_drops_a_worktree_whose_directory_is_gone(
    agent_dir: Path, tmp_path: Path
) -> None:
    """A deleted directory leaves the branch in `worktree list`, marked prunable.

    Reading the `branch` line alone reports a checkout that is not there, and the
    caller — `wfctl issue stop`, asking whether anyone else holds this issue —
    then gets a yes that never becomes a no, so the board sticks on `In Progress`
    for good. Whole records rather than matching lines is what sees the marker.
    """
    import subprocess

    repo_root = repo_of(agent_dir)
    ghost = tmp_path / "ghost-worktree"
    subprocess.run(
        ["git", "-C", str(repo_root), "worktree", "add", "-b", "42-ghost", str(ghost)],
        check=True, capture_output=True,
    )
    assert "42-ghost" in worktree_branches(repo_root)

    shutil.rmtree(ghost)
    assert "42-ghost" not in worktree_branches(repo_root)


def test_claim_conflicts_names_an_own_dir_and_a_map_row_that_claim_one_key(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shape #271 was filed for, and the one resolution answers silently.

    `test_resolve_spec_dir_keeps_a_branchs_own_dir_over_a_later_epic_claim` pins
    that the child's directory wins. Nothing pinned that anyone is told the
    epic's map row was read and set aside, which is how a decomposed epic leaves
    its sub-issue on a separate pipeline with no explanation.
    """
    specs = repo_root / "specs"
    own = specs / "200-child"
    own.mkdir(parents=True)
    (own / "spec.md").write_text("# the child's own work\n")
    epic = specs / "100-parent"
    epic.mkdir(parents=True)
    (epic / "delivery.md").write_text(_delivery_map("**#200** — the child"))
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(specs))

    assert claim_conflicts(repo_root) == [("200", [own], [epic])]


def test_claim_conflicts_names_two_map_rows_that_claim_one_key(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second shape, where resolution returns nothing at all.

    `test_resolve_spec_dir_refuses_a_key_two_features_both_claim` pins the
    refusal. Unresolved is loud in the sense that the pipeline stops, and silent
    about *why* — the two rows that caused it are never named, so the person
    holding the branch has nowhere to look.
    """
    specs = repo_root / "specs"
    for name in ("539-coa-taxonomy", "543-chart-consolidation"):
        (specs / name).mkdir(parents=True)
        (specs / name / "delivery.md").write_text(_delivery_map("#544"))
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(specs))

    conflict, = claim_conflicts(repo_root)
    assert conflict.key == "544"
    assert conflict.own == []
    assert conflict.mapped == [specs / "539-coa-taxonomy", specs / "543-chart-consolidation"]


def test_claim_conflicts_is_silent_for_an_epic_that_lists_its_own_key(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A grouping map that names the epic itself alongside its children is the
    ordinary shape, not a disagreement — one feature claiming one key twice. A
    check that fires here fires on most decomposed epics, and a report on the
    ordinary case is how a real collision gets scrolled past."""
    specs = repo_root / "specs"
    epic = specs / "100-epic"
    epic.mkdir(parents=True)
    (epic / "delivery.md").write_text(_delivery_map("**#100** — the epic", "**#200** — a child"))
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(specs))

    assert claim_conflicts(repo_root) == []


def test_claim_conflicts_reads_a_missing_spec_root_without_raising(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repo that has installed wfctl and not yet run the pipeline has no spec
    root on disk. `doctor` runs this check before the manifest gate, so the
    absent directory is the first thing it meets in a fresh repo — iterdir on it
    would take the whole command down."""
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(repo_root / "nowhere"))

    assert claim_conflicts(repo_root) == []


def test_claim_conflicts_reads_an_unlistable_spec_root_without_raising(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A configured root is an arbitrary path off this machine, and its
    permissions have nothing to do with the repo — `is_dir()` passes on a
    directory this user cannot list. `doctor` runs this scan before the layer
    checks, so the raise took the rest of the report with it (#274)."""
    root = repo_root / "unlistable"
    root.mkdir()
    root.chmod(0o000)
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(root))
    try:
        assert claim_conflicts(repo_root) == []
    finally:
        # Restored so the tmp_path teardown can remove it.
        root.chmod(0o755)


def test_non_record_subtrees_names_declarations(tmp_path: Path) -> None:
    """An older wfctl still writes `arch none`'s declaration under the arch
    root, and it decides nothing a record decides. So `declarations/` joins
    `scans/` and `implementation/` on the list every reader of the arch root is
    handed (AGENTS.md, #370), and a stale declaration answers nothing (FR-007).
    A fourth reader added later inherits the exclusion from here rather than
    having to find every call site that needs it."""
    arch = tmp_path / "docs" / "architecture"
    assert arch / DECLARATIONS_DIR in non_record_subtrees(arch)


def test_non_record_subtrees_names_step_claims(tmp_path: Path) -> None:
    """wfctl 0.21.0 to 0.23.0 write `step none`'s claim under `step-claims/`,
    and a repo with one of them on PATH still does. Counted, that claim would
    answer the design gate for a branch that never answered it, the same
    failure `declarations/` is excluded for."""
    arch = tmp_path / "docs" / "architecture"
    assert arch / STEP_CLAIMS_DIR in non_record_subtrees(arch)


def test_non_record_subtrees_names_views(tmp_path: Path) -> None:
    """A view draws the system as it is and decides nothing. Without this entry,
    a branch that only redraws `views/container.md` reads as deciding a record,
    so the worktree guard asks for an accepted record that was never needed and
    the handoff says the boundary question was answered when it wasn't (#739)."""
    from tests.conftest import git_repo
    from wfctl.core._paths import VIEWS_DIR, records_on_this_branch, touched_on_this_branch

    repo = git_repo(tmp_path / "repo")
    _run_git("-C", str(repo), "branch", "-M", "main")
    _run_git("-C", str(repo), "switch", "-q", "-c", "9-x")
    arch = repo / "docs" / "architecture"
    (arch / VIEWS_DIR).mkdir(parents=True)
    (arch / VIEWS_DIR / "container.md").write_text("x\n")
    _run_git("-C", str(repo), "add", "docs")
    _run_git("-C", str(repo), "commit", "-q", "-m", "draw the container view")

    assert arch / VIEWS_DIR in non_record_subtrees(arch)
    assert records_on_this_branch(repo, arch, exclude=non_record_subtrees(arch)) == []
    assert touched_on_this_branch(repo, arch, exclude=non_record_subtrees(arch)) is False


# --- trunk_branch ---


def _run_git(*args: str) -> None:
    import subprocess

    subprocess.run(["git", *args], check=True, capture_output=True)


def test_trunk_in_a_bare_layout_is_the_bare_repositorys_head(tmp_path: Path) -> None:
    """A bare clone records no `origin/HEAD`, so the name guess alone picks `main`.

    Measured on a source whose default was `dev` and which also had `main`:
    `trunk_branch` returned `main` there, and a bare layout's `dev` worktree was
    refused as naming no issue. The bare repository's own `HEAD` says `dev`.
    """
    from tests.conftest import git_repo
    from wfctl.core._paths import trunk_branch

    src = git_repo(tmp_path / "src")
    _run_git("-C", str(src), "branch", "-M", "main")
    _run_git("-C", str(src), "switch", "-q", "-c", "dev")
    bare = tmp_path / "repo.git"
    _run_git("clone", "-q", "--bare", str(src), str(bare))
    wt = tmp_path / "dev"
    _run_git("-C", str(bare), "worktree", "add", "-q", str(wt), "dev")

    assert trunk_branch(wt) == "dev"


def test_trunk_falls_back_to_the_name_guess_when_the_bare_heads_branch_is_gone(
    tmp_path: Path,
) -> None:
    """`git init --bare` defaults `HEAD` to `master`, and nothing moves it when
    the default branch changes afterwards. A bare repo made that way and pushed
    only `main` still answers `master` from `symbolic-ref --short HEAD`, though
    no `refs/heads/master` exists — reading that unchecked regressed trunk
    detection below the plain name guess it replaced, refusing the `main`
    worktree as naming no issue."""
    from tests.conftest import git_repo
    from wfctl.core._paths import trunk_branch

    src = git_repo(tmp_path / "src")
    _run_git("-C", str(src), "branch", "-M", "main")
    bare = tmp_path / "repo.git"
    # `--initial-branch=master` regardless of what `init.defaultBranch` reads on
    # the machine running this test, since that is the one thing the bug needs:
    # `HEAD` naming a branch nothing was ever pushed to.
    _run_git("init", "-q", "--bare", "--initial-branch=master", str(bare))
    _run_git("-C", str(src), "push", "-q", str(bare), "main")
    wt = tmp_path / "main"
    _run_git("-C", str(bare), "worktree", "add", "-q", str(wt), "main")

    assert trunk_branch(wt) == "main"


def test_trunk_in_a_normal_layout_ignores_the_main_checkouts_branch(tmp_path: Path) -> None:
    """The shared `HEAD` is the main checkout's current branch outside a bare layout.

    Read unguarded, a main checkout sitting on a feature branch would make that
    branch trunk for every worktree, and `touched_on_this_branch` would diff
    against it.
    """
    from tests.conftest import git_repo
    from wfctl.core._paths import trunk_branch

    main = git_repo(tmp_path / "main")
    _run_git("-C", str(main), "branch", "-M", "main")
    _run_git("-C", str(main), "switch", "-q", "-c", "9-feature")
    wt = tmp_path / "wt"
    _run_git("-C", str(main), "worktree", "add", "-q", str(wt), "-b", "10-x", "main")

    assert trunk_branch(wt) == "main"


def _declare_trunk(root: Path, value: object) -> None:
    import json

    (root / "wfctl.json").write_text(json.dumps({"trunk": value}))


def _bare_layout_whose_head_is_main(tmp_path: Path) -> tuple[Path, Path]:
    """A bare clone carrying `main` and `dev`, its own HEAD on `main`, and one
    linked worktree per branch — the layout where discovery answers `main`."""
    from tests.conftest import git_repo

    src = git_repo(tmp_path / "src")
    _run_git("-C", str(src), "branch", "-M", "main")
    _run_git("-C", str(src), "branch", "dev")
    bare = tmp_path / "repo.git"
    _run_git("clone", "-q", "--bare", str(src), str(bare))
    main_wt, dev_wt = tmp_path / "main", tmp_path / "dev"
    _run_git("-C", str(bare), "worktree", "add", "-q", str(main_wt), "main")
    _run_git("-C", str(bare), "worktree", "add", "-q", str(dev_wt), "dev")
    return main_wt, dev_wt


def test_a_declared_trunk_overrules_the_bare_repositorys_head(tmp_path: Path) -> None:
    """The failure #509 was filed about, in real git: a bare layout whose trunk
    is `dev` but whose HEAD, and whose name guess, both say `main`. Discovery
    has no source that can know better, so the repository says so itself."""
    from wfctl.core._paths import trunk_branch

    _, dev_wt = _bare_layout_whose_head_is_main(tmp_path)
    assert trunk_branch(dev_wt) == "main"

    _declare_trunk(dev_wt, "dev")
    assert trunk_branch(dev_wt) == "dev"


def test_a_declared_trunk_is_read_as_origins_copy_when_the_remote_has_it(
    tmp_path: Path,
) -> None:
    """Discovery hands back `origin/main`, and a declaration of the same branch
    has to land on the same commits. Used verbatim, `"trunk": "main"` would diff
    against a local `main` that can sit behind origin's, and records already on
    trunk would read as this branch's."""
    from tests.conftest import git_repo
    from wfctl.core._paths import trunk_branch

    src = git_repo(tmp_path / "src")
    _run_git("-C", str(src), "branch", "-M", "main")
    _run_git("-C", str(src), "branch", "dev")
    clone = tmp_path / "clone"
    _run_git("clone", "-q", str(src), str(clone))
    assert trunk_branch(clone) == "origin/main"

    _declare_trunk(clone, "main")
    assert trunk_branch(clone) == "origin/main"
    _declare_trunk(clone, "dev")
    assert trunk_branch(clone) == "origin/dev"


def test_a_declared_trunk_only_on_this_machine_is_read_as_the_local_branch(
    tmp_path: Path,
) -> None:
    """A repository with no origin, which is also what a bare clone looks like,
    since it keeps no remote-tracking refs by default."""
    from tests.conftest import git_repo
    from wfctl.core._paths import trunk_branch

    repo = git_repo(tmp_path / "repo")
    _run_git("-C", str(repo), "branch", "-M", "main")
    _run_git("-C", str(repo), "branch", "dev")
    _declare_trunk(repo, "dev")

    assert trunk_branch(repo) == "dev"


@pytest.mark.parametrize("value", ["release", "", 5, ["dev"], None])
def test_a_declared_trunk_that_names_no_branch_is_never_replaced_by_a_guess(
    tmp_path: Path, value: object
) -> None:
    """`main` exists here and the name guess would find it. Falling back to it
    would put a declaration wfctl could not use on the same footing as one it
    never read, which is the silence #509 was filed about."""
    from tests.conftest import git_repo
    from wfctl.core._paths import declared_trunk_problems, trunk_branch

    repo = git_repo(tmp_path / "repo")
    _run_git("-C", str(repo), "branch", "-M", "main")
    _declare_trunk(repo, value)

    assert trunk_branch(repo) is None
    assert len(declared_trunk_problems(repo)) == 1


@pytest.mark.parametrize("value", ["main~1", "main^", "HEAD", "main@{0}"])
def test_a_declared_trunk_that_is_a_revision_expression_is_not_a_branch(
    tmp_path: Path, value: str
) -> None:
    """`rev-parse --verify` parses expressions, so with a parent commit present
    `"main~1"` resolved to it and `check config` reported success while the
    branch diff ran against the wrong commit. The name has to be a ref that
    exists by exactly that spelling."""
    from tests.conftest import git_repo
    from wfctl.core._paths import declared_trunk_problems, trunk_branch

    repo = git_repo(tmp_path / "repo")
    _run_git("-C", str(repo), "branch", "-M", "main")
    _run_git("-C", str(repo), "commit", "-q", "--allow-empty", "-m", "second")
    _declare_trunk(repo, value)

    assert trunk_branch(repo) is None
    assert len(declared_trunk_problems(repo)) == 1


def test_a_declared_trunk_of_head_is_refused_in_a_clone_with_an_origin(
    tmp_path: Path,
) -> None:
    """A clone carries `refs/remotes/origin/HEAD`, so `show-ref` finds `HEAD`
    there and the declaration passed as a branch while naming whatever discovery
    guessed. The revision-expression test above cannot see this: its fixture has
    no remote, so `HEAD` fails there for a different reason."""
    from tests.conftest import git_repo
    from wfctl.core._paths import declared_trunk_problems, trunk_branch

    src = git_repo(tmp_path / "src")
    _run_git("-C", str(src), "branch", "-M", "main")
    clone = tmp_path / "clone"
    _run_git("clone", "-q", str(src), str(clone))
    _declare_trunk(clone, "HEAD")

    assert trunk_branch(clone) is None
    assert len(declared_trunk_problems(clone)) == 1


def test_an_unreadable_wfctl_json_leaves_trunk_to_discovery(tmp_path: Path) -> None:
    """`doctor` and `check config` already report a file that will not parse,
    and `trunk_branch` runs inside `start`, which is no place for a traceback."""
    from tests.conftest import git_repo
    from wfctl.core._paths import declared_trunk_problems, trunk_branch

    repo = git_repo(tmp_path / "repo")
    _run_git("-C", str(repo), "branch", "-M", "main")
    (repo / "wfctl.json").write_text("{ not json")

    assert trunk_branch(repo) == "main"
    assert declared_trunk_problems(repo) == []


def test_the_branch_diff_runs_against_a_declared_trunk(tmp_path: Path) -> None:
    """Both diff callers read trunk through `trunk_branch`, and neither is
    touched by the declaration, so this pins that the wiring reaches them. A
    record committed on `dev` before this branch was cut is trunk's, not this
    branch's; diffed against the guessed `main`, it read as work the branch did."""
    from tests.conftest import git_repo
    from wfctl.core._paths import records_on_this_branch, touched_on_this_branch

    repo = git_repo(tmp_path / "repo")
    _run_git("-C", str(repo), "branch", "-M", "main")
    _run_git("-C", str(repo), "switch", "-q", "-c", "dev")
    arch = repo / "docs" / "architecture"
    arch.mkdir(parents=True)
    (arch / "on-dev.md").write_text("x\n")
    _run_git("-C", str(repo), "add", "docs")
    _run_git("-C", str(repo), "commit", "-q", "-m", "record on dev")
    _run_git("-C", str(repo), "switch", "-q", "-c", "9-x")
    (repo / ".git" / "info" / "exclude").write_text("wfctl.json\n")

    assert touched_on_this_branch(repo, arch) is True
    assert records_on_this_branch(repo, arch) == ["on-dev"]

    _declare_trunk(repo, "dev")
    assert touched_on_this_branch(repo, arch) is False
    assert records_on_this_branch(repo, arch) == []


def test_the_three_copies_of_the_config_filename_agree() -> None:
    """`_paths` spells the filename out because importing it from `_verify`
    would pull rich into the session-restart hook's fast path. Three copies of
    one name drift apart silently, and a trunk read from a different file than
    `check config` validates would be the silence this key exists to end."""
    from wfctl import _declared, _verify
    from wfctl.core import _paths

    assert _paths._CONFIG_PATH == _verify.CONFIG_PATH == _declared.CONFIG_PATH


def test_is_main_checkout_is_true_in_the_main_checkout_and_false_in_a_linked_worktree(
    tmp_path: Path,
) -> None:
    """The store tells "running in the main checkout" from "no main checkout" with this.

    `main_checkout` answers None for both, so it can't separate the two layouts
    that need different outcomes: nothing to copy in one, and spec files saved to
    `unsaved/` in the other.
    """
    import subprocess

    from tests.conftest import git_repo

    from wfctl.core._paths import is_main_checkout

    main = git_repo(tmp_path / "main")
    worktree = tmp_path / "wt"
    subprocess.run(
        ["git", "-C", str(main), "worktree", "add", "-b", "feature", str(worktree)],
        check=True, capture_output=True,
    )

    assert is_main_checkout(main) is True
    assert is_main_checkout(worktree) is False


def test_is_main_checkout_is_false_in_a_bare_layout_worktree(tmp_path: Path) -> None:
    """A worktree of a bare repository has no main checkout, and isn't one."""
    import subprocess

    from tests.conftest import git_repo

    from wfctl.core._paths import is_main_checkout, main_checkout

    source = git_repo(tmp_path / "source")
    bare = tmp_path / "project.git"
    subprocess.run(
        ["git", "clone", "--bare", str(source), str(bare)], check=True, capture_output=True
    )
    worktree = tmp_path / "wt"
    subprocess.run(
        ["git", "-C", str(bare), "worktree", "add", "-b", "feature", str(worktree)],
        check=True, capture_output=True,
    )

    assert main_checkout(worktree) is None
    assert is_main_checkout(worktree) is False


def _check_config(repo: Path, save_on_remove: object) -> tuple[int, str]:
    import json

    from typer.testing import CliRunner

    from wfctl.cli import app

    (repo / "wfctl.json").write_text(json.dumps({"save_on_remove": save_on_remove}))
    result = CliRunner().invoke(app, ["check", "config"])
    return result.exit_code, result.output


@pytest.mark.parametrize(
    ("entries", "finding"),
    [
        (["/abs/notes"], "'save_on_remove' entry '/abs/notes' is an absolute path"),
        (["../elsewhere"], "'save_on_remove' entry '../elsewhere' resolves outside the repository"),
        ([5], "'save_on_remove' entry 5 must be a non-empty path"),
        ([""], "'save_on_remove' entry '' must be a non-empty path"),
        ("notes/", "'save_on_remove' must be a list of files or folders"),
    ],
)
def test_check_config_reports_an_unusable_save_on_remove(
    storyctl_dir: types.SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    entries: object,
    finding: str,
) -> None:
    """A skipped entry that nobody hears about looks, to its author, like one wfctl never read (FR-034)."""
    monkeypatch.setenv("NO_COLOR", "1")

    code, output = _check_config(storyctl_dir.repo_root, entries)

    assert code == 1, output
    assert finding in output


def test_check_config_does_not_report_a_save_on_remove_folder_that_is_missing(
    storyctl_dir: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Most worktrees have no `research/` yet, and that's the expected state (FR-034)."""
    monkeypatch.setenv("NO_COLOR", "1")

    code, output = _check_config(storyctl_dir.repo_root, ["research/"])

    assert code == 0, output


# --- timeout: the review check's bound on every git call (#637) ---------------


def _recording_run(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, tuple[int, str]] | None = None,
) -> list[tuple[list[str], dict[str, object]]]:
    """Replace `subprocess.run` with one that records each call's arguments.

    `answers` maps a git subcommand to the exit code and stdout it returns, so a
    test can steer a helper down the branch of its chain it wants to see. Every
    other call exits 0 with empty output.
    """
    import subprocess

    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append((list(args), kwargs))
        sub = next((a for a in args[1:] if not a.startswith("-")), "")
        code, out = (answers or {}).get(sub, (0, ""))
        return subprocess.CompletedProcess(args, code, stdout=out, stderr="")

    monkeypatch.setattr(subprocess, "run", fake)
    return calls


def _bare_trunk(repo: Path, timeout: float | None) -> object:
    from wfctl.core._paths import trunk_branch

    return trunk_branch(repo, timeout=timeout)


def _declared_trunk(repo: Path, timeout: float | None) -> object:
    from wfctl.core._paths import trunk_branch

    (repo / "wfctl.json").write_text(json.dumps({"trunk": "main"}))
    return trunk_branch(repo, timeout=timeout)


def _guessed_trunk(repo: Path, timeout: float | None) -> object:
    from wfctl.core._paths import trunk_branch

    return trunk_branch(repo, timeout=timeout)


def _detached_branch(repo: Path, timeout: float | None) -> object:
    return resolve_branch(repo, timeout=timeout)


def _agent_dir(repo: Path, timeout: float | None) -> object:
    return resolve_agent_dir(repo, "637-x", create=False, timeout=timeout)


def _project_state_dir(repo: Path, timeout: float | None) -> object:
    from wfctl.core._paths import project_state_dir

    return project_state_dir(repo, timeout=timeout)


def _project_name(repo: Path, timeout: float | None) -> object:
    return project_name(repo, timeout=timeout)


def _is_bare_layout(repo: Path, timeout: float | None) -> object:
    from wfctl.core._paths import is_bare_layout

    return is_bare_layout(repo, timeout=timeout)


def _bare_head(repo: Path, timeout: float | None) -> object:
    from wfctl.core._paths import _bare_head as bare_head

    return bare_head(repo, timeout=timeout)


def resolve_declared(repo: Path, timeout: float | None) -> object:
    from wfctl.core._paths import resolve_declared as resolve_declared

    return resolve_declared(repo, "main", timeout=timeout)


# Each case steers its helper through the whole chain the review check reaches:
# a bare layout so `trunk_branch` asks `_bare_head` and `is_bare_layout`, a
# declaration so it asks `resolve_declared`, a failed lookup at every step so
# it falls through to the name guess, and an empty branch name so
# `resolve_branch` asks for the short hash as well.
_BARE = {"symbolic-ref": (1, ""), "config": (0, "true\n"), "rev-parse": (0, "/x/.git\n")}
_TIMEOUT_CASES = [
    pytest.param(_bare_trunk, _BARE, 4, id="trunk_branch-bare"),
    pytest.param(_declared_trunk, {"show-ref": (1, "")}, 2, id="trunk_branch-declared"),
    pytest.param(
        _guessed_trunk, {"symbolic-ref": (1, ""), "config": (0, "false\n")}, 3,
        id="trunk_branch-guessed",
    ),
    pytest.param(_detached_branch, {"branch": (0, "\n"), "rev-parse": (0, "abc1234\n")}, 2,
                 id="resolve_branch"),
    pytest.param(_agent_dir, {"rev-parse": (0, ".git\n")}, 1, id="resolve_agent_dir"),
    pytest.param(_project_state_dir, {"rev-parse": (0, ".git\n")}, 1, id="project_state_dir"),
    pytest.param(_project_name, {"rev-parse": (0, ".git\n")}, 1, id="project_name"),
    pytest.param(_is_bare_layout, {"config": (0, "true\n")}, 1, id="is_bare_layout"),
    pytest.param(_bare_head, {**_BARE, "symbolic-ref": (0, "main\n")}, 4, id="_bare_head"),
    pytest.param(resolve_declared, {"show-ref": (1, "")}, 2, id="resolve_declared"),
]


@pytest.mark.parametrize(("call", "answers", "min_calls"), _TIMEOUT_CASES)
def test_every_git_call_a_helper_makes_carries_the_timeout_it_was_given(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    call: object,
    answers: dict[str, tuple[int, str]],
    min_calls: int,
) -> None:
    """The review check runs inside the worktree guard, before every Bash call,
    and bounds each git call it makes at 5 seconds. It reaches git through these
    helpers, so one call down the chain without the bound is a hook that can
    hang the agent's shell on a wedged repository."""
    monkeypatch.delenv("WFCTL_BRANCH", raising=False)
    monkeypatch.delenv("WFCTL_STATE_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    calls = _recording_run(monkeypatch, answers)

    call(tmp_path, 5)  # type: ignore[operator]

    assert len(calls) >= min_calls, calls
    assert [kw.get("timeout") for _, kw in calls] == [5] * len(calls), calls


@pytest.mark.parametrize(("call", "answers", "min_calls"), _TIMEOUT_CASES)
def test_a_helper_called_without_a_timeout_leaves_git_unbounded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    call: object,
    answers: dict[str, tuple[int, str]],
    min_calls: int,
) -> None:
    """Every existing caller passes no timeout, and gains none. A default bound
    would turn a slow `git` under `wfctl start` into a crash it never had."""
    monkeypatch.delenv("WFCTL_BRANCH", raising=False)
    monkeypatch.delenv("WFCTL_STATE_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    calls = _recording_run(monkeypatch, answers)

    call(tmp_path, None)  # type: ignore[operator]

    assert calls
    assert all(kw.get("timeout") is None for _, kw in calls), calls


def test_a_timeout_in_resolve_branch_propagates_rather_than_reading_as_detached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`resolve_branch` falls back to "detached" when git fails. A timeout
    caught the same way would hand the review check a branch name that is not
    the one checked out, and it would judge another branch's records."""
    import subprocess

    monkeypatch.delenv("WFCTL_BRANCH", raising=False)

    def hang(args: list[str], **kwargs: object) -> None:
        raise subprocess.TimeoutExpired(args, kwargs.get("timeout") or 0)

    monkeypatch.setattr(subprocess, "run", hang)

    with pytest.raises(subprocess.TimeoutExpired):
        resolve_branch(tmp_path, timeout=5)
