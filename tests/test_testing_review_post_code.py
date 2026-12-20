"""The post-code half of the `testing-review` skill, and how a repository turns it on.

A repository adds the post-code testing review as a review group in `wfctl.json`,
and wfctl adds no code, step, or state for it (`post-code-testing-review-group`).
These tests check the wiring around that group: the snippet the docs show loads
as a whole `wfctl.json`, the group runs after `security` and `code`, and the docs
a maintainer reads point at it. Whether a reviewer following the skill finds a
gap is checked by walkthroughs on the installed skill, as `AGENTS.md` asks for a
change under `wfctl/agents/`.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from wfctl._review import judge, verdict_at_end
from wfctl._review_config import load

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SKILLS = _REPO_ROOT / "wfctl" / "agents" / "skills"


def _skill_text(relative: str) -> str:
    """A shipped skill file's text, from its path under `wfctl/agents/skills/`.
    The tests read the source tree rather than an installed copy, since an
    install from another wfctl would hide the edit under test. A missing file
    fails as an assertion naming it, since the file is the content under
    test, and a bare `FileNotFoundError` reads as a broken setup."""
    path = _SKILLS / relative
    assert path.is_file(), f"{relative} doesn't ship"
    return path.read_text(encoding="utf-8")

# The group `docs/reference.md` tells a repository to add.
_TESTING_GROUP = {
    "groups": [
        {"group": "testing", "skill": "testing-review",
         "reviewers": [{"name": "claude", "count": 3}]},
    ],
}


def test_a_testing_group_runs_after_security_and_code_with_ids_t1_to_t3(
    tmp_path: Path,
) -> None:
    """The testing reviewer reads the tests after the security and code groups
    have committed their fixes, so a group config that ran it earlier would
    review tests the next two groups then change. It passes on commit, since
    the panel already orders custom groups this way, and it fails if that
    ordering or the `t` ids ever change under the group the docs tell a
    repository to add."""
    (tmp_path / "wfctl.json").write_text(json.dumps({"review": _TESTING_GROUP}))
    groups, problems = load(tmp_path)
    assert problems == []
    assert [g.name for g in groups] == ["security", "code", "testing"]
    testing = groups[2]
    assert testing.skill == "testing-review"
    assert [r.id for r in testing.reviewers] == ["t1", "t2", "t3"]


def test_the_one_docs_block_naming_testing_review_loads_as_a_whole_wfctl_json(
    tmp_path: Path,
) -> None:
    """A maintainer turns the review on by copying the block the docs show. If
    the docs and the config parser disagree, the copied block either fails
    `wfctl check config` or loads without the testing group, and nothing else
    reads the docs to notice. Exactly one block names the skill, so the test
    checks the block a maintainer would copy rather than whichever one comes
    first."""
    text = (_REPO_ROOT / "docs" / "reference.md").read_text(encoding="utf-8")
    blocks = [
        b for b in re.findall(r"```json\n(.*?)```", text, re.DOTALL)
        if '"testing-review"' in b
    ]
    assert len(blocks) == 1
    (tmp_path / "wfctl.json").write_text(blocks[0])
    groups, problems = load(tmp_path)
    assert problems == []
    assert "testing-review" in [g.skill for g in groups]


def test_agents_md_declaring_reviewers_names_the_testing_review() -> None:
    """An agent working on wfctl reads `AGENTS.md`'s section on declaring
    reviewers, not `docs/reference.md`. If the section doesn't name the testing
    review, that agent has no way to learn a repository can add it."""
    text = (_REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    start = text.index("\n## Declaring reviewers\n")
    end = text.find("\n## ", start + 1)
    assert "testing-review" in text[start:end]


def test_the_test_planning_references_no_longer_send_the_reviewer_to_replay_a_commit() -> None:
    """The post-code reviewer runs nothing in the shared tree, since another
    session may be working there (FR-009). Both references used to tell it to
    check out a commit's parent and run the test, so a reviewer following them
    would move the tree under the implementing agent. #880's isolated
    execution is where a replay belongs, and each reference has to say so, or
    a reader is left with no account of how a `failed before` claim gets
    checked."""
    for relative in (
        "test-planning/references/plan-contract.md",
        "test-planning/references/implementing-the-plan.md",
    ):
        text = _skill_text(relative)
        assert not re.search(r"reviewer[^.]*\bchecks? out\b", text), relative
        assert "#880" in text, relative


_STATUSES = ("verified", "exempted", "accepted risk", "unresolved")
_SEVERITIES = ("BLOCKER", "WARNING")
_DIMENSIONS = (
    "### Requirements and risk coverage",
    "### Plan fulfillment",
    "### Structural coverage",
    "### Defect detection",
)


def _examples() -> dict[str, str]:
    """Every post-code example report, by file name."""
    folder = _SKILLS / "testing-review" / "examples"
    return {
        p.name: p.read_text(encoding="utf-8")
        for p in sorted(folder.glob("post-code-*.md"))
    }


def _section(text: str, heading: str) -> str:
    """The body under `heading`, up to the next heading of any level. A
    missing heading fails as an assertion naming it."""
    assert heading in text, f"no {heading!r}"
    start = text.index(heading) + len(heading)
    nxt = re.search(r"^#{2,4} ", text[start:], re.M)
    return text[start:start + nxt.start()] if nxt else text[start:]


def _rows(text: str) -> list[dict[str, str]]:
    """The obligation table's rows, as cells keyed by column. The table is the
    one whose header starts `| Obligation | Status |`, so a table elsewhere in
    the report is never read as obligations."""
    lines = text.splitlines()
    header = next(
        i for i, line in enumerate(lines)
        if re.match(r"\|\s*Obligation\s*\|\s*Status\s*\|", line)
    )
    keys = [c.strip().lower() for c in lines[header].strip("|").split("|")]
    rows = []
    for line in lines[header + 2:]:
        if not line.startswith("|"):
            break
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        rows.append(dict(zip(keys, cells)))
    return rows


def _findings(text: str) -> list[str]:
    """The finding lines under `### Findings`, each opening with a severity."""
    body = _section(text, "### Findings")
    return [
        line for line in body.splitlines()
        if line.split(" ", 1)[0] in _SEVERITIES
    ]


def test_the_report_contract_and_examples_show_every_status_and_the_rules_around_them() -> None:
    """A reader can't tell a checked obligation from a skipped one unless each
    status is distinct and every report carries the lines that say what it
    read. The examples are what a reviewer copies, so a rule they break ships
    as the model: an exempted row that reads like a pass, a failing-commit
    claim nobody marked unreplayed, an unresolved row with no `BLOCKER`, or a
    report that approves while a `WARNING` stands (FR-003 to FR-008, FR-012,
    FR-015)."""
    contract = _skill_text("testing-review/references/post-code-report.md")
    for word in (*_STATUSES, "withdrawn"):
        assert f"`{word}`" in contract, word

    examples = _examples()
    assert "post-code-seeded-defects.md" in examples
    every_row: list[dict[str, str]] = []
    for name, text in examples.items():
        for line in ("Plan:", "Policy:", "Verification:"):
            assert re.search(rf"^{line} \S", text, re.M), (name, line)
        for heading in _DIMENSIONS:
            assert heading in text, (name, heading)
        assert "threshold" in _section(text, "### Structural coverage"), name

        rows = _rows(text)
        every_row += rows
        findings = _findings(text)
        unresolved = [r for r in rows if r["status"] == "unresolved"]
        for row in unresolved:
            assert row["finding"], (name, row["obligation"])
        blockers = [f for f in findings if f.startswith("BLOCKER")]
        assert len(blockers) >= len(unresolved), name

        verdict = verdict_at_end(text)
        must_ask = bool(unresolved) or any(
            f.startswith(("BLOCKER", "WARNING")) for f in findings
        )
        assert verdict == ("request changes" if must_ask else "approve"), name

    statuses = {r["status"] for r in every_row}
    assert {"exempted", "accepted risk", "withdrawn"} <= statuses
    assert any(
        r["status"] == "unresolved" and "withdrawn" in r["evidence"]
        for r in every_row
    ), "a withdrawal that doesn't hold"
    assert any(
        r["status"] == "verified" and "came after its code" in r["evidence"]
        for r in every_row
    ), "a late case read verified"
    for row in every_row:
        if re.search(r"failed (at|before)", row["evidence"]):
            assert "not replayed" in row["evidence"], row["obligation"]

    assert any(
        "No mutation or exploration evidence was recorded."
        in _section(text, "### Defect detection")
        for text in examples.values()
    )
    seeded = "\n".join(_findings(examples["post-code-seeded-defects.md"]))
    for defect in ("critical case", "asserts only", "exclusion"):
        assert defect in seeded, defect


def test_an_accepted_risk_row_quotes_the_acceptance_the_reviewer_read() -> None:
    """Only a person accepts a risk (`post-code-testing-review-group`), and the
    plan's `accepted risk` disposition is text the implementing agent writes.
    The form and every example once granted the status with "location not
    checked", so a reviewer copying them closed an obligation on the agent's
    word alone, and the PR body never named it either. The security panel's
    first run on #879 found it (s1 and s2)."""
    contract = _skill_text("testing-review/references/post-code-report.md")
    reports = {"post-code-report.md": contract, **_examples()}
    accepted = [
        (name, row)
        for name, text in reports.items()
        for row in _rows(text)
        if row["status"] == "accepted risk"
    ]
    assert accepted
    for name, row in accepted:
        assert "not checked" not in row["evidence"], (name, row["obligation"])
        assert re.search(r'read: ".+"', row["evidence"]), (name, row["obligation"])

    assert re.search(
        r"can't read the acceptance[^.]*`unresolved`[^.]*`BLOCKER`[^.]*Decides",
        _flat(contract),
    )

    skill = _skill_text("opening-a-change/SKILL.md")
    start = skill.index("Name each open question the test plan")
    rule = _flat(skill[start:skill.index("\n- **", start)])
    assert re.search(r"marks `accepted risk`[^.]*where they accepted it", rule)


def test_a_pass_recorded_at_another_commit_is_no_verification_at_the_head() -> None:
    """The `definition of done` fact names the commit wfctl verified, which
    is the tree's current HEAD and not the run's head. A coordinator still
    committing after the run started would otherwise have a later pass read
    as a pass at the reviewed commit. The code panel's first run on #879
    found it (c1 and c2)."""
    skill = _flat(_skill_text("testing-review/SKILL.md"))
    contract = _flat(_skill_text("testing-review/references/post-code-report.md"))
    for text in (skill, contract):
        assert re.search(r"commit the fact names isn't the run's head", text)
        # A fact reading "passed on this tree" names no commit at all
        # (c1, code run 004).
        assert re.search(r"names no commit", text)
    assert re.search(r"Before starting the testing group, run `wfctl verify --light`", skill)


def test_an_answered_question_and_its_answerer_are_read_from_the_plan() -> None:
    """A person answers a `Decides` question with an `answered:` line under
    `Open clarifications`, and `plan-contract` and `opening-a-change` accept
    only the named person or the maintainer. A post-code report that ignored
    the line kept an answered question open on every run, and one that took
    any quote as an acceptance let an agent's own words close a risk (c1,
    code run 001)."""
    contract = _flat(_skill_text("testing-review/references/post-code-report.md"))
    assert re.search(r"`answered:` line[^.]*named person or the maintainer", contract)
    assert re.search(r"words of the person the row names, or the maintainer", contract)
    # An answered question leaves the question at the round cap, so its
    # answer gets the same read-and-quote check as an acceptance (s2,
    # security run 002).
    assert re.search(r"reads the answer where the line says it was given[^.]*quotes it", contract)


def test_the_pr_body_names_each_exemption_claim_for_the_maintainer() -> None:
    """The testing policy has the maintainer confirm an exemption claim at
    the PR, and the reviewer reads only the body (c1, code run 001)."""
    skill = _skill_text("opening-a-change/SKILL.md")
    start = skill.index("Name each open question the test plan")
    rule = _flat(skill[start:skill.index("\n- **", start)])
    assert re.search(r"marks `exemption claimed`[^.]*maintainer confirms", rule)


def test_an_escalation_runs_the_pre_code_review_again_before_the_next_testing_run() -> None:
    """Escalating edits `Obligations` and `Escalations`, both in the planned
    part, so `Assessment` names an identity the plan no longer has. Every
    later report then carried a stale-review `WARNING` nobody could close,
    and the verdict stayed `Request changes` (c2, code run 001)."""
    rules = _flat(_reconciling())
    assert re.search(r"pre-code mode again[^.]*`Assessment`", rules)


def test_the_coordinator_records_a_pass_at_the_head_before_the_first_testing_run() -> None:
    """`wfctl verify --light` exits 1 and records nothing in a repository with
    no light list, and the coordinator meets the reconciliation section only
    at Step 5, after the run has started. Either way the first testing run
    spent a round on a missing verification (c1 and c2, code run 002)."""
    skill = _flat(_reconciling())
    assert re.search(r"`wfctl verify --light`, or `wfctl verify`[^.]*no light list", skill)
    panel = _skill_text("fanning-out-code-review/SKILL.md")
    step1 = _flat(panel[panel.index("## Step 1:"):panel.index("## Step 2:")])
    assert re.search(r"`testing-review`[^.]*### Reconciling post-code findings", step1)


def test_the_escalation_rule_runs_the_pre_code_mode_in_the_same_item() -> None:
    """The `/test-planning` run in item 2 is what leaves `Assessment` stale,
    so the rerun has to follow it there. Under item 3 the first run after an
    escalation still carried the stale-review `WARNING` (c1 and c2, code run
    002)."""
    item2 = _block_with(_reconciling(), "**To escalate, run `/test-planning`")
    assert "pre-code mode again" in _flat(item2)


def test_an_answered_question_closes_in_the_rubric_and_the_mapping() -> None:
    """Rule 21 closes a question with a quoted `answered:` line, but the
    rubric still carried every `Decides` question open, and an `escalated`
    obligation mapped only to `unresolved`, so a deferral the person gave
    never closed and the auto-approve stop never lifted (c1 and c2, code
    run 002)."""
    rubric = _flat(_skill_text("testing-review/references/post-code-rubric.md"))
    assert rubric.count("unless an `answered:` line closes it (`post-code-report.md` rule 21)") >= 4
    contract = _flat(_skill_text("testing-review/references/post-code-report.md"))
    # A finding the reviewer raised itself closes through the
    # `Open clarifications` item the coordinator added for it (c2, code run
    # 004).
    assert re.search(r"`Open clarifications` item[^.]*names the finding", contract)
    assert re.search(r"rules 15 and 19, and the rubric's", contract)
    assert re.search(r"\| `escalated` \|[^|]*deferral[^|]*`accepted risk`", contract)
    # The round cap's question names an `escalated:` row no `answered:` line
    # closes, so the deferral lifts that stop too (#1232 moved it there).
    step_1 = _flat(_skill_text("opening-a-change/SKILL.md"))
    assert re.search(r"`escalated:` row[^.]*no `answered:` line closes|no `answered:` line closes[^.]*`escalated:` row", step_1)


def test_every_question_for_a_person_gets_a_place_in_the_plan_and_an_answer_closes_it() -> None:
    """Three paths left a person's question with nowhere to land (code run
    003). An answer giving an escalated obligation's outcome had no
    `/test-planning` run to add the obligation that tests it (c2). A deferral
    was quoted from the plan's own `answered:` line, which an agent writes
    (c2). A `Decides` finding the reviewer raised itself had no plan row, so
    it never reached the PR body and no answer could close it (c1)."""
    reconciling = _flat(_reconciling())
    assert re.search(r"answer gives the outcome[^.]*run `/test-planning`", reconciling)
    assert re.search(r"no plan row or pre-code finding behind it[^.]*`Open clarifications`", reconciling)

    planning = _skill_text("test-planning/SKILL.md")
    when = _flat(planning[planning.index("## When to run it"):planning.index("## Steps")])
    assert re.search(r"answer[^.]*gives an escalated obligation's outcome", when)
    assert re.search(r"`Open clarifications` item", when)

    contract = _flat(_skill_text("testing-review/references/post-code-report.md"))
    assert re.search(r"deferral, `accepted risk`, quoting the answer where rule 21 read it", contract)


def test_the_rubric_judges_survivors_recorded_results_and_open_questions_by_source() -> None:
    """Each of these rules is one a later issue owns the evidence for, so the
    rubric is the only place the reviewer learns what to do once that evidence
    exists. A rubric missing one would let an agent's equivalence claim close
    a surviving mutant (FR-024), mark a claim #961 already checked as not
    replayed (FR-027), restate test quality in a second place that drifts from
    `clean-code/references/tests.md` (FR-028), turn a #1046 case into a
    finding nobody can settle, or let a pre-code question meant for the
    maintainer drop to a note (FR-022)."""
    rubric = _skill_text("testing-review/references/post-code-rubric.md")
    assert "survivor" in rubric
    assert re.search(r"equivalen\w+ claim", rubric)
    assert "#961" in rubric
    assert "clean-code/references/tests.md" in rubric
    assert "#1046" in rubric
    assert re.search(r"`Decides`[^.]*whatever its priority", rubric)


def test_the_rubric_reads_implementation_rows_that_sit_outside_cases_or_wait_on_a_person() -> None:
    """The implementing agent records a supplemental case only in
    `Case evidence`, a gap only a person can settle as an `escalated:` `Gaps`
    row, and an unwritten or late case with who decides in its own row
    (`implementation-evidence-below-planned-part`). A reviewer that reads only
    `Cases` misses the first, one that reads a `Gaps` row as an exclusion
    closes the second, and one that drops the `Decides` leaves the person it
    names with nothing to answer."""
    rubric = _skill_text("testing-review/references/post-code-rubric.md")
    assert "`Case evidence`" in rubric
    assert re.search(r"`escalated:`[^.]*`Gaps`[^.]*open", rubric)
    assert re.search(r"isn't a justified exclusion|never a justified exclusion", rubric)
    assert re.search(r"`Case evidence` row[^.]*`Decides`[^.]*finding", rubric)


def _block_with(text: str, needle: str) -> str:
    """The paragraph or numbered list item holding `needle`, so a word found
    elsewhere in the same list doesn't count for the item under test."""
    blocks = re.split(r"\n\s*\n|\n(?=\d+\. )", text)
    found = [b for b in blocks if needle in b]
    assert found, f"no paragraph names {needle!r}"
    return found[0]


def test_the_shared_rules_the_post_code_mode_replaces_name_the_pre_code_mode() -> None:
    """The post-code reviewer reads the shared rules before its own section.
    Four of them describe only the pre-code mode: what the reviewer writes,
    how findings are numbered and graded, an input mismatch as a BLOCKER, and
    not reading the change's code. Left unscoped, a post-code reviewer meets
    two contradicting rules with nothing saying which wins, and one that
    follows the shared rule overwrites the pre-code `Assessment` the post-code
    review reads as its input."""
    skill = _skill_text("testing-review/SKILL.md")
    for needle in (
        "`testing-review.md` in the spec folder",
        "`TR-001` onwards",
        "doesn't match the files on disk",
        "read the change's code",
    ):
        block = _block_with(skill, needle)
        assert "pre-code" in block, needle
        assert "post-code" in block.lower(), needle

    description = re.search(r'^description: "(.*)"$', skill, re.M)
    assert description
    assert "is added by #879" not in description.group(1)
    assert re.search(r"post-code[^.]*report", description.group(1), re.I)


_NAMED_EXAMPLES = (
    "post-code-seeded-defects.md",
    "post-code-clean.md",
    "post-code-missing-plan.md",
    "post-code-warning-only.md",
)


def test_each_example_counts_at_its_own_head_and_not_at_another() -> None:
    """A reviewer copies an example's shape, and `wfctl review check` drops a
    report it can't count, so an example `judge` refuses teaches a report the
    panel never sees. The warning-only example exists because a report with
    no unresolved row looks finished, and one that approved with its
    `WARNING` standing would let a missing verification pass (FR-008)."""
    examples = _examples()
    for name in _NAMED_EXAMPLES:
        assert name in examples, name
        text = examples[name]
        head = re.search(r"^Reviewed: ([0-9a-f]{7,})$", text, re.M)
        assert head, name
        assert judge(text, head.group(1)) is None, name
        assert judge(text, "0" * 40) is not None, name

    warning_only = examples["post-code-warning-only.md"]
    assert all(r["status"] != "unresolved" for r in _rows(warning_only))
    findings = _findings(warning_only)
    assert [f.split(" ", 1)[0] for f in findings] == ["WARNING"]
    assert verdict_at_end(warning_only) == "request changes"


def test_the_post_code_review_takes_a_private_case_by_its_ids() -> None:
    """C72. Security review s1, run 005. Only the pre-code rubric took a private
    outcome, so this review asked for the failure line and the answer's words,
    and the fix would have put them in the pushed test plan."""
    rubric = _flat(_skill_text("testing-review/references/post-code-rubric.md"))
    report = _flat(_skill_text("testing-review/references/post-code-report.md"))

    assert "A case for an obligation whose outcome is `the maintainer has the outcome` gives only IDs and commits. Don't ask for its failure line" in rubric
    assert "Never quote a private answer or describe what its test checks" in report
    assert "add one `WARNING` asking the maintainer to confirm that the test shows their answer" in report


def test_a_private_answer_closes_its_question_unread() -> None:
    """C72. Code review c1, run 005. The reviewer can't read an answer given in
    private, so a correct one kept its obligation unresolved. Every item that
    reads an `answered:` line points to rule 21, so the exception is there."""
    report = _flat(_skill_text("testing-review/references/post-code-report.md"))
    skill = _flat(_skill_text("testing-review/SKILL.md"))
    twenty_one = report[report.index("21. A question with an `answered:` line") : report.index("22. An obligation whose")]
    twenty_two = report[report.index("22. An obligation whose") :]

    assert "Rule 22 is the exception, for a private answer" in twenty_one
    assert "closes its question without being read or quoted" in twenty_two
    assert "The confirmation isn't private, so rule 21 applies to it" in twenty_two
    assert "once rule 21 reads its `answered:` line, or rule 22 closes it" in report
    assert "If the answer gives the outcome, or says the maintainer has it, run `/test-planning`" in skill


def _flat(text: str) -> str:
    """The text with its line breaks and runs of spaces collapsed, so a phrase
    a reflow splits across two lines still matches."""
    return " ".join(text.split())


def _reconciling() -> str:
    """The reconciliation section of the testing review skill."""
    return _section(
        _skill_text("testing-review/SKILL.md"), "### Reconciling post-code findings"
    )


def test_the_panel_skill_sends_a_testing_group_to_the_reconciliation_section() -> None:
    """The coordinator reads `fanning-out-code-review` Step 5 and nothing else
    when it reconciles. Without a pointer there, it reconciles a testing
    finding like a code finding and rejects or accepts an unresolved
    obligation that only a fix or a person can close (FR-012, FR-013)."""
    panel = _skill_text("fanning-out-code-review/SKILL.md")
    # Step 5's sample table opens with a `##` line, so the step runs to Step 6.
    step5 = panel[panel.index("## Step 5:"):panel.index("## Step 6:")]
    pointer = _block_with(step5, "`testing-review`")
    assert "### Reconciling post-code findings" in pointer
    assert "`escalated`" in pointer
    assert "### Reconciling post-code findings" in _skill_text("testing-review/SKILL.md")


def test_the_pr_body_names_each_escalated_and_withdrawn_obligation() -> None:
    """A reviewer reads only the PR body, so an obligation the plan escalated
    or withdrew is invisible unless the body names it. A template with no
    testing section and no Additional Context would leave the agent nowhere
    to put it, so the rule names the template's last section (FR-020). The
    panel's own output still stays out of the description."""
    skill = _skill_text("opening-a-change/SKILL.md")
    start = skill.index("Name each open question the test plan")
    end = skill.index("\n- **", start)
    rule = _flat(skill[start:end])
    assert re.search(r"marks `escalated`[^.]*`Escalations` entry", rule)
    assert re.search(r"marks `withdrawn`[^.]*reason", rule)
    assert "Additional Context" in rule
    assert "last section" in rule
    assert "None of the panel's output goes in the description." in skill


def test_an_escalated_testing_finding_runs_test_planning_for_that_obligation_alone() -> None:
    """The coordinator escalates an unresolved obligation through
    `/test-planning`. A run that treated it like any other refinement could
    withdraw the obligation or rewrite its expected outcome, which closes
    the finding by changing the question rather than answering it (FR-013)."""
    skill = _skill_text("test-planning/SKILL.md")
    when = _flat(_section(skill, "## When to run it"))
    assert re.search(r"escalat\w+ [^.]*testing (review )?finding", when)
    steps = _flat(_section(skill, "## Steps"))
    assert re.search(r"doesn't withdraw the obligation[^.]*expected outcome", steps)


def test_the_reconciliation_names_no_agent_sign_off_and_rules_out_an_equivalence_claim() -> None:
    """Under auto-approve the agent once signed off at the round cap, so this
    section told it to stop for an unresolved or escalated obligation first
    (FR-025). Only the user signs off now, and `opening-a-change` Step 1 puts
    those questions to them, so the section names no agent sign-off (#1232).
    The fixed forms are what a later check reads, so an example that strays
    from them teaches a form that check can't parse. An implementing agent's
    equivalence claim is the one rejection the section rules out by name
    (FR-024)."""
    section = _flat(_reconciling())
    assert "agent-sign-off" not in section
    assert re.search(r"equivalence claim[^.]*doesn't support a rejection", section)

    contract = _flat(_skill_text("testing-review/references/post-code-report.md"))
    assert "` · Decides: <who>`" in contract
    allowed = {*_STATUSES, "withdrawn"}
    for name, text in _examples().items():
        for row in _rows(text):
            assert row["status"] in allowed, (name, row["obligation"])
        for finding in _findings(text):
            if "Decides" in finding:
                assert re.search(r" · Decides: \S+$", finding), (name, finding)
