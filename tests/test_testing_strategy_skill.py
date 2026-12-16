"""The rules the `testing-strategy` skill sets that show in a file a test can read.

The skill drafts a repository's testing policy as proposed records, and the
planning and review skills in #877 to #879 read those records by name. Most of
what the skill does happens in a conversation with the maintainer and shows in
no file, so the quickstart runs check it. What does show is checked here, in
two halves:

1. The shipped skill folder, its template, the command wrapper, and the line
   `architecture-decisions` carries. A repository that installs the skill gets
   exactly these files, so a drift here reaches every repository.
2. The policy records and notes page wfctl commits for itself, produced by
   running the skill. They are the first real output of the template, and
   #877 reads them first.

The checks are numbered as in research R-006 of #876, and each docstring names
the requirement it holds.
"""
from __future__ import annotations

import re
from fnmatch import fnmatchcase
from importlib.resources import files
from pathlib import Path

import pytest

from wfctl.arch import (
    POLICY_KEYS,
    POLICY_PREFIX,
    Record,
    contexts,
    load_records,
    policy_shape_problems,
)

# Resolved through `files("wfctl")` rather than the working tree, as in
# `test_skill_cross_references`: conftest's autouse `bundle` fixture repoints
# the install bundle at a fake tree, and this file reads the real one.
_AGENTS = Path(str(files("wfctl"))) / "agents"
_SKILL_DIR = _AGENTS / "skills" / "testing-strategy"
_SKILL = _SKILL_DIR / "SKILL.md"
_TEMPLATE = _SKILL_DIR / "policy-record-template.md"
_QUESTION_BANK = _SKILL_DIR / "references" / "question-bank.md"
_WRAPPER = _AGENTS / "commands" / "testing-strategy.md"
_ARCH_DECISIONS = _AGENTS / "skills" / "architecture-decisions" / "SKILL.md"
_CODE_REVIEW = _AGENTS / "skills" / "code-review" / "SKILL.md"

# wfctl's own arch root, which holds the records this branch commits. The
# working tree, not the bundle, since the records are not package data.
_ARCH = Path(__file__).resolve().parents[1] / "docs" / "architecture"
_NOTES = _ARCH / "domain" / "testing-strategy.md"

_GRANTS = {
    "Read",
    "Glob",
    "Grep",
    "Write",
    "Edit",
    "Bash(wfctl arch context*)",
    "Bash(wfctl arch-root)",
    "Bash(wfctl arch check*)",
    "Bash(wfctl status --json)",
}
# The formats `contracts/skill-output.md` gives for the notes page's `## Areas`
# lines. Pinned here so the template can't drop or reword one without the
# contract changing with it.
_AREA_FORMATS = [
    "No contexts on the domain page; areas are the names the maintainer gave",
    "<area>: interview not yet offered",
    "<area>: interview not yet offered; <reason> found, unattended run",
    "<area>: interview offered <date> (<reason>), no answer yet",
    "<area>: interview offered <date> (<reason>), declined; the repo-wide policy applies",
    "<area>: interview offered <date> (<reason>), answered <date>; see <slug>",
]
_NO_CONTEXTS = _AREA_FORMATS[0]


# --- reading -----------------------------------------------------------------


def _frontmatter(text: str) -> dict[str, str]:
    """Top-level `key: value` lines between the opening and closing `---`."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    found = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        name, sep, value = line.partition(":")
        if sep and not name.startswith((" ", "\t", "#")):
            found[name.strip()] = value.strip()
    return found


def _unfenced(text: str) -> list[str]:
    """The lines outside fenced blocks, so a heading drawn inside a diagram
    doesn't count as a section."""
    kept, fence = [], ""
    for line in text.splitlines():
        stripped = line.lstrip()
        if fence:
            if stripped.startswith(fence) and stripped.strip("`~") == "":
                fence = ""
            continue
        match = re.match(r"(`{3,}|~{3,})", stripped)
        if match:
            fence = match.group(1)
            continue
        kept.append(line)
    return kept


def _section(text: str, heading: str) -> list[str]:
    """The lines under `heading`, up to the next level-2 heading, outside fences."""
    lines = _unfenced(text)
    try:
        start = [line.strip() for line in lines].index(heading)
    except ValueError:
        return []
    body = []
    for line in lines[start + 1 :]:
        if line.startswith("## "):
            break
        body.append(line)
    return body


def _raw_section(heading_prefix: str) -> str:
    """The text of `SKILL.md` from the heading starting with `heading_prefix`
    to the next level-2 heading, with fenced blocks kept.

    `_section` drops fenced blocks, and the closing lines and prompts the skill
    prints sit inside them, so a test that pins one of those reads here. A
    `## ` line inside a fence doesn't end the section.
    """
    kept: list[str] = []
    fence = ""
    for line in _SKILL.read_text().splitlines():
        stripped = line.lstrip()
        if not fence and line.startswith("## "):
            if kept:
                break
            if line.startswith(heading_prefix):
                kept.append(line)
            continue
        if kept:
            kept.append(line)
        if fence:
            if stripped.startswith(fence) and stripped.strip("`~") == "":
                fence = ""
        elif match := re.match(r"(`{3,}|~{3,})", stripped):
            fence = match.group(1)
    assert kept, f"no heading starting {heading_prefix!r} in {_SKILL.name}"
    return "\n".join(kept)


def _flat(text: str) -> str:
    """`text` with every run of whitespace collapsed to one space, so a
    sentence the skill wraps across two lines still matches as one string."""
    return " ".join(text.split())


def _template_block(heading: str) -> str:
    """The one four-backtick block under `heading` in the template.

    Four backticks because a skeleton's drawing is a three-backtick block, and
    a three-backtick outer fence would end at the drawing's first line.
    """
    text = _TEMPLATE.read_text()
    match = re.search(
        rf"^{re.escape(heading)}\n.*?^````[^\n]*\n(.*?)^````\s*$",
        text,
        re.MULTILINE | re.DOTALL,
    )
    assert match, f"{heading} holds no four-backtick block in {_TEMPLATE.name}"
    return match.group(1)


_SKELETONS = {
    "repo-wide": "## Repo-wide policy",
    "area": "## Area policy",
}


def _live_policies() -> list[tuple[str, str]]:
    """wfctl's proposed and accepted policy records, as (slug, text).

    Superseded ones are left out: a misnamed record that was accepted keeps its
    slug once a correctly named record supersedes it, and a check that read it
    would fail on a record nobody can fix (R-006, PR-022).
    """
    return [
        (r.slug, r.body)
        for r in load_records(_ARCH)
        if r.slug.startswith(POLICY_PREFIX) and r.status in ("proposed", "accepted")
    ]


def _grants(path: Path) -> str:
    front = path.read_text().split("---")[1]
    return next(ln for ln in front.splitlines() if ln.startswith("allowed-tools:"))


def _area_lines() -> list[str]:
    return [
        line.strip().removeprefix("- ")
        for line in _section(_NOTES.read_text(), "## Areas")
        if line.strip()
    ]


# --- checks the same in every rule, for a record or a skeleton ---------------


def _shape_problems(name: str, text: str) -> list[str]:
    """wfctl's verdict on `text` as a proposed policy, so this suite and
    `wfctl doctor` judge a policy's shape with one definition (#890). The
    slug and status are fixed, since a skeleton has neither a file name nor
    a status wfctl would check."""
    record = Record(
        slug=POLICY_PREFIX, path=Path(f"{name}.md"), status="proposed", supersedes="", body=text
    )
    return [r.problem for r in policy_shape_problems(record)]


def _assert_policy_keys(name: str, text: str) -> None:
    assert _frontmatter(text), f"{name}: no frontmatter"
    keys = [p for p in _shape_problems(name, text) if p.startswith("has '")]
    assert not keys, f"{name}: {keys}"


def _assert_scope_sections(name: str, text: str) -> None:
    sections = [p for p in _shape_problems(name, text) if not p.startswith("has '")]
    assert not sections, f"{name}: {sections}"


def _assert_open_decisions(name: str, text: str) -> None:
    body = [line for line in _section(text, "## Open decisions") if line.strip()]
    assert body, f"{name}: no ## Open decisions section, or it's empty"
    if [line.strip() for line in body] == ["None."]:
        return
    items: list[str] = []
    for line in body:
        if line.startswith("- "):
            items.append(line)
        elif items:
            items[-1] += " " + line.strip()
        else:
            pytest.fail(f"{name}: text under ## Open decisions that isn't an item: {line!r}")
    for item in items:
        assert "Decides:" in item and "Default:" in item, (
            f"{name}: an open decision names who decides and the default: {item!r}"
        )


# --- 1 to 4: the shipped folder ----------------------------------------------


def test_the_skill_folder_holds_only_its_three_files() -> None:
    """Check 1 (FR-003, `876-skill-has-no-adapter`). The draft package carried
    a wfctl adapter file and `agents/openai.yaml` in each skill folder, and
    either one would install the wfctl repository's own rules into every
    repository. Passes on an empty folder, since it guards against a file
    being added."""
    allowed = {"SKILL.md", "policy-record-template.md", "references/question-bank.md"}
    shipped = {
        p.relative_to(_SKILL_DIR).as_posix() for p in _SKILL_DIR.rglob("*") if p.is_file()
    } if _SKILL_DIR.is_dir() else set()
    assert shipped <= allowed, f"unexpected files: {shipped - allowed}"


def test_skill_md_names_the_wfctl_commands_it_runs() -> None:
    """Check 2 (FR-003, FR-013). The skill reads the in-force records and the
    arch root through wfctl, and ends by printing the accept command it never
    runs. A skill that dropped one of the three would read the wrong root or
    leave the maintainer without the command that puts the policy in force."""
    text = _SKILL.read_text()
    for command in ("wfctl arch context", "wfctl arch-root", "wfctl arch accept"):
        assert command in text, command


def test_the_question_bank_lists_exactly_three_area_reasons() -> None:
    """Check 3 (FR-016a). The three reasons are why the skill offers an area
    interview at all, and every repository gets the same list. A fourth reason
    added in passing would widen every repository's interviews without a
    decision."""
    items = [
        line
        for line in _section(_QUESTION_BANK.read_text(), "## Area reasons")
        if re.match(r"\d+\. ", line)
    ]
    assert len(items) == 3, items


def test_no_shipped_file_names_the_wfctl_repository() -> None:
    """Check 4 (SC-005). Each of these strings holds only in the wfctl
    repository, and the skill reaches every repository that installs it. The
    skill names the arch root as `<arch-root>`, from `wfctl arch-root`."""
    for path in _SKILL_DIR.rglob("*.md") if _SKILL_DIR.is_dir() else []:
        text = path.read_text()
        for needle in ("uv run", "docs/architecture", "wfctl/agents/", ".github/scripts/"):
            assert needle not in text, f"{path.relative_to(_SKILL_DIR)}: {needle}"


def test_no_shipped_file_names_one_of_wfctls_contexts() -> None:
    """Check 4, second half (SC-005). The quickstart found the question bank's
    area-reason example naming `worktree-guard`, one of wfctl's own contexts,
    which the fixed strings above don't list. A repository reading that example
    looks for an area it doesn't have. Read in backticks only, since a context
    name such as `attention` is also an ordinary word."""
    names = contexts(_ARCH) or ()
    assert names, "wfctl's domain page names no contexts, so this check reads nothing"
    for path in _SKILL_DIR.rglob("*.md") if _SKILL_DIR.is_dir() else []:
        text = path.read_text()
        for name in names:
            assert f"`{name}`" not in text, f"{path.relative_to(_SKILL_DIR)}: `{name}`"


# --- 5 to 7 and 10: the template's halves ------------------------------------


@pytest.mark.parametrize("scope", sorted(_SKELETONS))
def test_each_template_skeleton_has_only_the_policy_keys(scope: str) -> None:
    """Check 5, template half (FR-008, FR-009). A key beyond these four, such
    as one naming the repo-wide policy, goes stale on the first revision and
    wfctl doesn't warn about it."""
    _assert_policy_keys(scope, _template_block(_SKELETONS[scope]))


@pytest.mark.parametrize("scope", sorted(_SKELETONS))
def test_each_template_skeleton_has_its_scopes_sections(scope: str) -> None:
    """Check 6, template half (FR-008, FR-009). Readers tell a repo-wide policy
    from an area policy by the `governs` field, and expect the sections that
    go with it."""
    block = _template_block(_SKELETONS[scope])
    _assert_scope_sections(scope, block)
    assert ("governs" in _frontmatter(block)) == (scope == "area"), scope


@pytest.mark.parametrize("scope", sorted(_SKELETONS))
def test_each_template_skeleton_shapes_its_open_decisions(scope: str) -> None:
    """Check 7, template half (FR-011). A guessed rule reads as approved once
    the record is accepted, so every open question names who decides it and
    the default that holds until then."""
    _assert_open_decisions(scope, _template_block(_SKELETONS[scope]))


def test_the_template_carries_the_notes_page_formats() -> None:
    """Check 10, template half (FR-016). `SKILL.md` and this test both read
    the `## Areas` formats from the template, so the template has to carry
    every one the contract lists."""
    lines = [ln.strip() for ln in _template_block("## Notes page lines").splitlines() if ln.strip()]
    assert lines == _AREA_FORMATS


# --- 5 to 11: the records half -----------------------------------------------


def test_wfctl_commits_its_own_policy_and_notes_page() -> None:
    """FR-019. The checks below read wfctl's policy records and notes page,
    and they pass vacuously over an empty folder. This one fails instead, so
    deleting wfctl's records turns the suite red rather than quietly skipping
    every check written for them."""
    assert (_ARCH / "testing-policy.md").is_file()
    assert _NOTES.is_file()


def test_each_committed_policy_has_only_the_policy_keys() -> None:
    """Check 5, records half (FR-008, FR-009)."""
    for slug, text in _live_policies():
        _assert_policy_keys(slug, text)


def test_each_committed_policy_has_its_scopes_sections() -> None:
    """Check 6, records half (FR-008, FR-009, FR-014b). A record whose name
    starts with `testing-policy` and fails this is a misnamed record, which a
    planning skill would read as policy. In wfctl's own repository, this is
    the check that holds the reserved prefix."""
    for slug, text in _live_policies():
        _assert_scope_sections(slug, text)


def test_section_10_names_the_keys_and_sections_wfctl_checks() -> None:
    """#890. Section 10 is the rule a run of the skill applies, and `wfctl
    doctor` applies `policy_shape_problems`. The suite reads the shape through
    wfctl's check, so this is the one place the skill's prose is held to it.
    A key or section added to one and not the other fails here."""
    text = _flat(_raw_section("## 10."))
    keys = re.search(r"frontmatter holds only (.*?), and either", text)
    assert keys, "section 10 no longer lists the frontmatter keys"
    assert tuple(re.findall(r"`([a-z]+)`", keys.group(1))) == POLICY_KEYS
    named = set(re.findall(r"`## ([A-Z][a-z]+)`", text))
    assert named == {"Rules", "Exemptions", "Adds", "Relaxes"}
    wide = _shape_problems("wide", "---\nstatus: proposed\n---\n")
    area = _shape_problems("area", "---\nstatus: proposed\ngoverns: x\n---\n## Rules\n")
    checked = {m for p in wide + area for m in re.findall(r"'## ([A-Za-z]+)'", p)}
    assert checked == named


def test_each_committed_policy_shapes_its_open_decisions() -> None:
    """Check 7, records half (FR-011)."""
    for slug, text in _live_policies():
        _assert_open_decisions(slug, text)


def test_each_superseded_policy_names_a_ratified_successor() -> None:
    """Check 8 (R-008). An old policy is marked superseded only when the
    maintainer accepts its revision. Marked earlier, no policy for that scope
    is in force, and `doctor`'s orphan check doesn't catch it, since it counts
    a successor of any status. A successor that is itself superseded passes,
    because a second revision supersedes the first. The successor is looked
    for among every record, since an accepted misnamed record is superseded by
    one whose name doesn't start with the prefix."""
    records = load_records(_ARCH)
    ratified = {
        name.strip()
        for r in records
        if r.status in ("accepted", "superseded")
        for name in r.supersedes.split(",")
        if name.strip()
    }
    for r in records:
        if r.slug.startswith("testing-policy") and r.status == "superseded":
            assert r.slug in ratified, f"{r.slug}: superseded with no accepted successor"


def test_the_notes_page_never_reads_as_the_domain_page() -> None:
    """Check 9 (FR-015). The domain-page parser reads any page under `domain/`
    that says it's accepted and lists contexts. A notes page with either line
    would change the repository's context list, and the notes page binds
    nothing."""
    header = []
    for line in _NOTES.read_text().splitlines():
        if line.startswith("## "):
            break
        header.append(line.strip())
    for line in header:
        assert not line.startswith(("Contexts:", "Outside parties:")), line
        assert line != "State: accepted", line


def test_each_area_line_uses_a_template_format() -> None:
    """Check 10, records half (FR-016). The next run reads these lines to know
    which interviews were offered, declined, or never offered, so a line in
    none of the formats is one it can't read."""
    patterns = [
        re.compile(
            "".join(".+" if part.startswith("<") else re.escape(part)
                    for part in re.split(r"(<[^>]+>)", fmt)) + "$"
        )
        for fmt in _AREA_FORMATS
    ]
    lines = _area_lines()
    assert lines, "no lines under ## Areas"
    for line in lines:
        assert any(p.match(line) for p in patterns), line


def test_each_area_the_notes_page_names_is_a_context() -> None:
    """Check 11 (FR-016a). wfctl's domain page names its contexts, so every
    area on the notes page is one of them. A name that isn't would put an area
    policy's `governs` on no page, and `wfctl arch context` would print that
    policy on every branch."""
    known = set(contexts(_ARCH) or ())
    for line in _area_lines():
        if line == _NO_CONTEXTS:
            continue
        area = line.split(":", 1)[0]
        assert area in known, f"{area} isn't on the domain page's Contexts line"


# --- the quickstart's findings in SKILL.md -----------------------------------
#
# These hold rules the quickstart runs broke, or found missing. The behavior
# shows only in a run, so each test pins the sentence the run needed to read.

_OPEN_DECISIONS = "## 9. Open decisions and unattended runs"
_NOTES_PAGE = "## 11. The notes page"


def test_an_open_decision_about_an_exemption_defaults_to_no_exemption() -> None:
    """T026 run 1 wrote an open decision as "docs-only changes need no new
    test", with that looser reading as its `Default`. The question bank asks
    about exemptions in the negative, so a run that copies the question's
    wording into the item lands on the waiver. Once the record is accepted,
    that default reads as an approved exemption nobody decided."""
    section = "\n".join(_section(_SKILL.read_text(), _OPEN_DECISIONS))
    assert "the exemption doesn't apply" in section


def test_an_unattended_run_says_which_closing_line_it_leaves_out() -> None:
    """T026 found section 9 telling an unattended run to print "the same
    closing lines" while offering no interview, which left the area offer line
    unresolved. Printed, it tells the maintainer an interview is under way
    that never started."""
    section = "\n".join(_section(_SKILL.read_text(), _OPEN_DECISIONS))
    assert "area offer line" in section


def test_the_notes_page_rule_says_when_a_run_leaves_it_alone() -> None:
    """T026 runs 2 to 4 found nothing new and left the notes page as it was,
    while section 11 said to write it on every run. The runs were right, since
    a rewrite with nothing new changes nothing, but a rule the runs break
    teaches the next run to ignore it."""
    section = "\n".join(_section(_SKILL.read_text(), _NOTES_PAGE))
    assert "on every run" not in section
    assert "leaves the page as it is" in section


# --- the four cases #893 found outside wfctl ---------------------------------
#
# The #876 quickstart ran the skill against pfms, a repository that isn't
# wfctl, and reached four cases the skill had no rule for. Each test pins the
# sentence or printed line a run needs to read.


def test_section_12_names_the_records_and_model_the_domain_when_there_are_no_contexts() -> None:
    """The #876 run found accepted pfms records showing a reason for an area
    policy, and no domain page to tie them to. It printed the plain
    no-contexts line and dropped the reasons without telling the maintainer,
    who then had no way to learn an area policy was warranted (FR-001)."""
    section = _raw_section("## 12.")
    assert "These accepted records show a reason for an area policy:" in section
    assert "/model-the-domain" in section


def test_the_plain_no_contexts_line_is_unchanged() -> None:
    """A repository with no contexts and no record showing an area reason gets
    the line it got before #893. Rewording it would change the output for the
    case that already worked (FR-004)."""
    line = "No contexts on the domain page, so no area interviews are offered. Name an area to ask for one."
    assert line in _raw_section("## 12.").splitlines()


def test_section_2_notes_records_with_no_area_on_every_run() -> None:
    """Section 8 returns early when the repo-wide policy is only proposed, and
    an unattended run offers no interview. If the records line were left to
    section 8, both of those runs would skip it, which is the case the #876
    run met (FR-002)."""
    items = [_flat(item) for item in re.split(r"\n(?=\d+\. )", _raw_section("## 2."))]
    found = [i for i, item in enumerate(items) if "**Report records with no area**" in item]
    assert found, "section 2 has no item for records with no area"
    later = [i for i, item in enumerate(items) if "(section 8)" in item]
    assert later and found[0] < later[0], "the item has to come before the one that runs section 8"
    item = items[found[0]]
    assert "on every run" in item
    assert "both modes" in item
    assert "whatever the repo-wide policy's status" in item


def test_section_8_derives_no_area_name_from_a_record() -> None:
    """A record about account deletion would suggest an area called
    `account-deletion`, which no domain page lists. An area policy governing
    it would print on every branch, so the skill names the record and leaves
    the area to the maintainer (FR-005)."""
    section = _flat(_raw_section("## 8."))
    assert "Never derive an area name from a record's name or slug" in section


def test_section_3_checks_two_files_answer_the_same_part_and_ranks_none() -> None:
    """In pfms, `AGENTS.md:294` names `pnpm test:e2e` as the E2E command, and
    `.claude/context/testing.md:167` says no E2E suite is used. The #876 run
    met them and had no rule for two files that disagree. A run that
    picks the newer or more formal file writes a rule nobody chose, and a run
    that compares whole questions rather than their parts reports a conflict
    between a file about whether the suite exists and one about whether CI
    gates it (FR-006, FR-009)."""
    section = _flat(_raw_section("## 3."))
    assert "opposite answers to the same part of a question" in section
    assert "No file outranks another because of its type or how recently it changed" in section
    assert "Which one is true?" in section


def test_section_4_names_the_maintainer_at_the_pr_when_no_reviewer_is_named() -> None:
    """pfms has one maintainer and no `CODEOWNERS` file. Without a fallback,
    the drawing names nobody as validator, or names the agent. Either way,
    nobody but the agent checks the exemptions the agent claims (FR-010)."""
    section = _flat(_raw_section("## 4."))
    assert "the maintainer validates the classification, at the PR" in section
    assert "never the agent that classified the change" in section


def test_section_2_records_item_covers_a_repository_with_no_domain_page() -> None:
    """Section 1 step 5 defines the domain page as the file that has a
    `Contexts` line, so a condition reading "the domain page has no
    `Contexts` line" is never true, and pfms, which has no domain page at
    all, would drop the records line on the unattended path (code review
    c1, c2, c3 on #893)."""
    section = _flat(_raw_section("## 2."))
    assert "If there's no domain page, or its `Contexts` line names no area" in section


def test_section_8_treats_an_empty_contexts_line_as_no_contexts() -> None:
    """An accepted domain page can carry a `Contexts` line that names nothing,
    and `contexts()` returns an empty tuple for it. A condition that asks only
    whether the line exists sends that repository down the path with areas,
    where there are none to offer, and the records line pointing to
    `/model-the-domain` never prints (CodeRabbit on PR #922)."""
    section = _flat(_raw_section("## 8."))
    assert "If there's no domain page, or its `Contexts` line names no area" in section


def test_section_1_reads_each_accepted_record_in_full() -> None:
    """`wfctl arch context --all` prints only the first paragraph of each
    record's decision. A record that gives its area reason further down, in
    its Context or later in its Decision, would be left off the records line
    (Codex on PR #922)."""
    section = _flat(_raw_section("## 1."))
    assert "read each accepted record's file in full" in section


def test_section_2_drops_name_an_area_while_the_policy_is_only_proposed() -> None:
    """While the repo-wide policy is only proposed, section 8 step 1 tells
    the maintainer to accept it before asking for an area policy. A records
    line ending "Or name an area" in the same run says the opposite (code
    review c4 on #893)."""
    section = _flat(_raw_section("## 2."))
    assert "leave off `Or name an area.`" in section


def test_section_2_counts_a_policy_this_run_drafts_as_not_accepted() -> None:
    """Section 2 notes the records line before item 4 drafts the repo-wide
    policy. On a first run, the pfms case, no policy exists yet when the line
    is noted, so a condition reading "while the policy is only proposed"
    keeps "Or name an area" beside the line telling the maintainer to accept
    the policy first (code review run 002, c3 and c4 on #893)."""
    section = _flat(_raw_section("## 2."))
    assert "While no repo-wide policy is accepted, including one this run drafts" in section
    assert "after you accept <slug>" in section


def test_the_question_bank_leaves_policy_records_out_of_reason_3() -> None:
    """Section 8 step 4 reads reason 3 from the question bank, not from
    section 1's list. An accepted `testing-policy-billing` is an accepted
    record about how to test `billing`, so without the exclusion in reason 3
    every later run offers `billing` an interview for a policy it already has
    (code review run 002, c2, c3 and c4 on #893)."""
    reasons = _flat("\n".join(_section(_QUESTION_BANK.read_text(), "## Area reasons")))
    assert "A `testing-policy*` record isn't one" in reasons


def test_section_8_sends_an_area_with_an_accepted_policy_to_a_revision() -> None:
    """If the maintainer asks for an area that already has an accepted
    policy, answering an interview would write to the accepted record's own
    path, and the skill never edits an accepted record (code review run 002,
    c3 on #893)."""
    section = _flat(_raw_section("## 8."))
    assert "An area that already has an area policy, proposed or accepted, gets no offer" in section
    assert "a change to its policy is a revision (section 6)" in section


def test_section_1_leaves_testing_policy_records_out_of_the_area_reasons() -> None:
    """Reason 3 counts an accepted record about how to test an area, and an
    accepted `testing-policy` record matches that wording. Without the
    exclusion, a repository with no contexts would see its own repo-wide
    policy listed as a reason for an area policy (code review c1, c2, c4 on
    #893)."""
    section = _flat(_raw_section("## 1."))
    assert "Leave out every `testing-policy*` record" in section


def test_section_8_prints_the_records_line_once() -> None:
    """Section 2 already notes the records line for the closing lines, and
    section 8 step 2 reaches the same case when the policy is accepted. A
    literal run that follows both prints the line twice (code review c1, c2,
    c3, c4 on #893)."""
    section = _flat(_raw_section("## 8."))
    assert "the records line section 2 already noted, and print it once" in section


def _interview_paragraph() -> str:
    """Section 8's paragraph that writes an area policy, from "When the
    maintainer answers an interview" to the relaxation rule below it."""
    section = _flat(_raw_section("## 8."))
    start = section.index("When the maintainer answers an interview")
    return section[start : section.index("**A relaxation is never written", start)]


def test_every_route_to_an_area_policy_checks_for_an_accepted_one() -> None:
    """Section 8 step 2 lets the maintainer name an area when the repository
    has no contexts, and that route ends in the same paragraph as step 4's,
    the one that copies the skeleton to `testing-policy-<area>.md`. The
    accepted-policy check was only in step 4, so step 2's route wrote over an
    accepted record (code review run 003, c1, c2, c3, c4 on #893)."""
    paragraph = _interview_paragraph()
    assert "If one is accepted, write nothing to it" in paragraph
    assert "a change to its policy is a revision (section 6)" in paragraph


def test_every_route_to_an_area_policy_finds_it_by_governs_not_file_name() -> None:
    """Once a revision of an area policy is accepted, `testing-policy-<area>.md`
    is superseded and the policy in force is `testing-policy-<area>-<change>.md`.
    A check that read only the first file found a superseded record, fell
    through to copying the skeleton over it, and missed the accepted revision
    (code review run 004, c1, c2; security run 005 notes from s2, s4 on
    #893)."""
    paragraph = _interview_paragraph()
    assert "whose `governs` field names the area" in paragraph
    assert "You never write over a record that already has the name" in paragraph


def test_every_route_to_an_area_policy_updates_a_proposed_one_in_place() -> None:
    """Copying the skeleton over a proposed area policy drops the answers the
    last run wrote into it, and section 5 says a re-run keeps them."""
    assert "If one is proposed, update it in place (section 5)" in _interview_paragraph()


def test_an_area_with_an_accepted_policy_keeps_its_answered_line() -> None:
    """Section 8 step 4 gave every area without an offer `interview not yet
    offered`, and section 9 gave every area showing a reason the unattended
    line. Either one replaced the `answered <date>; see <slug>` line of an
    area whose policy is already accepted, so the notes page no longer named
    that policy (code review run 003, c2, c3 on #893)."""
    keeps = "keeps its `answered <date>; see <slug>` line"
    assert keeps in _flat(_raw_section("## 8."))
    assert keeps in _flat(_raw_section("## 9."))


def test_an_area_with_a_proposed_policy_keeps_its_answered_line_too() -> None:
    """The run 003 fix kept the answered line only for an accepted area
    policy. An area whose interview is answered and whose policy is still
    proposed was offered a second interview in step 4, and section 9 gave it
    the unattended line, so the notes page stopped naming the draft (code
    review run 004, c1, c2 on #893)."""
    covers = "an area policy, proposed or accepted,"
    assert covers in _flat(_raw_section("## 8."))
    assert covers in _flat(_raw_section("## 9."))


def test_section_12_shows_the_records_line_for_a_policy_not_yet_accepted() -> None:
    """Section 2 asks for a records line without `Or name an area.` while no
    repo-wide policy is accepted, but section 12 showed only the other form.
    A run that copied it kept the sentence section 8 step 1 rules out (code
    review run 003, c1, c2, c3, c4 on #893)."""
    lines = _raw_section("## 12.").splitlines()
    assert (
        "To tie them to areas, write a domain page with a Contexts line "
        "(/model-the-domain does this), then run /testing-strategy again "
        "after you accept <slug>."
    ) in lines


def test_a_new_area_policy_skips_any_name_a_record_already_has() -> None:
    """The run 004 fix kept a new area policy off a superseded or rejected
    `testing-policy-<area>.md`, but wfctl has a fifth status, `retired`, and a
    misnamed record can hold that name with another `governs` field. Both
    were still written over (code review run 005, c1, c3 on #893)."""
    paragraph = _interview_paragraph()
    assert "If any record already has that name, whatever its status" in paragraph
    assert "with no `supersedes` field" in paragraph


def test_the_area_policy_lookup_runs_in_order() -> None:
    """An area can have an accepted policy and a proposed revision of it at
    once. Both rules match, and only their order says the run updates the
    revision rather than starting another one (security run 006, s3 on
    #893)."""
    assert "Check these in order, and act on the first that matches" in _interview_paragraph()


def test_the_repo_wide_policy_skips_a_rejected_record_too() -> None:
    """Section 2 item 4 drafted a repo-wide policy only when no record
    without a `governs` field existed, whatever its status, so one rejected
    `testing-policy.md` stopped every later draft. Section 4 then had no rule
    against writing over it (code review run 005, c1, c2 on #893)."""
    assert "no proposed or accepted `testing-policy*` record without a `governs` field" in _flat(
        _raw_section("## 2.")
    )
    assert "If any record already has that name, whatever its status" in _flat(
        _raw_section("## 4.")
    )


def test_offers_find_an_area_policy_by_its_governs_field() -> None:
    """Section 8 step 4 and section 9 skip an area that already has a policy,
    but said nothing about how to find one. A lookup by file name finds the
    superseded `testing-policy-<area>.md` and offers the area a second
    interview (code review run 005, c1 on #893)."""
    found = "found by its `governs` field"
    assert found in _flat(_raw_section("## 8."))
    assert found in _flat(_raw_section("## 9."))


def test_closing_lines_name_a_policy_by_its_slug() -> None:
    """A policy can carry a `-<change>` name when its plain name is taken, so
    a closing line that spells out `testing-policy-<area>`, or the accept
    command for `testing-policy`, names a record that may not exist (code
    review run 005, c3, c4 on #893)."""
    section = _raw_section("## 12.")
    assert "  - testing-policy-<area>: relaxes" not in section
    assert "accept testing-policy " not in section


def test_the_template_names_the_fallback_for_a_taken_area_name() -> None:
    """The template is what a run copies from, and it gave an area policy only
    the plain name and the revision name (code review run 005, c3, c4 on
    #893)."""
    text = _flat(_TEMPLATE.read_text())
    assert "If a record already has that name" in text


def test_no_prose_line_in_the_skill_is_left_short_by_a_reflow() -> None:
    """Two edits in #893 left a wrapped sentence broken after a few words,
    such as "If nobody is at" on its own line, which reads as a finished
    line in a raw view (code review run 003, c4). A line ending in a colon,
    such as "line:", introduces what follows and is short on purpose."""
    body = _SKILL.read_text().split("---", 2)[2]
    lines = _unfenced(body)
    short = [
        line
        for line, after in zip(lines, lines[1:])
        if line.strip()
        and after.strip()
        and not re.match(r"\s*(\d+\.|-)\s", after)
        and len(line) < 30
        and not line.rstrip().endswith(":")
    ]
    assert short == []


def test_section_4_keeps_the_fallback_when_the_maintainer_names_no_validator() -> None:
    """An attended run confirms the validator fallback with the maintainer.
    If they decline and name nobody else, the slot would otherwise be left
    to the agent to improvise, and it must never be blank (code review c2 on
    #893)."""
    section = _flat(_raw_section("## 4."))
    assert "If the maintainer declines without naming another validator" in section
    assert "keep the fallback, record the answer under `## Answers`" in section
    assert "write an open decision (section 9)" in section


def test_section_9_cites_both_files_and_keeps_the_validator_in_the_drawing() -> None:
    """The unattended halves of the conflict rule and the validator rule
    live in section 9, and the section 3 and section 4 tests check only the
    attended prompt and the validator order. Without this pin, either half
    could be reworded away unnoticed (code review c3 on #893)."""
    section = _flat(_raw_section("## 9."))
    assert "cite both after the default" in section
    assert "The one exception is the validator" in section


def test_the_skill_tells_the_agent_to_type_wfctl_with_no_wrapper() -> None:
    """In pfms the docs run wfctl as `uv run wfctl`, and a run that copies
    that form stops on a permission prompt, since the skill grants only the
    bare form. Granting the `uv run` form too would let a run with prompts
    off build and run a copy of wfctl it had edited, so the skill grants the
    bare form alone and tells the agent to type it (#893)."""
    assert "with nothing in front of `wfctl`" in _flat(_SKILL.read_text())


# --- 12 and 13: the grants and the reserved prefix ---------------------------


def test_the_skill_and_wrapper_grant_the_same_commands_and_never_accept() -> None:
    """Check 12 (FR-013, R-012). Each copy of `allowed-tools` governs one
    entrance: the wrapper a typed `/testing-strategy`, the skill one the model
    starts. A grant missing from either stops an unattended run on a prompt
    nobody answers. A grant wide enough to cover `wfctl arch accept` lets the
    skill accept the policy its own work is checked against.

    Read as one line, as `test_brainstorm_allows_the_commands_its_records_need`
    reads it, so a value wrapped over two lines fails here rather than losing
    its second line in the host."""
    lines = {where: _grants(path) for where, path in (("skill", _SKILL), ("wrapper", _WRAPPER))}
    assert lines["skill"] == lines["wrapper"]
    for where, line in lines.items():
        tokens = set(re.findall(r"Bash\([^)]*\)|[^\s:]+", line.removeprefix("allowed-tools:")))
        assert tokens == _GRANTS, f"{where}: {tokens ^ _GRANTS}"
        for pattern in re.findall(r"Bash\(([^)]*)\)", line):
            assert not fnmatchcase("wfctl arch accept testing-policy", pattern), (
                f"{where}: {pattern} covers wfctl arch accept"
            )


def test_architecture_decisions_reserves_the_prefix() -> None:
    """Check 13 (FR-014b, R-013). In a repository that installs the skill,
    this line is the only warning an author gets before naming a record that
    planning would read as policy, and `architecture-decisions` changes often
    enough that an edit could drop it."""
    section = "\n".join(
        _section(_ARCH_DECISIONS.read_text(), "## Identity is the slug, and the slug is the filename")
    )
    assert "testing-policy" in section


def test_code_review_checks_a_change_against_the_testing_policy() -> None:
    """The accepted policy lets an agent claim a change needs no new test, and
    the code review group is the only reader that confirms or rejects that
    claim. If this step drops out of `code-review`, every claimed exemption
    passes review unread, and nothing else in the pipeline notices."""
    section = "\n".join(_section(_CODE_REVIEW.read_text(), "## Step 2 — Gather context first"))
    assert "wfctl arch context" in section
    assert "testing-policy" in section
    assert "A rejected claim is a BLOCKER" in section
    assert "Exemption confirmed:" in section


def test_code_review_follows_the_revision_when_two_policies_share_a_scope() -> None:
    """A revision accepted before `wfctl arch accept` marked old records
    superseded leaves the old policy accepted, so `wfctl arch context` prints
    both. A reviewer that applied both would enforce a rule
    the revision removed, and raise a BLOCKER the maintainer already
    overruled by accepting the revision."""
    section = "\n".join(_section(_CODE_REVIEW.read_text(), "## Step 2 — Gather context first"))
    assert "supersedes" in section
    assert "same scope" in section


def test_code_review_applies_an_area_relaxation_only_inside_its_area() -> None:
    """`wfctl arch context` prints every record when a branch lists no
    contexts, and an area policy whose `governs` names an unknown context
    prints on every branch. Without this check, a reviewer would confirm an
    exemption one area relaxed for a change in a different area."""
    section = "\n".join(_section(_CODE_REVIEW.read_text(), "## Step 2 — Gather context first"))
    assert "`governs`" in section
    assert "## Relaxes" in section


def test_every_accept_command_the_skill_prints_works_at_a_terminal() -> None:
    """At a terminal, the accept refuses a run without `--yes`, and it has no
    `--agreed` (#756). The skill prints the command for the maintainer to copy,
    and the template tells them to run it too, so either form fails on the
    first try in their own shell."""
    text = _SKILL.read_text()
    closing = text[text.index("## 12. Closing lines") : text.index("## What this skill never does")]
    lines = [line for line in closing.splitlines() if "wfctl arch accept " in line]
    assert lines, "section 12 prints no accept command"
    for line in lines:
        assert line.strip() == "wfctl arch accept <slug> --yes"
    template = (_SKILL.parent / "policy-record-template.md").read_text()
    assert "`wfctl arch accept <slug> --yes`" in template
    for name, whole in (("skill", text), ("template", template)):
        assert "--agreed" not in whole, f"the {name} still names --agreed"
