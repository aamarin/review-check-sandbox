"""Every skill a shipped file tells the agent to read is a skill that ships.

Skills reference each other by path. A command wrapper points at the skill it
activates, and `design-levels` names the skill each level hands its work to. A
read of a path that is not there stops nothing, so a renamed or dropped skill
costs the session a rule and reports nothing, which is #23's shape one directory
over.
"""
import re
from importlib.resources import files
from pathlib import Path

import pytest


# Resolved through `files("wfctl")` for the same reason as
# `test_pipeline_commands`: conftest's autouse `bundle` fixture repoints
# `install.BUNDLE_ROOT` at a fake tree, and reading the real shipped one is this
# file's whole purpose.
_AGENTS = Path(str(files("wfctl"))) / "agents"

# Trailing `/` excluded from the name so a bare `.agents/skills/` — prose about
# the directory, not a reference to one skill — doesn't read as a skill called "".
_REFERENCE = re.compile(r"\.agents/skills/([a-z0-9][a-z0-9-]*)")


def _references() -> dict[str, list[str]]:
    """Skill name → the shipped files naming it."""
    found: dict[str, list[str]] = {}
    for md in sorted(_AGENTS.rglob("*.md")):
        for name in _REFERENCE.findall(md.read_text()):
            found.setdefault(name, []).append(str(md.relative_to(_AGENTS)))
    return found


def test_every_referenced_skill_ships() -> None:
    missing = {
        name: sources
        for name, sources in _references().items()
        if not (_AGENTS / "skills" / name / "SKILL.md").exists()
    }
    assert not missing, f"referenced but not shipped: {missing}"


def test_the_form_selection_table_has_exactly_one_home() -> None:
    """The pull request template, `check-body`, and both skills that draw point
    at this table rather than restating it. A copy goes stale the first time
    the table changes and then contradicts its owner silently, which
    `knowledge-placement` calls the condition with no owner. Its home moved
    from `opening-a-change` to a shared reference in #1057.
    """
    homes = [md for md in _AGENTS.rglob("*.md") if "| The material is |" in md.read_text()]
    assert [m.relative_to(_AGENTS).as_posix() for m in homes] == [
        "skills/design-levels/references/choosing-a-drawing.md"
    ]


def test_opening_a_change_routes_an_old_template_to_the_moved_table() -> None:
    """`install-config` seeds the PR template once and never rewrites it, so a
    repository seeded before #485 still has a comment naming
    `conversation-response-shape` as the table's owner, a skill that no longer
    ships. The skill that fills the template is the only place that pointer can
    be answered, and dropping the sentence leaves the agent sent to nothing."""
    skill = (_AGENTS / "skills" / "opening-a-change" / "SKILL.md").read_text()
    step_4 = skill.split("## Step 4")[1].split("\n## ")[0]
    assert "`conversation-response-shape`" in step_4
    assert '"Choosing a drawing"' in step_4
    # The section Step 4 names is now the short one, so the table is one link
    # further on (#1057).
    section = skill.split("\n## Choosing a drawing\n")[1].split("\n## ")[0]
    assert "design-levels/references/choosing-a-drawing.md" in section


def test_start_session_loads_the_in_force_set() -> None:
    """FR-009's whole delivery path is this one line in one skill.

    A `SessionStart` hook would have been the obvious route and is not one wfctl
    controls: the hook file belongs to the consumer (#85). So nothing else puts
    accepted records in front of an agent, and dropping the call would leave the
    projection shipping, tested, and read by nobody.
    """
    start = (_AGENTS / "skills" / "start-session" / "SKILL.md").read_text()
    assert "wfctl arch context" in start


def test_the_record_template_ships_beside_the_adr_skill() -> None:
    """The skill tells the agent to copy a template that MANIFEST.in has to
    graft. A skill directory whose non-SKILL.md files were never packaged
    installs cleanly and then fails at the moment a record is being written."""
    skill = _AGENTS / "skills" / "architecture-decisions"
    assert (skill / "SKILL.md").exists()
    assert (skill / "record-template.md").exists()


# Three ways a skill names a file in its own folder: upstream's "Read `X` in
# this skill directory", or "in this directory" as `threat-model` writes it, a
# command run from `<skill-dir>`, the placeholder `idea-refine` uses for
# wherever the skill was installed, and a backticked `references/` or
# `scripts/` path, which is how wfctl's own skills cite theirs.
_OWN_FILE = re.compile(
    r"Read `([^`/]+)` in this (?:skill )?directory"
    r"|<skill-dir>/([\w./-]+)"
    r"|`((?:references|scripts)/[\w./-]+)`"
)


def test_every_file_a_skill_reads_from_its_own_folder_ships() -> None:
    """`idea-refine` told the agent to read `frameworks.md`,
    `refinement-criteria.md` and `examples.md` from its own folder, and wfctl
    shipped only the `SKILL.md`. A read of a missing file stops nothing, so
    every run went without the rubric and the examples and reported no error
    (#829)."""
    missing = {}
    for skill_md in sorted((_AGENTS / "skills").glob("*/SKILL.md")):
        for match in _OWN_FILE.finditer(skill_md.read_text()):
            name = next(group for group in match.groups() if group)
            if not (skill_md.parent / name).exists():
                missing.setdefault(skill_md.parent.name, []).append(name)
    assert not missing, f"named by the skill but not shipped beside it: {missing}"


def test_the_level_2_gate_names_the_domain_modeling_method() -> None:
    """Level 2 has two methods, and an agent holding both descriptions picks one
    by what the gate says, or it runs two design loops over one question (#464,
    `level-2-routes-by-what-is-contested`). The pointer is the routing; without
    it `model-the-domain` installs everywhere and is reached only when a
    description happens to match, and then beside `architecture-design` rather
    than before it.

    Scoped to the level-2 section, for the reason its level-3 twin gives: a
    whole-file match goes green on a gate that dropped the pointer as soon as the
    name appears anywhere else in the file.

    The second half reads the route from the other end, as the
    `architecture-design` test below does, so the two files cannot give opposite
    accounts of how the agent got there."""
    gate = (_AGENTS / "skills" / "design-levels" / "SKILL.md").read_text()
    section = gate.split("### 2. Architecture")[1].split("### 3. Design")[0]
    assert "model-the-domain" in set(_REFERENCE.findall(section))
    assert "architecture-design" in set(_REFERENCE.findall(section))

    skill = (_AGENTS / "skills" / "model-the-domain" / "SKILL.md").read_text()
    overview = skill.split("## When to use")[0]
    assert "design-levels" in set(_REFERENCE.findall(overview))


def test_the_level_2_gate_names_the_record_skill() -> None:
    """The gate is the only thing that turns a level-2 answer into a record.
    Eleven designs carried the instruction to write the answer into a
    `design.md` section and none of them did; the reference is what replaces
    that instruction with a skill the agent actually opens."""
    gate = (_AGENTS / "skills" / "design-levels" / "SKILL.md").read_text()
    assert "architecture-decisions" in set(_REFERENCE.findall(gate))


def test_the_level_2_gate_names_the_design_method_skill() -> None:
    """Two skills answer level 2, and the gate has to name both: one works out
    what the boundary should be, the other writes it down. #150 shipped the
    method and only the second reference, so `architecture-design` installed
    into every repo and was named by nothing — `design-levels` mentioned it
    zero times and no wrapper wrapped it.

    `test_every_referenced_skill_ships` cannot stand in for this, for the reason
    its level-3 twin already gives: it checks that a referenced skill exists,
    and a skill nothing references is the one case it cannot see.

    The second assertion is the same route read from the other end, and it is
    the half nothing else pins. #150 shipped the skill saying "Level 2 does not
    route here yet ... a human opens this skill directly"; restoring that
    sentence leaves every other test in this file green while the two files give
    opposite accounts of how the agent reading one of them got there.

    Scoped to the overview, and that scope is the whole assertion. Over the
    file, `design-levels` is named by path in step 6 regardless — the sentence
    that sends the iteration's output back to *Where the levels land* — so a
    whole-file match passes on the restored denial and pins nothing. Checked by
    mutation rather than by reading: the first version of this test asserted
    over the file and the reverted overview still went green."""
    gate = (_AGENTS / "skills" / "design-levels" / "SKILL.md").read_text()
    assert "architecture-design" in set(_REFERENCE.findall(gate))

    skill = (_AGENTS / "skills" / "architecture-design" / "SKILL.md").read_text()
    overview = skill.split("## When to use")[0]
    assert "design-levels" in set(_REFERENCE.findall(overview))


@pytest.mark.parametrize("skill", ["architecture-design", "model-the-domain"])
def test_the_design_method_skill_is_model_invocable(skill: str) -> None:
    """The mirror is the only route on the Claude layer, and the wrapper #373
    added does not change that: `_mirror_supersedes_wrapper` suppresses
    `architecture-design.md` on exactly the layer that mirrors the skill, so
    what the wrapper bought is a copy under `.agents/`, not a second route
    here. The gate names the skill by path; an agent that read
    that pointer and reached for `Skill(architecture-design)` instead is
    refused without membership, which is #204's fork one skill over.

    Membership alone does not settle it, and the name of this test is the claim
    that overreaches if it stands alone. `mirror-supersedes-the-wrapper` draws
    the line — "Membership decides reachability; the file decides invocability"
    — and `disable-model-invocation` on this SKILL.md would refuse the skill on
    the discovery path membership just put it on, leaving no route at all.
    `i-have-adhd` was mirrored and refused for exactly that reason until it left
    the bundle, so this is an observed failure mode rather than a hypothetical,
    and the key is a plausible copy-paste from any of the wrappers carrying it.

    Both assertions, because each one alone stays green through the change that
    breaks the other. Both level-2 methods, because the gate names each by path
    and the refusal would be the same one skill over (#464).
    """
    from wfctl.arch import _records as _arch
    from wfctl.cli import _MIRRORED_SKILLS

    assert skill in _MIRRORED_SKILLS

    front = _arch._frontmatter(
        (_AGENTS / "skills" / skill / "SKILL.md").read_text()
    )
    assert "disable-model-invocation" not in front


# The one step whose skill is not its command respelled. Pinned rather than
# derived, so a second exception is added here deliberately instead of inherited
# from a looser rule; the two tests that resolve a step's skill both read it.
_RENAMED_STEP_SKILLS = {"/speckit.decompose": "speckit-delivery-plan"}


def test_the_no_boundary_exit_names_its_command() -> None:
    """Level 2 has three exits and only one of them wrote anything. "A boundary
    was proposed" hands off to `architecture-decisions` and a record lands;
    "missing evidence" stops, and stopping with the gate up is correct. The
    middle exit was prose — the agent declared "no boundary drawn, no record",
    descended, and nothing on disk had changed.

    That is not a cosmetic gap, because the exception is what the design gate
    reads. The gate counts `exceptions/boundary.md` in the spec folder exactly
    as it counts a record touched on the branch. Declared only out loud, the
    step stays `in_progress` with a reason the author has no way to connect to
    the answer they just gave.

    `test_brainstorm_allows_the_commands_its_records_need` is the near miss: it
    pins the command into the wrapper's ceiling, which proves the wrapper may run
    it and not that any skill tells anyone to. `design-levels` says of itself
    that it "fires outside `/speckit.brainstorm` as often as inside it", and that
    is the run this test is written for.

    Every file, because each names the exit in its own voice and any one alone
    leaves an agent that read another with nothing to run — `model-the-domain`
    included, since it is the level-2 method a meaning question enters by.
    """
    for skill in ("design-levels", "architecture-design", "model-the-domain"):
        text = (_AGENTS / "skills" / skill / "SKILL.md").read_text()
        assert "wfctl arch none" in text, skill


def test_the_no_structural_choice_exit_names_its_command() -> None:
    """The level-3 twin of the test above (#648, SC-004). Brainstorm holds on
    its software design pass until the branch writes a record under `design/`
    or claims the pass, so a skill that tells an agent "no record is the
    answer" without naming the claim leaves it stuck at a hold it was told it
    had answered.

    The three skills that say when a change earns no level-3 record. Each
    names the claim in its own place, and an agent that read one of them
    alone needs the command there.
    """
    for skill in ("design-levels", "speckit-brainstorm", "software-design-decisions"):
        text = (_AGENTS / "skills" / skill / "SKILL.md").read_text()
        assert "wfctl step none brainstorm.software-design" in text, skill


def test_the_design_record_template_ships_beside_its_skill() -> None:
    """The level-3 counterpart of the ADR pair, and the half that shipped alone.

    The template was grafted and installed for a release with no `SKILL.md`
    beside it, so nothing referenced it and no agent reached it (#198). The
    directory is the failure mode: a template packaged without the file that
    tells anyone to open it looks identical to a working skill on disk."""
    skill = _AGENTS / "skills" / "software-design-decisions"
    assert (skill / "SKILL.md").exists()
    assert (skill / "design-record-template.md").exists()


def test_the_level_3_gate_names_the_design_record_skill() -> None:
    """Same shape as the level-2 gate, and for the same reason: the reference is
    the only thing that turns a level-3 answer into a record.

    `test_every_referenced_skill_ships` cannot stand in for this. It checks that
    a referenced skill exists; a skill nothing references is exactly what it
    cannot see, which is how the template shipped unreachable in the first
    place."""
    gate = (_AGENTS / "skills" / "design-levels" / "SKILL.md").read_text()
    assert "software-design-decisions" in set(_REFERENCE.findall(gate))


def test_the_level_3_gate_names_the_structural_heuristics_skill() -> None:
    """Level 3 had two skills and neither was a method — the first of #412's
    three gaps. A pointer is the only thing that gets an agent to the one that
    closes it, because nothing else in `design-levels` says structure has
    heuristics at all.

    Scoped to the section rather than the file, for the reason the level-2 gate
    test gives at length. Level 4 names the same skill thirty lines down, so a
    whole-file match goes green on a §3 that never mentions it — and that is
    precisely the half a careless edit drops."""
    gate = (_AGENTS / "skills" / "design-levels" / "SKILL.md").read_text()
    section = gate.split("### 3. Design")[1].split("### 4. Implementation")[0]
    assert "clean-code" in set(_REFERENCE.findall(section))


def test_the_level_4_gate_names_the_structural_heuristics_skill() -> None:
    """#412 added the expression half of level 4 for every language, at a time
    when the mechanism skill was Python's alone and an implementer in any other
    language was routed to the two verification skills and nothing in front of
    them. #416 made the mechanism half language-neutral too, and this test
    still guards the expression half.

    The sentence it replaced — "there is no equivalent skill for another
    language yet" — sat in the file being false with nothing to catch it, since
    no test reads a sentence. This one reads the route instead, which is the
    form that survives the next rewrite of the prose around it.

    Scoped like its level-3 twin and against the same failure: §3 names the
    skill, so the file matches whatever §4 happens to say."""
    gate = (_AGENTS / "skills" / "design-levels" / "SKILL.md").read_text()
    section = gate.split("### 4. Implementation")[1].split("## Rendering")[0]
    assert "clean-code" in set(_REFERENCE.findall(section))


def test_the_level_4_gate_names_the_package_layout_skill() -> None:
    """Each move under #671 turns a wfctl module into a package, and the first
    draft of `contexts-are-packages` gave each one an empty `__init__.py` and a
    plain-named public module, a layout no Python project uses (#697). The
    skill that would have caught that fires on a description, and this pointer
    is the route for an agent reading `design-levels` as text instead.

    Scoped to §4 like the structural-heuristics test above it, so a mention in
    another section doesn't satisfy it."""
    gate = (_AGENTS / "skills" / "design-levels" / "SKILL.md").read_text()
    section = gate.split("### 4. Implementation")[1].split("## Rendering")[0]
    assert "python-package-layout" in set(_REFERENCE.findall(section))


def test_the_refactor_pass_names_the_package_layout_skill() -> None:
    """A change off the spec pipeline reaches level 4 only through
    `design-passes`, which names `pattern-selection` in its refactor
    pass. A package split during that pass makes layout choices too, so the
    same pass has to name this skill or the agent never sees it."""
    passes = (_AGENTS / "skills" / "design-passes" / "SKILL.md").read_text()
    refactor = passes.split("### 5. Refactor")[1].split("### 6.")[0]
    assert "python-package-layout" in set(_REFERENCE.findall(refactor))


# The level-4 mechanism skill, one for every language since #416. Its core holds
# the method and the departure route, and `references/` holds what each language
# changes about them (`pattern-selection-routes-by-language`).
_PATTERN_SKILL = _AGENTS / "skills" / "pattern-selection"
_PATTERN_REFERENCES = _PATTERN_SKILL / "references"
_UNVALIDATED_REFERENCES = ("typescript.md", "cpp.md")


def _pattern_core() -> str:
    core = _PATTERN_SKILL / "SKILL.md"
    assert core.is_file(), f"{core.relative_to(_AGENTS)} doesn't ship"
    return core.read_text()


def test_every_level_4_route_names_the_pattern_selection_skill() -> None:
    """`design-levels` names the level-4 mechanism skill in three places: §4,
    the gate table's level-4 row, and the level-4 bullet of "Where the levels
    land". Before #416 all three sent only Python there, and §4 said no other
    language had a skill, a sentence that went false twice without a test
    noticing. Each place is read on its own, because an edit that fixes §4 and
    leaves the table row on the old name still passes a whole-file match."""
    gate = (_AGENTS / "skills" / "design-levels" / "SKILL.md").read_text()
    section = gate.split("### 4. Implementation")[1].split("## Rendering")[0]
    row = next(ln for ln in gate.splitlines() if ln.startswith("| 4 implementation"))
    landing = gate.split("## Where the levels land")[1].split("## Common Rationalizations")[0]
    bullet = landing.split("- Level 4")[1].split("\n\n")[0]
    for name, part in (("§4", section), ("gate row", row), ("landing bullet", bullet)):
        assert "pattern-selection" in set(_REFERENCE.findall(part)), name


def test_no_shipped_file_names_the_python_only_skill() -> None:
    """The Python-only skill was renamed in #416, and a pointer left on the old
    name reads as a skill that went missing. `test_every_referenced_skill_ships`
    catches a `.agents/skills/<name>` path, but not a bare mention in prose or a
    command wrapper's file name, so this matches the bare name anywhere."""
    hits = sorted(
        str(p.relative_to(_AGENTS))
        for p in _AGENTS.rglob("*")
        if "python-pattern-selection" in p.name
        or (p.is_file() and "python-pattern-selection" in p.read_text(errors="ignore"))
    )
    assert not hits, f"still names python-pattern-selection: {hits}"


def test_the_route_table_reaches_every_language_reference() -> None:
    """The route table is the only thing that picks a language reference, since
    a description can't know which language the agent is editing. A reference
    with no row is never read, a row whose link doesn't resolve sends the agent
    nowhere, and a table with no row for other languages leaves a Go or Rust
    implementer unsure whether the core applies to them."""
    core = _pattern_core()
    table = core.split("## Route to the language reference")[1].split("\n## ")[0]
    rows = [ln for ln in table.splitlines() if ln.startswith("| ") and "---" not in ln][1:]
    links = re.findall(r"\]\((references/[^)]+)\)", table)
    shipped = {f"references/{p.name}" for p in _PATTERN_REFERENCES.glob("*.md")}
    assert shipped, "no language reference ships"
    assert set(links) == shipped
    assert rows and "references/" not in rows[-1], "no row for a language with no reference"


@pytest.mark.parametrize("name", _UNVALIDATED_REFERENCES)
def test_an_unvalidated_reference_says_so_before_its_advice(name: str) -> None:
    """No repository that installs wfctl had used the TypeScript or C++
    reference on a real decision when #416 shipped them, so each one says so
    before any advice. The note names what counts as use and how it comes off,
    or it would stay forever or be dropped on a whim."""
    path = _PATTERN_REFERENCES / name
    assert path.is_file(), f"{name} doesn't ship"
    head = path.read_text().split("\n## ")[0]
    assert "unvalidated" in head.lower()
    assert "consuming repository" in head
    assert "removes this note" in head
    if name == "cpp.md":
        assert "C++17" in head


def test_the_python_reference_is_not_marked_unvalidated() -> None:
    """wfctl is written in Python, so its own changes use the Python reference.
    An unvalidated note there would tell its readers to discount advice that
    real changes have already used."""
    path = _PATTERN_REFERENCES / "python.md"
    assert path.is_file(), "python.md doesn't ship"
    assert "unvalidated" not in path.read_text().split("\n## ")[0].lower()


def test_only_the_core_names_where_a_departure_is_written() -> None:
    """A departure from a constraint is the only level-4 choice that gets
    written down, and before #416 only the Python skill said where. The core
    states the route once, so a departure lands in the same place in every
    language. A reference that named the shelf itself would be a second route
    that could drift from the first."""
    core = _pattern_core()
    sections = (
        "Overview", "When to Use", "Authority", "Writing down a departure",
        "Pattern selection constraints", "Red flags", "Common rationalizations",
        "Verification",
    )
    headings = re.findall(r"^## (.+)$", core, re.M)
    assert [h for h in headings if h in sections] == list(sections)
    assert "<arch-root>/implementation/" in core.split("## Verification")[1]
    for ref in sorted(_PATTERN_REFERENCES.glob("*.md")):
        text = ref.read_text()
        assert "implementation/" not in text, ref.name
        assert not re.search(r"^#+ .*departure", text, re.M | re.I), ref.name


def test_the_refactor_pass_names_the_pattern_selection_skill() -> None:
    """`design-passes` step 5 is how a change off the spec pipeline reaches
    level 4, so the mechanism skill has to be named there for every language,
    not only for Python."""
    passes = (_AGENTS / "skills" / "design-passes" / "SKILL.md").read_text()
    refactor = passes.split("### 5. Refactor")[1].split("### 6.")[0]
    assert "pattern-selection" in set(_REFERENCE.findall(refactor))


def test_the_pattern_selection_description_names_no_language() -> None:
    """The description is what a host matches, and it can't know which language
    the agent is in. Naming the three languages with references would read as
    excluding the rest, which still get the core. It also has to stay inside the
    "local pattern selection" work `architecture-design` excludes, which is
    level 4 on a boundary already drawn."""
    frontmatter = _pattern_core().split("---")[1]
    description = next(
        ln for ln in frontmatter.splitlines() if ln.startswith("description:")
    )
    assert "level 4" in description
    assert "Not for drawing or moving a boundary" in description
    for language in ("Python", "TypeScript", "C++"):
        assert language not in description, language


def test_clean_code_does_not_claim_the_level_4_mechanism() -> None:
    """A host picks a skill by its description. Before #416, `clean-code`
    claimed "level 4 for mechanism in any language", because no mechanism skill
    covered any language but Python. Now `pattern-selection` does, and a
    description on each side claiming the mechanism would leave the host to pick
    between them on wording alone."""
    frontmatter = (_AGENTS / "skills" / "clean-code" / "SKILL.md").read_text().split("---")[1]
    description = next(
        ln for ln in frontmatter.splitlines() if ln.startswith("description:")
    )
    assert "level 4" in description
    assert "mechanism" not in description


def test_the_package_layout_skill_is_model_invocable() -> None:
    """The skill fires mid-implementation, when an agent creates a package, and
    no agent types a command at that moment. Without a place in
    `_MIRRORED_SKILLS`, the Claude layer never discovers it, and the two
    pointers above resolve only for an agent that opens the file by path.
    `disable-model-invocation` on the SKILL.md would refuse it on that same
    discovery path, so both halves are asserted."""
    from wfctl.arch import _records as _arch
    from wfctl.cli import _MIRRORED_SKILLS

    assert "python-package-layout" in _MIRRORED_SKILLS

    front = _arch._frontmatter(
        (_AGENTS / "skills" / "python-package-layout" / "SKILL.md").read_text()
    )
    assert "disable-model-invocation" not in front


def test_the_readability_pass_names_the_review_catalog() -> None:
    """The readability lens asks a reviewer to judge and, before this reference,
    named nothing to judge against. `fanning-out-code-review` sends every one of
    its reviewers through this rubric and states that the rubric is what does
    not vary between them, so this single pointer is what reaches a whole panel
    — and editing the panel skill instead would contradict that rule.

    Scoped to the passes because the file names the skill nowhere else: over the
    whole file the assertion goes green on a pointer that has drifted out of the
    lens it belongs to and into Red Flags."""
    rubric = (_AGENTS / "skills" / "code-review" / "SKILL.md").read_text()
    passes = rubric.split("## Step 4")[1].split("## Step 5")[0]
    assert "clean-code" in set(_REFERENCE.findall(passes))


def test_implement_reaches_the_after_implementation_pass_by_both_routes() -> None:
    """The pass is a method with no status row (#463), so nothing downstream
    notices when it stops running. The wrapper's pointer is what makes an
    unattended `implement` run it, because nothing else in that run names
    `clean-code`. The router row then carries the agent from the front page to
    the reference.

    The pointer names the front page, not the reference. The first version
    aimed straight at the reference, which skipped the page carrying the
    authority and priority rules the pass works under. Asserting the
    reference's path is absent is what stops a later edit from "saving tokens"
    the same way."""
    reference = "clean-code/references/after-implementation.md"
    assert (_AGENTS / "skills" / reference).exists()
    wrapper = (_AGENTS / "commands" / "speckit.implement.md").read_text()
    assert ".agents/skills/clean-code/SKILL.md" in wrapper
    assert reference not in wrapper, "the pass must enter through the front page"
    router = (_AGENTS / "skills" / "clean-code" / "SKILL.md").read_text()
    table = router.split("## Route to the guidance")[1].split("\n## ")[0]
    assert "(references/after-implementation.md)" in table


def test_implement_allows_the_commands_the_refactor_pass_needs() -> None:
    """`allowed-tools` is a ceiling on the whole turn. The pass starts by finding
    the branch's diff, staged, unstaged and untracked files included. Without
    `git diff` and `git status` in the grant, an unattended run is refused at its
    first step, with nobody there to approve it. `git merge-base` and `git log`
    are how it finds the base the branch was cut from. `wfctl verify` is pinned
    beside them because the wrapper names it as the baseline wherever the tasks'
    last check is not known."""
    front = (_AGENTS / "commands" / "speckit.implement.md").read_text().split("---")[1]
    allowed = next(ln for ln in front.splitlines() if ln.startswith("allowed-tools:"))
    for needed in ("git diff", "git status", "git merge-base", "git log", "wfctl verify"):
        assert f"Bash({needed}*)" in allowed, needed


def test_implement_writes_its_completion_record_through_wfctl() -> None:
    """FR-011 (#264). The completion record carries a copy of `tasks.md`, and
    only `wfctl step complete implement` writes one. An agent following the
    derived skill's step 9b writes the one-line record by hand, which no longer
    closes an open box, so the wrapper has to name the command. It has to be in
    `allowed-tools` too, or an unattended run is refused at the step that
    finishes the story."""
    text = (_AGENTS / "commands" / "speckit.implement.md").read_text()
    front = text.split("---")[1]
    allowed = next(ln for ln in front.splitlines() if ln.startswith("allowed-tools:"))
    assert "Bash(wfctl step complete*)" in allowed
    assert "wfctl step complete implement" in text


def test_the_design_record_skill_asks_git_whether_the_record_landed() -> None:
    """A record nobody can open is the failure the format exists to prevent, and
    it is invisible: the file is on disk, the session reports success, and the
    reviewer sees nothing.

    Pinned as the command rather than as any line of git, because the near-miss
    an agent reaches for is `git ls-files --error-unmatch` and it is wrong twice:
    it reads the index, so a record staged and never committed passes, and it
    exits 128 for a path outside the repository and for no repository at all
    alike — the failure and its exemption sharing one exit code."""
    skill = (_AGENTS / "skills" / "software-design-decisions" / "SKILL.md").read_text()
    assert "wfctl arch check" in skill


def test_brainstorm_orders_the_records_before_the_one_pager() -> None:
    """`design.md` lists records by path, so they have to exist before the file
    that points at them. Nothing else states the order: `design-levels` says a
    record is written, not when relative to `idea-refine`.

    The reference is also the only thing that reaches the skill from the
    pipeline — `design-levels` names it, but a command that never invokes it
    leaves the level-3 answer wherever the agent happened to put it.

    Named bare rather than by path, which is how this file already names its
    other three skills; `_REFERENCE` matches the path form and finds nothing
    here.

    Reads the skill, not the wrapper it used to read. #361 moved the workflow
    behind a pointer, and this assertion would have gone on passing over the
    pointer — the ordering rule it guards is prose, so a wrapper that no longer
    carries it fails nothing here unless the read follows it."""
    skill = (_AGENTS / "skills" / "speckit-brainstorm" / "SKILL.md").read_text()
    assert "`software-design-decisions`" in skill
    assert "## Software design decisions" in skill
    handoff = "invoke the `idea-refine` skill"
    assert handoff in skill, "the sentence this test orders against was reworded"
    assert skill.index("software-design-decisions") < skill.index(handoff), (
        "records are written before the one-pager lists them"
    )


def test_every_pipeline_step_reaches_a_skill_an_agent_can_invoke() -> None:
    """#361 as a check rather than as eight files that happen to comply.

    `wfctl status --json` hands an agent `next_command`, and the agent has to
    turn that string into something it can run. Brainstorm was the step where
    that failed: its wrapper carried the workflow inline, so there was no skill
    name for a lookup to resolve and the agent stopped for a human. Every step
    complies today, and only by hand — the next `_STEPS` row added with an
    inline wrapper reintroduces the defect with the suite green, which is
    exactly how this one arrived.

    The skill has to be the step's *own*, which is the whole assertion and was
    the first version's omission: "names some skill" passes on the tree that had
    the bug, because that inline workflow cited `reading-design-records` in
    passing at line 102. A wrapper may cite any number of other skills; what it
    may not do is fail to name the one its command resolves to.

    `decompose` is the one step whose skill is not its command respelled; see
    `_RENAMED_STEP_SKILLS`.

    Asserts the wrapper names the skill, not that the skill ships:
    `test_every_referenced_skill_ships` above already owns the second half, and
    splitting them keeps each failure naming which of the two broke.
    """
    from wfctl._pipeline import _STEPS


    inline = {}
    for step, spec in _STEPS.items():
        wrapper = _AGENTS / "commands" / f"{spec.command.lstrip('/')}.md"
        expected = _RENAMED_STEP_SKILLS.get(spec.command, spec.command.lstrip("/").replace(".", "-"))
        if not wrapper.exists() or expected not in _REFERENCE.findall(wrapper.read_text()):
            inline[step] = expected
    assert inline == {}, f"next_command with no skill behind it: {inline}"


# Steps whose skill revises an artifact the same step already wrote, so the
# wrapper needs `Edit` on top of `Write`. Named here rather than inline so a step
# added to the pipeline has one place to declare it; the docstring below carries
# why each of these two is in it and why the other four are not.
_EDITS_ITS_OWN_ARTIFACT = {"specify", "implement"}

# Steps whose evidence the agent never writes. `review` reads the files
# `wfctl review check` and `wfctl review sign-off` write, and only those two may
# mark it done (FR-007 of #679), so a `Write` grant on its route would be a grant
# to forge the evidence rather than to produce it. `pre-open` reads the result
# `wfctl pre-open` records, for the same reason (#809).
_WFCTL_WRITES_THE_EVIDENCE = {"review", "pre-open"}


def test_every_pipeline_step_may_write_its_own_artifact() -> None:
    """A step whose grant cannot write is a step that reads correctly and stalls.

    Every `_STEPS` row produces a file: `spec.md`, `research.md`, `tasks.md`, the
    implementation sentinel. `allowed-tools` on the wrapper is what pre-approves
    that write, and four rows carried no `Write` at all — specify, plan, tasks
    and implement. Attended, that is a permission prompt someone answers and
    nobody records. Unattended it is the whole run: the command resolves, the
    workflow starts, and it stops one tool call later with nobody there to say
    yes. `speckit.specify` was the worst of the four, because it is the first
    step after brainstorm and so the one an unattended run reaches first.

    Walks `_STEPS` rather than naming the four, so a step added to the pipeline
    with a read-only grant fails here rather than on the first unattended run
    that reaches it. #240 widened decompose's grant for this reason and left the
    rule unwritten, which is how the other four kept theirs.

    `Edit` is pinned by name for the steps that revise a file they already wrote,
    because `Write` on one of those means rewriting it whole — the operation most
    likely to drop what was there, which is the argument
    `test_each_review_wrapper_allows_the_commands_the_scan_file_needs` already
    makes for the two review steps. `implement` marks each finished task `[X]` in
    a `tasks.md` that exists, and `_evidence.implement` reads those marks.
    `specify` runs a validation loop over the spec it just wrote — step 7c
    updates it for each failing checklist item, 7c.8 replaces each
    `[NEEDS CLARIFICATION]` marker with the answer, and 7d rewrites the checklist
    every iteration.

    The set is those two and not every step, and the split is the skills' rather
    than a judgment: brainstorm, plan, tasks and decompose each write their
    artifact once and never reopen it, and clarify and analyze are the review
    steps the scan-file test already pins. A step added later that revises what it
    wrote belongs in `_EDITS_ITS_OWN_ARTIFACT` — it will pass this test without
    the grant, and stall on the first unattended correction pass.

    Asserts the wrapper and not the skill. The wrapper is what `EXECUTE_COMMAND`
    resolves to, which is the route `speckit-orchestrate` actually emits — see
    `test_every_step_command_is_one_the_agent_may_invoke`. Brainstorm's mirrored
    skill is a second entrance, and `test_brainstorm_allows_the_commands_its_records_need`
    holds the two grants together.
    """
    from wfctl.arch import _records as _arch
    from wfctl._pipeline import _STEPS

    unwritable = []
    for step, spec in _STEPS.items():
        if step in _WFCTL_WRITES_THE_EVIDENCE:
            continue
        wrapper = _AGENTS / "commands" / f"{spec.command.lstrip('/')}.md"
        allowed = _arch._frontmatter(wrapper.read_text()).get("allowed-tools", "")
        if "Write" not in allowed:
            unwritable.append(step)
        if step in _EDITS_ITS_OWN_ARTIFACT and "Edit" not in allowed:
            unwritable.append(f"{step} (Edit)")
    assert unwritable == [], f"cannot write its own artifact: {unwritable}"


def test_every_step_command_is_one_the_agent_may_invoke() -> None:
    """Every `_STEPS` row is `_AUTOMATIC`, so `speckit-orchestrate` emits its
    command as `EXECUTE_COMMAND` for the agent to run with nobody at the prompt.
    All eight wrappers carried `disable-model-invocation`, so the Skill tool
    refused every one of them, and the refusal forbids the workaround in its own
    text. The skill of the same name was unmirrored for seven, so neither
    spelling resolved and an unattended run stopped at the first step after
    brainstorm (#473, #396).

    The wrapper is the route to open, not the skill. For the derived steps it is
    where wfctl's layer lives — `speckit.analyze.md`'s scan file, the design
    records `plan` and `tasks` read — and mirroring the skill instead would reach
    the workflow without them, with the step still reporting done (#398).
    `mirror-supersedes-the-wrapper` rejected dropping this flag for wrappers
    whose skill is mirrored under the same name, because two files would claim
    one `/name`. That cannot happen here: `speckit.plan` and `speckit-plan`
    differ by a dot.

    Walks `_STEPS`, so a row added with a wrapper copied from any of the other
    commands, which all still carry the key, fails here and not on the first
    unattended run that reaches it.
    """
    from wfctl.arch import _records as _arch
    from wfctl._pipeline import _STEPS
    from wfctl.cli import _MIRRORED_SKILLS

    refused = []
    for spec in _STEPS.values():
        name = spec.command.lstrip("/")
        # A mirrored skill suppresses its same-named wrapper on the layer that
        # mirrors it (`mirror-supersedes-the-wrapper`), so the skill is what
        # `/name` resolves to there, and its frontmatter is the one that counts.
        route = (
            _AGENTS / "skills" / name / "SKILL.md" if name in _MIRRORED_SKILLS
            else _AGENTS / "commands" / f"{name}.md"
        )
        if "disable-model-invocation" in _arch._frontmatter(route.read_text()):
            refused.append(spec.command)
    assert refused == [], f"next_command the agent is refused: {refused}"


def test_every_step_hands_off_to_orchestrate() -> None:
    """Invocable is half of unattended. A step that runs and then says nothing
    about what comes next ends the run just as surely as one that is refused, and
    it looks like success. `handoffs:` does not supply the exit: it is a button
    offered to a person who typed the command, and an agent that entered from
    `EXECUTE_COMMAND` sees no button.

    `specify` and `decompose` had no exit, and nothing noticed while no agent
    could enter them. Their wrappers carry the line, and `speckit-brainstorm`'s
    SKILL.md says why a derived skill cannot.

    The wrapper and the skill it resolves to are read together, because either
    is a legitimate place for the line. A derived skill cannot take it, and a
    skill reached by name carries it in the skill.
    """
    from wfctl._pipeline import _STEPS

    exit_line = re.compile(r"invoke `speckit-orchestrate`", re.IGNORECASE)

    silent = []
    for step, spec in _STEPS.items():
        name = spec.command.lstrip("/")
        skill = _RENAMED_STEP_SKILLS.get(spec.command, name.replace(".", "-"))
        text = (_AGENTS / "commands" / f"{name}.md").read_text()
        text += (_AGENTS / "skills" / skill / "SKILL.md").read_text()
        if not exit_line.search(text):
            silent.append(step)
    assert silent == [], f"step ends without handing off: {silent}"


def test_orchestrate_is_reachable_by_the_name_every_step_exits_through() -> None:
    """"Invoke `speckit-orchestrate`" is a skill name, and the wrapper behind
    that loop is `speckit.orchestrate`, a dot away. Unmirrored, the lookup the
    step's last line asks for finds nothing, and the run stops between two steps
    with the first one done (#473).

    The key checks are here for `test_the_session_gates_remedy_is_reachable_without_a_human`'s
    reasons. `disable-model-invocation` on the SKILL.md would refuse it on the
    path membership puts it on. The grant has to equal the wrapper's rather than
    merely exist, because the skill is reached by the model and the wrapper by a
    person, and two entrances to one workflow that disagree about what it may do
    let one of them fail where the other did not.
    """
    from wfctl.arch import _records as _arch
    from wfctl.cli import _MIRRORED_SKILLS

    assert "speckit-orchestrate" in _MIRRORED_SKILLS

    skill = _arch._frontmatter(
        (_AGENTS / "skills" / "speckit-orchestrate" / "SKILL.md").read_text()
    )
    wrapper = _arch._frontmatter(
        (_AGENTS / "commands" / "speckit.orchestrate.md").read_text()
    )
    assert "disable-model-invocation" not in skill
    assert skill.get("allowed-tools") == wrapper.get("allowed-tools")


def test_idea_refine_is_reachable_by_the_name_brainstorm_hands_off_to() -> None:
    """`speckit-brainstorm` tells the agent to "invoke the `idea-refine`
    skill" once the design is approved, and `brainstorming` hands its design to
    the same name. If `idea-refine` isn't mirrored, the only thing answering to
    that name is the wrapper, which refuses the agent, so the run stops until
    the user types `/idea-refine`. An unattended run stops with the design
    approved and no `design.md` written (#829, the same bug as #471).

    The frontmatter checks follow
    `test_orchestrate_is_reachable_by_the_name_every_step_exits_through`.
    `disable-model-invocation` on the SKILL.md would refuse the agent on the
    path the mirror opens, and the skill and the wrapper should grant the same
    tools.
    """
    from wfctl.arch import _records as _arch
    from wfctl.cli import _MIRRORED_SKILLS

    assert "idea-refine" in _MIRRORED_SKILLS

    skill = _arch._frontmatter(
        (_AGENTS / "skills" / "idea-refine" / "SKILL.md").read_text()
    )
    wrapper = _arch._frontmatter(
        (_AGENTS / "commands" / "idea-refine.md").read_text()
    )
    assert "disable-model-invocation" not in skill
    assert skill.get("allowed-tools") == wrapper.get("allowed-tools")


# The pauses `idea-refine` makes before it writes, in its own words. Each one
# stops an unattended brainstorm unless `speckit-brainstorm`'s auto-approve
# table says what replaces it.
_IDEA_REFINE_PAUSES = (
    "Do NOT proceed until you understand who this is for and what success looks like",
    "After the user reacts to Phase 1",
    "Only save if they confirm",
)


@pytest.mark.parametrize("pause", _IDEA_REFINE_PAUSES)
def test_brainstorm_auto_approve_governs_every_idea_refine_pause(pause: str) -> None:
    """Mirroring `idea-refine` lets an unattended brainstorm enter it, and every
    pause in it is one nobody answers. The auto-approve table covered only the
    save confirmation, so a run still stopped at Phase 1's questions or at
    Phase 2's wait for the user's reaction, with no `design.md` written. Codex
    found this on PR #832.

    The quote is matched in both files. `idea-refine` is upstream-derived, so a
    reworded pause leaves the table governing a question the skill no longer
    asks, and the next pull brings no conflict to show it.
    """
    skill = " ".join((_AGENTS / "skills" / "idea-refine" / "SKILL.md").read_text().split())
    brainstorm = (_AGENTS / "skills" / "speckit-brainstorm" / "SKILL.md").read_text()
    table = [ln for ln in brainstorm.splitlines() if ln.startswith("| ")]

    assert pause in skill, f"idea-refine no longer says {pause!r}"
    assert any(pause in row for row in table), f"no auto-approve row governs {pause!r}"


def test_brainstorm_is_findable_from_the_command_status_hands_out() -> None:
    """The route #361 describes is a string match, and nothing else holds it.

    `wfctl status --json` hands an agent `/speckit.brainstorm` and the agent
    searches its skill index for something that answers to it. Being mirrored
    puts the skill in that index; carrying the literal command in its
    description is what makes it the obvious hit. Reword the description
    without it and the mirror stays green, the skill stays installed, and an
    agent resolving `next_command` is back to finding nothing — #361 with every
    other guard in this file still passing.

    Reads the command out of `_STEPS` rather than spelling it, so a renamed
    command fails here instead of leaving the description pointing at a string
    the pipeline no longer emits.
    """
    from wfctl._pipeline import _STEPS

    command = _STEPS["brainstorm"].command
    skill = (_AGENTS / "skills" / "speckit-brainstorm" / "SKILL.md").read_text()
    description = next(
        ln for ln in skill.split("---")[1].splitlines() if ln.startswith("description:")
    )
    assert command in description, f"{command} is how an agent gets here"


def test_brainstorm_is_listed_once_as_its_command() -> None:
    """The brainstorm step reaches the agent through `/speckit.brainstorm`
    alone, the way every other step does.

    #361 mirrored `speckit-brainstorm` because the step wrappers carried
    `disable-model-invocation` then, so `next_command` named a route the agent
    was refused. #473 dropped that flag from every step wrapper, and from then on
    the mirror was a second line for the same step in the listing every session
    loads (#698, `698-brainstorm-listed-once`).

    Both halves are asserted. Put the mirror back and the step is listed twice.
    Put the flag back on the wrapper and `wfctl status` names a command the agent
    can't invoke, which is #361 again.
    """
    from wfctl.arch import _records as _arch
    from wfctl.cli import _MIRRORED_SKILLS

    wrapper = (_AGENTS / "commands" / "speckit.brainstorm.md").read_text()

    assert "speckit-brainstorm" not in _MIRRORED_SKILLS
    assert "disable-model-invocation" not in _arch._frontmatter(wrapper)


# The skills #698 stopped shipping, matched the way a pointer to them is
# written. The bare word `brainstorm` is left out on purpose: it is also the
# step's name, which dozens of shipped files use. Its skill was reached through
# `.agents/skills/brainstorm/` or the `/brainstorm` command, so those two forms
# are what a stale pointer looks like.
_DROPPED = re.compile(
    r"using-superpowers|verification-before-completion"
    r"|requesting-code-review|receiving-code-review"
    r"|skills/brainstorm/|(?<![\w.])/brainstorm\b(?![-.])"
)


def test_no_shipped_file_points_at_a_dropped_skill() -> None:
    """A pointer to a skill that no longer ships sends the agent to nothing.

    `test_every_referenced_skill_ships` reads only the `.agents/skills/<name>`
    form. `design-levels` named `verification-before-completion` as a bare name,
    the form that test can't see, so dropping the skill without this check would
    have left level 4 pointing at nothing with the suite green.
    """
    stale = sorted(
        str(md.relative_to(_AGENTS))
        for md in _AGENTS.rglob("*.md")
        # A link to an upstream's copy cites a source; it sends no agent to a
        # skill that ships here.
        if _DROPPED.search(re.sub(r"https://github\.com/\S+", "", md.read_text()))
    )

    assert stale == []


# A reviewer told to "follow the code-review skill" can reach a host's built-in
# command of that name (#468), so every rubric is named by its path (#595).
_RUBRIC_BY_NAME = re.compile(
    r"follow (?:the )?`?(?:code-review|reviewing-security|testing-review)`? skill"
)


def test_no_shipped_file_sends_a_reviewer_to_a_rubric_by_name() -> None:
    """A reviewer told to follow a rubric by name can load a host's
    built-in skill of that name instead of the shipped rubric (#468),
    so every rubric is named by its path (#595)."""
    by_name = sorted(
        str(md.relative_to(_AGENTS))
        for md in _AGENTS.rglob("*.md")
        if _RUBRIC_BY_NAME.search(" ".join(md.read_text().split()))
    )

    assert by_name == []


def test_brainstorm_allows_the_commands_its_records_need() -> None:
    """The command's `allowed-tools` is a ceiling on the whole turn, so a step
    added to the prose without its command is a step that reads correctly and
    cannot run. Silent: the agent reports the tool refusal, not a missing rule.

    `wfctl arch none` is the one this list was missing, and it is not optional
    prose: `design-levels` requires a level that drew no boundary to *declare*
    that — "a declared absence is an answer; silence is not" — and the
    declaration is that command. Without it the only level-2 answer brainstorm
    could give was a record, so a change the skill explicitly excludes from
    needing one had no way to finish the step. It was for a long time the only
    place in the shipped tree that named `wfctl arch none` at all —
    `test_the_no_boundary_exit_names_its_command` is why that is no longer true.

    `wfctl arch context` is the second, and it arrived with the level-2 route to
    `architecture-design` (#151). That skill reads the in-force set through this
    command and holds that "a record found any other way is not in force", so
    under the old ceiling its first step was refused inside the one command that
    reaches level 2 at all. `/start-session` having printed the set earlier does
    not substitute — a session that never ran it is the case the skill's own
    sentence is written against.

    Both surfaces, because #361 gave the step two entrances and each carries its
    own ceiling: the wrapper's governs a typed turn, the skill's a model-initiated
    one. Copied rather than moved for that reason, and a copy is what drifts — so
    the loop asserts the same entries on each and names which surface failed.

    The entries pinned by name are the ones whose loss is arguable, so they
    carry their reasons. `Bash(wfctl status*)` is pinned rather than left to the
    equality assertion below, which was the first version's mistake: equality
    catches only *one-sided* drift, and an assertion that reads "keep the two
    lines the same" trains the next editor to change both together — so a
    symmetric deletion, the shape it invites, passed here green. That grant is
    the skill's first instruction, the `wfctl status --json` read that decides
    which approval mode the whole run is in. Losing it fails the read, the
    file's own rule converts an inconclusive read to `false`, and the
    `auto_approve` override table goes inert with nothing to show it — which is
    the silence `approval-mode-is-stored-intent` added that grant to prevent.

    `Write` is pinned for the narrower reason that it is not a `Bash(…)` entry
    and so cannot ride the loop above: a step that cannot write `design.md` has
    no output, and the failure arrives as a tool refusal rather than as a
    missing rule.

    `wfctl arch check-accept -- <slug>` is the fix line the design step prints
    for a drawing `accept` would refuse, and the skill sends a re-entered
    brainstorm to it. No `wfctl arch accept` form is granted: `accept` is the
    ruling a person makes, and a grant wide enough to rehearse it is wide
    enough to perform it. Claude Code's `ask` rule for the accept matches its
    dry run too (#833), so the old dry-run grant would have stalled an
    unattended run on a prompt nobody answers.

    `wfctl step none brainstorm.software-design` is the level-3 "no" (#648),
    which an unattended run gives itself. It is granted for that one pass. A
    grant wide enough to claim any pass would let the same run claim away
    `plan.plan-review` or a pass the repository declared, so the assertion
    matches real command lines against the grants rather than checking for
    one spelling: `Bash(wfctl step none *)` and `Bash(wfctl*)` would pass a
    test that looked only for `Bash(wfctl step none*)`. The grant limits the
    command line and no more, since `Write` could write an exception file
    directly, and the PR review of the reason in the PR body is what catches a
    wrong one.
    """
    from fnmatch import fnmatchcase

    surfaces = {
        "wrapper": _AGENTS / "commands" / "speckit.brainstorm.md",
        "skill": _AGENTS / "skills" / "speckit-brainstorm" / "SKILL.md",
    }
    grants = {}
    for where, path in surfaces.items():
        front = path.read_text().split("---")[1]
        allowed = next(ln for ln in front.splitlines() if ln.startswith("allowed-tools:"))
        grants[where] = allowed
        for needed in (
            "wfctl arch check",
            "wfctl arch context",
            "wfctl arch none",
            "git add",
            "git commit",
            "wfctl arch-root",
            "wfctl status",
        ):
            assert f"Bash({needed}*)" in allowed, f"{where}: {needed}"
        assert "Write" in allowed, f"{where}: Write"
        assert "Bash(wfctl arch check-accept *)" in allowed, f"{where}: check-accept"
        assert "Bash(wfctl arch accept" not in allowed, f"{where}: accept itself"
        patterns = re.findall(r"Bash\(([^)]*)\)", allowed)
        claim = "wfctl step none brainstorm.software-design --reason x"
        assert any(fnmatchcase(claim, p) for p in patterns), f"{where}: the level-3 claim"
        other = "wfctl step none plan.plan-review --reason x"
        assert not any(fnmatchcase(other, p) for p in patterns), f"{where}: any other claim"
    assert grants["wrapper"] == grants["skill"], (
        "the two copies of the grant have drifted; whichever entrance lost one "
        "now refuses a step the other can run"
    )


def test_decompose_allows_the_commands_its_unattended_run_needs() -> None:
    """Same ceiling as brainstorm's, on the step #240 made unattended.

    The list was `Read Glob`, which names neither the `Write` that puts
    `delivery.md` on disk nor the create that fills its keys in. Attended that
    cost a permission prompt someone answered. Unattended, an unwritten
    `delivery.md` leaves decompose `pending` and unblocked, which is `auto: true`
    again, and `speckit-orchestrate` re-emits the command.

    `wfctl report-block` is here for the arm nobody reaches on the happy path: a
    create the host refuses has to be recorded, and a refusal the run cannot
    record leaves `decompose` reading as done over an issue nobody filed.
    """
    front = (_AGENTS / "commands" / "speckit.decompose.md").read_text().split("---")[1]
    allowed = next(ln for ln in front.splitlines() if ln.startswith("allowed-tools:"))
    assert "Write" in allowed, "delivery.md is this step's own artifact"
    for needed in ("wfctl status", "wfctl issue create", "wfctl report-block"):
        assert f"Bash({needed}*)" in allowed, needed


_REMOVED_WITH_THE_GRANT = (
    "wfctl notify", "wfctl blocked", "--allow-notify", "--deny-notify",
    "notify_source", "authority:notify",
)


def test_no_shipped_skill_or_command_names_what_the_grant_removal_took_out() -> None:
    """#384 removed the outward-action grant and the verbs shaped by it, with no
    aliases. A skill still calling `wfctl notify` fails loudly on `No such
    command`; one still reading `notify_source` reads a key that is never there
    and falls into its "treat anything else as refused" branch — which is the
    stop the removal was for, back again with no error to point at it.

    Visible in the files the change ships, so a check rather than a sentence
    (`a-rule-is-expressed-as-a-check`).
    """
    offenders = [
        f"{path.relative_to(_AGENTS)}: {name}"
        for path in sorted(_AGENTS.rglob("*.md"))
        for name in _REMOVED_WITH_THE_GRANT
        if name in path.read_text()
    ]
    assert not offenders, offenders


def test_every_issue_action_a_skill_files_names_a_verb_wfctl_records() -> None:
    """The third check `384-an-action-is-named-by-the-verb-that-takes-it`
    promised, and the one its whole decision rests on.

    A hold is lifted by a recorded write of the same name, so a skill filing
    `report-block issue-crate` files one nothing can ever lift: the typo is not
    a failure at the moment of filing, it is a step that reads unfinished
    forever. Six files agree on these names by hand today, which is the
    agreement a check exists to keep (`a-rule-is-expressed-as-a-check`).
    """
    from wfctl.tracker._tracker import _RECORDED_VERBS

    filed = {
        (path.relative_to(_AGENTS), match)
        for path in sorted(_AGENTS.rglob("*.md"))
        for match in re.findall(r"report-block\s+issue-([a-z-]+)", path.read_text())
    }
    assert filed, "no skill files an issue block — this check would pass vacuously"
    unrecordable = sorted(
        f"{path}: issue-{verb}" for path, verb in filed if verb not in _RECORDED_VERBS
    )
    assert not unrecordable, unrecordable


def test_the_design_record_skill_is_model_invocable() -> None:
    """Same shape as `test_the_panel_skill_is_model_invocable`, and the same
    reason: the trigger is a structural choice just settled in conversation,
    which is a moment nobody types a command. #373 shipped the skill a wrapper
    and did not change that — the wrapper is suppressed on the layer that
    mirrors, and a typed route was never what this skill needed. Without
    membership it waits for an agent already reading `design-levels` as text,
    the template's own defect (#198) moved one hop along the chain that fixed it.

    The second assertion is not covered by the first. Checked by mutation:
    adding `disable-model-invocation` to that SKILL.md leaves every test in this
    file green, and the run goes red only in
    `test_every_shipped_skill_declares_only_spec_keys` — which is asking whether
    the key is in the Agent Skills spec, not whether the skill has a route left.
    Add the key to that test's `ALLOWED_KEYS` and this claim is unguarded, so it
    is asserted where it is made.
    """
    from wfctl.arch import _records as _arch
    from wfctl.cli import _MIRRORED_SKILLS

    assert "software-design-decisions" in _MIRRORED_SKILLS

    front = _arch._frontmatter(
        (_AGENTS / "skills" / "software-design-decisions" / "SKILL.md").read_text()
    )
    assert "disable-model-invocation" not in front


def test_the_session_gates_remedy_is_reachable_without_a_human() -> None:
    """`speckit-orchestrate` halts a branch with no session and offers only
    `/start-session`. The wrapper behind that name carries
    `disable-model-invocation`, so an agent reaching for the Skill tool is
    refused and stops at the gate it was sent to clear — three worktrees did on
    2026-09-06 (#204). A fourth read the wrapper as a file, followed its pointer
    and ran the workflow, which is why the claim is route-dependence and not
    impossibility. Membership in `_MIRRORED_SKILLS` is what removes the fork.

    That the gate still *names* `/start-session` belongs to
    `test_the_gate_sends_the_reader_to_start_session_not_wfctl_start`, which
    owns the orchestrate side and reads the `Display:` line. Asserting it here
    too would put one invariant in two files.

    `disable-model-invocation` is the second way to lose the route silently: the
    mirror puts the skill on the discovery path and that key would refuse it
    there as well, leaving none. `i-have-adhd` was mirrored and unreachable for
    exactly that reason until it left the bundle, since it was vendored and
    carried upstream's key, so this is an observed failure mode rather than a
    hypothetical one.

    `allowed-tools` is the third. Suppression drops the wrapper whole, so the
    pre-approval that used to ride on it has to live here or nowhere, and
    nothing else in the suite would notice it leaving.
    """
    from wfctl.arch import _records as _arch
    from wfctl.cli import _MIRRORED_SKILLS

    assert "start-session" in _MIRRORED_SKILLS

    front = _arch._frontmatter(
        (_AGENTS / "skills" / "start-session" / "SKILL.md").read_text()
    )
    assert "disable-model-invocation" not in front
    assert "allowed-tools" in front


def test_the_record_template_carries_every_section_a_record_needs() -> None:
    """`Owns truth` is the field this feature exists to capture, and the
    template is where the agent gets it from — a template missing it produces
    records missing it, which is the failure being corrected with a new
    filename.

    `Direct baseline` is the same shape found later (#162): `architecture-design`
    step 3 mandates a no-new-structure baseline in every iteration, and the
    template it hands off to had nowhere for one to land."""
    template = (
        _AGENTS / "skills" / "architecture-decisions" / "record-template.md"
    ).read_text()
    for section in (
        "Context",
        "Direct baseline",
        "Decision",
        "Owns truth",
        "Boundary",
        "Considered",
        "Log",
    ):
        assert f"## {section}" in template, section


def test_the_change_description_skill_defers_to_the_finishing_skill() -> None:
    """`opening-a-change` layers a description step over the integration
    decision rather than owning it.

    `vendor-upstream-skills` says to layer over the derived skill rather than
    edit it, so the whole
    layering depends on this one reference. Drop it and the new skill quietly
    becomes a second, competing account of how a branch gets integrated — the
    duplication the record exists to prevent, one skill over.
    """
    skill = (_AGENTS / "skills" / "opening-a-change" / "SKILL.md").read_text()
    assert "finishing-a-development-branch" in set(_REFERENCE.findall(skill))


def test_the_change_description_skill_names_the_review_panel() -> None:
    """By path, not by phrase. A skill is otherwise discovered by matching its
    description against what a reader typed, and an unattended run types nothing
    — so the panel never started and the change reached a PR reporting success
    (#187). This one reference is the whole of the replacement, and dropping it
    restores the defect without failing anything else here.
    """
    skill = (_AGENTS / "skills" / "opening-a-change" / "SKILL.md").read_text()

    assert "fanning-out-code-review" in _REFERENCE.findall(skill)


def test_the_change_description_skill_does_not_restate_the_template() -> None:
    """The skill says to go read the project's template; it must not carry the
    sections itself.

    A section list copied into the skill is a second home for a fact wfctl
    already ships one copy of, and #50 is that exact duplication drifting
    between two repos. The copy that falls behind does not announce itself, so
    the check is here rather than left to whoever notices the contradiction.
    """
    template = (
        _AGENTS / "configs" / "github" / ".github" / "pull_request_template.md"
    ).read_text()
    # Every heading depth, `# Pull Request` included. The template nests: #174
    # demoted `Before / After` under Summary, and a `## `-only match would have
    # dropped it from this guard on the way past — narrowing the check by
    # exactly the section most likely to be restated. Nothing in the template
    # opens a line with `#` except a heading, so the widest match is also exact.
    headings = {line for line in template.splitlines() if line.startswith("#")}
    skill = (_AGENTS / "skills" / "opening-a-change" / "SKILL.md").read_text().splitlines()
    restated = sorted(h for h in headings if h in skill)

    assert restated == []


def _quoted_after(text: str, slug: str) -> list[str]:
    """The block-quoted lines that follow the first mention of `slug`.

    Scoped to that run rather than every `> ` line in the file, because the
    skill is free to quote something else later and a guard that read those as
    the record's words would fail on a change with nothing wrong with it. A test
    that fails for the wrong reason is one somebody deletes, which costs the
    guard rather than fixing it.
    """
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if slug in line), None)
    if start is None:
        return []
    out: list[str] = []
    for line in lines[start + 1 :]:
        if line.startswith("> "):
            if line[2:].strip():
                out.append(line[2:].strip())
        elif line.strip() and out:
            break
    return out


def test_a_skill_quoting_an_architecture_record_still_matches_it() -> None:
    """A shipped skill may quote a record; it may not paraphrase one.

    `opening-a-change` Step 1 explains why the review-panel rule became a check
    once wfctl kept review records, and the explanation rests on `a-rule-is-expressed-as-a-check`'s
    decision test. Retelling that test in the skill's own words drifted twice on
    #347 — first into "not visible in any artifact the work produces", which is
    false, then into "no artifact a reader can reach", a criterion the record
    does not have. Both readings invert the record's verdict, and both survived
    until a reviewer held the two files side by side.

    So the skill quotes, and this compares the quote against the source. It is
    `test_the_change_description_skill_does_not_restate_the_template` one source
    over: a fact with two homes, where the copy that falls behind does not
    announce itself.

    `docs/architecture/` is not package data, so the record does not ship and a
    consuming repo cannot resolve the slug. That is the second reason the skill
    carries the words rather than a pointer, and the reason this test resolves
    the record from the repository rather than through `files("wfctl")`.
    """
    record = (
        Path(__file__).resolve().parent.parent
        / "docs/architecture/a-rule-is-expressed-as-a-check.md"
    ).read_text(encoding="utf-8")
    skill = (_AGENTS / "skills" / "opening-a-change" / "SKILL.md").read_text()

    quoted = _quoted_after(skill, "a-rule-is-expressed-as-a-check")
    assert quoted, "Step 1 no longer quotes the record; it must quote or say nothing"

    # Re-wrapped to one line before comparing: the skill hard-wraps at 79 columns
    # and the record wraps at its own width, so a faithful quote differs from its
    # source by line breaks alone. Comparing verbatim would fail on reflow and
    # teach the next reader to delete the test.
    flat = " ".join(record.split())
    missing = [q for q in quoted if " ".join(q.split()) not in flat]

    assert missing == [], (
        "opening-a-change quotes lines that are not in "
        f"a-rule-is-expressed-as-a-check.md: {missing}"
    )


def test_no_shipped_digest_is_truncated_by_the_hook_that_reads_it() -> None:
    """A digest over `_DIGEST_MAX_CHARS` loses its last rules to an ellipsis.

    The hook truncates rather than errors, on purpose — in a clone the digest's
    author is whoever wrote the repo. That is right for a digest wfctl did not
    write and wrong for one it ships: the file still reads as an authoritative
    short list, and the rules past the cap are gone from every turn of every
    session with nothing said. Asserted through the real `_digest_text` so a
    change to how it flattens is caught here rather than in a live session.
    """
    from wfctl.cli import _DIGEST_MAX_CHARS, _digest_text

    over = {
        d.parent.name: len(" ".join(d.read_text().split()))
        for d in sorted(_AGENTS.glob("skills/*/digest.md"))
        if _digest_text(d.parent, _AGENTS).endswith("…")
    }
    assert not over, f"truncated at {_DIGEST_MAX_CHARS} chars: {over}"


_REPO_ROOT = Path(__file__).resolve().parent.parent


def _section(path: Path, start: str, end: str | None) -> str:
    """The text from `start` to the first `end` after it, or to the next blank
    line when `end` is None.

    A missing marker fails the test rather than returning an empty string, so
    renaming a section cannot make the pointer test pass by finding nothing.
    """
    text = path.read_text()
    assert start in text, f"{path.name} no longer contains {start!r}"
    rest = text[text.index(start):]
    stop = rest.find(end, len(start)) if end else rest.find("\n\n")
    return rest if stop == -1 else rest[:stop]


@pytest.mark.parametrize(
    ("path", "start", "end"),
    [
        (_AGENTS / "skills/design-levels/SKILL.md", "Not for:", None),
        (_AGENTS / "skills/architecture-design/SKILL.md", "**Not for**:", None),
        (
            _AGENTS / "skills/worktree-handoff/SKILL.md",
            "3. **Which route this work takes.**",
            "4. **",
        ),
        (_REPO_ROOT / "AGENTS.md", "Not every change needs the spec pipeline.", None),
    ],
    ids=["design-levels", "architecture-design", "worktree-handoff", "AGENTS.md"],
)
def test_every_route_around_spec_kit_names_design_passes(
    path: Path, start: str, end: str | None
) -> None:
    """Each place that used to send a small change straight to implementation
    now sends it to `design-passes`, and nothing else notices when a later edit
    drops the pointer: the phrase it replaced is gone, so a search for the old
    wording finds nothing either way. Reading each section for the path is the
    only check that fails when the pointer goes.
    """
    section = _section(path, start, end)
    assert ".agents/skills/design-passes" in section, (
        f"{path.name} no longer sends a change that skips Spec Kit to design-passes"
    )


def test_no_shipped_file_sends_a_change_straight_to_implementation() -> None:
    """The old route had no design step, and every file that said so has to be
    reworded or the agent finds a second route that still has none.

    Whitespace is collapsed because `architecture-design` wraps the phrase across
    two lines, and the text is lowercased because `worktree-handoff` capitalizes
    it at the start of a sentence.
    """
    sources = [*sorted(_AGENTS.rglob("*.md")), _REPO_ROOT / "AGENTS.md"]
    offenders = [
        str(md.relative_to(_REPO_ROOT))
        for md in sources
        if "straight to implementation" in " ".join(md.read_text().lower().split())
    ]
    assert not offenders, f"still send a change straight to implementation: {offenders}"


# --- writing-an-issue (#1057) ---

_ISSUE_SKILL = _AGENTS / "skills" / "writing-an-issue"
_ISSUE_TYPES = ("bug", "enhancement", "research", "epic", "follow-up")
_DRAWING_REF = "design-levels/references/choosing-a-drawing.md"


def test_the_issue_skill_names_every_reference_file_it_loads() -> None:
    """The core has to name each reference file and when to read it, or the
    agent never loads it (`1057-issue-guidance-loads-by-type`, Consequences).
    A name with no file behind it is a read that stops nothing."""
    core = (_ISSUE_SKILL / "SKILL.md").read_text()
    for name in ("issue-format", *_ISSUE_TYPES):
        assert f"references/{name}.md" in core, name
    # Its own folder only: the drawing guide sits under another skill's
    # `references/`, and the cross-skill check above covers that link.
    named = set(re.findall(r"(?<![/\w-])references/([a-z-]+\.md)", core))
    missing = [n for n in sorted(named) if not (_ISSUE_SKILL / "references" / n).exists()]
    assert missing == []


def test_the_shared_issue_format_has_its_seven_sections_in_order() -> None:
    """FR-018. The order is the reader's: what the issue is for, why, the
    drawing, what it covers, what was decided and assumed, how to tell it's
    done, and where to read more."""
    text = (_ISSUE_SKILL / "references" / "issue-format.md").read_text()
    headings = [
        "## Goal", "## Context", "## Visualization", "## Scope",
        "## Decisions and constraints", "## Acceptance criteria", "## References",
    ]
    positions = [text.find(f"\n{h}\n") for h in headings]
    assert -1 not in positions, dict(zip(headings, positions))
    assert positions == sorted(positions)
    criteria = text.split("\n## Acceptance criteria\n")[1].split("\n## ")[0]
    assert "how it's verified" in criteria


def test_the_drawing_rules_live_in_one_file_both_skills_link() -> None:
    """`1057-drawing-choice-shared-reference`: one edit changes how both issues
    and PRs pick a drawing. Each shared drawing file opens by saying which
    question it answers, since a reader now has two to choose from."""
    shared = (_AGENTS / "skills" / _DRAWING_REF).read_text()
    assert "| The material is |" in shared
    assert "**Tabular content goes in a table.**" in shared
    opening = next(line for line in shared.splitlines()[1:] if line.strip())
    assert "which drawing" in opening.lower()
    style = (_AGENTS / "skills" / "design-levels" / "references" / "drawing-style.md").read_text()
    style_opening = next(line for line in style.splitlines()[1:] if line.strip())
    assert "svg" in style_opening.lower()
    for skill in ("opening-a-change", "writing-an-issue"):
        text = (_AGENTS / "skills" / skill / "SKILL.md").read_text()
        assert _DRAWING_REF in text, skill


def test_opening_a_change_keeps_only_its_pr_rules_beside_the_link() -> None:
    """The short section keeps the rule only a PR body needs, that a change
    which only rewords text reads Before / After as `N/A`, and leaves every
    general rule to the shared file."""
    skill = (_AGENTS / "skills" / "opening-a-change" / "SKILL.md").read_text()
    section = skill.split("\n## Choosing a drawing\n")[1].split("\n## ")[0]
    assert _DRAWING_REF in section
    assert "N/A" in section
    assert "| The material is |" not in section


_FILING_SITES = {
    "commands/speckit.analyze.md": "agent-initiated",
    "skills/end-session/SKILL.md": "agent-initiated",
    "skills/fanning-out-code-review/SKILL.md": "agent-initiated",
    "skills/opening-a-change/SKILL.md": "agent-initiated",
    "skills/speckit-delivery-plan/SKILL.md": "user-requested",
}


@pytest.mark.parametrize(("site", "who"), sorted(_FILING_SITES.items()))
def test_every_filing_site_files_through_the_issue_skill(site: str, who: str) -> None:
    """One set of rules for every issue an agent files (#1057, US4). The skill
    asks before an agent-initiated filing in an attended session, so each site
    has to say which kind it is, or the skill can't tell."""
    text = (_AGENTS / site).read_text()
    assert "writing-an-issue" in text
    assert who in text


def test_decompose_says_what_it_writes_when_the_skill_files_nothing() -> None:
    """Research R8. A reason in the `Issue` cell, such as "covered by #812",
    would claim #812 for this feature, so each reason goes in `Closes With`.
    A key another feature already claims breaks that feature's branch, so the
    step checks before it writes one."""
    skill = (_AGENTS / "skills" / "speckit-delivery-plan" / "SKILL.md").read_text()
    step_7 = skill.split("**Step 7")[1].split("\n---\n")[0]
    for phrase in (
        "writing-an-issue", "user-requested", "parent", "(existing)",
        "_(TBD)_ held", "_(TBD)_ declined", "`Closes With`", "`<key>-*`",
        "None of these is a host refusal",
    ):
        assert phrase in step_7, phrase
    patterns = (
        _AGENTS / "skills" / "speckit-delivery-plan" / "references" / "issue-grouping-patterns.md"
    ).read_text()
    rules = patterns.split("## Issue Body Quality Rules")[1].split("\n## ")[0]
    assert "writing-an-issue/references/issue-format.md" in rules
    assert "Entry Points" in rules
    assert "Estimate" in rules


# The skill's step 3 reads the arch root and the accepted records, so a command
# that files issues unattended needs those two reads granted too, or it stops
# at a prompt nobody answers (code run 003, c2 and c3).
_CONTEXT_READS = ("Bash(wfctl arch-root*)", "Bash(wfctl arch context*)")

# The skill adds a label the user asked for after the create, since the create
# takes only a title and a body (code run 004, c2 and c3).
_LABEL = ("Bash(wfctl issue label*)",)

_GRANTS = {
    "speckit.analyze.md": (
        "Bash(wfctl issue search*)", "Bash(wfctl auto-approve)",
        "Bash(wfctl issue comment*)", "Bash(wfctl issue edit*)", "Bash(cat *)",
        *_CONTEXT_READS, *_LABEL,
    ),
    "speckit.decompose.md": (
        "Bash(wfctl issue search*)", "Bash(wfctl auto-approve)",
        "Bash(wfctl issue comment*)", "Bash(wfctl issue edit*)", "Bash(cat *)",
        *_CONTEXT_READS, *_LABEL,
    ),
    "end-session.md": (
        "Bash(wfctl issue search*)", "Bash(wfctl auto-approve)",
        "Bash(wfctl issue edit*)", "Bash(wfctl issue create*)",
        "Bash(wfctl issue content*)", "Bash(cat *)",
        *_CONTEXT_READS, *_LABEL,
    ),
}

# `wfctl issue create|comment|edit` with `--title` or `--body` followed by a
# double quote and anything but `$(cat `.
_INLINE_ISSUE_TEXT = re.compile(
    r'wfctl issue (?:create|comment|edit)\b[^\n`]*--(?:title|body) "(?!\$\(cat )'
)


def test_no_shipped_skill_types_issue_text_between_double_quotes() -> None:
    """#1057's second security round. Inside double quotes, bash runs
    backticks and `$(...)`, so a title such as "`wfctl doctor` misses X" runs
    `wfctl doctor`, and a body copied from the tracker can carry a command
    someone else planted. `$(cat <file>)` passes the file's text without
    expanding it again, which is why every filing command grants `cat`."""
    offenders = [
        f"{path.relative_to(_AGENTS)}:{n}"
        for path in sorted(_AGENTS.rglob("*.md"))
        for n, line in enumerate(path.read_text().splitlines(), 1)
        if _INLINE_ISSUE_TEXT.search(line)
    ]
    assert offenders == []
    skill = (_AGENTS / "skills" / "writing-an-issue" / "SKILL.md").read_text()
    assert '--title "$(cat <file>)"' in skill


@pytest.mark.parametrize(("command", "grants"), sorted(_GRANTS.items()))
def test_each_filing_command_grants_what_the_issue_skill_runs(
    command: str, grants: tuple[str, ...],
) -> None:
    """Research R9. Analyze and decompose often run with nobody at the prompt,
    and a search the host stops to ask about stops them before they file
    anything. `auto-approve` is granted without a wildcard, because
    `Bash(wfctl auto-approve*)` would also grant `wfctl auto-approve on`."""
    text = (_AGENTS / "commands" / command).read_text()
    line = next(line for line in text.splitlines() if line.startswith("allowed-tools:"))
    # A grant can hold a space, as `Bash(wfctl status*)` does, so the line
    # isn't split on whitespace.
    tools = re.findall(r"\w+\([^)]*\)|\w+", line.split(":", 1)[1])
    for grant in grants:
        assert grant in tools, grant
    assert "Bash(wfctl auto-approve*)" not in tools


def test_the_issue_skill_covers_commenting_on_an_existing_issue() -> None:
    """FR-024 and C41. Later direction often lands in comments, and the body a
    reader opens first falls out of date. The skill's description has to
    trigger on such a comment, the core has to say what to do, and
    end-session's comment step has to send the agent there."""
    core = (_ISSUE_SKILL / "SKILL.md").read_text()
    description = core.split("description:")[1].split("\n")[0]
    assert "comment" in description and "existing issue" in description
    assert "\n## Commenting on an existing issue\n" in core
    section = core.split("\n## Commenting on an existing issue\n")[1].split("\n## ")[0]
    for phrase in ("## Changes since filing", "--security", "report-block issue-comment"):
        assert phrase in section, phrase
    end_session = (_AGENTS / "skills" / "end-session" / "SKILL.md").read_text()
    assert "Commenting on an existing issue" in end_session


def _issue_ref(name: str) -> str:
    return (_ISSUE_SKILL / "references" / f"{name}.md").read_text()


def test_the_issue_skill_reads_the_repository_context_in_proportion() -> None:
    """#1057 review. Reading the consuming repository's goals, terms, product
    boundaries, and accepted records was part of the reason for a first-party
    skill, and the skill didn't ask for any of it. An issue written without
    them uses words the domain doesn't, or asks for work an accepted record
    already rules out. A one-line fix reads none of it, so the step says how
    much each kind of issue reads."""
    core = (_ISSUE_SKILL / "SKILL.md").read_text()
    section = core.split("\n## 3. Read the repository's context\n")[1].split("\n## ")[0]
    for phrase in ("vision.md", "Ubiquitous Language", "Bounded Contexts", "wfctl arch context",
                   "wfctl arch-root", "| The issue |"):
        assert phrase in section, phrase


def test_the_issue_skill_sends_a_new_svg_to_attach_instead_of_a_fallback() -> None:
    """#1057 review, then #1090. SVG is the preferred drawing, and the skill
    once said an issue's drawing is "never an SVG". While wfctl couldn't put a
    new SVG on the tracker, the skill drew one as a table, mermaid, or ASCII
    and named #1090 as the gap. #1090 adds `--attach`, so the drawing rule
    sends a new SVG there and names neither the gap nor a stand-in form."""
    core = (_ISSUE_SKILL / "SKILL.md").read_text()
    form = _issue_ref("issue-format")
    for text in (core, form):
        assert "never an SVG" not in text
        assert "drawing-style.md" in text
        assert "--attach" in text
        assert "#1090" not in text
        assert "SVG is pending" not in text
        assert "mermaid, or ASCII" not in text


def test_a_decision_after_filing_rewrites_the_sections_it_changes() -> None:
    """#1057 review. A dated line appended under `## Changes since filing`
    left the old scope or criteria standing above it, so the body gave two
    directions. The sections the decision changes are rewritten, and the
    dated line with its link keeps the history."""
    form = _issue_ref("issue-format")
    section = form.split("\n## Changes since filing\n")[1]
    for phrase in ("acceptance criteria", "Scope", "rewrite", "link"):
        assert phrase in section, phrase
    core = (_ISSUE_SKILL / "SKILL.md").read_text()
    commenting = core.split("\n## Commenting on an existing issue\n")[1]
    assert "acceptance criteria" in commenting
    assert "rewrite" in commenting


def test_a_research_issue_names_its_inputs_and_delivers_a_scan_file() -> None:
    """#1057 review. A research issue without the existing evidence, a
    baseline, the criteria, and an effort limit sends the agent to redo work
    or run without end. The deliverable is the evaluation scan
    `writing-a-scan-file` already defines, not a second research method."""
    text = _issue_ref("research")
    assert "writing-a-scan-file" in text
    for phrase in ("existing evidence", "baseline", "evaluation criteria", "effort", "deliverable"):
        assert phrase in text.lower(), phrase


def test_one_verifiable_outcome_sets_an_issues_boundary() -> None:
    """#1057 review. "One finding per issue" split findings that share a root
    cause into issues that each close with the same fix. The boundary is one
    outcome someone can verify on its own."""
    follow_up = _issue_ref("follow-up")
    assert "file two issues" not in follow_up
    assert "root cause" in follow_up
    for text in (follow_up, _issue_ref("issue-format"), (_ISSUE_SKILL / "SKILL.md").read_text()):
        assert "verifiable outcome" in text


def test_the_search_guidance_covers_no_results_closed_issues_and_regressions() -> None:
    """#1057 review, and SC-001: a run that didn't know the originals found 8
    of 15. The guidance has to say what to do after `none`, and how a closed
    match differs from an open one, including a closed issue whose problem
    came back."""
    core = (_ISSUE_SKILL / "SKILL.md").read_text()
    section = core.split("\n## 6. Search for an existing issue\n")[1].split("\n## ")[0]
    for phrase in ("search: none", "different words", "closed", "regression"):
        assert phrase in section, phrase


def test_search_words_carry_no_quote_mark() -> None:
    """Security run 003, s1. The rule said single quotes with "no backticks or
    `$`", but inside single quotes those do nothing, and a `'` copied from
    tracker text is what ends the quoting and lets the rest run as a
    command."""
    core = (_ISSUE_SKILL / "SKILL.md").read_text()
    section = core.split("\n## 6. Search for an existing issue\n")[1].split("\n## ")[0]
    assert "no backticks or `$`" not in section
    assert "no quote marks" in section


def test_a_caller_that_never_files_security_findings_gets_one_back_unfiled() -> None:
    """Security run 003, s2 and s3. The round cap's filing path never passes
    `--security`, and the issue skill told the agent to pass it whenever it
    wasn't sure. In a repository that opted in, the skill would file a
    finding the round cap must never file. Both skills now say the finding
    goes back unfiled."""
    core = (_ISSUE_SKILL / "SKILL.md").read_text()
    section = core.split("\n## 5. Decide whether it's a security finding\n")[1].split("\n## ")[0]
    assert "never files security findings" in section
    fan_out = (_AGENTS / "skills" / "fanning-out-code-review" / "SKILL.md").read_text()
    assert "back unfiled" in fan_out


def test_the_context_step_finds_records_without_relying_on_arch_context_output() -> None:
    """Code run 003, c1 and c3. `wfctl arch context --all` doesn't print a
    record's `governs` field, so "open the ones whose `governs` names the
    context" couldn't be followed from its output. And wfctl treats a record
    whose `governs` names something off the domain page as binding every
    change, which the step left out."""
    core = (_ISSUE_SKILL / "SKILL.md").read_text()
    section = core.split("\n## 3. Read the repository's context\n")[1].split("\n## ")[0]
    assert "front matter" in section
    assert "domain page doesn't list" in section
    assert 'wfctl issue search "' not in _issue_ref("issue-format")


def test_attended_analyze_asks_about_filing_only_after_its_report_and_scan() -> None:
    """CodeRabbit on #1085. Analyze settles every finding without waiting, and
    the issue skill asks `File this?` before an agent-initiated filing when
    auto-approve is off. An attended run nobody was watching stopped at that
    question before it wrote its report or its scan file."""
    analyze = (_AGENTS / "commands" / "speckit.analyze.md").read_text()
    section = analyze.split("### Filing, and the gate it meets")[1].split("\n### ")[0]
    assert "after `analysis-report.md` and the scan file are written" in section
    assert "Not filed: waiting on the user." in section
    # Code run 004, c1, c2 and c3: a skip and a change-it had no outcome, and a
    # session that ended before the answer left no draft behind.
    assert "Not filed: the user declined" in section
    assert "change it" in section
    assert "title and body in `### Filing`" in section


def test_analyze_records_a_held_security_finding_and_keeps_its_draft_off_the_scan() -> None:
    """Code run 005, c1 and s2. With `file_security_findings` off, wfctl holds
    a security finding, and analyze had no line for it: no `Not filed:`
    reason, and a refusal paragraph sending the agent to `report-block`,
    which is for the host's refusals. The waiting draft also went into the
    scan file, which `wfctl store specs` pushes to `specs-trunk`."""
    analyze = (_AGENTS / "commands" / "speckit.analyze.md").read_text()
    section = analyze.split("### Filing, and the gate it meets")[1].split("\n### ")[0]
    assert "Not filed: held as a security finding" in section
    assert "never goes into `### Filing`" in section
    assert "not `wfctl report-block`" in section


def test_search_words_never_start_with_a_dash() -> None:
    """Code run 005, c1. `wfctl issue search '-x budget'` is read as an
    option, so it exits 2 with no `search:` line, and the script's rule for a
    leading dash never sees the word."""
    core = (_ISSUE_SKILL / "SKILL.md").read_text()
    section = core.split("\n## 6. Search for an existing issue\n")[1].split("\n## ")[0]
    assert "starts with `-`" in section


def test_the_example_criterion_shows_the_whole_line_search_prints() -> None:
    """CodeRabbit on #1085. `wfctl issue search` ends `search: none for
    "<words>"`, not `search: none`, and the cited test checks other words.
    The example names the line and the test that asserts that exact line."""
    example = _issue_ref("issue-format").split("## Acceptance criteria")[1].split("\n## ")[0]
    assert "ends `search: none`" not in example
    assert "search: none for \"budget cents\"" in example
    assert "test_search_sends_words_on_several_lines_as_one_line" in example


def test_a_research_issue_says_where_its_scan_goes_when_it_cannot_be_committed() -> None:
    """CodeRabbit on #1085. `writing-a-scan-file` writes nothing when the
    architecture root is outside the working tree, so a research issue in
    that repository had no deliverable it could produce."""
    text = _issue_ref("research")
    deliverable = text.split("**The deliverable.**")[1].split("\n\n")[0]
    assert "outside the working tree" in deliverable
    assert "comment on this issue" in deliverable


def test_only_an_open_match_turns_a_new_issue_into_a_comment() -> None:
    """CodeRabbit on #1085. "When a match covers the work, don't file" also
    caught a closed issue whose problem came back, which step 6 says gets a
    new issue."""
    core = (_ISSUE_SKILL / "SKILL.md").read_text()
    assert "**When a match covers the work, don't file a new issue.**" not in core
    assert "**When an open match covers the work, don't file a new issue.**" in core


def test_the_issue_skill_applies_labels_the_create_cannot_carry() -> None:
    """CodeRabbit on #1085. `wfctl issue create` takes a title and a body, so
    a label the user asked for was dropped with nothing said."""
    core = (_ISSUE_SKILL / "SKILL.md").read_text()
    assert "wfctl issue label <key> --action add --label <name>" in core
    assert "tell the user it wasn't set" in core


def test_decompose_closes_an_existing_issue_that_asks_for_exactly_the_slice() -> None:
    """CodeRabbit on #1085. Research R8 kept an existing issue open only
    because it may cover more than the slice. One that asks for exactly the
    slice stayed open after the PR resolved it."""
    skill = (_AGENTS / "skills" / "speckit-delivery-plan" / "SKILL.md").read_text()
    step_7 = skill.split("**Step 7")[1].split("\n---\n")[0]
    assert "closing keyword" in step_7
    assert "asks for exactly this slice" in step_7


def test_the_round_cap_in_opening_a_change_stops_on_a_finding_handed_back() -> None:
    """Code run 004, c2 and c3. 647a5164 told `fanning-out-code-review` to stop
    when the issue skill hands a security finding back unfiled, and left the
    same round-cap procedure in `opening-a-change` without it, so a code-group
    finding the skill judged a security finding was neither filed nor held."""
    skill = (_AGENTS / "skills" / "opening-a-change" / "SKILL.md").read_text()
    step_1 = skill.split("## Step 1")[1].split("\n## ")[0]
    assert "hands the finding back unfiled" in step_1
    assert "never passes\n   `--security`" in step_1 or "never passes `--security`" in step_1


def test_the_tracker_scaffold_documents_attach_and_what_it_relies_on() -> None:
    """#1090. A custom backend that maps `attach` needs `content` to read the
    body back, and `create` printing the new item first so the attach knows
    which item to upload to. The skill's verb tables are the only place an
    author learns either."""
    text = (_AGENTS / "skills" / "scaffold-tracker" / "SKILL.md").read_text()
    issues, changes = text.split("\n## The verb contract\n")[1].split("| `list`   | list open changes")
    assert "| `attach`" in issues
    assert "{body_file}" in issues
    assert "| `attach`" in changes
    assert "| `content`" in changes
    assert "first line" in text
    assert "blank line" in text


def test_reading_design_records_also_reads_the_decisions_in_force() -> None:
    """#1078. The session start loads only an index entry for a record that
    governs some contexts. Three review rounds each found another step that
    never reloaded the decisions: implement, then plan, then tasks. Every one
    of those steps already follows `reading-design-records` before its own
    work, so the reload lives there once, and a step that starts in a fresh
    session reads the decisions it is about to write against."""
    text = " ".join((_AGENTS / "skills" / "reading-design-records" / "SKILL.md").read_text().split())
    section = text[text.index("## Read the decisions in force too") :]
    section = section[: section.index(" ## ")]

    assert "run `wfctl arch context`" in section
    assert "--index" in section


def test_a_restarted_implement_run_reads_the_records_before_it_goes_on() -> None:
    """#1078 code review round 4. Implement reads the records at the point its
    wrapper names. "Before the first task" reads as already past to a run
    restarted after its first task, which then works from the index alone, so
    the wrapper names the first task this run executes. The skill's checklist
    lists the reload too, since a step checks its work against that list."""
    implement = " ".join((_AGENTS / "commands" / "speckit.implement.md").read_text().split())
    skill = " ".join((_AGENTS / "skills" / "reading-design-records" / "SKILL.md").read_text().split())
    checklist = skill[skill.index("## Verification") :]

    assert "Before executing the first task this run executes" in implement
    assert "`wfctl arch context` ran" in checklist


def test_every_step_that_reads_design_records_can_run_arch_context() -> None:
    """The section above tells each step that follows the skill to run
    `wfctl arch context`. A wrapper without the grant would stop on a
    permission prompt that nobody answers in an unattended run, which is how
    the step would end up working from titles."""
    wrappers = [
        path for path in sorted((_AGENTS / "commands").glob("*.md"))
        if "reading-design-records/SKILL.md" in path.read_text()
    ]
    assert len(wrappers) >= 5, [p.name for p in wrappers]

    for path in wrappers:
        front = path.read_text().split("---")[1]
        assert "Bash(wfctl arch context*)" in front, path.name
