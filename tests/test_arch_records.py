"""Tests for `wfctl._arch` — parsing, link validation, supersession, projection."""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest import repo_of
from tests.test_arch_threat_codes import (
    item,
    marker_blockers,
    svg_text,
    threat_model,
    write_record,
    write_svg,
)
from wfctl.arch import _records as _arch
from wfctl.arch import _threat_codes


RECORD = """\
---
status: {status}
diagram: state
---

# A decision

## Boundary

```mermaid
flowchart LR
  A --> B
```

## Log

- 2026-03-14  accepted    — because
"""
# A drawing and a declared kind, so a test exercising an unrelated transition
# (a repeated status key, CRLF line endings, a multi-line note) is not also
# exercising #109's drawing gate by accident — every `RECORD.format(...)`
# below is a record `accept_blockers` would pass. The gate itself has its own
# fixtures in `test_arch_accept_drawing.py`.


def _write(root: Path, slug: str, body: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{slug}.md"
    path.write_text(body)
    return path


# --- parsing (T004) ---------------------------------------------------------


@pytest.mark.parametrize("status", ["proposed", "accepted", "superseded", "rejected", "retired"])
def test_each_status_in_the_closed_set_parses(tmp_path: Path, status: str) -> None:
    record = _arch.parse_record(_write(tmp_path, "a-decision", RECORD.format(status=status)))

    assert record.status == status
    assert record.slug == "a-decision"


def test_an_absent_status_is_excluded_not_accepted(tmp_path: Path) -> None:
    """The load-bearing default. A frontmatter scan usually defaults to the
    common case; this one defaults to the conservative case instead, because
    presenting an unreviewed decision as binding is the exact failure the status
    field exists to prevent."""
    path = _write(tmp_path, "no-status", "---\nsupersedes: other\n---\n\n# X\n")

    record = _arch.parse_record(path)

    assert record.status == ""
    assert not record.in_force


def test_a_commented_key_declares_nothing(tmp_path: Path) -> None:
    """A commented-out `status:` is a note about the key, not the key.

    Without this the scan reads `# status: accepted` as a status, so commenting a
    line out would be the one edit that cannot un-accept a record.
    """
    path = _write(tmp_path, "commented", "---\n# status: accepted\n---\n\n# X\n")

    record = _arch.parse_record(path)

    assert record.status == ""
    assert not record.in_force


def test_an_unrecognised_status_is_excluded(tmp_path: Path) -> None:
    """Anything outside the closed set is excluded (VR-001) — a typo'd `acepted`
    must not read as binding."""
    record = _arch.parse_record(_write(tmp_path, "typo", RECORD.format(status="acepted")))

    assert record.status == ""
    assert not record.in_force


def test_a_missing_frontmatter_delimiter_leaves_the_status_absent(tmp_path: Path) -> None:
    """A body that opens straight into prose has no frontmatter to scan — the
    keys below are content, not settings."""
    path = _write(tmp_path, "prose", "# A decision\n\nstatus: accepted\n")

    assert _arch.parse_record(path).status == ""


def test_frontmatter_ends_at_the_closing_delimiter(tmp_path: Path) -> None:
    """A `status:` line in the body is prose. Scanning the whole file would let
    a quoted example set the record's status."""
    path = _write(
        tmp_path, "quotes-a-status",
        "---\nstatus: proposed\n---\n\n# X\n\nCompare with `status: accepted`.\n",
    )

    assert _arch.parse_record(path).status == "proposed"


def test_supersedes_is_extracted_and_quotes_are_stripped(tmp_path: Path) -> None:
    path = _write(
        tmp_path, "successor",
        '---\nstatus: accepted\nsupersedes: "predecessor"\n---\n\n# X\n',
    )

    record = _arch.parse_record(path)

    assert record.supersedes == "predecessor"
    assert record.in_force


def test_supersedes_is_empty_when_absent(tmp_path: Path) -> None:
    record = _arch.parse_record(_write(tmp_path, "first", RECORD.format(status="accepted")))

    assert record.supersedes == ""


def test_the_slug_is_the_filename_without_extension(tmp_path: Path) -> None:
    """Identity, and what inbound `supersedes` values name — which is why a
    record is never renamed."""
    record = _arch.parse_record(_write(tmp_path, "wfctl-runs-the-check", RECORD.format(status="accepted")))

    assert record.slug == "wfctl-runs-the-check"


def test_an_unreadable_record_parses_as_excluded_rather_than_raising(tmp_path: Path) -> None:
    """One undecodable file must not take down a whole-root read — the record set
    is a directory anyone can drop a file into."""
    path = tmp_path / "binary.md"
    tmp_path.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xfe\x00not utf-8")

    record = _arch.parse_record(path)

    assert record.status == ""
    assert not record.in_force


def test_an_unterminated_frontmatter_reads_and_edits_consistently(tmp_path: Path) -> None:
    """A missing final `---` must not mean two different things to two readers.
    The parser scanned to end of file and reported a status; `supersede` used a
    separate scan that treated the block as absent and refused. One record, read
    as accepted and un-editable — so sharing the boundary settled it: if the
    status is readable, it is changeable."""
    path = _write(tmp_path, "unterminated", "---\nstatus: accepted\n\n# X\n\n## Log\n\n- 2026-01-01  accepted  — a\n")

    assert _arch.parse_record(path).status == "accepted"

    _arch.supersede(_arch.parse_record(path), "2026-08-11", "reason")

    assert _arch.parse_record(path).status == "superseded"


# --- link validation (T006) -------------------------------------------------


def _levels(findings: list[_arch.Finding]) -> set[tuple[str, str]]:
    return {(f.level, f.slug) for f in findings}


def test_a_clean_set_produces_no_findings(tmp_path: Path) -> None:
    _write(tmp_path, "old", RECORD.format(status="superseded"))
    _write(tmp_path, "new", "---\nstatus: accepted\nsupersedes: old\n---\n\n# X\n")

    assert _arch.validate(_arch.load_records(tmp_path)) == []


def test_a_dangling_supersedes_is_an_error(tmp_path: Path) -> None:
    """VR-003. The reason a predecessor fell is what the value points at, so a
    value naming nothing leaves the record unreadable — not merely untidy."""
    _write(tmp_path, "new", "---\nstatus: accepted\nsupersedes: never-existed\n---\n\n# X\n")

    findings = _arch.validate(_arch.load_records(tmp_path))

    assert _levels(findings) == {("error", "new")}
    assert "never-existed" in findings[0].message


def test_a_superseded_record_with_no_successor_is_a_warning(tmp_path: Path) -> None:
    """VR-002. A warning, not an error: the usual cause is a successor sitting on
    an unmerged branch, which is true of every record while it is under review."""
    _write(tmp_path, "orphan", RECORD.format(status="superseded"))

    findings = _arch.validate(_arch.load_records(tmp_path))

    assert _levels(findings) == {("warning", "orphan")}


def test_two_records_superseding_the_same_target_is_an_error(tmp_path: Path) -> None:
    """VR-004, the split-supersession edge case: one decision replaced twice,
    independently. No rule picks a winner, so it must reach a human rather than
    resolve itself by directory order."""
    _write(tmp_path, "old", RECORD.format(status="superseded"))
    _write(tmp_path, "branch-a", "---\nstatus: accepted\nsupersedes: old\n---\n\n# A\n")
    _write(tmp_path, "branch-b", "---\nstatus: accepted\nsupersedes: old\n---\n\n# B\n")

    findings = _arch.validate(_arch.load_records(tmp_path))

    assert _levels(findings) == {("error", "old")}
    assert "branch-a" in findings[0].message and "branch-b" in findings[0].message


def _successor(supersedes: str, status: str = "accepted") -> str:
    return f"---\nstatus: {status}\nsupersedes: {supersedes}\n---\n\n# X\n"


def _still_accepted(findings: list[_arch.Finding]) -> list[tuple[str, str]]:
    return [
        (f.slug, f.message) for f in findings
        if "set its status to superseded" in f.message
    ]


def test_an_accepted_record_an_accepted_record_supersedes_is_a_warning(tmp_path: Path) -> None:
    """#978. A revision accepted before `accept` marked its predecessor
    superseded, or a status edited by hand, leaves both records accepted.
    `arch context` then prints both as binding, and nothing said so. The
    warning prints the edit `accept` would have made, and names the maintainer,
    since `accept-supersedes-predecessor.md` says an agent shouldn't change an
    accepted record's status with nobody approving it."""
    _write(tmp_path, "old", RECORD.format(status="accepted"))
    _write(tmp_path, "new", _successor("old"))

    findings = _arch.validate(_arch.load_records(tmp_path))

    assert _still_accepted(findings) == [(
        "old",
        "is accepted, but the accepted record new supersedes it — ask the maintainer "
        "to set its status to superseded and add this line to its Log: "
        "- YYYY-MM-DD  superseded  — by new",
    )]
    assert [f.level for f in findings if "set its status to superseded" in f.message] == ["warning"]


def test_each_link_of_an_accepted_chain_gets_its_own_warning(tmp_path: Path) -> None:
    """#978. Each record names one predecessor, so each pair is one edit. A
    record two steps back is named only by the middle one, and gets the warning
    naming the middle one, not the newest."""
    _write(tmp_path, "first", RECORD.format(status="accepted"))
    _write(tmp_path, "second", _successor("first"))
    _write(tmp_path, "third", _successor("second"))

    pairs = dict(_still_accepted(_arch.validate(_arch.load_records(tmp_path))))

    assert sorted(pairs) == ["first", "second"]
    assert "the accepted record second supersedes it" in pairs["first"]
    assert "the accepted record third supersedes it" in pairs["second"]


@pytest.mark.parametrize("status", ["proposed", "rejected", "superseded", "retired"])
def test_a_successor_that_is_not_accepted_raises_no_pair_warning(
    tmp_path: Path, status: str
) -> None:
    """Only an accepted successor counts, and each pair is checked on its own,
    as the user chose for #978. The `superseded` case means a chain whose middle
    record was marked superseded leaves the first record unreported. The PR
    lists that case for the maintainer."""
    _write(tmp_path, "old", RECORD.format(status="accepted"))
    _write(tmp_path, "new", _successor("old", status=status))

    assert _still_accepted(_arch.validate(_arch.load_records(tmp_path))) == []


def test_a_record_that_supersedes_itself_raises_no_pair_warning(tmp_path: Path) -> None:
    """The `supersedes itself` error already reports the typo, and telling the
    record to mark itself superseded would retire the only copy of the decision."""
    _write(tmp_path, "loop", _successor("loop"))

    assert _still_accepted(_arch.validate(_arch.load_records(tmp_path))) == []


def test_arch_context_keeps_both_records_of_an_accepted_pair(tmp_path: Path) -> None:
    """#978 kept the listing as it is. Hiding the older record while its file
    says `accepted` is the option `accept-supersedes-predecessor.md` turned
    down, since every other reader of the file would still see two decisions."""
    _write(tmp_path, "old", RECORD.format(status="accepted"))
    _write(tmp_path, "new", _successor("old"))

    assert [r.slug for r in _arch.in_force(_arch.load_records(tmp_path))] == ["new", "old"]


# --- supersession (T008) ----------------------------------------------------


ACCEPTED = """\
---
status: accepted
supersedes: ancestor
---

# wfctl runs the verification, not the agent

## Context

Completion was accepted from a file the agent wrote.

## Decision

wfctl runs the verification command and records the result.

## Log

- 2026-03-14  accepted    — self-report is cheap, start there
"""


def test_supersession_changes_only_the_status_and_appends_one_log_line(tmp_path: Path) -> None:
    """VR-005. The body is the decision as it was agreed — git holds the edit
    history, the file holds only what git cannot answer. Rewriting it would
    destroy the predecessor the successor points at."""
    path = _write(tmp_path, "wfctl-runs-the-check", ACCEPTED)
    before = path.read_text()

    _arch.supersede(_arch.parse_record(path), "2026-08-11", "unfalsifiable")

    # Compared as raw text, not `splitlines()`: that drops line endings and
    # trailing-newline state, so the assertion passed on files this function was
    # corrupting in exactly those two ways.
    expected = (
        before.replace("status: accepted", "status: superseded", 1)
        + "- 2026-08-11  superseded  — unfalsifiable\n"
    )
    assert path.read_text() == expected


def test_supersession_appends_inside_the_log_section(tmp_path: Path) -> None:
    """`Log` is last by convention, not by rule. Appending at end of file would
    file the transition under whatever heading happens to follow."""
    path = _write(tmp_path, "r", ACCEPTED + "\n## Consequences\n\nThe result binds to a sha.\n")

    _arch.supersede(_arch.parse_record(path), "2026-08-11", "unfalsifiable")

    lines = path.read_text().splitlines()
    log, consequences = lines.index("## Log"), lines.index("## Consequences")
    entry = lines.index("- 2026-08-11  superseded  — unfalsifiable")
    assert log < entry < consequences
    assert lines[-1] == "The result binds to a sha."


def test_supersession_refuses_a_record_with_no_log_section(tmp_path: Path) -> None:
    """A status change with nowhere to record it is the silent edit this
    function exists to prevent — better to refuse than to invent a section."""
    path = _write(tmp_path, "no-log", "---\nstatus: accepted\n---\n\n# X\n")

    with pytest.raises(ValueError, match="Log"):
        _arch.supersede(_arch.parse_record(path), "2026-08-11", "reason")

    assert "status: accepted" in path.read_text(), "a refusal writes nothing"


def test_supersession_refuses_frontmatter_with_no_status_line(tmp_path: Path) -> None:
    """Caught in review: the scan used to stop at the closing delimiter and fall
    through without raising, so the Log line was appended to a record whose
    status never changed — the record then claimed a transition it never made."""
    path = _write(tmp_path, "no-status", "---\nsupersedes: x\n---\n\n# X\n\n## Log\n\n- 2026-01-01  proposed  — a\n")
    before = path.read_text()

    with pytest.raises(ValueError, match="status"):
        _arch.supersede(_arch.parse_record(path), "2026-08-11", "reason")

    assert path.read_text() == before, "a refusal writes nothing"


def test_a_status_line_in_the_body_is_not_the_one_changed(tmp_path: Path) -> None:
    """The scan stops at the closing delimiter. Without that, a record quoting
    frontmatter in its prose gets its example edited and its status left live."""
    path = _write(
        tmp_path, "quotes",
        "---\nstatus: accepted\n---\n\n# X\n\n## Log\n\nstatus: accepted\n",
    )

    _arch.supersede(_arch.parse_record(path), "2026-08-11", "reason")

    lines = path.read_text().splitlines()
    assert lines[1] == "status: superseded"
    assert lines[-2] == "status: accepted", "the body's copy is prose, not a setting"


# --- projection (T010, T011) ------------------------------------------------


def test_only_accepted_is_in_force(tmp_path: Path) -> None:
    """One record per status. `superseded` and `retired` both once governed the
    work; reading either as live is the confusion `status` exists to prevent."""
    for status in ("proposed", "accepted", "superseded", "rejected", "retired"):
        _write(tmp_path, status, RECORD.format(status=status))
    _write(tmp_path, "predecessor", RECORD.format(status="accepted"))
    _write(tmp_path, "successor", "---\nstatus: accepted\nsupersedes: superseded\n---\n\n# X\n")

    projected = {r.slug for r in _arch.in_force(_arch.load_records(tmp_path))}

    assert projected == {"accepted", "predecessor", "successor"}


def test_an_empty_root_projects_an_empty_set(tmp_path: Path) -> None:
    """Not an error: every repo has no records until it writes its first one.
    A root that does not exist yet is the same state."""
    assert _arch.in_force(_arch.load_records(tmp_path)) == []
    assert _arch.load_records(tmp_path / "never-created") == []


def test_an_unparseable_record_is_excluded_and_counted_not_dropped(tmp_path: Path) -> None:
    """Silently vanishing from the contract reads as a decision nobody made —
    the count is what lets the reader tell 'excluded' from 'never written'."""
    _write(tmp_path, "good", RECORD.format(status="accepted"))
    _write(tmp_path, "draft-notes", "# just some notes\n")

    records = _arch.load_records(tmp_path)

    assert [r.slug for r in _arch.in_force(records)] == ["good"]
    assert _arch.excluded_by_status(records) == {"": 1}
    assert [r.slug for r in records if not r.status] == ["draft-notes"], "named, not dropped"


def test_the_excluded_are_counted_by_status(tmp_path: Path) -> None:
    _write(tmp_path, "a", RECORD.format(status="accepted"))
    _write(tmp_path, "b", RECORD.format(status="superseded"))
    _write(tmp_path, "c", RECORD.format(status="superseded"))
    _write(tmp_path, "d", RECORD.format(status="retired"))

    assert _arch.excluded_by_status(_arch.load_records(tmp_path)) == {
        "superseded": 2, "retired": 1,
    }


def test_projection_ordering_is_stable_across_runs(tmp_path: Path) -> None:
    """Ordered by slug, not by directory order, which no filesystem guarantees.
    Unstable output turns every `arch context` into a diff against itself."""
    for slug in ("zulu", "alpha", "mike", "bravo"):
        _write(tmp_path, slug, RECORD.format(status="accepted"))

    slugs = [r.slug for r in _arch.in_force(_arch.load_records(tmp_path))]

    assert slugs == ["alpha", "bravo", "mike", "zulu"]
    assert slugs == [r.slug for r in _arch.in_force(_arch.load_records(tmp_path))]


# --- write-path defects found in review -------------------------------------


def test_a_file_with_no_trailing_newline_keeps_its_entries_apart(tmp_path: Path) -> None:
    """Caught in review: `splitlines(keepends=True)` leaves the last element
    unterminated, so joining welded the new entry onto the previous one — two
    transitions on one line and the predecessor's entry destroyed, in a file
    nothing can reconstruct. Editors and heredocs produce such files routinely."""
    path = _write(tmp_path, "no-eof-newline", ACCEPTED.rstrip("\n"))

    _arch.supersede(_arch.parse_record(path), "2026-08-11", "reason")

    lines = path.read_text().splitlines()
    assert lines[-2] == "- 2026-03-14  accepted    — self-report is cheap, start there"
    assert lines[-1] == "- 2026-08-11  superseded  — reason"


def test_a_repeated_status_key_is_changed_where_the_parser_reads_it(tmp_path: Path) -> None:
    """Caught in review: the parser takes the last of a repeated key and the
    edit changed the first, so the log recorded a transition the record never
    made — silently, and by a route the no-status refusal does not cover."""
    path = _write(
        tmp_path, "twice",
        "---\nstatus: proposed\nstatus: accepted\n---\n\n# X\n\n## Log\n\n- x\n",
    )
    assert _arch.parse_record(path).status == "accepted"

    _arch.supersede(_arch.parse_record(path), "2026-08-11", "reason")

    assert _arch.parse_record(path).status == "superseded"


def test_a_fenced_log_heading_does_not_capture_the_entry(tmp_path: Path) -> None:
    """Caught in review: a record documenting the record format contains a
    fenced `## Log`, and matching it wrote the transition into the body — losing
    the transition and editing an accepted record, which VR-005 forbids."""
    path = _write(
        tmp_path, "documents-the-format",
        "---\nstatus: accepted\n---\n\n# X\n\n## Decision\n\n```markdown\n"
        "## Log\n\n- 2020-01-01  accepted  — example\n```\n\n## Log\n\n- 2026-01-01  accepted  — real\n",
    )

    _arch.supersede(_arch.parse_record(path), "2026-08-11", "reason")

    lines = path.read_text().splitlines()
    entry = lines.index("- 2026-08-11  superseded  — reason")
    assert entry > lines.index("```"), "must land in the real Log, not the fenced example"
    assert lines[entry - 1] == "- 2026-01-01  accepted  — real"


def test_a_crlf_record_keeps_its_line_endings(tmp_path: Path) -> None:
    """Caught in review: `read_text` translates CRLF to LF, so the round-trip
    rewrote every line in the file — a whole-body diff from a function whose
    contract is one field and one appended line."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "crlf.md"
    path.write_bytes(ACCEPTED.replace("\n", "\r\n").encode())

    _arch.supersede(_arch.parse_record(path), "2026-08-11", "reason")

    raw = path.read_bytes()
    assert b"\r\n" in raw
    assert raw.count(b"\n") == raw.count(b"\r\n"), "no line was converted to bare LF"
    assert raw.endswith(b"- 2026-08-11  superseded  \xe2\x80\x94 reason\r\n")


def test_a_spaced_status_key_is_both_readable_and_editable(tmp_path: Path) -> None:
    """Caught in review: `status : accepted` parsed as in force but the edit
    matched on the `"status:"` prefix and missed it, leaving one record readable
    and un-supersedable at the same time."""
    path = _write(
        tmp_path, "spaced", "---\nstatus : accepted\n---\n\n# X\n\n## Log\n\n- x\n"
    )
    assert _arch.parse_record(path).in_force

    _arch.supersede(_arch.parse_record(path), "2026-08-11", "reason")

    assert _arch.parse_record(path).status == "superseded"


def test_a_record_that_supersedes_itself_is_an_error(tmp_path: Path) -> None:
    """Caught in review: a self-reference satisfied VR-003 and made the record
    its own successor, silencing the VR-002 orphan warning — so a one-character
    typo suppressed the finding that exists to catch it."""
    _write(tmp_path, "solo", "---\nstatus: superseded\nsupersedes: solo\n---\n\n# X\n")

    findings = _arch.validate(_arch.load_records(tmp_path))

    # Both, and both true: the self-reference is the error, and the record is
    # still a superseded one with no real successor once the typo is fixed.
    assert _levels(findings) == {("error", "solo"), ("warning", "solo")}
    assert "itself" in findings[0].message


def test_projection_orders_by_slug_not_by_filename(tmp_path: Path) -> None:
    """`data-model.md` says ordering is by slug. Sorting the filenames puts
    `layer-model` first, because `-` sorts before `.` — stable, so the ordering
    test still passed, but not what the contract promises."""
    for slug in ("layerz", "layer-model", "layer"):
        _write(tmp_path, slug, RECORD.format(status="accepted"))

    slugs = [r.slug for r in _arch.in_force(_arch.load_records(tmp_path))]

    assert slugs == ["layer", "layer-model", "layerz"]


def test_load_records_ignores_subdirectories(tmp_path: Path) -> None:
    """An older wfctl's `arch none` files its declaration one level down, and
    that file is still on disk in repos that ran it. A declaration has no
    `status`, so a recursive glob would surface every one of them as a record
    that cannot be read. `rglob` here is a one-word edit away.
    """
    root = tmp_path / "architecture"
    (root / "declarations").mkdir(parents=True)
    (root / "layer-model.md").write_text("---\nstatus: accepted\n---\n\n# x\n")
    (root / "declarations" / "some-branch.md").write_text("---\nbranch: x\n---\n\n# no\n")

    assert [r.slug for r in _arch.load_records(root)] == ["layer-model"]


def test_an_accepted_record_under_design_does_not_join_the_binding_set(
    tmp_path: Path,
) -> None:
    """The test above files a subdirectory record with no `status`, which `rglob`
    would surface only as excluded — visible, but harmless. This one files
    `accepted`, the one word the binding set does admit. A Level-3 record carries
    `approved`, so an `accepted` file under `design/` is misplaced or malformed —
    and a recursive loader would bind it anyway, promoting a feature-local design
    choice into the architecture policy `arch context` puts in front of the agent.
    Both tests guard one glob; only this one describes what a widened glob would
    actually let through."""
    _write(tmp_path, "binding", RECORD.format(status="accepted"))
    _write(tmp_path / "design", "122-feature-local", RECORD.format(status="accepted"))

    assert [r.slug for r in _arch.load_records(tmp_path)] == ["binding"]


def test_a_fenced_decision_heading_is_not_the_decision(tmp_path: Path) -> None:
    """The `_log_bounds` failure one heading over: a record documenting the
    record format carries a fenced `## Decision` example, and projecting it
    would put template text into the contract agents read as binding."""
    root = tmp_path / "architecture"
    root.mkdir(parents=True)
    path = root / "record-format.md"
    path.write_text(
        "---\nstatus: accepted\n---\n\n# How records are written\n\n"
        "```markdown\n## Decision\n\n<what was decided>\n```\n\n"
        "## Decision\n\nRecords are MADR-simple with an added ownership field.\n"
    )

    text = _arch.decision_text(_arch.parse_record(path))

    assert text == "Records are MADR-simple with an added ownership field."


# --- the dangling colon (#226) ----------------------------------------------


def test_a_decision_ending_in_a_colon_carries_the_block_it_points_at(tmp_path: Path) -> None:
    """A projected decision that ends in `:` promises content, and before #226
    the promise went unkept: `knowledge-placement` announced a scope mapping and
    printed none of it. The colon is the whole signal — see the sibling test for
    why a following block alone is not."""
    path = _write(tmp_path, "carries", RECORD.format(status="accepted") + (
        "\n## Decision\n\nThe agent is taken from the environment:\n\n"
        "```\n${WFCTL_AGENT:+--agent \"$WFCTL_AGENT\"}\n```\n\nAnd then prose.\n"
    ))

    text = _arch.decision_text(_arch.parse_record(path))

    assert text == (
        "The agent is taken from the environment:\n\n"
        "```\n${WFCTL_AGENT:+--agent \"$WFCTL_AGENT\"}\n```"
    )


def test_a_decision_that_stands_on_its_own_leaves_the_block_below_it(tmp_path: Path) -> None:
    """`layer-model` opens with a self-contained constraint and follows it with a
    four-row table. It projects correctly today, which is why "first paragraph
    followed by a block" is the wrong signal and the colon is the right one — the
    heuristic would have a false positive on the day it shipped."""
    path = _write(tmp_path, "stands", RECORD.format(status="accepted") + (
        "\n## Decision\n\nEvery dotted directory at the repo root is generated.\n\n"
        "| Path | Owner |\n| --- | --- |\n| `.agents/` | the installer |\n"
    ))

    assert _arch.decision_text(_arch.parse_record(path)) == (
        "Every dotted directory at the repo root is generated."
    )


def test_a_colon_pointing_at_prose_carries_nothing(tmp_path: Path) -> None:
    """The colon check would be untriggerable if any following block counted.
    Stripping `knowledge-placement`'s drawing left its next paragraph one line
    below the colon, an earlier draft carried that, and the corpus check went
    green over a record whose mapping was gone. A colon followed by a sentence
    is one sentence continued; only a drawing or a table is content the
    paragraph could not hold."""
    path = _write(tmp_path, "prose", RECORD.format(status="accepted") + (
        "\n## Decision\n\nPlacement is decided by what is constrained:\n\n"
        "The exception is ownership.\n"
    ))

    assert _arch.decision_text(_arch.parse_record(path)) == (
        "Placement is decided by what is constrained:"
    )


def test_a_decision_ending_in_a_colon_carries_a_table_too(tmp_path: Path) -> None:
    """Fences and tables are the two shapes a record uses for content a sentence
    cannot hold — `no-hardcoded-agent` has both. A fence-only rule would leave a
    future record's table dangling, and the corpus check would report it as a
    defect in the record rather than the gap here that it is."""
    path = _write(tmp_path, "tabled", RECORD.format(status="accepted") + (
        "\n## Decision\n\nThe agent key is filled only from a real choice:\n\n"
        "| Known | Written |\n| --- | --- |\n| `--agent` passed | that agent |\n"
        "\nCommented out is the fallback.\n"
    ))

    assert _arch.decision_text(_arch.parse_record(path)) == (
        "The agent key is filled only from a real choice:\n\n"
        "| Known | Written |\n| --- | --- |\n| `--agent` passed | that agent |"
    )


def test_a_decision_ending_in_a_colon_carries_a_list(tmp_path: Path) -> None:
    """The third shape a colon points at, and the one with no corpus instance.
    Without the branch a record writing `three parts:` over a numbered list is
    well-formed markdown that turns the corpus check red, and its author's only
    remedy is to reword prose for the tool — what #226 rejected option (d)
    for."""
    path = _write(tmp_path, "listed", RECORD.format(status="accepted") + (
        "\n## Decision\n\nThe rule has two parts:\n\n1. members\n2. modules\n"
    ))

    assert _arch.decision_text(_arch.parse_record(path)) == (
        "The rule has two parts:\n\n1. members\n2. modules"
    )


def test_a_four_backtick_fence_keeps_its_delimiter_and_its_nested_fence(
    tmp_path: Path,
) -> None:
    """`_pointed_at` is the first place a fence delimiter becomes *output* rather
    than scanner state, so `_unfenced`'s three-character shorthand stops being
    harmless here: it closed a ```` opener with ```, projecting a malformed pair,
    and a nested ``` ended the block early and dropped everything under it — the
    shape a record documenting fenced markdown would use."""
    path = _write(tmp_path, "nested", RECORD.format(status="accepted") + (
        "\n## Decision\n\nWritten like so:\n\n````\n```\ninner\n```\n````\n"
    ))

    assert _arch.decision_text(_arch.parse_record(path)) == (
        "Written like so:\n\n````\n```\ninner\n```\n````"
    )


def test_an_unclosed_fence_carries_nothing_rather_than_the_rest_of_the_record(
    tmp_path: Path,
) -> None:
    """One missing backtick used to project `## Considered` and `## Log` as the
    decision — the whole-section outcome `decision_text` rejects option (c) for,
    reachable from a typo and caught by nothing, since the projected text then
    ended in a fence rather than a colon. Carrying nothing leaves the colon
    dangling, which the corpus check does see."""
    path = _write(tmp_path, "unclosed", RECORD.format(status="accepted") + (
        "\n## Decision\n\nLike so:\n\n```\na -> b\n\n## Considered\n\n- lots\n"
    ))

    assert _arch.decision_text(_arch.parse_record(path)) == "Like so:"


def test_no_in_force_record_projects_a_decision_ending_in_a_colon() -> None:
    """The half of #226's rule that is checkable at all. `arch context` is the one
    channel a decision reaches a session through before the mistake rather than
    after, and a record that projects a colon there has told the reader something
    follows when nothing does.

    Deliberately not checked, and not a gap to close later: a record that buries
    its decision below a *grammatical* first paragraph — `install-modes` names
    three modes and never says which three, `vendor-upstream-skills` projects a
    terminology note above the rule. Nothing in the artifact distinguishes those
    from a record whose lead sentence genuinely is the decision, and
    `a-rule-is-expressed-as-a-check` decides that case: a rule whose violation is
    invisible in what the work already produces stays prose."""
    root = Path(__file__).resolve().parent.parent / "docs" / "architecture"
    in_force = _arch.in_force(_arch.load_records(root))

    # `load_records` returns [] for a directory that is not there, so without
    # this the assertion below passes hardest when it is reading nothing at all.
    assert in_force, f"no accepted records loaded from {root}"
    # The other half of the same problem: `dangling == []` is equally satisfied
    # by a `decision_text` that returns "" for every record. One record's
    # carried block, asserted positively, is what separates the two.
    projected = {r.slug: _arch.decision_text(r) for r in in_force}
    assert "→ docs/architecture/" in projected["knowledge-placement"]

    dangling = [slug for slug, text in projected.items() if text.endswith(":")]

    assert dangling == [], (
        f"{dangling} project a decision ending in ':' with nothing below it. "
        "A colon in a Decision's lead paragraph has to point at a fence, a "
        "table or a list — see `_arch._pointed_at` for what is carried."
    )


def test_a_mismatched_closer_leaves_the_fence_open_and_hides_the_log(tmp_path: Path) -> None:
    """CommonMark's closing rule reaches records, and it can hide a `## Log`.

    The old prefix match let a bare ``` close a ````-fence, so the heading below
    one was found and appended to. It no longer is — the fence stays open to the
    end of the file and every heading after it is inside an example. Refusing is
    the right failure: appending to a heading that is part of a quoted example
    edits an accepted record's body, which VR-005 forbids.
    """
    body = (
        "---\nstatus: accepted\n---\n\n# r\n\n## Decision\n\nx.\n\n"
        "````\n```\n\n## Log\n\n- 2026-03-14  accepted    — x\n"
    )
    path = _write(tmp_path, "r", body)
    with pytest.raises(ValueError, match="no '## Log' section"):
        _arch.supersede(_arch.parse_record(path), "2026-09-07", "mismatched closer")


# --- acceptance (#321) ------------------------------------------------------


def test_accepting_a_proposed_record_changes_the_status_and_appends_one_log_line(
    tmp_path: Path,
) -> None:
    """VR-005 in the direction promotion takes it.

    `supersede` has protected the body since #69 and `accept` writes the status
    that *makes* a body immutable — so a promotion that edited anything else
    would be the one transition able to change a decision on its way to becoming
    binding.
    """
    path = _write(tmp_path, "a-decision", RECORD.format(status="proposed"))
    before = path.read_text().splitlines()

    _arch.accept(_arch.parse_record(path), "2026-09-10", "agreed on #321")

    after = path.read_text().splitlines()
    assert after[1] == "status: accepted"
    assert after[-1] == "- 2026-09-10  accepted    — agreed on #321"
    # Every line but the status and the new last one, unchanged and in order.
    assert after[:1] + after[2:-1] == before[:1] + before[2:]


def test_the_log_column_matches_what_supersede_already_writes(tmp_path: Path) -> None:
    """The padding was two literal spaces before `_set_status` named a width.

    A constant that reproduced the old output for `accepted` and not for
    `superseded` would realign every future supersession against the entries
    above it, in a file whose whole readability is the column.
    """
    path = _write(tmp_path, "a-decision", RECORD.format(status="accepted"))
    _arch.supersede(_arch.parse_record(path), "2026-09-10", "replaced")

    assert path.read_text().splitlines()[-1] == "- 2026-09-10  superseded  — replaced"


def test_accepting_a_crlf_record_keeps_its_line_endings(tmp_path: Path) -> None:
    """The hazard a copied mutation body loses first.

    `read_text` translates CRLF to LF, so a promotion that reached for it would
    rewrite every line of the record and call it a status change. Caught here
    rather than in review because the diff of such a change looks like a
    whole-file reformat, which reviewers skim.
    """
    path = tmp_path / "a-decision.md"
    path.write_bytes(RECORD.format(status="proposed").replace("\n", "\r\n").encode())

    _arch.accept(_arch.parse_record(path), "2026-09-10", "agreed on #321")

    raw = path.read_bytes()
    assert b"status: accepted\r\n" in raw
    assert raw.endswith("- 2026-09-10  accepted    — agreed on #321\r\n".encode())
    assert b"\n" not in raw.replace(b"\r\n", b"")


def test_accepting_changes_the_status_line_the_parser_reads(tmp_path: Path) -> None:
    """A repeated key is why the scan runs backwards.

    `_frontmatter` takes the last `status:`, so changing the first would leave a
    record logging a promotion and still parsing as proposed — accepted in its
    own history and withheld from the projection, with nothing to say why.
    """
    path = _write(
        tmp_path,
        "a-decision",
        "---\nstatus: retired\nstatus: proposed\ndiagram: state\n---\n\n# A decision\n\n"
        "## Boundary\n\n```mermaid\nflowchart LR\n  A --> B\n```\n\n"
        "## Log\n\n- 2026-03-14  proposed    — x\n",
    )

    _arch.accept(_arch.parse_record(path), "2026-09-10", "agreed on #321")

    lines = path.read_text().splitlines()
    assert lines[1] == "status: retired"
    assert lines[2] == "status: accepted"
    assert _arch.parse_record(path).status == "accepted"


def test_accepting_a_record_with_no_log_section_writes_nothing(tmp_path: Path) -> None:
    """The log is where a transition becomes visible.

    Changing a status with nowhere to record it is the silent edit both
    transitions exist to prevent, so the refusal has to leave the file alone
    rather than flip the key and report the missing section afterwards.
    """
    path = _write(tmp_path, "a-decision", "---\nstatus: proposed\n---\n\n# A decision\n")
    before = path.read_text()

    with pytest.raises(ValueError, match="no '## Log' section"):
        _arch.accept(_arch.parse_record(path), "2026-09-10", "agreed on #321")

    assert path.read_text() == before


def test_accepting_a_record_with_no_status_key_writes_nothing(tmp_path: Path) -> None:
    """Frontmatter without a `status:` line has nothing to change.

    Refused by `accept`'s own guard rather than by `_set_status`, which is why the
    exception carries "" and not "no status line to change": an absent key parses
    to the same empty status an unrecognised one does, so both reach the reader as
    "fix the frontmatter" — the action that is in fact the same for either.
    `supersede` on this file still raises `_set_status`'s message, because it has
    no guard in front of it. Two messages for one file, and each is the accurate
    one for the transition that produced it.
    """
    path = _write(tmp_path, "a-decision", "---\ntitle: x\n---\n\n# A\n\n## Log\n\n- 2026-03-14  proposed    — x\n")
    before = path.read_text()

    with pytest.raises(ValueError) as caught:
        _arch.accept(_arch.parse_record(path), "2026-09-10", "agreed on #321")

    assert str(caught.value) == ""
    assert path.read_text() == before

    with pytest.raises(ValueError, match="no status line to change"):
        _arch.supersede(_arch.parse_record(path), "2026-09-10", "x")

    assert path.read_text() == before


def test_accepting_an_already_accepted_record_appends_no_second_log_line(
    tmp_path: Path,
) -> None:
    """The lie this guard exists to stop.

    A second `accepted` entry asserts a second agreement that never happened, in
    the one field the whole transition exists to make trustworthy — and unlike a
    wrong citation it needs nobody to write anything false, only to run the
    command twice.
    """
    path = _write(tmp_path, "a-decision", RECORD.format(status="accepted"))
    before = path.read_text()

    with pytest.raises(ValueError):
        _arch.accept(_arch.parse_record(path), "2026-09-10", "agreed again")

    assert path.read_text() == before


@pytest.mark.parametrize("status", ["superseded", "rejected", "retired"])
def test_an_ended_record_is_not_reopened_by_accepting_it(tmp_path: Path, status: str) -> None:
    """A decision binding again is a new record.

    Flipping an ended record back to accepted would strand every `supersedes:`
    pointing at it — two records in force claiming the same ground, with the
    successor's own frontmatter saying one of them should not be.
    """
    path = _write(tmp_path, "a-decision", RECORD.format(status=status))
    before = path.read_text()

    with pytest.raises(ValueError, match=status):
        _arch.accept(_arch.parse_record(path), "2026-09-10", "agreed on #321")

    assert path.read_text() == before


def test_a_record_with_an_unreadable_status_is_refused_not_overwritten(
    tmp_path: Path,
) -> None:
    """An unparseable status is a question, not an absence.

    `parse_record` reports it as "" so the projection can exclude it; accepting
    on that basis would overwrite whatever the author actually wrote, which is
    the one thing nobody can recover from the file afterwards.
    """
    path = _write(tmp_path, "a-decision", RECORD.format(status="banana"))
    before = path.read_text()

    with pytest.raises(ValueError):
        _arch.accept(_arch.parse_record(path), "2026-09-10", "agreed on #321")

    assert path.read_text() == before


def test_the_refused_status_travels_out_on_the_exception(tmp_path: Path) -> None:
    """Three refusals need one read of the record, not three.

    The console distinguishes already-accepted from ended from unreadable, and
    re-parsing the file to find out which would let the message describe a
    different state than the one the guard refused.
    """
    path = _write(tmp_path, "a-decision", RECORD.format(status="superseded"))

    with pytest.raises(ValueError) as caught:
        _arch.accept(_arch.parse_record(path), "2026-09-10", "x")

    assert str(caught.value) == "superseded"


def test_accepted_on_reads_the_last_acceptance_the_log_carries(tmp_path: Path) -> None:
    """A log is appended to, so the last entry is the current one.

    Same rule as `_frontmatter`'s for a repeated key, and it matters here because
    a record superseded and later accepted again by hand carries two.
    """
    path = _write(
        tmp_path,
        "a-decision",
        "---\nstatus: accepted\n---\n\n# A\n\n## Log\n\n"
        "- 2026-01-01  accepted    — first\n"
        "- 2026-02-02  superseded  — replaced\n"
        "- 2026-03-03  accepted    — again\n",
    )

    assert _arch.accepted_on(_arch.parse_record(path)) == "2026-03-03"


def test_accepted_on_is_empty_when_the_log_records_no_acceptance(tmp_path: Path) -> None:
    """Reachable because `_set_status` requires a `## Log`, not an entry in it.

    A status edited by hand leaves the section intact and the acceptance
    unlogged, and the console renders the empty answer rather than inventing a
    date from git — which would make the message assert what the file does not.
    """
    path = _write(
        tmp_path,
        "a-decision",
        "---\nstatus: accepted\n---\n\n# A\n\n## Log\n\n- 2026-01-01  proposed    — x\n",
    )

    assert _arch.accepted_on(_arch.parse_record(path)) == ""


def test_a_note_carrying_a_line_break_writes_nothing(tmp_path: Path) -> None:
    """The forgery that does not look like one.

    One `Log` entry is one line, so a note with a break in it writes a second
    entry — well-formed, and dated by whoever supplied the note. `accepted_on`
    takes the last match, so that date becomes the record's reported acceptance:
    the one fact about a transition nobody can re-derive from the file.

    Found by two reviewers independently on #321, and reproduced before the fix:
    `--agreed "ok\\n- 2020-01-01  accepted    — forged"` wrote both lines.
    """
    path = _write(tmp_path, "a-decision", RECORD.format(status="proposed"))
    before = path.read_text()

    with pytest.raises(ValueError, match="one line"):
        _arch.accept(
            _arch.parse_record(path),
            "2026-09-10",
            "ok\n- 2020-01-01  accepted    — forged",
        )

    assert path.read_text() == before


@pytest.mark.parametrize("brk", [" ", " ", "\x85", "\f", "\x1c"])
def test_a_note_carrying_a_break_splitlines_honors_writes_nothing(
    tmp_path: Path, brk: str,
) -> None:
    """The code panel on #769 found the note checked only for `\\n` and `\\r`,
    while `redraw_only` and the Log readers split at every break `splitlines`
    honors. A U+2028 pasted into `--agreed` wrote a redraw that the gates then
    read as a boundary change, and pushed an `accepted` line's sign-off onto a
    line no reader matched."""
    path = _write(tmp_path, "a-decision", RECORD.format(status="proposed"))
    before = path.read_text()

    with pytest.raises(ValueError, match="one line"):
        _arch.accept(_arch.parse_record(path), "2026-09-10", f"PR #5{brk}later")

    assert path.read_text() == before


def test_supersede_refuses_a_multi_line_reason_too(tmp_path: Path) -> None:
    """The guard is the file format's, not one transition's.

    `supersede`'s reason reaches the same line through the same interpolation, and
    neither caller's field is more trusted than the other's — so a rule held in
    `accept` alone would leave the identical hole one function away.
    """
    path = _write(tmp_path, "a-decision", RECORD.format(status="accepted"))
    before = path.read_text()

    with pytest.raises(ValueError, match="one line"):
        _arch.supersede(_arch.parse_record(path), "2026-09-10", "a\nb")

    assert path.read_text() == before


def test_the_transition_returns_the_entry_it_wrote(tmp_path: Path) -> None:
    """So a caller reporting the transition quotes the line instead of rebuilding it.

    The console used to compose its own `accepted` + four spaces, which is the
    third caller `_LOG_STATUS_WIDTH` was named to stop — the two agreed only by
    coincidence and no test compared them.
    """
    path = _write(tmp_path, "a-decision", RECORD.format(status="proposed"))

    entry = _arch.accept(_arch.parse_record(path), "2026-09-10", "on #321")

    assert entry == "- 2026-09-10  accepted    — on #321"
    assert path.read_text().splitlines()[-1] == entry


def test_accepted_on_ignores_a_log_entry_quoted_outside_the_log(tmp_path: Path) -> None:
    """A record is free to show a log entry above its own log.

    `_unfenced` covers the fenced case only, so an entry quoted in prose — a
    format being documented, a predecessor being cited — read as the record's own
    acceptance while the scan ran over the whole body.
    """
    path = _write(
        tmp_path,
        "a-decision",
        "---\nstatus: accepted\n---\n\n# A\n\n## Context\n\n"
        "The predecessor's log read - 2019-01-01  accepted    — long ago\n\n"
        "## Log\n\n- 2026-03-03  accepted    — the real one\n",
    )

    assert _arch.accepted_on(_arch.parse_record(path)) == "2026-03-03"


def test_a_proposed_record_with_no_log_section_is_not_acceptable(tmp_path: Path) -> None:
    """`acceptable` is necessary-and-sufficient, not just the status check.

    A listing built from status alone named a record whose own suggested command
    then failed — found by Codex on #323, reviewing the diff this function is
    part of.
    """
    path = _write(tmp_path, "a-decision", "---\nstatus: proposed\n---\n\n# A\n\nNo log here.\n")

    assert _arch.acceptable(_arch.parse_record(path)) is False


def test_a_proposed_record_with_a_log_section_is_acceptable(tmp_path: Path) -> None:
    path = _write(tmp_path, "a-decision", RECORD.format(status="proposed"))

    assert _arch.acceptable(_arch.parse_record(path)) is True


@pytest.mark.parametrize("status", ["accepted", "superseded", "rejected", "retired", ""])
def test_a_non_proposed_record_is_never_acceptable_whatever_its_log(tmp_path: Path, status: str) -> None:
    body = RECORD.format(status=status) if status else "---\ntitle: x\n---\n\n# A\n\n## Log\n\n- x\n"
    path = _write(tmp_path, "a-decision", body)

    assert _arch.acceptable(_arch.parse_record(path)) is False


# --- governs (#649) ---------------------------------------------------------


def test_split_names_trims_each_entry_and_drops_empty_ones() -> None:
    """The domain page's header lines, `design.md`'s line and a record's `governs`
    field all list the same names, so one split rule has to serve them; a
    trailing comma that produced a blank name would become a folder called ``."""
    assert _arch.split_names(" a, b ,,c ,") == ("a", "b", "c")
    assert _arch.split_names("") == ()


def test_a_record_reads_its_governs_field(tmp_path: Path) -> None:
    path = _write(
        tmp_path, "a-rule", "---\nstatus: accepted\ngoverns: install-and-drift, attention\n---\n\n# X\n"
    )

    assert _arch.parse_record(path).governs == ("install-and-drift", "attention")


def test_a_record_with_no_governs_field_governs_nothing(tmp_path: Path) -> None:
    record = _arch.parse_record(_write(tmp_path, "a-rule", RECORD.format(status="accepted")))

    assert record.governs == ()


def test_governs_is_read_from_a_records_text_the_way_the_record_reads_it() -> None:
    """The worktree guard holds a record's text from `git show` and not a file,
    so the two readers have to agree on one record."""
    text = "---\nstatus: accepted\ngoverns: install-and-drift, attention\n---\n\n# X\n"

    assert _arch.parse_governs(text) == ("install-and-drift", "attention")
    assert _arch.parse_governs("---\nstatus: accepted\n---\n\n# X\n") == ()
    assert _arch.parse_governs("# X\n\ngoverns: attention\n") == ()


# --- unknown governs names (#649, doctor) -----------------------------------


def _governing(tmp_path: Path, governs: str) -> list[_arch.Record]:
    _write(tmp_path, "a-rule", f"---\nstatus: accepted\ngoverns: {governs}\n---\n\n# X\n")
    return _arch.load_records(tmp_path)


def test_validate_reports_one_error_per_unknown_governs_name(tmp_path: Path) -> None:
    """A typo in `governs` makes the record answer nothing, and nothing says so
    until a branch pauses on the context it was meant to cover."""
    records = _governing(tmp_path, "attention, sesion-continuity, atention")

    findings = _arch.validate(records, frozenset({"attention", "session-continuity"}))

    assert [(f.level, f.slug) for f in findings] == [("error", "a-rule")] * 2
    assert "sesion-continuity" in findings[0].message
    assert "atention" in findings[1].message
    assert "name list" in findings[0].message


def test_validate_checks_no_governs_name_without_a_name_list(tmp_path: Path) -> None:
    """A repo that never modeled its domain has no list to be wrong against."""
    records = _governing(tmp_path, "anything")

    assert _arch.validate(records) == []
    assert _arch.validate(records, None) == []


# --- a successor named on the Log line (#833) --------------------------------------


def _superseded(root: Path, slug: str, log_line: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{slug}.md"
    path.write_text(
        f"---\nstatus: superseded\n---\n\n# {slug}\n\n## Decision\n\nx\n\n## Log\n\n"
        f"- 2026-11-18  proposed    — x\n- 2026-11-18  accepted    — y\n{log_line}\n"
    )
    return path


def _orphan_warnings(root: Path) -> list[str]:
    records = [_arch.parse_record(p) for p in sorted(root.glob("*.md"))]
    return [
        f.slug for f in _arch.validate(records)
        if f.message == "is superseded, but no record supersedes it"
    ]


@pytest.mark.parametrize("line", [
    "- 2026-11-20  superseded  — by new-way (#833): the reason",
    "- 2026-11-20  superseded  — by new-way.",
    "- 2026-11-20  superseded  — replaced by new-way, since the old one leaked",
])
def test_a_superseded_record_whose_log_names_its_successor_is_claimed(
    tmp_path: Path, line: str,
) -> None:
    """A record names one predecessor in `supersedes`, and an accepted record
    isn't edited, so a decision that replaced two records can claim only one.
    The other's own Log line says what replaced it, and that clears the
    warning without editing an accepted body."""
    _superseded(tmp_path, "old-way", line)
    (tmp_path / "new-way.md").write_text("---\nstatus: accepted\n---\n\n# new-way\n")

    assert _orphan_warnings(tmp_path) == []


@pytest.mark.parametrize("line", [
    "- 2026-11-20  superseded  — by never-existed (#833)",
    "- 2026-11-20  superseded  — the guard changed",
])
def test_a_log_line_naming_no_real_record_still_warns(tmp_path: Path, line: str) -> None:
    """A typo in the successor, or a line naming none, would otherwise leave a
    superseded record pointing nowhere with nothing reporting it."""
    _superseded(tmp_path, "old-way", line)

    assert _orphan_warnings(tmp_path) == ["old-way"]


def test_a_successor_written_in_backticks_is_claimed(tmp_path: Path) -> None:
    """Records here write a slug in backticks, and the reader kept them, so a
    Log line in the repository's own style still warned. Found by Codex on
    #846."""
    _superseded(tmp_path, "old-way", "- 2026-11-20  superseded  — by `new-way` (#833)")
    (tmp_path / "new-way.md").write_text("---\nstatus: accepted\n---\n\n# new-way\n")

    assert _orphan_warnings(tmp_path) == []


def test_a_log_line_naming_the_record_itself_still_warns(tmp_path: Path) -> None:
    """The record is in the slug set, so a Log line naming it as its own
    successor cleared the warning that exists to catch that typo. The
    `supersedes` field already refuses the same self-reference. Found by
    CodeRabbit on #846."""
    _superseded(tmp_path, "old-way", "- 2026-11-20  superseded  — by old-way (#833)")

    assert _orphan_warnings(tmp_path) == ["old-way"]


def test_a_commented_successor_below_the_real_one_does_not_replace_it(
    tmp_path: Path,
) -> None:
    """Code run 003 on #959, c1 and c3. `superseded_by` kept the last line
    `successors_named` found, and that reader includes comments. As a result,
    a commented line below the real one changed which record `validate` and
    the supersede message named. The agent's accept still refuses on every
    successor, comments included."""
    path = _superseded(
        tmp_path, "old-way",
        "- 2026-11-20  superseded  — by new-way (#833)\n"
        "<!--\n- 2026-11-21  superseded  — by decoy\n-->",
    )
    record = _arch.parse_record(path)

    assert _arch.superseded_by(record) == "new-way"
    assert _arch.successors_named(record) == ["new-way", "decoy"]


def test_a_log_successor_and_a_different_frontmatter_successor_is_a_split(
    tmp_path: Path,
) -> None:
    """The Log names one record as the successor while another claims the same
    predecessor in `supersedes`, which is two replacements of one decision.
    The split check read only `supersedes`, so it said nothing. Found by
    CodeRabbit on #846."""
    _superseded(tmp_path, "old-way", "- 2026-11-20  superseded  — by new-way (#833)")
    (tmp_path / "new-way.md").write_text("---\nstatus: accepted\n---\n\n# new-way\n")
    (tmp_path / "other-way.md").write_text(
        "---\nstatus: accepted\nsupersedes: old-way\n---\n\n# other-way\n"
    )
    records = [_arch.parse_record(p) for p in sorted(tmp_path.glob("*.md"))]

    split = [f for f in _arch.validate(records) if "is superseded by 2 records" in f.message]

    assert [f.slug for f in split] == ["old-way"]
    assert "new-way" in split[0].message and "other-way" in split[0].message


def test_a_log_successor_that_also_claims_it_in_frontmatter_is_not_a_split(
    tmp_path: Path,
) -> None:
    """Naming the same successor in both places is one replacement, so it
    counts once."""
    _superseded(tmp_path, "old-way", "- 2026-11-20  superseded  — by new-way (#833)")
    (tmp_path / "new-way.md").write_text(
        "---\nstatus: accepted\nsupersedes: old-way\n---\n\n# new-way\n"
    )
    records = [_arch.parse_record(p) for p in sorted(tmp_path.glob("*.md"))]

    assert _arch.validate(records) == []


# --- predecessor outcome (#891) ---------------------------------------------


def _old(status: str, log: str = "- 2026-03-14  accepted    — because\n") -> str:
    head = f"---\nstatus: {status}\n---\n" if status else "---\ndiagram: state\n---\n"
    return head + "\n# Old\n\n" + (f"## Log\n\n{log}" if log else "")


def _outcome(tmp_path: Path, old: str | None, supersedes: str = "old") -> _arch.Predecessor | None:
    if old is not None:
        _write(tmp_path, "old", old)
    _write(tmp_path, "new", f"---\nstatus: proposed\nsupersedes: {supersedes}\n---\n\n# New\n")
    records = _arch.load_records(tmp_path)
    new = next(r for r in records if r.slug == "new")
    return _arch.predecessor_outcome(new, records)


def test_a_record_naming_no_predecessor_has_no_outcome(tmp_path: Path) -> None:
    """A record with no `supersedes` must leave the accept exactly as it was
    (FR-010), so the CLI prints nothing extra only if this answers None."""
    _write(tmp_path, "new", RECORD.format(status="proposed"))
    records = _arch.load_records(tmp_path)
    assert _arch.predecessor_outcome(records[0], records) is None


@pytest.mark.parametrize(
    ("old", "supersedes", "message"),
    [
        (None, "new", "supersedes itself"),
        (None, "old", "supersedes 'old', which is not a record here"),
        (_old(""), "old", "supersedes 'old', which has no status wfctl can read"),
        (_old("accepted", log=""), "old", "supersedes 'old', which has no ## Log section to record it in"),
        (
            _old("accepted", log="- 2026-03-14  accepted    — because\n\n<!-- TODO\n"),
            "old",
            "supersedes 'old', whose ## Log ends in an unclosed comment, HTML block, or code block",
        ),
        (
            "---\nstatus: accepted\n---\n\n# Old\n\n<div>\n## Log\n<pre>\n",
            "old",
            "supersedes 'old', whose ## Log ends in an unclosed comment, HTML block, or code block",
        ),
    ],
    ids=["itself", "missing", "no-status", "no-log", "unclosed-log", "log-reader-block"],
)
def test_a_predecessor_the_mark_cannot_be_written_to_is_refused(
    tmp_path: Path, old: str | None, supersedes: str, message: str
) -> None:
    """Each refusal is a case where the second write would fail or mean
    nothing. The revision's `accepted` line can't be taken back once written,
    so these have to be caught before either write, and the message is the
    line the CLI prints under its `✗` header."""
    outcome = _outcome(tmp_path, old, supersedes)
    assert outcome is not None
    assert (outcome.kind, outcome.message) == ("refuse", message)


def test_a_revision_whose_name_carries_a_line_break_is_refused_before_either_write(
    tmp_path: Path,
) -> None:
    """The second write appends `by <slug>` to the older record's Log, and
    `_append_log` rejects a note that carries a line break. A file name can hold
    U+2028, which `splitlines` treats as one. Answering `mark` for that slug let
    the accept write the revision and then fail on the older record, leaving
    both accepted, so the refusal has to come before either write."""
    _write(tmp_path, "old", _old("accepted"))
    _write(
        tmp_path,
        "new x",
        "---\nstatus: proposed\nsupersedes: old\n---\n\n# New\n",
    )
    records = _arch.load_records(tmp_path)
    new = next(r for r in records if r.slug == "new x")

    outcome = _arch.predecessor_outcome(new, records)

    assert outcome is not None
    assert outcome.kind == "refuse"
    assert "line break" in outcome.message


def test_the_promotable_listing_leaves_out_a_revision_the_accept_would_refuse(
    tmp_path: Path,
) -> None:
    """#891. The bare accept command lists what `acceptable` passes, and
    `acceptable` judged one record at a time. A revision naming an accepted
    record with no `## Log` section was listed, and its suggested command then
    refused. Without the other records it can't see that, so it still passes."""
    _write(tmp_path, "old", _old("accepted", log=""))
    _write(
        tmp_path,
        "new",
        RECORD.format(status="proposed").replace(
            "status: proposed\n", "status: proposed\nsupersedes: old\n"
        ),
    )
    records = _arch.load_records(tmp_path)
    new = next(r for r in records if r.slug == "new")

    assert _arch.acceptable(new) is True
    assert _arch.acceptable(new, records) is False


def test_an_accepted_predecessor_is_marked_and_handed_back(tmp_path: Path) -> None:
    """The CLI passes `record` straight to `supersede`, so a mark that carried
    no record, or the wrong one, would write to nothing or to the revision."""
    outcome = _outcome(tmp_path, _old("accepted"))
    assert outcome is not None
    assert (outcome.kind, outcome.message) == ("mark", "old would be marked superseded.")
    assert outcome.record is not None and outcome.record.slug == "old"


@pytest.mark.parametrize(
    ("log", "message"),
    [
        ("- 2026-03-15  superseded  — by new\n", "old is already superseded by new."),
        ("- 2026-03-15  superseded  — by other\n", "old is already superseded by other, so it stays as it is."),
        ("- 2026-03-15  superseded  — replaced\n", "old is already superseded, so it stays as it is."),
    ],
    ids=["by-new", "by-other", "no-successor"],
)
def test_a_superseded_predecessor_is_left_and_its_successor_named(
    tmp_path: Path, log: str, message: str
) -> None:
    """Re-marking a superseded record would append a second superseded line,
    and one already replaced by another record isn't this revision's to mark.
    The message names the successor only when the `Log` names one."""
    outcome = _outcome(tmp_path, _old("superseded", log=log))
    assert outcome is not None
    assert (outcome.kind, outcome.message) == ("leave", message)


@pytest.mark.parametrize("status", ["proposed", "rejected", "retired"])
def test_a_predecessor_not_in_force_is_left_alone(tmp_path: Path, status: str) -> None:
    """Only an accepted record is in force, so only an accepted one needs
    taking out of force. Marking a proposed one would skip its review."""
    outcome = _outcome(tmp_path, _old(status, log="- 2026-03-14  proposed    — a\n"))
    assert outcome is not None
    assert (outcome.kind, outcome.message) == ("leave", f"old is {status}, so it stays as it is.")


# --- the agent's accept (#814) ----------------------------------------------------

def _logged(tmp_path: Path, *lines: str) -> _arch.Record:
    path = _write(
        tmp_path,
        "a-decision",
        "---\nstatus: accepted\n---\n\n# A\n\n## Log\n\n" + "".join(f"{x}\n" for x in lines),
    )
    return _arch.parse_record(path)


def test_an_agent_accept_line_marks_the_record_agent_accepted(tmp_path: Path) -> None:
    """`check-body` lists a record by this reading, so the wording the command
    writes and the wording this reads have to be the one constant."""
    record = _logged(
        tmp_path,
        "- 2026-01-01  proposed    — x",
        f"- 2026-01-02  accepted    — {_arch.AGENT_ACCEPT} · drawing d.svg sha256:abc",
    )

    assert _arch.agent_accepted(record)


def test_an_agent_redraw_of_a_record_a_person_accepted_counts(tmp_path: Path) -> None:
    """The redraw is the agent signing off a drawing nobody looked at in the
    session, so the PR body has to name it as much as an accept."""
    record = _logged(
        tmp_path,
        "- 2026-01-01  accepted    — on #1",
        f"- 2026-01-02  redrawn     — {_arch.AGENT_ACCEPT} · drawing d.svg sha256:abc",
    )

    assert _arch.agent_accepted(record)


def test_a_persons_later_accept_clears_the_agents(tmp_path: Path) -> None:
    """Once the user accepts the amended record, nothing in it stands on the
    agent's word, and listing it in the body would say something false."""
    record = _logged(
        tmp_path,
        f"- 2026-01-01  accepted    — {_arch.AGENT_ACCEPT}",
        "- 2026-01-02  amended     — x",
        "- 2026-01-03  accepted    — approved at the permission prompt",
    )

    assert not _arch.agent_accepted(record)


def test_an_agent_line_quoted_in_a_fence_is_not_an_accept(tmp_path: Path) -> None:
    """A record documenting the format quotes the line, and a quote is not a
    transition."""
    record = _logged(
        tmp_path,
        "- 2026-01-01  accepted    — on #1",
        "```",
        f"- 2026-01-02  accepted    — {_arch.AGENT_ACCEPT}",
        "```",
    )

    assert not _arch.agent_accepted(record)


def test_a_record_with_no_log_is_not_agent_accepted(tmp_path: Path) -> None:
    path = _write(tmp_path, "a-decision", "---\nstatus: proposed\n---\n\n# A\n")

    assert not _arch.agent_accepted(_arch.parse_record(path))


def test_a_threat_model_heading_in_a_fence_does_not_count() -> None:
    """A record quoting the heading as an example has no threat model, the
    same as `wfctl status` reads it."""
    body = "# A\n\n```\n## Threat model\n```\n"

    assert not _arch.has_threat_model(body)
    assert _arch.has_threat_model("# A\n\n## Threat model\n\nx\n")


@pytest.mark.parametrize(
    ("frontmatter", "expected"),
    [("note: |\n  ~~~~\n", True), ("# ## Threat model\n## Threat model\n", False)],
    ids=["fence-line", "yaml-comment"],
)
def test_the_threat_model_check_reads_the_frontmatter_as_the_section_reader_does(
    frontmatter: str, expected: bool
) -> None:
    """Code run 001 on #975, c1 and c2. The section reader in `_threat_codes`
    started below the frontmatter, but this check still walked it. An
    indented `~~~~` in a YAML block scalar then hid the real heading, so the
    threat-baseline pass skipped a security record, and a YAML comment read
    as a threat model the section reader didn't find."""
    body = f"---\nstatus: proposed\n{frontmatter}---\n\n# A\n\n" + (
        "## Threat model\n\nx\n" if expected else "## Boundary\n\nx\n"
    )

    assert _arch.has_threat_model(body) is expected
    assert _threat_codes.has_threat_model(body) is expected


@pytest.mark.parametrize(
    "closing",
    ["<script> -->\n</script>\n", "<script>--!>\n</script>\n"],
    ids=["arrow", "bang"],
)
def test_the_threat_model_check_reads_a_heading_after_a_reopened_comment_closes(
    closing: str,
) -> None:
    """Security runs 003 and 004 on #975, all six reviewers between them. A
    comment that reopens on its closing line hid every line until a later
    comment block's `-->`, and then until a `-->` alone, while a raw
    `<script>` line closes it in the browser with either `-->` or `--!>`.
    GitHub's markdown API renders the heading below both. The strict check
    missed it, so the threat-baseline pass skipped a security record."""
    body = f"# A\n\n<!-- a --> <!-- b\n{closing}\n## Threat model\n\nx\n"

    assert _arch.has_threat_model(body)
    assert _threat_codes.has_threat_model(body)


_FENCED_COMMENT = "```text\n<!-- example\n```\n\n"


@pytest.mark.parametrize(
    "before",
    [
        "<div>\n<pre>\n\n",
        '<!-- a --> <img alt="<!--">\n\n',
        'See the drawing.\n<img src="view.svg">\n' + _FENCED_COMMENT,
        "a\n<search x\n" + _FENCED_COMMENT,
        "- item\n  <div>\n" + _FENCED_COMMENT,
        "a\n<span>\n```\n\n<!--\n```\n",
        "<source src=x\n<pre>\n\n",
        "<!x\n",
        "- item\n  <pre>\n",
        "- item\n\n  <pre>\n\n",
        "</pre>\n<pre>\n\n",
        "</script>\n<pre>\n\n",
        "<pre/>\n<pre>\n\n",
        "<div>\n\u00a0\n<pre>\n\n",
    ],
    ids=[
        "pre-inside-div",
        "opener-in-an-attribute",
        "lone-tag-in-a-paragraph",
        "incomplete-search-tag",
        "indented-div-in-a-list-item",
        "fence-across-a-blank-line",
        "pre-after-source",
        "lowercase-declaration",
        "pre-in-a-list-item",
        "pre-in-a-loose-list-item",
        "pre-after-a-lone-end-tag",
        "pre-after-a-lone-script-end-tag",
        "pre-after-a-self-closing-pre",
        "pre-after-a-no-break-space-line",
    ],
)
def test_the_threat_model_check_reads_a_heading_github_shows_after_html(before: str) -> None:
    """Security runs 005 and 006 and code run 002 on #975, every reviewer.
    GitHub's markdown API renders the heading after each of these, and
    `main` read it, while the walk hid it. Each shape made the walk open a
    block GitHub doesn't: a `<pre>` inside a `<div>` block or after
    `<source`, a lone `</pre>` or `<pre/>`, or a line holding only a
    no-break space, which CommonMark doesn't count as blank; a declaration on
    a lowercase letter; a `<pre>` that outlives its list item; and a comment
    inside a fence the walk didn't open because it misread a tag as a
    `<div>`-style block. The strict check missed the heading, so the
    threat-baseline pass skipped a security record."""
    body = f"# A\n\n{before}## Threat model\n\nx\n"

    assert _arch.has_threat_model(body)
    assert _threat_codes.has_threat_model(body)


@pytest.mark.parametrize(
    "before",
    [
        "<div>\n```\n\n<div>\n```\n<pre>\n\n",
        "<div>\n<!--\n\n<div>\n-->\n<pre>\n\n",
        "- item\n  ```\n<div>\n```\n<pre>\n\n",
        "- item\n  <!--\n<div>\n-->\n<pre>\n\n",
        "<div>\n```\n\n```\n<pre>\n```\n<div>\n```\n\n",
        "```x`\n```\n<pre>\n```\n<div>\n```\n\n",
        "```x`\n```\n<pre>\n```\n````\n```x`\n````\n\n",
        "foo <pre>\n\n",
        "<div>\n\f\n<pre>\n\n",
    ],
    ids=[
        "fence-in-a-div-across-a-blank-line",
        "comment-in-a-div-across-a-blank-line",
        "fence-in-a-list-item",
        "comment-in-a-list-item",
        "fence-in-a-div-closed-after-it",
        "backtick-in-a-fence-info-string",
        "backtick-in-a-fence-info-string-nested",
        "line-separator-before-pre",
        "form-feed-in-a-div",
    ],
)
def test_the_threat_model_check_reads_every_heading_main_read(before: str) -> None:
    """Security run 007 on #975, s1 and s2. Each round found new shapes where
    the walk's fence or comment state drifts from GitHub's, so a `<pre>` that
    GitHub reads as code or raw HTML opens a block for the walk and hides the
    heading below it. GitHub's markdown API renders the heading after each of
    these, and `main` read it. The threat model check now counts a heading
    that either the walk or `main`'s reading, where comments are the only
    HTML blocks, finds, so no shape can make it miss one `main` caught."""
    body = f"# A\n\n{before}## Threat model\n\nx\n"

    assert _arch.has_threat_model(body)
    assert _threat_codes.has_threat_model(body)


def test_a_capitalised_threat_model_heading_counts_only_when_asked() -> None:
    """The default matches `reviewing-security`'s case-sensitive grep. The
    agent's accept asks for any case, so a capital M is not how a security
    record slips past it."""
    body = "# A\n\n## Threat Model\n"

    assert not _arch.has_threat_model(body)
    assert _arch.has_threat_model(body, any_case=True)


def test_a_record_a_person_accepted_reads_as_person_accepted(tmp_path: Path) -> None:
    """Security run 001, s1. Once a person accepted a record, its amendments
    are theirs, even after the agent accepted a later version."""
    record = _logged(
        tmp_path,
        "- 2026-01-01  accepted    — approved at the permission prompt",
        "- 2026-01-02  amended     — x",
        f"- 2026-01-03  accepted    — {_arch.AGENT_ACCEPT}",
    )

    assert _arch.person_accepted(record)


def test_a_record_only_the_agent_accepted_is_not_person_accepted(tmp_path: Path) -> None:
    record = _logged(
        tmp_path,
        "- 2026-01-01  proposed    — x",
        f"- 2026-01-02  accepted    — {_arch.AGENT_ACCEPT}",
        "- 2026-01-03  redrawn     — on #1 · drawing d.svg sha256:abc",
    )

    assert not _arch.person_accepted(record)


def test_an_accepted_line_with_no_note_is_a_persons(tmp_path: Path) -> None:
    """Code run 001, c1. Records accepted by hand before the command existed
    can carry a bare line, and missing it would let the agent amend one."""
    record = _logged(tmp_path, "- 2026-01-01  accepted")

    assert _arch.person_accepted(record)


def test_a_persons_accepted_line_inside_a_comment_still_counts(tmp_path: Path) -> None:
    """Security run 001 on #959, s2. Once the walk hid comments, wrapping a
    person's accept in `<!-- -->` let the agent accept a record the person
    had accepted. A Log line in a comment is read, which errs toward the user,
    as it did before."""
    record = _logged(
        tmp_path,
        "<!--",
        "- 2026-01-01  accepted    — approved at the permission prompt",
        "-->",
        f"- 2026-01-03  accepted    — {_arch.AGENT_ACCEPT}",
    )

    assert _arch.person_accepted(record)


def test_a_successor_named_inside_a_comment_is_still_named(tmp_path: Path) -> None:
    """Security run 001 on #959, s2. The agent's accept refuses a record
    another record's Log names as its successor, and hiding that line in a
    comment let it through."""
    record = _logged(tmp_path, "<!--", "- 2026-12-01  superseded  — by successor", "-->")

    assert _arch.successors_named(record) == ["successor"]


def test_a_decoy_log_in_a_comment_above_the_real_one_hides_no_accept(tmp_path: Path) -> None:
    """A decoy `## Log` in a comment above the real one used to bound the Log
    to the decoy, so the person's accept below it went unread."""
    path = _write(
        tmp_path,
        "a-decision",
        "---\nstatus: accepted\n---\n\n# A\n\n<!--\n## Log\n-->\n\n## Log\n\n"
        "- 2026-01-01  accepted    — approved at the permission prompt\n",
    )

    assert _arch.person_accepted(_arch.parse_record(path))


def _bodied(tmp_path: Path, body: str) -> _arch.Record:
    path = _write(tmp_path, "a-decision", "---\nstatus: accepted\n---\n\n# A\n\n" + body)
    return _arch.parse_record(path)


def test_a_persons_accept_in_a_commented_log_above_the_real_one_counts(tmp_path: Path) -> None:
    """Code run 001 on #959, c1. A whole `## Log` section in a comment, heading
    and all, dropped out once headings stopped being found inside comments, so
    the agent could accept a record the person had accepted."""
    record = _bodied(
        tmp_path,
        "<!--\n## Log\n\n- 2026-01-01  accepted    — approved at the permission prompt\n-->\n\n"
        "## Log\n\n- 2026-01-03  proposed    — drafted\n",
    )

    assert _arch.person_accepted(record)


def test_a_log_wrapped_whole_in_a_comment_is_still_read(tmp_path: Path) -> None:
    """Code run 001 on #959, c2. The same shape with no Log outside the
    comment, for both readers the agent's accept refuses on."""
    record = _bodied(
        tmp_path,
        "<!--\n## Log\n\n- 2026-01-01  accepted    — approved at the permission prompt\n"
        "- 2026-12-01  superseded  — by successor\n-->\n",
    )

    assert _arch.person_accepted(record)
    assert _arch.successors_named(record) == ["successor"]


def test_a_commented_heading_inside_the_log_hides_no_entry_below_it(tmp_path: Path) -> None:
    """Security run 003 on #959, s1 and s2. A `## ` line inside a comment
    ended the Log section, so the readers skipped a person's accept and a
    successor line below the comment, and the agent could accept the record."""
    record = _bodied(
        tmp_path,
        "## Log\n\n<!--\n## old notes\n-->\n\n"
        "- 2026-01-01  accepted    — approved at the permission prompt\n"
        "- 2026-12-01  superseded  — by successor\n",
    )

    assert _arch.person_accepted(record)
    assert _arch.successors_named(record) == ["successor"]


def test_a_persons_accept_in_a_one_line_comment_still_counts(tmp_path: Path) -> None:
    """A follow-up to security run 001 on #959. A person's accept wrapped in
    a comment on its own line refused the agent's accept, but the same line
    with `<!--` and `-->` on it kept its delimiters, matched no Log line, and
    let the agent accept the record."""
    record = _logged(
        tmp_path,
        "<!-- - 2026-01-01  accepted    — approved at the permission prompt -->",
        "<!-- - 2026-12-01  superseded  — by successor -->",
        f"- 2026-01-03  accepted    — {_arch.AGENT_ACCEPT}",
    )

    assert _arch.person_accepted(record)
    assert _arch.successors_named(record) == ["successor"]


def test_an_indented_heading_inside_the_log_hides_no_entry_below_it(tmp_path: Path) -> None:
    """A follow-up to security run 003 on #959. A line indented four spaces
    is code, which GitHub renders inside the Log, but every Log reader
    stripped it first and read `## ` as the next section, so the agent's
    accept skipped a person's accept and a successor line below it."""
    record = _bodied(
        tmp_path,
        "## Log\n\n- 2026-01-01  proposed    — drafted\n\n    ## old notes\n\n"
        "- 2026-01-02  accepted    — approved at the permission prompt\n"
        "- 2026-12-01  superseded  — by successor\n",
    )

    assert _arch.person_accepted(record)
    assert _arch.successors_named(record) == ["successor"]
    assert _arch.accepted_on(record) == "2026-01-02"
    assert _arch.superseded_by(record) == "successor"


def test_a_persons_accept_in_a_second_log_section_counts(tmp_path: Path) -> None:
    """Code run 002 on #959, c2. Main read only the first `## Log`, so a
    person's accept in a second one, with no comment involved, let the
    agent accept the record."""
    record = _bodied(
        tmp_path,
        "## Log\n\n- 2026-01-03  proposed    — drafted\n\n## Notes\n\nText.\n\n"
        "## Log\n\n- 2026-01-01  accepted    — approved at the permission prompt\n",
    )

    assert _arch.person_accepted(record)


_AMENDED_LOG = "## Log\n\n- 2026-01-01  accepted    — approved\n- 2026-02-01  amended     — scope\n"
_ACCEPTED_LOG = "## Log\n\n- 2026-01-01  amended     — scope\n- 2026-02-01  accepted    — approved\n"


def test_a_commented_log_below_the_real_one_does_not_hide_an_amendment(tmp_path: Path) -> None:
    """Code run 002 on #959, c1 and c2. The last-line readers read every
    Log, so a commented Log ending `accepted` below the real one, which ends
    `amended`, turned the re-accept off and both accepts refused."""
    record = _bodied(
        tmp_path,
        _AMENDED_LOG + "\n<!--\n## Log\n\n- 2026-03-01  accepted    — approved\n-->\n",
    )

    assert _arch.needs_reaccept(record)
    assert _arch.accepted_on(record) == "2026-01-01"


def test_a_commented_log_below_the_real_one_does_not_invent_an_amendment(tmp_path: Path) -> None:
    """Code run 002 on #959, c2. The same split the other way kept
    `needs_reaccept` true after every accept, so each accept wrote another
    `accepted` line."""
    record = _bodied(
        tmp_path,
        _ACCEPTED_LOG + "\n<!--\n## Log\n\n- 2026-03-01  amended     — scope\n-->\n",
    )

    assert not _arch.needs_reaccept(record)


def test_a_persons_accept_in_a_commented_log_does_not_clear_the_agents(tmp_path: Path) -> None:
    """Code run 002 on #959, c2. A person's accept in a commented Log below
    the real one cleared the agent's accept for `check-body`, though the
    refusal side still reads it as a person's."""
    record = _bodied(
        tmp_path,
        f"## Log\n\n- 2026-01-01  accepted    — {_arch.AGENT_ACCEPT}\n"
        "\n<!--\n## Log\n\n- 2026-03-01  accepted    — approved\n-->\n",
    )

    assert _arch.agent_accepted(record)
    assert _arch.person_accepted(record)


def _written(tmp_path: Path, body: str, *entries: tuple[str, str, str]) -> _arch.Record:
    """The record after wfctl's own Log writer appends each entry to `body`."""
    lines = body.splitlines(keepends=True)
    for date, word, note in entries:
        _arch._append_log(lines, date, word, note)
    return _bodied(tmp_path, "".join(lines))


_COMMENTED_LOG_INSIDE = "## Log\n\n- 2026-01-01  proposed    — drafted\n\n<!--\n## Log\n-->\n"


def test_the_agents_accept_written_below_a_commented_log_is_read(tmp_path: Path) -> None:
    """Security run 005 on #959, s1 and s2. The last-line readers stopped at
    a commented `## Log` inside the real Log, while wfctl writes below the
    comment, so the agent's own accept went unread and `check-body` didn't
    ask the PR body to name the record."""
    record = _written(
        tmp_path, _COMMENTED_LOG_INSIDE, ("2026-02-01", "accepted", _arch.AGENT_ACCEPT)
    )

    assert _arch.agent_accepted(record)
    assert _arch.last_agent_line(record.body) is not None


def test_an_amendment_and_a_reaccept_below_a_commented_log_are_read(tmp_path: Path) -> None:
    """Security run 005 on #959, s1 and s2. The same split hid an amendment
    from `needs_reaccept`, and hid the re-accept after it, so `accepted_on`
    kept the old date."""
    amended = _written(
        tmp_path,
        _COMMENTED_LOG_INSIDE,
        ("2026-02-01", "accepted", "approved"),
        ("2026-03-01", "amended", "scope"),
    )
    assert _arch.needs_reaccept(amended)

    reaccepted = _written(
        tmp_path,
        _COMMENTED_LOG_INSIDE,
        ("2026-02-01", "accepted", "approved"),
        ("2026-03-01", "amended", "scope"),
        ("2026-04-01", "accepted", "approved"),
    )
    assert not _arch.needs_reaccept(reaccepted)
    assert _arch.accepted_on(reaccepted) == "2026-04-01"


@pytest.mark.parametrize(
    "opener",
    [
        "<!-- TODO\n", "<!--\n## Notes\n", "```\n",
        "<pre>\n## Notes\n", "<script>\n",
    ],
    ids=["comment", "comment-heading", "fence", "pre", "script"],
)
def test_a_log_entry_is_not_written_into_an_unclosed_block(opener: str) -> None:
    """Security run 006 on #959, s1 and s2. A Log ending in an unclosed
    comment or fence runs to the end of the file, so wfctl wrote the agent's
    accept inside it. The Log readers skip that line, and `check-body` then
    didn't ask the PR body to name the record."""
    lines = f"## Log\n\n- 2026-01-01  proposed    — drafted\n\n{opener}".splitlines(keepends=True)
    before = list(lines)

    with pytest.raises(ValueError, match="unclosed"):
        _arch._append_log(lines, "2026-02-01", "accepted", _arch.AGENT_ACCEPT)
    assert lines == before


def test_a_log_entry_is_not_written_where_the_log_reader_starts_a_block() -> None:
    """CodeRabbit on PR #1034. The write's check walks the file from the top,
    where a `<div>` above `## Log` keeps a `<pre>` in the Log as prose. The
    Log readers walk the section on its own, where that `<pre>` opens a block
    and hides the new line. `accept` then changed the status while
    `accepted_on` and `agent_accepted` read nothing, so `check-body` didn't
    ask the PR body to name the record."""
    lines = "<div>\n## Log\n<pre>\n".splitlines(keepends=True)
    before = list(lines)

    with pytest.raises(ValueError, match="unclosed"):
        _arch._append_log(lines, "2026-02-01", "accepted", _arch.AGENT_ACCEPT)
    assert lines == before


def test_check_accept_names_a_log_that_ends_in_an_unclosed_block(tmp_path: Path) -> None:
    """Security run 007 on #959, s1 and s2. `_append_log` refuses a Log that
    ends in an unclosed block, but `accept_problems` didn't report it. As a
    result, `check-accept` passed a record that `accept` then refused."""
    _write(tmp_path, "rec", RECORD.format(status="proposed") + "\n<!-- TODO\n")
    record = _arch.load_records(tmp_path)[0]

    assert (
        "the '## Log' section ends in an unclosed comment, HTML block, or code block, "
        "so a new entry would be hidden inside it"
    ) in _arch.accept_problems(record)


def test_check_accept_names_a_log_that_ends_in_an_unclosed_pre_block(tmp_path: Path) -> None:
    """#975. A `<pre>` block runs to its end tag, so one left open at the end
    of the Log holds the rest of the file, as an unclosed comment does.
    `check-accept` has to name it for the same reason it names the comment:
    `accept` refuses the write that would land inside it."""
    _write(tmp_path, "rec", RECORD.format(status="proposed") + "\n<pre>\n")
    record = _arch.load_records(tmp_path)[0]

    assert any("unclosed" in p for p in _arch.accept_problems(record))


def test_check_accept_names_a_log_the_log_reader_reads_as_an_unclosed_block(
    tmp_path: Path,
) -> None:
    """Code run 006 on #975, c2. The fix for CodeRabbit's finding on PR #1034
    changed three callers of `_log_ends_open`, and only `_append_log` had a
    test. With a `<div>` above `## Log`, the top walk reads the `<pre>` as
    prose, and the Log reader reads it as an open block. `check-accept` has to
    name it, or it passes a record that `accept` then refuses."""
    body = RECORD.format(status="proposed").replace(
        "## Log\n\n- 2026-03-14  accepted    — because\n", "<div>\n## Log\n<pre>\n"
    )
    _write(tmp_path, "rec", body)
    record = _arch.load_records(tmp_path)[0]

    assert any("unclosed" in p for p in _arch.accept_problems(record))


def test_a_persons_accept_inside_a_pre_block_still_counts(tmp_path: Path) -> None:
    """#975. Once the walk hides a `<pre>` block's lines, a person's accept
    wrapped in one must still refuse the agent's accept, as a person's accept
    wrapped in a comment does (security run 001 on #959)."""
    record = _logged(
        tmp_path,
        "<pre>",
        "- 2026-01-01  accepted    — approved at the permission prompt",
        "- 2026-12-01  superseded  — by successor",
        "</pre>",
        f"- 2026-01-03  accepted    — {_arch.AGENT_ACCEPT}",
    )

    assert _arch.person_accepted(record)
    assert _arch.successors_named(record) == ["successor"]


def test_a_persons_accept_after_a_fence_hidden_in_a_pre_block_still_counts(
    tmp_path: Path,
) -> None:
    """Security run 001 on #975, s1. A fence line inside `<pre>` doesn't open
    a code block, so the fence after `</pre>` opens one that holds the
    person's accept. The walk skipped that accept as code, so the agent's
    accept went through. GitHub shows it as code too, but it's still a
    person's accept, and an edit to the record shouldn't be able to bury
    it."""
    record = _logged(
        tmp_path,
        "<pre>",
        "```",
        "</pre>",
        "```",
        "## Log",
        "- 2026-01-01  accepted    — approved at the permission prompt",
        "- 2026-12-01  superseded  — by successor",
        "```",
    )

    assert _arch.person_accepted(record)
    assert _arch.successors_named(record) == ["successor"]


def test_a_persons_accept_counts_after_a_fence_line_in_the_frontmatter(
    tmp_path: Path,
) -> None:
    """Security run 001 on #975, s2. The walk read an indented `~~~~` inside
    a YAML block scalar as a fence running to the end of the file. As a
    result, neither refusal saw the person's accept that `_append_log` had
    just written."""
    text = (
        "---\nstatus: proposed\nnote: |\n  ~~~~\n---\n\n# A\n\n## Threat model\n\nx\n\n"
        "## Log\n\n- 2026-01-01  proposed    — x\n"
    )
    lines = text.splitlines(keepends=True)
    _arch._append_log(lines, "2026-02-01", "accepted", "approved")
    _arch._append_log(lines, "2026-03-01", "superseded", "by successor")
    record = _arch.parse_record(_write(tmp_path, "a-decision", "".join(lines)))

    assert _arch.person_accepted(record)
    assert _arch.successors_named(record) == ["successor"]


def test_a_log_heading_in_the_frontmatter_takes_no_log_entry() -> None:
    """#979. `accept` found a YAML comment `## Log` inside the frontmatter
    first and wrote its Log line there, which broke the frontmatter."""
    text = "---\nstatus: proposed\n## Log\n---\n\n# A\n\n## Log\n\n- 2026-01-01  proposed    — x\n"
    lines = text.splitlines(keepends=True)

    _arch._append_log(lines, "2026-02-01", "accepted", "approved")

    assert "".join(lines[:4]) == "---\nstatus: proposed\n## Log\n---\n"
    assert lines[-1].startswith("- 2026-02-01  accepted")


def test_a_persons_bare_accepted_line_clears_the_agents(tmp_path: Path) -> None:
    """Code run 002, c1 and c2. The two readers disagreed about a line with
    no note, so the agent's accept stood after a person's bare one."""
    record = _logged(
        tmp_path,
        f"- 2026-01-01  accepted    — {_arch.AGENT_ACCEPT}",
        "- 2026-01-02  accepted",
    )

    assert not _arch.agent_accepted(record)


@pytest.mark.parametrize("heading", [
    "   ## Threat model", "##  Threat model", "### Threat model", "## THREAT MODEL",
])
def test_the_agents_threat_model_check_reads_heading_variants(heading: str) -> None:
    """Code run 004, c2. The agent's check matched only a case slip, so an
    indented heading, a double space, or a deeper heading got past it."""
    assert _arch.has_threat_model(f"# A\n\n{heading}\n\nx\n", any_case=True)


@pytest.mark.parametrize("body", [
    "# A\n\n# Threat model\n\nx\n",
    "# A\n\nThreat model\n============\n\nx\n",
    "# A\n\nThreat Model\n------------\n\nx\n",
])
def test_the_agents_threat_model_check_reads_level_one_and_underlined_headings(body: str) -> None:
    """Security run 006, s1. A level-1 heading, or one underlined with `=`
    or `-`, got past the agent's check, the same slip as a capital M."""
    assert _arch.has_threat_model(body, any_case=True)


def test_a_persons_redraw_doesnt_clear_the_agents_accept(tmp_path: Path) -> None:
    """PR #907, Codex and CodeRabbit. A person's `redrawn` line approves only
    the drawing, so the decision still stands on the agent's accept and the
    PR body still has to name it. Only a person's `accepted` line clears it."""
    record = _logged(
        tmp_path,
        f"- 2026-01-01  accepted    — {_arch.AGENT_ACCEPT}",
        "- 2026-01-02  redrawn     — approved at the permission prompt · drawing d.svg sha256:abc",
    )

    assert _arch.agent_accepted(record)


@pytest.mark.parametrize("heading", [
    "## Threat-model", "## Threat  model", "## 1. Threat model", "<h2>Threat model</h2>",
])
def test_the_agents_check_reads_any_heading_that_spells_threat_model(heading: str) -> None:
    """Code run 005, c1. Each round found one more way to write the heading,
    so the check reads a heading's letters, not its spelling."""
    assert _arch.has_threat_model(f"# A\n\n{heading}\n\nx\n", any_case=True)


def test_the_agents_check_ignores_threat_model_in_body_text() -> None:
    """A sentence that mentions a threat model isn't a section."""
    assert not _arch.has_threat_model("# A\n\nThis record has no threat model section.\n", any_case=True)


@pytest.mark.parametrize("body", [
    "---\nstatus: proposed\n---\n\n# How the agent reads a threat model\n\nx\n",
    "---\nstatus: proposed\ngoverns: threat-model-store\n---\n\n# A\n\nx\n",
])
def test_the_agents_check_ignores_headings_that_only_mention_a_threat_model(body: str) -> None:
    """Code run 006, c2 and c3. Matching letters that only contain "threat
    model" refused a record whose title mentions one, and read the
    frontmatter's closing line as an underline. Two accepted records in this
    repository would have been refused."""
    assert not _arch.has_threat_model(body, any_case=True)


def test_a_persons_redraw_of_an_earlier_agent_accept_isnt_this_branchs(tmp_path: Path) -> None:
    """Code run 006, all four reviewers. check-body compares the agent's last
    line, so a person's later redraw on this branch doesn't make an earlier
    PR's agent accept read as this branch's."""
    before = (
        "---\nstatus: accepted\n---\n\n# A\n\n## Log\n\n"
        f"- 2026-01-01  accepted    — {_arch.AGENT_ACCEPT}\n"
    )
    after = before + "- 2026-01-05  redrawn     — approved at the permission prompt · drawing d.svg sha256:abc\n"

    assert _arch.last_agent_line(before) == _arch.last_agent_line(after)


def test_the_agents_check_decodes_character_references() -> None:
    """PR #907, CodeRabbit. `Thre&#97;t` renders as "Threat", so removing the
    reference instead of decoding it let the heading past the check."""
    assert _arch.has_threat_model("# A\n\n## Thre&#97;t model\n\nx\n", any_case=True)
    assert _arch.has_threat_model("# A\n\n## Threat&nbsp;model\n\nx\n", any_case=True)


@pytest.mark.parametrize("heading", [
    "## Threat models", "## Threat model: the guard", "## Threat model (accept check)",
    "## Threat modeling", "## Threat model review cadence",
])
def test_the_agents_check_reads_every_heading_the_default_check_does(heading: str) -> None:
    """Security run 007, all four reviewers. Requiring the words to be exactly
    "threat model" let a heading through that `wfctl status` and the security
    reviewers' grep count as a threat model. The agent's check is the looser
    of the two, so it reads at least everything the default does."""
    body = f"# A\n\n{heading}\n\nx\n"

    assert _arch.has_threat_model(body)
    assert _arch.has_threat_model(body, any_case=True)


@pytest.mark.parametrize("heading", ["### Threat model", "## Threat Model"])
def test_the_agents_check_reads_a_record_whose_frontmatter_never_closes(heading: str) -> None:
    """Security run 008, all four reviewers. An unclosed frontmatter block
    runs to the end of the file, so skipping it left nothing to scan."""
    body = f"---\nstatus: proposed\n\n# A\n\n{heading}\n\nx\n"

    assert _arch.has_threat_model(body, any_case=True)


@pytest.mark.parametrize("body", [
    "# A\n\n<!--\n```\n-->\n\n## Threat model\n\nx\n",
    "# A\n\n```a`b\n\n## threat model\n\nx\n",
])
def test_the_agents_check_reads_lines_a_stray_fence_would_hide(body: str) -> None:
    """Security run 009, s4. wfctl's markdown reader opens a code block at a
    fence inside an HTML comment, and at a backtick fence whose info string
    has a backtick, where a renderer opens none. The heading after it then
    hid from the agent's check, so that check reads fenced lines too."""
    assert _arch.has_threat_model(body, any_case=True)


def test_the_agents_check_reads_unclosed_frontmatter_with_a_later_break() -> None:
    """Security run 009, s1 and s2. With the frontmatter left open, a later
    `---` break read as its closing line, and the check skipped every heading
    above it."""
    body = "---\nstatus: proposed\n\n# A\n\n## threat model\n\nx\n\n---\n\nmore\n"

    assert _arch.has_threat_model(body, any_case=True)



@pytest.mark.parametrize("body", [
    "# A\n\n<h2>\nThreat model\n</h2>\n\nx\n",
    "# A\n\n<h2>Threat\nmodel</h2>\n\nx\n",
    "# A\n\nThreat\nmodel\n-----\n\nx\n",
])
def test_the_agents_check_reads_a_heading_split_across_lines(body: str) -> None:
    """Code run 007, c1, c2, and c3. GitHub renders each of these as a
    "Threat model" heading, and the check read one line at a time."""
    assert _arch.has_threat_model(body, any_case=True)



@pytest.mark.parametrize("fence", ["```", "~~~"])
def test_the_agents_check_reads_an_underlined_heading_right_after_a_fence(fence: str) -> None:
    """PR #907, CodeRabbit. An underlined heading can follow a closing fence
    with no blank line, and the fence's lines were read as part of its text."""
    body = f"# A\n\n{fence}python\ncode\n{fence}\nThreat model\n---\n\nx\n"

    assert _arch.has_threat_model(body, any_case=True)



@pytest.mark.parametrize("brk", ["***", "___", "* * *"])
def test_the_agents_check_reads_an_underlined_heading_right_after_a_break(brk: str) -> None:
    """PR #907, CodeRabbit. A thematic break ends the paragraph above it, so
    an underlined heading right after one starts fresh, and the prose before
    the break was read as part of its text."""
    body = f"# A\n\nSome prose\n{brk}\nThreat model\n---\n\nx\n"

    assert _arch.has_threat_model(body, any_case=True)



@pytest.mark.parametrize("body", [
    "Intro text\n<!-- note -->\nThreat model\n------------\n",
    "Intro text\n<script></script>\nThreat model\n===\n",
    "Intro text\n<?x?>\nThreat model\n---\n",
    "    code line\nThreat model\n---\n",
    "## Context\n    code\nThreat model\n===\n",
])
def test_the_agents_check_reads_an_underlined_heading_after_any_block(body: str) -> None:
    """Security run 012, s3. Each kind of block that ends a paragraph needed
    its own rule, and an HTML block or indented code still hid the heading
    under it. The check now reads every line above the underline as a
    possible start, so no block kind can hide one."""
    assert _arch.has_threat_model(body, any_case=True)


def test_the_agents_check_reads_an_html_heading_with_a_quoted_bracket() -> None:
    """Security run 012, s4. A `>` inside a quoted attribute ended the tag
    early, so the heading's text was never read."""
    assert _arch.has_threat_model('# A\n\n<h2 title="a>b">Threat model</h2>\n', any_case=True)



@pytest.mark.parametrize("body", [
    "``` ``` Threat model\n===\n",
    "Threat model\n```a``` text\n===\n",
    "Intro\n~~~\nThreat model\n===\n",
])
def test_the_agents_check_reads_past_a_line_that_only_looks_like_a_fence(body: str) -> None:
    """Code run 010, c2 and c3. A backtick line with another backtick on it
    isn't a fence, and a heading can start on it or run through it, so a
    fence line no longer ends the run the check reads."""
    assert _arch.has_threat_model(body, any_case=True)


def test_the_agents_check_stays_fast_on_a_long_paragraph() -> None:
    """Code run 010, c2. Reading every start above an underline joined the
    rest of the paragraph each time, which grew with the square of its
    length."""
    import time

    body = "word\n" * 4000 + "---\n"
    started = time.monotonic()

    assert not _arch.has_threat_model(body, any_case=True)
    assert time.monotonic() - started < 1.0


# --- threat markers at acceptance (#947) ----------------------------------------
#
# The check's own cases are in `test_arch_threat_codes.py`. These pin that
# every accept path refuses what `wfctl doctor` warns about, since an accepted
# record's text is frozen and the check stops reading it, so a mismatch that
# gets past accept is never reported again.


def _accept_cli(agent_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The arch root under a repo the CLI resolves, with a terminal faked."""
    root = repo_of(agent_dir) / "docs" / "architecture"
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(root))
    monkeypatch.setenv("NO_COLOR", "1")
    # The real accept refuses without a terminal (FR-024), and CliRunner is
    # never one.
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)
    return root


def _invoke(*args: str) -> tuple[int, str]:
    from typer.testing import CliRunner

    from wfctl.cli import app

    result = CliRunner().invoke(app, ["arch", *args])
    return result.exit_code, result.output


def _sha(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode()).hexdigest()[:12]


def test_a_mismatched_proposed_record_gets_a_blocker_naming_each_code(tmp_path: Path) -> None:
    """C19. Each blocker carries its fix, so a refused accept says what to do."""
    write_svg(tmp_path, "I2")
    path = write_record(tmp_path, threat_model(catch=(item("I1"),)))

    assert marker_blockers(path) == [
        "drawing marker 'I2' has no item in the threat model: add the item, or remove the marker",
        "threat model item 'I1' has no marker on the drawing: "
        "draw the marker on the flow the item targets",
    ]


@pytest.mark.usefixtures("ask_rules_installed")
def test_check_accept_refuses_a_mismatch_and_leaves_the_record_proposed(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C19. FR-017: the refusal reaches the command an agent runs before
    asking for an accept, not only the person's accept."""
    root = _accept_cli(agent_dir, monkeypatch)
    write_svg(root, "I2")
    path = write_record(root, threat_model(catch=(item("I1"),)))
    before = path.read_text()

    code, output = _invoke("check-accept", "a")

    assert code == 1
    assert "✗ a cannot be accepted yet." in output
    assert "drawing marker 'I2' has no item in the threat model" in output
    assert "threat model item 'I1' has no marker on the drawing" in output
    assert path.read_text() == before


def test_the_quiet_cases_get_no_marker_blocker(tmp_path: Path) -> None:
    """C20. A matching record, one with no threat model, one drawn as a fence,
    and an accepted record from before the convention all pass the check."""
    matching = tmp_path / "matching"
    write_svg(matching, "I1")
    no_tm = tmp_path / "no-tm"
    write_svg(no_tm, "I1")
    fence = tmp_path / "fence"
    older = tmp_path / "older"
    write_svg(older, plain=("a word label",))

    paths = [
        write_record(matching, threat_model(catch=(item("I1"),))),
        write_record(no_tm),
        write_record(
            fence, threat_model(catch=(item(""),)),
            boundary="```mermaid\nflowchart LR\n  A --> B\n```\n",
        ),
        write_record(
            older, threat_model(catch=(item(""),)), status="accepted",
            log="- 2026-03-14  accepted    — x",
        ),
    ]

    for path in paths:
        assert marker_blockers(path) == [], path.parent.name


def test_each_list_rule_is_a_blocker_as_well_as_a_warning(tmp_path: Path) -> None:
    """C21, C23, C26, C27. Accept refuses what doctor warns about, with a fix."""
    cases = {
        "wrong-list": (
            threat_model(catch=(item("L1"),)), ("L1",),
            "threat model item 'L1' is under 'Must keep catching', but L codes go under "
            "'Must let through': use the threat's STRIDE letter, or move the item to "
            "'Must let through'",
        ),
        "repeated": (
            threat_model(catch=(item("I1"),), accepts=(item("I1"),)), ("I1",),
            "threat model code 'I1' is on 2 items: give each item its own code",
        ),
        "uncoded": (
            threat_model(catch=(item("I1"),), accepts=(item(""),)), ("I1",),
            "threat model item 1 under 'Accepts' has no code: "
            "start the item with its code, such as (I1)",
        ),
        "no-codes": (
            threat_model(catch=(item(""),)), (),
            "threat model items have no codes: start each item with its code, such as "
            "(I1), and draw its marker on the flow it targets",
        ),
    }
    for name, (tm, labels, blocker) in cases.items():
        write_svg(tmp_path / name, *labels)
        assert marker_blockers(write_record(tmp_path / name, tm)) == [blocker], name


def test_a_marker_in_the_wrong_shape_is_no_blocker(tmp_path: Path) -> None:
    """C22."""
    write_svg(
        tmp_path, "I1",
        extra='<rect x="0" y="9" width="22" height="22" class="threat-let-through"/>',
    )

    assert marker_blockers(write_record(tmp_path, threat_model(catch=(item("I1"),)))) == []


def test_an_accepted_record_with_no_codes_is_refused_only_for_its_markers(
    tmp_path: Path,
) -> None:
    """C27. A record accepted before the convention can't gain codes without a
    superseding record, so its redraw isn't refused for having none. A marker
    drawn on it still has no item, which is a mismatch."""
    accepted = {"status": "accepted", "log": "- 2026-03-14  accepted    — x"}
    write_svg(tmp_path / "plain", plain=("a word label",))
    write_svg(tmp_path / "marked", "I1")

    assert marker_blockers(
        write_record(tmp_path / "plain", threat_model(catch=(item(""),)), **accepted)
    ) == []
    assert marker_blockers(
        write_record(tmp_path / "marked", threat_model(catch=(item(""),)), **accepted)
    ) == [
        "drawing marker 'I1' has no item in the threat model: add the item, or remove the marker"
    ]


@pytest.mark.usefixtures("ask_rules_installed")
@pytest.mark.parametrize("codes", [True, False], ids=["coded", "uncoded"])
def test_a_redraw_that_drops_a_marker_is_refused(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, codes: bool
) -> None:
    """C25. A redraw reruns every acceptance check, so a layout fix can't drop
    a marker the user signed off. A record with no codes and no markers is
    signed off as before."""
    root = _accept_cli(agent_dir, monkeypatch)
    signed = svg_text("I1") if codes else svg_text(plain=("a word label",))
    write_svg(root, plain=("a word label", "moved"))
    path = write_record(
        root,
        threat_model(catch=(item("I1" if codes else ""),)),
        status="accepted",
        log=f"- 2026-03-14  accepted    — x · drawing drawings/a-data-flow.svg sha256:{_sha(signed)}",
    )
    before = path.read_text()

    code, output = _invoke("accept", "a", "--agreed", "layout check")

    if codes:
        assert code == 1
        assert "threat model item 'I1' has no marker on the drawing" in output
        assert path.read_text() == before
    else:
        assert code == 0, output
        assert " redrawn " in path.read_text().splitlines()[-1]


@pytest.mark.usefixtures("ask_rules_installed")
@pytest.mark.parametrize("codes", [True, False], ids=["coded", "uncoded"])
def test_a_reaccept_that_adds_an_unmarked_item_is_refused(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, codes: bool
) -> None:
    """C25. An amendment that adds an item with no marker is refused when the
    user accepts it again, and the record stays accepted with no new line."""
    root = _accept_cli(agent_dir, monkeypatch)
    markers = ("I1",) if codes else ()
    plain = () if codes else ("a word label",)
    write_svg(root, *markers, plain=plain)
    catch = (item("I1"), item("T1")) if codes else (item(""), item(""))
    path = write_record(
        root,
        threat_model(catch=catch),
        status="accepted",
        log=(
            "- 2026-03-14  accepted    — x · drawing drawings/a-data-flow.svg "
            f"sha256:{_sha(svg_text(*markers, plain=plain))}\n"
            "- 2026-03-15  amended     — adds a second form"
        ),
    )
    before = path.read_text()

    code, output = _invoke("accept", "a", "--agreed", "the amendment")

    if codes:
        assert code == 1
        assert "threat model item 'T1' has no marker on the drawing" in output
        assert path.read_text() == before
        assert _arch.parse_record(path).status == "accepted"
    else:
        assert code == 0, output
        assert " accepted " in path.read_text().splitlines()[-1]


# --- the placement note (C28) ----------------------------------------------------

_NOTE = "ℹ a: wfctl doesn't check which flow each marker sits on. Look at"


@pytest.mark.usefixtures("ask_rules_installed")
@pytest.mark.parametrize(
    "args", [("check-accept", "a"), ("accept", "--dry-run", "a"), ("accept", "a", "--agreed", "x")],
    ids=["check-accept", "dry-run", "accept"],
)
def test_a_record_with_markers_that_passes_prints_the_placement_note(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, args: tuple[str, ...]
) -> None:
    """C28. The check can't tell which flow a marker sits on, so a clean check
    would otherwise read as "the drawing is right" (FR-023)."""
    root = _accept_cli(agent_dir, monkeypatch)
    write_svg(root, "I1")
    write_record(root, threat_model(catch=(item("I1"),)))

    code, output = _invoke(*args)

    assert code == 0, output
    assert f"{_NOTE} docs/architecture/drawings/a-data-flow.svg before accepting." in " ".join(
        output.split()
    )


@pytest.mark.usefixtures("ask_rules_installed")
def test_the_placement_note_is_left_out_when_there_is_nothing_to_place(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C28. No markers means nothing to place, and doctor runs on every
    session start, so the note would repeat there on every run."""
    root = _accept_cli(agent_dir, monkeypatch)
    write_svg(root, plain=("a word label",))
    write_record(root)

    code, output = _invoke("check-accept", "a")

    assert code == 0, output
    assert "marker sits on" not in output


@pytest.mark.usefixtures("ask_rules_installed")
@pytest.mark.parametrize(
    "diagram, boundary, supersedes",
    [
        ("sequence", None, ""),
        ("[data-flow, state]", "### data-flow\n\n" + "![f](drawings/a-data-flow.svg)\n", ""),
        ("data-flow", None, "a"),
    ],
    ids=["failing-step", "kind-refusal", "predecessor"],
)
def test_a_refused_record_prints_its_refusal_and_no_note(
    agent_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    diagram: str,
    boundary: str | None,
    supersedes: str,
) -> None:
    """C28. The note is for a record about to be accepted. Printed beside a
    refusal, it reads as though the drawing were the only thing left to check.
    The three refusals come from `accept_blockers`, `kind_refusals`, and the
    predecessor check."""
    root = _accept_cli(agent_dir, monkeypatch)
    write_svg(root, "I1")
    path = write_record(
        root, threat_model(catch=(item("I1"),)), diagram=diagram,
        **({"boundary": boundary} if boundary else {}),
    )
    if supersedes:
        text = path.read_text().replace("---\n\n", f"supersedes: {supersedes}\n---\n\n", 1)
        path.write_text(text)

    code, output = _invoke("check-accept", "a")

    assert code == 1, output
    assert "marker sits on" not in output


def test_an_accept_refused_for_no_terminal_prints_no_note(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C28. The terminal refusal came after the note, so an accept with no
    terminal printed the note and then refused (#947 code review)."""
    root = _accept_cli(agent_dir, monkeypatch)
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: False)
    write_svg(root, "I1")
    write_record(root, threat_model(catch=(item("I1"),)))

    code, output = _invoke("accept", "a", "--agreed", "x")

    assert code == 1, output
    assert "needs a person at an interactive terminal" in output
    assert "marker sits on" not in output


def test_doctor_never_prints_the_placement_note(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C28."""
    from typer.testing import CliRunner

    from wfctl.cli import app

    root = _accept_cli(agent_dir, monkeypatch)
    write_svg(root, "I1")
    write_record(root, threat_model(catch=(item("I1"),)))

    assert "marker sits on" not in CliRunner().invoke(app, ["doctor"]).output


# --- a testing policy's shape (#890) -----------------------------------------


def _policy(
    *,
    status: str = "proposed",
    governs: str | None = None,
    extra: str = "",
    sections: tuple[str, ...] = ("Rules", "Exemptions"),
    slug: str = "testing-policy",
) -> _arch.Record:
    """A policy record with a drawing and a Log, so `accept_problems` has
    nothing to say about it but its shape."""
    front = f"status: {status}\ndiagram: data-flow\n"
    if governs is not None:
        front += f"governs: {governs}\n".replace(": \n", ":\n")
    front += extra
    body = "".join(f"## {name}\n\n- an item\n\n" for name in sections)
    text = (
        f"---\n{front}---\n\n# A policy\n\n## Decision\n\nText.\n\n"
        f"## Boundary\n\n```mermaid\nflowchart LR\n  A --> B\n```\n\n{body}"
        "## Log\n\n- 2026-12-04  proposed    — drafted\n"
    )
    return _arch.Record(
        slug=slug, path=Path(f"{slug}.md"), status=status, supersedes="",
        body=text, diagram="data-flow",
    )


def _problems(record: _arch.Record) -> list[str]:
    return [r.problem for r in _arch.policy_shape_problems(record)]


def test_a_well_shaped_repo_wide_and_area_policy_have_no_problems() -> None:
    """The negative half every rule below needs: a check that fires on a
    policy written from the skill's own template would be read past."""
    assert _problems(_policy()) == []
    assert _problems(_policy(governs="arch", sections=("Adds", "Relaxes"))) == []


def test_a_frontmatter_key_outside_the_four_is_named() -> None:
    """Issue rule 1. A key such as `owner` goes stale on the first revision,
    and nothing reads it, so a policy carrying one was written by hand."""
    assert _problems(_policy(extra="owner: andre\n")) == [
        "has 'owner' in its frontmatter, which a testing policy doesn't carry"
    ]


def test_a_repo_wide_policy_names_each_missing_section() -> None:
    """Issue rule 2. Each missing section is its own line, so the author
    fixes both in one pass rather than finding the second after the first."""
    assert _problems(_policy(sections=("Rules",))) == [
        "is a repo-wide testing policy with no '## Exemptions' section"
    ]
    assert _problems(_policy(sections=())) == [
        "is a repo-wide testing policy with no '## Rules' section",
        "is a repo-wide testing policy with no '## Exemptions' section",
    ]


def test_an_area_policy_names_a_missing_section_and_one_it_shouldnt_carry() -> None:
    """Issue rule 3. An area policy holds only what it adds or relaxes, so a
    `## Rules` section restates the repo-wide policy and goes stale with it."""
    assert _problems(_policy(governs="arch", sections=("Adds", "Rules"))) == [
        "is an area testing policy with no '## Relaxes' section",
        "is an area testing policy, so it can't carry '## Rules'",
    ]


def test_a_record_outside_the_prefix_is_never_checked() -> None:
    """Issue rule 4 is about the prefix: the shape is reserved to names that
    start with `testing-policy`, and any other record may look like anything."""
    assert _problems(_policy(slug="policy-notes", extra="owner: x\n", sections=())) == []


@pytest.mark.parametrize("status", ["superseded", "rejected", "retired", ""])
def test_only_proposed_and_accepted_policies_are_checked(status: str) -> None:
    """Section 10 of the skill leaves a superseded record alone, since nobody
    can rename it, and a rejected or retired one is no policy anyone follows."""
    assert _problems(_policy(status=status, sections=())) == []
    assert _problems(_policy(status="proposed", sections=()))
    assert _problems(_policy(status="accepted", sections=()))


def test_an_empty_governs_line_still_makes_an_area_policy() -> None:
    """The skill's own test reads `governs` by key presence, and doctor has to
    reach the same verdict on every record the skill passes."""
    assert _problems(_policy(governs="", sections=("Adds", "Relaxes"))) == []


def test_a_fenced_heading_is_not_the_section() -> None:
    """A policy that documents its own format quotes the heading in a fence,
    and that quote isn't the section it names."""
    record = _policy(sections=("Rules",))
    record = _arch.Record(
        slug=record.slug, path=record.path, status=record.status, supersedes="",
        body=record.body.replace("## Log", "```\n## Exemptions\n```\n\n## Log"),
        diagram=record.diagram,
    )
    assert _problems(record) == [
        "is a repo-wide testing policy with no '## Exemptions' section"
    ]


def test_a_comment_in_the_frontmatter_is_not_a_section() -> None:
    """A YAML comment such as `## Rules` inside the frontmatter reads like a
    heading to a line scan. It made a well-shaped area policy carry a section
    it can't, and let a repo-wide policy with no sections pass (PR #967)."""
    comment = "## Rules\n## Exemptions\n"
    assert _problems(_policy(governs="arch", extra=comment, sections=("Adds", "Relaxes"))) == []
    assert _problems(_policy(extra=comment, sections=())) == [
        "is a repo-wide testing policy with no '## Rules' section",
        "is a repo-wide testing policy with no '## Exemptions' section",
    ]


def test_a_heading_in_another_case_still_counts() -> None:
    """Every other record section is matched without regard to case, and a
    policy check that disagreed would report a section wfctl reads elsewhere."""
    record = _policy()
    record = _arch.Record(
        slug=record.slug, path=record.path, status=record.status, supersedes="",
        body=record.body.replace("## Rules", "## rules").replace(
            "## Exemptions", "## EXEMPTIONS"
        ),
        diagram=record.diagram,
    )
    assert _problems(record) == []


def test_open_decisions_is_not_part_of_the_shape() -> None:
    """The template carries `## Open decisions`, but section 10 and the issue
    name only four sections, so a policy without one isn't misnamed."""
    assert "## Open decisions" not in _policy().body
    assert _problems(_policy()) == []


def test_each_fix_follows_the_records_status() -> None:
    """A proposed record can be renamed. An accepted one is never edited or
    renamed, so its fix is a record that supersedes it, as the skill says."""
    proposed = _arch.policy_shape_problems(_policy(sections=()))
    accepted = _arch.policy_shape_problems(_policy(status="accepted", sections=()))
    assert {r.fix for r in proposed} == {
        "give it a testing policy's shape, or rename it so its name "
        "doesn't start with testing-policy"
    }
    assert {r.fix for r in accepted} == {
        "supersede it with a record that has a testing policy's shape, or with "
        "one whose name doesn't start with testing-policy"
    }


def test_an_accepted_policy_an_accepted_revision_supersedes_is_not_an_error() -> None:
    """A revision accepted before wfctl marked its predecessor superseded leaves
    both records accepted, and section 6 of the skill says that's a state a
    reader resolves through `supersedes`. The printed fix was to supersede the
    old record, which is already done. Only the status edit is left, and the
    pair warning prints it (#978), so the shape errors would ask for a second
    revision nobody needs."""
    old = _policy(status="accepted", sections=())
    new = _policy(status="accepted", slug="testing-policy-v2")
    new = _arch.Record(
        slug=new.slug, path=new.path, status=new.status,
        supersedes="testing-policy", body=new.body, diagram=new.diagram,
    )
    found = [f for f in _arch.validate([old, new]) if f.slug == "testing-policy"]
    assert [(f.level, f.message.split(" — ")[0]) for f in found] == [
        ("warning", "is accepted, but the accepted record testing-policy-v2 supersedes it"),
    ]
    # A proposed revision doesn't count, since the old record is still the
    # policy in force until someone accepts it.
    draft = _arch.Record(
        slug=new.slug, path=new.path, status="proposed",
        supersedes="testing-policy", body=new.body, diagram=new.diagram,
    )
    found = [f for f in _arch.validate([old, draft]) if f.slug == "testing-policy"]
    assert [(f.level, f.message.split(" — ")[0]) for f in found] == [
        ("error", "is a repo-wide testing policy with no '## Rules' section"),
        ("error", "is a repo-wide testing policy with no '## Exemptions' section"),
    ]


def test_a_proposed_policy_an_accepted_record_supersedes_still_gets_its_warning() -> None:
    """Accepting a revision leaves a proposed predecessor as it is, so this
    state needs no hand edit. The skip is for an accepted record whose fix is
    already done, and a proposed one is still a draft someone can fix."""
    old = _policy(sections=())
    new = _policy(status="accepted", slug="testing-policy-v2")
    new = _arch.Record(
        slug=new.slug, path=new.path, status=new.status,
        supersedes="testing-policy", body=new.body, diagram=new.diagram,
    )
    found = [f for f in _arch.validate([old, new]) if f.slug == "testing-policy"]
    assert [f.level for f in found] == ["warning", "warning"]
    assert [f.message.split(" — ")[0] for f in found] == [
        "is a repo-wide testing policy with no '## Rules' section",
        "is a repo-wide testing policy with no '## Exemptions' section",
    ]


def test_a_policy_that_supersedes_itself_still_reports_its_shape() -> None:
    """A self-reference replaces nothing, and the existing supersession check
    already refuses to count one. Counting it here would hide the record's
    shape problems behind the `supersedes itself` error."""
    record = _policy(status="accepted", sections=())
    record = _arch.Record(
        slug=record.slug, path=record.path, status=record.status,
        supersedes=record.slug, body=record.body, diagram=record.diagram,
    )
    found = [(f.level, f.message.split(" — ")[0]) for f in _arch.validate([record])]
    assert found == [
        ("error", "supersedes itself"),
        ("error", "is a repo-wide testing policy with no '## Rules' section"),
        ("error", "is a repo-wide testing policy with no '## Exemptions' section"),
    ]


def test_frontmatter_that_never_closes_is_one_problem_not_one_per_body_line() -> None:
    """With no closing `---`, the frontmatter runs to the end of the file, so
    every body line holding a colon would read as a key the policy can't carry.
    One line naming the real problem is the fix the author needs."""
    record = _policy(extra="Rationale: text\n")
    body = record.body.replace("---\n\n# A policy", "\n# A policy", 1)
    record = _arch.Record(
        slug=record.slug, path=record.path, status=record.status, supersedes="",
        body=body, diagram=record.diagram,
    )
    assert _problems(record) == ["has frontmatter with no closing '---' line"]


def test_accept_problems_lists_each_shape_problem() -> None:
    """The design gate and the promotable listing read `accept_problems`, so a
    shape problem missing there would let a branch through brainstorm with a
    policy `accept` then refuses."""
    problems = _arch.accept_problems(_policy(extra="owner: x\n"))
    assert problems == [
        "has 'owner' in its frontmatter, which a testing policy doesn't carry: "
        "give it a testing policy's shape, or rename it so its name doesn't "
        "start with testing-policy"
    ]


# --- title --------------------------------------------------------------------


def _titled(body: str) -> _arch.Record:
    return _arch.Record("r", Path("r.md"), "accepted", "", body=body)


def test_title_is_the_first_top_level_heading_below_the_frontmatter() -> None:
    """`arch context --index` prints a governed record as its slug and its title,
    so the title is what the agent reads to decide whether the record applies.
    A `#` line in the frontmatter is a YAML comment, and a `##` heading is a
    section, so neither is the title."""
    body = "---\nstatus: accepted\n# a comment\n---\n\n# The record's claim\n\n## Decision\n\nText.\n"

    assert _arch.title(_titled(body)) == "The record's claim"


def test_title_skips_a_heading_inside_a_fence() -> None:
    """A record that documents the record format quotes a template with its own
    `# <the decision>` line in a fence. Reading that as the title would print
    template text as the record's claim."""
    body = "---\nstatus: accepted\n---\n\n```markdown\n# <the decision>\n```\n\n# The real title\n"

    assert _arch.title(_titled(body)) == "The real title"


def test_title_is_empty_when_the_record_has_no_heading() -> None:
    """A hand-written record can skip the heading. The index then prints its slug
    and contexts alone, so the record is still listed."""
    assert _arch.title(_titled("---\nstatus: accepted\n---\n\nJust text.\n")) == ""
