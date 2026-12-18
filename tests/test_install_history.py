"""Each skill install leaves an event, and `wfctl measure` lists them (#1125).

Kept apart from the finding tests, so each issue's tests pass with the other's
code removed.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.conftest import repo_of
from tests.fixtures.measure import builders as b
from wfctl import cli, install
from wfctl.cli import app
from wfctl.evidence._measure import _records as rec, _sources, _summary
from tests.conftest import folders_of

runner = CliRunner()


def events(state: Path) -> list[dict]:
    path = state / "events.jsonl"
    if not path.exists():
        return []
    return [e for e in map(json.loads, path.read_text().splitlines()) if e["event"] == "install"]


def source(root: Path, text: str) -> Path:
    skill = root / "agents" / "skills" / "test-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(text)
    commands = root / "agents" / "commands"
    commands.mkdir(parents=True)
    (commands / "test-cmd.md").write_text(text)
    return root


def installed(*args: str) -> str:
    result = runner.invoke(app, ["install-skills", "--yes", *args])
    assert result.exit_code == 0, result.output
    return result.output


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def test_two_installs_leave_two_events_with_both_bundles(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path,
) -> None:
    """C11. The manifest keeps only the latest, so a reinstall made to measure
    the branch lost the bundle the delivery ran on."""
    one = source(tmp_path_factory.mktemp("one"), "# one\n")
    two = source(tmp_path_factory.mktemp("two"), "# two\n")

    installed("--from", str(one))
    installed("--from", str(two))

    found = events(agent_dir)
    assert [(e["layer"], e["content_hash"]) for e in found] == [
        ("base", install.content_hash(one)), ("base", install.content_hash(two))]
    assert all(e["ts"] and e["wfctl_version"] for e in found)


def test_an_install_that_fails_before_the_manifest_leaves_no_event(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C12."""
    def fail(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(cli, "_save_manifest", fail)

    result = runner.invoke(app, ["install-skills", "--yes"])

    assert result.exit_code != 0 and events(agent_dir) == []


def test_an_event_names_the_kind_of_source_and_no_path(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path,
) -> None:
    """C14, C52. A path names the user's home folder, and the state dir can be
    pushed. A folder outside git has no commit."""
    where = source(tmp_path_factory.mktemp("named"), "# x\n")

    installed("--from", str(where))

    [event] = events(agent_dir)
    assert event["source_kind"] == "directory" and "source_commit" not in event
    assert str(where) not in json.dumps(event) and where.name not in json.dumps(event)


def test_a_checkout_source_names_its_commit(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path,
) -> None:
    """C52."""
    where = source(tmp_path_factory.mktemp("checkout"), "# x\n")
    git(where, "init", "-q")
    for key, val in (("user.email", "t@t"), ("user.name", "t")):
        git(where, "config", key, val)
    git(where, "add", "-A")
    git(where, "commit", "-qm", "x")

    installed("--from", str(where))

    assert events(agent_dir)[0]["source_commit"] == git(where, "rev-parse", "HEAD")


def test_a_vcs_origin_names_its_commit(agent_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C52."""
    from wfctl.install import _provenance

    monkeypatch.setattr(install, "read", lambda: _provenance.Origin(
        _provenance.Kind.VCS, "https://example/x", "c" * 40))

    installed()

    assert (events(agent_dir)[0]["source_kind"], events(agent_dir)[0]["source_commit"]) == (
        "vcs", "c" * 40)


def test_each_layer_gets_an_event_with_the_one_bundle_hash(agent_dir: Path) -> None:
    """C47."""
    installed("--agent", "claude")

    found = events(agent_dir)
    assert sorted(e["layer"] for e in found) == ["base", "claude"]
    assert len({e["content_hash"] for e in found}) == 1


def test_an_install_in_a_shared_folder_is_counted_on_the_branch_it_ran_on(agent_dir: Path) -> None:
    """Every branch once logged its installs to one shared folder, so in that
    old log an event that names no branch is nobody's (#1196)."""
    installed("--agent", "claude")

    found = events(agent_dir)
    assert [e.get("branch") for e in found] == ["342-state-workflow"] * 2
    assert _sources.branch_events([], found, "342-state-workflow") == found


def test_a_detached_head_writes_no_event_and_says_so(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C15. An install with no branch isn't on any branch's timeline."""
    monkeypatch.delenv("WFCTL_BRANCH")
    git(repo_of(agent_dir), "checkout", "-q", "--detach")
    monkeypatch.setenv("NO_COLOR", "1")

    output = installed()

    assert events(agent_dir) == [] and "names no branch" in " ".join(output.split())


def test_an_event_that_cant_be_written_warns_and_keeps_the_install(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C30. The files are already in place."""
    def fail(*_: object, **__: object) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(cli, "append_event", fail)
    monkeypatch.setenv("NO_COLOR", "1")

    output = installed()

    assert (repo_of(agent_dir) / ".wf-skills-manifest.json").exists()
    assert "install event" in " ".join(output.split())


# --- what measure reads ----------------------------------------------------------


def at(time: str) -> str:
    return f"2026-12-14T{time}Z"


def enrolled(start: str | None = None, end: str | None = None) -> dict:
    return {"kind": "enrollment", "id": "label/1", "ts": None, "source": "label",
            "start": start, "end": end}


def event(time: str, version: str = "0.32.0", bundle: str = "h1") -> dict:
    [record] = _sources.event_records([{
        "ts": at(time), "event": "install", "layer": "base", "wfctl_version": version,
        "content_hash": bundle, "source_kind": "vcs"}])
    return record


def transcript(time: str, version: str = "0.32.0") -> dict:
    return {"kind": "install", "id": f"s/{time}/{version}", "ts": at(time), "source": "agent",
            "session": "s", "version": version, "origin": "release"}


def summarized(*records: dict) -> dict:
    return _summary.summarize(rec.merge(rec.Records(), list(records)))


def listed(summary: dict) -> list[tuple]:
    return [(i["ts"], i["hash"], i["source"]) for i in summary["identity"]["installs"]]


def test_a_transcript_only_install_has_an_unknown_hash(tmp_path: Path) -> None:
    """C13. An install made before this change is only in the transcript."""
    found = summarized(enrolled(), transcript("09:00:00"), event("15:00:00"))

    assert listed(found) == [(at("09:00:00"), "unknown", "transcript"), (at("15:00:00"), "h1", "event")]
    assert found["identity"]["installs"][1]["version"] == "0.32.0"


@pytest.mark.parametrize("time, version, count", [
    ("15:02:01", "0.32.0", 2), ("15:01:00", "0.31.0", 2), ("14:59:30", "0.32.0", 1),
    ("15:01:30", "0.32.0", 1),
], ids=["121-seconds", "another-version", "before-the-event", "90-seconds"])
def test_an_event_and_its_transcript_line_are_one_install(
    time: str, version: str, count: int,
) -> None:
    """C35, C54."""
    found = summarized(enrolled(), event("15:00:00"), transcript(time, version))

    assert len(found["identity"]["installs"]) == count
    assert "h1" in [i["hash"] for i in found["identity"]["installs"]]


def test_an_install_before_the_interval_is_not_listed() -> None:
    """C53."""
    found = summarized(enrolled(at("10:00:00")), event("09:59:59", bundle="old"), event("10:00:00"))

    assert listed(found) == [(at("10:00:00"), "h1", "event")]


@pytest.mark.parametrize("method, bundle", [({"wfctl": "1.0"}, "early"), ({"bundle": "own"}, "own")],
                         ids=["from-the-install", "the-runs-own"])
def test_a_run_takes_its_bundle_from_the_latest_install_before_it(
    method: dict, bundle: str, tmp_path: Path,
) -> None:
    """C22, C48. A reinstall partway through a branch changes the bundle."""
    b.write_run(tmp_path, "code", 1, head="f00", reviewers=[], started_at=at("12:00:00"), method=method)
    records = [enrolled(), *_sources.run_records(folders_of(tmp_path)),
               event("11:00:00", bundle="early"), event("13:00:00", bundle="late")]

    [run] = summarized(*records)["reviews"]

    assert run["method"]["bundle"] == bundle


@pytest.mark.parametrize("editable", [True, False], ids=["editable", "copied"])
def test_only_an_editable_directory_install_names_its_checkouts_commit(
    editable: bool, tmp_path_factory: pytest.TempPathFactory, agent_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A copied install's checkout moves on, so its HEAD isn't what was built.
    The space checks that the `file:` URL is decoded."""
    from wfctl.install import _provenance

    where = source(tmp_path_factory.mktemp("with space"), "# x\n")
    git(where, "init", "-q")
    git(where, "add", "-A")
    git(where, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "one")
    origin = _provenance.Origin(_provenance.Kind.DIRECTORY, where.as_uri(), editable=editable)
    monkeypatch.setattr(install, "read", lambda: origin)

    installed()

    expected = git(where, "rev-parse", "HEAD") if editable else None
    assert events(agent_dir)[0].get("source_commit") == expected
