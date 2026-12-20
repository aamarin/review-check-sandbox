"""What each pipeline step reads, and what it concludes from it.

Separate from `_pipeline` because the two change for different reasons. The walk
— which step comes next, what cascades, how the payload is shaped — moves when
the pipeline's structure changes, which is rarely. What a step accepts as
evidence moves whenever someone decides a rung was too weak, which is four open
issues at the time of writing (#308, #309, #240, #299). Held in one module those
were the same diff, and a reviewer could not tell which half a change came from.

Every reader here has one signature — `(Evidence) -> Assessment` — so `_STEPS`
can hold it and the walk never names a step. The signature was extracted rather
than designed: `_implement_verdict` already returned a state and a reason, and
the six values in `Evidence` are the reads the walk already performed before its
loop began. `Assessment`'s third field arrived later, to carry the one string
that is not simply a reason.

`_pipeline` imports from here and never the reverse. The step table lives there
and holds these functions as values, so the arrow only points one way.
"""
from __future__ import annotations

import re
import shlex
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from collections.abc import Callable
from typing import TYPE_CHECKING, Literal, NamedTuple

from wfctl import (
    _completion, _design_exceptions, _plan_review, _review, _spec_store, core, tracker,
)
from wfctl.arch import RULED_ON, has_threat_model
from wfctl.core import arch_root, resolve_branch, spec_scan

if TYPE_CHECKING:
    from wfctl import arch as _arch
    from wfctl.arch import Record

# What reading one evidence source concluded. Three values rather than a bool
# because "the evidence says proceed" and "there was no evidence" are the two a
# bool collapses, and the rule below is the one place that distinction is spent.
Verdict = Literal["satisfied", "unsatisfied", "inconclusive"]

# Who owed the evidence. Closed rather than a bare `str`: the rule reads
# "promised or not", so an unrecognised source would take the ambient branch and
# proceed — a typo failing open on evidence somebody promised. mypy is not strict
# here, and a `str` parameter is the shape that hides it.
Source = Literal["repo-declared", "accepted-record", "ambient"]

# Sources someone undertook to produce. The repo declares its commands, the
# process accepts its records — so silence from one of these is a missing
# answer, not the absence of a question.
#
# `human` was the third, and #384 removed the only fact that named it: a person
# granting outward-facing authority. A variant nothing produces makes the rule
# below untestable through anything real, so it goes with the fact rather than
# waiting for a caller that no longer has a reason to exist.
_PROMISED: frozenset[Source] = frozenset({"repo-declared", "accepted-record"})


# The four names a step's position can take. A closed set rather than `str`
# because `pipeline-state-is-one-payload` writes these four out by hand and
# nothing checked them — a reader returning "finished" type-checked fine and
# rendered as an unknown glyph. `done` and `skipped` both advance the pipeline;
# `in_progress` and `pending` both hold it, and differ in whether anything ran.
State = Literal["done", "in_progress", "pending", "skipped"]

# Whether speckit-orchestrate may go on past a step or pass without a person.
# Defined here rather than in `_pipeline`, which declares each row's value,
# because a pass reader can also ask for a person on one reading
# (`Assessment.on_finish`), and `_pipeline` already imports from this module.
Continuation = Literal["automatic", "review_required"]


class Assessment(NamedTuple):
    """What one reader concluded: the state, why, and what to render.

    `reason` rather than a bool because the caller renders the string. It says
    what is wrong, and `state` says whether that holds the step. On an
    `in_progress` reading the two agree and the step is held. On a `done` or
    `skipped` one the reason is a warning, a problem found after the step's
    gate that holds nothing (`check-rework-loop`). That is safe because every
    reader that routes on a reason reads the current step's, and the current
    step is never `done` or `skipped`.

    `display` defaults to `None`, which means "the reason is what renders" —
    true of seven steps. `implement` is the eighth: it prefixes a task tally, so
    its display string carries something its reason cannot be recovered from, and the
    routing read wants the reason alone. Carried here rather than composed in the
    walk so the walk never has to know which step is the exception — that branch
    was the last `if name ==` left in it.

    `remedy` is the fix line printed under `reason`, the next thing to run about
    it. It need not clear the reason by itself: the architecture pass's lists
    everything wrong with a record, and the edit that follows is what clears it.
    A reader sets it only when it alone holds what the fix has to name. The
    architecture pass is the case: it knows which record failed at the moment
    it decides, and a fix built later from the reason's text would couple the
    fix to wording `_arch` owns and rewords freely
    (`docs/architecture/design/498-the-fix-line-travels-with-the-reason.md`).
    A warning is the other case. A finished step is never current, so no view
    prints its command, and the only fix a reader sees is the one its reader
    names, such as `run /speckit.clarify` under clarify's `scan never ran`.
    A reader that sets it also sets `reason`, since a fix with nothing to answer
    is not one.

    `on_finish` lets a pass reader hold one reading for a person while its
    other readings follow the pass's declared value. `None` means the
    declared value. The plan review is the case: only an open BLOCKER sends
    the `/plan-review` wrapper to edit `plan.md`, and that edit is what a
    person or a grant has to allow, so only that reading sets
    `review_required` (#946). A step reader's value is never read, since the
    step's own row decides that.

    `approval` is the command a person runs to clear a hold the agent can't,
    such as the review group's sign-off past its round cap. Status reports it
    as `attention` kind `approval`, which stops an unattended run
    (`1009-hold-names-person-approval`). A reader that sets it also sets
    `reason`. A hold the agent clears by itself, such as brainstorm waiting on
    a record, leaves it None.
    """

    state: State
    reason: str | None = None
    display: str | None = None
    remedy: str | None = None
    on_finish: Continuation | None = None
    approval: str | None = None

    def renders(self) -> str | None:
        """What a view shows for this step."""
        return self.reason if self.display is None else self.display


# What every step reads its evidence with.
EvidenceReader = Callable[["Evidence"], Assessment]


# The three values one readiness fact takes. A closed set for `State`'s reason —
# mypy is not strict here, so a derivation returning "missing" would type-check
# and render as an unknown glyph.
#
# Three words that appear in neither neighbouring vocabulary, deliberately.
# `State` grades a step and `Verdict` grades whether evidence could be read at
# all; borrowing either set here would make one of those rules look applicable to
# a question it does not answer. `n/a` in particular is not `inconclusive`:
# `inconclusive` means the evidence was owed and could not be read, and `n/a`
# means nothing owed it because the question does not arise on this branch.
FactValue = Literal["met", "unmet", "n/a"]


class Fact(NamedTuple):
    """One of the five questions that decide whether a branch is ready.

    A fact is about the *branch*, not about a step —
    `readiness-is-not-a-step-state` is the record, and the whole point of it is
    that a step state answers one question and these answer five. Three of the
    five are answerable with no spec dir at all.

    `detail` is never None. Every value has something to say — `met` names what
    was read, `unmet` names what is missing, `n/a` names why the question does
    not arise — and a nullable field would let a derivation answer without one,
    which is the state the issue was filed against one level up.
    """

    name: str
    value: FactValue
    detail: str


# The design step's display string when the boundary question went unanswered. Short
# because it sits inline in the step table; the two remedies are spelled out by
# `_pipeline.DESIGN_BLOCK_HELP`, which is formatted with a per-repo location.
# Here rather than there because it is what this module concludes; the help is
# how a view renders that conclusion.
DESIGN_BLOCK_REASON = "no architecture record for this change"

# The software design pass's display string when the level-3 question went
# unanswered, and the two answers to it. The pass builds its own remedy rather
# than handing `_pipeline._design_remedy` a second reason to key on, the same
# way `_judge_drawings` hands back its fix, so the help sits beside the reason
# instead of in `_pipeline`.
SOFTWARE_DESIGN_REASON = "no software design record for this change"
SOFTWARE_DESIGN_HELP = (
    "  Either record the structural choice this change makes — one file under:\n"
    "      {location}/\n"
    "  or state that it makes none:\n"
    '      wfctl step none brainstorm.software-design --reason "<why>"'
)

# The threat-baseline pass's reason when a branch writes a per-control threat
# model and the repository has no whole-system one committed. Before `spec.md`
# the reason shows as a display line, so the remedy shows only on the warning
# a branch past `spec.md` gets (`brainstorm_threat_baseline`). The remedy says
# the `step none` line is the user's, because `step none` has no check on who
# runs it and an unattended agent acts on remedies (FR-007b): an agent that
# declares the pass doesn't apply is grading its own work.
THREAT_BASELINE_REASON = "THREAT_MODEL.md isn't committed at the repository root"
THREAT_BASELINE_HELP = (
    "  Build and commit it:\n"
    "      /threat-baseline\n"
    "  If this repository keeps its baseline elsewhere, the user can say so.\n"
    "  This is the user's decision, not the agent's:\n"
    '      wfctl step none brainstorm.threat-baseline --reason "<why>"'
)

# The same pass when git can't read `HEAD`. Its own sentence, since
# `GIT_UNANSWERED_REASON` is about whether the branch wrote a record, and the
# pass asks that one too, earlier and of a different read. A repository with no
# commits yet isn't this case: `_baseline_committed` reads that as absent.
BASELINE_UNANSWERED_REASON = "git can't see whether THREAT_MODEL.md is committed"
BASELINE_UNANSWERED_HELP = (
    "  Check that `git ls-tree HEAD` runs in this repository, then run\n"
    "  `wfctl status` again."
)

# Where the pass looks for the baseline, relative to the repository root.
BASELINE_FILE = "THREAT_MODEL.md"

# Both brainstorm checks hold on this when git can't say whether the branch
# wrote a record. One reason for both, since it's the same question asked of
# two folders, and the remedy names the two settings that answer it for the
# repository: `trunk` for a repo whose base branch wfctl can't find, and
# `design_record_checks` for one whose arch root git can't see.
GIT_UNANSWERED_REASON = "git can't see whether this branch wrote a record"
GIT_UNANSWERED_HELP = (
    "  If this repo's base branch isn't main, master, or dev, name it in wfctl.json:\n"
    '      { "trunk": "<branch>" }\n'
    "  If wfctl.json already names one, run `wfctl check config` to see what's wrong.\n"
    "  If the architecture folder is outside the project, turn these checks off:\n"
    '      { "design_record_checks": "off" }'
)

# What both checks display once `design_record_checks` turns them off. A display
# string and never a reason: `collect_warnings` turns a finished pass's reason
# into a warning, and a repository that turned the checks off on purpose would
# otherwise be told so on every `status`.
CHECKS_OFF_REASON = "turned off by design_record_checks in wfctl.json"

# The architecture pass's display string when it finished without seeing what the
# branch committed (#508). Without a trunk there is no base to diff against, so
# only uncommitted records reach the drawing check. The pass gets this far only
# when an uncommitted record already answered the boundary question, since git
# can't answer without a trunk otherwise and `_architecture_answered` holds the
# branch on that (#648). It finishes rather than holding a second time, because
# `accept` refuses the drawing when a person rules on the record. Short enough
# that the pass's row fits 80 columns, since a wrapped line breaks under the
# step table and reads as a new row.
DRAWINGS_UNCHECKED = "no trunk found, so committed records were not checked"

# The tasks step's display string when its file holds no task (#308). Names the file
# rather than the step, because `status` prints it on the `tasks` row and "no
# tasks" there reads as a judgement about the work rather than about the artifact.
_TASKS_EMPTY_REASON = "tasks.md holds no task"


def blocks(verdict: Verdict, source: Source) -> bool:
    """Whether this verdict stops the step, given who owns the evidence.

    The gate does not decide this — see
    `docs/architecture/promised-evidence-blocks-on-silence.md`. A gate sees one
    transition and one source, which is how three gates here came to hold two
    policies without any of them being wrong. Whether anyone undertook to
    produce the evidence is a fact about its origin and reads the same at every
    gate, so it is answered once, here.

    Ambient evidence proceeds on silence because nothing promised it: a git fact
    that cannot be computed is not an answer the user can go and supply, and
    refusing on it stops a pipeline with no action that unblocks it. `decompose`
    is the caller that still passes `ambient`. The two brainstorm checks pass
    `repo-declared` (#648), because a repository can settle their git question
    itself, by naming its trunk or by turning the checks off with
    `design_record_checks`, and a check that let the branch through on silence
    stopped running with nobody told.
    """
    if verdict == "inconclusive":
        return source in _PROMISED
    return verdict == "unsatisfied"


@dataclass(frozen=True)
class Evidence:
    """The reads the walk already performed before its loop, given a name.

    Not everything the readers read, and deliberately not: `decompose` opens
    `delivery.md` and the tracker config inside itself, `implement` reaches a
    verification record and git through `verification_block`, and five readers
    `stat` their own artifact. Those stay deferred because `cascade` means most
    runs never reach them — what is gathered here is what the walk paid for
    unconditionally before this change, and nothing more.

    Frozen because a reader that mutated it would make the step order
    significant, and the order is the walk's business — a reader decides its
    own step from evidence and nothing else.

    `spec_dir` is a `Path` and not `Path | None`: the walk returns eight pending
    steps before building this, so no reader is ever reached without one and
    none carries a guard for it.
    """

    spec_dir: Path
    repo_root: Path
    # `spec.md` with fenced blocks, inline spans and HTML comments blanked, so a
    # spec that *documents* a marker or a heading — or has parked a section in a
    # comment — does not read as having one. Empty when the file is absent.
    spec_text: str
    has_markers: bool
    # Read off a projection that keeps HTML comments, because the marker that
    # answers this lives inside one — see `_still_the_template`. A bool and not
    # the second projection itself: the text would answer other questions too,
    # and every other question wants comments cut.
    spec_is_template: bool
    # `plan.md`, blanked the same way and for the same reason: since #309 the
    # plan reader reads its sections, and `plan-template.md` carries `#` lines
    # inside fenced blocks — so an unblanked read would count a section the
    # document only illustrates. Comments are cut here too, since #419. Empty
    # when the file is absent.
    plan_text: str
    # `spec_is_template`, asked of the plan. This is the one the check was
    # written for: `setup-plan.sh` copies the template, so the document this
    # step most often meets carries every required heading and no content.
    plan_is_template: bool
    tasks_text: str
    tasks_open: bool
    # The tally, taken beside the one read of the file rather than recomputed by
    # each of the two readers that need it (#308). `tasks_total` is zero for a
    # file that holds no task *and* for no file at all — `tasks_text` is what
    # tells those apart, and both readers check it first.
    tasks_done: int
    tasks_total: int
    # `verification_block`'s answer, read once. Deferred until #299, on the
    # argument that `cascade` means most runs never reach `implement` and the
    # read costs git — an argument that stopped holding the moment
    # `fact_definition_of_done` began asking the same question on every report.
    # Two calls per report was the actual cost of leaving it deferred, and
    # `build_report`'s own seam comment names that as the thing this collapse
    # exists to prevent.
    verification: str | None
    # Whether `verify` and `verify_light` are both valid non-empty lists, so a
    # held `implement` routes to `wfctl verify --light`. Defaulted so an
    # `Evidence` built by hand in a test keeps compiling.
    light_declared: bool = False
    # The state dir, where `plan_review` finds the `sign-off` events that are
    # the only source of a sign-off (research R8). None for a caller that has
    # no state dir to hand, and then no sign-off is seen, so a signed-off plan
    # reads stale there. That errs toward one more review, never toward one
    # skipped. Defaulted and last so an `Evidence` built by hand in a test keeps
    # compiling.
    agent_dir: Path | None = None
    # `_TasksOpen.uncopied`: the tasks read open only because the completion
    # record holds no copy. Defaulted for the same reason as `agent_dir`.
    uncopied_record: bool = False
    # The guard's reading of which groups haven't reviewed HEAD, through the
    # function the guard calls (`review-step-reads-guard-state`). None until
    # `implement` reads done, since it costs git calls a branch earlier in the
    # pipeline would pay for nothing (research R2).
    review: _review.HeadCoverage | None = None
    # The recorded "no spec" reason while it decides the route, which is only
    # while no spec artifact exists beside it. Defaulted for `agent_dir`'s
    # reason.
    no_spec: str | None = None
    # The first spec artifact sitting beside a recorded "no spec", which the
    # pipeline ignores and names in a warning so the stale file gets deleted.
    stale_no_spec: str | None = None
    # Whether the branch has a commit the trunk doesn't. Read only while a "no
    # spec" is in effect, since that branch has no task list to say whether
    # the work has started, and True otherwise.
    own_commits: bool = True
    # The approval mode `_infer_steps` was handed, set there before any reader
    # runs. `build_evidence` never reads `mode.json`, since `build_report`
    # already reads it once for routing, and a second read could disagree with
    # the first while the file is being written (research R2).
    auto_approve: bool = False
    # The last pre-open result and HEAD's (sha, dirty), read only once `review`
    # is done, since a branch earlier in the pipeline would pay two git calls
    # for nothing.
    pre_open: dict | None = None
    head_identity: tuple[str, bool] | None = None
    # What the `full-verify` pass reads, also only once `review` is done:
    # `full_readings`' three answers (why there's no full pass at HEAD, whether
    # a full run of today's list happened on HEAD's clean tree whatever its
    # outcome, and the short sha of a light pass at
    # HEAD), and whether the tracker reports an open PR for the branch.
    full_verification: str | None = None
    full_at_head: bool = False
    light_at_head: str | None = None
    open_pr: bool = False


def _file_exists(path: Path) -> bool:
    # `is_file()`, not `exists()`: a directory exists and generally reports a
    # nonzero `st_size` too, so `evidence` naming one would read `done` with
    # no file ever written — the promised artifact missing and nothing saying so.
    return path.is_file() and path.stat().st_size > 0


def build_file_exists_reader(evidence: str) -> EvidenceReader:
    """A reader that reports `done` once `evidence` exists — sugar for a
    declared pass, and the whole of what `wfctl.json` can express
    (`a-step-carries-sub-steps-one-level-deep`).

    Resolved against the feature directory, never the repository root: a path
    resolved against the root names one file for every branch, so the first
    branch to write it would leave the pass reading `done` on every branch
    after — a false `done` no later run corrects (research.md R3). An absolute
    path is used as given, the escape hatch for a committed artifact a
    repository wants shared across branches.
    """
    path = Path(evidence)

    def reader(ev: "Evidence") -> Assessment:
        target = path if path.is_absolute() else ev.spec_dir / path
        return Assessment("done" if _file_exists(target) else "in_progress")

    return reader


# The sections each artifact must carry for its step to pass. wfctl's own list,
# not one read from the template — `required-sections-are-wfctls`. Inference
# reads a spec directory and nothing else, and the template it would otherwise
# consult need not be installed in the repository under inspection: a repo that
# never ran `install-skills` has no `.specify/`, and neither answer to its
# absence is acceptable. `tests/test_pipeline_sections.py` holds these against
# the templates the same wheel ships, which is the condition the record accepted
# the coupling under — a rename fails the build here rather than changing a
# verdict in the field.
#
# Stems rather than whole lines. The template's own `_(mandatory)_` suffix
# reaches real specs verbatim, so a whole-line match would reject the corpus
# these were measured against. Template order, because the display string lists what
# is missing and that is the order the reader will look for them in.
_REQUIRED_SPEC_SECTIONS: tuple[str, ...] = (
    "User Scenarios & Testing",
    "Requirements",
    "Success Criteria",
    "Validation Strategy",
)

# `plan-template.md` marks nothing `_(mandatory)_`, so this is wfctl's choice
# from the headings that template does carry — which is why the drift test
# asserts the two halves differently, and says so in its own docstring.
#
# `Complexity Tracking` is carried by 23 of the 24 plans on disk and is still not
# here. The template's own line above that section reads "Fill ONLY if
# Constitution Check has violations that must be justified", so a plan with no
# violations is *instructed* to delete it — and requiring it would leave that
# author unable to clear the step by following the template they were given. A
# required list may be stricter than what authors happen to do; it may not
# contradict the document it is derived from.
_REQUIRED_PLAN_SECTIONS: tuple[str, ...] = (
    "Summary",
    "Technical Context",
    "Constitution Check",
    "Project Structure",
)

# The templates' own instruction to the author, which they also tell the author to
# delete: "ACTION REQUIRED: Replace the content in this section", inside an HTML
# comment. Its presence means the document is still the template.
#
# This exists because structure alone could not tell the two apart, and on the
# path the tool itself takes they are the same document: `setup-plan.sh` runs
# `cp plan-template.md plan.md`, so the first act of `/speckit.plan` creates a
# file carrying every required heading and nothing else. `spec.md` was already
# covered — its template ships `[NEEDS CLARIFICATION` markers and the marker
# check catches them — and the plan template has no equivalent, so a rung this
# step claimed was not reached in the one case that always happens.
#
# The string rather than `NEEDS CLARIFICATION`, which would have been the
# symmetric choice: three plans on disk discuss clarification markers in prose,
# so it rejects real work. No spec or plan on disk carries this one, and both
# templates do — which is the pair a placeholder marker needs.
#
# It lives inside an HTML comment, and since #419 `quoted_out` cuts those — so
# the check reads a projection of its own, `_still_the_template`, which blanks
# fences and keeps comments. A document quoting this constant inside a fence is
# discussing it, not carrying it.
TEMPLATE_PLACEHOLDER = "ACTION REQUIRED"

# Short, because they render inline in the step table beside the step's name.
UNWRITTEN_TEMPLATE = "still the template"

# clarify passed because a plan already exists, not because a scan ran.
CLARIFY_UNSCANNED = "scan never ran"

# tasks were written from a plan no review has read.
PLAN_UNREVIEWED = "no review recorded"

# A review step wrote its own artifact and left no scan file that shows the scan
# ran (`scans-live-in-spec-folder`). One text per way the file falls short, so the
# step that reruns knows which part to write.
SCAN_MISSING = "no scan file"
SCAN_NO_VERDICT = "scan file has no verdict"
SCAN_NO_ROWS = "scan file has no coverage rows"

# The `- Verdict:` line every scan section opens with, in `_evidence.Verdict`'s
# three values. MULTILINE so it matches in any section, since a plan review scan
# ends with `## Sign-off` sections that carry none.
_SCAN_VERDICT = re.compile(
    r"^-[ \t]+Verdict:[ \t]+(satisfied|unsatisfied|inconclusive)\b", re.MULTILINE
)
# A coverage row whose last cell opens with one of the four statuses. The last
# cell, because the first names the category and a category could start with
# one of the words. Analyze's measurement row carries a percentage, matches
# nothing, and needs no exception, since one matching row is enough.
_SCAN_ROW = re.compile(
    r"^\|.*\|[ \t]*(Clear|Resolved|Deferred|Outstanding)\b[^|]*\|[ \t]*$", re.MULTILINE
)


def scan_reason(spec_dir: Path, step: str) -> str | None:
    """Why the step's scan file doesn't show a scan ran, or None when it does.

    It reads the shape and never the verdict's value. Whether an `unsatisfied`
    scan should hold its step is a gate on what the scan found (#100), and this
    asks only whether one ran: a run told to choose its own answers leaves the
    same empty clarify result whether it scanned or not, and the coverage table
    is what a skipped run has no rows for.

    The whole file is read, not its last section. A plan review scan ends with
    a `## Sign-off` section after each sign-off, which has neither a verdict nor
    a table, so a last-section read would hold every signed-off plan.
    """
    scan = spec_scan(spec_dir, step)
    if not _file_exists(scan):
        return SCAN_MISSING
    return scan_text_reason(scan.read_text(errors="replace"))


def scan_text_reason(text: str) -> str | None:
    """What `scan_reason` finds missing from the text of a scan, or None."""
    if not _SCAN_VERDICT.search(text):
        return SCAN_NO_VERDICT
    if not _SCAN_ROW.search(text):
        return SCAN_NO_ROWS
    return None


def _scan_hold(spec_dir: Path, step: str, later_done: bool, command: str) -> Assessment | None:
    """The reading for a step whose own artifact is done, judged on its scan.

    None means the scan is there and complete, and the caller returns its own
    `done`.

    Held, the text goes in `display` and `reason` stays empty. A reason on the
    current step marks it blocked, and a blocked step is never automatic even
    under auto-approve, so an unattended run would stop where it should be sent
    back to rerun the step. Plan review already holds its pass this way.

    `later_done` is the next step's artifact. A feature planned before #598 may
    have no scan in its spec folder, or an incomplete one, so once the pipeline
    has moved past the step, a missing or incomplete scan is a warning, the
    same trade `clarify` already makes for a plan written before clarify
    existed.
    """
    reason = scan_reason(spec_dir, step)
    if reason is None:
        return None
    if later_done:
        return Assessment("done", reason, remedy=f"  run {command}")
    return Assessment("in_progress", None, reason)


def missing_sections(text: str, required: tuple[str, ...]) -> tuple[str, ...]:
    r"""Which of `required` the document does not carry, in the order given.

    `^##[ \t]+<name>(?!\w)` is `clarify`'s idiom for its own heading, reused
    rather than reinvented so the structural reads in this module cannot drift
    apart. MULTILINE anchors `^` to a line rather than the file. `[ \t]` rather
    than `\s` so a bare `##` line followed by the name on the next line is not a
    match. The lookahead rejects `## RequirementsTODO`, and also rejects
    `## Functional Requirements` — the second is the strictness the list was
    chosen for, and why three spec directories written before this pipeline
    existed do not satisfy it.

    `(?!\w)` and not `\b`, which is the same assertion only while every name
    ends in a word character. One ending in `)` or `_` — `Requirements (v2)`,
    say, after an upstream rename the constants were updated to follow — makes
    `\b` require a word character *next*, so the heading never matches, the
    drift test still passes because the strings agree, and `specify` becomes
    unpassable in the field. That is precisely the silent verdict change SC-004
    claims the build catches, arriving through the one door the build does not
    watch.
    """
    return tuple(
        name
        for name in required
        if not re.search(rf"^##[ \t]+{re.escape(name)}(?!\w)", text, re.MULTILINE)
    )


def _missing_reason(missing: tuple[str, ...]) -> str | None:
    """The held step's line, or None when nothing is missing.

    Names them rather than counting them: the reader fixes the artifact without
    opening it, which is what the display slot is for. Template order comes
    from the constant, so the list reads in the order the document declares.
    """
    return f"missing: {', '.join(missing)}" if missing else None


def _uncommented(line: str, inside: bool) -> tuple[str, bool]:
    """One line with its HTML-comment spans cut out, and the state after it.

    Carries `inside` across lines because a comment is the one quoting shape
    here that a line cannot answer alone: `<!--` on its own line makes every
    line after it inert until `-->`, which is exactly the shape a reader uses
    to park a section of a record without deleting it.

    Scanned rather than matched by regex. `re.DOTALL` over the whole document
    would work and cannot run here — `core.walk_markdown` has already split the text, and
    re-joining it to run one regex would put fenced lines back in front of a
    matcher that must not see them.
    """
    out: list[str] = []
    while True:
        if inside:
            _, closed, line = line.partition("-->")
            if not closed:
                return "".join(out), True
            inside = False
        else:
            before, opened, line = line.partition("<!--")
            out.append(before)
            if not opened:
                return "".join(out), False
            inside = True


def _blanked(text: str, *, comments: bool) -> str:
    """Fenced blocks and inline spans blanked always, HTML comments on request.

    `comments` is a parameter because two readers of the same file want opposite
    answers out of it. "Is this heading written" says no to a section parked
    inside `<!-- -->` — parking a section is how an author keeps the text
    without publishing it. "Is this still the template" has to say *yes* to
    `ACTION REQUIRED`, which both templates ship inside a comment, so a
    comment-cutting projection reads every untouched copy as written work.

    The comment cut runs last, after both quoting shapes have been blanked. A
    document that *illustrates* `<!--` — inside a fence or inside backticks —
    must not open one, and this module's opening contract says such documents
    are the common case rather than the exotic one. Run the cut first and a
    quoted opener swallows every line to the next `-->` or to the end of the
    file, which is the failure the whole projection exists to prevent, arriving
    by a new route.

    Two consequences of that order, both deliberate. A `-->` quoted inline no
    longer closes a comment that is genuinely open — a departure from HTML, and
    the right answer for a projection whose subject is what a document quotes.
    And an *unpaired* backtick before `<!--` still opens one, which is the same
    residual the inline-span rule below already carries.

    The two shapes are resolved in one pass rather than two, and whichever opens
    first wins the lines after it. Two passes cannot express that: fences have to
    run first so a `<!--` shown inside a block never opens a comment, and
    comments have to run first so a ``` shown inside a comment never opens a
    block — a circle, and `core.walk_markdown` resolving every fence up front is the half
    of it that used to ship. A parked section holding a fence whose closer
    carries an info string left that fence open past the `-->`, and every heading
    in the rest of the document was blanked, so the artifact could never pass.

    Which shape is open governs the parse for *both* settings; `comments` picks
    only whether the cut text or the uncut text is emitted. That is why
    `_uncommented` runs either way. Letting the settings disagree about the parse
    would put `ACTION REQUIRED` behind a fence for one reader and not the other,
    and the two would drift with nothing asserting on the difference.
    """
    out: list[str] = []
    marker: str | None = None
    commented = False
    for line in text.splitlines():
        if marker is not None:
            # A fenced line is blanked whole, so a comment opened inside one
            # never begins: `commented` is deliberately left untouched here.
            out.append("")
            if core.closes_fence(line, marker):
                marker = None
            continue
        if not commented:
            # A fence marker sits within three leading spaces, so nothing on the
            # line can precede it — being inside a comment at the *start* of the
            # line is the whole of the test.
            marker = core.opens_fence(line)
            if marker is not None:
                out.append("")
                continue
        body = re.sub(r"`[^`\n]+`", "", line)
        cut, commented = _uncommented(body, commented)
        out.append(cut if comments else body)
    return "\n".join(out)


def _still_the_template(text: str) -> bool:
    """Whether this document is an untouched copy of the template it came from.

    A function rather than a `TEMPLATE_PLACEHOLDER in ev.spec_text` at each call
    site, because the projection it reads is not the one the other checks read:
    this one keeps HTML comments, and `quoted_out` has cut them since #419.

    Fences and inline spans are still blanked, for the reason they always were —
    a document quoting this constant is discussing the check, not failing it.
    """
    return TEMPLATE_PLACEHOLDER in _blanked(text, comments=False)


def quoted_out(text: str) -> str:
    """Markdown with its fenced blocks, HTML comments and inline spans blanked.

    An artifact that *documents* a syntax must not read as using it — a spec
    showing what a clarification marker looks like has no marker, and a
    `tasks.md` showing what a task line looks like holds no task. Every artifact
    read here quotes the rules it is checked against, so that is the common case
    rather than the exotic one.

    Fences come from `core.walk_markdown` and not from a regex of our own. The regex this
    replaced was a fourth private implementation in a package whose one fence
    walker exists because three modules each carrying their own answered
    differently — and it failed open on the three shapes that matter: `~~~`
    fences, a ```-block nested inside a ````-fence, and an unclosed fence. Each
    let an *illustrated* heading or marker read as a written one, which since
    #309 decides whether a step passes rather than only how a marker is counted.

    Lines are blanked rather than dropped so line structure survives: `^##` under
    MULTILINE is what the callers match with, and deleting lines would join a
    fenced block's neighbours into one.

    Inline spans stay a local regex. `_md` answers a question about lines and
    this one is within a line; `[^`\n]+` excludes newline so an unpaired
    backtick cannot swallow the rest of the file.

    HTML comments are the third shape and arrived last (#419): a `## Diagram`
    parked inside `<!-- -->` was read as a heading the record carried, so a note
    nobody meant to publish took an error row.

    Every caller wants that except the template-placeholder check, which is why
    the projection itself lives in `_blanked` and this is one of its two
    settings. `_still_the_template` is the other.
    """
    return _blanked(text, comments=True)


def task_tally(tasks_text: str) -> tuple[int, int]:
    """How many tasks are ticked, and how many there are.

    One spelling for the four readers that need it — `_tasks_open`, the `tasks`
    reader, the tally `implement` displays, and the tally `wfctl step complete`
    prints for the copy it records. The count is what they would each have
    written out, and #262 is what two hand-written copies of a tasks reader
    cost.

    A total of zero is not the same fact as an empty string, and the difference
    is #308: no file means the step has not run, and a file with no box in it
    means the step ran and wrote down no task. Callers that need to tell those
    apart read `tasks_text` themselves.

    Counted over the text with code quoted out, because the total now gates an
    automatic step: an example box inside a fence would otherwise be a task, and
    a file whose only box is a worked example would clear the step it documents.
    Matched anywhere on the line rather than at a list bullet — real files write
    `**Checkpoint**: [X] T006 …`, and anchoring to `- [ ]` loses those.
    """
    text = quoted_out(tasks_text)
    done = len(re.findall(r"\[x\]", text, re.IGNORECASE))
    return done, done + len(re.findall(r"\[ \]", text))


class _TasksOpen(NamedTuple):
    open: bool
    # The tasks read open only because a completion record with no copy cannot
    # vouch for the incomplete ones. `implement` names that case, since it is
    # mostly a story that shipped before the copy existed, and an automatic
    # re-run of `/speckit.implement` there redoes finished work unattended.
    uncopied: bool = False


def _tasks_open(tasks_text: str, spec_dir: Path) -> _TasksOpen:
    """Whether the tasks are still open, by the two routes `implement` reads as
    finished: every box ticked, or the completion record that says so over one
    left open.

    Only the tasks. A caller asking whether *implementation* is finished wants
    this and `verification_block` — a definition of done gets the last word over
    both routes here (#69), and a caller that negates this alone has skipped it.

    A file holding no box at all takes neither route. It was read as the first
    one — nothing was left open, because nothing was written down — and that is
    what carried `implement` to its verification read at `0/0 done` having
    proved nothing (#308). Zero ticked out of zero is the absence of evidence,
    not evidence of completion.

    A function rather than a local, because a local answers the reads inside
    `_infer_steps` and cannot reach `next_step_content`, which spelled the
    reader with the boxes alone and routed a story whose definition of done
    had not passed straight back to `/speckit.implement` with `auto: true`
    (#262). The completion record exists precisely for the story whose boxes
    are not a reliable signal, so dropping it inverts the case it was written
    for.

    The record carries a copy of the task list as it stood when the step
    finished, and only an incomplete task the copy does not account for
    reopens the step (#264). Read by existence, the record went on closing the
    tasks after the story gained one, and nothing ever removed it. A record
    with no copy, which is every one written before the copy existed, says
    nothing about which tasks it covered, so it closes the tasks only when
    every box is ticked, and says so in `uncopied`. Neither reading consults a
    modification time: a restore from `specs-trunk` gives every file the same
    one.

    Takes the text rather than reading it, so a caller that already holds it
    decides from one read. The walk reads `tasks.md` for its own tally, and a
    second read inside here let the tally and this answer come from two versions
    of a file an implementing agent may be rewriting.
    """
    done, total = task_tally(tasks_text)
    record = spec_dir / _completion.RECORD
    if _file_exists(record):
        if not total:
            # A list with no task has nothing to reopen, under either shape of
            # record. `tasks` reads `skipped` over the same pair.
            return _TasksOpen(False)
        try:
            copy = _completion.copy_of(record.read_text())
        except (OSError, UnicodeDecodeError):
            copy = None
        if copy is None:
            return _TasksOpen(done < total, uncopied=done < total)
        return _TasksOpen(bool(_completion.new_incomplete(tasks_text, copy, quoted_out)))
    if total:
        return _TasksOpen(done < total)
    # No box anywhere. An absent file is not this function's question — the
    # readers that care read `tasks_text` and report `pending` before asking —
    # so the remaining case is the file that exists and holds no task.
    return _TasksOpen(bool(tasks_text))


def task_counts(spec_dir: Path | None) -> dict[str, int]:
    """The two counts a `start` or `resume` event carries, so `wfctl measure`
    can tell new tasks from fixes (`step-events-carry-task-counts`).

    A box the completion record covers isn't incomplete, since a finished
    `implement` can leave one unticked. Empty with no readable `tasks.md`, so
    the event says nothing rather than zero.
    """
    if spec_dir is None:
        return {}
    try:
        text = (spec_dir / "tasks.md").read_text()
        done, total = task_tally(text)
        incomplete = 0
        if _tasks_open(text, spec_dir).open:
            incomplete = total - done
            record = spec_dir / _completion.RECORD
            copy = _completion.copy_of(record.read_text()) if _file_exists(record) else None
            if copy is not None:
                new = _completion.new_incomplete(text, copy, quoted_out)
                incomplete = sum(new.values())
    except (OSError, UnicodeDecodeError):
        return {}
    return {"tasks_total": total, "tasks_incomplete": incomplete}


# The Issue Grouping Map, and the `|---|---|` line markdown puts under every
# table header. Rows are read by position — the lines after that separator, and
# the first cell of each — rather than by matching header labels. Both halves of
# that are the template's contract (`delivery-plan-template.md`): it fixes
# `Issue` as the leading column, and a label-driven scan would count the header
# row itself, whose `Issue` cell carries no key, as a row that failed.
_ISSUE_MAP_SECTION = re.compile(
    r"^#{1,6}[ \t]+Issue Grouping Map\b(?P<body>.*?)(?=^#{1,6}[ \t]|\Z)",
    re.MULTILINE | re.DOTALL | re.IGNORECASE,
)
_TABLE_SEPARATOR = re.compile(r"^\|[\s:|-]+\|$")


def _unkeyed_issues(text: str, key_pattern: str) -> int | None:
    """How many rows of a delivery plan promise an issue that does not exist yet.

    The Issue Grouping Map is authored with placeholder keys and filled in once
    the issues are created. What it waits on is the creation rather than this
    step, which since #240 runs unattended — a run whose host refuses the create
    writes the plan, files a block, and stops before the tracker. An unkeyed row
    is therefore a legitimate mid-decompose state; what was wrong was reading it
    as a finished one (#8).

    None means there is nothing here to judge — no map, or a map with no rows. A
    delivery plan predating the table is not evidence that issues are missing, so
    it goes on reading `done`.

    The key is looked for in the `Issue` cell alone, never across the whole row.
    `speckit-orchestrate` searches whole rows, but it is matching one key it
    already holds; here the `Closes With` cell carries `PR #4`, which would
    answer for the `_(TBD)_` beside it and hand back the state this exists to catch.
    """
    section = _ISSUE_MAP_SECTION.search(text)
    if section is None:
        return None

    rows: list[str] = []
    past_separator = False
    for line in (ln.strip() for ln in section.group("body").splitlines()):
        if _TABLE_SEPARATOR.match(line):
            past_separator = True
        elif not past_separator:
            continue
        elif line.startswith("|"):
            rows.append(line)
        else:
            break

    if not rows:
        return None

    # Anchored. Searching the cell, `_(TBD)_ (Issue 1)` satisfies the default
    # `\d+` on the `1` and the placeholder reads as a created issue; the template
    # mandates the key *lead* the cell, so matching from the front is reading the
    # contract rather than tightening it.
    #
    # Compiled exactly as configured, with the optional `#` taken off the cell
    # instead of wrapped around the pattern. `speckit-orchestrate` spells this
    # `#?{key_pattern}`, and building that here is what a repo cannot survive: a
    # pattern opening with an inline flag — `(?i)PROJ-\d+` — compiles alone, so
    # `load_key_pattern` hands it over, and then dies as `#?(?:…)` on "global
    # flags not at the start". Not a misread state; `wfctl status` exits on a
    # traceback for every feature that has a delivery plan.
    key = re.compile(key_pattern)

    def keyed(row: str) -> bool:
        # GitHub keys are written `#251` in prose; a `PROJ-123` never takes one.
        cell = row.split("|")[1].strip().removeprefix("#")
        return key.match(cell) is not None

    return sum(1 for row in rows if not keyed(row))


def verification_block(repo_root: Path) -> str | None:
    """Why `implement` cannot be complete, or None if nothing blocks it.

    Returns the *first* matching reason, in the order below. Where two hold at
    once the earlier one wins, and the order is chosen so the reason a user can
    act on is named ahead of the one they would only reach after fixing it: a
    failed run on a moved commit reports the failure, not the staleness.

    A repository with no definition of done is never blocked — that is the whole
    degrade path (FR-002), and it must cost nothing, so the config read happens
    before anything touches git.

    Public because the `implement` step is not the only place this answer is
    wanted. It is the only place that *has* one: a change `design-levels` sends
    around the pipeline reaches no `implement` step, so until #236 nothing asked
    this question about it. Takes `repo_root` alone and resolves the branch
    itself, which is what lets a caller with no spec dir call it at all.
    """
    from wfctl import _verify

    commands, errs = _verify.load_config(repo_root)
    if errs:
        return "definition of done is malformed — run `wfctl verify`"
    if not commands:
        return None

    agent_dir = _branch_agent_dir(repo_root)
    full = _verify.load_record(agent_dir)
    light = light_list(repo_root)
    if light is None:
        # Before any git call, as today: a branch nobody has verified pays
        # nothing to be told so.
        if full is None:
            return "unverified — run `wfctl verify`"
        return _record_block(full, commands, *_verify.code_identity(repo_root))

    # A record of a list nobody declares any more counts as absent here, so a
    # changed list falls through to asking for a new light pass.
    light_rec = _verify.load_light_record(agent_dir)
    full = full if full is not None and full["command"] == commands else None
    light_rec = light_rec if light_rec is not None and light_rec["command"] == light else None
    sha, dirty = _verify.code_identity(repo_root)
    for rec in (full, light_rec):
        if rec is not None and _record_block(rec, rec["command"], sha, dirty) is None:
            return None
    # The light record first, since the light run is the one the agent was just
    # told to run. Both name `--light`, because a light pass is all `implement`
    # needs.
    at_head = [
        (kind, rec) for kind, rec in (("light", light_rec), ("full", full))
        if rec is not None and rec["sha"] == sha
    ]
    for kind, rec in at_head:
        if _inconclusive(rec):
            return f"{kind} run inconclusive — re-run `wfctl verify --light`"
        if rec["exit"] != 0:
            return f"{kind} run {_failed_text(rec)}"
    if at_head:
        return f"stale — verified at {sha[:7]}, tree has uncommitted changes"
    return f"light pass needed at {sha[:7]} — run `wfctl verify --light`"


def light_list(repo_root: Path) -> list[list[str]] | None:
    """The light list when one is in use, or None.

    In use means `verify` and `verify_light` are both valid non-empty lists. A
    missing, empty, or malformed light list leaves every reader on today's
    full-only path, so a typo in the optional list never changes what
    `implement` needs.
    """
    from wfctl import _verify

    commands, errs = _verify.load_config(repo_root)
    if errs or not commands:
        return None
    light, _ = _verify.load_light_config(repo_root)
    return light or None


def _branch_agent_dir(repo_root: Path) -> Path:
    """The branch's state dir, read without creating it: `check-body` and
    `status` both land here, and neither should leave a state dir behind on a
    branch wfctl was never run on."""
    from wfctl.core import resolve_agent_dir, resolve_branch

    return resolve_agent_dir(repo_root, resolve_branch(repo_root), create=False)


def _inconclusive(record: dict) -> bool:
    # The rule, not a second copy of it. A run whose tree moved underneath it
    # produced no verdict, and `wfctl.json` is the repo undertaking to produce
    # one — so this blocks by `promised-evidence-blocks-on-silence`, and it
    # blocks for the reason stated there rather than for a reason local to here.
    # Wired through `blocks` so the two gates cannot drift again: changing the
    # rule has to change both, because there is one rule.
    return blocks("inconclusive" if record["inconclusive"] else "satisfied", "repo-declared")


def _failed_text(record: dict) -> str:
    # Name the commands, not just the count: SC-006 requires a blocked user to
    # learn which one failed from `status` alone.
    failed = [shlex.join(c) for c in record["failed"]]
    return (
        f"failed — {len(failed)} of {len(record['command'])} "
        f"at {record['sha'][:7]}: {', '.join(failed)}"
    )


def _record_block(record: dict, commands: list[list[str]], sha: str, dirty: bool) -> str | None:
    """Why one record isn't a pass of `commands` at `sha` on a clean tree.

    The order of the reasons lives here alone, so the any-pass and full-pass
    answers can't drift apart in it.
    """
    if _inconclusive(record):
        return "inconclusive — re-run `wfctl verify`"
    if record["exit"] != 0:
        return _failed_text(record)
    if record["command"] != commands:
        return "stale — definition of done changed since it was verified"
    if record["sha"] != sha:
        return f"stale — verified at {record['sha'][:7]}, HEAD is {sha[:7]}"
    if record["dirty"] or dirty:
        return f"stale — verified at {record['sha'][:7]}, tree has uncommitted changes"
    return None


def design_block(spec_dir: Path, repo_root: Path) -> str | None:
    """Why the design step cannot be complete, or None if nothing blocks it.

    Shaped like `verification_block` on purpose: both are a step's own evidence
    read, both report through inference, and the payload carries the reason.
    The previous shape returned `bool` to `cli`, which refused the transition
    beside the payload rather than in it — so `status` named a command `next`
    then refused, and `speckit-orchestrate` carried a prose workaround for the
    disagreement. `pipeline-state-is-one-payload` already forbids a fact
    computed inside a view; this is that fact moved back.

    Reported on the design step rather than at the transition out of it, but
    still scoped to that one transition: a step whose boundary question went
    unanswered has not finished, which is the same thing `verification_block`
    says about `implement` and needs no second mechanism to say it. Once
    `spec.md` exists the pipeline is past the boundary and the gate is done —
    see the guard below, which is the old `_AFTER_DESIGN` condition in the terms
    this arm already speaks.

    A record anywhere under the arch root answers, whatever its status: a
    `proposed` record still means the question was put. `design/` is excluded
    rather than counted — it holds level-3 records, which govern one feature and
    are barred from drawing a boundary, and #121 item 3 lands one in every such
    branch diff.

    `non_record_subtrees` is excluded for the stronger version of that reason: a
    level-3 record at least *decided* something, while a scan file reports what a
    review step covered and an implementation note says why a mechanism was
    picked inside a boundary already settled. Counted, either satisfies the one
    gate whose whole question is whether the boundary was ever put — and both
    land on branches that never put it.

    What it does not check is whether the record is *about* this change, or
    whether a declaration is true. Neither has an objective test, and FR-010a
    settles the point: the purpose is to stop the question going unanswered, not
    to catch a wrong answer.
    """
    if not _file_exists(spec_dir / "design.md"):
        return None
    held = _architecture_answered(spec_dir, repo_root)
    return None if held is None else held[0]


class ContextGap(NamedTuple):
    """Why a branch is paused on the contexts it lists, and whether git's
    silence is part of the reason.

    `git_silent` is True when the gap is a context nobody answered and git can't
    list the branch's records, so the context may have a record that isn't
    visible. It is a fact and not a verdict: what silence means is `blocks`'s to
    say, and `context_hold` is where it is asked (PR-012).
    """

    reason: str
    remedy: str
    git_silent: bool


def context_hold(gap: ContextGap) -> tuple[str, str] | None:
    """The reason and remedy a check holds on, or None when the gap lets the
    branch through.

    Only git's silence can let a gap through, when `blocks` says a
    `repo-declared` check doesn't stop on it. A silent gap holds with git's own
    reason and fix, since the branch can't answer a question git can't ask.
    """
    verdict: Verdict = "inconclusive" if gap.git_silent else "unsatisfied"
    if not blocks(verdict, "repo-declared"):
        return None
    if gap.git_silent:
        return GIT_UNANSWERED_REASON, GIT_UNANSWERED_HELP
    return gap.reason, gap.remedy


def _level_records(
    repo_root: Path, arch: Path, level: "_design_exceptions.Level"
) -> "tuple[Path, list[Record]]":
    """The folder a level's records live in, and the ones this branch added or
    changed there. Level 2 is the arch root and level 3 is `design/`. A record the
    branch deleted is listed by git and has no file, so it isn't returned."""
    from wfctl import arch as _arch
    from wfctl.core import DESIGN_DIR, records_on_this_branch

    if level == _design_exceptions.SOFTWARE_DESIGN:
        folder = arch / DESIGN_DIR
        slugs = set(records_on_this_branch(repo_root, folder, skip=_arch.redraw_only))
        return folder, [r for r in _arch.load_records(folder) if r.slug in slugs]
    return arch, list(branch_records(repo_root, arch).values())


def context_answers(
    repo_root: Path, spec_dir: Path, level: "_design_exceptions.Level"
) -> list[str]:
    """The `<context>: no — <reason>` lines for the done row, or none when the
    repo has no name list or the branch lists no contexts."""
    from wfctl import arch as _arch

    arch = arch_root(repo_root)
    listed = _arch.listed(spec_dir)
    if _arch.names(arch) is None or not listed:
        return []
    _, records = _level_records(repo_root, arch, level)
    return _design_exceptions.answers(listed, records, spec_dir, level)


def records_for_branch(repo_root: Path, branch: str) -> "_arch.Selection":
    """The accepted records that bind `branch`, as `_arch.select` picks them.

    `arch context` and the session report's `Records` line both call this, so
    the records one prints and the count the other gives can't disagree. It
    reads the same `Contexts` line the design checks read, from the spec folder
    the branch resolves to, so an epic's sub-issue narrows by the epic's list.
    No spec folder reads as no list.
    """
    from wfctl import arch as _arch

    arch = arch_root(repo_root)
    accepted = _arch.in_force(_arch.load_records(arch))
    return _arch.select(_arch.names(arch), listed_for_branch(repo_root, branch), accepted)


def listed_for_branch(repo_root: Path, branch: str) -> tuple[str, ...] | None:
    """The contexts `branch` lists in its design.md, read from the spec folder
    the branch resolves to, or None with no spec folder. `records_for_branch`
    and the `Views` block both narrow by it, so the records and the views a
    session start shows can't follow two different lists."""
    from wfctl import arch as _arch
    from wfctl.core import resolve_spec_dir

    spec_dir = resolve_spec_dir(branch, repo_root)
    return _arch.listed(spec_dir) if spec_dir is not None else None


def checks_contexts(spec_dir: Path, arch: Path) -> bool:
    """Whether the per-context check applies: the domain page lists names and the
    branch has a `design.md` to list its contexts in. Every reader asks this one
    function, so a repo without a list, or a branch before `design.md`, keeps the
    general check everywhere at once."""
    from wfctl import arch as _arch

    return _file_exists(spec_dir / "design.md") and _arch.names(arch) is not None


def context_gap(
    repo_root: Path, arch: Path, spec_dir: Path, level: "_design_exceptions.Level"
) -> ContextGap | None:
    """The first thing keeping this branch from answering every context it lists,
    or None when each one has a record that governs it or a "no".

    Returns the gap and not a verdict, so each reader passes it to
    `context_hold` and none decides what git's silence means for itself.

    The one function the architecture pass, the software design pass, and the
    session summary's Boundary line all call, so they can't disagree about a
    branch (#652). It lives here and not in `_design_exceptions.pause` because it asks git
    which records the branch changed, and `pause` doesn't call git.

    Level 2 reads the records in the arch root and level 3 the ones under
    `design/`. Git's silence applies only to a context nobody answered: a missing
    line or an unknown name pauses whatever git says, since no record could
    answer either. Whether git can list the branch is decided from the trunk and
    the arch root, not from `touched_on_this_branch`, which also reports False
    for a branch whose one uncommitted change is elsewhere and would then call a
    committed governing record missing.
    """
    from wfctl import arch as _arch
    from wfctl.core import arch_location, is_in_tree, trunk_branch

    known = _arch.names(arch)
    if known is None:
        return None
    folder, records = _level_records(repo_root, arch, level)
    gap = _design_exceptions.pause(
        known, spec_dir, records, level, location=arch_location(folder, repo_root)
    )
    if gap is None:
        return None
    visible = trunk_branch(repo_root) is not None and is_in_tree(arch, repo_root)
    return ContextGap(gap.reason, gap.remedy, gap.unanswered and not visible)


def _architecture_answered(spec_dir: Path, repo_root: Path) -> tuple[str, str | None] | None:
    """Whether the boundary question was put and answered — a record touched
    on this branch, a boundary exception in the spec folder, or a later step
    having already run.

    Split out of `design_block` rather than inlined in both callers:
    `design_block` only reaches this once `design.md` exists, which is exactly
    the read order `design.md` itself flagged as backwards — an architecture
    record answers this regardless of whether the design document has been
    written yet, and `brainstorm_architecture` (the pass) and `brainstorm`
    (the step's own `pending`-vs-`done` read, before any pass runs) both need
    that answer without design_block's `design.md` guard.

    The `spec.md` escape carries over unconditionally, though: "advance past
    the design step" is one transition, and a gate that stayed up through
    plan, tasks and implement would refuse work that already answered by
    moving on — true of the whole step and of this one pass alike, whether or
    not `design.md` was ever written.
    """
    if _file_exists(spec_dir / "spec.md"):
        return None

    from wfctl import arch as _arch
    from wfctl.core import (
        DESIGN_DIR, decided_on_this_branch, design_record_checks, non_record_subtrees,
    )

    # Off reads as answered, for `brainstorm`'s own `pending` read as much as for
    # the pass: a repository that turned the checks off has said no record is
    # coming from git, so a branch with nothing in it starts at `design-doc`.
    # Ahead of the boundary exception, since the per-context check below runs
    # ahead of it and has to be skipped when the checks are off.
    if not design_record_checks(repo_root)[0]:
        return None

    # With a name list and a `design.md`, each listed context needs its own
    # answer, so a branch-wide boundary exception or a record about another
    # context can't pass the branch (FR-005a). Nothing after this runs. The
    # hold goes through `context_hold`, which asks `blocks` what git's silence
    # means, and the general check below keeps every repo without a list.
    arch = arch_root(repo_root)
    if checks_contexts(spec_dir, arch):
        gap = context_gap(repo_root, arch, spec_dir, _design_exceptions.ARCHITECTURE)
        return None if gap is None else context_hold(gap)

    # Before git, because the exception is an answer that doesn't depend on it:
    # one file read, and a git that can't say whether a record was touched has
    # nothing to add to a branch that already said none was.
    if _design_exceptions.boundary(spec_dir) is not None:
        return None

    # Three states in, three states out. `decided_on_this_branch` returns `None`
    # for "git cannot answer", as `touched_on_this_branch` does, and also reads a
    # branch whose only change is a redraw as unanswered, since a redraw decides
    # nothing (FR-026).
    touched = decided_on_this_branch(
        repo_root, arch, [*non_record_subtrees(arch), arch / DESIGN_DIR], _arch.redraw_only
    )
    verdict: Verdict = (
        "inconclusive" if touched is None else "satisfied" if touched else "unsatisfied"
    )
    # `repo-declared`, not `ambient`: a repository can settle git's silence
    # itself, by naming its trunk or by turning the checks off, so letting the
    # branch through would hide a check that stopped running. `blocks` decides
    # what the silence means, and only then does the verdict pick the reason
    # (`promised-evidence-blocks-on-silence`).
    if not blocks(verdict, "repo-declared"):
        return None
    if verdict == "inconclusive":
        return GIT_UNANSWERED_REASON, None
    return DESIGN_BLOCK_REASON, None


# What each reader proves (#300, epic #100 scope 5). The rungs, weakest first:
# 1 an artifact was written; 2 the artifact has structure; 3 known questions were
# addressed, syntactically; 4 promised external objects exist; 5 executable
# completion criteria passed; 6 a decision has authority; 7 integration was approved.
#
# Rungs are not the five facts above, and the two vocabularies are kept apart on
# purpose (#299). A rung grades how strongly *one reader* proves something
# about *its own step*; a fact is one of five questions about the branch. Only
# rungs 6 and 7 line up one-to-one, with `fact_architecture_accepted` and
# `fact_integration_authorized` — the two no reader here reaches. Rungs 1
# through 5 are all evidence that a step's artifacts were written and how well,
# which is a single fact, so a stated mapping would be right about two rows and
# wrong about five.
#
# Beside the readers by `knowledge-placement`: a fact about one file belongs to
# that file, and this is a fact about the functions below. It sat in `_pipeline.py`
# until #314, when the functions moved and it did not — which is exactly the drift
# its own closing line warns about.
#
# The two conditions that hold over all eight are facts about the *walk*, not about
# any reader, and they are stated in `_pipeline.py` where the walk is.
#
#   brainstorm  1 + 2, and a gesture at 6 rather than 6 itself: a design doc exists and
#               git says some path under `<arch>/` outside `design/` changed on this
#               branch — an edit to a descriptive view, or a deletion, counts as
#               readily as a new record — or git could not say, which proceeds
#               (`ambient`). 2 is every proposed record the branch touched carrying
#               what `accept` requires of it, which `_arch.accept_problems` lists
#               and this comment deliberately does not.
#               Never checked to be about this change, and not read at all once
#               `spec.md` exists.
#   specify     1 + 2 + 3. `spec.md` carries every section in
#               `_REQUIRED_SPEC_SECTIONS`, is not still its own template, and has
#               no marker left. Nothing under a heading is read, so 2 is the
#               heading and not its contents.
#   clarify     2 + 3. A `## Clarifications` heading, and no marker left; nothing
#               under the heading is read. `skipped` where `plan.md` exists and the
#               heading does not, warning `scan never ran`, because that pass
#               is on the plan's existence and not on evidence a scan happened.
#   plan        1 + 2. `plan.md` carries every section in `_REQUIRED_PLAN_SECTIONS`
#               and is not still its own template — which structure alone cannot
#               tell, since `setup-plan.sh` makes the file by copying the
#               template. Never 3: a plan has no marker to carry.
#   tasks       2. `tasks.md` is non-empty and holds at least one checkbox (#308).
#               Never 3: what a task says is not read, and neither is whether it
#               is ticked — a file of open boxes finishes this step. `skipped`
#               where the completion record stands over a file with no box.
#   analyze     1. `checklists/analysis-report.md` is non-empty.
#   decompose   1, and a claim of 4 rather than 4 itself: `delivery.md` is non-empty,
#               and where a tracker is configured and it carries an Issue Grouping
#               Map, every row names a key — read from the delivery plan's own prose,
#               so the plan asserts its issues exist rather than the tracker
#               confirming it. Stops blocking once the tasks read closed, and
#               `skipped` where no plan exists and they already have. #100 scope 5
#               records this as rung 4 since #8; it does not reach one.
#   implement   5, or 1 + 3 where the repo declares no definition of done (FR-002):
#               the tasks read closed, and a repo-declared verification passed
#               against this tree.
#
# `blocks` is consulted four times, by the readers whose evidence has an
# inconclusive state to judge — `implement` and brainstorm's two record checks as
# `repo-declared`, `decompose` as `ambient`. `tasks` reads inside its file and
# still reaches none: the file is read or it is absent, and one holding no task
# is `unsatisfied`, which stops the step whoever owed the evidence. The other
# four read a file that is there or is not.
# `decompose` was the exception until #314: it resolved two of its own readings —
# no tracker configured, and a plan carrying no map or no rows — without reaching
# the rule. Both still proceed; they now proceed because `blocks` says so.
#
# Two steps run automatic over a rung that sits below the flag, and neither is a
# gap left open. #283 settled `brainstorm` on reversibility. #240 settled
# `decompose` on a narrower claim: the part of that step which reaches people is
# creating the issues, and what stands in front of that is the host's own
# permission layer, which wfctl neither reads nor overrides (#384) — never this
# flag. What the rung has to carry is therefore only the local half. A blocked step is
# never automatic whatever the table says (`next_step_content`), which is what an
# unkeyed map still stops.
#
# What it does not stop is either `ambient` reading above, and the second changed
# company when the flag moved: a `delivery.md` whose Issue Grouping Map is absent
# or misspelled reads `done`, and the run carries on to `implement`. The states
# either side of the flip are identical — a step reading `done` was never a pause
# — but the plan is now written with nobody there to see it come out malformed.
# Accepted on the ground the reading itself stands on: a plan predating the map
# and one written wrong are one file to this check, and refusing both strands
# every feature written before the map existed.
#
# Nothing pins these lines to the readers they describe — re-read the function
# before trusting one.


def fact_artifacts_written(ev: Evidence | None) -> Fact:
    """Did this feature's steps write their artifacts? Owner: the spec dir.

    Reads `Evidence`'s three texts and no step's conclusion. That distinction is
    the feature: the readers read these same three files, and reading their
    *verdicts* instead would be the collapse `readiness-is-not-a-step-state`
    undoes.

    Takes `Evidence | None` because `_infer_steps` builds none when no spec dir
    resolved. An empty `Evidence` would have served the type and not the answer —
    three empty strings cannot be told from a feature directory holding three
    empty files, and those are different states.

    Stops at the three `Evidence` gathers. Reaching further — `delivery.md`, the
    checklists — means re-implementing readers that own those reads, and
    `Evidence` is this repo's own definition of what the walk already paid for.
    """
    name = "artifacts written"
    if ev is None:
        return Fact(name, "unmet", "no spec dir for this branch")
    # The branch recorded that it needs no spec, so the three aren't missing,
    # and `unmet` would contradict a finished story.
    if ev.no_spec is not None:
        return Fact(name, "n/a", "no spec recorded")
    written = {"spec.md": ev.spec_text, "plan.md": ev.plan_text, "tasks.md": ev.tasks_text}
    missing = [n for n, text in written.items() if not text]
    if missing:
        return Fact(name, "unmet", "missing " + ", ".join(missing))
    return Fact(name, "met", ", ".join(written))


def fact_definition_of_done(repo_root: Path, blocked: str | None) -> Fact:
    """Did the repo's own check pass on this tree? Owner: `wfctl.json` + the record.

    `blocked` is `verification_block`'s answer, handed in rather than asked for.
    That is a hoist and not a derivation from a step: the string comes from this
    fact's own owner, and the alternative — calling it here as well — ran the
    same git and record reads twice per report, which is what `build_report`'s
    seam comment says the seam exists to prevent.

    `verification_block` holds every reason this can be unmet, in the order a
    user can act on. What it cannot say is the difference between "passed" and
    "there was nothing to run": both are `None`, because a repo with no
    definition of done is never blocked (FR-002) and that degrade path must cost
    nothing.

    So the config is asked here, for exactly that distinction, and it is not a
    second opinion — `load_config` returning no commands and no errors is the
    same first branch `verification_block` already took before it touched git.

    The record is read once more for the sha it verified against. That is a
    second read of one small file and not a second inference: the verdict is
    already decided, and this only asks which tree it was decided about.
    """
    from wfctl import _verify

    name = "definition of done"
    commands, errs = _verify.load_config(repo_root)
    if not commands and not errs:
        return Fact(name, "n/a", "no definition of done declared")

    if blocked:
        return Fact(name, "unmet", blocked)

    agent_dir = _branch_agent_dir(repo_root)
    record = _verify.load_record(agent_dir)
    if light_list(repo_root) is None:
        sha = record["sha"][:7] if record else ""
        return Fact(name, "met", f"passed at {sha}" if sha else "passed on this tree")

    # With a light list in use, the fact says which kind passed and never what
    # the PR still needs. That would take review's state and the tracker's
    # answer, and no fact reads another owner's answer
    # (`readiness-is-not-a-step-state`). The `full-verify` row says it instead.
    #
    # Each detail names the commit its record verified, not a HEAD read after
    # `blocked` was decided, since a commit in between would put a pass on a
    # commit nothing verified.
    head, dirty = _verify.code_identity(repo_root)
    if record is not None and _record_block(record, commands, head, dirty) is None:
        return Fact(name, "met", f"full pass at {record['sha'][:7]}")
    light_rec = _verify.load_light_record(agent_dir)
    light = light_list(repo_root)
    passed = (
        light_rec is not None and light_rec["command"] == light
        and light_rec["exit"] == 0 and not _inconclusive(light_rec)
    )
    sha = (light_rec["sha"] if light_rec and passed else head)[:7]
    return Fact(name, "met", f"light pass at {sha}; no full pass at HEAD")


def branch_records(
    repo_root: Path, arch: Path, *, added_only: bool = False
) -> dict[str, Record]:
    """The level-2 records this branch added or modified, by slug, or with
    `added_only` only the ones the branch base does not have.

    One listing for the two readers that ask it, `fact_architecture_accepted`
    and the design gate's drawing check. Built twice, the two would drift on
    which records count, and a record the gate judged and the fact never listed
    is a branch held for a reason nothing else on screen names.

    The gate asks for `added_only` and the fact does not, so the gate judges a
    subset of what the fact lists, and that direction is safe. The gate enforces
    drawing rules that are newer than most records in a repo, and a branch
    fixing a typo in an old proposed record would otherwise be held until that
    record's drawing was redone. The fact asks whether a person ruled on what
    the branch decided, and an edit to a record is a decision all the same.

    Every subdirectory is excluded, not only `non_record_subtrees`. A record is
    a direct child of the arch root, since `load_records` globs one level, and
    the listing matches on bare stems. So a file under `design/` or `scans/`
    sharing a stem with a top-level record would read as that record being
    touched, and the gate would hold the branch on a drawing it never changed.
    `non_record_subtrees` alone cannot say this: `design/` is left out of it on
    purpose, because a level-3 record is a decision `records_on_this_branch`
    has to list for its other caller.

    A listing, so "git could not be asked" and an arch root outside the tree
    both come back empty. A caller that has to tell those apart asks
    `touched_on_this_branch` first, as the fact does.
    """
    from wfctl import arch as _arch
    from wfctl.core import non_record_subtrees, records_on_this_branch

    subdirs = [p for p in arch.iterdir() if p.is_dir()] if arch.is_dir() else []
    slugs = set(
        records_on_this_branch(
            repo_root,
            arch,
            exclude=[*non_record_subtrees(arch), *subdirs],
            added_only=added_only,
            # A redraw decides nothing, so neither the design gate nor the
            # `architecture accepted` fact counts it (FR-026).
            skip=_arch.redraw_only,
        )
    )
    return {r.slug: r for r in _arch.load_records(arch) if r.slug in slugs}


def refused_record(repo_root: Path, agent_dir: Path) -> str | None:
    """The first proposed record on this branch, by slug, that the agent's
    accept would refuse, or None when the agent can accept every one.

    Status reads this under auto-approve to report an approval at the current
    step (#1009). Without it, an unattended run goes on to pre-open, where the
    worktree guard refuses the PR while any branch record is proposed, and
    stops there with nothing saying why.

    It asks the same three questions the agent's accept asks, in a form that
    needs no network:

    1. Whether the branch base had the record. The agent's accept refuses any
       record that was on the trunk, and a record the base has is one the
       branch edits rather than adds.
    2. Whether a grant stands behind the mode. With the mode on and no grant,
       the agent's accept refuses every record.
    3. Whether `agent_accept_blocker` names a reason, such as a threat model,
       a testing policy, or a record it supersedes.

    The base is read from git here, while the agent's accept reads the
    trunk's remote ref. A clone with no `origin/HEAD` can make the two
    disagree, and the guard's refusal before the PR remains the backstop.
    """
    from wfctl import arch as _arch
    from wfctl.core import branch_id, is_in_tree, resolve_branch
    from wfctl.evidence import newest_is_grant

    arch = arch_root(repo_root)
    if not is_in_tree(arch, repo_root):
        return None
    proposed = {
        slug: r for slug, r in branch_records(repo_root, arch).items() if r.status == "proposed"
    }
    if not proposed:
        return None
    granted = newest_is_grant(agent_dir, branch_id(repo_root, resolve_branch(repo_root)))
    added = branch_records(repo_root, arch, added_only=True)
    every = _arch.load_records(arch)
    for slug in sorted(proposed):
        if (
            not granted or slug not in added
            or _arch.agent_accept_blocker(proposed[slug], every) is not None
        ):
            return slug
    return None


# A `## Session` heading in a scan file, one per scan session
# (`writing-a-scan-file`).
_SCAN_SESSION = re.compile(r"^## Session\b", re.MULTILINE)
# A coverage row whose status cell is `Outstanding`, with its first cell, the
# category, captured.
_SCAN_OUTSTANDING = re.compile(
    r"^\|[ \t]*([^|]*?)[ \t]*\|(?:.*\|)?[ \t]*Outstanding\b[^|]*\|[ \t]*$", re.MULTILINE
)


def scan_outstanding(spec_dir: Path, step: str) -> list[str]:
    """The category of every `Outstanding` row in the newest session of the
    step's scan file, in file order.

    Only the newest session counts, since a later session can settle a
    question an earlier one left open, and `writing-a-scan-file` appends
    sessions rather than replacing them. A missing or unreadable scan file
    reads as nothing outstanding, since `scan_reason` already reports it.
    """
    scan = spec_scan(spec_dir, step)
    try:
        text = scan.read_text(errors="replace")
    except OSError:
        return []
    starts = [m.start() for m in _SCAN_SESSION.finditer(text)]
    newest = text[starts[-1]:] if starts else text
    return [m.group(1) for m in _SCAN_OUTSTANDING.finditer(newest)]


def fact_architecture_accepted(repo_root: Path) -> Fact:
    """Has a human ruled on what this branch decided? Owner: the record's `status`.

    Scoped to the branch and never to the projection. The repository-wide answer
    is a different question: a repo holding one un-accepted record would report
    every branch blocked forever, including branches that decided nothing, and a
    permanently false value is not a fact about the branch.

    Three states in, three states out. `records_on_this_branch` returns an empty
    list for "nothing touched", for "git could not be asked" and for an arch root
    outside the tree, and reading all three as the first is the same collapse this
    feature exists to undo, one level down. So the question is put to
    `touched_on_this_branch`, whose three states say which — and the git-failed
    one goes through `blocks` as `accepted-record`, so it blocks for the reason
    `promised-evidence-blocks-on-silence` gives and not one invented here.

    An arch root outside the working tree is not that case and must not borrow its
    answer. Nothing failed: git is being asked about a path it does not track, and
    a repo that keeps its records elsewhere would otherwise read unmet forever.

    `branch_records` decides which records count, and the design gate asks it
    too, so every record the gate holds the branch on is one this fact lists.

    Unmet is `proposed`, a status outside the closed set, or a record the
    branch amended that the user hasn't accepted since, not "anything but
    accepted". A branch that supersedes a record leaves it `superseded`, which a
    person decided; holding that branch would mean holding it forever.
    """
    from wfctl.core import is_in_tree, non_record_subtrees, touched_on_this_branch

    name = "architecture accepted"
    arch = arch_root(repo_root)
    if not is_in_tree(arch, repo_root):
        return Fact(name, "n/a", "records are kept outside this repository")

    touched = touched_on_this_branch(repo_root, arch, exclude=non_record_subtrees(arch))
    if touched is None:
        return Fact(name, "unmet", "git cannot say what this branch changed")
    if not touched:
        return Fact(name, "n/a", "no level-2 record on this branch")

    records = branch_records(repo_root, arch)
    if not records:
        # Touched something under the arch root, and none of it a record the
        # projection reads — a level-3 record, a view, a declaration. The
        # question this fact asks was not put, and naming the level is what tells
        # that apart from the branch that touched nothing at all.
        return Fact(name, "n/a", "no level-2 record on this branch")

    # The status beside every slug, met and unmet alike. Dropped on the met side
    # it read `accepted` for a record a human had *rejected*, under a label
    # saying accepted — a ruling, so not waiting, and not the same thing.
    amended = _amended_records(repo_root, records)
    named = ", ".join(
        f"{s} (amended, not accepted since)" if s in amended
        else f"{s} ({records[s].status or 'unreadable'})"
        for s in sorted(records)
    )
    waiting = [s for s, r in records.items() if r.status not in RULED_ON or s in amended]
    return Fact(name, "unmet" if waiting else "met", named)


def _amended_records(repo_root: Path, records: dict[str, Record]) -> set[str]:
    """The records the worktree guard holds as amended and not accepted since.

    The same comparison the guard makes, against each record's copy where the
    branch left the trunk, so the fact and the guard agree on which records
    wait for the user. Not `needs_reaccept`, which reads the whole `Log`: the
    trunk already holds accepted records whose last line is `amended`, and
    those would read unmet on every branch that touched them.

    Empty when git can't name the trunk or the merge base. The fact above has
    already asked git what the branch changed, and an amendment it can't
    compare is one the guard refuses on its own run.

    Only records whose status a person ruled on. The guard lists a proposed or
    unreadable record by its status, and so does the fact, from the text
    `parse_record` already read, which is empty for a file it couldn't decode.
    """
    from wfctl import arch as _arch
    from wfctl.core import trunk_branch, trunk_merge_base

    trunk = trunk_branch(repo_root)
    base = trunk_merge_base(repo_root, trunk) if trunk else None
    if base is None:
        return set()
    found: set[str] = set()
    for slug, record in records.items():
        if record.status not in RULED_ON:
            continue
        try:
            rel = record.path.resolve().relative_to(repo_root.resolve()).as_posix()
        except ValueError:
            continue
        shown = subprocess.run(
            ["git", "-C", str(repo_root), "show", f"{base}:{rel}"],
            capture_output=True, text=True, encoding="utf-8", errors="surrogateescape",
        )
        if shown.returncode != 0:
            continue
        if _arch.AWAITING in _arch.amendment_problems(shown.stdout, record.body):
            found.add(slug)
    return found


def fact_records_committed(repo_root: Path) -> Fact:
    """Are this checkout's records the ones a new worktree would load? Owner: git.

    A record accepted in the main checkout and left uncommitted reached nobody
    else for a week, because every worktree branched from the last commit loaded
    the old copy (#180). `/start-session` printed the file daily, and the line was
    read past. As a fact it reaches `wfctl status` and the JSON payload that
    `/start-session` reads, through the same path as the three before it.

    It reports and does not refuse. An uncommitted record is the normal state
    while a branch is still writing one, so refusing on it would stop design work
    to report something nobody did wrong.

    Scoped to the working tree, unlike the fact above. "Architecture accepted"
    asks what this branch decided, and the edit that caused #180 sat in a
    checkout whose branch had decided nothing.
    """
    from wfctl import arch as _arch
    from wfctl.core import is_in_tree, uncommitted_records

    name = "records committed"
    arch = arch_root(repo_root)
    if not is_in_tree(arch, repo_root):
        return Fact(name, "n/a", "records are kept outside this repository")

    pending = uncommitted_records(repo_root, arch)
    if pending is None:
        return Fact(name, "unmet", "git cannot say whether records are committed")
    if pending:
        return Fact(name, "unmet", f"{len(pending)} uncommitted: " + ", ".join(pending))
    if not _arch.load_records(arch):
        return Fact(name, "n/a", "no records in this repository")
    return Fact(name, "met", "all committed")


def fact_plan_findings_decided(ev: Evidence | None) -> Fact:
    """Did anyone decide each open MAJOR plan finding? Owner: the agent that
    resolves the review, whose decisions are in the round's record.

    An open MAJOR doesn't hold the plan review pass, so the pass can read
    `done` with one nobody looked at (#1182). This reports it and holds
    nothing, since whether it should is #100's to decide. It reads the report
    and the record rather than the pass, so it answers the same before the pass
    is done.
    """
    from wfctl.evidence import FindingsRefused, undecided_majors

    name = "plan findings decided"
    if ev is None or not (ev.spec_dir / _plan_review.REPORT_NAME).is_file():
        return Fact(name, "n/a", "no plan review report")
    try:
        waiting = undecided_majors(ev.spec_dir)
    except FindingsRefused as e:
        said = e.problems[0]
        if not said.startswith("can't read"):
            said = f"can't read {_plan_review.REPORT_NAME}: {said}"
        return Fact(name, "unmet", said)
    if not waiting:
        return Fact(name, "met", "every open MAJOR finding has a disposition")
    said = "finding has" if len(waiting) == 1 else "findings have"
    return Fact(name, "unmet", f"{len(waiting)} open MAJOR {said} no disposition: {', '.join(waiting)}")


def facts(
    ev: Evidence | None, repo_root: Path, verification: str | None,
) -> tuple[Fact, ...]:
    """The five, in the fixed order a consumer may index rather than search.

    The order runs from what the branch produced outward to what a human has
    ruled on, and then to whether that ruling has landed. A fourth fact once read
    the outward-action grant, and #384 removed it because wfctl never owned "may
    this command run". The host's permission layer does, and refuses before
    wfctl's process exists (`wfctl-records-outward-actions-and-never-gates-them`).
    `records committed` took the slot in #180, appended rather than inserted so
    that a consumer indexing the first three still reads the same facts. `plan
    findings decided` was appended after it in #1182 for the same reason. Fixed and
    never filtered: a consumer reading a short list learns nothing, where one
    reading no `facts` key at all learns that this wfctl predates the question.

    Five calls, five owners, and none of them is passed another's answer. That
    is the constraint `readiness-is-not-a-step-state` exists to hold, and this
    signature is where a future fact would have to break it visibly.
    """
    return (
        fact_artifacts_written(ev),
        fact_definition_of_done(repo_root, verification),
        fact_architecture_accepted(repo_root),
        fact_records_committed(repo_root),
        fact_plan_findings_decided(ev),
    )


def build_evidence(
    spec_dir: Path, repo_root: Path, agent_dir: Path | None = None
) -> Evidence:
    """Read once, for all eight readers.

    Public because the walk calls it, and because it is the only way to make an
    `Evidence` that reflects the disk — a caller assembling one by hand is
    writing a fixture, which is fine and is not this.

    Both file reads happen here rather than inside the readers that want
    them. `tasks.md` is read by three steps and `spec.md` by two, and an
    implementing agent may be rewriting either while `status` runs — so two
    readers reading the same file could disagree about it inside a single
    inference, and the payload would carry both answers.
    """
    tasks_md = spec_dir / "tasks.md"
    tasks_text = tasks_md.read_text() if _file_exists(tasks_md) else ""

    # Blank the quoting shapes before matching, so an artifact that *documents* a
    # marker or a heading doesn't read as having one. One helper for all of them
    # (#308): a spec documenting a marker and a tasks file documenting a task line
    # are the same hazard.
    spec_md = spec_dir / "spec.md"
    spec_raw = spec_md.read_text() if _file_exists(spec_md) else ""
    spec_text = quoted_out(spec_raw)

    plan_md = spec_dir / "plan.md"
    plan_raw = plan_md.read_text() if _file_exists(plan_md) else ""
    plan_text = quoted_out(plan_raw)

    done, total = task_tally(tasks_text)
    tasks_open = _tasks_open(tasks_text, spec_dir)
    ev = Evidence(
        spec_dir=spec_dir,
        repo_root=repo_root,
        spec_text=spec_text,
        spec_is_template=_still_the_template(spec_raw),
        plan_text=plan_text,
        plan_is_template=_still_the_template(plan_raw),
        # templates emit `[NEEDS CLARIFICATION: <question>]`, so the bracketed
        # literal `[NEEDS CLARIFICATION]` never matches a real marker — match the prefix
        has_markers="[NEEDS CLARIFICATION" in spec_text,
        tasks_text=tasks_text,
        tasks_open=tasks_open.open,
        tasks_done=done,
        tasks_total=total,
        verification=verification_block(repo_root),
        light_declared=light_list(repo_root) is not None,
        agent_dir=agent_dir,
        uncopied_record=tasks_open.uncopied,
        no_spec=_design_exceptions.spec_in_effect(spec_dir),
        stale_no_spec=(
            _design_exceptions.spec_artifact(spec_dir)
            if _design_exceptions.spec(spec_dir) is not None else None
        ),
    )
    # The branch is looked up only on the two paths that need it, so a branch
    # earlier in the pipeline pays for no extra git call.
    if ev.no_spec is not None:
        ev = replace(
            ev, own_commits=_review.has_own_commits(repo_root, resolve_branch(repo_root)),
        )
    if implement(ev).state != "done":
        return ev
    ev = replace(
        ev, review=_review.pending_at_head(repo_root, resolve_branch(repo_root), for_status=True),
    )
    if review(ev).state != "done":
        return ev
    from wfctl import _verify

    head = _verify.code_identity(repo_root)
    full, full_at_head, light_at_head = full_readings(repo_root, head)
    return replace(
        ev,
        pre_open=_load_pre_open(repo_root, agent_dir),
        head_identity=head,
        full_verification=full,
        full_at_head=full_at_head,
        light_at_head=light_at_head,
        # Asked only when the answer can change what `full_verify` reads, so no
        # earlier step and no branch with a full run at HEAD waits on the
        # network (FR-010a). Never cached, since a PR can open or close between
        # two runs.
        open_pr=(
            full is not None and light_at_head is not None and not full_at_head
            and open_pr(repo_root)
        ),
    )


def _branch_change(repo_root: Path, branch: str) -> tuple[str | None, str]:
    """The tracker's open change for `branch`, through the read the session
    report already makes, so no tracker gains a verb. Tests replace it."""
    from wfctl import tracker

    return tracker.read_text(repo_root, "changes", "branch", {"branch": branch})


def open_pr(repo_root: Path) -> bool:
    """Whether the tracker reports an open PR for this branch.

    Only an open PR counts, since only an open PR runs CI on the branch's head.
    Every other answer, a merged or closed PR, `timeout`, and `failed`
    included, reads as no open PR, so a failed lookup costs a test run and
    never lets a branch skip one (`open-pr-ends-local-full-verify`).
    """
    from wfctl import tracker

    return tracker.change_state(*_branch_change(repo_root, resolve_branch(repo_root))) == "open"


def full_readings(
    repo_root: Path, head: tuple[str, bool],
) -> tuple[str | None, bool, str | None]:
    """Return (why there's no full pass at HEAD or None, whether a full run of
    today's list happened at HEAD, a light pass's short sha at HEAD or None),
    from one read of each record.

    The second counts a run on HEAD's clean tree whatever its outcome. A full
    run that failed there is a known failure, so the `full-verify` pass holds on it even with a
    PR open, since CI would fail on the same commit.

    A caller that wants more than one of the three asks here. Two separate reads
    can straddle a run that writes the full record, and then a failed full run
    at HEAD reads as absent in one answer and as the failure in the other, so
    `full_verify` reads done over a known failure.
    """
    from wfctl import _verify

    sha, dirty = head
    commands, errs = _verify.load_config(repo_root)
    agent_dir = _branch_agent_dir(repo_root)
    full = _verify.load_record(agent_dir)
    # A run on uncommitted changes didn't test HEAD, so it's no known failure
    # there and doesn't hold an open PR's light pass.
    full_at_head = (
        full is not None and full["command"] == commands and full["sha"] == sha
        and not full["dirty"]
    )
    if errs:
        block: str | None = "definition of done is malformed — run `wfctl verify`"
    elif not commands:
        block = None
    elif full is None:
        block = "unverified — run `wfctl verify`"
    else:
        block = _record_block(full, commands, sha, dirty)
    light = light_list(repo_root)
    if light is None:
        return block, full_at_head, None
    light_rec = _verify.load_light_record(agent_dir)
    light_pass = light_rec is not None and _record_block(light_rec, light, sha, dirty) is None
    return block, full_at_head, (sha[:7] if light_pass else None)


def needs_full_pass_text(light_sha: str) -> str:
    """What `status` and `check-body` both print for a light pass at HEAD with
    no full run there and no open PR."""
    return f"light pass at {light_sha}; the PR needs a full pass — run `wfctl verify`"


def pr_verification_block(repo_root: Path) -> str | None:
    """Why this branch isn't verified enough to open or update its PR, or None.

    The full record, not the any-pass answer `implement` reads, since a light
    pass finishes `implement` and the PR still needs a full one. A light pass at
    HEAD with no full run there is the one case the answer turns on the tracker:
    CI runs the full suite on every push to an open PR. `check-body` calls this
    once per PR body, so it asks the tracker whenever the answer matters, with
    no review state to narrow it the way `build_evidence` does.
    """
    from wfctl import _verify

    reason, full_at_head, light_at_head = full_readings(
        repo_root, _verify.code_identity(repo_root),
    )
    if reason is None:
        return None
    if light_at_head is None or full_at_head:
        return reason
    return None if open_pr(repo_root) else needs_full_pass_text(light_at_head)


def _load_pre_open(repo_root: Path, agent_dir: Path | None) -> dict | None:
    """The branch's pre-open result. A caller with no state dir to hand gets
    the branch's own, read without creating it, as `verification_block` does."""
    from wfctl.core import resolve_agent_dir
    from wfctl.evidence import load_result, mark_moved_specs

    branch = resolve_branch(repo_root)
    if agent_dir is None:
        agent_dir = resolve_agent_dir(repo_root, branch, create=False)
    return mark_moved_specs(load_result(agent_dir), repo_root, branch)


def brainstorm_architecture(ev: Evidence) -> Assessment:
    """Whether the boundary question was put and answered — a record, or the
    boundary exception `wfctl arch none` writes — and whether the drawing a
    proposed record carries is one `wfctl arch accept` would take.

    One of `brainstorm`'s three built-in passes. Calls `_architecture_answered`
    directly rather than `design_block`, which answers the same question with
    two extra guards that belong to the whole step (`design.md` exists;
    `spec.md` does not) — `design.md` is the `design-doc` pass's business.

    A branch past `spec.md` does reach this reader, whenever `design.md` exists
    too: `brainstorm` reads `done` on `design.md` before it looks for `spec.md`,
    and then every pass runs. `_architecture_answered` returns early there by its
    own escape, and the drawing check has to repeat it, or it would hold every
    branch past specify on a record the pipeline had already moved beyond. The
    check still runs there, and its verdict is folded into a `done` reading that
    carries a reason: a warning, since the step is finished and holds nothing.

    The drawing is judged here and not inside `_architecture_answered`, because
    `brainstorm` asks that function whether the step has started at all. A
    refusable drawing there would read as a step never begun, and send the
    reader to start a step already half done.
    """
    from wfctl.core import design_record_checks

    # Ahead of everything, the drawing check included, since that reads git too
    # and the setting says git has nothing to say here.
    if not design_record_checks(ev.repo_root)[0]:
        return Assessment("skipped", display=CHECKS_OFF_REASON)
    held = _architecture_answered(ev.spec_dir, ev.repo_root)
    if held is not None:
        reason, remedy = held
        if remedy is None and reason == GIT_UNANSWERED_REASON:
            remedy = GIT_UNANSWERED_HELP
        return Assessment("in_progress", reason, remedy=remedy)
    verdict = _judge_drawings(ev.repo_root)
    if not _file_exists(ev.spec_dir / "spec.md"):
        if verdict.state != "done":
            return verdict
        # Each context the branch answered with a "no" shows on the done row, so
        # a reviewer reading `status` sees what the branch said needs no record.
        # The drawing text, when there is one, comes first.
        shown = [verdict.display] if verdict.display else []
        shown += context_answers(ev.repo_root, ev.spec_dir, _design_exceptions.ARCHITECTURE)
        return Assessment("done", display="; ".join(shown) if shown else None)
    # Past specify the step stays done whatever the drawings say, and what the
    # check found travels as a warning (`design/532-payload-warnings-list.md`).
    # `collect_warnings` lists only a reason, so the no-trunk line, which is a
    # display string while a reason would hold the step, is carried as one here.
    # A branch with no `design.md` never reaches this reader (`brainstorm` reads
    # skipped), which is a separate change.
    return Assessment("done", verdict.reason or verdict.display, remedy=verdict.remedy)


def _judge_drawings(repo_root: Path) -> Assessment:
    """Hold the pass on any proposed record this branch added whose drawing
    `accept` would refuse, naming the first and handing back a fix for each.

    Added, and not modified: the pass exists to catch a drawing when its record
    is written. A record from before these rules is still refused by `accept`
    when a person rules on it, which is where it was caught before this pass.

    `_arch.accept_problems` is the only definition of those rules, and asking it
    here is what moves the first check from acceptance to the moment the record
    is written. It ignores status on purpose, so the filter to `proposed` is
    this gate's: an accepted record was ruled on by a person, and a status
    outside the closed set is refused by `accept` for its status, which would
    make the drawing the wrong thing to name.

    Slug order, so the record the reason names is the same one on every read;
    git lists paths in its own order. The reason holds one record because the
    step table has room for one line, and the fix holds every failing record,
    since fixing only the named one would meet the next on the following read.
    The fix is built from the slug held here and never from the reason's text,
    which is the level-3 record this pass was written against.

    The slug is quoted because the fix is a line the reader pastes, and a slug
    is a filename nothing constrains: `a;b.md` is a record, and unquoted its fix
    runs `b`. `_block_remedy` quotes its free-text action for the same reason.

    The fix is `wfctl arch check-accept`, which runs the accept's dry run under
    a name no `ask` rule matches, so an unattended run can follow it without a
    prompt nobody answers (#833). `--` ends option parsing before the slug.
    Quoting does nothing for a slug that starts with a dash, which Click would
    read as an option, and `--` is what keeps it a slug.

    With no trunk, the listing holds only what `git status` reports, so a
    record the branch committed is never judged. Before specify the pass says so
    in `display` and not `reason`, since a caller reads a truthy reason as a held
    step; `brainstorm_architecture` carries it as the reason once the step is
    done. It says so only when the arch root is in the tree: a root outside it
    was never listed by git in the first place, trunk or not.
    """
    from wfctl import arch as _arch
    from wfctl.core import is_in_tree, trunk_branch

    arch = arch_root(repo_root)
    records = branch_records(repo_root, arch, added_only=True)
    # The record a revision supersedes may be on the trunk rather than added
    # on this branch, so its refusal needs every record, loaded only when a
    # proposed record names one (#891).
    every = (
        _arch.load_records(arch)
        if any(r.status == "proposed" and r.supersedes for r in records.values())
        else []
    )

    def problems(record: _arch.Record) -> list[str]:
        found = _arch.accept_problems(record)
        pred = _arch.predecessor_outcome(record, every) if every else None
        if pred is not None and pred.kind == "refuse":
            found.append(pred.message)
        return found

    failing = [
        (slug, blockers)
        for slug in sorted(records)
        if records[slug].status == "proposed"
        and (blockers := problems(records[slug]))
    ]
    if not failing:
        if trunk_branch(repo_root) is None and is_in_tree(arch, repo_root):
            return Assessment("done", display=DRAWINGS_UNCHECKED)
        return Assessment("done")
    slug, blockers = failing[0]
    return Assessment(
        "in_progress",
        f"{slug}: {blockers[0]}",
        remedy="\n".join(
            f"  wfctl arch check-accept -- {shlex.quote(s)}" for s, _ in failing
        ),
    )


def brainstorm_threat_baseline(ev: Evidence) -> Assessment:
    """Whether a branch that writes a per-control threat model has a
    whole-system one, `THREAT_MODEL.md`, committed at the repository root.

    A level-2 record with a `## Threat model` section covers one control and
    assumes someone already mapped what the rest of the system exposes. The
    pass holds brainstorm until that map is committed, or until the user says
    it doesn't apply with `wfctl step none`, which `_pass_states` reads before
    this reader runs (`security-record-needs-baseline`). The agent saying it
    built the file doesn't count. Only a file at `HEAD` does, since the PR
    carries nothing else.

    The records come from two reads, in the order `fact_architecture_accepted`
    makes them. `touched_on_this_branch` goes first, because `branch_records`
    returns an empty mapping when git can't answer, and that would read as "no
    record has a threat model" and skip the pass with nothing on screen. The
    evidence is `repo-declared`, so git's silence holds the pass
    (`promised-evidence-blocks-on-silence`).

    With no trunk, the listing sees only uncommitted records, so a committed
    security record is invisible once any other record is uncommitted. The
    drawing check finishes there, because `wfctl arch accept` refuses a bad
    drawing later. Nothing later catches a missing baseline, so this pass holds
    on the git reason instead.

    Past `spec.md`, a held reading becomes `done` carrying its reason, which
    `collect_warnings` reports without holding anything, so a branch already
    past specify when this check ships isn't sent backwards. A branch with
    `spec.md` and no `design.md` never reaches this reader, since `brainstorm`
    reads `skipped` there, so that branch gets no warning. The architecture
    pass has the same limit.
    """
    held = _threat_baseline_held(ev.repo_root)
    if held.state == "in_progress" and _file_exists(ev.spec_dir / "spec.md"):
        return Assessment("done", held.reason, remedy=held.remedy)
    if held.reason == THREAT_BASELINE_REASON:
        # A display line and not a reason, so the pass routes to its own
        # command. A reason would hold the step, and a held step routes to
        # `/speckit.brainstorm`, which doesn't build the file. `plan-review` and
        # `store-specs` hold the same way (#501). The git rows keep their
        # reason: re-running a command doesn't fix a missing trunk, the user's
        # setting does, so those stop at the step.
        return Assessment("in_progress", display=THREAT_BASELINE_REASON)
    return held


def _threat_baseline_held(repo_root: Path) -> Assessment:
    """`brainstorm_threat_baseline`'s reading before the `spec.md` fold."""
    from wfctl.core import (
        design_record_checks, is_in_tree, non_record_subtrees, touched_on_this_branch,
        trunk_branch,
    )

    if not design_record_checks(repo_root)[0]:
        return Assessment("skipped", display=CHECKS_OFF_REASON)
    arch = arch_root(repo_root)
    if not is_in_tree(arch, repo_root):
        # Nothing failed: git is being asked about a path it doesn't track. The
        # architecture pass holds such a branch first, so this is rarely shown.
        return Assessment("skipped", display="records are kept outside this repository")
    # `blocks` decides what git's silence means, as it does for both sibling
    # checks, and only then does the verdict pick which reason to show.
    unanswered = (
        Assessment("in_progress", GIT_UNANSWERED_REASON, remedy=GIT_UNANSWERED_HELP)
        if blocks("inconclusive", "repo-declared") else Assessment("done")
    )
    touched = touched_on_this_branch(repo_root, arch, exclude=non_record_subtrees(arch))
    if touched is None:
        return unanswered
    records = branch_records(repo_root, arch) if touched else {}
    if not any(has_threat_model(r.body) for r in records.values()):
        if touched and trunk_branch(repo_root) is None:
            # With no trunk the listing can't see a committed security record,
            # and only a committed baseline proves that record doesn't need one.
            return Assessment("done") if _baseline_committed(repo_root) else unanswered
        return Assessment("skipped", display="no record on this branch has a threat model")
    committed = _baseline_committed(repo_root)
    if committed is None:
        return Assessment(
            "in_progress", BASELINE_UNANSWERED_REASON, remedy=BASELINE_UNANSWERED_HELP
        )
    if not committed:
        return Assessment("in_progress", THREAT_BASELINE_REASON, remedy=THREAT_BASELINE_HELP)
    return Assessment("done")


def _baseline_committed(repo_root: Path) -> bool | None:
    """Whether `THREAT_MODEL.md` is tracked at `HEAD`, or None when git can't say.

    `git ls-tree` and not `git cat-file -e HEAD:<path>`, which exits 128 both
    for a missing path and outside a repository, so absence would read as git
    failing. `ls-tree` exits 0 either way when it can read `HEAD`, and prints
    an entry only when the path is there. It ignores the working tree and the
    index, so an uncommitted or staged file reads absent, which is right: the
    PR carries neither. The entry's type has to be `blob`, since a directory
    named `THREAT_MODEL.md` is listed too and holds no threat model.

    A repository with no commits yet has no `HEAD` to list, so `ls-tree`
    fails there too. That case reads absent rather than None, since the answer
    is known and `/threat-baseline` is the fix.
    """
    r = subprocess.run(
        ["git", "ls-tree", "HEAD", "--", BASELINE_FILE],
        cwd=repo_root, capture_output=True, text=True,
    )
    if r.returncode == 0:
        # `<mode> <type> <object>\t<path>`, read by position rather than with
        # `--format`, which git older than 2.36 doesn't have.
        fields = r.stdout.split()
        return len(fields) > 1 and fields[1] == "blob"
    in_repo = subprocess.run(
        ["git", "rev-parse", "--git-dir"], cwd=repo_root, capture_output=True,
    ).returncode == 0
    has_head = subprocess.run(
        ["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=repo_root, capture_output=True,
    ).returncode == 0
    return False if in_repo and not has_head else None


def brainstorm_software_design(ev: Evidence) -> Assessment:
    """Whether the level-3 question was put and answered: a record under
    `<arch-root>/design/` that this branch added or changed.

    The "no" answer is a `wfctl step none` claim, which `_pass_states` reads
    before this reader runs, so it never reaches here
    (`software-design-none-is-a-claim`). In a repo with a name list that holds
    for a whole-pass claim only until `_pass_states` stops counting it; a
    per-context "no" is read here, beside the records, by `context_gap`.

    It asks git the question `_architecture_answered` asks, of `design/` alone,
    and keeps that function's `spec.md` escape, so a branch that left brainstorm
    before this pass existed doesn't move backwards. It builds its own remedy
    because the location it names is `design/`, which `_design_remedy` was
    never written to know about.

    Its source is `repo-declared`, not `ambient`, so it holds when git can't
    answer. A repository can settle that itself, by naming its trunk or by
    turning the checks off, and a silent let-through is a check nobody knew had
    stopped running (`promised-evidence-blocks-on-silence`). `blocks` decides
    what git's silence means, and only then does the verdict pick which reason
    to show.
    """
    from wfctl.core import (
        DESIGN_DIR, arch_location, design_record_checks, touched_on_this_branch,
    )

    # Ahead of the `spec.md` escape, as in `brainstorm_architecture`, so one
    # setting reads `skipped` on both rows rather than `done` on this one.
    if not design_record_checks(ev.repo_root)[0]:
        return Assessment("skipped", display=CHECKS_OFF_REASON)
    if _file_exists(ev.spec_dir / "spec.md"):
        return Assessment("done")
    arch = arch_root(ev.repo_root)
    # With a name list and a `design.md`, each listed context needs a level-3
    # record that governs it or its own "no", so a record about another context
    # can't release the pass. This sits ahead of the `blocks`-false exit below,
    # which returns done once any record under `design/` is touched. A level-2
    # record answers nothing here: `context_gap` reads level 3 only.
    if checks_contexts(ev.spec_dir, arch):
        gap = context_gap(ev.repo_root, arch, ev.spec_dir, _design_exceptions.SOFTWARE_DESIGN)
        if gap is None:
            shown = context_answers(
                ev.repo_root, ev.spec_dir, _design_exceptions.SOFTWARE_DESIGN
            )
            return Assessment("done", display="; ".join(shown) if shown else None)
        held = context_hold(gap)
        if held is None:
            return Assessment("done")
        return Assessment("in_progress", held[0], remedy=held[1])
    design = arch / DESIGN_DIR
    touched = touched_on_this_branch(ev.repo_root, design)
    verdict: Verdict = (
        "inconclusive" if touched is None else "satisfied" if touched else "unsatisfied"
    )
    if not blocks(verdict, "repo-declared"):
        return Assessment("done")
    if verdict == "inconclusive":
        return Assessment("in_progress", GIT_UNANSWERED_REASON, remedy=GIT_UNANSWERED_HELP)
    return Assessment(
        "in_progress",
        SOFTWARE_DESIGN_REASON,
        remedy=SOFTWARE_DESIGN_HELP.format(location=arch_location(design, ev.repo_root)),
    )


def brainstorm_design_doc(ev: Evidence) -> Assessment:
    """Whether `design.md` was written. The last of `brainstorm`'s three built-in passes."""
    return Assessment("done" if _file_exists(ev.spec_dir / "design.md") else "in_progress")


def brainstorm(ev: Evidence) -> Assessment:
    """Has the pipeline reached this step, or moved past it?

    Owns only its `pending` and `skipped` branches now
    (`a-step-carries-sub-steps-one-level-deep`) — what used to be this
    function's `in_progress`/`done` branch is the roll-up of its passes,
    computed in `_pipeline._infer_steps` (research.md R7), because a single
    reader collapsing two artifacts into one string is the defect the record
    exists to fix.

    Still has to tell "nothing here yet" from "something has started", since
    that is what decides `pending` versus handing off to the passes at all —
    checking `design.md` alone would read `pending` for a branch that has an
    architecture record and nothing else, which is the read order `design.md`
    itself flagged as backwards (`brainstorm_architecture` runs first in
    `_STEPS`, and this checks the same evidence in the same order: the record
    before the document, because that is the order `design-levels` and the
    brainstorm skill write them in).

    Two readings follow from `_architecture_answered` and are meant (#648).
    Where git can't answer and there is no `design.md`, the check holds, so the
    step reads `pending`, the same as a branch where git can answer and nothing
    is written yet. With `design_record_checks` off, the check reads as
    answered, so a branch with nothing in it reads under way, with `design-doc`
    the one pass missing, which is how an arch root outside the tree read
    before the setting existed.
    """
    if _file_exists(ev.spec_dir / "design.md"):
        return Assessment("done")
    if _file_exists(ev.spec_dir / "spec.md"):
        # Passed by: the pipeline moved on without one, which `design-levels`
        # explicitly allows for a change that draws no new boundary.
        return Assessment("skipped")
    if _architecture_answered(ev.spec_dir, ev.repo_root) is None:
        # No design.md, but the boundary question is already answered — the
        # architecture pass is done and the design-doc pass is what remains.
        # "Done" here is the own-reading the roll-up downgrades to
        # `in_progress`, not a claim that the step is finished.
        return Assessment("done")
    # Nothing has happened here yet. Distinct from the branch above, and the two
    # need opposite advice — this is where the reader is sent, that is already
    # behind them. `spec.md` stands in for "a later step ran": every step after
    # this one cascades through specify, so nothing can be past brainstorm
    # without it.
    return Assessment("pending")


def specify(ev: Evidence) -> Assessment:
    """A spec exists, carries its mandatory sections, and has no marker left.

    Presence is asked of the file, not of `spec_text`: a spec that is one fenced
    block blanks to whitespace and is still a file someone wrote. Reading that as
    `pending` would cascade the whole pipeline and contradict `brainstorm`, which
    calls the same directory `skipped` from `_file_exists`.
    """
    if not _file_exists(ev.spec_dir / "spec.md"):
        return Assessment("pending")
    if ev.spec_is_template:
        # Ahead of the marker check, and that ordering is the whole of what it
        # adds here. The spec template ships `[NEEDS CLARIFICATION` markers of
        # its own, so an untouched copy is `in_progress` either way — but as a
        # *marked* spec it routes to `/speckit.clarify`, which cannot write a
        # spec nobody has written. Reading it as unwritten routes it to the
        # command that can.
        #
        # A spec someone has actually written carries no `ACTION REQUIRED`, so a
        # real open marker still reaches the branch below.
        return Assessment("in_progress", UNWRITTEN_TEMPLATE)
    if ev.has_markers:
        # Keeps priority over the section read: a marked spec is clarify's
        # business, and naming missing sections beside a marker would route the
        # reader to the wrong command. No reason, which is what
        # `_current_step_name` reads to know clarify can clear this one.
        return Assessment("in_progress")
    reason = _missing_reason(missing_sections(ev.spec_text, _REQUIRED_SPEC_SECTIONS))
    return Assessment("in_progress" if reason else "done", reason)


def clarify(ev: Evidence) -> Assessment:
    """The clarification scan ran, and left nothing standing.

    clarify has no file of its own — its artifact is the `## Clarifications`
    section /speckit.clarify writes into spec.md on every run, including a clean
    scan. Markers still standing mean the scan isn't finished, so both conditions
    must hold: without the marker check, a clarified-but-still-marked spec reads
    clarify ● and routes back to /speckit.specify, which rewrites spec.md from
    the template and destroys the section.

    ^##[ \\t]+Clarifications\\b — MULTILINE anchors ^ to any line, not the file.
    [ \\t] rather than \\s so a bare `##` line followed by a `Clarifications` line
    isn't a match. \\b rejects `## ClarificationsTODO` while allowing
    `## Clarifications (2026-08-04)`.

    The section alone is not enough since #598. A run told to choose its own
    answers writes it whether or not it scanned, so the step also needs the
    scan file in the spec folder (`_scan_hold`).
    """
    scanned = re.search(r"^##[ \t]+Clarifications\b", ev.spec_text, re.MULTILINE)
    if scanned and not ev.has_markers:
        held = _scan_hold(
            ev.spec_dir, "clarify", _file_exists(ev.spec_dir / "plan.md"), "/speckit.clarify"
        )
        return held or Assessment("done")
    if ev.has_markers:
        # markers are clarify's actual job — no bypass, whatever else exists.
        # in_progress here also keeps _current_step_name's skip branch firing, so
        # a marked spec routes to clarify rather than back to specify.
        return Assessment("in_progress")
    if _file_exists(ev.spec_dir / "plan.md"):
        # a spec that predates the gate — planning already passed through where
        # clarify now sits. skipped not done: the scan genuinely never ran, and
        # saying otherwise would hide that. Does not block, so an in-flight story
        # is not sent back to clarify a spec its implementation is already built on.
        #
        # The reason is what stops it being silent: `skipped` advances the
        # pipeline exactly as `done` does, and this branch passes the step on the
        # plan's existence rather than on any evidence a scan happened. A reason
        # on a `skipped` reading is a warning, which every view that routes
        # prints and none of them acts on (#542, `check-rework-loop`), so the
        # step still never holds.
        #
        # Existence, deliberately, and not the section read `plan` now performs.
        # The question is whether planning already passed through here, which a
        # thin plan still answers yes; tightening it would send an in-flight spec
        # back to re-clarify a document its plan is already built on.
        return Assessment("skipped", CLARIFY_UNSCANNED, remedy="  run /speckit.clarify")
    return Assessment("in_progress")


def plan(ev: Evidence) -> Assessment:
    """A plan exists and carries the sections a plan carries."""
    if not _file_exists(ev.spec_dir / "plan.md"):
        return Assessment("pending")
    if ev.plan_is_template:
        # Ordered before the section read on purpose: `setup-plan.sh` runs
        # `cp plan-template.md plan.md`, so the document this step most often
        # meets carries every required heading and no content. Structure alone
        # has nothing to say about it and would report `done`.
        return Assessment("in_progress", UNWRITTEN_TEMPLATE)
    reason = _missing_reason(missing_sections(ev.plan_text, _REQUIRED_PLAN_SECTIONS))
    return Assessment("in_progress" if reason else "done", reason)


def plan_review(ev: Evidence) -> Assessment:
    """Whether a review of this plan has left no BLOCKER open. `plan`'s one
    built-in pass (#501).

    It proves that a report exists in the feature directory and that the two
    lines wfctl reads from it say the review read the `plan.md` on disk now,
    byte for byte, and counted its BLOCKER findings and found none open. It
    does not prove the review was any good, and it cannot: the count is the
    reviewer's grade of the plan, and wfctl reads it as given.

    Staleness is checked before the count, because a count describes the plan
    the review read. Once that plan has changed, "2 BLOCKER findings open"
    would send the wrapper to revise findings the edit may already have
    answered, where the new text needs a review.

    The rows are checked in data-model.md's order (§ Pass state), and every one
    that holds the pass puts its text in `display` and leaves `reason` empty.
    The roll-up copies a pass's reason onto its step, a step with a reason
    routes to the step's own command, and that command here is `/speckit.plan`,
    which copies the template over `plan.md` (research R3). With no reason, the
    pass itself routes, and the next command is `/plan-review`.

    With no report the pass reads `in_progress`, never `pending`, because the
    roll-up holds a step only on an `in_progress` pass, and a `pending` one
    would let `tasks` become current before the first review (research R2).

    A `tasks.md` beside the plan does not change that. Tasks written before
    any review are the out-of-order run this pass exists to catch, so the
    step holds and says no review was recorded (#542). A feature planned
    before this pass existed holds the same way. When a review of it is not
    wanted, `wfctl step none plan.plan-review` declares the pass
    inapplicable, and a claim wins over this reader.

    "N BLOCKER findings open" keeps its plural at 1. The `/plan-review` wrapper
    chooses between revising and reviewing on this reading, and a text whose
    shape moved with the number would be one more thing for it to match.
    """
    report = ev.spec_dir / _plan_review.REPORT_NAME
    if not report.is_file():
        # `ev.tasks_text` rather than a second look at the file, so this row and
        # the `tasks` reader cannot disagree about whether `tasks.md` exists.
        if ev.tasks_text:
            return Assessment("in_progress", None, PLAN_UNREVIEWED)
        return Assessment("in_progress")
    # Row 3, ahead of every row that reads the report. A sign-off accepts the
    # plan as it is now whatever the report says about an earlier one, so a
    # stale or unreadable report under a signed-off plan still reads done.
    if ev.agent_dir is not None:
        from wfctl.core import resolve_branch

        accepted = _plan_review.sign_offs(ev.agent_dir, resolve_branch(ev.repo_root))
        if accepted and _plan_review.identity(ev.spec_dir / "plan.md") in accepted:
            return _plan_review_scan(ev) or Assessment("done")
    recorded = _plan_review.read_report(report)
    if recorded.plan_identity is None:
        return Assessment("in_progress", None, "the review records no plan.md identity")
    # The raw bytes, never `ev.plan_text`, which has fenced blocks and comments
    # blanked and would miss an edit to either. The reviewer hashes the file
    # with `cat <path> | git hash-object --stdin`, which sees every byte.
    if _plan_review.identity(ev.spec_dir / "plan.md") != recorded.plan_identity:
        return Assessment("in_progress", None, "stale; plan.md changed since the review")
    if recorded.open_blockers is None:
        return Assessment("in_progress", None, "the review records no BLOCKER count")
    if recorded.open_blockers > 0:
        return Assessment(
            "in_progress", None, f"{recorded.open_blockers} BLOCKER findings open",
            on_finish="review_required",
        )
    return _plan_review_scan(ev) or Assessment("done")


def _plan_review_scan(ev: Evidence) -> Assessment | None:
    """The plan review pass's scan, read wherever the pass would read done.

    After a sign-off too: a sign-off needs a review report, so a review ran and
    its wrapper had to write a section first. A file holding only sign-offs
    means that review skipped its scan, and the sign-off must not hide it.
    """
    return _scan_hold(ev.spec_dir, "plan-review", bool(ev.tasks_text), "/plan-review")


# The `skipped` texts for the three layouts with nowhere to push
# (`data-model.md §The store-specs pass`). The unmanaged one is followed by the
# root, since a plain folder is the one layout whose location nothing else says.
# None of them says "committed", because the pipeline never runs the store in
# these layouts and the spec dir may hold nothing committed at all (PR-009).
_STORE_SKIPPED: dict[str, str] = {
    "store_no_upstream": "no upstream branch; not backed up",
    "in_repo": "inside the code repository; not backed up",
    "unmanaged": "not backed up anywhere: {root}",
}


def store_specs(ev: Evidence) -> Assessment:
    """Whether this branch's spec dir is stored. `implement`'s one built-in
    pass (FR-017, `store-specs-implement-pass.md`).

    The spec dir is stored when nothing under it is uncommitted and every
    commit touching it is on the upstream, both read from git with no fetch
    (FR-016). `@{u}` is git's local copy of the remote branch, which a push
    from the store updates, so a spec dir the store just pushed reads `done`
    without the network.

    Every reading puts its text in `display` and leaves `reason` empty, for
    the reason `plan_review` gives. The roll-up copies a pass's reason onto
    its step, and a held `implement` with no open task routes to
    `wfctl verify`, which shows a green verdict and stores nothing. With no
    reason, the pass itself routes, and the next command is `/store-specs`
    (research R4).

    A layout with nowhere to push reads `skipped`, and its `display` text is
    the reason `store-specs-implement-pass.md` asks for, saying where the
    files are. It is not a `reason` either, since a `skipped` reading with
    one is listed as a warning on every `status`, and these layouts are ones
    a repository chose on purpose.

    The spec root is the spec dir's parent, which is where `resolve_spec_dir`
    found it. A git failure reads `in_progress`, so the pass routes to the
    store, which then says what git said, and so does a `detached` store. The
    one answer a broken read must never give is `done`, and `skipped` is no
    better, since it does not hold `implement` either.
    """
    state, detail = spec_store_reading(ev.spec_dir, ev.repo_root)
    if state == "stored":
        return Assessment("done")
    if state == "not-applicable":
        return Assessment("skipped", None, detail)
    return Assessment("in_progress", None, detail)


SpecStoreState = Literal["stored", "unstored", "unknown", "not-applicable"]


def spec_store_reading(spec_dir: Path, repo_root: Path) -> tuple[SpecStoreState, str]:
    """Whether `spec_dir` is saved to its spec store, and the text that says so.

    The `store-specs` pass and the session report's notice both read this, so
    the notice clears exactly when the pass reads done. `not-applicable` is a
    layout with nowhere to push, with the `_STORE_SKIPPED` text. `unknown` is a
    store git couldn't read or one with no branch checked out, and its text says
    which. `unstored` carries the text `_spec_store.describe` gives, such as
    `uncommitted: 3 files`.
    """
    try:
        found = _spec_store.layout(spec_dir.parent, repo_root)
    except (OSError, subprocess.CalledProcessError):
        return "unknown", "git could not read the spec store"
    if found.kind == "detached":
        return "unknown", _spec_store.DETACHED
    if found.kind != "store":
        return "not-applicable", _STORE_SKIPPED[found.kind].format(root=found.root)
    try:
        left = _spec_store.unstored(found.root, [spec_dir.name])
    except (OSError, subprocess.CalledProcessError):
        return "unknown", "git could not read the spec store"
    if not left:
        return "stored", ""
    return "unstored", _spec_store.describe(left[0])


def tasks(ev: Evidence) -> Assessment:
    """A task list exists and holds at least one task (#308).

    Never reads what a task *says*, nor whether it is ticked — a file of open
    boxes finishes this step. What it stopped accepting is a file with no box at
    all, which cleared both this step and `implement` while proving nothing.
    """
    if not ev.tasks_text:
        return Assessment("pending")
    if ev.tasks_total:
        return Assessment("done")
    if _file_exists(ev.spec_dir / _completion.RECORD):
        # A story declared implemented over a file with no task in it. `skipped`
        # rather than `done`, for clarify's reason: the step genuinely produced
        # nothing, and `done` would hide that. It stops blocking for decompose's
        # reason: `/speckit.tasks` rewrites this file from a template, so sending
        # a shipped story there is a pipeline with no route to `/end-session` (#8).
        #
        # Not a second escape from #308. The completion record is written at the
        # end of implementation, which is the declaration that was missing when a
        # bare file cleared both steps unattended. Read by existence here, unlike
        # in `_tasks_open`: with no task in the list there is no new work for a
        # copy to find.
        return Assessment("skipped")
    # The step wrote its artifact and put no task in it, which is the same shape
    # `brainstorm` reads when `design.md` exists with no record behind it: a file
    # produced, an answer not.
    return Assessment("in_progress", _TASKS_EMPTY_REASON)


def analyze(ev: Evidence) -> Assessment:
    """An analysis report exists, and so does the scan that says the analysis ran."""
    report = ev.spec_dir / "checklists" / "analysis-report.md"
    if not _file_exists(report):
        return Assessment("pending")
    # Past analyze means decompose wrote `delivery.md`, or reads skipped because
    # every task is closed and there's nothing left to deliver. Without the second
    # arm, a feature finished before #598 is sent back to analyze after implement.
    past = _file_exists(ev.spec_dir / "delivery.md") or _nothing_to_deliver(ev)
    held = _scan_hold(ev.spec_dir, "analyze", past, "/speckit.analyze")
    return held or Assessment("done")


def _nothing_to_deliver(ev: Evidence) -> bool:
    """Every task is closed, so decompose reads skipped with no `delivery.md`.

    One predicate for decompose and for analyze's look past it, since analyze
    sends a finished feature back to its own step if the two ever disagree.
    """
    return bool(ev.tasks_text) and not ev.tasks_open


def decompose(ev: Evidence) -> Assessment:
    """A delivery plan exists, and every issue row it groups names a key.

    Two questions, deliberately not one. `blocks` answers *is an unkeyed row a
    finding*; `tasks_open` answers *does the finding stand in the way*. Folding
    the second into the first would change behaviour: past the point where the
    work is closed the reader is being sent to `/speckit.decompose`, which does
    not backfill a table, for a story that has already shipped — and no route to
    `/end-session` exists while a step blocks. The display string still says what is
    missing; it just stops standing in the way. Clarify's `skipped` arm declines
    the same trap in the same terms.

    `ambient` is the source because neither inconclusive reading has an owner. A
    repo that declared no tracker promised no keys and can never gain any, and a
    delivery plan written before the Issue Grouping Map existed never promised
    one — so reading either as a missing answer would strand the pipeline with no
    action that unblocks it.
    """
    delivery_md = ev.spec_dir / "delivery.md"
    if not _file_exists(delivery_md):
        if _nothing_to_deliver(ev):
            return Assessment("skipped")
        return Assessment("pending")

    # Writing the plan is not the whole step — `speckit-delivery-plan`'s own
    # checklist requires the issues it groups to exist. Read from the file's text
    # rather than from the tracker: `status` runs on every session start, and a
    # pipeline read that costs a network round-trip is one nobody makes.
    #
    # No tracker means no key to wait for. That repo said so deliberately
    # (`"tracker": null`), nothing there creates an issue, and gating on a key it
    # can never gain would strand the pipeline at decompose for the life of the repo.
    pattern = tracker.configured_key_pattern(ev.repo_root)
    unkeyed = _unkeyed_issues(delivery_md.read_text(), pattern) if pattern else None
    verdict: Verdict = (
        "inconclusive" if unkeyed is None else "unsatisfied" if unkeyed else "satisfied"
    )
    if not blocks(verdict, "ambient"):
        return Assessment("done")

    # What was read, not what it implies. The rows are the whole evidence:
    # "issues not created" is a claim about the tracker, and it is the wrong one
    # for a plan whose issues exist and whose table was never filled back in.
    assert unkeyed is not None  # `unsatisfied` is the only arm that blocks here
    plural = "" if unkeyed == 1 else "s"
    reason = f"{unkeyed} issue row{plural} without a key"
    return Assessment("in_progress" if ev.tasks_open else "done", reason)


NO_COMMITS_REASON = "no commits on this branch yet"
NO_COMMITS_REMEDY = "  Make the change and commit it, then run `wfctl verify`."

_UNCOPIED_RECORD = (
    "completion record holds no copy of tasks.md — check the work is in the tree, "
    "then run `wfctl step complete implement`"
)


def implement(ev: Evidence) -> Assessment:
    """The tasks read closed, and a repo-declared verification passed on this tree.

    One owner for a verdict that was composed at two sites — this arm and the
    routing branch in `next_step_content` — and kept in agreement by convention
    alone (#265). A new blocking condition applied at one and not the other
    reproduces #262 one level up: the step table reports one thing and the
    routing path executes another, and `speckit-orchestrate` acts on the routing
    path.
    """
    if not ev.tasks_text:
        if ev.no_spec is None:
            return Assessment("pending")
        # A no-spec branch has no task list, so the definition of done is the
        # whole of the step, and `next_step_content` routes the blocked step to
        # `wfctl verify` as it does for closed tasks (FR-011). A branch with no
        # commit of its own hasn't started, and verify passes on a tree the
        # trunk already holds, so without this the story read complete the
        # moment the "no" was recorded.
        if not ev.own_commits:
            return Assessment("in_progress", NO_COMMITS_REASON, remedy=NO_COMMITS_REMEDY)
        if ev.verification:
            return Assessment("in_progress", ev.verification)
        return Assessment("done")

    # No tally where there is nothing to tally. `0/0 done` is how #308 was
    # reported, and beside any state it reads as a count of work rather than as
    # the absence of anything to count.
    tally = f"{ev.tasks_done}/{ev.tasks_total} done" if ev.tasks_total else None

    if ev.tasks_open:
        if ev.uncopied_record:
            # A reason, so `next_step_content` routes here with `auto: false`.
            # The incomplete tasks may be work done outside the skill on a
            # story that shipped, and only someone checking the tree can tell.
            reason = _UNCOPIED_RECORD
            return Assessment("in_progress", reason, f"{tally}  {reason}" if tally else reason)
        return Assessment("in_progress", None, tally)
    # Tasks read complete. Before #69 that was the whole check, and both routes
    # to it are written by the agent doing the work. A configured definition of
    # done gets the last word.
    blocked = ev.verification
    if blocked:
        display = f"{tally}  {blocked}" if tally else blocked
        return Assessment("in_progress", blocked, display)
    return Assessment("done", None, tally)


# What the agent tells the user at the cap, before it asks. In #1207's live runs
# every agent asked before it had read the commits, so it had no risk to give.
# That's why the first line has the agent read them first. The question was often
# a side note to another one, so the line covers that case too. In #1232's
# walkthrough the agent wrote its question first and lost the rest to the
# question's length limit, so the order and where each part goes are given here.
_BEFORE_ASKING = "  Before you mention this stop to the user, even beside another question,"
_WHERE_IT_GOES = (
    "  Put commit ids and commands at the end. A file for `wfctl ask` holds only the "
    "question, so everything above goes in your reply."
)
_COMMITS_UNKNOWN = (
    "that wfctl can't say which commits have no review, so accepting them could let "
    "through a change nobody has checked."
)


def _explain(commits_item: str, *, costed: bool) -> str:
    """The order the reply is written in, the decision before its support."""
    items = [
        "Why the run stopped, what's unreviewed, the decision you need, and your "
        "recommendation with its reason.",
        commits_item,
        "Each open finding wfctl lists here, in plain words, even one that seems minor, and any "
        "other unresolved security, testing, or material concern.",
        *(["The cost of another round, as wfctl gives it here."] if costed else []),
        "Each choice and what follows from it.",
    ]
    return "\n".join(f"    {n}. {item}" for n, item in enumerate(items, 1))


def _facts(coverage: _review.HeadCoverage, *, costed: bool) -> str:
    """What wfctl read for the reply, below the choices."""
    found = coverage.open_findings
    lines = (
        ["  Open findings since the last sign-off:", *found] if found
        else ["  Open findings since the last sign-off: none recorded."]
    )
    if costed:
        lines.append(coverage.cost or "  Cost of another round: unknown.")
    return "\n".join(lines)


def ask_at_cap(place: _review.CapPlace | None, coverage: _review.HeadCoverage) -> str:
    """What to tell the user at the cap, the question, the commits no review
    covers, the open findings, and the cost of another round.

    `place` is None on a branch with no delivery, where a sign-off is the only
    choice, so nothing asks for the cost of another round. When wfctl can't list
    every commit a sign-off would accept, it says why and still asks, since a
    short list would hide the rest. The text then never sends the agent to a list.
    """
    costed = place is not None
    error = coverage.error or coverage.accepts_error
    accepts = coverage.pending if coverage.accepts is None else coverage.accepts
    if error is not None or not accepts:
        lines = []
        if error is not None:
            lines.append(f"  wfctl can't list the unreviewed commits: {error}")
        if coverage.remedy is not None:
            lines.append(coverage.remedy)
        lines += [
            f"{_BEFORE_ASKING} write your reply in this order, in plain words:",
            _explain(_COMMITS_UNKNOWN[0].upper() + _COMMITS_UNKNOWN[1:], costed=costed),
            _WHERE_IT_GOES,
        ]
        lines.append(_facts(coverage, costed=costed))
        lines.append(
            place.choices if place is not None else
            "  Then ask whether they accept the unreviewed commits, and run "
            "`wfctl review sign-off` only once they authorize it."
        )
        return "\n".join(lines)
    commits = _review.commits_to_accept(accepts)
    head = (
        f"{_BEFORE_ASKING} read each commit listed below (using `git show`). Then write your "
        "reply in this order, in plain words:\n"
        + _explain(
            "What those commits change, and what could go wrong if they're accepted "
            "without a review, including any problem you saw while reading.",
            costed=costed,
        )
        + f"\n{_WHERE_IT_GOES}\n"
    )
    ask = (
        place.choices if place is not None else
        "  Then ask whether they accept these commits without a review, and run "
        "`wfctl review sign-off` only once they authorize it:"
    )
    accepted = f"  Commits no review covers:\n{commits}" if place is not None else commits
    return (
        f"{head}{_facts(coverage, costed=costed)}\n{ask}\n{accepted}"
    )


def full_verify(ev: Evidence) -> Assessment:
    """One full run at HEAD before the PR, or an open PR and a light pass
    (`light-verify-between-review-rounds`, `open-pr-ends-local-full-verify`).

    Reached only once `review`'s own reading is done, since a pass is read only
    after its step's. Every reading puts its text in `display` and leaves
    `reason` as None, for the reason `store_specs` gives: a reason rolls up onto
    `review`, and a held `review` routes to the review panel with `auto: false`
    instead of to `/full-verify`.

    A full run that failed or was inconclusive at HEAD holds the pass whatever
    the tracker says. CI would fail on the same commit, so reading done because
    CI runs the suite again would hide a known failure.
    """
    if ev.full_verification is None:
        # Also None with no `verify` list, where nothing ran, so the text names
        # a run only when a full record of today's list is at HEAD.
        if not ev.full_at_head or not ev.head_identity:
            return Assessment("done", None)
        return Assessment("done", None, display=f"full pass at {ev.head_identity[0][:7]}")
    if not ev.light_declared or ev.full_at_head or ev.light_at_head is None:
        return Assessment("in_progress", None, display=ev.full_verification)
    if ev.open_pr:
        return Assessment(
            "done", None,
            display=f"light pass at {ev.light_at_head}; CI runs the full suite on the open PR",
        )
    return Assessment("in_progress", None, display=needs_full_pass_text(ev.light_at_head))


def step_progress(step: str, ev: Evidence) -> int | None:
    """A count that rises while `step` stays in progress, or None for a step
    that has none.

    The auto-continue hook compares the payload across the agent's stops to
    tell a run that moved from one that didn't (#1009). It leaves out every
    step's reason and annotation, since a failed verify names its commit there
    and each fix commit would read as movement. So the three steps that take
    many turns without changing state each give a number instead:

    1. `implement` counts the done tasks in `tasks.md`.
    2. `review` counts the review runs finished on the branch, one
       `review-complete` event per run, which `_review.check` appends once when
       the run's last expected report arrives. A started run doesn't count,
       since the agent waits on its reviewers with the stop let through.
    3. `plan` counts the plan reviews finished, one `## Review` section per
       review in `scans/plan-review.md`. A sign-off section doesn't count.
    """
    if step == "implement":
        return ev.tasks_done
    if step == "review":
        from wfctl.evidence import read_events

        agent_dir = ev.agent_dir if ev.agent_dir is not None else _branch_agent_dir(ev.repo_root)
        return sum(1 for e in read_events(agent_dir) if e.get("event") == "review-complete")
    if step == "plan":
        scan = ev.spec_dir / "scans" / "plan-review.md"
        try:
            text = scan.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return 0
        return sum(1 for line in text.splitlines() if line.startswith("## Review "))
    return None


def review(ev: Evidence) -> Assessment:
    """Every required review group has reviewed HEAD, or a person's sign-off
    covers it, read from the guard's own function so the two can't disagree.

    Unreviewed commits carry no reason, so the step stays automatic and an
    unattended run starts the panel, the way open tasks keep `implement`
    automatic (research R3). An error and a capped group both carry one,
    since re-running the panel fixes neither and a person has to.

    The row reads pending until `implement` is done, whatever the coverage
    field holds, since review covers finished work.
    """
    coverage = ev.review
    if coverage is None or implement(ev).state != "done":
        return Assessment("pending")
    if coverage.error is not None:
        return Assessment("in_progress", coverage.error, remedy=coverage.remedy)
    left = [g for g in coverage.pending if g not in coverage.capped]
    if (
        coverage.capped and ev.auto_approve and coverage.cap
        and coverage.first not in coverage.capped
        and left and coverage.rounds_left_first
    ):
        # A group with rounds left runs first whatever its last round said,
        # since its next round can clear a blocker or an open run of its own.
        # It runs only while `rounds_left_first` holds, since no round of it
        # changes what a capped group found or where its rounds ran. Once every
        # group that owes commits is capped, the reading below stops the run
        # for the maintainer, as it does attended, since only a person accepts
        # unreviewed commits (`maintainer-signs-unreviewed-commits`). A cap of
        # 0 and a capped first group stop it at once.
        return Assessment("in_progress", None, _capped_by_auto_approve(coverage))
    if coverage.capped:
        return Assessment(
            "in_progress", _capped_reason(coverage),
            remedy=_capped_remedy(coverage), approval=_capped_sign_off(coverage),
        )
    if not coverage.pending:
        return Assessment("done")
    return Assessment("in_progress", None, _review_display(coverage))


def _capped_remedy(coverage: _review.HeadCoverage) -> str:
    """The first group's own sign-off when it is the only capped group, since
    the ordinary one also waives security and code. With another group capped
    beside it, one ordinary sign-off releases both. A cap of 0 caps every
    pending group, so the first group is capped alone there only when it is
    the only group owed, which is the case the guard names the same sign-off
    for.
    """
    if first := _first_capped_alone(coverage):
        return f"  {_review.first_sign_off_hint(first)}"
    # Every place offers the same choices, since the delivery is the issue's.
    return ask_at_cap(next(iter(coverage.places.values()), None), coverage)


def _first_capped_alone(coverage: _review.HeadCoverage) -> str | None:
    """The first group's name when it is the only capped group, else None."""
    if coverage.first is not None and coverage.capped == (coverage.first,):
        return coverage.first
    return None


def _capped_sign_off(coverage: _review.HeadCoverage) -> str:
    """The sign-off command `_capped_remedy` names, without its sentence.

    Both ask `_first_capped_alone`, so the approval and the remedy never name
    different commands.
    """
    if first := _first_capped_alone(coverage):
        return _review.first_sign_off_command(first)
    return "wfctl review sign-off"


def _capped_by_auto_approve(coverage: _review.HeadCoverage) -> str:
    """The groups with rounds left come first, and the capped groups after
    them, since the maintainer decides once every group that owes commits has
    used its rounds.
    """
    groups = ", ".join(coverage.capped)
    used = "has used its" if len(coverage.capped) == 1 else "have used their"
    said = _shared_lines(coverage) or (
        f"{groups} {used} {coverage.limit or coverage.cap} review rounds"
    )
    left = {g: c for g, c in coverage.pending.items() if g not in coverage.capped}
    return (
        f"{_review_display(replace(coverage, pending=left))}; then {said}, "
        "and the maintainer decides"
    )


def _shared_lines(coverage: _review.HeadCoverage) -> str:
    """Each capped group's line in a shared `WFCTL_STATE_DIR`, or "" when the
    folder isn't shared. `review start` prints the same line."""
    return "; ".join(place.line(group) for group, place in coverage.shared.items())


def _capped_reason(coverage: _review.HeadCoverage) -> str:
    if coverage.cap == 0:
        return "review.rounds is 0, so a person has to sign off"
    groups = ", ".join(coverage.capped)
    if coverage.places:
        said = "; ".join(place.line(group) for group, place in coverage.places.items())
        return f"{said}, so a person has to decide what happens next"
    if coverage.shared:
        return f"{_shared_lines(coverage)}, so a person has to sign off"
    if len(coverage.capped) == 1:
        return f"{groups} has used its {coverage.cap} review rounds, so a person has to sign off"
    return f"{groups} have used their {coverage.cap} review rounds, so a person has to sign off"


def _review_display(coverage: _review.HeadCoverage) -> str:
    """One part per distinct state, with the groups that share it joined, such
    as `security, code: 1 commit unreviewed since 3f2a1c9`.

    The parts share one line, since the console prints a step's note on the
    step's own row.
    """
    by_state: dict[str, list[str]] = {}
    for group, commits in coverage.pending.items():
        n = len(commits)
        count = f"{n} commit" if n == 1 else f"{n} commits"
        since = coverage.since.get(group)
        state = (
            f"not reviewed yet ({count})" if since is None
            else f"{count} unreviewed since {since[:7]}"
        )
        by_state.setdefault(state, []).append(group)
    return "; ".join(f"{', '.join(groups)}: {state}" for state, groups in by_state.items())


def pre_open(ev: Evidence) -> Assessment:
    """The pre-open result names HEAD on a clean tree, every check wfctl ships
    ran, and nothing is left to fix.

    The row reads pending until `review` is done, since the review groups
    commit fixes and the checks have to read the branch that opens. A problem
    that needs a person blocks the step only with auto-approve off, read from
    the mode the walk was handed, so turning auto-approve off makes the step
    stop again with nothing to re-run (`pre-open-is-pipeline-step.md`).
    """
    from wfctl.evidence import CHECKS, assess

    if ev.head_identity is None or review(ev).state != "done":
        return Assessment("pending")
    shipped = tuple(name for name, _ in CHECKS)
    return Assessment(*assess(ev.pre_open, *ev.head_identity, shipped, ev.auto_approve))
