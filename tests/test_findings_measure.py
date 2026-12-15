"""What `wfctl measure` reports about finding records (#1159)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from tests.fixtures.measure import builders as b
from tests.test_findings import (
    HIGH, SECURITY, entry, opted_entry, record, repo, run_of, sha_of, state,
    trunk_setting, withheld_off,
)
from wfctl.evidence._measure import _records as rec, _sources, _summary
from tests.conftest import folders_of

__all__ = ["repo", "state"]

T = "2026-12-10T01:{:02d}:00Z"
SHA = "a" * 40


def ts(minute: int) -> str:
    return T.format(minute)


def a_run(state: Path, group: str, number: int, entries: list[dict] | None, *,
          minute: int | None = None, commits: list[str] = [], slots: tuple[str, ...] = ("c1", "c2"),
          **fields: object) -> Path:
    """A completed run, with `findings.json` holding `entries` unless None."""
    minute = number * 10 if minute is None else minute
    fields.setdefault("completed_at", ts(minute + 5))
    reports = {s: f"report {group} {number} {s}\n" for s in slots}
    folder = b.write_run(
        state, group, number, reports=reports, head="f00", base="b00", commits=commits,
        reviewers=[{"id": s, "model": "claude", "state": "expected"} for s in slots],
        started_at=ts(minute), **{k: v for k, v in fields.items() if v is not None})
    if entries is not None:
        write_table(folder, group, number, entries, recorded=ts(minute + 6))
    return folder


def write_table(folder: Path, group: str, number: int, entries: list[dict], *,
                recorded: str | None, **override: object) -> None:
    table: dict = {
        "format": "findings 1", "group": group, "run": number, "recorded_at": recorded,
        "reports": {p.stem: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.glob("*.md")},
        "entries": entries, **override,
    }
    (folder / "findings.json").write_text(json.dumps({k: v for k, v in table.items() if v is not None}))


def found(group: str, number: int, slot: str = "c1", n: int = 1, disposition: str = "applied",
          kind: str = "test", **extra: object) -> dict:
    return {"id": f"{group}/{number:03d}/{slot}/{n}", "slot": slot, "n": n, "severity": "warning",
            "disposition": disposition, "evidence": {"kind": kind}, **extra}


def enrolled() -> dict:
    return {"kind": "enrollment", "id": "recovery/None", "ts": None, "source": "recovery",
            "start": None, "end": None}


def records(state: Path, *extra: dict, stored: rec.Records | None = None) -> rec.Records:
    return rec.merge(stored or rec.Records(), [
        enrolled(), *_sources.run_records(folders_of(state)), *_sources.finding_records(folders_of(state)), *extra])


def measured(state: Path, *extra: dict) -> dict:
    return _summary.summarize(records(state, *extra))


def runs(summary: dict) -> dict[str, dict]:
    return {r["name"]: r["dispositions"] for r in summary["reviews"]}


def test_a_repeat_counts_one_defect_raised_twice(tmp_path: Path) -> None:
    """C3. #1159's second criterion."""
    a_run(tmp_path, "code", 1, [found("code", 1)])
    a_run(tmp_path, "code", 2, [found("code", 2, same_as="code/001/c1/1")])

    summary = measured(tmp_path)

    group = summary["findings"]["groups"]["code"]
    assert (group["raised"], group["distinct"], group["repeated"], group["duplicates"]) == (2, 1, 1, 0)
    assert runs(summary)["code 2"]["distinct"] == 0 and runs(summary)["code 2"]["repeated"] == 1


def test_a_duplicate_in_one_run_counts_as_a_duplicate(tmp_path: Path) -> None:
    """C44. #1038 counts duplicates and repeats separately."""
    a_run(tmp_path, "code", 1, [found("code", 1), found("code", 1, "c2", same_as="code/001/c1/1")])

    run = runs(measured(tmp_path))["code 1"]

    assert (run["raised"], run["distinct"], run["duplicates"], run["repeated"]) == (2, 1, 1, 0)


def test_a_run_with_no_table_reads_unavailable_and_never_zero(tmp_path: Path) -> None:
    """C6. #1159's fourth criterion."""
    a_run(tmp_path, "code", 1, [found("code", 1)])
    a_run(tmp_path, "code", 2, None)

    run = runs(measured(tmp_path))["code 2"]

    assert run == {"availability": "unavailable", "reason": "not-recorded"}


def test_counts_are_given_by_disposition_evidence_and_slot(tmp_path: Path) -> None:
    """C46, C21."""
    a_run(tmp_path, "code", 1, [
        found("code", 1), found("code", 1, "c1", 2),
        found("code", 1, "c2", 1, "rejected", "code"), found("code", 1, "c2", 2, "deferred", "issue")])
    call = {"kind": "call", "id": "c/1", "ts": ts(11), "source": "claude", "session": "s",
            "group": "code", "run": 1, "slot": "c1", "model": "claude-x", "role": "reviewer",
            "input": 1, "cache_write": 0, "cache_read": 0, "output": 1}

    summary = measured(tmp_path, call)

    run = runs(summary)["code 1"]
    assert run["availability"] == "measured"
    assert run["by_disposition"] == {"applied": 2, "rejected": 1, "deferred": 1}
    assert run["by_evidence"] == {"test": 2, "code": 1, "issue": 1}
    assert run["slots"]["c1"]["raised"] == 2 and run["slots"]["c2"]["by_disposition"] == {
        "rejected": 1, "deferred": 1}
    assert (run["slots"]["c1"]["requested"], run["slots"]["c1"]["observed"]) == ("claude", ["claude-x"])
    group = summary["findings"]["groups"]["code"]
    assert (group["raised"], group["by_disposition"]) == (4, run["by_disposition"])


def test_a_plan_pass_nobody_recorded_is_unavailable(tmp_path: Path) -> None:
    """C46. Its record is a round file, which #1182 added."""
    review_pass = {"kind": "review-pass", "id": "plan/1", "ts": ts(1), "source": "agent", "type": "plan",
                   "recorded": True}

    summary = _summary.summarize(rec.merge(rec.Records(), [enrolled(), review_pass]))

    assert runs(summary)["plan 1"] == {"availability": "unavailable", "reason": "not-recorded"}


@pytest.mark.parametrize("override, reason", [
    (None, "unparsable"), ({"format": "findings 9"}, "unknown-format"),
], ids=["not-json", "newer-format"])
def test_a_table_that_cant_be_read_is_unavailable_with_a_reason(
    override: dict | None, reason: str, tmp_path: Path,
) -> None:
    """C21."""
    folder = a_run(tmp_path, "code", 1, [found("code", 1)])
    if override is None:
        (folder / "findings.json").write_text("{ nope")
    else:
        write_table(folder, "code", 1, [found("code", 1)], recorded=ts(16), **override)

    assert runs(measured(tmp_path))["code 1"] == {"availability": "unavailable", "reason": reason}


def test_recording_again_keeps_nothing_of_the_old_entry(tmp_path: Path) -> None:
    """C31. A field the new table left out mustn't survive from the old one."""
    folder = a_run(tmp_path, "code", 1, [found("code", 1, vulnerability="not-security"),
                                         found("code", 1, "c2")])
    stored = records(tmp_path)
    write_table(folder, "code", 1, [found("code", 1)], recorded=ts(17))

    again = records(tmp_path, stored=stored)

    held = [r for (kind, _), r in again.by_id.items() if kind == "finding"]
    assert [r["id"] for r in held] == ["code/001/c1/1"] and "vulnerability" not in held[0]


def test_a_report_changed_after_recording_reads_partial(tmp_path: Path) -> None:
    """C31. The numbering may no longer match the report."""
    folder = a_run(tmp_path, "code", 1, [found("code", 1)])
    (folder / "c1.md").write_text("edited\n")

    run = runs(measured(tmp_path))["code 1"]

    assert (run["availability"], run["reason"], run["raised"]) == ("partial", "report-changed", 1)


def test_a_table_that_stops_parsing_keeps_what_was_read(tmp_path: Path) -> None:
    """C57. The records file may be the only copy left."""
    folder = a_run(tmp_path, "code", 1, [found("code", 1)])
    stored = records(tmp_path)
    (folder / "findings.json").write_text("{ nope")

    again = records(tmp_path, stored=stored)

    assert [r["id"] for (kind, _), r in again.by_id.items() if kind == "finding"] == ["code/001/c1/1"]
    assert again.by_id[("finding-table", "code/1")]["availability"] == "unavailable"


def test_an_older_wfctl_reads_the_records_with_no_damaged_line(tmp_path: Path) -> None:
    """C36. A record with no `ts` of a kind the older reader doesn't know reads
    as damaged, and the summary then calls totals partial."""
    a_run(tmp_path, "code", 1, [found("code", 1)])
    a_run(tmp_path, "code", 2, None)
    path = tmp_path / "records.jsonl"
    rec.write_records(path, records(tmp_path))
    before = ("enrollment", "host", "review-run", "review-report")

    read = rec.read_records(path)

    assert read.damaged == []
    assert all(r.get("ts") for (kind, _), r in read.by_id.items() if kind not in before)
    assert rec._UNTIMED == before


def test_a_table_with_no_time_to_give_emits_nothing(tmp_path: Path) -> None:
    """C36."""
    folder = a_run(tmp_path, "code", 1, None, completed_at=None)
    write_table(folder, "code", 1, [found("code", 1)], recorded=None)

    assert _sources.finding_records(folders_of(tmp_path)) == []
    assert runs(measured(tmp_path))["code 1"]["reason"] == "not-recorded"


def commit_at(sha: str, minute: int, parent: str | None = None) -> dict:
    found = {"kind": "commit", "id": sha, "ts": ts(minute), "source": "git", "sha": sha}
    return found if parent is None else {**found, "parent": parent}


def verified_at(minute: int, exit_code: int = 0, kind: str = "full", sha: str = SHA,
                inconclusive: bool | None = False, dirty: object = False) -> dict:
    event = {"ts": ts(minute), "event": "verify", "kind": kind, "exit": exit_code, "sha": sha}
    if inconclusive is not None:
        event["inconclusive"] = inconclusive
    if dirty is not None:
        event["dirty"] = dirty
    return _sources.event_records([event])[0]


def effort(summary: dict) -> dict[str, dict]:
    return {e["id"]: e for e in summary["findings"]["effort"]}


@pytest.mark.parametrize("later, events, expected", [
    ([], [], "unverified"),
    ([], [verified_at(30)], "verified"),
    ([("clean", [SHA])], [], "verified"),
    ([("untabled", [SHA])], [], "unverified"),
    ([("raised-again", [SHA])], [], "unverified"),
    ([], [verified_at(30, exit_code=1)], "unverified"),
    ([], [verified_at(5)], "unverified"),
    ([], [verified_at(30, kind="light")], "unverified"),
], ids=["neither", "full-verify", "later-clean-run", "later-run-with-no-table", "raised-again",
        "failed-verify", "verify-before-commit", "light-verify"])
def test_a_fix_is_verified_only_by_evidence_after_it(
    later: list, events: list[dict], expected: str, tmp_path: Path,
) -> None:
    """C10, C43."""
    a_run(tmp_path, "code", 1, [found("code", 1, commits=[SHA])])
    for shape, listed in later:
        entries = {"clean": [], "untabled": None,
                   "raised-again": [found("code", 2, same_as="code/001/c1/1")]}[shape]
        a_run(tmp_path, "code", 2, entries, commits=listed)

    summary = measured(tmp_path, commit_at(SHA, 8), *events)

    assert effort(summary)["code/001/c1/1"]["verification"] == expected
    assert effort(summary)["code/001/c1/1"]["commit_count"] == 1
    assert effort(summary)["code/001/c1/1"]["tokens"] == {
        "availability": "unavailable", "reason": "not-attributable"}


def secure(number: int, slot: str = "s1", n: int = 1, disposition: str = "unverified",
           kind: str = "held", **extra: object) -> dict:
    return found("security", number, slot, n, disposition, kind, security=True, **extra)


def test_security_findings_are_counted_without_disclosing_them(tmp_path: Path) -> None:
    """C26, C45."""
    withheld = ["summary", "evidence.ref", "rule", "commits"]
    a_run(tmp_path, "security", 1, [
        secure(1, disposition="applied", kind="test", vulnerability="confirmed",
               commit_count=1, withheld=withheld),
        secure(1, "s2", 1, "rejected", "code", vulnerability="not-security", withheld=withheld),
        secure(1, "s2", 2, vulnerability="weakness", withheld=withheld),
    ], slots=("s1", "s2"))
    a_run(tmp_path, "security", 2, [
        secure(2, kind="issue", same_as="security/001/s1/1", withheld=withheld)], slots=("s1",))

    summary = measured(tmp_path)

    found_ = summary["findings"]["security"]
    assert found_["raised"]["per_run"] == {"security/1": 3, "security/2": 1}
    assert found_["raised"]["per_slot"] == {"security/1/s1": 1, "security/1/s2": 2, "security/2/s1": 1}
    assert found_["confirmed"] == 1 and found_["unknown_classification"] == 1
    assert found_["by_disposition"] == {"applied": 1, "rejected": 1, "unverified": 2}
    assert found_["by_evidence"]["unverified"] == {"held": 1, "issue": 1}
    one = effort(summary)["security/001/s1/1"]
    assert (one["commit_count"], one["commits"], one["verification"]) == (1, "withheld", "withheld")


def test_typed_text_never_reaches_the_records(repo: Path, state: Path) -> None:
    """C9, C41, W8. The records are published with the specs."""
    run_of(repo, state)
    record(repo, state, [
        entry("c1", 1, summary="the seeded summary", ref="seeded/ref.py:1"),
        entry("c2", 1), entry("c2", 2)])

    path = state.parent / "records.jsonl"
    rec.write_records(path, records(state))

    text = path.read_text()
    assert "seeded summary" not in text and "seeded/ref" not in text and '"finding"' in text


def test_a_security_fixs_commit_is_in_no_record(tmp_path: Path, repo: Path, state: Path) -> None:
    """C41, W4."""
    withheld_off(tmp_path, repo)
    run_of(repo, state, SECURITY, reports=HIGH)
    record(repo, state, [entry("s1", 1, "applied", "test", None, commits=[sha_of(repo)])], "security")

    [finding] = [r for r in _sources.finding_records(folders_of(state)) if r["kind"] == "finding"]

    assert "commits" not in finding and finding["commit_count"] == 1


def test_an_opted_in_security_finding_keeps_its_rule_and_commits(
    tmp_path: Path, repo: Path, state: Path,
) -> None:
    """C59."""
    trunk_setting(tmp_path, repo, {"file_security_findings": True})
    run_of(repo, state, SECURITY, reports=HIGH)
    record(repo, state, [opted_entry(repo)], "security")

    [finding] = [r for r in _sources.finding_records(folders_of(state)) if r["kind"] == "finding"]
    summary = measured(state, commit_at(sha_of(repo), 1),
                       _sources.event_records([{"ts": "2099-01-01T00:00:00Z", "event": "verify",
                                                "kind": "full", "exit": 0, "sha": sha_of(repo),
                                                "inconclusive": False, "dirty": False}])[0])

    assert finding["rule"] == "guard/notes-write" and finding["commits"] == [sha_of(repo)]
    assert "summary" not in finding and "evidence_ref" not in finding and "ref" not in finding
    assert effort(summary)["security/001/s1/1"]["verification"] == "verified"


# --- a finding record someone edited by hand ------------------------------------


def test_reports_that_are_not_an_object_read_unparsable(tmp_path: Path) -> None:
    """It raised `TypeError`, so `wfctl measure` showed nothing at all."""
    folder = a_run(tmp_path, "code", 1, None)
    write_table(folder, "code", 1, [found("code", 1)], recorded=ts(16), reports=5)

    assert runs(measured(tmp_path))["code 1"] == {"availability": "unavailable", "reason": "unparsable"}


def test_a_typed_report_name_is_not_published_as_a_slot(tmp_path: Path) -> None:
    folder = a_run(tmp_path, "code", 1, None)
    write_table(folder, "code", 1, [found("code", 1)], recorded=ts(16),
                reports={"the lock is never released": "0", "c1": "0"})

    [table] = [r for r in _sources.finding_records(folders_of(tmp_path)) if r["kind"] == "finding-table"]

    assert table["slots"] == ["c1"]


@pytest.mark.parametrize("edit", [{"withheld": [[]]}, {"commit_count": 2}],
                         ids=["withheld-holds-a-list", "a-count-with-no-commits"])
def test_an_edited_entry_is_measured_without_a_crash(edit: dict, tmp_path: Path) -> None:
    a_run(tmp_path, "code", 1, [found("code", 1, **edit)])

    measured(tmp_path)


@pytest.mark.parametrize("name", ["the lock is never released", "c\x001"],
                         ids=["typed-text", "a-null-byte"])
def test_a_report_name_that_is_no_reviewer_id_reads_partial(name: str, tmp_path: Path) -> None:
    """A table whose reports all matched still published the name, and a null
    byte in it crashed the command."""
    folder = a_run(tmp_path, "code", 1, None)
    digest = hashlib.sha256((folder / "c1.md").read_bytes()).hexdigest()
    if "\x00" not in name:
        (folder / f"{name}.md").write_text("report code 1 c1\n")
    write_table(folder, "code", 1, [found("code", 1)], recorded=ts(16),
                reports={"c1": digest, name: digest})

    [table] = [r for r in _sources.finding_records(folders_of(tmp_path)) if r["kind"] == "finding-table"]

    assert (table["availability"], table["slots"]) == ("partial", ["c1"])


def test_a_later_run_whose_report_changed_doesnt_verify_a_fix(tmp_path: Path) -> None:
    """A partial table was counted as a clean later run, so a fix could read
    verified on a report edited after it was recorded."""
    a_run(tmp_path, "code", 1, [found("code", 1, commits=[SHA])])
    folder = a_run(tmp_path, "code", 2, [], commits=[SHA])
    (folder / "c1.md").write_text("edited\n")

    summary = measured(tmp_path, commit_at(SHA, 8))

    assert effort(summary)["code/001/c1/1"]["verification"] == "unverified"


DESCENDANT = "d" * 40
PARENT = "e" * 40


@pytest.mark.parametrize("event, expected", [
    (verified_at(30, sha=DESCENDANT), "verified"),
    (verified_at(30, sha=PARENT), "unverified"),
    (verified_at(30, inconclusive=True), "unverified"),
    (verified_at(30, inconclusive=None), "unverified"),
], ids=["descendant", "parent-of-the-fix", "inconclusive", "no-inconclusive-field"])
def test_a_full_verify_counts_only_when_conclusive_and_containing_the_fix(
    event: dict, expected: str, tmp_path: Path,
) -> None:
    """A verify cut short by a tree change, or run on a commit without the fix,
    counted because only its time and exit were read."""
    a_run(tmp_path, "code", 1, [found("code", 1, commits=[SHA])])

    summary = measured(tmp_path, commit_at(PARENT, 7), commit_at(SHA, 8, PARENT),
                       commit_at(DESCENDANT, 9, SHA), event)

    assert effort(summary)["code/001/c1/1"]["verification"] == expected


@pytest.mark.parametrize("dirty", [True, None, 0, ""],
                         ids=["dirty", "no-dirty-field", "zero", "empty-string"])
def test_a_full_verify_counts_only_when_its_event_says_the_tree_was_clean(
    dirty: object, tmp_path: Path,
) -> None:
    """A tree that was dirty before and after the run reads as conclusive, so a
    verify of uncommitted changes confirmed a fix (#1199). An event written
    before the flag was recorded can't say which code it ran on, so it doesn't
    count either."""
    a_run(tmp_path, "code", 1, [found("code", 1, commits=[SHA])])

    summary = measured(tmp_path, commit_at(SHA, 8), commit_at(DESCENDANT, 9, SHA),
                       verified_at(30, sha=DESCENDANT, dirty=dirty))

    assert effort(summary)["code/001/c1/1"]["verification"] == "unverified"


@pytest.mark.parametrize("edited, expected", [(True, "unverified"), (False, "verified")],
                         ids=["dirty-throughout", "clean"])
def test_measure_reads_the_dirty_flag_verify_writes(
    edited: bool, expected: str, tmp_path: Path, repo: Path,
) -> None:
    """Runs `wfctl verify`'s own code, so the two sides can't use different
    names for the flag while each one's tests pass (#1199)."""
    from tests.test_review import git
    from wfctl import _verify
    (repo / "wfctl.json").write_text(json.dumps({"verify": [["true"]]}))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "fix")
    fix = git(repo, "rev-parse", "HEAD")
    state = tmp_path / "measured-state"
    state.mkdir()
    a_run(state, "code", 1, [found("code", 1, commits=[fix])])
    if edited:
        (repo / "uncommitted.txt").write_text("x")

    assert _verify.perform(state, repo, "637-x") == 0

    events = [json.loads(line) for line in (state / "events.jsonl").read_text().splitlines()]
    summary = measured(state, *_sources.commit_records(repo, "637-x", "origin/main"),
                       *_sources.event_records(events))
    assert effort(summary)["code/001/c1/1"]["verification"] == expected


def test_a_table_with_an_entry_that_cant_be_read_is_not_evidence(tmp_path: Path) -> None:
    """The dropped entry vanished from the counts, and the table still read as
    complete, so the run's stored findings were replaced by fewer."""
    folder = a_run(tmp_path, "code", 1, None)
    write_table(folder, "code", 1, [found("code", 1), None], recorded=ts(16))

    assert runs(measured(tmp_path))["code 1"] == {
        "availability": "unavailable", "reason": "invalid-entry"}


@pytest.mark.parametrize("verify_at", ["merge", "after-merge"])
def test_a_verify_after_a_trunk_merge_still_holds_the_fix(
    verify_at: str, tmp_path: Path, repo: Path,
) -> None:
    """Merge commits were left out of the parent chain, so a verify made after
    merging the trunk couldn't reach a fix committed before the merge. Built
    from a real repository, so the parents come from git rather than a fixture."""
    from tests.test_review import commit, git, push_to_main
    fix = commit(repo, "fix")
    push_to_main(tmp_path, repo, "trunk-change")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge main", "origin/main")
    merge = git(repo, "rev-parse", "HEAD")
    later = commit(repo, "later")
    state = tmp_path / "s"
    a_run(state, "code", 1, [found("code", 1, commits=[fix])])
    head = {"merge": merge, "after-merge": later}[verify_at]

    commits = _sources.commit_records(repo, "637-x", "origin/main")
    verify = _sources.event_records([{"ts": "2099-01-01T00:00:00Z", "event": "verify", "kind": "full",
                                      "exit": 0, "sha": head, "inconclusive": False,
                                      "dirty": False}])[0]
    summary = measured(state, *commits, verify)

    assert any(c.get("parent") for c in commits)
    assert effort(summary)["code/001/c1/1"]["verification"] == "verified"


def test_a_verify_stored_without_its_conclusive_flag_is_not_listed_twice() -> None:
    """Measurements stored before `inconclusive` was read hold the same verify
    without it. A new ID would add a second record beside the stored one."""
    event = {"ts": "2026-12-14T10:00:00Z", "event": "verify", "kind": "full", "exit": 0,
             "sha": "a" * 40}
    stored = rec.merge(rec.Records(), _sources.event_records([event]))

    merged = rec.merge(stored, _sources.event_records([{**event, "inconclusive": False}]))

    assert [r.get("inconclusive") for r in merged.by_id.values()] == [False]


def test_a_verify_stored_without_its_dirty_flag_is_not_listed_twice() -> None:
    """An older wfctl can store a verify whose event already holds the flag.
    A new ID would add a second record beside the stored one (#1199)."""
    event = {"ts": "2026-12-14T10:00:00Z", "event": "verify", "kind": "full", "exit": 0,
             "sha": "a" * 40, "inconclusive": False}
    stored = rec.merge(rec.Records(), _sources.event_records([event]))

    merged = rec.merge(stored, _sources.event_records([{**event, "dirty": False}]))

    assert [r.get("dirty") for r in merged.by_id.values()] == [False]
