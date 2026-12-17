"""Tests for `wfctl arch agent-accept` and the `check-body` finding that goes with it.

Each refusal here is a control from `agent-accepts-own-records`: the agent may
accept a record only while auto-approve is on, only one its own branch adds, and
never one with a threat model. The record's "Must keep catching" list names the
forms, and each one has a test below that fails if the command lets it through.
Every refusal also has to leave the record's bytes alone, since a half-written
accept is still an accept in the PR diff.

The repositories are clones with an `origin` whose `origin/HEAD` is set, because
the command reads the trunk from the default branch's `wfctl.json`, and only a
clone like that has a default branch to read.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
from typer.testing import CliRunner

from wfctl.arch import AGENT_ACCEPT
from wfctl.arch import _records as _arch
from wfctl.cli import app
from wfctl.evidence import grant_auto_approve, revoke_auto_approve

from tests.conftest import BRANCH_ID, give_id, init_git, MODE_ON, use_state_folder

runner = CliRunner()

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 100">'
    '<text x="10" y="20">writes the file</text></svg>\n'
)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
    ).stdout


def _record_text(slug: str, status: str = "proposed", extra: str = "", log: str = "") -> str:
    return (
        f"---\nstatus: {status}\ndiagram: state\n---\n\n# {slug}\n\n## Decision\n\nx\n\n"
        f"## Boundary\n\n```mermaid\nflowchart LR\n  A --> B\n```\n\n{extra}"
        f"## Log\n\n- 2026-03-14  proposed    — x\n{log}"
    )


def _svg_record_text(slug: str) -> str:
    return (
        f"---\nstatus: proposed\ndiagram: data-flow\n---\n\n# {slug}\n\n## Decision\n\nx\n\n"
        f"## Boundary\n\n![the flow](drawings/{slug}-data-flow.svg)\n\n"
        "## Log\n\n- 2026-03-14  proposed    — x\n"
    )


@dataclass
class Repo:
    root: Path
    arch: Path
    state: Path

    def record(self, slug: str) -> Path:
        return self.arch / f"{slug}.md"

    def run(self, *args: str):  # type: ignore[no-untyped-def]
        return runner.invoke(app, list(args))

    def agent_accept(self, slug: str):  # type: ignore[no-untyped-def]
        return self.run("arch", "agent-accept", slug)

    def commit(self, message: str) -> None:
        _git(self.root, "add", "-A")
        _git(self.root, "commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repo:
    """A clone of an `origin` whose `main` holds three records, on a branch.

    `main` holds `trunk-proposed`, `trunk-accepted`, and `trunk-drawn`, an
    accepted record with an SVG drawing. `old` is a branch cut before any of
    them, for the test where the working tree names it as the trunk. The
    branch `814-work` starts from `main`, and auto-approve is granted in its
    state dir.
    """
    upstream = init_git(tmp_path / "upstream")
    arch = upstream / "docs" / "architecture"
    arch.mkdir(parents=True)
    (upstream / "README.md").write_text("x\n")
    _git(upstream, "add", "-A")
    _git(upstream, "commit", "-q", "-m", "init")
    _git(upstream, "branch", "old")
    (arch / "trunk-proposed.md").write_text(_record_text("trunk-proposed"))
    (arch / "trunk-accepted.md").write_text(_record_text("trunk-accepted"))
    (arch / "drawings").mkdir()
    (arch / "drawings" / "trunk-drawn-data-flow.svg").write_text(_SVG)
    (arch / "trunk-drawn.md").write_text(_svg_record_text("trunk-drawn"))
    for slug in ("trunk-accepted", "trunk-drawn"):
        _arch.accept(_arch.parse_record(arch / f"{slug}.md"), "2026-03-15", "on #1")
    _git(upstream, "add", "-A")
    _git(upstream, "commit", "-q", "-m", "records")

    clone = tmp_path / "clone"
    subprocess.run(
        ["git", "clone", "-q", str(upstream), str(clone)], check=True, capture_output=True,
    )
    for key, val in (("user.email", "test@test.com"), ("user.name", "Test")):
        _git(clone, "config", key, val)
    _git(clone, "switch", "-q", "-c", "814-work")

    state = use_state_folder(monkeypatch, tmp_path / "state", clone, "814-work")
    monkeypatch.setenv("WFCTL_REPO_ROOT", str(clone))
    monkeypatch.setenv("WFCTL_BRANCH", "814-work")
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(clone / "docs" / "architecture"))
    monkeypatch.chdir(clone)
    # No terminal and no host that asks: the agent's accept needs neither.
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: False)
    monkeypatch.delenv("CLAUDECODE", raising=False)
    give_id(clone, "814-work")
    grant_auto_approve(state, True, BRANCH_ID)
    return Repo(clone, clone / "docs" / "architecture", state)


def _new(repo: Repo, slug: str = "branch-decision", extra: str = "") -> Path:
    path = repo.record(slug)
    path.write_text(_record_text(slug, extra=extra))
    repo.commit(f"add {slug}")
    return path


def _refused(repo: Repo, slug: str, *expected: str) -> None:
    path = repo.record(slug)
    before = path.read_bytes() if path.exists() else None
    result = repo.agent_accept(slug)
    assert result.exit_code == 1, result.output
    for line in expected:
        assert line in result.output, result.output
    after = path.read_bytes() if path.exists() else None
    assert after == before


# --- Must let through ------------------------------------------------------------

def test_the_agent_accepts_a_record_its_branch_adds(repo: Repo) -> None:
    """Must let through 1: the stop #816 removes. The Log line is the only
    trace that nobody approved the record in the session, so its wording is
    the assertion."""
    path = _new(repo)

    result = repo.agent_accept("branch-decision")

    assert result.exit_code == 0, result.output
    assert f"✓ branch-decision is accepted — {AGENT_ACCEPT}" in result.output
    record = _arch.parse_record(path)
    assert record.status == "accepted"
    assert _arch.agent_accepted(record)


def test_an_uncommitted_record_the_branch_adds_is_accepted(repo: Repo) -> None:
    """The skills tell the agent to accept a record as soon as it's complete,
    which can be before the commit that adds it."""
    repo.record("draft").write_text(_record_text("draft"))

    result = repo.agent_accept("draft")

    assert result.exit_code == 0, result.output


def test_the_agent_accepts_its_own_record_again_after_amending_it(repo: Repo) -> None:
    """Must let through 2: the amendment is the agent's own decision on its own
    branch, so it's accepted on the same terms as the first version."""
    path = _new(repo)
    assert repo.agent_accept("branch-decision").exit_code == 0
    with path.open("a") as f:
        f.write("- 2026-03-20  amended     — y\n")

    result = repo.agent_accept("branch-decision")

    assert result.exit_code == 0, result.output
    assert "amendment accepted" in result.output
    assert _arch.agent_accepted(_arch.parse_record(path))


def test_the_dry_run_still_writes_nothing_under_auto_approve(repo: Repo) -> None:
    """Must let through 5. The skills run the dry run before the accept, so it
    has to stay a rehearsal whatever the mode."""
    path = _new(repo)
    before = path.read_bytes()

    result = repo.run("arch", "check-accept", "branch-decision")

    assert result.exit_code == 0, result.output
    assert path.read_bytes() == before


def test_the_listing_names_the_agents_command(repo: Repo) -> None:
    """The listing's last line is what the agent copies, so it has to name the
    command the agent may run. The listing leaves out records the trunk had,
    so the branch adds one to list."""
    _new(repo)

    result = repo.run("arch", "agent-accept")

    assert result.exit_code == 1
    assert "wfctl arch agent-accept <slug>" in result.output
    assert "--yes" not in result.output


@pytest.mark.parametrize(("name", "reply"), [
    ("branch-decisoin", "did you mean one of these?\n    branch-decision\n"),
    (
        "zzzz",
        "Proposed, and promotable:\n    branch-decision\n\n  wfctl arch agent-accept <slug>\n",
    ),
], ids=["close", "unlike-any"])
def test_an_unknown_name_gets_the_agents_own_help(repo: Repo, name: str, reply: str) -> None:
    """The user's accept and the agent's find their records separately since
    #756, so the user's tests no longer cover this. The command named at the
    end has to be the one the agent may run."""
    path = _new(repo)
    before = path.read_bytes()

    result = repo.run("arch", "agent-accept", name)

    assert result.exit_code == 1, result.output
    assert result.output.startswith(f"✗ No record '{name}'")
    assert result.output.endswith(reply)
    assert path.read_bytes() == before


def test_the_agents_accept_still_takes_one_record(repo: Repo) -> None:
    """The user's accept takes several names since #756, and the agent's was
    left as it is, so the agent still decides about one record at a time."""
    paths = [_new(repo, "branch-decision"), _new(repo, "branch-choice")]
    before = [path.read_bytes() for path in paths]

    result = repo.run("arch", "agent-accept", "branch-decision", "branch-choice")

    assert result.exit_code == 2, result.output
    assert "unexpected extra argument" in result.output
    assert [path.read_bytes() for path in paths] == before


def test_a_successful_agent_accept_prints_these_two_lines_and_no_more(repo: Repo) -> None:
    """#756 gives the user's accept a closing count and several names. The
    agent's accept shares its code and takes one record, so this pins its whole
    output: a count there would change what an unattended run reads."""
    path = _new(repo)

    result = repo.agent_accept("branch-decision")

    entry = path.read_text().splitlines()[-1]
    assert result.exit_code == 0
    assert result.output == (
        f"✓ branch-decision is accepted — {AGENT_ACCEPT}\n  Logged: {entry}\n"
    )


def test_a_refused_agent_accept_prints_the_problem_and_no_more(repo: Repo) -> None:
    """The other half of the same promise. `Nothing was accepted.` closes the
    user's refused run, and the agent's still ends after the record's path (#756)."""
    path = _new(repo)
    path.write_text(path.read_text().replace("```mermaid\nflowchart LR\n  A --> B\n```\n\n", ""))
    blockers = _arch.accept_blockers(_arch.parse_record(path))
    assert len(blockers) == 1, "guards the premise: one problem to print"
    before = path.read_bytes()

    result = repo.agent_accept("branch-decision")

    assert result.exit_code == 1
    assert result.output == (
        "✗ branch-decision cannot be accepted yet.\n"
        f"    {blockers[0]}\n\n"
        "  docs/architecture/branch-decision.md\n"
    )
    assert path.read_bytes() == before


# --- Must keep catching ----------------------------------------------------------

def test_auto_approve_off_refuses(repo: Repo) -> None:
    """Item 1. With the mode off, the user accepts every record, as before."""
    _new(repo)
    grant_auto_approve(repo.state, False, None)

    _refused(
        repo, "branch-decision",
        "runs only while auto-approve is on, and it's off.",
        "wfctl arch accept branch-decision",
    )


def test_auto_approve_revoked_by_the_review_cap_refuses_with_its_reason(repo: Repo) -> None:
    """Item 2. The cap turned the mode off for a reason the user should see."""
    _new(repo)
    revoke_auto_approve(repo.state, "the review cap was reached")

    _refused(
        repo, "branch-decision",
        "wfctl turned it off: the review cap was reached.",
    )


@pytest.mark.parametrize("contents", [None, "[]", "{not json"])
def test_a_missing_or_unreadable_mode_file_refuses(repo: Repo, contents: str | None) -> None:
    """Item 3. A state dir that lost the file falls back to the user."""
    _new(repo)
    mode = repo.state / "mode.json"
    if contents is None:
        mode.unlink()
    else:
        mode.write_text(contents)

    _refused(repo, "branch-decision", "runs only while auto-approve is on")


def test_a_mode_file_with_no_grant_behind_it_refuses(repo: Repo) -> None:
    """Item 4. A hand edit of `mode.json` after the cap fired reads on, and the
    newest mode event is still the revocation."""
    _new(repo)
    revoke_auto_approve(repo.state, "cap")
    (repo.state / "mode.json").write_text(MODE_ON)

    _refused(repo, "branch-decision", "found auto-approve on with no grant behind it")


def test_a_proposed_record_from_the_trunk_refuses(repo: Repo) -> None:
    """Item 5. Proposed records on `main` were written for other changes, and
    some are held for the user on purpose."""
    _refused(
        repo, "trunk-proposed",
        "trunk-proposed was on main before this branch, so the user accepts it.",
    )


def test_an_amended_record_from_the_trunk_refuses(repo: Repo) -> None:
    """Item 6. The amendment is new on the branch, and the record isn't."""
    with repo.record("trunk-accepted").open("a") as f:
        f.write("- 2026-03-20  amended     — y\n")
    repo.commit("amend")

    _refused(repo, "trunk-accepted", "trunk-accepted was on main before this branch")


def test_a_redrawn_record_from_the_trunk_refuses(repo: Repo) -> None:
    """Item 7. A redraw signs off a drawing on a record the user accepted."""
    (repo.arch / "drawings" / "trunk-drawn-data-flow.svg").write_text(
        _SVG.replace("writes the file", "writes two files")
    )
    repo.commit("redraw")

    _refused(repo, "trunk-drawn", "trunk-drawn was on main before this branch")


@pytest.mark.parametrize("heading", ["## Threat model", "## Threat Model"])
def test_a_branch_record_with_a_threat_model_refuses(repo: Repo, heading: str) -> None:
    """Item 8. The user accepts every threat model, and a capital M is not how
    a security record gets past the check."""
    _new(repo, extra=f"{heading}\n\nx\n\n")

    _refused(repo, "branch-decision", "branch-decision has a threat model, so the user accepts it.")


def test_a_branch_record_a_person_accepted_stays_theirs_after_an_amendment(repo: Repo) -> None:
    """Security run 001, s1. A person accepted the record with its threat
    model, the section was stripped and an amendment logged, and the agent's
    accept would otherwise put the amended text in force with nobody asked."""
    path = _new(repo)
    with path.open("a") as f:
        f.write("- 2026-03-20  accepted    — approved at the permission prompt\n")
        f.write("- 2026-03-21  amended     — dropped the threat model\n")
    text = path.read_text().replace("status: proposed", "status: accepted")
    path.write_text(text)
    repo.commit("person accepted, then amended")

    _refused(
        repo, "branch-decision",
        "branch-decision was accepted by a person, so the user accepts its amendments.",
    )


def test_no_trunk_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Item 9. With no `origin` and no branch that looks like a trunk, wfctl
    can't tell which records are new, and "can't tell" is never "new"."""
    root = init_git(tmp_path / "solo")
    _git(root, "switch", "-q", "-c", "814-work")
    arch = root / "docs" / "architecture"
    arch.mkdir(parents=True)
    (arch / "r.md").write_text(_record_text("r"))
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "r")
    state = use_state_folder(monkeypatch, tmp_path / "state", root, "814-work")
    monkeypatch.setenv("WFCTL_REPO_ROOT", str(root))
    monkeypatch.setenv("WFCTL_BRANCH", "814-work")
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(arch))
    monkeypatch.chdir(root)
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: False)
    give_id(root, "814-work")
    grant_auto_approve(state, True, BRANCH_ID)
    before = (arch / "r.md").read_bytes()

    result = runner.invoke(app, ["arch", "agent-accept", "r"])

    assert result.exit_code == 1, result.output
    assert "wfctl couldn't find the trunk branch, so it can't tell whether r is new" in result.output
    assert (arch / "r.md").read_bytes() == before


def test_a_trunk_git_cant_read_refuses(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    """Item 9, the other half: wfctl named the trunk and couldn't read its tree."""
    _new(repo)
    monkeypatch.setattr("wfctl.core.on_trunk_at_base", lambda *a: None)

    _refused(repo, "branch-decision", "wfctl couldn't read main, so it can't tell")


def test_a_trunk_the_working_tree_redefines_is_not_the_one_read(repo: Repo) -> None:
    """The agent can edit the branch's `wfctl.json`. Naming an older trunk there
    would move the merge base back and make a trunk record read as new, so the
    trunk comes from `main`'s copy, as reviews read it."""
    _git(repo.root, "fetch", "-q", "origin", "old:refs/remotes/origin/old")
    (repo.root / "wfctl.json").write_text('{"trunk": "old"}\n')

    _refused(repo, "trunk-proposed", "trunk-proposed was on main before this branch")


def test_a_gap_the_persons_accept_refuses_is_refused_the_same_way(repo: Repo) -> None:
    """Item 10. The agent's accept runs every check the person's does, so a
    record with no drawing prints what the dry run prints."""
    path = repo.record("undrawn")
    path.write_text(
        "---\nstatus: proposed\n---\n\n# undrawn\n\n## Log\n\n- 2026-03-14  proposed    — x\n"
    )
    repo.commit("undrawn")
    rehearsal = repo.run("arch", "check-accept", "undrawn").output

    _refused(repo, "undrawn", rehearsal.strip().splitlines()[0])


# --- check-body ------------------------------------------------------------------

def _body(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "body.md"
    path.write_text(text)
    return path


def _agent_findings(output: str) -> list[str]:
    return [line for line in output.splitlines() if "was accepted by the agent" in line]


def test_check_body_names_an_agent_accepted_record_the_body_leaves_out(
    repo: Repo, tmp_path: Path,
) -> None:
    """User Story 3, scenario 1. The reviewer reads the body, and the record
    is one nobody approved in the session."""
    _new(repo)
    assert repo.agent_accept("branch-decision").exit_code == 0
    repo.commit("accept")

    result = repo.run("check-body", str(_body(tmp_path, "## Summary\n\nA change.\n")))

    assert result.exit_code == 1
    assert _agent_findings(result.output) == [
        "⚠ branch-decision was accepted by the agent on this branch, and the body "
        "doesn't name it. List each record the agent accepted, so the reviewer knows "
        "nobody approved it in the session."
    ]


def test_check_body_is_quiet_once_the_body_names_the_record(repo: Repo, tmp_path: Path) -> None:
    """Scenario 2: the slug anywhere in the body is enough."""
    _new(repo)
    assert repo.agent_accept("branch-decision").exit_code == 0
    repo.commit("accept")

    result = repo.run(
        "check-body", str(_body(tmp_path, "## Summary\n\nThe agent accepted branch-decision.\n")),
    )

    assert _agent_findings(result.output) == []


def test_check_body_ignores_records_a_person_accepted(repo: Repo, tmp_path: Path) -> None:
    """Scenario 3, and a person's later accept clearing the agent's."""
    path = _new(repo)
    assert repo.agent_accept("branch-decision").exit_code == 0
    with path.open("a") as f:
        f.write("- 2026-03-20  amended     — y\n")
        f.write("- 2026-03-21  accepted    — approved at the permission prompt\n")
    repo.commit("person accepts")

    result = repo.run("check-body", str(_body(tmp_path, "## Summary\n\nA change.\n")))

    assert _agent_findings(result.output) == []


def test_check_body_still_finds_the_record_when_the_branch_redefines_its_trunk(
    repo: Repo, tmp_path: Path,
) -> None:
    """Code run 001, c2. The listing read the trunk from the branch's own
    `wfctl.json`, so naming this branch as the trunk hid every committed agent
    accept. It reads the trunk the accept reads, from the default branch."""
    _new(repo)
    assert repo.agent_accept("branch-decision").exit_code == 0
    repo.commit("accept")
    _git(repo.root, "fetch", "-q", "origin", "old:refs/remotes/origin/old")
    (repo.root / "wfctl.json").write_text('{"trunk": "old"}\n')

    result = repo.run("check-body", str(_body(tmp_path, "## Summary\n\nA change.\n")))

    assert len(_agent_findings(result.output)) == 1


def test_check_body_reads_a_longer_slug_as_a_different_record(
    repo: Repo, tmp_path: Path,
) -> None:
    """Code run 001, c1 and c2. A substring test let `branch-decision-v2` in
    the body stand for `branch-decision`."""
    _new(repo)
    assert repo.agent_accept("branch-decision").exit_code == 0
    repo.commit("accept")

    result = repo.run(
        "check-body", str(_body(tmp_path, "## Summary\n\nSee branch-decision-v2.\n")),
    )

    assert len(_agent_findings(result.output)) == 1


def test_check_body_skips_an_agent_accept_the_trunk_already_carries(
    repo: Repo, tmp_path: Path,
) -> None:
    """A record the agent accepted in an earlier PR is on the trunk as it is
    here, and this PR's body has nothing to say about it."""
    upstream = repo.root.parent / "upstream"
    path = upstream / "docs" / "architecture" / "trunk-proposed.md"
    _arch.accept(_arch.parse_record(path), "2026-03-15", AGENT_ACCEPT)
    _git(upstream, "commit", "-q", "-am", "an earlier PR's accept")
    _git(repo.root, "fetch", "-q", "origin")
    _git(repo.root, "merge", "-q", "origin/main")

    result = repo.run("check-body", str(_body(tmp_path, "## Summary\n\nA change.\n")))

    assert _agent_findings(result.output) == []


def test_check_body_lists_every_agent_accept_when_it_cant_read_the_trunk(
    repo: Repo, tmp_path: Path,
) -> None:
    """The check shouldn't pass where the accept would refuse, and the body
    still has to be able to clear it (code run 002, c1). A branch naming
    itself as the trunk is one way to get there."""
    _new(repo)
    assert repo.agent_accept("branch-decision").exit_code == 0
    repo.commit("accept")
    (repo.root / "wfctl.json").write_text('{"trunk": "814-work"}\n')

    bare = repo.run("check-body", str(_body(tmp_path, "## Summary\n\nA change.\n")))
    named = repo.run(
        "check-body", str(_body(tmp_path, "## Summary\n\nThe agent accepted branch-decision.\n")),
    )

    assert len(_agent_findings(bare.output)) == 1
    assert "check-body couldn't read the trunk" in bare.output
    assert _agent_findings(named.output) == []
    assert "couldn't read the trunk" not in named.output


def test_check_body_asks_nothing_of_a_record_amended_on_the_trunk_since_the_branch_left(
    repo: Repo, tmp_path: Path,
) -> None:
    """Code run 002, c2. Compared with the trunk's tip, a branch behind the
    trunk was asked about an agent-accepted record a later trunk PR changed,
    which it never touched. The later PR removes the record here, so a tip
    comparison finds no copy and reports it, while the branch point still
    has the copy (PR #907, CodeRabbit)."""
    upstream = repo.root.parent / "upstream"
    path = upstream / "docs" / "architecture" / "trunk-proposed.md"
    _arch.accept(_arch.parse_record(path), "2026-03-15", AGENT_ACCEPT)
    _git(upstream, "commit", "-q", "-am", "an earlier PR's accept")
    _git(repo.root, "fetch", "-q", "origin")
    _git(repo.root, "merge", "-q", "origin/main")
    _git(upstream, "rm", "-q", "docs/architecture/trunk-proposed.md")
    _git(upstream, "commit", "-q", "-m", "a later trunk PR removes it")
    _git(repo.root, "fetch", "-q", "origin")

    result = repo.run("check-body", str(_body(tmp_path, "## Summary\n\nA change.\n")))

    assert _agent_findings(result.output) == []


def test_check_body_skips_an_earlier_accept_on_a_crlf_checkout(
    repo: Repo, tmp_path: Path,
) -> None:
    """Code run 003, c1 and c2. With `core.autocrlf`, the working copy holds
    CRLF while git stores LF, so a byte comparison read an earlier PR's
    agent-accepted record as changed on this branch."""
    upstream = repo.root.parent / "upstream"
    path = upstream / "docs" / "architecture" / "trunk-proposed.md"
    _arch.accept(_arch.parse_record(path), "2026-03-15", AGENT_ACCEPT)
    _git(upstream, "commit", "-q", "-am", "an earlier PR's accept")
    _git(repo.root, "fetch", "-q", "origin")
    _git(repo.root, "merge", "-q", "origin/main")
    _git(repo.root, "config", "core.autocrlf", "true")
    local = repo.record("trunk-proposed")
    local.unlink()
    _git(repo.root, "checkout", "--", str(local))
    assert b"\r\n" in local.read_bytes()

    result = repo.run("check-body", str(_body(tmp_path, "## Summary\n\nA change.\n")))

    assert _agent_findings(result.output) == []


def test_check_body_skips_an_earlier_agent_accept_this_branch_only_edits(
    repo: Repo, tmp_path: Path,
) -> None:
    """Code run 004, c1 and c2. A record the agent accepted in an earlier PR
    and amended here was reported as accepted by the agent on this branch,
    which is false. The agent's line is the earlier PR's, so it asks nothing."""
    upstream = repo.root.parent / "upstream"
    path = upstream / "docs" / "architecture" / "trunk-proposed.md"
    _arch.accept(_arch.parse_record(path), "2026-03-15", AGENT_ACCEPT)
    _git(upstream, "commit", "-q", "-am", "an earlier PR's accept")
    _git(repo.root, "fetch", "-q", "origin")
    _git(repo.root, "merge", "-q", "origin/main")
    with repo.record("trunk-proposed").open("a") as f:
        f.write("- 2026-03-20  amended     — a typo fix on this branch\n")
    repo.commit("amend")

    result = repo.run("check-body", str(_body(tmp_path, "## Summary\n\nA change.\n")))

    assert _agent_findings(result.output) == []


def test_a_testing_policy_record_stays_the_maintainers(repo: Repo) -> None:
    """Code run 004, c2. The testing-strategy skill drafts policy for the
    maintainer to accept, and an agent accepting the rules its own work is
    judged by would be grading that work."""
    _new(repo, slug="testing-policy-cli")

    _refused(
        repo, "testing-policy-cli",
        "testing-policy-cli is a testing policy, so the maintainer accepts it.",
    )


def test_a_testing_policy_is_refused_as_one_even_when_the_trunk_is_unknown(repo: Repo) -> None:
    """The policy check needs only the record's name, so it runs before the
    trunk check. After it, an agent in this clone would be told to fix
    `origin/HEAD`, and would then be refused anyway."""
    _new(repo, slug="testing-policy-cli")
    _git(repo.root, "remote", "set-head", "origin", "--delete")

    _refused(
        repo, "testing-policy-cli",
        "✗ testing-policy-cli is a testing policy, so the maintainer accepts it.",
    )


def test_a_trunk_read_from_the_working_tree_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #907, CodeRabbit. With no `origin/HEAD` to trust, the trunk comes
    from the working tree's `wfctl.json`, which the agent can point at an
    older branch. The accept refuses rather than measuring from that trunk."""
    root = init_git(tmp_path / "solo")
    (root / "README.md").write_text("x\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    _git(root, "switch", "-q", "-c", "814-work")
    arch = root / "docs" / "architecture"
    arch.mkdir(parents=True)
    (arch / "r.md").write_text(_record_text("r"))
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "r")
    state = use_state_folder(monkeypatch, tmp_path / "state", root, "814-work")
    monkeypatch.setenv("WFCTL_REPO_ROOT", str(root))
    monkeypatch.setenv("WFCTL_BRANCH", "814-work")
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(arch))
    monkeypatch.chdir(root)
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: False)
    give_id(root, "814-work")
    grant_auto_approve(state, True, BRANCH_ID)
    before = (arch / "r.md").read_bytes()

    result = runner.invoke(app, ["arch", "agent-accept", "r"])

    assert result.exit_code == 1, result.output
    assert "wfctl couldn't confirm the trunk from the default branch" in result.output
    assert (arch / "r.md").read_bytes() == before


def test_a_record_changed_after_the_checks_isnt_accepted(
    repo: Repo, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #907, CodeRabbit. The checks read the record once and the write
    reads it again, so an edit in between would put text that never passed
    the checks in force. The accept refuses when the record changed."""
    path = _new(repo)
    real = _arch.accept_blockers

    def edit_then_check(record):  # type: ignore[no-untyped-def]
        path.write_text(path.read_text().replace("## Decision\n\nx\n", "## Decision\n\ny\n"))
        return real(record)

    monkeypatch.setattr("wfctl.arch.accept_blockers", edit_then_check)

    result = repo.agent_accept("branch-decision")

    assert result.exit_code == 1, result.output
    assert "branch-decision changed while wfctl was checking it" in result.output
    assert _arch.parse_record(path).status == "proposed"


def test_the_listing_leaves_out_records_the_agent_cant_accept(repo: Repo) -> None:
    """Code run 006, c3 and c4, and earlier rounds. The listing offered
    testing policies and records with a threat model, which the command then
    refused, so an agent that took the listing at its word hit a refusal."""
    _new(repo, slug="testing-policy-cli")
    _new(repo, slug="secured", extra="## Threat model\n\nx\n\n")
    _new(repo, slug="plain")

    result = repo.run("arch", "agent-accept")

    assert "plain" in result.output
    assert "testing-policy-cli" not in result.output
    assert "secured" not in result.output


def test_a_drawing_changed_after_the_checks_isnt_signed_off(
    repo: Repo, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Code run 006, c3. The write fingerprints the SVG as it is then, so a
    drawing edited after the checks would be signed off although no check
    read it. The accept refuses when a drawing changed too."""
    svg = repo.arch / "drawings" / "drawn-decision-data-flow.svg"
    svg.write_text(_SVG)
    path = repo.record("drawn-decision")
    path.write_text(_svg_record_text("drawn-decision"))
    repo.commit("add drawn-decision")
    real = _arch.accept_blockers

    def redraw_then_check(record):  # type: ignore[no-untyped-def]
        svg.write_text(_SVG.replace("writes the file", "writes another file"))
        return real(record)

    monkeypatch.setattr("wfctl.arch.accept_blockers", redraw_then_check)

    result = repo.agent_accept("drawn-decision")

    assert result.exit_code == 1, result.output
    assert "drawn-decision changed while wfctl was checking it" in result.output
    assert _arch.parse_record(path).status == "proposed"


def test_a_record_changed_just_before_the_write_isnt_accepted(
    repo: Repo, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #907, CodeRabbit. The write read the file again after the last
    comparison, so an edit in that gap, such as adding a threat model, went in
    force. The write now refuses when the file isn't what was checked."""
    path = _new(repo)
    real = _arch._read_lines

    def edit_then_read(record):  # type: ignore[no-untyped-def]
        path.write_text(path.read_text().replace("## Log", "## Threat model\n\nx\n\n## Log"))
        return real(record)

    monkeypatch.setattr("wfctl.arch._records._read_lines", edit_then_read)

    result = repo.agent_accept("branch-decision")

    assert result.exit_code == 1, result.output
    assert "changed while wfctl was checking it" in result.output
    assert _arch.parse_record(path).status == "proposed"


def test_a_record_that_supersedes_another_stays_the_users(repo: Repo) -> None:
    """Security run 008, s3. A successor replaces a decision someone else
    accepted, so accepting it would overrule that decision with nobody asked."""
    path = repo.record("successor")
    path.write_text(_record_text("successor").replace(
        "status: proposed\n", "status: proposed\nsupersedes: trunk-accepted\n",
    ))
    repo.commit("add successor")

    _refused(repo, "successor", "successor supersedes another record, so the user accepts it.")


def test_a_record_named_as_a_successor_on_another_records_log_stays_the_users(
    repo: Repo,
) -> None:
    """Security run 009, s1. wfctl also reads a successor from the replaced
    record's `superseded — by <slug>` Log line, so a record named there
    overrules that decision as much as one with `supersedes`."""
    with repo.record("trunk-accepted").open("a") as f:
        f.write("- 2026-12-01  superseded  — by successor: x\n")
    _new(repo, "successor")

    _refused(repo, "successor", "successor supersedes another record, so the user accepts it.")
    listing = repo.agent_accept("")
    assert "successor" not in listing.output.split("Proposed, and promotable:")[-1]



def test_an_inherited_git_location_refuses(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    """Code run 007, c4. The trunk's name comes from git calls that keep an
    inherited `GIT_DIR`, so one pointing at another clone could name a trunk
    that moves the branch point back."""
    _new(repo)
    monkeypatch.setenv("GIT_DIR", str(repo.root / ".git"))

    _refused(repo, "branch-decision", "GIT_DIR is set")


def test_a_trunk_lookup_error_names_its_cause(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    """Code run 007, c4. The refusal printed a fixed line and dropped the
    error, which names the fix, such as setting `origin/HEAD`."""
    from wfctl import _review

    def fail(*_a: object, **_k: object) -> None:
        raise _review.ReviewError("the trunk is the branch under review")

    monkeypatch.setattr(_review, "review_trunk", fail)
    _new(repo)

    _refused(
        repo, "branch-decision",
        "wfctl couldn't find the trunk branch", "the trunk is the branch under review",
    )



def test_a_record_moved_before_the_reread_refuses(
    repo: Repo, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #907, CodeRabbit. The read just before the write sat outside any
    handler, so a record moved mid-command ended in a traceback."""
    from wfctl import arch

    path = _new(repo)
    real = arch.accept_blockers

    def move_then_check(record):  # type: ignore[no-untyped-def]
        found = real(record)
        path.rename(path.with_suffix(".moved"))
        return found

    monkeypatch.setattr(arch, "accept_blockers", move_then_check)

    result = repo.agent_accept("branch-decision")

    assert result.exit_code == 1, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "couldn't read branch-decision again" in result.output



def test_a_trunk_record_moved_with_its_folder_stays_the_users(
    repo: Repo, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Security run 010, s2 and s4. The trunk check looked up the record's
    path, so a branch that moved the whole records folder and kept every slug
    made each trunk record read as new."""
    _git(repo.root, "mv", "docs/architecture", "docs/records")
    repo.commit("move the records folder")
    moved = repo.root / "docs" / "records"
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(moved))
    before = (moved / "trunk-proposed.md").read_bytes()

    result = repo.agent_accept("trunk-proposed")

    assert result.exit_code == 1, result.output
    assert "trunk-proposed was on main before this branch" in result.output
    assert (moved / "trunk-proposed.md").read_bytes() == before



def test_check_body_skips_an_earlier_agent_accept_after_the_folder_moves(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Code run 008, c2 and c3. check-body read the branch point's copy by
    the record's current path, so after a folder move every earlier PR's
    agent accept read as this branch's."""
    upstream = repo.root.parent / "upstream"
    path = upstream / "docs" / "architecture" / "trunk-proposed.md"
    _arch.accept(_arch.parse_record(path), "2026-03-15", AGENT_ACCEPT)
    _git(upstream, "commit", "-q", "-am", "an earlier PR's accept")
    _git(repo.root, "fetch", "-q", "origin")
    _git(repo.root, "merge", "-q", "origin/main")
    _git(repo.root, "mv", "docs/architecture", "docs/records")
    repo.commit("move the records folder")
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(repo.root / "docs" / "records"))

    result = repo.run("check-body", str(_body(tmp_path, "## Summary\n\nA change.\n")))

    assert _agent_findings(result.output) == []


def test_the_listing_leaves_out_records_the_trunk_had(repo: Repo) -> None:
    """Code run 008, c4, and PR #907, CodeRabbit. The listing offered every
    proposed record on the trunk, and the command then refused each one."""
    _new(repo)

    result = repo.agent_accept("")

    listed = result.output.split("Proposed, and promotable:")[-1]
    assert "branch-decision" in listed
    assert "trunk-proposed" not in listed



def test_the_listing_says_the_trunks_records_wait_on_the_user(repo: Repo) -> None:
    """Code run 009, c1, c2, c3, and c4. With every proposed record from the
    trunk, the listing said nothing was promotable, which told an unattended
    agent nothing was waiting when each one waits on the user."""
    result = repo.agent_accept("")

    assert result.exit_code == 1
    assert "nothing is promotable" not in result.output
    assert "No record this branch adds is waiting" in result.output
    assert "the user accepts them" in result.output


def test_the_listing_says_when_it_cant_read_the_trunk(
    repo: Repo, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Code run 009, c1 and c2. With no trunk to read, the listing can't leave
    out the trunk's records, so it lists them and says why."""
    monkeypatch.setattr("wfctl.cli._agent_trunk_base", lambda *_a: None)
    _new(repo)

    result = repo.agent_accept("")

    assert "wfctl couldn't read the trunk" in result.output
    assert "branch-decision" in result.output
    assert "trunk-proposed" in result.output



def test_the_listing_leaves_out_a_record_outside_the_repository(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #907, CodeRabbit. The trunk check can't place a record outside the
    repository and refuses it, so the listing offered one the command then
    refused."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "far-away.md").write_text(_record_text("far-away"))
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(outside))

    result = repo.agent_accept("")

    assert "far-away" not in result.output.split("Proposed, and promotable:")[-1]


def test_a_record_moved_during_the_write_refuses(
    repo: Repo, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #907, CodeRabbit. The write reads the record once more, and a record
    moved just before that ended in a traceback."""
    from wfctl.arch import _records

    path = _new(repo)
    real = _records._read_lines

    def move_then_read(p):  # type: ignore[no-untyped-def]
        path.rename(path.with_suffix(".moved"))
        return real(p)

    monkeypatch.setattr(_records, "_read_lines", move_then_read)

    result = repo.agent_accept("branch-decision")

    assert result.exit_code == 1, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "couldn't read branch-decision" in result.output


def test_check_body_reads_the_records_folder_copy_over_another_same_named_file(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #907, CodeRabbit. After a folder move, check-body took the first
    file of the same name anywhere on the trunk, which can be an unrelated
    copy without the agent's Log line."""
    upstream = repo.root.parent / "upstream"
    path = upstream / "docs" / "architecture" / "trunk-proposed.md"
    _arch.accept(_arch.parse_record(path), "2026-03-15", AGENT_ACCEPT)
    (upstream / "archive").mkdir()
    (upstream / "archive" / "trunk-proposed.md").write_text("an unrelated copy\n")
    _git(upstream, "add", "-A")
    _git(upstream, "commit", "-q", "-m", "an earlier PR's accept, and an archive")
    _git(repo.root, "fetch", "-q", "origin")
    _git(repo.root, "merge", "-q", "origin/main")
    _git(repo.root, "mv", "docs/architecture", "docs/records")
    repo.commit("move the records folder")
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(repo.root / "docs" / "records"))

    result = repo.run("check-body", str(_body(tmp_path, "## Summary\n\nA change.\n")))

    assert _agent_findings(result.output) == []



def test_a_record_outside_the_repository_says_why_it_refuses(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Code run 010, c4. A record outside the repository was refused as if
    git couldn't read the trunk, when the reason is that the PR can't show
    its Log line."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "far-away.md").write_text(_record_text("far-away"))
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(outside))

    _refused(repo, "far-away", "far-away is outside the repository")


def test_check_body_lists_every_agent_accept_with_an_inherited_git_location(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Code run 010, c1. With GIT_DIR inherited, the trunk's name could come
    from another repository, so check-body treats the trunk as unreadable
    and lists every record the agent accepted."""
    upstream = repo.root.parent / "upstream"
    path = upstream / "docs" / "architecture" / "trunk-proposed.md"
    _arch.accept(_arch.parse_record(path), "2026-03-15", AGENT_ACCEPT)
    _git(upstream, "commit", "-q", "-am", "an earlier PR's accept")
    _git(repo.root, "fetch", "-q", "origin")
    _git(repo.root, "merge", "-q", "origin/main")
    monkeypatch.setenv("GIT_DIR", str(repo.root / ".git"))

    result = repo.run("check-body", str(_body(tmp_path, "## Summary\n\nA change.\n")))

    assert len(_agent_findings(result.output)) == 1
    assert "couldn't read the trunk" in result.output


def test_a_record_named_by_an_earlier_superseded_line_stays_the_users(repo: Repo) -> None:
    """Code run 010, c3. A record can be superseded more than once, and only
    the last superseded line was read, so a successor named on an earlier
    one went unseen."""
    with repo.record("trunk-accepted").open("a") as f:
        f.write("- 2026-12-01  superseded  — by successor: x\n")
        f.write("- 2026-12-02  superseded  — by another: y\n")
    _new(repo, "successor")

    _refused(repo, "successor", "successor supersedes another record, so the user accepts it.")


# --- agent_accept_blocker, shared with status (#1009) ----------------------------

def _plain(tmp_path: Path, slug: str, text: str) -> "_arch.Record":
    path = tmp_path / f"{slug}.md"
    path.write_text(text)
    return _arch.parse_record(path)


@pytest.mark.parametrize(
    ("slug", "extra", "log", "supersedes", "expected"),
    [
        ("testing-policy-cli", "", "", "", "testing-policy"),
        ("branch-decision", "", "- 2026-03-20  accepted    — approved at the prompt\n", "",
         "person-accepted"),
        ("branch-decision", "", "", "trunk-accepted", "supersedes"),
        ("branch-decision", "## Threat Model\n\nx\n\n", "", "", "threat-model"),
        ("branch-decision", "", "", "", None),
    ],
)
def test_agent_accept_blocker_names_the_refusal_status_reads(
    tmp_path: Path, slug: str, extra: str, log: str, supersedes: str, expected: str | None,
) -> None:
    """C28 (#1009). Status reports `approval` for a record the agent can't
    accept, and it decides that from this function. If status kept its own copy
    of these four checks, a fifth added to `agent-accept` would be one status
    never reported, and the run would end at the guard with a vaguer message.
    The trunk and grant checks read git and the state dir, so they aren't here.
    """
    text = _record_text(slug, extra=extra, log=log)
    if supersedes:
        text = text.replace("status: proposed\n", f"status: proposed\nsupersedes: {supersedes}\n")
    record = _plain(tmp_path, slug, text)
    replaced = _plain(tmp_path, "trunk-accepted", _record_text("trunk-accepted"))

    assert _arch.agent_accept_blocker(record, [record, replaced]) == expected


def test_agent_accept_blocker_reads_a_successor_named_on_another_records_log(
    tmp_path: Path,
) -> None:
    """C28. A successor named only on the replaced record's Log line is still a
    successor, as `agent-accept` reads it."""
    record = _plain(tmp_path, "successor", _record_text("successor"))
    replaced = _plain(
        tmp_path, "trunk-accepted",
        _record_text("trunk-accepted", log="- 2026-12-01  superseded  — by successor: x\n"),
    )

    assert _arch.agent_accept_blocker(record, [record, replaced]) == "supersedes"
