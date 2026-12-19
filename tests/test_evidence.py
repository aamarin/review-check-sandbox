"""The properties #314 bought, asserted so a later change cannot quietly spend them.

The snapshot beside this file pins what the readers *conclude*. This pins
their *shape* — that every reader still shares one signature, that the step table
still holds one for every step, and that the one rule about inconclusive
evidence is still reached by everything that can produce an inconclusive
reading.

None of it would fail today. That is the point: each property held before this
file existed and was held by nothing, which is how `decompose` came to resolve
two inconclusive readings itself without anyone noticing for the length of an
epic.
"""
from __future__ import annotations

import ast
import dataclasses
import inspect
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import get_args

import pytest

from wfctl import _pipeline, _evidence

from wfctl.arch import _contexts
from wfctl._pipeline import _STEP_NAMES, _STEPS
from wfctl._evidence import Evidence, Assessment, State, build_evidence
from wfctl._review import CountPlace, HeadCoverage

STATES = set(get_args(State))


def _pipeline_source() -> str:
    """The file `_STEPS` is declared in."""
    return _pipeline.__file__


def _evidence_for(tmp_path: Path) -> Evidence:
    """An empty feature dir — every reader's `pending` arm, and none of its reads."""
    feature = tmp_path / "specs" / "314-feature"
    feature.mkdir(parents=True)
    return build_evidence(feature, tmp_path)


def test_every_step_declares_a_predicate() -> None:
    """A step cannot be half-declared, and the table is what makes that checkable.

    mypy rejects a row missing its third element outright; this covers the case
    mypy cannot see — a row present in `_STEPS` but absent from `_STEP_NAMES`, or
    a reader that is not callable because something rebound it.
    """
    assert set(_STEPS) == set(_STEP_NAMES)
    for name, step in _STEPS.items():
        assert callable(step.reads), f"{name} has no evidence reader"


def test_every_predicate_takes_evidence_and_returns_a_reading(tmp_path: Path) -> None:
    """One signature, asserted by calling all eight the same way.

    The shared signature is the whole of #314's scope item 1, and it is exactly
    what the rest of the suite cannot see: every existing assertion would still
    pass if one reader quietly took a second argument.
    """
    ev = _evidence_for(tmp_path)
    for name, step in _STEPS.items():
        reading = step.reads(ev)
        assert isinstance(reading, Assessment), f"{name} did not return an Assessment"
        assert reading.state in STATES, f"{name} returned state {reading.state!r}"


def test_a_reader_can_take_a_heading_inside_another_steps_artifact(
    tmp_path: Path,
) -> None:
    """FR-008: a `SubStep.reads` is a plain callable, not `evidence`'s
    file-exists sugar alone — `clarify` already reads a heading inside
    `spec.md` rather than a file of its own, and a declared pass that could
    only express "this file exists" would be a real narrowing of what a
    built-in pass can do. Neither `architecture` nor `design-doc` exercises
    this today; a regression to a path-only signature would not fail either
    of them, which is exactly why the capability needs its own reader here."""
    from wfctl._pipeline import SubStep

    def reads_a_heading(ev: Evidence) -> Assessment:
        return Assessment("done" if "## Approved" in ev.spec_text else "in_progress")

    sub = SubStep(name="approval", command=None, on_finish="review_required",
                  reads=reads_a_heading)

    feature = tmp_path / "specs" / "314-feature"
    feature.mkdir(parents=True)
    (feature / "spec.md").write_text("# Spec\n\n## Approved\n\nyes\n")
    ev = build_evidence(feature, tmp_path)

    assert sub.reads(ev).state == "done"


def test_a_predicate_takes_exactly_one_argument() -> None:
    """No reader has grown a second parameter with a default.

    Calling them all in the test above would not catch that — a defaulted
    parameter is invisible at the call site and is how one reader would drift
    back out of the shared shape.
    """
    for name, step in _STEPS.items():
        params = list(inspect.signature(step.reads).parameters)
        # Arity, not the name. `params == ["ev"]` reads the same and fails on a
        # rename, which is a test about spelling wearing a test about shape.
        assert len(params) == 1, f"{name} takes {params}"


def test_the_display_string_is_the_reason_except_where_a_reader_says_otherwise() -> None:
    """`Assessment.renders()` is the one place that decision is made.

    Seven steps leave `display` unset and render their reason; `implement`
    sets it because it prefixes a tally its reason cannot be recovered from.
    A view that recomposed this itself would be the second inference path
    `pipeline-state-is-one-payload` forbids.
    """
    assert Assessment("done").renders() is None
    assert Assessment("in_progress", "because").renders() == "because"
    assert Assessment("in_progress", "because", "1/2 done  because").renders() == (
        "1/2 done  because"
    )
    # A display string that is deliberately empty is still an answer, and must not
    # fall back to the reason.
    assert Assessment("done", "because", "").renders() == ""


def test_every_inconclusive_verdict_goes_through_blocks() -> None:
    """Nothing decides for itself whether silence stops a step.

    `decompose` did, which is the divergence #314 was opened to close: it read
    "no tracker" and "no issue map" as proceed without consulting the rule that
    owns that question, so the rule and the exception could drift apart with
    nothing to notice.

    Asserted over the source rather than by calling, because the property is
    "no other function reaches this conclusion", and a call-based test can only
    show that the paths it happened to exercise did the right thing.
    """
    tree = ast.parse(Path(_evidence.__file__).read_text())

    constructs_verdict: set[str] = set()
    calls_blocks: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        for inner in ast.walk(node):
            # `verdict: Verdict = …` or a literal "inconclusive" anywhere in the body
            if isinstance(inner, ast.Constant) and inner.value == "inconclusive":
                constructs_verdict.add(node.name)
            if (
                isinstance(inner, ast.Call)
                and isinstance(inner.func, ast.Name)
                and inner.func.id == "blocks"
            ):
                calls_blocks.add(node.name)

    # `blocks` itself names the value in its own body; it is the rule, not a caller.
    constructs_verdict.discard("blocks")

    assert constructs_verdict, "the scan found nothing — it has stopped checking"
    assert constructs_verdict <= calls_blocks, (
        f"these reach an inconclusive verdict without asking `blocks`: "
        f"{sorted(constructs_verdict - calls_blocks)}"
    )


def test_evidence_is_frozen() -> None:
    """A reader cannot change what a later reader sees.

    Mutable, the step order would become load-bearing — and the order is the
    walk's business. Each reader decides its own step from evidence, and
    nothing else.
    """
    # Positional, so a field added to `Evidence` breaks this line rather than
    # silently defaulting — which is how #299's `verification` was caught before
    # it could ship as an optional the builder might forget to fill.
    ev = Evidence(Path("."), Path("."), "", False, False, "", False, "", False, 0, 0, None)
    with pytest.raises(dataclasses.FrozenInstanceError):
        ev.tasks_text = "changed"  # type: ignore[misc]


@pytest.mark.runs_mypy
def test_the_step_table_rejects_a_row_without_a_predicate(tmp_path: Path) -> None:
    """FR-003 is a type error, and this is what re-checks that it still is.

    The invariant was demonstrated by hand when #314 landed — a `_STEPS` row
    missing its reader reports `[dict-item]` — but nothing re-ran it, so
    replacing `Step` with a plain tuple or widening the annotation to
    `dict[str, tuple]` would pass the whole suite while spending the property
    the table was chosen for.

    Shelled rather than asserted in prose because the check *is* mypy. Marked so
    the cost is visible: this is seconds, where the rest of the file is
    milliseconds.
    """
    # Against the real annotation, not a scratch one. A module that declares its
    # own `dict[str, Step]` type-checks the same whatever `_pipeline` says, so
    # this asserts the table's own declaration first — re-annotating `_STEPS` as
    # `dict[str, tuple]` spends the property while leaving a scratch check green.
    tree = ast.parse(Path(_pipeline_source()).read_text())
    declared = next(
        ast.unparse(n.annotation)
        for n in ast.walk(tree)
        if isinstance(n, ast.AnnAssign)
        and isinstance(n.target, ast.Name)
        and n.target.id == "_STEPS"
    )
    assert declared == "dict[str, Step]", f"_STEPS is declared {declared}"

    module = tmp_path / "bad_table.py"
    module.write_text(
        "from wfctl._pipeline import Step, _AUTOMATIC\n"
        "from wfctl import _evidence\n"
        "rows: dict[str, Step] = {\n"
        '    "ok": Step("/x", _AUTOMATIC, _evidence.specify),\n'
        '    "bad": ("/y", _AUTOMATIC),\n'
        "}\n"
    )
    result = subprocess.run(
        [sys.executable, "-m", "mypy", "--no-error-summary", str(module)],
        capture_output=True, text=True, cwd=Path(__file__).parent.parent,
    )
    assert result.returncode != 0, "a row without a reader type-checked"
    assert "dict-item" in result.stdout, result.stdout


@pytest.mark.runs_mypy
def test_a_predicate_cannot_return_a_state_outside_the_four(tmp_path: Path) -> None:
    """FR-004, re-checked for the reason above.

    `State` narrows `str`, so widening it back — or annotating a reader's
    return as `tuple[str, ...]` — is invisible at runtime and to every other
    test here.
    """
    module = tmp_path / "bad_state.py"
    module.write_text(
        "from wfctl._evidence import Evidence, Assessment\n"
        "def broken(ev: Evidence) -> Assessment:\n"
        '    return Assessment("finished")\n'
    )
    result = subprocess.run(
        [sys.executable, "-m", "mypy", "--no-error-summary", str(module)],
        capture_output=True, text=True, cwd=Path(__file__).parent.parent,
    )
    assert result.returncode != 0, '"finished" type-checked as a state'
    assert "arg-type" in result.stdout, result.stdout


# --- review --------------------------------------------------------------------

REVIEWED = "3f2a1c9d0e1f2a3b4c5d6e7f8091a2b3c4d5e6f7"
C1, C2, C3, C4 = (f"{n}" * 40 for n in "1234")
ASK = (
    "  Before you mention this stop to the user, even beside another question, read each "
    "commit listed below (using `git show`). Then tell them:\n"
    "    1. What those commits change.\n"
    "    2. What could go wrong if they accept those commits without a review, including "
    "any problem you saw while reading.\n"
    "  Then ask whether they accept these commits without a review, and run "
    "`wfctl review sign-off` only once they authorize it:"
)


def _implemented(tmp_path: Path, coverage: HeadCoverage | None) -> Evidence:
    """Evidence whose `implement` reads done: every task closed, no definition
    of done blocking, and `coverage` as the review field."""
    return Evidence(
        spec_dir=tmp_path, repo_root=tmp_path, spec_text="", has_markers=False,
        spec_is_template=False, plan_text="", plan_is_template=False,
        tasks_text="- [x] T001 done\n", tasks_open=False, tasks_done=1, tasks_total=1,
        verification=None, review=coverage,
    )


def _coverage(
    pending: dict[str, tuple[str, ...]] | None = None,
    since: dict[str, str | None] | None = None,
    capped: tuple[str, ...] = (),
    error: str | None = None,
    remedy: str | None = None,
    cap: int | None = None,
    first: str | None = None,
    rounds_left_first: bool = False,
) -> HeadCoverage:
    return HeadCoverage(
        pending or {}, since or {}, capped, "refs/remotes/origin/main", error, remedy, cap,
        first, rounds_left_first,
    )


def test_review_is_pending_until_implement_is_done(tmp_path: Path) -> None:
    ev = dataclasses.replace(_implemented(tmp_path, None), tasks_open=True)

    assert _evidence.review(ev) == Assessment("pending")


def test_review_holds_on_an_error_with_its_remedy(tmp_path: Path) -> None:
    """A person has to fix the cause, so the reason blocks the step and the
    remedy names the fix rather than the panel, which fails the same way."""
    ev = _implemented(tmp_path, _coverage(error="can't read the review config: x", remedy="fix"))

    assert _evidence.review(ev) == Assessment(
        "in_progress", "can't read the review config: x", remedy="fix",
    )


def test_review_holds_on_a_group_with_no_rounds_left(tmp_path: Path) -> None:
    """`review start` refuses a capped group until a person approves, so the
    row blocks rather than sending an unattended run into that refusal."""
    ev = _implemented(tmp_path, _coverage(
        pending={"security": (C1,)}, since={"security": REVIEWED}, capped=("security",), cap=3,
    ))

    reading = _evidence.review(ev)

    assert reading.state == "in_progress"
    assert reading.reason == "security has used its 3 review rounds, so a person has to sign off"
    assert reading.display is None
    assert reading.remedy == f"{ASK}\n    security: {C1[:7]}"


def test_a_capped_review_names_every_commit_a_sign_off_would_accept(tmp_path: Path) -> None:
    """Two agents in the #1181 evaluation read only that a person had to sign
    off. They offered the sign-off without saying that four commits had no
    review, and took "Finish the review" as a yes. A group with rounds left is
    listed too, since the sign-off covers its commits as well."""
    ev = _implemented(tmp_path, _coverage(
        pending={"security": (C1, C2), "code": (C1, C2), "money": (C2,)},
        since={"security": REVIEWED, "code": REVIEWED, "money": C1},
        capped=("security", "code"), cap=1,
    ))

    assert _evidence.review(ev).remedy == (
        f"{ASK}\n    security, code: {C1[:7]} {C2[:7]}\n    money: {C2[:7]}"
    )


def test_review_with_only_the_first_group_capped_asks_for_its_own_sign_off(
    tmp_path: Path,
) -> None:
    """An unattended agent acts on the status remedy, not on `review start`'s
    refusal. An ordinary sign-off would also waive security and code, so a
    first group stuck at the cap gets the sign-off that skips it alone (c1 and
    c2 on #956)."""
    ev = _implemented(tmp_path, _coverage(
        pending={"rabbit": (C1,)}, since={"rabbit": None}, capped=("rabbit",), cap=3,
        first="rabbit",
    ))

    assert _evidence.review(ev).remedy == (
        "  If rabbit can't run, ask the user to sign off on rabbit alone: "
        "wfctl review sign-off --group rabbit --head <sha>"
    )


@pytest.mark.parametrize(
    ("capped", "first", "approval"),
    [
        (("security",), None, "wfctl review sign-off"),
        (("rabbit",), "rabbit", "wfctl review sign-off --group rabbit --head <sha>"),
        (("rabbit", "security"), "rabbit", "wfctl review sign-off"),
    ],
)
def test_a_capped_review_names_the_sign_off_its_remedy_names_as_its_approval(
    tmp_path: Path, capped: tuple[str, ...], first: str | None, approval: str,
) -> None:
    """#1009. Status reports this as attention kind `approval`, and the
    auto-continue hook names it when it lets the stop through. A different
    command from the remedy's would send the user to the wrong sign-off."""
    ev = _implemented(tmp_path, _coverage(
        pending={g: (C1,) for g in capped}, since={g: None for g in capped},
        capped=capped, cap=3, first=first,
    ))

    reading = _evidence.review(ev)

    assert reading.approval == approval
    assert approval in reading.remedy


def test_review_with_another_group_capped_beside_the_first_asks_for_the_ordinary_sign_off(
    tmp_path: Path,
) -> None:
    """The ordinary sign-off covers the first group too, so one sign-off
    releases every capped group at once."""
    ev = _implemented(tmp_path, _coverage(
        pending={"rabbit": (C1,), "security": (C1,)}, since={"rabbit": None, "security": None},
        capped=("rabbit", "security"), cap=3, first="rabbit",
    ))

    assert _evidence.review(ev).remedy == (
        f"{ASK}\n    rabbit, security: {C1[:7]}"
    )


def test_review_at_a_cap_of_zero_with_only_the_first_group_owed_asks_for_its_own_sign_off(
    tmp_path: Path,
) -> None:
    """A cap of 0 caps every pending group, and here the first group is the
    only one pending. The guard names the first group's own sign-off in that
    state, and status gave the ordinary one, so the two disagreed (c2 on
    #956)."""
    ev = _implemented(tmp_path, _coverage(
        pending={"rabbit": (C1,)}, since={"rabbit": None}, capped=("rabbit",), cap=0,
        first="rabbit",
    ))

    assert _evidence.review(ev).remedy == (
        "  If rabbit can't run, ask the user to sign off on rabbit alone: "
        "wfctl review sign-off --group rabbit --head <sha>"
    )


def test_review_at_the_cap_under_auto_approve_stops_for_the_maintainer(tmp_path: Path) -> None:
    """`maintainer-signs-unreviewed-commits` E7, at the unit. Once every group that
    owes commits is capped, auto-approve reads the cap as an attended run does,
    with the maintainer's sign-off as its approval, whatever `rounds_left_first`
    says. The row once left the reason out so the agent could sign off itself."""
    ev = _implemented(tmp_path, _coverage(
        pending={"security": (C1,)}, since={"security": REVIEWED}, capped=("security",), cap=4,
        rounds_left_first=True,
    ))
    ev = dataclasses.replace(ev, auto_approve=True)

    reading = _evidence.review(ev)

    assert reading.state == "in_progress"
    assert reading.reason == "security has used its 4 review rounds, so a person has to sign off"
    assert reading.approval == "wfctl review sign-off"


def test_review_at_the_cap_under_auto_approve_runs_the_groups_with_rounds_left_first(
    tmp_path: Path,
) -> None:
    """The skill finishes every group with rounds left before the maintainer
    decides. The row named only the capped group and pointed at the sign-off, which
    hid code's unreviewed commits (code review c4 on #905, run 002)."""
    ev = _implemented(tmp_path, _coverage(
        pending={"security": (C1,), "code": (C1, C2)},
        since={"security": REVIEWED, "code": REVIEWED},
        capped=("security",), cap=4, rounds_left_first=True,
    ))
    ev = dataclasses.replace(ev, auto_approve=True)

    reading = _evidence.review(ev)

    assert reading.reason is None
    assert reading.display == (
        f"code: 2 commits unreviewed since {REVIEWED[:7]}; then security has used its "
        "4 review rounds, and the maintainer decides"
    )


def test_a_shared_folders_cap_line_says_the_maintainer_decides(tmp_path: Path) -> None:
    """In a shared `WFCTL_STATE_DIR` the line comes from the folder's count, and
    it once left out who decides (#1232)."""
    ev = _implemented(tmp_path, dataclasses.replace(
        _coverage(
            pending={"security": (C1,), "code": (C1, C2)},
            since={"security": REVIEWED, "code": REVIEWED},
            capped=("security",), cap=4, rounds_left_first=True,
        ),
        shared={"security": CountPlace(4, 4, 4, None)},
    ))
    ev = dataclasses.replace(ev, auto_approve=True)

    reading = _evidence.review(ev)

    assert reading.display is not None
    assert reading.display.endswith(", and the maintainer decides")


def test_review_at_the_cap_under_auto_approve_runs_a_group_with_rounds_left_whatever_its_last_round_said(
    tmp_path: Path,
) -> None:
    """A blocker or an open run in a group with rounds left is that group's
    own, and its next round can clear either one. The row asked the user
    instead, which stopped an unattended run one round early (code review c1
    and c2 on #905, run 007)."""
    ev = _implemented(tmp_path, _coverage(
        pending={"security": (C1,), "code": (C1, C2)},
        since={"security": REVIEWED, "code": REVIEWED},
        capped=("security",), cap=4, rounds_left_first=True,
    ))
    ev = dataclasses.replace(ev, auto_approve=True)

    reading = _evidence.review(ev)

    assert reading.reason is None
    assert reading.display.startswith(f"code: 2 commits unreviewed since {REVIEWED[:7]}; then ")


def test_review_at_the_cap_under_auto_approve_needs_a_person_when_rounds_left_cant_run_first(
    tmp_path: Path,
) -> None:
    """If a capped group's last round reports a blocker, or its rounds ran
    somewhere this branch can't read, no round of another group changes that.
    The row once sent the run to code's next round anyway, so it spent rounds
    before it asked (code review c1 and c2 on #905, run 008)."""
    ev = _implemented(tmp_path, _coverage(
        pending={"security": (C1,), "code": (C1, C2)},
        since={"security": REVIEWED, "code": REVIEWED},
        capped=("security",), cap=4, rounds_left_first=False,
    ))
    ev = dataclasses.replace(ev, auto_approve=True)

    assert _evidence.review(ev).reason == (
        "security has used its 4 review rounds, so a person has to sign off"
    )


def test_review_at_a_cap_of_zero_under_auto_approve_still_needs_a_person(
    tmp_path: Path,
) -> None:
    """A cap of 0 means every change needs the maintainer, so the row keeps the
    person's remedy there under auto-approve too (record E4)."""
    ev = _implemented(tmp_path, _coverage(
        pending={"security": (C1,)}, since={"security": None}, capped=("security",), cap=0,
    ))
    ev = dataclasses.replace(ev, auto_approve=True)

    assert _evidence.review(ev).reason == "review.rounds is 0, so a person has to sign off"


def test_review_names_every_capped_group_together(tmp_path: Path) -> None:
    ev = _implemented(tmp_path, _coverage(
        pending={"security": (C1,), "code": (C1,)}, since={"security": None, "code": None},
        capped=("security", "code"), cap=2,
    ))

    assert _evidence.review(ev).reason == (
        "security, code have used their 2 review rounds, so a person has to sign off"
    )


def test_review_holds_at_a_cap_of_zero(tmp_path: Path) -> None:
    ev = _implemented(tmp_path, _coverage(
        pending={"security": (C1,), "code": (C1,)}, since={"security": None, "code": None},
        capped=("security", "code"), cap=0,
    ))

    assert _evidence.review(ev).reason == "review.rounds is 0, so a person has to sign off"


def test_review_is_done_when_no_group_has_unreviewed_commits(tmp_path: Path) -> None:
    assert _evidence.review(_implemented(tmp_path, _coverage())) == Assessment("done")


def test_review_in_progress_carries_no_reason_so_an_unattended_run_starts_the_panel(
    tmp_path: Path,
) -> None:
    ev = _implemented(tmp_path, _coverage(
        pending={"security": (C1, C2, C3, C4), "code": (C1, C2, C3, C4)},
        since={"security": None, "code": None},
    ))

    assert _evidence.review(ev) == Assessment(
        "in_progress", None, "security, code: not reviewed yet (4 commits)",
    )


def test_review_display_counts_from_the_newest_reviewed_commit(tmp_path: Path) -> None:
    ev = _implemented(tmp_path, _coverage(
        pending={"security": (C1,), "code": (C1,)},
        since={"security": REVIEWED, "code": REVIEWED},
    ))

    assert _evidence.review(ev).display == "security, code: 1 commit unreviewed since 3f2a1c9"


def test_review_display_gives_each_state_its_own_part(tmp_path: Path) -> None:
    """The console prints a step's note on the step's own line, so two states
    share that line, one part each."""
    ev = _implemented(tmp_path, _coverage(
        pending={"security": (C1, C2, C3, C4), "code": (C3, C4)},
        since={"security": None, "code": REVIEWED},
    ))

    assert _evidence.review(ev).display == (
        "security: not reviewed yet (4 commits); code: 2 commits unreviewed since 3f2a1c9"
    )


def test_build_evidence_reads_no_review_while_implement_is_not_done(tmp_path: Path) -> None:
    """The review reading costs git calls, so a branch earlier in the pipeline
    pays nothing for it (research R2)."""
    assert _evidence_for(tmp_path).review is None


# --- records_for_branch ------------------------------------------------------


def _for_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, design: str | None
) -> _contexts.Selection:
    """An arch root with a name list and two accepted records, and a spec root
    holding the branch's folder with `design` as its design.md, or no folder at
    all when `design` is None."""
    arch, specs = tmp_path / "arch", tmp_path / "specs"
    (arch / "domain").mkdir(parents=True)
    (arch / "domain" / "wfctl.md").write_text(
        "# wfctl\n\nState: accepted\nContexts: install-and-drift, session-continuity\n\n## Body\n"
    )
    (arch / "everywhere.md").write_text("---\nstatus: accepted\n---\n\n# E\n")
    (arch / "session.md").write_text(
        "---\nstatus: accepted\ngoverns: session-continuity\n---\n\n# S\n"
    )
    (arch / "draft.md").write_text("---\nstatus: proposed\n---\n\n# D\n")
    specs.mkdir()
    if design is not None:
        (specs / "700-x").mkdir()
        (specs / "700-x" / "design.md").write_text(design)
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(arch))
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(specs))
    return _evidence.records_for_branch(tmp_path, "700-x")


def test_records_for_branch_with_no_spec_folder_prints_every_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A branch's first session has no spec folder, so nothing says which
    contexts it changes, and every accepted record binds it."""
    selection = _for_branch(tmp_path, monkeypatch, None)

    assert sorted(r.slug for r in selection.records) == ["everywhere", "session"]
    assert selection.unlisted and not selection.narrowed


def test_records_for_branch_narrows_on_the_design_contexts_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The proposed record is never counted, so it is neither printed nor left
    out."""
    selection = _for_branch(tmp_path, monkeypatch, "# t\n\nContexts: install-and-drift\n")

    assert [r.slug for r in selection.records] == ["everywhere"]
    assert selection.left_out == 1
    assert selection.contexts == ("install-and-drift",)


def test_records_for_branch_reads_an_unreadable_design_as_no_contexts_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A design.md that isn't text can't say which contexts the branch lists,
    so the branch is treated as listing none rather than as narrowed."""
    _for_branch(tmp_path, monkeypatch, "")
    (tmp_path / "specs" / "700-x" / "design.md").write_bytes(b"\xff\xfe\x00bad")

    selection = _evidence.records_for_branch(tmp_path, "700-x")

    assert selection.unlisted and selection.left_out == 0


@pytest.mark.parametrize("given", [True, False], ids=["ev-given", "ev-built"])
def test_infer_steps_hands_every_reader_the_approval_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, given: bool,
) -> None:
    """The pre-open step reads the mode off `Evidence`, so the mode `build_report`
    read once has to reach the readers on both paths into the walk. A second
    read inside a reader could disagree with the one routing used (#809)."""
    seen: list[Evidence] = []

    def reader(ev: Evidence) -> Assessment:
        seen.append(ev)
        return Assessment("done")

    monkeypatch.setattr(_pipeline, "_STEPS", {"specify": _pipeline.Step("/x", "automatic", reader)})
    ev = _evidence_for(tmp_path)

    _pipeline._infer_steps(ev.spec_dir, tmp_path, ev if given else None, auto_approve=True)

    assert [e.auto_approve for e in seen] == [True]


def test_build_evidence_leaves_the_approval_mode_off(tmp_path: Path) -> None:
    """`build_evidence` never reads `mode.json`, so a caller that never asked
    about the mode reads as attended (research R2)."""
    assert _evidence_for(tmp_path).auto_approve is False


# --- the cap under auto-approve stops for the maintainer (#1232) ---------------------


def test_status_at_the_cap_under_auto_approve_asks_the_maintainer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C3 (`maintainer-signs-unreviewed-commits` E7). With every round used and
    clean last reports, status left `attention` unset so the agent could sign
    off, and an unattended run went on without the maintainer."""
    import json

    from tests._review_rounds import capped_under_auto_approve, review_cwd
    from tests.test_review_cli import run

    repo = review_cwd(tmp_path, monkeypatch)
    capped_under_auto_approve(tmp_path, repo, monkeypatch)

    result = run("status", "--json")

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["attention"] is not None, payload
    assert (payload["attention"]["kind"], payload["attention"]["step"]) == ("approval", "review")
    assert "agent-sign-off" not in result.output


def _status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, build: Callable[[Path], None]) -> dict:
    """`wfctl status --json` under auto-approve at the review step, after `build`
    runs the rounds."""
    import json

    from tests._review_rounds import at_the_review_step, review_cwd
    from tests.conftest import BRANCH_ID
    from tests.test_review_cli import run, state_of
    from wfctl import evidence

    repo = review_cwd(tmp_path, monkeypatch)
    at_the_review_step(tmp_path, monkeypatch)
    evidence.grant_auto_approve(state_of(tmp_path), True, BRANCH_ID)
    build(repo)
    result = run("status", "--json")
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def _security_capped(repo: Path, last: dict[str, str] | None = None) -> None:
    """One round of each group, then three more of security alone, so security
    is at 4 of 4 and code at 1 of 4, with a fix commit after them. `last` holds
    the findings of security's last round."""
    from tests._review_rounds import fix, round_of, rounds
    from tests.test_review import commit

    rounds(repo, 1)
    for n in range(3):
        commit(repo, f"security-{n}")
        round_of(repo, "security", last if n == 2 else None)
    fix(repo)


def _review_step(payload: dict) -> dict:
    return next(s for s in payload["steps"] if s["name"] == "review")


_CHOICES = (
    "wfctl review authorize rounds", "wfctl review authorize delivery", "wfctl review sign-off",
)


def test_status_under_auto_approve_needs_nobody_once_every_group_reviewed_the_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C9 (`maintainer-signs-unreviewed-commits` L2). The stop at the cap must not
    reach a branch whose every commit is reviewed, or an unattended run would
    wait for the maintainer with nothing to decide."""
    from tests._review_rounds import rounds

    payload = _status(tmp_path, monkeypatch, lambda repo: rounds(repo, 2))

    assert payload["attention"] is None, payload
    assert _review_step(payload)["state"] == "done"


def test_status_under_auto_approve_runs_a_group_with_rounds_left_before_the_cap_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C23 (FR-009). Security is capped on a clean round while code still has
    rounds. Code's next round may change what the maintainer sees, so the run
    goes on with it first, and stops only once every group that owes commits
    is capped."""
    from tests.test_review_cli import run

    payload = _status(tmp_path, monkeypatch, _security_capped)

    assert payload["attention"] is None, payload
    assert payload["next_command"] == "/fanning-out-code-review"
    started = run("review", "start", "code")
    assert started.exit_code == 0, started.output
    assert "round 2 of 4" in started.output.splitlines()[0]


def test_status_under_auto_approve_stops_on_a_blocker_once_every_group_is_capped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C24 (FR-004). A capped group never reviews the fix for its blocker, so the
    maintainer decides, and `review start` gives them the same three choices an
    attended run gets."""
    from tests._review_rounds import fix, rounds
    from tests.test_review_cli import run

    def build(repo: Path) -> None:
        rounds(repo, 4, code={"c1": "BLOCKER: the count is wrong"})
        fix(repo)

    payload = _status(tmp_path, monkeypatch, build)

    assert payload["attention"] is not None, payload
    assert (payload["attention"]["kind"], payload["attention"]["step"]) == ("approval", "review")
    refused = run("review", "start", "code")
    assert refused.exit_code == 1, refused.output
    for choice in _CHOICES:
        assert choice in refused.output


def test_status_under_auto_approve_stops_on_a_capped_blocker_before_other_rounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C25 (FR-004). Code still has rounds, but none of them can clear security's
    blocker, since security never runs again. Running code first would spend its
    round before the run stops for the maintainer anyway, so status stops the
    run now. `review start code` still starts a round for a person who asks
    for one, as it does in an attended run."""
    payload = _status(
        tmp_path, monkeypatch,
        lambda repo: _security_capped(repo, {"s1": "BLOCKER: anyone can sign off"}),
    )

    assert payload["attention"] is not None, payload
    assert (payload["attention"]["kind"], payload["attention"]["step"]) == ("approval", "review")
    assert _review_step(payload)["state"] == "in_progress"
