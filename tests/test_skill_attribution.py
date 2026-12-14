"""A file taken from another project says so, and the record agrees.

Six superpowers-derived skills shipped in the wheel from v0.15.0 to v0.17.0 with
no copyright notice (#213), because the only thing recording provenance was a
table in `vendor-upstream-skills` maintained by hand, keyed on a `license:`
frontmatter key six of the seven do not carry. Nothing could report the table
was wrong.

The checks below are a pair on purpose. The notice has to be in the file,
because `MANIFEST.in` grafts `wfctl/agents` and `wfctl/specify` into the wheel
and that is the artifact the obligation attaches to; the list has to be in the
record, because that is where a reader looks for which files the project does
not own. Either one alone goes stale the way the table did.

The pair runs twice, over two populations that declare themselves differently.
Skills and shell scripts carry the line. The six spec-kit templates cannot: a
template is `cp`'d to become a project's own `spec.md`, so a line in one would
travel into documents GitHub had no hand in (#216). Their declaration is
`wfctl/specify/templates/NOTICES.md` naming them, and the second pair holds that
file and the record's rows together the way the first holds the line and the row.
The `/security-review` prompt is the second file a notice credits instead of a
line, and its own test holds its row against `wfctl/agents/skills/NOTICES.md`
the same way.

What neither pair can do is notice #213 itself. A file arriving with no line
*and* no row is invisible to both directions — the checks keep two declarations
honest with each other, and neither is a declaration the arriving file has to
make. Finding an undeclared one is still a diff against upstream, done by hand.
"""
from __future__ import annotations

import re
from pathlib import Path

import wfctl
from wfctl import cli

# Resolved from the installed package for the same reason as
# `test_skill_frontmatter`: conftest's autouse `bundle` fixture repoints
# `install.BUNDLE_ROOT` at a fixture tree, and this is about what wfctl ships.
SKILLS_ROOT = Path(wfctl.__file__).parent / "agents" / "skills"
SPECIFY_ROOT = Path(wfctl.__file__).parent / "specify"
REPO = Path(__file__).resolve().parent.parent
RECORD = REPO / "docs" / "architecture" / "vendor-upstream-skills.md"
LICENSE = REPO / "LICENSE"
NOTICES = SKILLS_ROOT / "NOTICES.md"
# The specify tree's notice sits in `templates/` rather than at its root because
# that is the deepest directory `install-skills` mirrors into a project — see
# `vendor-upstream-skills`. A check that looked for it one level up would pass
# against a file no consumer repo ever receives.
SPECIFY_NOTICES = SPECIFY_ROOT / "templates" / "NOTICES.md"

# The licence and the `©` are both in the pattern rather than checked afterwards:
# a line naming a source but no copyright holder is not the notice MIT asks for,
# and one naming neither licence nor holder is not what the record says the line
# carries. A half-written line has to fail as an absent one, not pass as a whole.
_LINE = re.compile(
    r"^Derived from \[([^\]]+)\]\((https://\S+)\) \(([^),]+), ([^)]*© *[^)\s][^)]*)\)\.$"
)
# Padding-tolerant: a table reformatted with aligned columns would otherwise
# match no row at all, and an empty `_listed()` reads as "nothing is declared"
# — which passes the direction that matters if a line went missing too.
_ROW = re.compile(r"^\|\s*`([a-z0-9_./-]+)`\s*\|\s*`([^`]+)`\s*\|$", re.M)
# The templates' rows are told from the scripts' by their path and nothing else.
# A third "where the notice is" column would be derived data in a hand-kept
# table, free to disagree with the directory it describes — the class of defect
# the `license:` key was (#213).
_TEMPLATE_ROW = "specify/templates/"
# The `/security-review` prompt is the second file a notice credits instead of a
# line: it ends on the instruction that sets the reviewer's whole reply, so a
# line after it would be the last thing the reviewer reads. Its own constant
# rather than a second entry in `_TEMPLATE_ROW`, because `_listed_templates()`
# reads that one and the prompt is not a template.
_REFERENCE_ROW = "agents/skills/reviewing-security/references/"
# `threat-model`'s helper is the third: a Python script that keeps upstream's
# SPDX header, in a `_lib` folder with no `SKILL.md` to carry a line. It shares
# the prompt's test because both are credited the same way, by the skills
# notice naming them by path.
_LIB_ROW = "agents/skills/_lib/"
_NOTICED_FILE_ROWS = (_REFERENCE_ROW, _LIB_ROW)
_NOTICED_ROWS = (_TEMPLATE_ROW, *_NOTICED_FILE_ROWS)


def _declared() -> dict[str, dict[str, str]]:
    """Skill name or script path → every fact its own attribution line states.

    A mapping and not a tuple, and every group kept rather than the one a caller
    happens to want. Three findings on this branch were the same defect: the
    pattern required a field, the parser discarded it, and the field could then
    say anything — a wrong holder, a wrong licence, and a link to a repository
    the label did not name all shipped with a green suite. What closes that is
    comparing the whole declaration against the whole notice entry, so a field
    added to `_LINE` later is compared without anyone remembering to write a
    check for it.

    Two positions, because two conventions. A `SKILL.md` ends with the line, and
    matching only the last line is what stops a skill that merely *discusses*
    attribution from counting as attributed. A shell script carries it on the
    line after the shebang, where a reader of a script actually looks; matching
    that one line rather than searching the body holds the same rule.
    """
    found = {}
    for skill_md in sorted(SKILLS_ROOT.glob("*/SKILL.md")):
        text = skill_md.read_text(encoding="utf-8").rstrip()
        match = _LINE.match(text.rsplit("\n", 1)[-1])
        if match:
            found[skill_md.parent.name] = _fields(match)
    for script in sorted(SPECIFY_ROOT.glob("scripts/**/*.sh")):
        lines = script.read_text(encoding="utf-8").splitlines()
        match = _LINE.match(lines[1].removeprefix("# ")) if len(lines) > 1 else None
        if match:
            found[script.relative_to(SPECIFY_ROOT.parent).as_posix()] = _fields(match)
    return found


def _attributed() -> dict[str, str]:
    """Skill name or script path → the upstream the file's own line names."""
    return {name: fields["upstream"] for name, fields in _declared().items()}


def _fields(match: re.Match[str]) -> dict[str, str]:
    """One attribution line's four facts, named and normalised for comparison."""
    upstream, url, licence, holder = match.groups()
    return {"upstream": upstream, "url": url, "licence": licence, "holder": _holder(holder)}


def _holder(statement: str) -> str:
    """A copyright statement reduced to the part that identifies the holder.

    An attribution line writes `© 2025 Jesse Vincent` and a notice writes
    `Copyright (c) 2025 Jesse Vincent` — the marks are interchangeable and carry
    nothing, so comparing the statements whole would fail on every entry that is
    correct. What survives is the year, where upstream states one, and the name.
    """
    return " ".join(re.sub(r"©|Copyright|\(c\)", " ", statement, flags=re.I).split())


def _rows() -> list[tuple[str, str]]:
    """Every (name, upstream) pair in the record's tables, parsed once.

    Both filters below read this rather than the file, so a change to `_ROW`
    cannot move one of them and leave the other matching the old shape.
    """
    return _ROW.findall(RECORD.read_text(encoding="utf-8"))


def _listed() -> dict[str, str]:
    """Skill name or script path → the upstream the record's tables name.

    Rows a notice covers are left out, since those files carry no line for the
    checks that read this to find.
    """
    return {name: upstream for name, upstream in _rows() if not name.startswith(_NOTICED_ROWS)}


def _listed_templates() -> dict[str, str]:
    """Template path → the upstream the record's second table names for it."""
    return {name: upstream for name, upstream in _rows() if name.startswith(_TEMPLATE_ROW)}


def _noticed_templates() -> dict[str, str]:
    """Template path → the upstream whose section in the specify notice names it.

    Read off the notice rather than passed in, so a template dropped from the
    notice and left in the record fails rather than being assumed present. The
    notice writes them relative to the specify tree, which is how they read in a
    project's own `.specify/` — the record writes them relative to `wfctl/`.

    Every section is walked rather than `github/spec-kit`'s alone. Hard-coding
    the one upstream this tree happens to have today discards which section a
    path was found under, and a row moved to a different upstream then agrees
    with a notice that never said so.

    A path is read only from above its section's copyright line: the prose below
    it names removed files in order to say they are no longer shipped, and named
    `templates/github-issue-template.md` before that in order to say it was *not*
    derived, and a scan of the whole section would read that denial as a claim.
    """
    return dict(_template_claims())


def _template_claims() -> list[tuple[str, str]]:
    """Every (template path, upstream) claim the specify notice makes, in order.

    A list and not a dict, because a path can appear under two headings — while
    it is being moved between upstreams, most plausibly — and collapsing that to
    a mapping keeps whichever came last. The notice then ships attributing one
    file to two owners with every check green, so the duplicate has to survive
    as far as the check that looks for it.
    """
    return _path_claims(SPECIFY_NOTICES, r"`(templates/[a-z0-9-]+\.md)`", "specify/")


def _reference_claims() -> list[tuple[str, str]]:
    """Every (reference path, upstream) claim the skills notice makes, in order.

    `_template_claims` one tree over, and a list for the same reason. The
    notice writes the path relative to the skills tree, which is how it reads
    in a project's `.agents/skills/`, and the record writes it relative to
    `wfctl/`.

    Only a path with a `references/` segment, or one under `_lib/`, counts.
    Nothing else in the notice's sections has either, and a bare skill name such
    as `threat-model` is a skill the line credits, not a file the notice does.
    """
    return _path_claims(
        NOTICES, r"`([a-z0-9-]+/references/[a-z0-9.-]+|_lib/[a-z0-9_.-]+)`", "agents/skills/"
    )


def _path_claims(notice: Path, pattern: str, prefix: str) -> list[tuple[str, str]]:
    """Every (`prefix` + path, upstream) pair `pattern` finds in `notice`'s sections."""
    claims = []
    for section in re.split(r"^## ", notice.read_text(encoding="utf-8"), flags=re.M)[1:]:
        heading, _, body = section.partition("\n")
        # Bounded at the copyright line where there is one — the prose below it
        # names a template in order to deny it. An unbounded section is read
        # whole rather than skipped: enumerate before filtering, per `_sections`.
        covered = body.split("\n    Copyright", 1)
        for path in re.findall(pattern, covered[0]):
            claims.append((f"{prefix}{path}", heading.strip()))
    return claims


def _listed_references() -> dict[str, str]:
    """Reference or helper path → the upstream the record's file table names for it."""
    return {name: upstream for name, upstream in _rows() if name.startswith(_NOTICED_FILE_ROWS)}


def test_every_file_the_record_lists_carries_its_attribution_line() -> None:
    """The direction that catches a notice dropped by an edit or an upstream
    re-pull — the file ships without it and only the record still says the
    project does not own that file."""
    missing = sorted(set(_listed()) - set(_attributed()))

    assert not missing, f"listed in vendor-upstream-skills but carry no attribution line: {missing}"


def test_no_file_claims_an_upstream_the_record_does_not_list() -> None:
    """The direction a half-finished cleanup takes: a file that has genuinely
    become the project's own drops its line and its row together, never one, and
    a line added without the row is a provenance claim the record contradicts."""
    unlisted = sorted(set(_attributed()) - set(_listed()))

    assert not unlisted, f"carry an attribution line but vendor-upstream-skills does not list them: {unlisted}"


def test_the_file_and_the_record_name_the_same_upstream() -> None:
    """Two homes for one fact only stay honest while they agree. `i-have-adhd`
    is why this is not folded into the checks above: the record named it without
    naming `ayghri/i-have-adhd`, so it was listed, it carried a line, and the
    record was still wrong about where it came from."""
    attributed, listed = _attributed(), _listed()
    disagree = {
        name: (attributed[name], listed[name])
        for name in set(attributed) & set(listed)
        if attributed[name] != listed[name]
    }

    assert not disagree, f"file and record name different upstreams (file, record): {disagree}"


def _noticed(notice: Path) -> dict[str, dict[str, str]]:
    """Upstream → the same four facts, as that upstream's section in `notice` states them.

    Sectioned on the `## <upstream>` heading and read down to the next one,
    rather than searched for the upstream's name anywhere in the file. The name
    is *also* in the section's own URL, so a whole-file search reports an
    upstream as noticed when its heading and link survive an edit that deleted
    the copyright line beneath them — which is the one line the section exists
    to carry. Proven by mutation: deleting `Copyright GitHub, Inc.` from
    `wfctl/agents/NOTICES.md` passed every check this file had.
    """
    return {name: fields for name, fields in _sections(notice) if fields is not None}


def _sections(notice: Path) -> list[tuple[str, dict[str, str] | None]]:
    """Every `## <upstream>` section in `notice`, in order, read or not.

    A section whose copyright line is missing yields `None` rather than being
    dropped. Filtering it here is what let a duplicate heading hide: the second
    `## github/spec-kit` carried a conflicting URL and no copyright, so the
    parser discarded it and the uniqueness check counted one heading where the
    document had two.

    That is the general rule, and it outlives this instance — **enumerate before
    filtering.** A claim the parser cannot read is not a claim the document did
    not make, and dropping it converts a malformed declaration into an absent
    one, which is the failure this whole file exists to prevent.
    """
    sections: list[tuple[str, dict[str, str] | None]] = []
    for heading, found in _section_fields(notice):
        holders, links = found["holder"], found["url"]
        fields = None if not holders else {
            "upstream": heading,
            "url": links[0] if links else "",
            "licence": found["licence"][0] if found["licence"] else "",
            "holder": _holder(holders[0]),
        }
        sections.append((heading, fields))
    return sections


# Every field a notice section can state, and the pattern that finds *all* of
# its claims — never the first. `re.search` collapses a repeated field the way
# `dict()` collapses a repeated key, and the two are the same defect wearing
# different clothes: a claim the document makes that nothing ever reads. Two
# `Copyright` lines in one section assigned it two holders with a green suite.
_SECTION_FIELDS = {
    "holder": re.compile(r"^ {4}(Copyright .+)$", re.M),
    "url": re.compile(r"<(https://\S+?)>"),
    # Per section rather than read off `LICENSE`, since one upstream is
    # Apache-2.0. A section with no line reads as an empty licence, which no
    # attribution line matches, so a missing line fails rather than defaulting.
    "licence": re.compile(r"^Licence: (\S+)$", re.M),
}


def _section_fields(notice: Path) -> list[tuple[str, dict[str, list[str]]]]:
    """Every section heading in `notice` → every claim it makes, per field."""
    out = []
    for section in re.split(r"^## ", notice.read_text(encoding="utf-8"), flags=re.M)[1:]:
        heading, _, body = section.partition("\n")
        out.append((heading.strip(), {f: p.findall(body) for f, p in _SECTION_FIELDS.items()}))
    return out


def _field_claims(notice: Path) -> list[tuple[str, str]]:
    """`<heading> <field>` → each value that section states for it, one per claim.

    Flattened into the same (key, value) shape the other sources use, so a field
    stated twice inside one section is a key claimed twice and fails the check
    that already exists. The alternative — a second check, for fields, beside
    the one for headings — is how this file arrived at four checks written one
    finding at a time.
    """
    return [
        (f"{heading} {field}", value)
        for heading, found in _section_fields(notice)
        for field, values in found.items()
        for value in values
    ]


def _declaration_sources() -> dict[str, list[tuple[str, object]]]:
    """Every list of claims this file later reads as a mapping.

    Each one is a place a declaration is collapsed with `dict()`, and `dict()`
    is last-write-wins: a key claimed twice keeps the later claim and the
    earlier is never read again. Five findings on this branch were that, in
    three of these four places, reported one place at a time. Enumerating the
    sources is what makes the fourth place fail without anyone noticing it was
    the fourth.

    Each source lists what its document *claims*, not what the parser could
    read — `_sections` yields a heading whose copyright line is missing, and
    `_template_claims` a section it could not bound. Filtering first is how the
    fifth finding arrived after the fourth was fixed: a duplicate heading with
    no copyright was discarded before it could be counted, so a check that had
    just been written against duplicates could not see one.

    The sixth arrived inside a section rather than across them: two `Copyright`
    lines, of which `re.search` read the first. So the sources include the
    fields as well as the headings, and the rule is stated without naming a
    collapsing function — **every claim the document makes is counted exactly
    once, or the document is wrong.** `dict()` keeping the last and `re.search`
    keeping the first are one defect: a claim nothing ever reads.
    """
    return {
        "vendor-upstream-skills tables": list(_rows()),
        f"{SPECIFY_NOTICES.name} template claims": list(_template_claims()),
        f"{NOTICES.parent.name}/{NOTICES.name} reference claims": list(_reference_claims()),
        f"{NOTICES.parent.name}/{NOTICES.name} sections": list(_sections(NOTICES)),
        f"{SPECIFY_NOTICES.name} sections": list(_sections(SPECIFY_NOTICES)),
        f"{NOTICES.parent.name}/{NOTICES.name} section fields": list(_field_claims(NOTICES)),
        f"{SPECIFY_NOTICES.name} section fields": list(_field_claims(SPECIFY_NOTICES)),
    }


def _licence_the_notices_carry() -> str:
    """The licence whose permission text both notice files reproduce.

    Read off `LICENSE`'s first line rather than pinned here, and load-bearing
    through `test_each_notice_carries_the_permission_text_it_claims_to`: the
    notices reproduce that file's block and nothing else, so it is the only
    licence anything in the wheel grants under. A line naming a different one
    names a licence no notice in its tree carries.

    It no longer sets every section's licence. Each section names its own on a
    `Licence:` line, because `threat-model` is Apache-2.0, and a section naming
    any other licence has to ship that licence's text beside the notice
    (`test_a_licence_other_than_wfctls_ships_its_text_beside_the_notice`).
    """
    return LICENSE.read_text(encoding="utf-8").splitlines()[0].removesuffix(" License")


def _permission_block() -> str:
    """`LICENSE`'s permission notice, indented as a notice file quotes it."""
    body = LICENSE.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(body) if line.startswith("Permission is hereby"))
    return "\n".join(("    " + line).rstrip() for line in body[start:]).rstrip()



def test_the_specify_notice_and_the_record_name_the_same_upstream() -> None:
    """`test_the_file_and_the_record_name_the_same_upstream` one tree over.

    The two set checks above compare paths, so a template row reassigned to a
    different upstream stayed in both and neither fired — the record and the
    shipped notice disagreed about whose copyright a file carries, silently.
    That is the failure the skills' equivalent exists for, and the templates are
    the population where it matters most: the notice is their only declaration.
    """
    listed, noticed = _listed_templates(), _noticed_templates()
    disagree = {
        path: (noticed[path], listed[path])
        for path in set(listed) & set(noticed)
        if noticed[path] != listed[path]
    }

    assert not disagree, f"notice and record name different upstreams (notice, record): {disagree}"




def test_no_declaration_claims_the_same_key_twice() -> None:
    """Nothing here may say two things about one file and have the first ignored.

    Every declaration in this change becomes a mapping, and a mapping keeps the
    later of two claims silently. That produced four findings — a template under
    two notice sections, a file listed twice in the record, a duplicated
    `## <upstream>` heading — each reported separately, each looking like its
    own oversight. They are one failure mode: *last write wins, silently*.

    So the check is over the enumerated sources rather than over the instance
    someone found. A fifth place that collapses a list into a dict is a fifth
    entry in `_declaration_sources`, and it fails from the day it is added
    instead of the day a reviewer happens to aim at it."""
    duplicated = {}
    for source, claims in _declaration_sources().items():
        seen: dict[str, list[object]] = {}
        for key, value in claims:
            seen.setdefault(key, []).append(value)
        repeated = {key: len(values) for key, values in seen.items() if len(values) > 1}
        if repeated:
            duplicated[source] = repeated

    assert not duplicated, f"claimed more than once (source → key → times): {duplicated}"


def test_every_attribution_line_agrees_with_its_notice_entry() -> None:
    """The line and the notice state the same four facts; they have to match on
    all four, not on whichever one a check was written for.

    This replaces a check per field, and the reason is three findings of one
    shape on this branch. `_LINE` required an upstream, a URL, a licence and a
    holder; the parser kept one of them, so a file could name the right
    repository at the wrong link, under the wrong licence, owned by the wrong
    person, and stay green until someone wrote a fourth check. Comparing the
    declarations whole means a field added to `_LINE` is compared the day it is
    added — the failure mode was never the individual field, it was that
    verifying one required remembering to."""
    noticed = {NOTICES: _noticed(NOTICES), SPECIFY_NOTICES: _noticed(SPECIFY_NOTICES)}
    disagree = {}
    for name, declared in _declared().items():
        entries = noticed[SPECIFY_NOTICES if name.startswith("specify/") else NOTICES]
        entry = entries.get(declared["upstream"])
        if entry is None:
            continue   # `…has_its_copyright_in_the_same_tree` owns the absent case
        differing = {k: (v, entry[k]) for k, v in declared.items() if v != entry[k]}
        if differing:
            disagree[name] = differing

    assert not disagree, f"file and notice disagree (file, notice): {disagree}"


def test_every_upstream_named_in_a_file_has_its_copyright_in_the_same_tree() -> None:
    """The line names a licence; `NOTICES.md` is the licence.

    `MANIFEST.in` grafts `wfctl/agents` and `wfctl/specify` as two separate
    trees, so each carries its own notice and the text travels in the wheel with
    the files it covers — the thing a root-level notice does not do (#213).
    Checked per tree rather than against both texts joined: `github/spec-kit` is
    named in each, and a union would let one tree ship derived files whose
    licence is only in the other."""
    noticed = {NOTICES: _noticed(NOTICES), SPECIFY_NOTICES: _noticed(SPECIFY_NOTICES)}
    missing = sorted(
        f"{name} → {repo}"
        for name, repo in _attributed().items()
        if repo not in noticed[SPECIFY_NOTICES if name.startswith("specify/") else NOTICES]
    )

    assert not missing, f"attributed upstreams with no copyright line in their tree's NOTICES.md: {missing}"


def test_each_notice_carries_the_permission_text_it_claims_to() -> None:
    """MIT asks for the permission notice and not only the copyright line, and
    both files say in their own prose that they reproduce it byte-for-byte from
    `LICENSE`. Nothing held them to that: a notice could lose the whole block
    and every other check here still passed. Compared against `LICENSE` rather
    than against a copy pinned here, because generating it from `LICENSE` is
    what the record requires — #213's hand-typed draft corrupted the warranty
    sentence, and a notice that is subtly wrong looks discharged."""
    permission = _permission_block()
    missing = sorted(
        notice.name for notice in (NOTICES, SPECIFY_NOTICES)
        if permission not in notice.read_text(encoding="utf-8")
    )

    assert not missing, f"notice files not carrying LICENSE's permission text verbatim: {missing}"


def test_every_template_the_record_lists_is_named_in_the_specify_notice() -> None:
    """The templates' stand-in for an attribution line, checked in the direction
    a rename breaks: the record still lists the file, and the notice that is the
    only thing shipping its provenance no longer names it."""
    missing = sorted(set(_listed_templates()) - set(_noticed_templates()))

    assert not missing, (
        f"listed in vendor-upstream-skills but not named in {SPECIFY_NOTICES.name}: {missing}"
    )


def test_the_specify_notice_names_no_template_the_record_does_not_list() -> None:
    """The other direction, which is where this tree differs from the skills: a
    template has no line of its own to drop, so a file that stops being derived
    leaves the notice as the only place still claiming GitHub owns it."""
    unlisted = sorted(set(_noticed_templates()) - set(_listed_templates()))

    assert not unlisted, (
        f"named in {SPECIFY_NOTICES.name} but vendor-upstream-skills does not list them: {unlisted}"
    )


def test_every_template_the_record_lists_is_a_file_that_ships() -> None:
    """The templates are one of two populations whose declarations are both
    documents, and the `/security-review` prompt's own test checks the other.
    A skill or a script that is deleted or renamed drops out of
    `_attributed()` and the record's row fails immediately; a template has no
    line of its own to lose, so the record and the shipped notice would go on
    asserting GitHub's copyright over a path that is no longer in the tree, with
    every other check here green."""
    missing = sorted(p for p in _listed_templates() if not (SPECIFY_ROOT.parent / p).exists())


    assert not missing, f"listed in vendor-upstream-skills but not in the tree: {missing}"


def test_every_reference_the_record_lists_ships_with_no_line_and_is_noticed() -> None:
    """The `/security-review` prompt's three declarations, held together the way
    the templates' are, in one test because the population is one file.

    The file has to ship, since a reference has no line of its own to lose and
    a deleted one would leave the record and the notice crediting nothing. It
    has to carry no line, because a line appended to it would become part of
    the reviewer's prompt, and the record says that is why the notice credits
    it instead. And its path has to sit under its upstream's section in the
    notice, which is the only declaration that reaches an installed project.

    That section also has to carry its copyright line. Nothing names this
    upstream in an attribution line, so the check that every attributed
    upstream has a copyright in its tree never visits it, and the path claim
    still parses from a section with no copyright line. Without this check,
    deleting `Copyright (c) 2025 Anthropic` left every test green.

    An empty listing fails rather than passing on nothing. If the row is
    missing, or `_ROW` stops matching it, the checks below have no file to look
    at, so they would pass even with the declarations gone.
    """
    listed, noticed = _listed_references(), dict(_reference_claims())
    copyrighted = _noticed(NOTICES)
    assert listed, f"vendor-upstream-skills lists nothing under {_REFERENCE_ROW}"

    wfctl_root = SPECIFY_ROOT.parent
    absent = sorted(p for p in listed if not (wfctl_root / p).exists())
    lined = sorted(
        p for p in set(listed) - set(absent)
        if any(_LINE.match(line) for line in (wfctl_root / p).read_text(encoding="utf-8").splitlines())
    )
    unnoticed = {p: (noticed.get(p), upstream) for p, upstream in listed.items() if noticed.get(p) != upstream}
    unlisted = sorted(set(noticed) - set(listed))
    uncopyrighted = sorted(p for p, upstream in listed.items() if upstream not in copyrighted)

    assert not absent, f"listed in vendor-upstream-skills but not in the tree: {absent}"
    assert not lined, f"credited by {NOTICES.name}, so they carry no attribution line: {lined}"
    assert not unnoticed, f"not named under their upstream in {NOTICES.name} (notice, record): {unnoticed}"
    assert not unlisted, f"named in {NOTICES.name} but vendor-upstream-skills does not list them: {unlisted}"
    assert not uncopyrighted, f"their upstream's {NOTICES.name} section has no copyright line: {uncopyrighted}"


def test_both_notices_sit_where_install_skills_will_carry_them() -> None:
    """MIT asks for the permission notice, and a footer is not one — so it has to
    reach the repository the files are installed into, not only the wheel.

    `wfctl/agents/NOTICES.md` sat at the top of its tree and reached neither.
    #213 accepted that on the grounds that every skill carries its own line, and
    this branch repeated the argument before a reviewer pointed out what both
    notice files say in their own prose: the line is a *copyright* notice, and
    MIT requires the permission notice as well. A project that installed the
    skills received fifteen derived files and no permission text.

    Both notices now sit inside a mirrored directory. The install targets are
    asserted, not just the paths: a notice one level up would still ship in the
    wheel, still pass every other check here, and arrive nowhere."""
    for notice, stale, target in (
        (NOTICES, SKILLS_ROOT.parent / "NOTICES.md", ("agents/skills", ".agents/skills")),
        (SPECIFY_NOTICES, SPECIFY_ROOT / "NOTICES.md", ("specify/templates", ".specify/templates")),
    ):
        assert notice.exists(), f"{notice} is missing"
        assert not stale.exists(), (
            f"{stale} ships in the wheel and reaches no project; install-skills mirrors "
            f"{target[0]} and nothing above it"
        )
        assert target in cli._BASE_TARGETS + cli._RUNTIME_TARGETS, (
            f"{notice.name}'s placement depends on {target[0]} being mirrored whole"
        )


def test_a_licence_other_than_wfctls_ships_its_text_beside_the_notice() -> None:
    """The twin of `test_each_notice_carries_the_permission_text_it_claims_to`,
    for a licence that isn't `LICENSE`'s.

    The MIT block is reproduced inside the notice, and that test holds it to
    `LICENSE`. Apache-2.0 asks for a copy of the whole licence (section 4(a)),
    which is too long to quote inline, so it ships as `LICENSE-Apache-2.0`
    beside the notice. Without this, a section could name Apache-2.0 with the
    file missing or holding some other text, and the attribution checks would
    stay green, since they only compare the line against the section.
    """
    ours = _licence_the_notices_carry()
    problems = {}
    for notice in (NOTICES, SPECIFY_NOTICES):
        for heading, found in _section_fields(notice):
            for licence in found["licence"]:
                if licence == ours:
                    continue
                text_file = notice.parent / f"LICENSE-{licence}"
                if not text_file.exists():
                    problems[heading] = f"{text_file.name} is missing"
                elif licence == "Apache-2.0" and not re.search(
                    r"Apache License\s+Version 2\.0", text_file.read_text(encoding="utf-8")
                ):
                    problems[heading] = f"{text_file.name} isn't the Apache License 2.0"
                elif text_file.name not in notice.read_text(encoding="utf-8"):
                    problems[heading] = f"{notice.name} doesn't name {text_file.name}"

    assert not problems, f"notice sections whose licence text doesn't ship: {problems}"


def test_the_skills_notice_lists_the_skills_the_record_does() -> None:
    """The notice ships and the record doesn't, so a skill dropped from one and
    left in the other credits a file nobody receives, or omits one they do."""
    noticed = set()
    for section in NOTICES.read_text(encoding="utf-8").split("\n## ")[1:]:
        upstream, _, body = section.partition("\n")
        for name in re.findall(r"`([a-z0-9-]+)`", body.split("Licence:")[0]):
            noticed.add((name, upstream.strip()))
    listed = {(name, upstream) for name, upstream in _listed().items() if "/" not in name}

    assert noticed == listed
