"""`stale-walkthrough`: a walkthrough that ran before a later code change.

In #1276 the PR reported that the live approval steps ran on earlier code, the
suite passed, and the PR claimed to close the issue. Nothing asked for the
walkthrough to run again
(`docs/architecture/walkthrough-evidence-goes-stale.md`).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest import git_repo
from tests.test_review_gate import git
from wfctl.evidence import _pre_open, _walkthrough

BRANCH = "42-keep-commits"
RERUN = (
    "  rerun the walkthrough and update its row, or say in the row, without `ran at`, "
    "why it can't be and `Decides: <who>`. It stays listed until it runs"
)


class Work:
    """A repository on an issue branch, with its spec folder outside it."""

    def __init__(self, tmp: Path) -> None:
        self.root = git_repo(tmp / "repo")
        git(self.root, "config", "user.email", "t@t")
        git(self.root, "config", "user.name", "T")
        git(self.root, "branch", "-M", "main")
        git(self.root, "checkout", "-q", "-b", BRANCH)
        self.folder = tmp / "specs" / BRANCH
        self.folder.mkdir(parents=True)

    def commit(self, path: str, text: str = "x", message: str = "") -> str:
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", message or f"edit {path}")
        return self.head()

    def head(self) -> str:
        return git(self.root, "rev-parse", "HEAD")

    def short(self, commit: str) -> str:
        return git(self.root, "rev-parse", "--short", commit)

    def rows(self, *rows: tuple[str, str]) -> None:
        (self.folder / "test-plan.md").write_text(
            "# Test plan\n\n## Implementation\n\n### Case evidence\n\n"
            "| Case | Test | Evidence |\n| --- | --- | --- |\n"
            + "".join(f"| {case} | walkthrough | {evidence} |\n" for case, evidence in rows)
        )

    def check(self) -> list[_pre_open.Problem]:
        session = _pre_open._Git(self.root, 30)
        return _walkthrough.stale_walkthroughs(session, BRANCH, self.head(), "main")


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Work:
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(tmp_path / "specs"))
    return Work(tmp_path)


def test_later_code_commits_make_a_row_stale_and_the_newest_two_are_listed(work: Work) -> None:
    """C11."""
    ran = work.commit("wfctl/x.py", "1")
    work.commit("wfctl/x.py", "2", "second")
    third = work.commit("wfctl/x.py", "3", "third")
    fourth = work.commit("wfctl/x.py", "4", "fourth")
    work.rows(("C4", f"ran at {ran}: the live steps passed"))

    problems = work.check()

    assert [(p.kind, p.subject) for p in problems] == [("fix", "C4 walkthrough is stale")]
    assert list(problems[0].lines) == [
        f"✗ stale-walkthrough: C4 ran at {ran}, and 3 later commits change code",
        f"    {work.short(fourth)} fourth",
        f"    {work.short(third)} third",
        "    …and 1 more",
        RERUN,
    ]


@pytest.mark.parametrize("later, counted", [
    (1, "1 later commit changes code"), (2, "2 later commits change code"),
])
def test_one_or_two_later_commits_are_listed_in_full(
    work: Work, later: int, counted: str,
) -> None:
    """C11's edges: no `…and` line below three."""
    ran = work.commit("wfctl/x.py", "0")
    for n in range(later):
        work.commit("wfctl/x.py", str(n + 1))
    work.rows(("C4", f"ran at {ran}"))

    lines = list(work.check()[0].lines)

    assert lines[0] == f"✗ stale-walkthrough: C4 ran at {ran}, and {counted}"
    assert len(lines) == later + 2


@pytest.mark.parametrize("paths", [
    ["tests/test_x.py", "docs/x.md", "changes/1.fix.md"], [],
], ids=["tests-docs-notes", "edit-then-revert"])
def test_a_row_stays_current_when_no_code_differs(work: Work, paths: list[str]) -> None:
    """C12. Tests, docs, and release notes can't change what a walkthrough saw,
    and a change that was reverted isn't a difference."""
    ran = work.commit("wfctl/x.py", "1")
    for path in paths:
        work.commit(path)
    if not paths:
        work.commit("wfctl/x.py", "2")
        work.commit("wfctl/x.py", "1")
    work.rows(("C4", f"ran at {ran}"))

    assert work.check() == []

def test_a_submodule_update_counts_when_git_is_set_to_ignore_submodules(work: Work) -> None:
    """`diff.ignoreSubmodules=all` hid a committed dependency change, so a
    walkthrough on the old dependency read as current."""
    first = work.commit("wfctl/x.py")
    git(work.root, "update-index", "--add", "--cacheinfo", f"160000,{first},lib")
    git(work.root, "commit", "-q", "-m", "add lib")
    ran = work.head()
    git(work.root, "update-index", "--cacheinfo", f"160000,{ran},lib")
    git(work.root, "commit", "-q", "-m", "update lib")
    git(work.root, "config", "diff.ignoreSubmodules", "all")
    work.rows(("C4", f"ran at {ran}"))

    problems = work.check()

    assert [p.subject for p in problems] == ["C4 walkthrough is stale"]
    assert "1 later commit changes code" in problems[0].lines[0]


def test_a_merge_from_main_that_changes_code_makes_the_row_stale(work: Work) -> None:
    """C13. The merge is listed too, since it's the commit that brought the
    change onto this branch."""
    ran = work.commit("wfctl/mine.py")
    git(work.root, "checkout", "-q", "main")
    work.commit("wfctl/theirs.py", message="their change")
    git(work.root, "checkout", "-q", BRANCH)
    git(work.root, "merge", "-q", "--no-ff", "-m", "Merge main", "main")
    work.rows(("C4", f"ran at {ran}"))

    assert any("Merge main" in line for p in work.check() for line in p.lines)


def test_a_commit_rebased_away_is_not_in_the_history(work: Work) -> None:
    """C14."""
    ran = work.commit("wfctl/x.py", "1")
    git(work.root, "reset", "-q", "--hard", "HEAD~1")
    work.commit("wfctl/x.py", "2")
    work.rows(("C4", f"ran at {ran}"))

    assert [list(p.lines) for p in work.check()] == [[
        f"✗ stale-walkthrough: C4 ran at {ran}, which isn't in this branch's history", RERUN,
    ]]


@pytest.mark.parametrize("evidence", [
    "passes at {ran}", "read at {ran}", "not run: no sandbox. Decides: maintainer",
])
def test_a_row_without_ran_at_is_never_called_stale(work: Work, evidence: str) -> None:
    """C15. Only `ran at` records a run, so no other wording can go stale. A
    walkthrough row without it is listed as not run."""
    ran = work.commit("wfctl/x.py", "1")
    work.commit("wfctl/x.py", "2")
    work.rows(("C4", evidence.format(ran=ran)))

    assert [p.subject for p in work.check()] == ["C4 walkthrough not run"]


@pytest.mark.parametrize("value", ["deadbee", "abc123", "a" * 41, "HEAD"])
def test_a_value_git_cannot_read_as_a_commit_is_not_in_the_history(
    work: Work, value: str,
) -> None:
    """C23, C29. An unreadable row must not read as current."""
    work.commit("wfctl/x.py")
    work.rows(("C4", f"ran at {value}"))

    assert [p.lines[0] for p in work.check()] == [
        f"✗ stale-walkthrough: C4 ran at {value}, which isn't in this branch's history"
    ]


@pytest.mark.parametrize("form", ["`{ran}`", "{upper}", "{ran}.", "{full}"])
def test_the_id_after_ran_at_is_read_in_the_ways_a_row_writes_it(work: Work, form: str) -> None:
    """C29. Backticks, capitals, a closing period, and a full 40-character id."""
    full = work.commit("wfctl/x.py", "1")
    ran = work.short(full)
    work.commit("wfctl/x.py", "2")
    value = form.format(ran=ran, upper=ran.upper(), full=full)
    work.rows(("C4", f"passes at 9f8e7d6; ran at {value}"))

    assert [p.lines[0] for p in work.check()] == [
        f"✗ stale-walkthrough: C4 ran at {value.strip('`.')}, and 1 later commit changes code"
    ]


def test_an_uncommitted_edit_leaves_a_row_current(work: Work) -> None:
    """The maintainer's rule compares commits."""
    ran = work.commit("wfctl/x.py", "1")
    (work.root / "wfctl" / "x.py").write_text("2")
    work.rows(("C4", f"ran at {ran}"))

    assert work.check() == []


@pytest.mark.parametrize("plan", [
    None,
    "# Test plan\n\n## Obligations\n\nNone.\n",
    "## Implementation\n\n### Case evidence\n\n| Case | Test | Evidence |\n"
    "| --- | --- | --- |\n| C4 | ran at deadbee |\n",
], ids=["no-plan", "no-heading", "short-row"])
def test_a_plan_with_no_readable_row_reports_nothing(work: Work, plan: str | None) -> None:
    """C30. No walkthrough has recorded a commit."""
    if plan is not None:
        (work.folder / "test-plan.md").write_text(plan)

    assert work.check() == []


def walkthrough_plan(work: Work, evidence: str | None, disposition: str = "planned") -> None:
    """A plan whose one walkthrough case is C4, with `evidence` as its row, or
    no row at all."""
    row = "" if evidence is None else f"| C4 | walkthrough | {evidence} |\n"
    (work.folder / "test-plan.md").write_text(
        "# Test plan\n\n## Obligations\n\n"
        "| ID | Source | Expected outcome | Level | Disposition | Cases |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        f"| O2 | AC1 | a restore works offline | walkthrough | {disposition} | C4 |\n\n"
        "## Cases\n\n| ID | Test | Shows | Fails before |\n| --- | --- | --- | --- |\n"
        "| C4 | walkthrough: restore with no network | O2 | |\n\n"
        "## Implementation\n\n### Case evidence\n\n"
        "| Case | Test | Evidence |\n| --- | --- | --- |\n" + row
    )


def test_a_blocked_walkthrough_stays_listed_until_it_runs(work: Work) -> None:
    """A row rewritten without `ran at` was skipped, so the next run reported
    nothing and the requirement was lost."""
    work.commit("wfctl/x.py")
    walkthrough_plan(work, "not run: needs the maintainer's login. Decides: maintainer")

    first, second = work.check(), work.check()

    assert first == second
    assert [(p.kind, p.subject) for p in first] == [("person", "C4 walkthrough not run")]
    assert list(first[0].lines) == [
        "⚠ stale-walkthrough: C4 walkthrough not run",
        "    unverified: O2 a restore works offline",
        "    not run: needs the maintainer's login. Decides: maintainer",
        "  next: run it and write `ran at <commit>`, or the maintainer accepts the risk on O2",
    ]


@pytest.mark.parametrize("evidence", [None, "", "skipped for now"])
def test_an_unrun_walkthrough_with_nobody_named_is_the_agents_to_fix(
    work: Work, evidence: str | None,
) -> None:
    """A deleted row, or one that names no one to decide, is work left undone
    rather than a block."""
    work.commit("wfctl/x.py")
    walkthrough_plan(work, evidence)

    assert [(p.kind, p.subject) for p in work.check()] == [("fix", "C4 walkthrough not run")]


@pytest.mark.parametrize("disposition", [
    "accepted risk (maintainer, issue #42)", "withdrawn (merged into O1)",
])
def test_a_person_closing_the_obligation_closes_the_walkthrough(
    work: Work, disposition: str,
) -> None:
    """The way out a plan already has for a case that will never run."""
    work.commit("wfctl/x.py")
    walkthrough_plan(work, "not run: no device. Decides: maintainer", disposition)

    assert work.check() == []


@pytest.mark.parametrize("disposition", [
    "accepted risk",
    "accepted risk pending approval",
    "accepted risk (maintainer)",
    "accepted risk (maintainer, pending)",
    "accepted risk (maintainer, issue #42) pending approval",
    "withdrawn",
    "withdrawn ()",
    "withdrawn pending approval",
    "withdrawn (awaiting the maintainer)",
    "withdrawn (merged into O2) was reverted (O5 is open again)",
])
def test_an_incomplete_closing_disposition_keeps_the_walkthrough_listed(
    work: Work, disposition: str,
) -> None:
    """The word alone closed the case, so a walkthrough nobody ran and nobody
    accepted dropped off the list."""
    work.commit("wfctl/x.py")
    walkthrough_plan(work, "not run: no device. Decides: maintainer", disposition)

    assert [(p.kind, p.subject) for p in work.check()] == [("person", "C4 walkthrough not run")]


def test_an_unrun_supplemental_walkthrough_is_listed(work: Work) -> None:
    """A supplemental case has its row only under `Case evidence`, keyed by
    `Case`. Reading its `ID` column, which it hasn't got, dropped it."""
    work.commit("wfctl/x.py")
    walkthrough_plan(work, "ran at " + work.head())
    plan = work.folder / "test-plan.md"
    plan.write_text(
        plan.read_text()
        + "| C9 | walkthrough: supplemental, for O2 | not run: needs a login. Decides: maintainer |\n"
    )

    found = work.check()

    assert [(p.kind, p.subject) for p in found] == [("person", "C9 walkthrough not run")]
    assert "    unverified: O2 a restore works offline" in found[0].lines


def test_an_obligation_range_in_shows_keeps_an_open_obligation_open(work: Work) -> None:
    """`O1 - O3` read as its two ends closed a walkthrough that O2 still needed."""
    work.commit("wfctl/x.py")
    walkthrough_plan(work, None, "accepted risk (maintainer, issue #42)")
    plan = work.folder / "test-plan.md"
    plan.write_text(
        plan.read_text()
        .replace(
            "| O2 | AC1 |",
            "| O1 | AC1 | first | walkthrough | accepted risk (maintainer, issue #42) | C4 |\n"
            "| O3 | AC1 | third | walkthrough | accepted risk (maintainer, issue #42) | C4 |\n"
            "| O2 | AC1 |",
        )
        .replace(
            "| a restore works offline | walkthrough | accepted risk (maintainer, issue #42) |",
            "| a restore works offline | walkthrough | planned |",
        )
        .replace("| O2 | |", "| O1 - O3 | |")
    )

    assert [p.subject for p in work.check()] == ["C4 walkthrough not run"]


def test_a_walkthrough_escalated_under_an_id_waits_on_a_person(work: Work) -> None:
    """The plan contract lets a row point at its question under `Escalations`,
    where `Decides` is, so it isn't the agent's to fix."""
    work.commit("wfctl/x.py")
    walkthrough_plan(work, "escalated as E1")

    assert [p.kind for p in work.check()] == ["person"]
