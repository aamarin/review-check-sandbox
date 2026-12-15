"""The Claude Code reader. The command replaces a one-off script whose totals
the pilot's baselines cite, so the two have to agree on the same logs, and a
log wfctl couldn't read has to show as a gap rather than as 0."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

from tests.fixtures.measure import builders as b
from wfctl.evidence._measure import _claude, _records as rec, _summary

SCRIPT = Path(__file__).resolve().parent.parent / "docs" / "architecture" / "scans" / "1062-measure.py"
TOKENS = ("input", "cache_write", "cache_read", "output")
T = "2026-12-10T01:{:02d}:00Z"


@pytest.fixture(scope="module")
def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("measure_script", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read(folder: Path) -> rec.Records:
    records, skipped = _claude.read_logs([(folder, False)], b.BRANCH)
    return rec.merge(rec.Records(), records, skipped)


def totals(records: list[dict]) -> tuple[int, ...]:
    calls = [r for r in records if r["kind"] == "call"]
    return (len(calls), *(sum(c[k] for c in calls) for k in TOKENS))


def like_1114(folder: Path) -> None:
    """Two sessions, one forked from the other, with a message split across
    records and a record the agent wrote with no API call."""
    first = b.call(T.format(1), "m1", tokens=(10, 20, 30, 1))
    b.write_session(folder, "s1", [
        b.prompt(T.format(0)), first,
        b.call(T.format(2), "m1", tokens=(10, 20, 30, 40)),
        b.call(T.format(3), "syn", model="<synthetic>"),
        b.call(T.format(4), "m2", tokens=(5, 0, 100, 7))])
    b.write_session(folder, "s2", [first, b.prompt(T.format(9)), b.call(T.format(10), "m3")])


def like_1115(folder: Path) -> None:
    """A session with reviewer subagents and a recorded compaction."""
    b.write_session(folder, "s1", [b.prompt(T.format(0)), b.call(T.format(1), "m1"),
                                   b.compact_summary(T.format(5)), b.call(T.format(6), "m2")])
    b.write_subagent(folder, "s1", "a1", [b.call(T.format(2), "r1", tokens=(1, 500, 0, 90))],
                     description="Code reviewer c1 round 1", model="opus")
    b.write_subagent(folder, "s1", "a2", [b.call(T.format(3), "r2", tokens=(2, 300, 40, 9))],
                     description="explore the tree")
    record = folder / "s1" / "subagents" / "model-calls" / "x.record"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"timestamp": T.format(5), "attachment": {
        "source": "compact", "sent": {"model": b.MODEL},
        "came": {"usage": {"input_tokens": 3, "output_tokens": 800}}}}) + "\n")


@pytest.mark.parametrize("shape", [like_1114, like_1115], ids=["1114", "1115"])
def test_totals_match_the_script_on_the_same_logs(shape, tmp_path: Path, script: ModuleType) -> None:
    """C8 and C9."""
    shape(tmp_path)

    ours = list(read(tmp_path).by_id.values())
    theirs, _ = script.claude_code_records(tmp_path)

    assert totals(ours) == totals(theirs)
    assert totals(ours)[0] > 0


def test_a_call_carries_its_model_and_the_one_requested(tmp_path: Path) -> None:
    """C10. A slot's requested model is compared with the observed one only when
    both are known."""
    b.write_session(tmp_path, "s1", [b.prompt(T.format(0)), b.call(T.format(1), "m1")])
    b.write_subagent(tmp_path, "s1", "a1", [b.call(T.format(2), "r1")], model="opus")
    b.write_subagent(tmp_path, "s1", "a2", [b.call(T.format(3), "r2")])

    calls = {r["id"]: r for r in read(tmp_path).by_id.values() if r["kind"] == "call"}

    assert (calls["r1"]["model"], calls["r1"]["requested"]) == (b.MODEL, "opus")
    assert (calls["r2"]["requested"], calls["m1"]["requested"]) == (None, None)


def test_prompts_and_compactions_are_counted(tmp_path: Path) -> None:
    """C40. A compaction with no recorded usage still happened."""
    b.write_session(tmp_path, "s1", [b.prompt(T.format(0)), b.call(T.format(1), "m1"),
                                     b.prompt(T.format(3)), b.compact_summary(T.format(5))])

    records = read(tmp_path).by_id.values()

    prompts = sorted((r["turn"], r["wait_s"]) for r in records if r["kind"] == "prompt")
    compactions = [r for r in records if r["kind"] == "compaction"]
    assert prompts == [(1, None), (2, 120.0)]
    assert [(c["recorded"], c["output"]) for c in compactions] == [(False, None)]


def test_only_this_branchs_calls_are_read(tmp_path: Path) -> None:
    """C46. A log folder belongs to a directory, and a checkout that switches
    branches holds several branches' sessions."""
    b.write_session(tmp_path, "s1", [
        b.prompt(T.format(0), branch="main"), b.call(T.format(1), "other", branch="main"),
        b.prompt(T.format(2)), b.call(T.format(3), "mine"),
        b.call(T.format(4), "later", branch="8-next")])

    records = read(tmp_path).by_id.values()

    assert sorted(r["id"] for r in records if r["kind"] == "call") == ["mine"]
    assert [r["ts"] for r in records if r["kind"] == "prompt"] == [T.format(2)]


def test_a_time_counts_only_inside_an_interval() -> None:
    """C46. The bounds count, and an open interval has no end."""
    intervals = [(T.format(2), T.format(4)), (T.format(8), None)]

    inside = [m for m in range(10) if rec.in_intervals(T.format(m), intervals)]

    assert inside == [2, 3, 4, 8, 9]
    assert rec.in_intervals(T.format(0), [(None, None)])


@pytest.mark.parametrize("damaged, entries, expected", [
    (0, None, ("unavailable", "no-log-of-branch")),
    (0, [], ("unavailable", "no-log-of-branch")),
    (2, [], ("unavailable", "no-log-of-branch")),
    (1, [b.call(T.format(1), "m1")], ("partial", "unreadable-lines")),
    (0, [b.call(T.format(1), "m1"), b.call(T.format(2), "m2", branch=None)], ("partial", "lines-without-branch")),
    (0, [b.call(T.format(2), "m2", branch=None)], ("unavailable", "no-log-of-branch")),
    (0, [b.call(T.format(1), "m1")], ("measured", None)),
], ids=["never-collected", "empty", "all-unreadable", "some-unreadable",
        "some-lines-without-branch", "no-line-names-a-branch", "clean"])
def test_logs_that_could_not_be_read_are_not_zero_usage(
        damaged: int, entries: list[dict] | None, expected: tuple, tmp_path: Path) -> None:
    """C7, C47, and C52. The script printed 0 calls for deliveries whose logs
    had been deleted."""
    if entries is not None:
        b.write_session(tmp_path, "s1", entries, damaged=damaged)

    assert rec.usage_gap(read(tmp_path)) == expected


def test_a_gap_stays_after_the_damaged_log_is_deleted(tmp_path: Path) -> None:
    """A total that was partial must not turn into a measured one because the
    log that made it partial is gone."""
    b.write_session(tmp_path, "s1", [b.call(T.format(1), "m1")], damaged=1)
    first = read(tmp_path)

    again = rec.merge(first, [], {})

    assert rec.usage_gap(again) == ("partial", "unreadable-lines")


@pytest.mark.parametrize("command, measuring", [
    ("python3 docs/architecture/scans/1062-measure.py 7-measured", True),
    ("wfctl verify && uv run wfctl measure", True),
    ("cat docs/architecture/scans/1062-measure.py", False),
    ("grep -n MEASURE docs/architecture/scans/1062-measure.py", False),
])
def test_only_a_turn_that_runs_a_measurement_is_overhead(
        command: str, measuring: bool, tmp_path: Path) -> None:
    """T009. The script's rule marked 121 design calls that only read its
    source. #1180: the call before the measuring one stays delivery, since
    marking the whole turn zeroed a branch whose one session ended in a
    checkpoint."""
    b.write_session(tmp_path, "s1", [b.prompt(T.format(0)), b.call(T.format(1), "m1"),
                                     b.call(T.format(2), "m2", commands=(command,))])

    calls = [r for r in read(tmp_path).by_id.values() if r["kind"] == "call"]

    assert [c["measurement"] for c in calls] == [False, measuring]


def test_a_background_task_notice_starts_a_turn_of_its_own(tmp_path: Path) -> None:
    """An unattended session is one prompt followed by notices from the
    commands it ran in the background. Before the notice started a turn, a
    `wfctl measure` run at the end marked the whole session as measuring, and
    its delivery read 0 calls."""
    b.write_session(tmp_path, "s1", [b.prompt(T.format(0)), b.call(T.format(1), "m1"),
                                     b.task_notice(T.format(2)),
                                     b.call(T.format(3), "m2", commands=("uv run wfctl measure",))])

    records = read(tmp_path).by_id.values()
    calls = [r for r in records if r["kind"] == "call"]
    prompts = [r for r in records if r["kind"] == "prompt"]

    assert [c["measurement"] for c in calls] == [False, True]
    assert [p["sender"] for p in prompts] == ["person", "task"]


@pytest.mark.parametrize("entry, sender", [
    ({"origin": {"kind": "human"}, "message": {"content": "go on"}}, ("person", "recorded")),
    ({"message": {"content": "go on"}}, ("person", "inferred")),
    ({"origin": {"kind": "relay", "body": "x"}, "message": {"content": "x"}}, ("agent", "recorded")),
    ({"origin": {"kind": "task-notification"}, "message": {"content": "x"}}, ("task", "recorded")),
    ({"isMeta": True, "message": {"content": "Stop hook feedback: run status"}}, ("hook", "inferred")),
    ({"isMeta": True, "message": {"content": "Caveat: the messages below"}}, None),
    ({"message": {"content": [{"type": "tool_result", "content": "ok"}]}}, None),
    ({"message": {"content": "<local-command-stdout>done</local-command-stdout>"}}, None),
    ({"message": {"content": [{"type": "text", "text": "  "}]}}, None),
    ({"isCompactSummary": True, "message": {"content": "summary"}}, None),
], ids=["person", "person-inferred", "agent", "task", "hook", "meta", "tool-result",
        "local-command", "blank", "compact-summary"])
def test_only_a_record_someone_sent_starts_a_turn(entry: dict, sender: tuple | None) -> None:
    """G1, for O35 and O37. Every tool result is logged as a user record, so a
    reader that counted one as a prompt would split every turn at each tool call
    and count each as waiting on the person."""
    assert _claude._sender(entry) == sender


def test_a_forked_sessions_copy_of_a_call_keeps_the_earliest(tmp_path: Path) -> None:
    """G2, for O7. A resumed session copies earlier calls into a new file, and
    the earlier record is the one the cost happened in."""
    # The files are read in name order, so the later copy is read first.
    b.write_session(tmp_path, "s1", [b.prompt(T.format(5)), b.call(T.format(6), "m1")])
    b.write_session(tmp_path, "s2", [b.prompt(T.format(0)), b.call(T.format(1), "m1")])

    found = read(tmp_path)
    [call] = [r for r in found.by_id.values() if r["kind"] == "call"]

    assert (call["session"], call["ts"]) == ("s2", T.format(1))
    assert found.skipped["copies in another session file"] == 1


def test_an_install_and_a_subagents_final_context_are_recorded(tmp_path: Path) -> None:
    """G3, for O9 and O11. A pass's method reads the latest install before it,
    and an install from a working copy keeps no path."""
    installed = b.call(T.format(1), "m1")
    installed["toolUseResult"] = "✓ Installed from wfctl 0.32.0 — working copy wt/7-measured"
    notice = b.task_notice(T.format(2))
    notice["message"]["content"] = ("<task-id>ab12</task-id><status>completed</status>"
                                    "<subagent_tokens>4096</subagent_tokens>")
    b.write_session(tmp_path, "s1", [b.prompt(T.format(0)), installed, notice])

    found = list(read(tmp_path).by_id.values())

    assert [(r["version"], r["origin"]) for r in found if r["kind"] == "install"] == [
        ("0.32.0", "working copy")]
    assert [(r["subagent"], r["tokens"]) for r in found if r["kind"] == "final-context"] == [
        ("ab12", 4096)]


def test_an_install_keeps_only_the_kind_of_its_origin(tmp_path: Path) -> None:
    """An install from a fork names the fork's owner and repository, and the
    records are published with the specs. Text that matches none of the
    shapes `install-skills` prints is kept as unreadable, never as written."""
    lines = ["working copy wt/7-measured", "someone/private-fork @ abc1234",
             "archive wfctl-0.32.0.whl", "package index", "origin unreadable", "anything else"]
    entries = [b.prompt(T.format(0))]
    for n, line in enumerate(lines, start=1):
        installed = b.call(T.format(n), f"m{n}")
        installed["toolUseResult"] = f"✓ Installed from wfctl 0.32.{n} — {line}"
        entries.append(installed)
    b.write_session(tmp_path, "s1", entries)

    found = sorted((r["version"], r["origin"]) for r in read(tmp_path).by_id.values()
                   if r["kind"] == "install")

    assert [origin for _, origin in found] == [
        "working copy", "vcs", "archive", "package index", "origin unreadable", "origin unreadable"]


def test_log_folders_are_the_branchs_worktree_and_the_main_checkout(tmp_path: Path) -> None:
    """A removed worktree's logs stay under the path it had, which wfctl can
    only guess, so what it finds there is marked."""
    projects, main = tmp_path / "projects", tmp_path / "repo"
    here = tmp_path / "wt" / b.BRANCH
    for path in (main, here):
        b.log_folder(projects, path).mkdir(parents=True)

    present = _claude.log_folders(projects, [(main, "main"), (here, b.BRANCH)], b.BRANCH)
    removed = _claude.log_folders(projects, [(main, "main"), (tmp_path / "wt" / "other", "other")], b.BRANCH)

    assert present == [(b.log_folder(projects, here), False), (b.log_folder(projects, main), False)]
    assert removed == [(b.log_folder(projects, main), False), (b.log_folder(projects, here), True)]


def test_a_log_value_of_the_wrong_shape_is_skipped_not_raised(tmp_path: Path) -> None:
    """`wfctl measure` doesn't catch an AttributeError, so a log Claude Code
    wrote in a shape this reader didn't expect would end it with a traceback."""
    sub = b.write_subagent(tmp_path, "s1", "a1", [b.call(T.format(1), "r1")])
    sub.with_suffix(".meta.json").write_text("[]")
    bad = b.call(T.format(2), "m2")
    bad["message"] = "not a message"
    b.write_session(tmp_path, "s1", [b.prompt(T.format(0)), bad])
    calls = tmp_path / "s1" / "subagents" / "model-calls"
    calls.mkdir(parents=True)
    (calls / "x.record").write_text('[]\n{"attachment": "text", "timestamp": "x"}\n')

    found = read(tmp_path)

    assert [r["id"] for r in found.by_id.values() if r["kind"] == "call"] == ["r1"]
    assert found.skipped["unreadable lines"] == 3


@pytest.mark.parametrize("damage", ["user message", "usage", "tool input", "attachment came",
                                    "message id", "version"])
def test_any_value_of_the_wrong_shape_skips_its_line(tmp_path: Path, damage: str) -> None:
    """Checking one field at a time left others to raise, so a line that
    can't be read in any field is counted and skipped as a whole."""
    entries = [b.prompt(T.format(0)), b.call(T.format(1), "m1")]
    bad = b.call(T.format(2), "m2", tool="Bash", commands=("ls",))
    if damage == "user message":
        bad = b.prompt(T.format(2))
        bad["message"] = "not a message"
    elif damage == "usage":
        bad["message"]["usage"] = "lots"
    elif damage == "tool input":
        for block in bad["message"]["content"]:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                block["input"] = "ls"
    elif damage == "message id":
        bad["message"]["id"] = "see /Users/someone/notes"
    elif damage == "version":
        bad["version"] = "/Users/someone/bin/claude"
    b.write_session(tmp_path, "s1", [*entries, bad])
    if damage == "attachment came":
        calls = tmp_path / "s1" / "subagents" / "model-calls"
        calls.mkdir(parents=True)
        (calls / "x.record").write_text(json.dumps(
            {"timestamp": T.format(3), "attachment": {"source": "compact", "came": "text"}}) + "\n")

    found = read(tmp_path)

    assert "m1" in {r["id"] for r in found.by_id.values() if r["kind"] == "call"}
    assert found.skipped["unreadable lines"] == 1


def test_a_compaction_line_without_an_attachment_is_not_unreadable(tmp_path: Path) -> None:
    """A model-calls record holds other lines too, and they are well formed."""
    b.write_session(tmp_path, "s1", [b.prompt(T.format(0))])
    calls = tmp_path / "s1" / "subagents" / "model-calls"
    calls.mkdir(parents=True)
    (calls / "x.record").write_text(json.dumps({"timestamp": T.format(1), "type": "other"}) + "\n")

    assert read(tmp_path).skipped.get("unreadable lines", 0) == 0


def test_a_compaction_whose_usage_is_the_wrong_shape_skips_its_line(tmp_path: Path) -> None:
    """The compaction is built after the line is read, so its usage has to be
    checked with the rest of the line."""
    b.write_session(tmp_path, "s1", [b.prompt(T.format(0)), b.call(T.format(1), "m1")])
    calls = tmp_path / "s1" / "subagents" / "model-calls"
    calls.mkdir(parents=True)
    (calls / "x.record").write_text(json.dumps(
        {"timestamp": T.format(2), "attachment": {"source": "compact", "came": {"usage": "lots"}}}) + "\n")

    found = read(tmp_path)

    assert found.skipped["unreadable lines"] == 1


def compactions_after_a_switch(tmp_path: Path, switch: dict, at: str) -> list[dict]:
    """The measured branch's compactions, for a session that switched to
    another branch with `switch` and then compacted at `at`."""
    b.write_session(tmp_path, "s1", [b.prompt(T.format(0)), b.call(T.format(1), "m1"), switch])
    calls = tmp_path / "s1" / "subagents" / "model-calls"
    calls.mkdir(parents=True)
    (calls / "x.record").write_text(json.dumps(
        {"timestamp": at, "attachment": {"source": "compact", "came": {"usage": {"input_tokens": 5}}}}) + "\n")
    return [r for r in read(tmp_path).by_id.values() if r["kind"] == "compaction"]


def test_another_branchs_damaged_message_still_moves_the_session_off_this_branch(tmp_path: Path) -> None:
    """The switch was recorded only once the line's message was read, so a
    message of the wrong shape dropped it, and the other branch's compaction
    was published as this one's."""
    switch = b.prompt(T.format(2), branch="8-other")
    switch["message"] = "not a message"

    assert compactions_after_a_switch(tmp_path, switch, T.format(3)) == []


def test_another_branchs_line_with_a_branch_that_isnt_text_still_moves_the_session_off_this_branch(
        tmp_path: Path) -> None:
    """A branch field that isn't text made the line unreadable before the
    switch was kept, so the session stayed on this branch and the compaction
    after it was published as this one's."""
    switch = b.prompt(T.format(2), branch="8-other")
    switch["gitBranch"] = 42

    assert compactions_after_a_switch(tmp_path, switch, T.format(3)) == []


def test_another_branchs_line_whose_time_cant_be_read_still_moves_the_session_off_this_branch(
        tmp_path: Path) -> None:
    """A line whose time failed the UTC check was skipped before its switch was
    kept, so a compaction a second later still counted for this branch."""
    switch = b.prompt(T.format(2), branch="8-other")
    switch["timestamp"] = "2026-12-10T01:02:00.1234561Z"

    assert compactions_after_a_switch(tmp_path, switch, T.format(3)) == []


@pytest.mark.parametrize("time", ["missing", None, "", 0])
def test_another_branchs_line_with_no_time_still_moves_the_session_off_this_branch(
        tmp_path: Path, time: object) -> None:
    """A line with no time was skipped before its branch was read, so a switch
    with no time was dropped and the compaction after it counted for this branch."""
    switch = b.prompt(T.format(2), branch="8-other")
    if time == "missing":
        del switch["timestamp"]
    else:
        switch["timestamp"] = time

    assert compactions_after_a_switch(tmp_path, switch, T.format(3)) == []


def test_this_branchs_line_with_no_time_is_counted_unreadable(tmp_path: Path) -> None:
    """A call on this branch with no time was dropped with nothing counted, so
    the usage it carried was missing and the summary still called usage measured."""
    bad = b.call(T.format(2), "m2")
    del bad["timestamp"]
    b.write_session(tmp_path, "s1", [b.prompt(T.format(0)), b.call(T.format(1), "m1"), bad])

    assert read(tmp_path).skipped["unreadable lines"] == 1


def test_a_line_with_no_time_and_no_branch_is_skipped_without_counting(tmp_path: Path) -> None:
    """Claude Code writes thousands of lines with neither, such as its title and
    mode lines, and none of them is damage."""
    b.write_session(tmp_path, "s1", [b.prompt(T.format(0)), {"type": "ai-title", "title": "x"},
                                     b.call(T.format(1), "m1")])

    assert "unreadable lines" not in read(tmp_path).skipped


def test_a_compaction_a_moment_after_a_switch_takes_the_new_branch(tmp_path: Path) -> None:
    """Times were compared as text, and `.100Z` sorts before `Z`, so a
    compaction 100 ms after a switch took the branch before it."""
    switch = b.prompt(T.format(2), branch="8-other")

    assert compactions_after_a_switch(tmp_path, switch, "2026-12-10T01:02:00.100Z") == []


@pytest.mark.parametrize("damage", ["count as text", "time as text", "time without a zone",
                                    "time as a number", "compaction count as text",
                                    "compaction time as text", "model as a list",
                                    "time not in UTC", "negative count", "date with no time",
                                    "time finer than a microsecond", "fraction after a comma",
                                    "time in basic form", "time with no seconds"])
def test_a_time_or_count_of_the_wrong_type_is_never_stored(tmp_path: Path, damage: str) -> None:
    """The records file keeps every record it reads, so a stored time or count
    of the wrong type would end this collection and every later one in the
    summary, even after the log is gone."""
    entries: list[dict] = [b.prompt(T.format(0)), b.call(T.format(1), "m1")]
    bad = b.call(T.format(2), "m2")
    compaction: dict = {"timestamp": T.format(3),
                        "attachment": {"source": "compact", "came": {"usage": {"input_tokens": 5}}}}
    if damage == "count as text":
        bad["message"]["usage"]["input_tokens"] = "12"
    elif damage == "time as text":
        bad["timestamp"] = "not-a-time"
    elif damage == "time without a zone":
        bad["timestamp"] = "2026-12-10T01:02:00"
    elif damage == "time as a number":
        bad = b.prompt(T.format(2))
        bad["timestamp"] = 12345
    elif damage == "compaction count as text":
        compaction["attachment"]["came"]["usage"]["input_tokens"] = "5"
    elif damage == "compaction time as text":
        compaction["timestamp"] = "not-a-time"
    elif damage == "model as a list":
        bad["message"]["model"] = ["x"]
    elif damage == "time not in UTC":
        bad["timestamp"] = "2026-12-10T06:02:00+05:00"
    elif damage == "negative count":
        bad["message"]["usage"]["output_tokens"] = -4
    elif damage == "date with no time":
        # Read as midnight with no zone, which can't be compared with a UTC time.
        bad["timestamp"] = "2026-12-10Z"
    elif damage == "time finer than a microsecond":
        # Python drops the seventh digit, so .1234561 and .1234569 compare equal
        # and a compaction just before a switch could take the branch after it.
        bad["timestamp"] = "2026-12-10T01:02:00.1234561Z"
    elif damage == "fraction after a comma":
        # Python reads the comma too and drops the seventh digit the same way.
        bad["timestamp"] = "2026-12-10T01:02:00,1234561Z"
    elif damage == "time in basic form":
        # Python reads it, but it sorts out of place as text.
        bad["timestamp"] = "20261210T010200Z"
    elif damage == "time with no seconds":
        bad["timestamp"] = "2026-12-10T01:02Z"
    b.write_session(tmp_path, "s1", [*entries, bad])
    calls = tmp_path / "s1" / "subagents" / "model-calls"
    calls.mkdir(parents=True)
    (calls / "x.record").write_text(json.dumps(compaction) + "\n")

    found = read(tmp_path)
    _summary.summarize(found)

    assert found.skipped["unreadable lines"] == 1


def test_a_line_skipped_as_unreadable_leaves_no_record_behind(tmp_path: Path) -> None:
    """A plan review's write is read before the line's usage, so a line
    counted unreadable still added the write that review passes are built from."""
    bad = b.call(T.format(2), "m2", writes="/x/plan-review.md")
    bad["version"] = "9.9.9"
    bad["message"]["usage"] = ["lots"]
    b.write_session(tmp_path / "good", "s1", [b.prompt(T.format(0))])
    b.write_session(tmp_path / "bad", "s1", [b.prompt(T.format(0)), bad])

    found = read(tmp_path / "bad")

    assert found.skipped["unreadable lines"] == 1
    assert found.by_id == read(tmp_path / "good").by_id


def test_another_branchs_damaged_line_doesnt_count_against_this_one(tmp_path: Path) -> None:
    """The main checkout's logs are always read, and the largest count of
    unreadable lines is kept, so one bad line on any other branch would mark
    this branch's usage partial for good."""
    other = b.call(T.format(2), "m2", branch="other")
    other["message"]["usage"]["input_tokens"] = "12"
    # Sorting the branch of each line in time raised on a number for a time.
    numbered = b.prompt(T.format(3), branch="other")
    numbered["timestamp"] = 12345
    b.write_session(tmp_path, "s1", [b.prompt(T.format(0)), b.call(T.format(1), "m1"), other, numbered])
    calls = tmp_path / "s1" / "subagents" / "model-calls"
    calls.mkdir(parents=True)
    (calls / "x.record").write_text("{}\n")

    assert read(tmp_path).skipped.get("unreadable lines", 0) == 0


WRONG = (None, 12345, -1, True, "text", ["x"], {"k": 1})


def _paths(value: object, at: tuple = ()) -> list[tuple]:
    """Every key and index path into a JSON value, containers included."""
    found = [at] if at else []
    if isinstance(value, dict):
        for key, inner in value.items():
            found += _paths(inner, (*at, key))
    elif isinstance(value, list):
        for index, inner in enumerate(value):
            found += _paths(inner, (*at, index))
    return found


def _replaced(value: object, path: tuple, new: object) -> object:
    copy = json.loads(json.dumps(value))
    inner = copy
    for step in path[:-1]:
        inner = inner[step]
    inner[path[-1]] = new
    return copy


def _stored_badly(record: dict) -> str | None:
    """What makes a stored record unsafe for the summary, or None."""
    for name, value in record.items():
        if isinstance(value, (dict, list)):
            return f"{name} is a {type(value).__name__}"
        if name == "ts" and value is not None and not rec.is_utc(value):
            return f"ts is {value!r}"
        if name in TOKENS and value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0):
            return f"{name} is {value!r}"
    return None


def _sweep_logs(folder: Path, lines: dict[str, list[dict]]) -> None:
    b.write_session(folder, "s1", lines["main"])
    b.write_subagent(folder, "s1", "a1", lines["subagent"], description="Code reviewer c1 round 1")
    calls = folder / "s1" / "subagents" / "model-calls"
    calls.mkdir(parents=True, exist_ok=True)
    (calls / "x.record").write_text("".join(json.dumps(e) + "\n" for e in lines["compaction"]))


def test_no_damaged_value_in_any_field_raises_or_is_stored(tmp_path: Path) -> None:
    """Five review rounds each found one more field whose wrong type got past
    the reader, so every field of every line kind is damaged here in turn.
    Each damaged line is either counted unreadable and leaves the records as
    they were without it, or is read and stores only safe values."""
    lines: dict[str, list[dict]] = {
        "main": [b.prompt(T.format(0)),
                 b.call(T.format(1), "m1", commands=("wfctl verify",), writes="/s/plan-review.md"),
                 b.task_notice(T.format(2)), b.call(T.format(3), "m2"),
                 b.prompt(T.format(6), branch="other"), b.call(T.format(7), "o1", branch="other")],
        "subagent": [b.call(T.format(4), "r1", writes="/s/reviews/code/runs/001/c1.md",
                            reads="/x/skills/plan-review/SKILL.md")],
        "compaction": [{"timestamp": T.format(5), "attachment": {
            "source": "compact", "sent": {"model": "opus"},
            "came": {"usage": {"input_tokens": 5, "output_tokens": 1}}}}],
    }
    failures: list[str] = []
    cases = 0
    for source, entries in lines.items():
        for index, entry in enumerate(entries):
            without = {**lines, source: entries[:index] + entries[index + 1:]}
            _sweep_logs(tmp_path / f"{source}-{index}-without", without)
            baseline = read(tmp_path / f"{source}-{index}-without")
            for path in _paths(entry):
                for new in WRONG:
                    case = f"{source}[{index}] {'.'.join(map(str, path))} = {new!r}"
                    cases += 1
                    folder = tmp_path / f"case-{cases}"
                    damaged = {**lines, source: [*entries[:index], _replaced(entry, path, new),
                                                 *entries[index + 1:]]}
                    _sweep_logs(folder, damaged)
                    try:
                        found = read(folder)
                        _summary.summarize(found)
                    except Exception as exc:
                        failures.append(f"{case}: raised {type(exc).__name__}: {exc}")
                        continue
                    if found.skipped.get("unreadable lines", 0) > baseline.skipped.get("unreadable lines", 0):
                        if entry.get("gitBranch") == "other" and path != ("gitBranch",):
                            failures.append(f"{case}: another branch's line counted against this one")
                        elif found.by_id != baseline.by_id:
                            failures.append(f"{case}: unreadable, but its records were kept")
                        continue
                    for record in found.by_id.values():
                        problem = _stored_badly(record)
                        if problem:
                            failures.append(f"{case}: stored {record['kind']} with {problem}")
                            break

    assert failures == []


def test_a_subagents_details_keep_only_text(tmp_path: Path) -> None:
    """A model named as a list was stored as the one requested, and counting
    the requested models then raised on this collection and every later one."""
    sub = b.write_subagent(tmp_path, "s1", "a1", [b.call(T.format(1), "r1")])
    sub.with_suffix(".meta.json").write_text(json.dumps({"model": ["x"], "description": "code review"}))
    b.write_session(tmp_path, "s1", [b.prompt(T.format(0))])

    found = read(tmp_path)
    _summary.summarize(found)

    assert [r["requested"] for r in found.by_id.values() if r["kind"] == "call"] == [None]


def test_a_forked_sessions_copy_of_a_prompt_or_a_write_is_counted_once(tmp_path: Path) -> None:
    """A fork copies the history into a new log, and a record named after the
    log file counted each copied prompt and report write again, so a fork
    doubled the waiting time before it."""
    history = [b.prompt(T.format(0)), b.call(T.format(1), "m1", writes="/s/testing-review.md"),
               b.prompt(T.format(3)), b.call(T.format(4), "m2")]
    b.write_session(tmp_path, "s1", history)
    b.write_session(tmp_path, "s2", [*history, b.prompt(T.format(6)), b.call(T.format(7), "m3")])

    found = read(tmp_path).by_id

    prompts = [r for (kind, _), r in found.items() if kind == "prompt"]
    assert len(prompts) == 3
    assert sum(p["wait_s"] or 0 for p in prompts) == 240
    assert len([r for (kind, _), r in found.items() if kind == "report-write"]) == 1
    # Each prompt stays with the session its turn's calls are credited to.
    calls = {(r["session"], r["turn"]) for (kind, _), r in found.items() if kind == "call"}
    assert {(p["session"], p["turn"]) for p in prompts} == calls


def test_a_log_that_cant_be_opened_leaves_the_others_read_and_the_total_partial(
        tmp_path: Path) -> None:
    """One log that vanished or couldn't be opened ended the whole collection,
    so the readable logs and every other source went unrecorded."""
    b.write_session(tmp_path, "s1", [b.call(T.format(1), "m1")])
    # A folder where a log is expected fails to open on every platform.
    (tmp_path / "s0.jsonl").mkdir()

    records = read(tmp_path)

    assert [key for key in records.by_id if key[0] == "call"] == [("call", "m1")]
    assert rec.usage_gap(records) == ("partial", "unreadable-logs")


@pytest.mark.parametrize("original, fork", [("s1", "s2"), ("s2", "s1")])
def test_a_compaction_copied_into_a_fork_counts_once_whichever_file_reads_first(
        original: str, fork: str, tmp_path: Path) -> None:
    """The fork's copy of the summary took its own session when its file sorted
    first, so it no longer matched the recorded compaction and counted twice."""
    history = [b.prompt(T.format(0)), b.call(T.format(1), "m1"), b.compact_summary(T.format(5))]
    b.write_session(tmp_path, original, history)
    b.write_session(tmp_path, fork, history)
    calls = tmp_path / original / "subagents" / "model-calls"
    calls.mkdir(parents=True)
    (calls / "x.record").write_text(json.dumps(
        {"timestamp": T.format(5), "attachment": {"source": "compact", "came": {"usage": {"input_tokens": 5}}}}) + "\n")

    compactions = [r for r in read(tmp_path).by_id.values() if r["kind"] == "compaction"]

    assert len(_summary._compactions(compactions)) == 1


@pytest.mark.parametrize("uuid", ["/private/example", "two words", "x" * 200])
def test_a_line_whose_id_could_carry_text_is_not_stored(uuid: str, tmp_path: Path) -> None:
    """FR-024: the records hold no path. A line's ID is stored as a record's
    identity, so it has to look like an ID."""
    line = b.prompt(T.format(0))
    line["uuid"] = uuid
    b.write_session(tmp_path, "s1", [line, b.call(T.format(1), "m1")])

    found = read(tmp_path)

    assert uuid not in json.dumps(list(found.by_id.values()))
    assert found.skipped["unreadable lines"] == 1


def test_a_continued_subagent_keeps_its_latest_final_context(tmp_path: Path) -> None:
    """A subagent that's sent another message reports its size again, and the
    first report was the one kept."""
    notices = []
    for minute, tokens in ((2, 1000), (4, 90000)):
        notice = b.task_notice(T.format(minute))
        notice["message"]["content"] = (f"<task-id>ab12</task-id><status>completed</status>"
                                        f"<subagent_tokens>{tokens}</subagent_tokens>")
        notices.append(notice)
    b.write_session(tmp_path, "s1", [b.prompt(T.format(0)), b.call(T.format(1), "m1"), *notices])

    [final] = [r for r in read(tmp_path).by_id.values() if r["kind"] == "final-context"]

    assert final["tokens"] == 90000


def _subagent_done(minute: int, tokens: int) -> dict:
    notice = b.task_notice(T.format(minute))
    notice["message"]["content"] = (f"<task-id>ab12</task-id><status>completed</status>"
                                    f"<subagent_tokens>{tokens}</subagent_tokens>")
    return notice


@pytest.mark.parametrize("original, fork", [("s1", "s2"), ("s2", "s1")])
def test_deleting_the_original_of_a_forked_log_changes_nothing_stored(
        original: str, fork: str, tmp_path: Path) -> None:
    """Once the original log was deleted, a collection laid the fork's copies
    over what was stored: a call and a prompt moved to the fork's session and
    turn, and a continued subagent's final context went back from 90000 to the
    20000 the fork had copied before it continued."""
    logs, path = tmp_path / "logs", tmp_path / "measurement-records.jsonl"

    def collect() -> None:
        stored = rec.read_records(path)
        rec.write_records(path, rec.merge(stored, *_claude.read_logs([(logs, False)], b.BRANCH)))

    history = [b.prompt(T.format(1)), b.call(T.format(2), "m1"), _subagent_done(3, 20000)]
    b.write_session(logs, fork, [b.prompt(T.format(0), text="earlier"), *history])
    b.write_session(logs, original, history)
    collect()
    b.write_session(logs, original, [*history, _subagent_done(5, 90000)])
    collect()
    before = path.read_text()

    (logs / f"{original}.jsonl").unlink()
    collect()

    assert path.read_text() == before
    [final] = [r for (kind, _), r in rec.read_records(path).by_id.items() if kind == "final-context"]
    assert final["tokens"] == 90000
