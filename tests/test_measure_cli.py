"""`wfctl measure` run by hand, over a fixture repository and fixture logs."""
from __future__ import annotations

import json
import subprocess
import types
from datetime import datetime, timedelta, tzinfo
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.conftest import git_repo, use_state_folder
from tests.fixtures.measure import builders as b
from wfctl.cli import app
from wfctl.evidence._measure import _sources

runner = CliRunner()
FILES = ("measurement.json", "measurement-records.jsonl", "measurement.md")
T = "2026-12-10T01:{:02d}:00Z"


class Measured:
    def __init__(self, repo: Path, specs: Path, logs: Path, state: Path) -> None:
        self.repo, self.specs, self.logs, self.state = repo, specs, logs, state

    @property
    def folder(self) -> Path:
        return self.specs / b.BRANCH

    @property
    def shared(self) -> Path:
        """The folder `WFCTL_STATE_DIR` names, where an older wfctl put every
        branch's log."""
        return self.state.parents[1]

    def session(self, *entries: dict, name: str = "s1") -> None:
        b.write_session(self.logs, name, list(entries))

    def run(self, *args: str, code: int = 0) -> str:
        result = runner.invoke(app, ["measure", *args])
        assert result.exit_code == code, result.output
        return result.output

    def summary(self, folder: Path | None = None) -> dict:
        return json.loads(((folder or self.folder) / "measurement.json").read_text())


@pytest.fixture
def measured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Measured:
    repo = git_repo(tmp_path / "other-project")
    subprocess.run(["git", "-C", str(repo), "checkout", "-b", b.BRANCH], check=True, capture_output=True)
    specs = tmp_path / "specs"
    (specs / b.BRANCH).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(specs))
    state = use_state_folder(monkeypatch, tmp_path / "state", repo, b.BRANCH)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.chdir(repo)
    logs = b.log_folder(tmp_path / "home" / ".claude" / "projects", repo.resolve())
    logs.mkdir(parents=True)
    found = Measured(repo, specs, logs, state)
    found.session(b.prompt(T.format(0)), b.call(T.format(1), "m1", tokens=(1, 2, 3, 40)))
    b.write_events(state, [{"ts": T.format(0), "event": "start", "step": "implement"}])
    return found


def test_measure_defaults_to_the_current_branch_and_prints_compact_lines(measured: Measured) -> None:
    """C1."""
    out = measured.run()

    assert f"measured {b.BRANCH} (1 interval, open)" in out
    assert "tokens out 40" in out
    assert "agent time 1m 00s · effort 1m 00s · waiting" in out
    assert "measurement.md" in out


def test_json_prints_the_summary(measured: Measured) -> None:
    """C1."""
    printed = json.loads(measured.run(b.BRANCH, "--json"))

    assert printed == measured.summary()
    assert printed["values"]["tokens.output"]["value"] == 40


def test_the_report_answers_why_what_and_cost_in_that_order(measured: Measured) -> None:
    """C2."""
    measured.run()

    assert all((measured.folder / name).is_file() for name in FILES)
    report = (measured.folder / "measurement.md").read_text()
    order = [report.index(heading) for heading in (
        "## Why each verification ran", "## What it accomplished", "## What it cost")]
    assert order == sorted(order)


def test_an_unlabelled_branch_measured_by_hand_gets_a_recovery_interval(measured: Measured) -> None:
    """C19, and C26: the repository is not wfctl."""
    measured.run()

    intervals = measured.summary()["intervals"]
    assert [(i["source"], i["start"], i["end"]) for i in intervals] == [("recovery", None, None)]


def test_a_second_run_by_hand_counts_the_calls_made_since(
        measured: Measured, monkeypatch: pytest.MonkeyPatch) -> None:
    """C48. The second run is an hour later, since two runs in the same second
    can't tell one open interval from an interval opened by each run."""
    measured.run()
    measured.session(b.call(T.format(5), "m9", tokens=(0, 0, 0, 2)), name="s2")

    class Later(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return datetime.now(tz) + timedelta(hours=1)

    monkeypatch.setattr("wfctl.evidence._measure._collect.datetime", Later)
    measured.run()

    assert measured.summary()["values"]["tokens.output"]["value"] == 42
    assert len(measured.summary()["intervals"]) == 1


def test_no_file_holds_a_message_a_command_or_a_path(measured: Measured) -> None:
    """C23. The files are published with the specs."""
    measured.session(
        b.prompt(T.format(2), text="the client is Zebra Holdings"),
        b.call(T.format(3), "m2", commands=("curl -H 'token: s3cret' ~/secrets '/Users/x/key'",),
               writes="/Users/x/private/report.md"),
        name="s3")
    b.write_events(measured.state, [
        {"ts": T.format(2), "event": "sign-off", "reason": "ask Zebra Holdings"},
        {"ts": T.format(3), "event": "verify", "exit": 1, "failed": ["pytest /Users/x/t.py"]}])

    measured.run()

    published = "".join((measured.folder / name).read_text() for name in FILES)
    for leak in ("Zebra", "s3cret", "secrets", "/Users", "private", str(measured.repo)):
        assert leak not in published, leak


def test_a_branch_an_epics_folder_claims_writes_to_its_own_subfolder(measured: Measured) -> None:
    """C37. Two sub-issues of one epic must not overwrite each other."""
    (measured.folder).rmdir()
    epic = measured.specs / "1-epic"
    epic.mkdir()
    (epic / "delivery.md").write_text(
        "## Issue Grouping Map\n\n| Issue | Tasks |\n| --- | --- |\n| #7 | T001 |\n")
    subprocess.run(["git", "-C", str(measured.repo), "remote", "add", "origin", "x"], check=True)

    measured.run()

    assert (epic / "measurements" / b.BRANCH / "measurement.json").is_file()
    assert not (epic / "measurement.json").exists()


def test_a_newer_records_file_is_refused_and_left_alone(measured: Measured) -> None:
    path = measured.folder / "measurement-records.jsonl"
    path.write_text('{"format": "measure-records 9"}\n')

    out = measured.run(code=1)

    assert "measure-records 9" in out
    assert path.read_text() == '{"format": "measure-records 9"}\n'


# --- recovering a range nobody enrolled ------------------------------------------


def _intervals(measured: Measured) -> list[tuple]:
    return [(i["source"], i["start"], i["end"]) for i in measured.summary()["intervals"]]


def test_recover_measures_only_the_range_and_marks_it_recovered(measured: Measured) -> None:
    """C1's `--recover` part, and C25: a reader tells a recovered range from a
    labelled one by its source."""
    measured.session(b.call(T.format(7), "m2", tokens=(0, 0, 0, 5)), name="s2")

    out = measured.run("--recover", T.format(5), T.format(10))

    assert f"measured {b.BRANCH} (1 interval)" in out
    assert _intervals(measured) == [("recovery", T.format(5), T.format(10))]
    assert measured.summary()["values"]["tokens.output"]["value"] == 5


def test_a_plain_run_after_recover_counts_the_whole_branch_once(measured: Measured) -> None:
    """C51, PR-058. The call before the recovered range counts too, and the
    call inside it counts once."""
    measured.session(b.call(T.format(7), "m2", tokens=(0, 0, 0, 5)), name="s2")
    measured.run("--recover", T.format(5), T.format(10))
    measured.session(b.call(T.format(20), "m3", tokens=(0, 0, 0, 100)), name="s3")

    measured.run()

    assert sorted(_intervals(measured), key=str) == sorted(
        [("recovery", T.format(5), T.format(10)), ("recovery", None, None)], key=str)
    assert measured.summary()["values"]["tokens.output"]["value"] == 145


@pytest.mark.parametrize("start, end, said", [
    ("yesterday", T.format(10), "yesterday"),
    (T.format(10), T.format(5), "before"),
    ("2026-12-10T01:00:00", T.format(10), "time zone"),
], ids=["not-a-time", "end-before-start", "no-time-zone"])
def test_a_bad_range_is_refused_and_writes_nothing(start: str, end: str, said: str,
                                                   measured: Measured) -> None:
    out = measured.run("--recover", start, end, code=1)

    assert said in out
    assert not (measured.folder / "measurement.json").exists()


# --- one state folder for several branches ------------------------------------


def _event(minute: int, name: str, branch: object, **fields: object) -> dict:
    return {"ts": T.format(minute), "event": name, "branch": branch, **fields}


def test_a_shared_state_folder_counts_only_the_measured_branchs_installs_and_verifies(
        measured: Measured) -> None:
    """Every branch once appended to the log at the top of `WFCTL_STATE_DIR`, so
    a measurement named another branch's skill bundle and counted its verify
    runs (#1196). wfctl still reads that old log for the events that name the
    branch."""
    b.write_events(measured.shared, [
        _event(2, "install", b.BRANCH, layer="base", wfctl_version="1.0", content_hash="own"),
        _event(3, "install", "8-other", layer="base", wfctl_version="1.0", content_hash="other"),
        _event(4, "verify", b.BRANCH, kind="full", exit=0, sha="a" * 40),
        _event(5, "verify", "8-other", kind="full", exit=1, sha="b" * 40)])

    measured.run()

    summary = measured.summary()
    assert [i["hash"] for i in summary["identity"]["installs"]] == ["own"]
    published = (measured.folder / "measurement-records.jsonl").read_text()
    assert "a" * 40 in published
    assert "b" * 40 not in published


def test_a_shared_state_folder_keeps_every_kind_of_event_the_summary_reads(
        measured: Measured, monkeypatch: pytest.MonkeyPatch) -> None:
    """Leaving out other branches' events must not cost the branch its own
    step, stop, and sign-off events, nor its PR, which the tracker names and
    no log does."""
    own = ("start", "resume", "end", "sign-off", "review-start", "review-sign-off",
           "review-first-sign-off", "review-agent-sign-off", "session-restart-send")
    (measured.state / "events.jsonl").unlink()
    b.write_events(measured.shared, [_event(i + 2, name, b.BRANCH) for i, name in enumerate(own)])
    monkeypatch.setattr(_sources, "read_text", lambda *args: ("#41 title", 0))

    measured.run()

    rows = [json.loads(line) for line in
            (measured.folder / "measurement-records.jsonl").read_text().splitlines()[1:]]
    assert sorted(r["event"] for r in rows if r["kind"] == "event") == sorted((*own, "pr-open"))


@pytest.mark.parametrize("unnamed", [{}, {"branch": None}, {"branch": 7}], ids=["absent", "null", "number"])
def test_a_shared_folder_leaves_out_an_event_that_names_no_branch(unnamed: dict) -> None:
    """Nothing shows which branch wrote it, and counting it on every branch
    would give each one the others' events from before the field existed."""
    own = _event(1, "install", b.BRANCH)
    event = {"ts": T.format(2), "event": "install", **unnamed}

    assert _sources.branch_events([], [own, event], b.BRANCH) == [own]


def test_a_per_branch_folder_counts_every_event() -> None:
    """The folder says whose events they are. A branch renamed partway through
    has its earlier name on the events it wrote before the rename."""
    events = [{"ts": T.format(1), "event": "install"}, _event(2, "verify", "7-earlier-name")]

    assert _sources.branch_events(events, [], b.BRANCH) == events


def test_naming_the_branch_on_an_event_keeps_its_record_id() -> None:
    """The records file keeps every event it has read, so a new id would count
    a stored event and its next reading as two."""
    event = {"ts": T.format(1), "event": "verify", "kind": "full", "exit": 0}

    assert _sources.event_records([{**event, "branch": b.BRANCH}]) == _sources.event_records([event])


UNCERTAIN = "Uncertain: it holds events or review runs that may belong to another branch."


def _run_record(folder: Path, head: str, minute: int) -> None:
    run = folder / "reviews" / "code" / "runs" / "001"
    run.mkdir(parents=True)
    (run / "run.json").write_text(json.dumps({
        "run": 1, "group": "code", "head": head, "base": "b" * 40, "commits": [head],
        "started_at": T.format(minute), "completed_at": T.format(minute + 1),
        "reason": "first", "reviewers": []}))


@pytest.mark.parametrize("named", [{"branch": None}, {"branch": "8-other"}], ids=["no branch", "another branch"])
def test_a_measurement_holding_an_old_event_of_no_known_branch_is_uncertain(
        measured: Measured, named: dict) -> None:
    """C20 of #1212. An older wfctl measured the log every branch shared. The
    records file keeps every event it read, so the figures still count them."""
    b.write_events(measured.state, [{"ts": T.format(3), "event": "verify", "exit": 0, **named}])
    assert UNCERTAIN not in measured.run()
    (measured.state / "events.jsonl").rename(measured.shared / "events.jsonl")

    out = measured.run()

    assert UNCERTAIN in out.splitlines()
    assert measured.summary().get("uncertain") is True


def test_a_measurement_holding_an_old_review_run_is_uncertain(measured: Measured) -> None:
    """C21 of #1212. A run record names no branch, so only its folder shows
    which branch it belongs to."""
    _run_record(measured.state, "a" * 40, 2)
    assert UNCERTAIN not in measured.run()
    (measured.state / "reviews").rename(measured.shared / "reviews")

    assert UNCERTAIN in measured.run().splitlines()
    assert measured.summary().get("uncertain") is True


def test_the_saved_report_says_when_a_measurement_is_uncertain(measured: Measured) -> None:
    """`wfctl store specs` pushes `measurement.md`, and its reader never sees what
    the command printed, so the figures looked certain there."""
    _run_record(measured.state, "a" * 40, 2)
    measured.run()
    assert UNCERTAIN not in (measured.folder / "measurement.md").read_text()
    (measured.state / "reviews").rename(measured.shared / "reviews")

    measured.run()

    assert UNCERTAIN in (measured.folder / "measurement.md").read_text().splitlines()


@pytest.mark.parametrize("head, minute", [("a" * 40, 5), ("c" * 40, 2)], ids=["start", "head"])
def test_the_branchs_own_run_is_certain_beside_an_old_one_of_the_same_number(
        measured: Measured, head: str, minute: int) -> None:
    """C21 of #1212. Every branch has a `code/1`, so matching on the number alone
    would mark every measurement made after the upgrade."""
    _run_record(measured.shared, "a" * 40, 2)
    _run_record(measured.state, head, minute)

    assert UNCERTAIN not in measured.run()
    assert measured.summary().get("uncertain") is False


def test_an_old_event_the_measurement_never_held_leaves_it_certain(measured: Measured) -> None:
    """C20 of #1212. wfctl never removes the old files, so marking a measurement
    because they exist would mark every one."""
    b.write_events(measured.shared, [_event(3, "verify", None, exit=0)])

    assert UNCERTAIN not in measured.run()
    assert measured.summary().get("uncertain") is False


def test_an_old_event_counts_only_for_the_branch_it_names(
        shared_worktrees: types.SimpleNamespace) -> None:
    """C24 of #1212. If wfctl ignored the old log, every branch open during the
    upgrade would lose its history."""
    shared = shared_worktrees
    shared.folder.mkdir()
    b.write_events(shared.folder, [
        _event(2, "verify", "11-aaa", kind="full", exit=0, sha="a" * 40)])
    held = {}
    for branch in ("11-aaa", "22-bbb"):
        result = shared.run(branch, "measure")
        assert result.exit_code == 0, result.output
        records = next((shared.paths[branch] / "specs").rglob("measurement-records.jsonl"))
        held[branch] = "a" * 40 in records.read_text()

    assert held == {"11-aaa": True, "22-bbb": False}
