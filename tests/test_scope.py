"""The branch's agreed scope: what wfctl saves, and when it says the issue changed.

On #1039, a criterion added to the issue during a review went unnoticed for 22
minutes, until a reviewer compared hashes. These tests hold the check that
finds it at once, and that leaves a typo fix alone.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.conftest import git_repo
from wfctl import cli
from wfctl.evidence import _scope

ISSUE = "Keep discarded commits\n\n- [ ] Commits survive a removal\n- [ ] A restore works offline\n"
FILES = (_scope.AGREED, _scope.JUDGED, _scope.CHANGES)
DECISION = ["--by", "Andre", "--where", "issue #42", "--reason", "The new criterion is wanted"]


def blob(text: str) -> str:
    data = text.encode()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def flat(text: str) -> str:
    return " ".join(text.split())


class Branch:
    """A repository on an issue branch, with a tracker whose issue is a file."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.specs = root / "specs"
        self.folder = self.specs / "42-keep-commits"
        self.folder.mkdir(parents=True)
        self.issue_file = root / "issue.txt"
        self.asked = root / "asked.txt"
        self.issue(ISSUE)
        self.tracker()

    def issue(self, text: str) -> None:
        self.issue_file.write_bytes(text.encode())

    def tracker(self, argv: list[str] | None = None, *, raw: str | None = None) -> None:
        """Point `content` at `argv`, or write `raw` as the whole config. The
        default prints the issue file and notes which issue was asked for."""
        read = ["sh", "-c", f'echo "$1" >> {self.asked}; cat {self.issue_file}', "sh", "{id}"]
        folder = self.root / ".agents" / "trackers"
        folder.mkdir(parents=True, exist_ok=True)
        config = {"verbs": {"content": argv or read}}
        (folder / "fake.json").write_text(raw if raw is not None else json.dumps(config))
        (self.root / ".wf-skills-manifest.json").write_text(json.dumps({"tracker": "fake"}))

    def no_tracker(self) -> None:
        (self.root / ".wf-skills-manifest.json").write_text("{}")

    def unread(self, how: str, monkeypatch: pytest.MonkeyPatch) -> None:
        if how == "timeout":
            monkeypatch.setattr("wfctl.tracker._tracker.READ_TIMEOUT", 0.2)
            self.tracker(["sleep", "5"])
        elif how == "unsupported":
            self.tracker(raw=json.dumps({"verbs": {"view": ["true"]}}))
        elif how == "bad-config":
            self.tracker(raw="{not json")
        else:
            self.tracker({"failed": ["false"], "none": ["true"]}[how])

    def run(self, *args: str) -> tuple[int, str]:
        result = CliRunner().invoke(cli.app, ["scope", *args])
        assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
        return result.exit_code, result.output

    def check(self) -> tuple[int, str]:
        """`scope check` without its coverage lines, which `test_coverage.py`
        holds. These cases are about what the check says of the issue."""
        code, out = self.run("check")
        return code, "".join(
            line for line in out.splitlines(keepends=True) if "acceptance-coverage" not in line
        )

    def rows(self, *rows: tuple[str, str, str]) -> None:
        """Write the record by hand, as (date, issue text, outcome)."""
        lines = ["# Scope changes", "", "| Date | Issue text | Outcome | Decided by | Where | Reason |",
                 "| --- | --- | --- | --- | --- | --- |"]
        lines += [f"| {date} | {blob(text)} | {outcome} | Andre | issue #42 | because |"
                  for date, text, outcome in rows]
        (self.folder / _scope.CHANGES).write_text("\n".join(lines) + "\n")

    def recorded(self, agreed: str = ISSUE, judged: str | None = None) -> None:
        (self.folder / _scope.AGREED).write_bytes(agreed.encode())
        (self.folder / _scope.JUDGED).write_bytes((judged or agreed).encode())

    def plan(self, *rows: str) -> None:
        (self.folder / "test-plan.md").write_text(
            "# Test plan\n\n## Inputs\n\n| Input | Identity |\n| --- | --- |\n"
            + "".join(f"{row}\n" for row in rows) + "\n## Policy\n\nNone.\n"
        )

    def saved(self) -> dict[str, bytes]:
        return {name: (self.folder / name).read_bytes()
                for name in FILES if (self.folder / name).exists()}


@pytest.fixture
def branch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Branch:
    root = git_repo(tmp_path / "repo")
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("WFCTL_REPO_ROOT", str(root))
    monkeypatch.setenv("WFCTL_BRANCH", "42-keep-commits")
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(root / "specs"))
    monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "state"))
    (tmp_path / "state").mkdir()
    return Branch(root)


# --- what a first save writes ---


def test_a_save_keeps_the_issue_text_with_only_its_line_endings_changed(branch: Branch) -> None:
    """C1. GitHub sends `\\r\\n` from its web editor, and a test plan hashes
    the text with `\\n`. Trimming a trailing newline would give the saved scope
    an id that no plan's issue row can hold."""
    branch.issue("Café résumé\r\n\r\n- [ ] One\r\n\r\n\r\n")

    code, _ = branch.run("save")

    assert code == 0
    kept = (branch.folder / _scope.AGREED).read_bytes() if branch.saved() else b""
    assert kept == "Café résumé\n\n- [ ] One\n\n\n".encode()
    shown = CliRunner().invoke(cli.app, ["issue", "content", "42"]).stdout_bytes
    piped = subprocess.run(
        ["git", "hash-object", "--stdin"], input=shown, capture_output=True, check=True,
    ).stdout.decode().strip()
    assert piped in (branch.folder / _scope.CHANGES).read_text()
    assert (branch.folder / _scope.JUDGED).read_bytes() == kept


@pytest.mark.parametrize("plan_lists_it", [False, True])
def test_a_second_save_keeps_the_first_scope(branch: Branch, plan_lists_it: bool) -> None:
    """C2. Every `/test-planning` run saves, so a save that replaced the scope
    would agree to whatever the issue says by then."""
    branch.run("save")
    first = branch.saved()
    assert set(first) == set(FILES)
    if plan_lists_it:
        branch.plan(f"| agreed-scope.md | {blob(ISSUE)} |")
    branch.issue(ISSUE + "- [ ] Something new\n")

    code, out = branch.run("save")

    assert code == 0
    assert "already" in out
    assert branch.saved() == first


# --- the states ---


def test_the_check_tells_a_match_a_change_and_a_settled_edit_apart(branch: Branch) -> None:
    """C4. An edit that's put back matches again, since the work never moved."""
    edited = ISSUE.replace("offline", "off-line")
    branch.recorded()
    branch.rows(("2026-12-14", ISSUE, "agreed"))
    assert branch.check() == (0, "✓ scope: issue #42 matches the agreed scope\n")

    branch.issue(edited)
    code, out = branch.check()
    assert (code, out.splitlines()[0]) == (1, "✗ scope: issue #42 changed since 2026-12-14")

    branch.rows(("2026-12-14", ISSUE, "agreed"), ("2026-12-15", edited, "editorial"))
    code, out = branch.check()
    assert code == 0
    assert out.splitlines()[0] == "✓ scope: issue #42 changed, recorded as editorial on 2026-12-15"

    branch.issue(ISSUE)
    assert branch.check()[1].startswith("✓ scope: issue #42 matches")


def test_nothing_saved_says_how_to_save_and_is_not_a_success(branch: Branch) -> None:
    """C5. The id ties the save to this text, so an edit made while the agent
    reads the issue isn't saved as agreed."""
    code, out = branch.run("check")
    assert code == 2
    assert out.splitlines() == [
        "⚠ scope: no agreed scope is recorded for this branch",
        f"  run: wfctl scope save --issue-text {blob(ISSUE)}",
    ]


def test_nothing_saved_and_an_unread_issue_still_says_how_to_save(
    branch: Branch, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C5. With no text there's no id to print."""
    branch.unread("failed", monkeypatch)
    code, out = branch.run("check")
    assert code == 2
    assert out.splitlines() == [
        "⚠ scope: no agreed scope is recorded for this branch", "  run: wfctl scope save",
    ]


def test_the_check_writes_nothing(branch: Branch) -> None:
    """The command says so, and it used to create the branch's state folder and
    delete old session files before it compared anything."""
    state = branch.root.parent / "state"
    branch.run("check")
    assert list(state.rglob("*")) == []


@pytest.mark.parametrize("how", ["timeout", "failed", "unsupported", "bad-config", "none"])
def test_an_issue_that_cannot_be_read_is_unknown(
    branch: Branch, monkeypatch: pytest.MonkeyPatch, how: str,
) -> None:
    """C5. Read as a match, a tracker outage would hide a new requirement."""
    branch.recorded()
    branch.rows(("2026-12-14", ISSUE, "agreed"))
    branch.unread(how, monkeypatch)

    code, out = branch.run("check")

    assert code == 2
    assert f"couldn't read issue #42 ({how}), so a change is unknown" in flat(out)


@pytest.mark.parametrize("live", [ISSUE, ISSUE + "by hand\n"])
def test_a_scope_edited_by_hand_is_reported_even_when_it_matches_the_issue(
    branch: Branch, live: str,
) -> None:
    """C7. Otherwise adding a requirement to both the file and the issue would
    agree to it with nobody asked."""
    branch.recorded(agreed=ISSUE + "by hand\n")
    branch.rows(("2026-12-14", ISSUE, "agreed"))
    branch.issue(live)

    code, out = branch.run("check")

    assert code == 2
    assert "agreed-scope.md doesn't match its record" in flat(out)


def test_a_branch_with_nothing_to_compare_says_so(
    branch: Branch, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C19. Neither is a match, since nothing was compared."""
    monkeypatch.setenv("WFCTL_BRANCH", "tidy-readme")
    code, out = branch.run("check")
    assert (code, out) == (
        2, "ℹ scope: this branch names no issue, so there is nothing to compare\n")
    assert branch.run("save")[0] == 0

    monkeypatch.setenv("WFCTL_BRANCH", "42-keep-commits")
    branch.no_tracker()
    code, out = branch.run("check")
    assert (code, out) == (
        2, "ℹ scope: this repository has no tracker, so there is nothing to compare\n")
    code, out = branch.run("save")
    assert code == 0
    assert "nothing to compare" in out
    assert branch.saved() == {}


def test_a_sub_feature_reads_its_parents_scope_and_issue(
    branch: Branch, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C20. The branch's own key would compare the sub-issue with the parent's
    scope, and report every line of it as a change."""
    branch.recorded()
    branch.rows(("2026-12-14", ISSUE, "agreed"))
    (branch.folder / "delivery.md").write_text(
        "# Delivery\n\n## Issue Grouping Map\n\n| Issue | Tasks |\n| --- | --- |\n| #77 | T001 |\n")
    monkeypatch.setenv("WFCTL_BRANCH", "77-restore-command")

    assert branch.check() == (0, "✓ scope: issue #42 matches the agreed scope\n")
    assert branch.asked.read_text().split() == ["42"]


def test_a_branch_name_with_a_slash_still_names_its_issue(
    branch: Branch, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The key was read from the folder's last part, `part`, so the save wrote
    nothing, exited 0, and the check was off for the whole branch."""
    monkeypatch.setenv("WFCTL_BRANCH", "43-feature/part")

    assert branch.run("save")[0] == 0
    assert (branch.specs / "43-feature" / "part" / _scope.AGREED).exists()
    assert branch.check() == (0, "✓ scope: issue #43 matches the agreed scope\n")


@pytest.mark.parametrize("missing", [_scope.AGREED, _scope.CHANGES])
def test_one_lost_file_is_unknown_and_a_save_needs_a_decision(
    branch: Branch, missing: str,
) -> None:
    """C36. A save that filled in a lost file would agree to the live issue, and
    the amendments on record would go with it."""
    branch.recorded()
    branch.rows(("2026-12-14", ISSUE, "agreed"))
    (branch.folder / missing).unlink()
    before = branch.saved()

    code, out = branch.run("check")
    assert code == 2
    assert f"{missing} is missing" in flat(out)

    code, out = branch.run("save")
    assert code == 1
    assert missing in out and "the maintainer decides" in flat(out)
    assert branch.saved() == before


@pytest.mark.parametrize("damage", [
    "| 2026-12-15 | not-an-id | editorial | agent | session | typo |",
    "| 2026-12-15 | " + "a" * 40 + " | editorial | agent | session |",
    "| 2026-12-15 | " + "a" * 40 + " | approved | agent | session | typo |",
    "| soon | " + "a" * 40 + " | editorial | agent | session | typo |",
    "| 2026-12-15 | " + "a" * 40 + " | editorial | agent | session |  |",
    "<<<<<<< HEAD",
])
def test_a_row_that_cannot_be_read_is_unknown(branch: Branch, damage: str) -> None:
    """C36. Skipping the row could skip the one that declined a requirement."""
    branch.recorded()
    branch.rows(("2026-12-14", ISSUE, "agreed"))
    changes = branch.folder / _scope.CHANGES
    changes.write_text(changes.read_text() + damage + "\n")
    before = branch.saved()

    code, out = branch.run("check")
    assert code == 2
    assert "scope-changes.md can't be read" in flat(out)
    assert branch.run("save")[0] == 1
    assert branch.saved() == before


def test_a_record_that_is_not_text_never_crashes_the_check(branch: Branch) -> None:
    """C36."""
    branch.recorded()
    (branch.folder / _scope.CHANGES).write_bytes(b"\xff\xfe\x00")
    code, out = branch.run("check")
    assert code == 2
    assert "scope-changes.md can't be read" in flat(out)


def test_losing_only_the_last_judged_text_is_not_damage(branch: Branch) -> None:
    """C36. That file only shortens the difference, and the agreed text is
    still there to compare with."""
    branch.recorded()
    branch.rows(("2026-12-14", ISSUE, "agreed"))
    (branch.folder / _scope.JUDGED).unlink()
    before = branch.saved()

    code, out = branch.run("save")
    assert code == 0
    assert "already" in out
    assert branch.saved() == before


# --- what the check prints ---


def test_an_added_and_a_removed_criterion_both_show(branch: Branch) -> None:
    """C6."""
    branch.recorded()
    branch.rows(("2026-12-14", ISSUE, "agreed"))
    live = ISSUE.replace("- [ ] A restore works offline", "- [ ] A restore keeps the author")
    branch.issue(live)

    _, out = branch.check()

    assert out.splitlines() == [
        "✗ scope: issue #42 changed since 2026-12-14",
        "    - - [ ] A restore works offline",
        "    + - [ ] A restore keeps the author",
        f"  issue text: {blob(live)}",
        "  settle it: resolving-engineering-findings, references/agreed-scope.md",
    ]


@pytest.mark.parametrize("state", ["changed", "settled", "mismatched"])
def test_each_state_that_can_be_recorded_prints_the_issue_texts_id(
    branch: Branch, state: str,
) -> None:
    """C57. Without the id, the agent has to work it out with a git command."""
    live = ISSUE + "- [ ] New\n"
    branch.recorded(agreed=ISSUE + "by hand\n" if state == "mismatched" else ISSUE)
    rows = [("2026-12-14", ISSUE, "agreed")]
    if state == "settled":
        rows.append(("2026-12-15", live, "declined"))
    branch.rows(*rows)
    branch.issue(live)

    assert f"issue text: {blob(live)}" in branch.run("check")[1]


def test_issue_text_prints_inert(branch: Branch) -> None:
    """C21. Anyone can edit a public issue, and its text reaches a terminal and
    an agent here."""
    branch.recorded()
    branch.rows(("2026-12-14", ISSUE, "agreed"))
    branch.issue(ISSUE + "[red]x[/red] [/red] \x1b[2Jgone\x07\n")

    _, out = branch.run("check")

    assert "+ [red]x[/red] [/red] \\x1b[2Jgone\\x07" in out
    assert "\x1b" not in out


# --- a save that refuses, or can't read ---

# Each refusal contracts/scope-command.md gives for `save`, written out here so
# a refusal added to the code without a case fails the comparison below.
SAVE_REFUSALS = {
    "plan-read-another-text", "plan-lists-a-scope", "record-damaged",
    "decision-incomplete", "decision-placeholder", "decided-by-agent",
    "issue-text-changed",
}


def test_every_refusal_of_save_has_a_case() -> None:
    """C14."""
    assert set(_scope.SAVE_REFUSALS) == SAVE_REFUSALS


@pytest.mark.parametrize("options", [[], DECISION], ids=["first", "decided"])
def test_a_save_refuses_a_text_that_changed_since_it_was_read(
    branch: Branch, options: list[str],
) -> None:
    """An edit between the agent's read and the save was saved as agreed, with a
    requirement or a credential nobody had looked at."""
    read = blob(ISSUE)
    branch.issue(LIVE)
    code, out = branch.run("save", "--issue-text", read, *options)
    assert code == 1
    assert "wfctl scope check" in out
    assert branch.saved() == {}
    direct = _scope.save_scope(branch.root, "42-keep-commits", issue_text=read)
    assert (direct.exit_code, direct.refusal) == (1, "issue-text-changed")

    assert branch.run("save", "--issue-text", blob(LIVE), *options)[0] == 0
    assert (branch.folder / _scope.AGREED).read_text() == LIVE


@pytest.mark.parametrize(("row", "name"), [
    (f"| issue #42 | {'b' * 40} |", "plan-read-another-text"),
    (f"| agreed-scope.md | {blob(ISSUE)} |", "plan-lists-a-scope"),
    (f"| `agreed-scope.md` | {'b' * 40} |", "plan-lists-a-scope"),
])
def test_a_save_the_plan_contradicts_needs_the_maintainers_decision(
    branch: Branch, row: str, name: str,
) -> None:
    """C46. The plan was written from another text, or from a record that's now
    lost, so saving the live issue would agree to what was added since."""
    branch.plan(row)
    direct = _scope.save_scope(branch.root, "42-keep-commits")
    assert (direct.exit_code, direct.refusal) == (1, name)
    assert "the maintainer decides" in flat(" ".join(direct.lines))
    assert branch.saved() == {}

    code, _ = branch.run("save", *DECISION)
    assert code == 0
    assert "| Andre | issue #42 | The new criterion is wanted |" in (
        branch.folder / _scope.CHANGES).read_text()


def test_a_save_the_plan_agrees_with_needs_no_decision(branch: Branch) -> None:
    """C46. Every branch started before this command has a plan like this one."""
    branch.plan(f"| issue #42 | {blob(ISSUE)} |", f"| issue #7 | {'b' * 40} |")
    code, _ = branch.run("save")
    assert code == 0
    assert "| agreed | agent | issue #42 | first recording |" in (
        branch.folder / _scope.CHANGES).read_text()


def _without(option: str) -> list[str]:
    at = DECISION.index(option)
    return DECISION[:at] + DECISION[at + 2:]


def _with(option: str, value: str) -> list[str]:
    return [*_without(option), option, value]


@pytest.mark.parametrize("stage", ["plan", "damaged", "clean"])
@pytest.mark.parametrize(("options", "name"), [
    *[(_without(o), "decision-incomplete") for o in ("--by", "--where", "--reason")],
    *[(_with(o, "  "), "decision-incomplete") for o in ("--by", "--where", "--reason")],
    *[(_with(o, "<why>"), "decision-placeholder") for o in ("--by", "--where", "--reason")],
    (_with("--by", "agent"), "decided-by-agent"),
    (_with("--by", " Agent "), "decided-by-agent"),
])
def test_a_save_with_half_a_decision_writes_nothing(
    branch: Branch, options: list[str], name: str, stage: str,
) -> None:
    """C14, C46. A row that names nobody, or the agent, records a decision the
    maintainer never made."""
    if stage == "plan":
        branch.plan(f"| issue #42 | {'b' * 40} |")
    elif stage == "damaged":
        branch.recorded()
    before = branch.saved()

    given = dict(zip((o.removeprefix("--") for o in options[::2]), options[1::2]))
    direct = _scope.save_scope(branch.root, "42-keep-commits", **given)

    assert (direct.exit_code, direct.refusal) == (1, name)
    assert branch.run("save", *options)[0] == 1
    assert branch.saved() == before


def test_a_save_over_a_damaged_record_replaces_all_three_files(branch: Branch) -> None:
    """C50. The maintainer's way out when the spec store has no copy either."""
    branch.recorded(agreed="old\n")
    assert _scope.save_scope(branch.root, "42-keep-commits").refusal == "record-damaged"

    assert branch.run("save", *DECISION)[0] == 0
    assert (branch.folder / _scope.AGREED).read_text() == ISSUE
    assert (branch.folder / _scope.JUDGED).read_text() == ISSUE
    assert branch.run("check")[0] == 0


@pytest.mark.parametrize("how", ["timeout", "failed", "none"])
def test_a_save_from_an_unread_issue_writes_nothing(
    branch: Branch, monkeypatch: pytest.MonkeyPatch, how: str,
) -> None:
    """C55. An empty scope would make every later check report the whole issue
    as new."""
    branch.unread(how, monkeypatch)
    for options in ([], DECISION):
        code, out = branch.run("save", *options)
        assert code == 2
        assert f"couldn't read issue #42 ({how})" in flat(out)
    assert branch.saved() == {}


# --- recording an outcome ---

LIVE = ISSUE + "- [ ] The bundle is encrypted\n"
TYPO = LIVE.replace("offline", "off-line")
DECIDED = {"by": "Andre", "where": "issue #42"}


@pytest.fixture
def edited(branch: Branch) -> Branch:
    """A branch with a saved scope whose issue then gained a criterion."""
    branch.recorded()
    branch.rows(("2026-12-14", ISSUE, "agreed"))
    branch.issue(LIVE)
    return branch


def record(branch: Branch, outcome: str, text: str = LIVE, **given: str) -> _scope.Result:
    """Record `outcome` the way an agent following the check would."""
    options = {**({} if outcome == "editorial" else DECIDED), "reason": "because", **given}
    options.setdefault("issue_text", blob(text))
    return _scope.record_scope(branch.root, "42-keep-commits", outcome, **options)


def test_a_row_holds_every_field_and_survives_a_pipe_and_a_newline(edited: Branch) -> None:
    """C3. A reason that broke the table would make the whole record unreadable."""
    code, _ = edited.run(
        "record", "declined", "--issue-text", blob(LIVE), "--reason", "a | b\nand \\| c",
        "--by", "Andre", "--where", "PR #9 | thread")
    assert code == 0

    record_ = _scope._record(edited.folder)
    assert record_ is not None
    row = record_.rows[-1]
    assert row.date.count("-") == 2
    assert row[1:] == (blob(LIVE), "declined", "Andre", "PR #9 | thread", "a | b and \\| c")


def test_an_amendment_takes_the_issue_into_the_scope(edited: Branch) -> None:
    """C16. The plan lists the scope by its id, so the id changing is what makes
    the plan read as out of date."""
    code, out = edited.run(
        "record", "amended", "--issue-text", blob(LIVE), "--reason", "wanted", "--by", "Andre",
        "--where", "session")
    assert code == 0
    assert "the agreed scope changed" in flat(out)
    assert blob((edited.folder / _scope.AGREED).read_text()) == blob(LIVE)
    assert edited.check() == (0, "✓ scope: issue #42 matches the agreed scope\n")


def test_a_declined_edit_stays_out_and_is_not_raised_again(edited: Branch) -> None:
    """C22. The issue still holds the text, so the check would otherwise ask
    about it before every step."""
    assert record(edited, "declined").exit_code == 0
    assert (edited.folder / _scope.AGREED).read_text() == ISSUE
    assert edited.run("check")[1].startswith("✓ scope: issue #42 changed, recorded as declined")

    edited.issue(LIVE + "- [ ] Another\n")
    assert edited.run("check")[0] == 1


def test_an_editorial_edit_leaves_the_scopes_id_alone(edited: Branch) -> None:
    """C13. Changing it would make a reviewed test plan stale for a typo."""
    before = (edited.folder / _scope.AGREED).read_bytes()
    code, _ = edited.run(
        "record", "editorial", "--issue-text", blob(LIVE), "--reason", "only wording")
    assert code == 0
    assert (edited.folder / _scope.AGREED).read_bytes() == before
    assert edited.run("check")[0] == 0
    assert "| editorial | agent | session | only wording |" in (
        edited.folder / _scope.CHANGES).read_text()


def test_an_issue_edited_after_the_check_is_not_settled(edited: Branch) -> None:
    """C15. The decision was about the text the agent read, and the new text may
    hold a requirement nobody saw."""
    edited.issue(LIVE + "- [ ] Slipped in\n")
    before = edited.saved()
    for outcome in ("editorial", "amended", "declined"):
        result = record(edited, outcome)
        assert (result.exit_code, result.refusal) == (1, "issue-text-changed")
        assert "wfctl scope check" in " ".join(result.lines)
    assert edited.saved() == before


def test_a_settled_text_stays_settled_until_the_next_amendment(edited: Branch) -> None:
    """C32. Once the scope moves, an earlier judgment was made against a scope
    the branch no longer has."""
    record(edited, "declined")
    edited.issue(TYPO)
    record(edited, "declined", TYPO)
    edited.issue(LIVE)
    assert edited.run("check")[0] == 0

    edited.issue(TYPO)
    record(edited, "amended", TYPO)
    edited.issue(LIVE)
    assert edited.run("check")[0] == 1


def test_a_later_decision_on_the_same_text_replaces_the_earlier_one(edited: Branch) -> None:
    """C33. The maintainer can overrule an edit the agent called editorial, and
    both rows stay so a reviewer sees that it happened."""
    record(edited, "editorial")
    assert record(edited, "declined").exit_code == 0
    record_ = _scope._record(edited.folder)
    assert record_ is not None
    assert [row.outcome for row in record_.rows] == ["agreed", "editorial", "declined"]
    assert "recorded as declined" in edited.run("check")[1]


def test_a_declined_edit_cannot_be_called_editorial(edited: Branch) -> None:
    """C53. The agent would otherwise overrule the maintainer on its own."""
    record(edited, "declined")
    result = record(edited, "editorial")
    assert (result.exit_code, result.refusal) == (1, "already-declined")

    assert record(edited, "amended").exit_code == 0
    assert (edited.folder / _scope.AGREED).read_text() == LIVE


@pytest.mark.parametrize("decided", ["declined", "amended"])
def test_a_later_amendment_does_not_open_a_decided_text_to_the_agent(
    edited: Branch, decided: str,
) -> None:
    """C53. An amendment makes every earlier text count as changed again. If the
    issue then goes back to one the maintainer decided, an editorial row would
    overrule them, and `check-body` would stop asking for their reason."""
    assert record(edited, decided).exit_code == 0
    edited.issue(TYPO)
    assert record(edited, "amended", TYPO).exit_code == 0
    edited.issue(LIVE)
    before = edited.saved()

    result = record(edited, "editorial")

    assert (result.exit_code, result.refusal) == (1, "already-declined")
    assert f"recorded this text as {decided}" in " ".join(result.lines)
    assert edited.saved() == before
    assert record(edited, "declined").exit_code == 0


def test_a_text_the_agent_judged_can_be_judged_again_after_an_amendment(edited: Branch) -> None:
    """C53. Only the maintainer's decisions are protected, so a wording the agent
    called editorial earlier doesn't need them now."""
    assert record(edited, "editorial").exit_code == 0
    edited.issue(TYPO)
    assert record(edited, "amended", TYPO).exit_code == 0
    edited.issue(LIVE)

    assert record(edited, "editorial").exit_code == 0
    assert edited.run("check")[0] == 0


@pytest.mark.parametrize("outcome", ["declined", "editorial"])
def test_a_later_edit_shows_whats_new_and_what_an_amendment_takes_in(
    edited: Branch, outcome: str,
) -> None:
    """C37, C48. The typo is all that's new, and amending for it would also take
    in the criterion that was kept out."""
    record(edited, outcome)
    edited.issue(TYPO)

    lines = edited.check()[1].splitlines()

    assert "  an amendment takes in all of this:" in lines
    at = lines.index("  an amendment takes in all of this:")
    assert lines[1:at] == [
        "    - - [ ] A restore works offline", "    + - [ ] A restore works off-line"]
    assert lines[at + 1:-2] == [
        "    - - [ ] A restore works offline",
        "    + - [ ] A restore works off-line",
        "    + - [ ] The bundle is encrypted",
    ]


def test_the_difference_prints_once_when_the_agreed_text_was_judged_last(edited: Branch) -> None:
    """C48."""
    assert record(edited, "amended").exit_code == 0
    assert (edited.folder / _scope.AGREED).read_text() == LIVE
    edited.issue(TYPO)
    out = edited.run("check")[1]
    assert "takes in" not in out
    assert out.count("off-line") == 1


@pytest.mark.parametrize("state", ["changed", "settled", "mismatched"])
def test_an_amendment_works_with_the_id_the_check_prints(edited: Branch, state: str) -> None:
    """C57."""
    if state == "settled":
        record(edited, "declined")
    elif state == "mismatched":
        (edited.folder / _scope.AGREED).write_text(ISSUE + "by hand\n")
    out = edited.run("check")[1]
    printed = out.split("issue text: ")[1].split()[0]

    code, _ = edited.run("record", "amended", "--issue-text", printed, "--reason", "wanted",
                         "--by", "Andre", "--where", "session")
    assert code == 0
    assert edited.run("check")[0] == 0


# Each refusal contracts/scope-command.md gives for `record`, for the same
# reason as `SAVE_REFUSALS`.
RECORD_REFUSALS = {
    "unknown-outcome", "decision-incomplete", "decision-placeholder", "decided-by-agent",
    "editorial-names-a-decision", "issue-text-changed", "nothing-changed", "nothing-recorded",
    "scope-mismatched", "record-damaged", "already-declined",
}


def test_every_refusal_of_record_has_a_case() -> None:
    """C14."""
    assert set(_scope.RECORD_REFUSALS) == RECORD_REFUSALS


@pytest.mark.parametrize(("outcome", "given", "name"), [
    ("approved", {}, "unknown-outcome"),
    ("agreed", {}, "unknown-outcome"),
    *[(outcome, {"reason": value}, name)
      for outcome in ("editorial", "amended", "declined")
      for value, name in ((" ", "decision-incomplete"), ("<why>", "decision-placeholder"))],
    *[(outcome, {option: value}, name)
      for outcome in ("amended", "declined") for option in ("by", "where")
      for value, name in (("", "decision-incomplete"), ("<name>", "decision-placeholder"))],
    ("amended", {"by": "agent"}, "decided-by-agent"),
    ("declined", {"by": "AGENT"}, "decided-by-agent"),
    ("editorial", {"by": "Andre"}, "editorial-names-a-decision"),
    ("editorial", {"where": "session"}, "editorial-names-a-decision"),
])
def test_an_outcome_that_does_not_say_who_decided_what_is_refused(
    edited: Branch, outcome: str, given: dict, name: str,
) -> None:
    """C14. The PR body repeats these rows to a reviewer who can't see the spec
    folder."""
    before = edited.saved()
    result = record(edited, outcome, **given)
    assert (result.exit_code, result.refusal) == (1, name)
    assert edited.saved() == before


def test_leaving_an_option_out_is_refused_like_an_empty_one(edited: Branch) -> None:
    """C14."""
    before = edited.saved()
    code, out = edited.run("record", "amended", "--issue-text", blob(LIVE), "--reason", "wanted")
    assert code == 1
    assert "--by, --where are missing" in flat(out)
    assert edited.saved() == before


@pytest.mark.parametrize("outcome", ["editorial", "amended", "declined"])
def test_leaving_out_the_issue_text_says_so(edited: Branch, outcome: str) -> None:
    """C14. It used to say the issue changed, which sent the agent to read an
    edit nobody made."""
    before = edited.saved()
    result = record(edited, outcome, issue_text="")
    assert (result.exit_code, result.refusal) == (1, "decision-incomplete")
    assert "--issue-text is missing" in " ".join(result.lines)
    assert edited.saved() == before


@pytest.mark.parametrize("outcome", ["editorial", "amended", "declined"])
def test_an_outcome_with_nothing_to_settle_is_refused(branch: Branch, outcome: str) -> None:
    """C14."""
    result = record(branch, outcome, ISSUE)
    assert (result.exit_code, result.refusal) == (1, "nothing-recorded")
    assert "wfctl scope save" in " ".join(result.lines)
    assert branch.saved() == {}

    branch.recorded()
    branch.rows(("2026-12-14", ISSUE, "agreed"))
    before = branch.saved()
    result = record(branch, outcome, ISSUE)
    assert (result.exit_code, result.refusal) == (1, "nothing-changed")
    assert branch.saved() == before


@pytest.mark.parametrize("outcome", ["editorial", "declined"])
def test_only_an_amendment_clears_a_scope_edited_by_hand(edited: Branch, outcome: str) -> None:
    """C14. Neither of the others rewrites the file, so the mismatch would stay."""
    (edited.folder / _scope.AGREED).write_text(ISSUE + "by hand\n")
    before = edited.saved()
    result = record(edited, outcome)
    assert (result.exit_code, result.refusal) == (1, "scope-mismatched")
    assert edited.saved() == before


@pytest.mark.parametrize("damage", [_scope.AGREED, _scope.CHANGES, "row"])
@pytest.mark.parametrize("outcome", ["editorial", "amended", "declined"])
def test_no_outcome_is_recorded_over_a_damaged_record(
    edited: Branch, outcome: str, damage: str,
) -> None:
    """C14, C36. An amendment would hide that the earlier rows are gone."""
    changes = edited.folder / _scope.CHANGES
    if damage == "row":
        changes.write_text(changes.read_text() + "| broken |\n")
    else:
        (edited.folder / damage).unlink()
    before = edited.saved()
    result = record(edited, outcome)
    assert (result.exit_code, result.refusal) == (1, "record-damaged")
    assert "the maintainer decides" in flat(" ".join(result.lines))
    assert edited.saved() == before


def test_an_outcome_can_be_recorded_without_the_last_judged_text(edited: Branch) -> None:
    """C36."""
    (edited.folder / _scope.JUDGED).unlink()
    assert record(edited, "declined").exit_code == 0
    assert edited.saved().get(_scope.JUDGED) == LIVE.encode()


@pytest.mark.parametrize("cleaned", [ISSUE, LIVE])
def test_deleting_the_judged_text_removes_private_data_and_keeps_the_scope(
    edited: Branch, cleaned: str,
) -> None:
    """The settling page's removal steps, when only `judged-scope.md` holds the
    data. An amendment would either refuse or take in the declined criterion."""
    assert record(edited, "declined").exit_code == 0
    leaked = LIVE + "\ntoken: hunter2\n"
    edited.issue(leaked)
    assert record(edited, "editorial", leaked).exit_code == 0
    edited.issue(cleaned)
    (edited.folder / _scope.JUDGED).unlink()

    assert edited.run("check")[0] == 0
    assert not any(b"hunter2" in text for text in edited.saved().values())
    assert edited.saved()[_scope.AGREED] == ISSUE.encode()


def test_an_amendment_removes_private_data_from_the_agreed_text(branch: Branch) -> None:
    """The last removal step. The agreed text holds the data, so the cleaned
    issue always differs from it and the amendment is never refused."""
    leaked = ISSUE + "\ntoken: hunter2\n"
    branch.issue(leaked)
    assert branch.run("save")[0] == 0
    branch.issue(ISSUE)
    (branch.folder / _scope.JUDGED).unlink()

    assert record(branch, "amended", ISSUE).exit_code == 0
    assert not any(b"hunter2" in text for text in branch.saved().values())
    assert branch.run("check")[0] == 0


@pytest.mark.parametrize("how", ["timeout", "failed", "none"])
@pytest.mark.parametrize("outcome", ["editorial", "amended", "declined"])
def test_an_outcome_for_an_unread_issue_writes_nothing(
    edited: Branch, monkeypatch: pytest.MonkeyPatch, outcome: str, how: str,
) -> None:
    """C55. Exit 2 tells the agent the decision still has to be recorded."""
    edited.unread(how, monkeypatch)
    before = edited.saved()
    result = record(edited, outcome)
    assert (result.exit_code, result.refusal) == (2, None)
    assert f"couldn't read issue #42 ({how})" in " ".join(result.lines)
    assert edited.saved() == before


def test_an_outcome_on_a_branch_with_no_issue_is_not_a_success(
    branch: Branch, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C19."""
    monkeypatch.setenv("WFCTL_BRANCH", "tidy-readme")
    code, out = branch.run("record", "editorial", "--issue-text", blob(ISSUE), "--reason", "typo")
    assert code == 2
    assert "nothing to compare" in out


# --- a command that stops partway ---


def stop_after(writes: int, monkeypatch: pytest.MonkeyPatch) -> None:
    """Let `writes` files through, and then fail as a full disk would."""
    real, done = _scope._write, []

    def write(path: Path, text: str) -> None:
        if len(done) == writes:
            raise OSError("disk full")
        done.append(path)
        real(path, text)

    monkeypatch.setattr(_scope, "_write", write)


@pytest.mark.parametrize("writes", [1, 2])
def test_a_save_that_stops_partway_is_reported(
    branch: Branch, monkeypatch: pytest.MonkeyPatch, writes: int,
) -> None:
    """C50. Read as saved, it would hide that no row was ever written."""
    with monkeypatch.context() as m:
        stop_after(writes, m)
        with pytest.raises(OSError, match="disk full"):
            _scope.save_scope(branch.root, "42-keep-commits")

    code, out = branch.run("check")
    assert code == 2
    assert "scope-changes.md is missing" in flat(out)
    assert branch.run("save")[0] == 1
    assert branch.run("save", *DECISION)[0] == 0
    assert branch.run("check")[0] == 0


@pytest.mark.parametrize(("outcome", "writes"), [
    ("amended", 1), ("amended", 2), ("editorial", 1), ("declined", 1),
])
def test_an_outcome_that_stops_partway_is_reported_and_runs_again(
    edited: Branch, monkeypatch: pytest.MonkeyPatch, outcome: str, writes: int,
) -> None:
    """C50. The row is written last, so a stop never leaves a change that reads
    as settled."""
    with monkeypatch.context() as m:
        stop_after(writes, m)
        with pytest.raises(OSError, match="disk full"):
            record(edited, outcome)

    code, out = edited.run("check")
    if outcome == "amended":
        assert (code, "doesn't match its record" in flat(out)) == (2, True)
    else:
        assert code == 1
        assert "+ - [ ] The bundle is encrypted" in out

    assert record(edited, outcome).exit_code == 0
    assert edited.run("check")[0] == 0


# --- what `wfctl resume` prints ---


def resume(branch: Branch) -> tuple[int, str, list[dict]]:
    result = CliRunner().invoke(cli.app, ["resume"])
    log = branch.root.parent / "state" / branch.root.name / branch.folder.name / "events.jsonl"
    events = [json.loads(line) for line in log.read_text().splitlines()]
    return result.exit_code, result.output, [e for e in events if e["event"] == "resume"]


def test_resume_stops_an_agent_at_a_change_nobody_settled(
    edited: Branch, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C40, C21. `resume` runs before every pipeline step, which is how #1039's
    criterion would have been seen before the reviewer started. It still exits 0
    and logs the same event, since callers read both."""
    CliRunner().invoke(cli.app, ["start"])
    edited.issue(ISSUE)
    quiet_code, quiet, _ = resume(edited)
    assert "scope" not in quiet

    edited.issue(LIVE + "[red]x[/red] [/red] \x1b[2J\n")
    code, out, events = resume(edited)
    assert code == quiet_code == 0
    assert "✗ scope: issue #42 changed since 2026-12-14" in out
    assert "+ [red]x[/red] [/red] \\x1b[2J" in out
    assert "settle this before /" in out
    assert "\x1b" not in out

    edited.unread("failed", monkeypatch)
    code, out, events = resume(edited)
    assert code == 0
    assert "couldn't read issue #42 (failed)" in flat(out)
    assert "settle this" not in out
    first, *rest = [{k: v for k, v in e.items() if k != "ts"} for e in events]
    assert len(rest) == 2
    assert all(set(e) == set(first) for e in rest)


@pytest.mark.parametrize("missing", [_scope.AGREED, _scope.CHANGES])
def test_resume_names_a_lost_file(edited: Branch, missing: str) -> None:
    """C36."""
    CliRunner().invoke(cli.app, ["start"])
    (edited.folder / missing).unlink()
    code, out, _ = resume(edited)
    assert code == 0
    assert f"{missing} is missing" in flat(out)


def test_resume_reads_no_issue_when_nothing_is_saved(branch: Branch) -> None:
    """C40. A branch from before this command would wait on the tracker at
    every step for an answer that says nothing."""
    CliRunner().invoke(cli.app, ["start"])
    branch.asked.unlink(missing_ok=True)
    _, out, _ = resume(branch)
    assert "scope" not in out
    assert not branch.asked.exists()


# --- what the PR body has to carry ---


def body_findings(branch: Branch, body: str) -> list[str]:
    path = branch.root.parent / "body.md"
    path.write_text(body)
    out = CliRunner().invoke(cli.app, ["check-body", str(path)]).output
    return [line for line in out.splitlines() if "scope" in line]


def test_the_body_gives_the_reason_for_each_scope_decision(edited: Branch) -> None:
    """C34. The spec folder isn't in the PR, so a decision the body leaves out
    is one the reviewer never hears about."""
    record(edited, "editorial", reason="first called wording")
    record(edited, "declined", reason="encryption belongs in its own issue")
    edited.issue(TYPO)
    record(edited, "editorial", TYPO, reason="only a hyphen")
    edited.issue(TYPO + "- [ ] Third\n")
    record(edited, "amended", TYPO + "- [ ] Third\n", reason="the third one is wanted")

    found = "\n".join(body_findings(edited, "Nothing about it.\n"))
    assert "encryption belongs in its own issue" in found
    assert "only a hyphen" in found
    assert "the third one is wanted" in found
    assert "first called wording" not in found, "a newer row replaced it"

    assert body_findings(edited, (
        "because\n\nencryption belongs\n  in its own issue, only a\nhyphen, "
        "the third one is\nwanted\n")) == []


def test_the_body_gives_an_amendment_that_a_later_decision_replaced(edited: Branch) -> None:
    """The amendment changed what the branch delivered until the next one, so the
    reviewer hears about it even when its text is declined later."""
    third = LIVE + "- [ ] Third\n"
    record(edited, "amended", reason="encryption is wanted")
    edited.issue(third)
    record(edited, "amended", third, reason="so is the third one")
    edited.issue(LIVE)
    record(edited, "declined", reason="the third one stays")

    found = "\n".join(body_findings(edited, "Nothing about it.\n"))
    for reason in ("encryption is wanted", "so is the third one", "the third one stays"):
        assert reason in found


def test_a_first_save_is_in_the_body_only_when_the_maintainer_decided_it(branch: Branch) -> None:
    """C34. An ordinary first save has nothing to disagree with."""
    branch.run("save")
    assert body_findings(branch, "Nothing.\n") == []

    for name in FILES:
        (branch.folder / name).unlink()
    branch.plan(f"| issue #42 | {'b' * 40} |")
    branch.run("save", *DECISION)
    found = body_findings(branch, "Nothing.\n")
    assert len(found) == 1
    assert "The new criterion is wanted" in found[0]


def test_the_body_check_never_asks_the_tracker(edited: Branch) -> None:
    """C34. It runs on a PR body in CI, where no tracker may be reachable."""
    record(edited, "declined")
    edited.asked.unlink()
    assert body_findings(edited, "Nothing.\n") != []
    assert not edited.asked.exists()


@pytest.mark.parametrize("text", ["", "Notes\n", _scope._HEADER], ids=["empty", "prose", "no-rows"])
def test_a_record_with_no_first_row_is_unknown(branch: Branch, text: str) -> None:
    """C36. Read as a record with nothing settled, it would hide that the rows
    are gone, and the body check would find no reason to ask for."""
    branch.recorded()
    (branch.folder / _scope.CHANGES).write_text(text)
    code, out = branch.run("check")
    assert code == 2
    assert "scope-changes.md can't be read, so a change is unknown" in flat(out)
    assert body_findings(branch, "Nothing.\n") == []


def test_a_judged_text_that_cannot_be_read_only_shortens_the_difference(edited: Branch) -> None:
    """C36. The agreed text is still there to compare with, so the change has to
    be reported."""
    (edited.folder / _scope.JUDGED).write_bytes(b"\xff\xfe")
    code, out = edited.run("check")
    assert code == 1
    assert "+ - [ ] The bundle is encrypted" in out


def test_an_inputs_row_after_a_blank_line_still_counts(branch: Branch) -> None:
    """A plan read another issue text, so saving this one needs the maintainer.
    A reader that stops at the blank line would save it as the agent."""
    branch.plan("| design.md | 1111111 |", "", f"| issue #42 | {blob('older text')} |")

    code, out = branch.run("save")

    assert code == 1
    assert "changed since the test plan was written" in flat(out)
