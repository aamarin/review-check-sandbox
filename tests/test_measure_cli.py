"""`wfctl measure` run by hand, over a fixture repository and fixture logs."""
from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, tzinfo
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.conftest import git_repo
from tests.fixtures.measure import builders as b
from wfctl.cli import app

runner = CliRunner()
FILES = ("measurement.json", "measurement-records.jsonl", "measurement.md")
T = "2026-12-10T01:{:02d}:00Z"


class Measured:
    def __init__(self, repo: Path, specs: Path, logs: Path, state: Path) -> None:
        self.repo, self.specs, self.logs, self.state = repo, specs, logs, state

    @property
    def folder(self) -> Path:
        return self.specs / b.BRANCH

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
    specs, state = tmp_path / "specs", tmp_path / "state"
    (specs / b.BRANCH).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(specs))
    monkeypatch.setenv("WFCTL_STATE_DIR", str(state))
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
