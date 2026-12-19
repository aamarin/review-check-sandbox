"""The review-panel skill drives each group through wfctl, and its layering
stays intact.

The panel skill once checked its own roster with two bash fences, and this
file ran them under `sh` and zsh. wfctl now holds that check: `wfctl review
start` writes the reviewers it expects, and `wfctl review check` judges the
reports against them (`tests/test_review.py`, `tests/test_review_cli.py`). What
is left here is whether the skill sends a coordinator through those commands,
and the layering: the skill's value is that it orchestrates three skills it
does not own, and both halves of that, naming them and not restating their
contents, fail silently.
"""
import re
from importlib.resources import files
from pathlib import Path

import pytest

from tests import test_review

_AGENTS = Path(str(files("wfctl"))) / "agents"
_SKILL = _AGENTS / "skills" / "fanning-out-code-review" / "SKILL.md"

_FENCE = re.compile(r"```bash\n(.*?)```", re.DOTALL)
_REFERENCE = re.compile(r"\.agents/skills/([a-z0-9][a-z0-9-]*)")


def _prose() -> str:
    """The skill with whitespace collapsed, so a rewrap of the prose can't fail
    an unchanged sentence."""
    return " ".join(_SKILL.read_text().split())


def test_the_skill_names_the_test_that_holds_the_verdict_spellings_open() -> None:
    """The skill points at a test by name, which a rename leaves aimed at
    nothing, and the pointer is prose, so no check but this one can see it
    (#218). The spellings moved to `tests/test_review.py` when wfctl took over
    judging reports, and the pointer moved with them.

    The name is read off the function rather than written out again. Spelled as
    a literal, this test compares one dead string against another and agrees
    with itself after a rename of the `def` alone.
    """
    assert (
        test_review.test_report_counts_with_each_verdict_spelling_reviewers_use.__name__
        in _SKILL.read_text()
    )


def test_the_skill_starts_each_group_with_wfctl_in_the_order_it_lists() -> None:
    """FR-026. wfctl writes the run record the guard later reads, so a group
    the coordinator ran without `review start` leaves the branch unreviewed
    however good the reports were."""
    fences = _FENCE.findall(_SKILL.read_text())

    assert any(f.strip() == "wfctl review groups" for f in fences)
    assert any(f.strip().startswith("wfctl review start ") for f in fences)
    assert "Run this skill once per group, in that order." in _prose()


def test_the_skill_shows_the_round_in_the_start_header_and_the_cap_outcomes() -> None:
    """FR-014. `review start` prints `round N of M` in the header, and at the
    cap it either finds nothing left to review or refuses. The coordinator has
    to know which of the two to follow, since one goes on to the next group and
    the other stops. Since #725 a sign-off gives the group more rounds first,
    so a coordinator that still read a sign-off as "nothing left" would skip
    the review of every fix made after it."""
    prose = _prose()

    assert (
        "security run 003 · delivery 1 · round 3 of 4 · 2 commits since a1b2c3d · head 9f8e7d6"
    ) in prose
    assert (
        "After a sign-off, `review start` runs the group again, up to "
        "`review.rounds` more times, and its header names the sign-off."
    ) in prose
    assert (
        "Once those rounds are used and the sign-off covers every commit left, "
        "`review start` says nothing is left to review and exits 0. "
        "Go on to the next group."
    ) in prose
    assert (
        "When it refuses at the cap, stop and follow `opening-a-change` Step 1, "
        "which asks the user whether they want more rounds, a new delivery, or a "
        "sign-off."
    ) in prose


def test_the_skill_launches_one_reviewer_per_id_with_only_three_values() -> None:
    """`reviewing-security` reads the run's commits from `run.json` (#636). A
    range handed over beside it would be built with `git log`, which includes
    the merge commits wfctl leaves out, so a reviewer would report code the
    branch didn't write. The reports moved to a private folder and `run.json`
    didn't, so a reviewer given one folder would look for the other file there
    (#1175, C26)."""
    prose = _prose()

    assert "Launch one reviewer per id `review start` printed" in prose
    assert (
        "give each one only three values: its id, the path on the `run:` line, and the reports "
        "folder"
    ) in prose
    assert "Don't give a reviewer a commit range" in prose
    assert "Review the commits listed in `run.json`, at the path on the `run:` line" in prose
    assert "\nrun: <state>/reviews/security/runs/003/run.json\nreports: " in _SKILL.read_text()


@pytest.mark.parametrize(("name", "says"), [
    ("reviewing-security/SKILL.md", "The path of the run record"),
    ("testing-review/SKILL.md", "the path on the `run:` line"),
    ("testing-review/references/post-code-report.md", "the path on the `run:` line"),
])
def test_each_reviewer_skill_reads_the_run_record_from_its_own_path(name: str, says: str) -> None:
    """A reviewer that looks for `run.json` beside its report finds nothing, and
    can't name the commit its report has to name (#1175, C26)."""
    prose = " ".join((_AGENTS / "skills" / name).read_text().split())

    assert says in prose
    assert "<reports folder>/run.json" not in prose
    assert "`run.json` in the reports folder" not in prose


def test_the_skill_tells_each_reviewer_to_name_the_head_and_end_on_a_verdict() -> None:
    """R2. wfctl counts a report only with both, so a reviewer never told
    either writes a report that never counts."""
    prose = _prose()

    assert "Write the report to `<reports folder>/<id>.md`." in prose
    assert "`Reviewed: <sha>` line naming the run's head" in prose
    assert "its last line is the verdict" in prose


def test_the_skill_relays_a_blocked_report_from_a_file_and_never_from_text() -> None:
    """R8. A security report quotes `gh pr create`, which the guard refuses in
    a command's text while the branch is unreviewed, so a report pasted into a
    heredoc never arrives."""
    relays = [f for f in _FENCE.findall(_SKILL.read_text()) if "wfctl relay" in f]

    assert relays, "no fence shows wfctl relay"
    assert all(re.search(r'wfctl relay \S+ --reason "[^"]+" --from \S+', f) for f in relays)
    assert "Never put a report in a command's text," in _prose()


def test_the_skill_checks_a_relay_reason_against_what_the_coordinator_saw() -> None:
    """`622-blocked-reviewer-relays-report.md`. A reviewer that could write and
    didn't is a gap the roster can't show, and only the coordinator saw it."""
    prose = _prose()

    assert "Check each relay reason against what you saw." in prose
    assert "If the reviewer wasn't really blocked" in prose


def test_the_skill_finishes_each_group_with_wfctl_review_check() -> None:
    """The coordinator would otherwise be grading its own panel
    (`review-covers-unreviewed-commits`)."""
    fences = _FENCE.findall(_SKILL.read_text())

    assert any(f.strip().startswith("wfctl review check ") for f in fences)
    assert "you don't count them yourself" in _prose()


def test_the_skill_no_longer_writes_reports_under_the_feature_dir() -> None:
    """Reports live in the branch's state directory now, and a reviewer told to
    write to `$FEATURE_DIR/reviews/` would write a report wfctl never reads."""
    text = _SKILL.read_text()

    assert "$FEATURE_DIR/reviews" not in text
    assert "wfctl feature-paths" not in text


def test_the_panel_skill_names_every_skill_it_layers_over() -> None:
    """The whole layering is carried by these three references and nothing else.

    Drop one and the panel quietly becomes a second account of what that skill
    owns — the rubric, or how a finding is resolved —
    which is the duplication `knowledge-placement` and #50 are about.
    """
    named = set(_REFERENCE.findall(_SKILL.read_text()))
    for skill in ("code-review", "resolving-engineering-findings"):
        assert skill in named, skill


def test_the_panel_skill_does_not_restate_the_rubric() -> None:
    """The reviewers run `code-review`; a copy of its passes here is a second
    home for a fact wfctl ships one copy of (#50), and it would contradict
    `code-review`'s own "one review instead of four overlapping ones" the moment
    either file moved. Derived from `code-review`'s pass headings rather than a
    hardcoded list, so a renamed pass keeps the check honest."""
    rubric = (_AGENTS / "skills" / "code-review" / "SKILL.md").read_text()
    passes = re.findall(r"^\*\*\d\. ([A-Za-z][A-Za-z &-]*)\*\*", rubric, re.MULTILINE)
    assert len(passes) == 8, passes

    skill = _SKILL.read_text()
    restated = sorted(p for p in passes if f"**{p}" in skill)

    assert restated == []


def test_the_panel_skill_is_model_invocable() -> None:
    """The trigger is a change about to be merged, which is a moment nobody
    types a command (#124). Membership in `_MIRRORED_SKILLS` is what puts the
    skill on Claude's native discovery path; without it the command wrapper is
    the only way in, which is the failure being designed out."""
    from wfctl.arch import _records as _arch
    from wfctl.cli import _MIRRORED_SKILLS

    assert "fanning-out-code-review" in _MIRRORED_SKILLS
    # Column-zero keys only, via the same parser the frontmatter test uses:
    # the prose explaining why the key is absent names it, and a substring
    # search would read that explanation as the key it forbids.
    assert "disable-model-invocation" not in _arch._frontmatter(_SKILL.read_text())


def test_the_dispatch_list_requires_the_coverage_the_clean_row_reproduces() -> None:
    """Step 5 gives a reviewer that found nothing a row whose Finding cell
    carries what its report covered, and `code-review` Step 5 ends a clean
    report at the over-engineering metric and a verdict. Codex caught the gap on
    #369: the coverage requirement was stated only where the coordinator reads
    it, and a dispatched reviewer never does, so every clean run asked the
    coordinator for evidence no reviewer was told to produce. The count is
    checked against the lead-in rather than hardcoded, because a bullet added
    later that leaves the number behind is the same defect one word smaller."""
    skill = _SKILL.read_text()

    words = {"three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}
    lead_in = re.search(
        r"Every dispatch instruction carries these ([a-z]+):\n\n(.*?)\n\n[^-]",
        skill,
        re.DOTALL,
    )
    assert lead_in is not None, "the dispatch list's lead-in moved or was reworded"

    bullets = re.findall(r"^- \*\*(.+?)\*\*", lead_in.group(2), re.MULTILINE)
    assert len(bullets) == words[lead_in.group(1)], (lead_in.group(1), bullets)

    covering = [b for b in bullets if "which passes ran" in b]
    assert covering, bullets


@pytest.mark.parametrize(
    "start, end",
    [
        ("## Step 2: Dispatch", "### A reviewer on another model"),
        ("**A finished reviewer with no counted report gets asked again.**",
         "Run `wfctl review check` again"),
    ],
    ids=["dispatch", "re-ask"],
)
def test_the_panel_sends_its_reviewers_to_the_rubric_by_path(start: str, end: str) -> None:
    """A reviewer told to follow the `code-review` skill by name reached Claude
    Code's built-in `/code-review` instead, on #464's panel and again on #500's.
    That command fans out helper agents that never receive the dispatch rules,
    and on both panels an agent running under it edited the shared tree (#468).

    The path alone does not stop a reviewer reaching for the Skill tool, so the
    prohibition is pinned beside it. The re-ask is pinned too, because a re-ask
    worded by name sends a reviewer back to the command that swallowed its first
    report.

    Both anchors are asserted because a reworded end anchor would otherwise run
    the dispatch section on into the re-ask, which carries the same wording and
    passes it for a dispatch bullet reverted to the bare name. Whitespace is
    collapsed so a rewrap of the prose cannot fail an unchanged sentence."""
    skill = _SKILL.read_text()
    assert start in skill and end in skill, (start, end)
    section = " ".join(skill.split(start)[1].split(end)[0].split())

    assert "code-review" in _REFERENCE.findall(section)
    assert "Skill named `code-review`" in section


_OPENING = _AGENTS / "skills" / "opening-a-change" / "SKILL.md"
# Both skills file through the issue skill rather than naming
# `wfctl issue create`, so the filing step is found by that pointer (#1057).
_FILES_AN_ISSUE = "through the `writing-an-issue` skill"


@pytest.mark.parametrize("skill", [_SKILL, _OPENING])
def test_the_skills_stop_an_auto_approved_review_at_the_cap(skill: Path) -> None:
    """Under auto-approve the cap stops the run for the user, as it does an
    attended one (`maintainer-signs-unreviewed-commits`). The agent asks
    through `wfctl ask`, which holds the run until they reply, and files the
    nonmaterial findings it didn't fix only once they sign off. A blocker or a
    security finding goes to the user unfiled. Before #1232 the agent filed
    them and signed off itself (`agent-signs-off-at-round-cap`, #905)."""
    prose = " ".join(skill.read_text().split())

    assert "wfctl ask --from <file>" in prose
    assert _FILES_AN_ISSUE in prose
    assert "blocker" in prose and "security finding" in prose
    assert "agent-sign-off" not in prose
    assert "3 by default" not in prose


@pytest.mark.parametrize("skill", [_SKILL, _OPENING])
def test_the_skills_have_older_reviews_read_before_a_persons_sign_off(skill: Path) -> None:
    """The message at the cap can leave out another branch's reviews from an older
    wfctl, so a user who trusts it can sign off over a finding nobody told them
    about (#1242)."""
    prose = " ".join(skill.read_text().split())

    assert "at most" in prose and "record which branch" in prose
    assert "every branch for the issue, including merged and deleted ones" in prose


@pytest.mark.parametrize("skill", [_SKILL, _OPENING])
def test_the_skills_stop_on_a_security_finding_before_filing_anything(skill: Path) -> None:
    """A filed issue on a public tracker can describe an exploit before its
    fix ships, so the agent checks for a blocker or security finding first
    and files nothing when it finds one (record I1; security review s1 and
    s2 on #905)."""
    prose = " ".join(skill.read_text().split())
    at_cap = prose[prose.index("auto-approve"):]

    assert "without filing anything" in at_cap
    assert at_cap.index("without filing anything") < at_cap.index(_FILES_AN_ISSUE)


@pytest.mark.parametrize("skill", [_SKILL, _OPENING])
def test_the_skills_file_no_security_finding_from_any_round(skill: Path) -> None:
    """Each round reviews only the commits since the one before, so a security
    finding the agent deferred in round 1 never reappears in the last round.
    Checking the last round alone let the filing step send it to a public
    tracker (record I2 accepts filing only findings outside the security
    group; security review s2 on #905, run 003)."""
    prose = " ".join(skill.read_text().split())
    at_cap = prose[prose.index("auto-approve"):]

    assert "any round since the user's last sign-off" in at_cap
    assert at_cap.index("any round since the user's last sign-off") < at_cap.index(
        _FILES_AN_ISSUE
    )


@pytest.mark.parametrize("skill", [_SKILL, _OPENING])
def test_the_skills_fold_a_blocker_or_security_fix_into_the_branch(skill: Path) -> None:
    """Record E16 says the skill tells the agent to fix a blocker or security
    finding on the branch, and to stop when the fix doesn't belong there, so
    the user decides whether a separate worktree goes first. The skills only
    said to stop (code review c1 and c2 on #905, run 002)."""
    prose = " ".join(skill.read_text().split())
    at_cap = prose[prose.index("auto-approve"):]

    assert "fix it on this branch" in at_cap
    assert "separate worktree" in at_cap
    assert at_cap.index("separate worktree") < at_cap.index(_FILES_AN_ISSUE)


@pytest.mark.parametrize("skill", [_SKILL, _OPENING])
def test_the_skills_file_only_unfixed_nonmaterial_findings_and_link_each_issue(skill: Path) -> None:
    """The skills told the agent to file every finding it didn't fix, which
    filed the ones it rejected too. Each filed issue is linked in its row of
    the disposition table, so the user can match the issue to the finding at
    the PR (PR #996 review; code review c1 on #905, run 012)."""
    prose = " ".join(skill.read_text().split())
    at_cap = prose[prose.index("auto-approve"):]

    assert "nonmaterial finding you didn't fix" in at_cap
    assert "A finding you rejected isn't filed" in at_cap
    assert "link each issue in its finding's row of the disposition table" in at_cap.lower()


def test_the_panel_applies_a_blocker_or_security_finding_in_the_same_round() -> None:
    """Step 5 is where the agent picks each finding's disposition, and Step 1
    alone left it free to accept a blocker and leave it for a later round
    (code review c2 on #905, run 003)."""
    prose = " ".join(_SKILL.read_text().split())
    step5 = prose[prose.index("A finding gets one of the five dispositions"):]

    assert "applied in the same round, never deferred or left for later" in step5


@pytest.mark.parametrize("skill", [_SKILL, _OPENING])
def test_the_skills_file_no_blocker_deferred_from_an_earlier_round(skill: Path) -> None:
    """A blocker deferred in round 1 never reappears in the last round either,
    and filing it while signing off opens a PR the user shouldn't merge (code
    review c1 and c2 on #905, run 001)."""
    prose = " ".join(skill.read_text().split())
    at_cap = prose[prose.index("auto-approve"):]

    assert "a blocker or a security finding you didn't fix in any round" in at_cap


def _step(start: str, end: str) -> str:
    return " ".join(_SKILL.read_text().split(start)[1].split(end)[0].split())


def test_a_rejected_row_names_the_check_that_settled_it() -> None:
    """#951. Step 5 asked for a reason, and in #945 a reason without a check
    let a real defect through."""
    step = _step("## Step 5", "## Step 6")

    assert "names the check that settled it" in step
    assert "can't check" in step and "**unverified**" in step
    rows = [r for r in step.split("|") if r.strip().startswith("rejected —")]
    assert rows, "the example table has no rejected row"
    assert all(re.search(r"test_\w+|\w+\.py:\d+", r) for r in rows), rows


def test_the_hand_off_rules_are_the_panel_s_own() -> None:
    """The hand-off rules lived in `requesting-code-review`, which #595
    retired. Without them here, a reviewer could get the session's
    history or another reviewer's findings and stop being independent."""
    step = _step("## Step 2", "## Step 3")

    assert "what the change is supposed to do" in step
    assert "Never give it your session history" in step
    assert "never another reviewer's findings" in step
    assert "requesting-code-review" not in _SKILL.read_text()


def test_the_panel_never_counts_the_author_as_a_reviewer() -> None:
    """A report the coordinator wrote under an expected id counts like any
    other, so the guard would pass a change nobody else read (security review
    s1 on #1167)."""
    prose = " ".join(_SKILL.read_text().split())

    assert "write no report under its id" in prose
    assert "cold pass" not in prose


def _dispatch_list() -> str:
    skill = _SKILL.read_text()
    lead_in = re.search(
        r"Every dispatch instruction carries these [a-z]+:\n\n(.*?)\n\n[^-]", skill, re.DOTALL,
    )
    assert lead_in is not None, "the dispatch list's lead-in moved or was reworded"
    return " ".join(lead_in.group(1).split())


def test_the_dispatch_list_sends_each_reviewer_to_the_brief() -> None:
    """The brief reaches a reviewer only through this list, since the
    coordinator hands each one its id and two paths and nothing else
    (FR-015, FR-016). The bullet carries the brief's three uses and the line
    the report records, and the line goes above the verdict, because `judge`
    counts only a report that ends on one."""
    bullets = re.split(r" - \*\*", " " + _dispatch_list())
    brief = [b for b in bullets if "brief.md" in b]

    assert len(brief) == 1, bullets
    text = brief[0]
    assert "`brief` field" in text
    assert "fixes that finding" in text
    assert "contradicts the recorded check" in text
    assert "`no earlier finding`" in text and "`no recorded finding`" in text
    for value in ("`Brief: read`", "`Brief: not read`", "`Brief: none`"):
        assert value in text, value
    assert "above the `Reviewed:` line" in text


def test_every_count_of_the_dispatch_instructions_says_seven() -> None:
    """A reviewer on another model gets its prompt from "the instructions
    above", and a count left at six there would read as permission to drop the
    brief's bullet from that prompt."""
    prose = _prose()

    assert "Every dispatch instruction carries these seven:" in _SKILL.read_text()
    assert "with the seven instructions above" in prose
    assert not re.search(r"\b(these|the) six\b", prose)


@pytest.mark.parametrize("skill", [_SKILL, _OPENING])
def test_the_cap_question_fits_wfctl_ask(skill: Path) -> None:
    """`wfctl ask` refuses a question over 200 characters and records nothing.
    The skills told the agent to put the choices and finding lists in that
    file, so wfctl didn't hold the run at the cap (#1232)."""
    prose = " ".join(skill.read_text().split())

    assert "Keep the file to one sentence of at most 200 characters" in prose
    assert "in your message" in prose
    if skill == _OPENING:
        assert "a new session rebuilds the three lists" in prose
        assert "Don't copy a finding there" in prose
    assert "The question names a blocker" not in prose
    assert "The question also lists" not in prose
    assert "each with its command, then add the three lists" not in prose


def test_no_skill_lets_the_agent_sign_off_at_the_cap() -> None:
    """C15 (FR-011). wfctl removed the agent's sign-off, so a skill that still
    named it would send the agent to an unknown command at every cap, and one
    that told it to sign off would have it ask for the maintainer's command
    under its own judgment. The round-cap section asks the maintainer instead,
    through `wfctl ask`, which holds the run until they answer."""
    named = sorted(
        str(p.relative_to(_AGENTS)) for p in _AGENTS.rglob("*")
        if p.is_file() and "agent-sign-off" in p.read_text(errors="replace")
    )
    told = sorted(
        str(p.relative_to(_AGENTS)) for p in _AGENTS.rglob("*.md")
        if re.search(r"sign(?:s)? off yourself|agent signs off|auto-approve signs off",
                     " ".join(p.read_text().split()), re.IGNORECASE)
    )
    section = _prose().split("When it refuses at the cap")[1].split("A line with `✗ unavailable`")[0]

    assert named == []
    assert told == []
    assert "wfctl ask" in section
    for choice in (
        "wfctl review authorize rounds", "wfctl review authorize delivery",
        "wfctl review sign-off",
    ):
        assert choice in section
