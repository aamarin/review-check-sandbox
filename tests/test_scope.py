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
    assert branch.run("check") == (0, "✓ scope: issue #42 matches the agreed scope\n")

    branch.issue(edited)
    code, out = branch.run("check")
    assert (code, out.splitlines()[0]) == (1, "✗ scope: issue #42 changed since 2026-12-14")

    branch.rows(("2026-12-14", ISSUE, "agreed"), ("2026-12-15", edited, "editorial"))
    code, out = branch.run("check")
    assert code == 0
    assert out.splitlines()[0] == "✓ scope: issue #42 changed, recorded as editorial on 2026-12-15"

    branch.issue(ISSUE)
    assert branch.run("check")[1].startswith("✓ scope: issue #42 matches")


def test_nothing_saved_says_how_to_save_and_is_not_a_success(branch: Branch) -> None:
    """C5."""
    code, out = branch.run("check")
    assert code == 2
    assert out.splitlines() == [
        "⚠ scope: no agreed scope is recorded for this branch", "  run: wfctl scope save",
    ]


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

    assert branch.run("check") == (0, "✓ scope: issue #42 matches the agreed scope\n")
    assert branch.asked.read_text().split() == ["42"]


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

    _, out = branch.run("check")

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
}


def test_every_refusal_of_save_has_a_case() -> None:
    """C14."""
    assert set(_scope.SAVE_REFUSALS) == SAVE_REFUSALS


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
