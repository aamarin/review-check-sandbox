"""Tests for threat codes and the markers that match them on a record's drawing (#947).

A record's threat model lists start each item with a code such as `(I1)`, and
its SVG drawing puts a marker with the same code on the flow the item targets.
`wfctl doctor` warns about a proposed record whose codes and markers don't
match, and `wfctl arch accept` refuses one. The cases are named after
`test-plan.md` in the feature's spec folder.

Message wording is typed here rather than read from the module, because the
wording is the contract (`contracts/doctor-and-accept.md`).
"""
from __future__ import annotations

import re
from importlib.resources import files
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.conftest import repo_of
from wfctl.arch import _drawing
from wfctl.arch import _records as _arch
from wfctl.arch import _threat_codes
from wfctl.cli import app

runner = CliRunner()

_SVG_HEAD = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 100">'
_PROPOSED_LOG = "- 2026-03-14  proposed    — x"
_LINK = "![the flow](drawings/a-data-flow.svg)\n"


def svg_text(*markers: str, plain: tuple[str, ...] = (), extra: str = "") -> str:
    """An SVG with one marker `<text>` per entry in `markers`, carrying the
    `threat-code` class, then one unclassed `<text>` per entry in `plain`."""
    texts = "".join(f'<text x="10" y="20" class="threat-code">{m}</text>' for m in markers)
    texts += "".join(f'<text x="10" y="20">{label}</text>' for label in plain)
    return f"{_SVG_HEAD}{extra}{texts}</svg>\n"


def write_svg(
    root: Path,
    *markers: str,
    plain: tuple[str, ...] = (),
    name: str = "a-data-flow.svg",
    extra: str = "",
) -> Path:
    path = root / "drawings" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(svg_text(*markers, plain=plain, extra=extra))
    return path


def item(code: str) -> str:
    """A list item's text after its number, coded `code`, or uncoded for ""."""
    prefix = f"({code}) " if code else ""
    return f"{prefix}A form the control reads: `form {code or 'x'}`"


def threat_model(
    catch: tuple[str, ...] = (),
    accepts: tuple[str, ...] = (),
    let: tuple[str, ...] = (),
    *,
    heading: str = "## Threat model",
    bullet: bool = False,
) -> str:
    """A `## Threat model` section with the three lists, each item numbered."""

    def part(title: str, items: tuple[str, ...]) -> str:
        lines = "".join(
            f"{'-' if bullet else f'{n}.'} {text}\n" for n, text in enumerate(items, 1)
        )
        return f"### {title}\n\n{lines}\n"

    return (
        f"{heading}\n\n### Defends against\n\nAn agent that runs the form by mistake.\n\n"
        + part("Must keep catching", catch)
        + part("Accepts", accepts)
        + part("Must let through", let)
    )


def write_record(
    root: Path,
    tm: str = "",
    *,
    slug: str = "a",
    status: str = "proposed",
    diagram: str = "data-flow",
    boundary: str = _LINK,
    log: str = _PROPOSED_LOG,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{slug}.md"
    path.write_text(
        f"---\nstatus: {status}\ndiagram: {diagram}\n---\n\n# {slug}\n\n"
        f"## Decision\n\nThe tool reads the form.\n\n{tm}"
        f"## Boundary\n\n{boundary}\n## Log\n\n{log}\n"
    )
    return path


def is_marker_message(message: str) -> bool:
    return message.startswith(("threat model", "drawing marker"))


def marker_warnings(root: Path) -> list[str]:
    return [
        f.message for f in _arch.validate(_arch.load_records(root))
        if is_marker_message(f.message)
    ]


def marker_blockers(path: Path) -> list[str]:
    return [b for b in _arch.accept_blockers(_arch.parse_record(path)) if is_marker_message(b)]


# --- a mismatch warns (C1, C2, C3, C10) ----------------------------------------


def test_a_marker_with_no_item_warns_naming_the_marker(tmp_path: Path) -> None:
    """C1. A marker with no item sends the reader to a list item that isn't
    there, so they can't tell what threat the flow faces."""
    write_svg(tmp_path, "I1", "I2")
    write_record(tmp_path, threat_model(catch=(item("I1"),)))

    assert marker_warnings(tmp_path) == ["drawing marker 'I2' has no item in the threat model"]


def test_an_item_with_no_marker_warns_naming_the_item(tmp_path: Path) -> None:
    """C2. An item with no marker leaves its flow looking unchecked."""
    write_svg(tmp_path, "T1")
    write_record(tmp_path, threat_model(catch=(item("I1"),), accepts=(item("T1"),)))

    assert marker_warnings(tmp_path) == ["threat model item 'I1' has no marker on the drawing"]


def test_a_record_whose_codes_all_match_gets_no_marker_warning(tmp_path: Path) -> None:
    """C3."""
    write_svg(tmp_path, "I1", "T1", "L1")
    write_record(
        tmp_path,
        threat_model(catch=(item("I1"),), accepts=(item("T1"),), let=(item("L1"),)),
    )

    assert marker_warnings(tmp_path) == []


def test_a_code_drawn_on_two_flows_counts_once(tmp_path: Path) -> None:
    """C10. A threat that targets two flows gets a marker on each, which is
    one marker for the comparison. Counting each one would warn twice about a
    single missing item."""
    write_svg(tmp_path, "I1", "I1", "T1", "T1")
    write_record(tmp_path, threat_model(catch=(item("T1"),)))

    assert marker_warnings(tmp_path) == ["drawing marker 'I1' has no item in the threat model"]


# --- what counts as an item, a code, and a marker (C7, C8) ----------------------


def test_a_coded_item_inside_a_fenced_example_is_not_counted(tmp_path: Path) -> None:
    """C7. `threat-model.md` quotes coded items inside fences, and a record
    that copies the example would otherwise satisfy the check with it."""
    write_svg(tmp_path, plain=("a word label",))
    tm = threat_model(catch=(item(""),)).replace(
        "### Accepts", "```markdown\n1. (I1) An example: `x`\n```\n\n### Accepts"
    )
    write_record(tmp_path, tm)

    assert marker_warnings(tmp_path) == ["threat model items have no codes"]


def test_a_heading_inside_a_comment_does_not_end_the_threat_model(tmp_path: Path) -> None:
    """#959. GitHub hides the comment, so the reader sees one section with one
    item. The check read `# draft note` as a heading, stopped there, and warned
    that the drawing's `I1` marker had no item, pointing at the drawing rather
    than the comment."""
    write_svg(tmp_path, "I1")
    tm = threat_model(catch=(item("I1"),)).replace(
        "### Must keep catching", "<!--\n# draft note\n-->\n### Must keep catching"
    )
    write_record(tmp_path, tm)

    assert marker_warnings(tmp_path) == []


def test_a_heading_inside_a_script_block_still_warns_as_main_does(tmp_path: Path) -> None:
    """#975, then security run 010. GitHub strips a `<script>` block, so the
    reader sees one section with one item, and the walk reads it that way.
    `main`'s reading takes `## draft` inside it as the end of the section and
    warns that `I1` has no item. The checks report what either reading finds,
    so that warning stays: hiding it means trusting the walk over `main`, and
    run 010 found records where the walk drifts and `main` is right."""
    write_svg(tmp_path, "I1")
    tm = threat_model(catch=(item("I1"),)).replace(
        "### Must keep catching", "<script>\n## draft\n</script>\n### Must keep catching"
    )
    write_record(tmp_path, tm)

    assert marker_warnings(tmp_path) == ["drawing marker 'I1' has no item in the threat model"]


def test_the_items_main_read_are_read_when_the_walk_hides_them_below_the_heading() -> None:
    """Security run 008 on #975, s1 and s2. The walk found the heading, but a
    fence inside a `<div>` block left a `<pre>` opening a block GitHub reads
    as raw HTML, and every list below it went with it. `main` read three
    items there and refused the accept for their missing markers, while the
    head read none and let it through."""
    body = (
        "---\nstatus: proposed\n---\n\n# T\n\n## Threat model\n\n"
        "<div>\n```\n\n<div>\n```\n<pre>\n\n"
        "### Must keep catching\n\n1. (S1) a\n2. (S2) b\n\n### Accepts\n\n1. (I1) c\n"
    )

    assert ["S1", "S2", "I1"] in [
        [i.code for i in r] for _, r in _threat_codes.readings(body)
    ]


_HIDDEN_PRE = "<div>\n```\n\n<div>\n```\n<pre>\n\n"


@pytest.mark.parametrize(
    ("lists", "expected"),
    [
        (
            _HIDDEN_PRE + "1. a\n\n<script>\n## x\n</script>\n\n### Accepts\n\n1. (I1) b\n",
            [(_threat_codes.CATCH, ""), (_threat_codes.ACCEPTS, "I1")],
        ),
        (
            _HIDDEN_PRE + "1. a\n\n<script>\n## x\n</script>\n\n"
            "### Accepts\n\n1. (I1) b\n2. (I2) c\n",
            [(_threat_codes.CATCH, ""), (_threat_codes.ACCEPTS, "I1"),
             (_threat_codes.ACCEPTS, "I2")],
        ),
        (
            "<script>\n1. (S1) a\n```\n</script>\n\n1. (I1) b\n",
            [(_threat_codes.CATCH, "S1"), (_threat_codes.CATCH, "I1")],
        ),
        (
            _HIDDEN_PRE + "1. (S2) a\n```\n</pre>\n\n1. (S1) b\n",
            [(_threat_codes.CATCH, "S2"), (_threat_codes.CATCH, "S1")],
        ),
    ],
    ids=["s1-tie", "walk-reads-more", "s4-script", "s3-pre"],
)
def test_the_items_either_reading_finds_are_all_read(
    lists: str, expected: list[tuple[str, str]]
) -> None:
    """Security run 009 on #975, s1 to s4. The item reader kept whichever
    reading found more items, but the walk and `main`'s reading each lose
    different lines, so one item from each made a tie the walk won. `main`
    read the item the head dropped and refused the accept for it, while the
    head let the record through. Each case here has one reading find items
    the other misses, the second one with the walk finding more."""
    body = (
        "---\nstatus: proposed\n---\n\n# T\n\n## Threat model\n\n"
        "### Must keep catching\n\n" + lists
    )

    read = {(i.heading, i.code) for _, r in _threat_codes.readings(body) for i in r}
    assert set(expected) <= read


@pytest.mark.parametrize(
    ("tail", "warning"),
    [
        (
            "### Must let through\n\n</pre>\n\n1. (S1) foo\n",
            "threat model item 'S1' is under 'Must let through', which takes L codes only",
        ),
        (
            "```\n</pre>\n1. (S1) foo\n```\n",
            "drawing marker 'S1' has no item in the threat model",
        ),
    ],
    ids=["heading-the-walk-hides", "item-in-a-code-block"],
)
def test_the_checks_report_what_main_reports_when_the_walk_drifts(
    tmp_path: Path, tail: str, warning: str
) -> None:
    """Security run 010 on #975, s1 to s3. Merging the two readings' items
    let the walk's extra item, or its heading for a shared item, clear a
    problem `main` reports. Below a `<pre>` the walk opens where GitHub opens
    none, the walk files `S1` under the wrong list, or reads it out of a code
    block. `main` refused both records for naming no threat and for the
    warning here, and the head let both through."""
    write_svg(tmp_path, "S1")
    drawing = _drawing.read_svg("drawings/a-data-flow.svg", tmp_path)
    body = (
        "---\nstatus: proposed\n---\n\n# T\n\n## Threat model\n\n"
        "### Must keep catching\n\n" + _HIDDEN_PRE + tail
    )

    assert warning in [p.problem for p in _threat_codes.problems(body, lambda comments_only: [drawing], proposed=True)]
    assert _threat_codes.names_no_threat(body) is not None


_DRIFTED_LISTS = (
    "## Threat model\n\n### Defends against\n\nx\n\n### Must keep catching\n\n1. (S1) foo\n\n"
    + _HIDDEN_PRE + "```\n</pre>\n```\n\n"
)


def test_the_threat_checks_read_the_drawing_main_reads_past_a_decoy_boundary(
    tmp_path: Path,
) -> None:
    """Security run 012 on #975, s1. The threat model checks read the lists
    both ways but took the drawing from the walk alone. Where the walk
    drifts, it skips the `## Boundary` GitHub shows and finds a second one
    GitHub shows as code, so the head checked a decoy drawing whose markers
    all match. `main` read the real drawing and refused the accept for its
    `S2` marker, which no item names."""
    write_svg(tmp_path, "S1", "S2")
    write_svg(tmp_path, "S1", name="b-data-flow.svg")
    path = tmp_path / "a.md"
    path.write_text(
        "---\nstatus: proposed\ndiagram: data-flow\n---\n\n# a\n\n"
        f"## Log\n\n{_PROPOSED_LOG}\n\n## Decision\n\nThe tool reads the form.\n\n"
        + _DRIFTED_LISTS
        + f"## Boundary\n\n{_LINK}\n## Notes\n\nn\n\n"
        "```\n\n## Boundary\n\n![b](drawings/b-data-flow.svg)\n\n```\n"
    )

    assert "drawing marker 'S2' has no item in the threat model" in marker_warnings(tmp_path)
    assert any(b.startswith("drawing marker 'S2' has no item") for b in marker_blockers(path))


def test_the_threat_checks_read_the_drawing_main_reads_past_a_decoy_definition(
    tmp_path: Path,
) -> None:
    """Security run 013 on #975, s2. Reading the `## Boundary` section both
    ways didn't reach a drawing linked by reference, since its definition was
    still looked up with the walk alone. Where the walk drifts, it hides the
    first `[d]:` definition, which GitHub uses, and takes a later one GitHub
    ignores, so both readings checked a decoy drawing. `main` read the real
    one and refused the accept for its `S2` marker."""
    write_svg(tmp_path, "S1", "S2")
    write_svg(tmp_path, "S1", name="b-data-flow.svg")
    path = tmp_path / "a.md"
    path.write_text(
        "---\nstatus: proposed\ndiagram: data-flow\n---\n\n# a\n\n"
        f"## Log\n\n{_PROPOSED_LOG}\n\n## Decision\n\nThe tool reads the form.\n\n"
        "## Threat model\n\n### Defends against\n\nx\n\n### Must keep catching\n\n1. (S1) foo\n\n"
        "## Boundary\n\n![the flow][d]\n\n## Notes\n\n" + _HIDDEN_PRE
        + "[d]: drawings/a-data-flow.svg\n\n</pre>\n\n[d]: drawings/b-data-flow.svg\n"
    )

    assert "drawing marker 'S2' has no item in the threat model" in marker_warnings(tmp_path)
    assert any(b.startswith("drawing marker 'S2' has no item") for b in marker_blockers(path))


def test_each_reading_of_the_lists_is_checked_against_its_own_drawing(tmp_path: Path) -> None:
    """Code run 003 on #975, c1 to c3. The checks compared both readings of
    the lists with both readings of the drawing. Here `main`'s reading ends
    the threat model at the `## x` inside the second `<script>` block and
    takes the decoy `## Boundary` inside the first one. Each reading agrees
    with its own drawing, and `main` reported nothing, but the walk's items
    against `main`'s drawing said `S2` had no marker, and `main`'s items
    against the walk's drawing said marker `S2` had no item."""
    write_svg(tmp_path, "S1", "S2")
    write_svg(tmp_path, "S1", name="b-data-flow.svg")
    path = tmp_path / "a.md"
    path.write_text(
        "---\nstatus: proposed\ndiagram: data-flow\n---\n\n# a\n\n"
        f"## Log\n\n{_PROPOSED_LOG}\n\n## Decision\n\nThe tool reads the form.\n\n"
        "<script>\n## Boundary\n\n![decoy](drawings/b-data-flow.svg)\n</script>\n\n"
        "## Threat model\n\n### Defends against\n\nx\n\n### Must keep catching\n\n1. (S1) foo\n\n"
        "<script>\n## x\n</script>\n\n### Accepts\n\n1. (S2) bar\n\n"
        f"## Boundary\n\n{_LINK}"
    )

    assert marker_warnings(tmp_path) == []
    assert marker_blockers(path) == []


@pytest.mark.parametrize(
    ("note", "definitions"),
    [
        ("  ~~~~\n", "[d]: drawings/a-data-flow.svg\n"),
        ("\n  [d]: drawings/b-data-flow.svg\n", "[d]: drawings/a-data-flow.svg\n"),
    ],
    ids=["fence-hides-the-definition", "decoy-definition"],
)
def test_a_reference_definition_is_read_below_the_frontmatter(
    tmp_path: Path, note: str, definitions: str
) -> None:
    """Code run 003 on #975, c1 to c3. The section lookups start below the
    frontmatter since #979, but the reference definitions were still read
    from the first line. A `~~~~` in a YAML block scalar opened a fence that
    hid the real `[d]:` definition, so `accept` refused for a definition the
    record has. A `[d]:` line in the YAML won over the real one, so the check
    compared the markers with a decoy drawing and passed a marker no item
    names."""
    write_svg(tmp_path, "S1", "S2")
    write_svg(tmp_path, "S1", name="b-data-flow.svg")
    path = tmp_path / "a.md"
    path.write_text(
        f"---\nstatus: proposed\ndiagram: data-flow\nnote: |\n{note}---\n\n# a\n\n"
        f"## Log\n\n{_PROPOSED_LOG}\n\n## Decision\n\nThe tool reads the form.\n\n"
        "## Threat model\n\n### Defends against\n\nx\n\n### Must keep catching\n\n1. (S1) foo\n\n"
        "## Boundary\n\n![the flow][d]\n\n" + definitions
    )
    blockers = _arch.accept_blockers(_arch.parse_record(path))

    assert not any("never defines" in b for b in blockers)
    assert any(b.startswith("drawing marker 'S2' has no item") for b in blockers)


def test_a_problem_two_items_share_is_reported_for_each_of_them(tmp_path: Path) -> None:
    """Security run 011 on #975, s3. Merging the two readings' problems
    dropped every repeat, so two uncoded items that each read as item 1 of
    a `Must keep catching` list got one warning where `main` gave two."""
    write_svg(tmp_path, "I1")
    drawing = _drawing.read_svg("drawings/a-data-flow.svg", tmp_path)
    body = (
        "---\nstatus: proposed\n---\n\n# T\n\n## Threat model\n\n"
        "### Must keep catching\n\n1. a\n\n### Must keep catching\n\n1. b\n\n"
        "### Accepts\n\n1. (I1) c\n"
    )

    found = [p.problem for p in _threat_codes.problems(body, lambda comments_only: [drawing], proposed=True)]
    assert found.count("threat model item 1 under 'Must keep catching' has no code") == 2


def test_a_threat_model_comment_in_the_frontmatter_is_not_the_section() -> None:
    """#979. A YAML comment `## Threat model` inside the frontmatter reads as
    the heading to a line scan, so a record with no threat model was checked
    as if it had one."""
    body = "---\nstatus: proposed\n## Threat model\n---\n\n# A\n\n## Decision\n\nx\n"

    assert not _threat_codes.has_threat_model(body)


@pytest.mark.parametrize("code", ["S1", "T1", "R1", "I1", "D1", "E1", "I10"])
def test_every_stride_letter_reads_as_a_code(tmp_path: Path, code: str) -> None:
    """C8. Each STRIDE letter is a code, and so is a two-digit counter."""
    write_svg(tmp_path, plain=("a word label",))
    write_record(tmp_path, threat_model(catch=(item(code),)))

    assert marker_warnings(tmp_path) == [f"threat model item '{code}' has no marker on the drawing"]


def test_an_l_code_reads_as_a_code(tmp_path: Path) -> None:
    write_svg(tmp_path, plain=("a word label",))
    write_record(tmp_path, threat_model(let=(item("L1"),)))

    assert marker_warnings(tmp_path) == ["threat model item 'L1' has no marker on the drawing"]


@pytest.mark.parametrize("written", ["X1", "I0", "I01", "I"])
def test_a_near_miss_in_parentheses_is_not_a_code(tmp_path: Path, written: str) -> None:
    """C8. A letter outside STRIDE and L, a zero counter, a leading zero, or a
    letter with no number isn't a code, so the item reads as uncoded."""
    write_svg(tmp_path, "I1")
    write_record(tmp_path, threat_model(catch=(item(written), item("I1"))))

    assert marker_warnings(tmp_path) == [
        "threat model item 1 under 'Must keep catching' has no code"
    ]


@pytest.mark.parametrize("written", ["X1", "I0", "I01"])
def test_a_near_miss_label_is_not_a_marker(tmp_path: Path, written: str) -> None:
    write_svg(tmp_path, "I1", plain=(written,))
    write_record(tmp_path, threat_model(catch=(item("I1"),)))

    assert marker_warnings(tmp_path) == []


def test_a_step_label_named_like_a_code_doesnt_stand_in_for_its_marker(tmp_path: Path) -> None:
    """C8. A drawing that names its steps `S1` and `S2` had them read as
    markers, so the step `S1` satisfied a spoofing item `(S1)` whose marker was
    never drawn, and nothing warned (#958 review)."""
    write_svg(tmp_path, plain=("S1", "S2"))
    write_record(tmp_path, threat_model(catch=(item("S1"),)))

    assert marker_warnings(tmp_path) == ["threat model item 'S1' has no marker on the drawing"]


@pytest.mark.parametrize("written", ["I01", "I1 token"])
def test_a_marker_whose_text_isnt_a_code_warns(tmp_path: Path, written: str) -> None:
    """C8. The class says the author meant a marker, so a mistyped code is
    reported rather than read as an ordinary label."""
    write_svg(tmp_path, "I1", written)
    write_record(tmp_path, threat_model(catch=(item("I1"),)))

    assert marker_warnings(tmp_path) == [
        f"drawing marker '{written}' has no item in the threat model"
    ]


def test_a_marker_with_other_classes_beside_threat_code_still_counts(tmp_path: Path) -> None:
    write_svg(tmp_path, extra='<text x="10" y="20" class="bold threat-code">I1</text>')
    write_record(tmp_path, threat_model(catch=(item("I1"),)))

    assert marker_warnings(tmp_path) == []


@pytest.mark.parametrize("cls", ["threat-code-alt", "threat-caught"])
def test_a_label_without_the_threat_code_class_is_not_a_marker(tmp_path: Path, cls: str) -> None:
    """C8. Only the exact class counts, so a near name or a response's color
    class on the text leaves the item unmarked, and the author is told."""
    write_svg(tmp_path, extra=f'<text x="10" y="20" class="{cls}">I1</text>')
    write_record(tmp_path, threat_model(catch=(item("I1"),)))

    assert marker_warnings(tmp_path) == ["threat model item 'I1' has no marker on the drawing"]


def test_the_marker_class_the_check_reads_is_the_one_the_drawing_guide_teaches() -> None:
    """The check and the guide have to name the same class, or every marker
    drawn from the guide reads as an ordinary label."""
    guide = files("wfctl") / "agents/skills/design-levels/references/drawing-style.md"

    assert f'class="{_drawing.MARKER_CLASS}">I1</text>' in guide.read_text()


def test_a_label_holding_a_code_and_other_words_is_not_a_marker(tmp_path: Path) -> None:
    """C8. FR-009: a marker's whole text is the code."""
    write_svg(tmp_path, plain=("I1 token",))
    write_record(tmp_path, threat_model(catch=(item("I1"),)))

    assert marker_warnings(tmp_path) == ["threat model item 'I1' has no marker on the drawing"]


@pytest.mark.parametrize(
    "heading, catch",
    [
        ("## Threat Model", "### Must Keep Catching"),
        ("## Threat model for the token", "### Must keep catching"),
    ],
)
def test_a_heading_in_another_case_or_with_words_after_it_is_read(
    tmp_path: Path, heading: str, catch: str
) -> None:
    """C8. A record with no section is quiet, so a case-sensitive match would
    turn the check off for `## Threat Model` with nothing printed."""
    write_svg(tmp_path, plain=("a word label",))
    tm = threat_model(catch=(item("I1"),), heading=heading).replace(
        "### Must keep catching", catch
    )
    write_record(tmp_path, tm)

    assert marker_warnings(tmp_path) == ["threat model item 'I1' has no marker on the drawing"]


@pytest.mark.parametrize(
    "heading", ["Threat model\n============", "### Threat model"],
    ids=["setext", "level-3"],
)
def test_a_setext_or_level_3_threat_model_is_not_read(tmp_path: Path, heading: str) -> None:
    """C8. The security reviewers' `git grep` doesn't find these forms either,
    so the check and the reviewers agree on which records have a threat model
    (research R-003)."""
    write_svg(tmp_path, plain=("a word label",))
    write_record(tmp_path, threat_model(catch=(item("I1"),), heading=heading))

    assert marker_warnings(tmp_path) == []


# --- the list rules (C21, C22, C23, C26, C27) ----------------------------------


def test_a_code_in_the_wrong_list_warns_naming_the_code_and_the_list(tmp_path: Path) -> None:
    """C21. An `L` code marks ordinary work, so one among the threats, or a
    STRIDE code among the work, sends the reader to the wrong kind of item."""
    write_svg(tmp_path, "L1", "I1")
    write_record(tmp_path, threat_model(catch=(item("L1"),), let=(item("I1"),)))

    assert marker_warnings(tmp_path) == [
        "threat model item 'L1' is under 'Must keep catching', but L codes go under "
        "'Must let through'",
        "threat model item 'I1' is under 'Must let through', which takes L codes only",
    ]


def test_a_marker_drawn_in_the_wrong_shape_gets_no_warning(tmp_path: Path) -> None:
    """C22. FR-019: the shape and the code are separate elements, so pairing
    them means guessing from their positions, and a wrong guess warns on a
    correct drawing."""
    write_svg(
        tmp_path, "I1",
        extra='<rect x="0" y="9" width="22" height="22" class="threat-let-through"/>',
    )
    write_record(tmp_path, threat_model(catch=(item("I1"),)))

    assert marker_warnings(tmp_path) == []


def test_two_items_with_one_code_warn_once_naming_the_code(tmp_path: Path) -> None:
    """C23. A marker with a repeated code could point at either item."""
    write_svg(tmp_path, "I1")
    write_record(tmp_path, threat_model(catch=(item("I1"),), accepts=(item("I1"),)))

    assert marker_warnings(tmp_path) == ["threat model code 'I1' is on 2 items"]


def test_an_uncoded_item_among_coded_ones_warns_naming_its_list_and_number(
    tmp_path: Path,
) -> None:
    """C26. Once a record uses codes, an item without one has no marker and
    nothing else reports it. A numbered line nested inside an item is part of
    that item, so it adds nothing."""
    write_svg(tmp_path, "I1", "T1")
    nested = item("I1") + "\n\n   1. a step inside the item\n"
    write_record(tmp_path, threat_model(catch=(nested, item("T1")), accepts=(item(""),)))

    assert marker_warnings(tmp_path) == ["threat model item 1 under 'Accepts' has no code"]


def _indented(tm: str, spaces: int) -> str:
    """`tm` with every list item indented by `spaces`, which Markdown still
    reads as a top-level item when it's 1 - 3 spaces."""
    return re.sub(r"^(?=\d+\. |- )", " " * spaces, tm, flags=re.M)


def test_an_indented_list_with_no_codes_still_warns(tmp_path: Path) -> None:
    """Items indented one space read as no items at all, so a proposed record
    got past "items have no codes" by indenting its lists (#947 code review)."""
    write_svg(tmp_path, plain=("a word label",))
    write_record(tmp_path, _indented(threat_model(catch=(item(""),), accepts=(item(""),)), 1))

    assert marker_warnings(tmp_path) == ["threat model items have no codes"]


def test_an_indented_coded_item_matches_its_marker(tmp_path: Path) -> None:
    """An indented `(I1)` item was missed, so its marker was reported as
    having no item and the author was sent to fix a drawing that was right."""
    write_svg(tmp_path, "I1", "T1")
    write_record(
        tmp_path, _indented(threat_model(catch=(item("I1"),), accepts=(item("T1"),)), 3)
    )

    assert marker_warnings(tmp_path) == []


def test_an_indented_list_keeps_its_nested_steps_inside_the_item(tmp_path: Path) -> None:
    """A step nested under an indented item is indented further, so it stays
    part of that item rather than counting as an uncoded second item. Four
    spaces is past `_ITEM`'s 0 - 3, so this pins the indent limit; the nested
    step in the flush list above pins the text-column rule."""
    write_svg(tmp_path, "I1")
    nested = item("I1") + "\n\n    1. a step inside the item\n"
    write_record(tmp_path, _indented(threat_model(catch=(nested,)), 1))

    assert marker_warnings(tmp_path) == []


@pytest.mark.parametrize(
    "first, second", [(" 1.", "2."), ("1.", " 2."), ("  1.", "   2.")],
    ids=["indented-then-flush", "flush-then-indented", "two-then-three"],
)
def test_items_at_different_indents_in_one_list_are_all_read(
    tmp_path: Path, first: str, second: str
) -> None:
    """Markdown reads items indented 0 - 3 spaces as one list, whatever each
    one's indent. Fixing the indent at the first item's skipped a second item
    at another indent, so an uncoded one escaped "has no code" (#947
    security review, round 2)."""
    write_svg(tmp_path, "I1")
    section = (
        "## Threat model\n\n### Must keep catching\n\n"
        f"{first} {item('I1')}\n{second} {item('')}\n\n"
    )
    write_record(tmp_path, section)

    assert marker_warnings(tmp_path) == [
        "threat model item 2 under 'Must keep catching' has no code"
    ]


def test_an_indented_item_after_a_paragraph_starts_a_new_item(tmp_path: Path) -> None:
    """A paragraph at the margin ends the list, so an item indented 2 spaces
    after it is a new item, not a step nested in the item above. Read as
    nested, an uncoded one escaped "has no code" (#947 code review, round 2)."""
    write_svg(tmp_path, "I1")
    section = (
        "## Threat model\n\n### Must keep catching\n\n"
        f"- {item('I1')}\n\nA paragraph between the two.\n\n  - {item('')}\n\n"
    )
    write_record(tmp_path, section)

    assert marker_warnings(tmp_path) == [
        "threat model item 2 under 'Must keep catching' has no code"
    ]


@pytest.mark.parametrize(
    "comment", ["<!-- separator -->", "<!--\n# draft note\n-->"], ids=["one-line", "multi-line"]
)
def test_an_indented_item_after_a_comment_starts_a_new_item(
    tmp_path: Path, comment: str
) -> None:
    """A comment at the margin ends the list, the same as a paragraph, so an
    item indented 2 spaces after it is a new item. Once #959 hid comments
    from the reader, the comment ended nothing, and an uncoded item below it
    read as nested and escaped "has no code" (CodeRabbit on PR #971)."""
    write_svg(tmp_path, "I1")
    section = (
        "## Threat model\n\n### Must keep catching\n\n"
        f"- {item('I1')}\n{comment}\n  - {item('')}\n\n"
    )
    write_record(tmp_path, section)

    assert marker_warnings(tmp_path) == [
        "threat model item 2 under 'Must keep catching' has no code"
    ]


def test_a_divider_line_under_a_list_heading_is_not_an_item(tmp_path: Path) -> None:
    """`- - -` and `* * *` are horizontal rules in Markdown, and were read as
    uncoded items (#947 code review, round 2)."""
    write_svg(tmp_path, "I1")
    section = (
        "## Threat model\n\n### Must keep catching\n\n"
        f"1. {item('I1')}\n\n- - -\n\n* * *\n\n"
    )
    write_record(tmp_path, section)

    assert marker_warnings(tmp_path) == []


def test_an_empty_item_is_still_counted(tmp_path: Path) -> None:
    """`2.` alone on its line is an empty list item. Skipping it hid it from
    "has no code" (#947 code review, round 2)."""
    write_svg(tmp_path, "I1")
    section = f"## Threat model\n\n### Must keep catching\n\n1. {item('I1')}\n2.\n\n"
    write_record(tmp_path, section)

    assert marker_warnings(tmp_path) == [
        "threat model item 2 under 'Must keep catching' has no code"
    ]


def _catching(lines: str) -> str:
    """A threat model whose `Must keep catching` list is `lines` verbatim."""
    return f"## Threat model\n\n### Must keep catching\n\n{lines}\n\n"


_SECOND_HAS_NO_CODE = ["threat model item 2 under 'Must keep catching' has no code"]


@pytest.mark.parametrize("gap", ["\n\n", "\n"], ids=["blank-around", "no-blank"])
def test_a_divider_line_ends_the_list_above_it(tmp_path: Path, gap: str) -> None:
    """A rule at the margin ends the list, as a paragraph there does. The
    reader skipped the rule without ending the list, so an uncoded item
    indented 2 spaces after it read as nested and escaped "has no code"
    (#947 code review, round 3)."""
    write_svg(tmp_path, "I1")
    write_record(tmp_path, _catching(f"- {item('I1')}{gap}- - -{gap}  - {item('')}"))

    assert marker_warnings(tmp_path) == _SECOND_HAS_NO_CODE


@pytest.mark.parametrize(
    "first, empty, third",
    [("1.", "2.", "  -"), ("-", "-", " -")],
    ids=["numbered", "bulleted"],
)
def test_an_item_after_an_empty_item_is_read(
    tmp_path: Path, first: str, empty: str, third: str
) -> None:
    """An empty item's text starts one column past its marker, as `2. ` would.
    The reader put it at the marker's end, so an item indented one column less
    than that read as nested in the empty one (#947 code review, round 3)."""
    write_svg(tmp_path, "I1")
    write_record(tmp_path, _catching(f"{first} {item('I1')}\n{empty}\n{third} {item('')}"))

    assert marker_warnings(tmp_path) == [
        "threat model item 2 under 'Must keep catching' has no code",
        "threat model item 3 under 'Must keep catching' has no code",
    ]


def test_a_tab_after_the_marker_counts_to_the_next_tab_stop(tmp_path: Path) -> None:
    """Markdown expands a tab to the next multiple of 4 columns, so the text of
    `-<tab>(I1)` starts at column 4. Read as one column, an uncoded item
    indented 2 spaces under it read as nested (#947 security review, round 3)."""
    write_svg(tmp_path, "I1")
    write_record(tmp_path, _catching(f"-\t{item('I1')}\n\n  - {item('')}"))

    assert marker_warnings(tmp_path) == _SECOND_HAS_NO_CODE


def test_a_dash_under_a_paragraph_is_an_underline_not_an_item(tmp_path: Path) -> None:
    """A lone `-` under a paragraph line turns that line into a heading in
    Markdown. Counted as an empty item, it got a false "has no code" (#947
    security review, round 3)."""
    write_svg(tmp_path, "I1")
    write_record(tmp_path, _catching(f"An introduction to the list.\n-\n\n1. {item('I1')}"))

    assert marker_warnings(tmp_path) == []


@pytest.mark.parametrize(
    "block",
    ["#### A note", "> A quote", "```\na fenced example\n```", "<div>a block</div>\n"],
    ids=["heading", "quote", "fence", "html"],
)
def test_a_block_at_the_margin_ends_the_list_without_a_blank_line(
    tmp_path: Path, block: str
) -> None:
    """A heading, quote, fence, or HTML block can follow an item's text with no
    blank line, and still end the list. The reader ended a list only after a
    blank line, so an uncoded item indented 2 spaces after the block read as
    nested (#947 security review, round 3)."""
    write_svg(tmp_path, "I1")
    write_record(tmp_path, _catching(f"- {item('I1')}\n{block}\n  - {item('')}"))

    assert marker_warnings(tmp_path) == _SECOND_HAS_NO_CODE


def test_inline_html_after_an_item_keeps_the_next_step_nested(tmp_path: Path) -> None:
    """An inline tag such as `<span>` continues the item's paragraph rather than
    starting an HTML block, so a step indented under it stays inside the item."""
    write_svg(tmp_path, "I1")
    write_record(tmp_path, _catching(f"- {item('I1')}\n<span>more</span>\n  - a step"))

    assert marker_warnings(tmp_path) == []


def test_an_item_holding_only_its_code_is_read_as_coded(tmp_path: Path) -> None:
    """`1. (I1)` with nothing after it read as uncoded, since the code had to
    be followed by a space."""
    write_svg(tmp_path, "I1")
    write_record(tmp_path, threat_model(catch=("(I1)",)))

    assert marker_warnings(tmp_path) == []


@pytest.mark.parametrize("bullet", [False, True], ids=["numbered", "bulleted"])
def test_a_proposed_record_with_no_codes_warns(tmp_path: Path, bullet: bool) -> None:
    """C27. Deleting every code got a mismatched record past accept, since a
    record with no codes was quiet (plan walkthrough). Bullets count, or a
    bulleted threat model would have no items and skip this."""
    write_svg(tmp_path, plain=("a word label",))
    write_record(
        tmp_path, threat_model(catch=(item(""), item("")), accepts=(item(""),), bullet=bullet)
    )

    assert marker_warnings(tmp_path) == ["threat model items have no codes"]


# --- drawings the check can't read, and several drawings (C11, C24) -------------


def test_a_malformed_svg_keeps_the_drawing_warning_and_adds_no_marker_warning(
    tmp_path: Path,
) -> None:
    """C11. The marker check can't read a broken file's markers, so reporting
    the items as unmarked would send the author to draw markers already there."""
    (tmp_path / "drawings").mkdir(parents=True)
    (tmp_path / "drawings" / "a-data-flow.svg").write_text("<svg><text>I1")
    write_record(tmp_path, threat_model(catch=(item("I1"),)))

    findings = _arch.validate(_arch.load_records(tmp_path))

    assert [f.message for f in findings if is_marker_message(f.message)] == []
    assert any("a-data-flow.svg" in f.message for f in findings)


def test_a_broken_svg_link_keeps_the_drawing_warning_and_adds_no_marker_warning(
    tmp_path: Path,
) -> None:
    write_record(tmp_path, threat_model(catch=(item("I1"),)))

    findings = _arch.validate(_arch.load_records(tmp_path))

    assert [f.message for f in findings if is_marker_message(f.message)] == []
    assert any("a-data-flow.svg" in f.message for f in findings)


def test_an_unclosed_fence_in_the_threat_model_doesnt_crash_the_check(tmp_path: Path) -> None:
    """Markdown runs an unclosed fence to the end of the record, so it takes
    the drawing link with it and the check has nothing to compare. This test
    pins only that reading such a record raises nothing."""
    write_svg(tmp_path, "I1")
    tm = threat_model(catch=(item("I1"),)).replace("### Accepts", "```\n### Accepts")
    write_record(tmp_path, tm)

    _arch.validate(_arch.load_records(tmp_path))
    _arch.accept_blockers(_arch.parse_record(tmp_path / "a.md"))


def test_a_code_after_a_wide_gap_is_code_block_text_not_the_items_code(tmp_path: Path) -> None:
    """Five or more spaces after the marker make the item's text an indented
    code block, so `(T1)` there is code, not the item's code (#958 review)."""
    write_svg(tmp_path, "I1")
    write_record(tmp_path, threat_model(catch=(item("I1"), "     (T1) indented")))

    assert marker_warnings(tmp_path) == [
        "threat model item 2 under 'Must keep catching' has no code"
    ]


def test_a_level_2_heading_written_with_a_tab_ends_the_threat_model(tmp_path: Path) -> None:
    """Markdown reads `##<tab>Appendix` as a heading, so the lists after it
    aren't the threat model's (#958 review)."""
    write_svg(tmp_path, "I1")
    appendix = "##\tAppendix\n\n### Must keep catching\n\n1. (S9) An example\n\n"
    write_record(tmp_path, threat_model(catch=(item("I1"),)) + appendix)

    assert marker_warnings(tmp_path) == []


@pytest.mark.parametrize("heading", ["##\tThreat model", " ## Threat model", "##  Threat model"])
def test_a_threat_model_heading_markdown_reads_opens_the_section(
    tmp_path: Path, heading: str
) -> None:
    """Markdown reads a tab after `##`, or up to 3 spaces before it, as a
    heading. The section opener wanted one space at the margin, so these
    records went quiet while the heading that ends the section already took
    both forms (#947 code review, round 4)."""
    write_svg(tmp_path, plain=("a word label",))
    write_record(tmp_path, threat_model(catch=(item("I1"),), heading=heading))

    assert marker_warnings(tmp_path) == ["threat model item 'I1' has no marker on the drawing"]


def test_a_level_1_heading_ends_the_threat_model(tmp_path: Path) -> None:
    """An appendix under `#` isn't the threat model's any more than one under
    `##` (#947 code review, round 4)."""
    write_svg(tmp_path, "I1")
    appendix = "# Appendix\n\n### Must keep catching\n\n1. (S9) An example\n\n"
    write_record(tmp_path, threat_model(catch=(item("I1"),)) + appendix)

    assert marker_warnings(tmp_path) == []


@pytest.mark.parametrize("heading", [" ### Must let through", "###\tMust let through"])
def test_an_indented_or_tabbed_list_heading_starts_its_list(
    tmp_path: Path, heading: str
) -> None:
    """Markdown reads both as a level-3 heading. The reader wanted `### ` at
    the margin, so the items under ` ### Must let through` were filed under the
    list above it, and an `L` code there got a false "L codes go under" (#947
    code review, round 4)."""
    write_svg(tmp_path, "I1", "L1")
    section = threat_model(catch=(item("I1"),), let=(item("L1"),)).replace(
        "### Must let through", heading
    )
    write_record(tmp_path, section)

    assert marker_warnings(tmp_path) == []


def test_an_indented_other_heading_ends_the_list_above_it(tmp_path: Path) -> None:
    """` ### Notes` is a heading that names none of the three lists, so the
    items under it aren't threat model items."""
    write_svg(tmp_path, "I1")
    write_record(tmp_path, _catching(f"1. {item('I1')}\n\n ### Notes\n\n1. {item('')}"))

    assert marker_warnings(tmp_path) == []


def test_a_numbered_line_after_a_paragraph_continues_it_unless_it_starts_at_1(
    tmp_path: Path,
) -> None:
    """Markdown lets only an item numbered 1 interrupt a paragraph, so `2.`
    under an intro line is part of that line. Read as an item, it got a false
    "has no code" (#947 code review, round 4)."""
    write_svg(tmp_path, "I1")
    write_record(tmp_path, _catching(f"An introduction.\n2. an aside\n\n1. {item('I1')}"))

    assert marker_warnings(tmp_path) == []


def test_a_very_long_list_number_under_a_paragraph_doesnt_crash_the_check(
    tmp_path: Path,
) -> None:
    """Python refuses to convert a string of more than 4300 digits to an
    integer, so a long list number under a paragraph line crashed `doctor` and
    `arch accept` with a traceback (#947 security review, round 4)."""
    write_svg(tmp_path, "I1")
    write_record(tmp_path, _catching(f"An introduction.\n{'9' * 5000}. x\n\n1. {item('I1')}"))

    assert marker_warnings(tmp_path) == []


@pytest.mark.parametrize("marker", ["1.", "01.", "-"])
def test_an_item_with_text_numbered_1_starts_a_list_under_a_paragraph(
    tmp_path: Path, marker: str
) -> None:
    """The other half of the rule above. Read as part of the paragraph, an
    uncoded item written under an intro line escaped "has no code" (#947 code
    review, round 5)."""
    write_svg(tmp_path, plain=("a word label",))
    write_record(tmp_path, _catching(f"An introduction.\n{marker} {item('')}"))

    assert marker_warnings(tmp_path) == ["threat model items have no codes"]


@pytest.mark.parametrize("number", ["1234567890", "١"], ids=["ten-digits", "arabic-indic"])
def test_a_number_markdown_doesnt_read_as_a_list_number_is_not_an_item(
    tmp_path: Path, number: str
) -> None:
    """Markdown reads 1 - 9 ASCII digits as a list number, and Python's `\\d`
    also takes more digits and digits from other scripts. A line the reader
    sees as a paragraph counted as an item, so its code satisfied a marker
    (#947 code review, round 5)."""
    write_svg(tmp_path, "T1", "I1")
    write_record(tmp_path, _catching(f"1. {item('T1')}\n\n{number}. {item('I1')}"))

    assert marker_warnings(tmp_path) == ["drawing marker 'I1' has no item in the threat model"]


def test_a_nine_digit_list_number_is_still_an_item(tmp_path: Path) -> None:
    """The test above checks the cap only from above, so a cap narrowed below
    Markdown's nine digits passed the suite (#947 code review, round 6)."""
    write_svg(tmp_path, "T1", "I1")
    write_record(tmp_path, _catching(f"1. {item('T1')}\n\n123456789. {item('I1')}"))

    assert marker_warnings(tmp_path) == []


@pytest.mark.parametrize("level", ["##", "###"])
def test_a_heading_indented_inside_an_item_keeps_the_list_going(
    tmp_path: Path, level: str
) -> None:
    """A heading indented to an item's text belongs to that item in Markdown.
    Read as the end of the section or of the list, it hid the next item, so
    its marker was reported as having no item (#958 review)."""
    write_svg(tmp_path, "I1", "T1")
    write_record(
        tmp_path,
        _catching(f"- {item('I1')}\n  {level} Details\n  Explanation.\n- {item('T1')}"),
    )

    assert marker_warnings(tmp_path) == []


@pytest.mark.parametrize(
    "before",
    [
        "- a note\n  ## Detail\n  More.\n\n",
        "### Notes\n\n- a note\n  ### Accepts\n- another note\n\n",
    ],
    ids=["before-the-lists", "under-another-heading"],
)
def test_a_heading_nested_in_another_lists_item_ends_nothing(
    tmp_path: Path, before: str
) -> None:
    """A heading nested in an item belongs to the item in any list, not only
    in the three the check reads. Outside those lists the reader tracked no
    item, so a nested `## Detail` ended the threat model and a nested
    `### Accepts` counted the next note as a threat (#947 code review, round 7)."""
    write_svg(tmp_path, "I1")
    write_record(
        tmp_path,
        f"## Threat model\n\n{before}### Must keep catching\n\n- {item('I1')}\n\n",
    )

    assert marker_warnings(tmp_path) == []


@pytest.mark.parametrize("under", ["\n", "foo\n"], ids=["blank", "margin-text"])
def test_a_line_under_an_empty_item_closes_it_before_an_indented_heading(
    tmp_path: Path, under: str
) -> None:
    """Markdown ends an empty item at a blank line under it, or at a line at
    the margin, so an indented `## Appendix` after it ends the threat model.
    Read as inside the item, the appendix's lists were counted as the threat
    model's (#947 security and code reviews, round 7)."""
    write_svg(tmp_path, "I1")
    write_record(
        tmp_path,
        _catching(f"- {item('I1')}\n-\n{under}  ## Appendix\n\n### Accepts\n\n- {item('T1')}"),
    )

    assert marker_warnings(tmp_path) == [
        "threat model item 2 under 'Must keep catching' has no code"
    ]


@pytest.mark.parametrize("under", ["\n", "foo\n"], ids=["blank", "margin-text"])
def test_a_line_under_an_empty_item_in_another_list_closes_it(
    tmp_path: Path, under: str
) -> None:
    """An empty item under `### Notes` ends at the same lines as one in the
    three threat lists. The reader marked only threat items as empty, so it
    read the indented `## Appendix` as nested in the note and counted the
    appendix's `T1` as unmarked (#947 CodeRabbit review)."""
    write_svg(tmp_path, "I1")
    write_record(
        tmp_path,
        _catching(
            f"- {item('I1')}\n\n### Notes\n\n-\n{under}  ## Appendix\n\n"
            f"### Accepts\n\n- {item('T1')}"
        ),
    )

    assert marker_warnings(tmp_path) == []


def test_a_code_written_in_other_digits_is_not_a_code(tmp_path: Path) -> None:
    """`\\d` takes `١`, so `(I1١)` read as a code no marker in ASCII digits
    could match."""
    write_svg(tmp_path, "I1")
    write_record(tmp_path, threat_model(catch=(item("I1"), "(I1١) x")))

    assert marker_warnings(tmp_path) == [
        "threat model item 2 under 'Must keep catching' has no code"
    ]


@pytest.mark.parametrize("lines", ["-\n  {}", "1.\n   {}"], ids=["bulleted", "numbered"])
def test_an_empty_item_takes_its_code_from_the_indented_line_under_it(
    tmp_path: Path, lines: str
) -> None:
    """`-` alone, then `(I1)` indented under it, is one item whose text is
    `(I1) ...`. The reader counted the item as uncoded and its marker as having
    no item (#947 code review, round 4)."""
    write_svg(tmp_path, "I1")
    write_record(tmp_path, _catching(lines.format(item("I1"))))

    assert marker_warnings(tmp_path) == []


@pytest.mark.parametrize(
    "lines", ["-\n\n  {}", "-\n      {}"], ids=["after-a-blank", "code-block"]
)
def test_an_empty_item_doesnt_take_a_code_markdown_keeps_out_of_it(
    tmp_path: Path, lines: str
) -> None:
    """An item that starts empty ends at a blank line, and a line indented 4
    past the item's text is a code block, so neither gives the item a code
    (#947 code review, round 5)."""
    write_svg(tmp_path, "I1")
    write_record(tmp_path, _catching(lines.format(item("I1"))))

    assert marker_warnings(tmp_path) == [
        "threat model items have no codes",
        "drawing marker 'I1' has no item in the threat model",
    ]


def test_a_second_broken_svg_skips_the_marker_comparison_but_not_the_list_rules(
    tmp_path: Path,
) -> None:
    """C11. The broken second drawing holds the only `T1` marker, so `T1`
    isn't reported as unmarked. The repeated code needs only the lists."""
    write_svg(tmp_path, "I1")
    boundary = (
        "### data-flow\n\n" + _LINK + "\n### state\n\n![s](drawings/missing.svg)\n"
    )
    write_record(
        tmp_path,
        threat_model(catch=(item("I1"), item("T1")), accepts=(item("T1"),)),
        diagram="[data-flow, state]",
        boundary=boundary,
    )

    assert marker_warnings(tmp_path) == ["threat model code 'T1' is on 2 items"]


def test_a_record_whose_only_svg_is_broken_still_gets_the_list_warnings(
    tmp_path: Path,
) -> None:
    write_record(tmp_path, threat_model(catch=(item("I1"), item("I1"), item(""))))

    assert marker_warnings(tmp_path) == [
        "threat model item 3 under 'Must keep catching' has no code",
        "threat model code 'I1' is on 2 items",
    ]


def test_markers_are_read_from_every_svg_drawing_together(tmp_path: Path) -> None:
    """C24. A threat often shows on only one of a record's views."""
    write_svg(tmp_path, "I1")
    second = write_svg(tmp_path, "T1", name="a-state.svg")
    boundary = "### data-flow\n\n" + _LINK + "\n### state\n\n![s](drawings/a-state.svg)\n"
    write_record(
        tmp_path,
        threat_model(catch=(item("I1"),), accepts=(item("T1"),)),
        diagram="[data-flow, state]",
        boundary=boundary,
    )
    assert marker_warnings(tmp_path) == []

    second.write_text(svg_text(plain=("a word label",)))

    assert marker_warnings(tmp_path) == ["threat model item 'T1' has no marker on the drawing"]


# --- doctor's exit code (C18) ----------------------------------------------------


def test_a_marker_warning_leaves_doctors_exit_code_unchanged(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C18. FR-014: every other drawing check in doctor is a warning, and an
    error would exit 1 on every run while a record is being drafted."""
    root = repo_of(agent_dir) / "docs" / "architecture"
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(root))
    monkeypatch.setenv("NO_COLOR", "1")
    write_svg(root, "I1")
    write_record(root, threat_model(catch=(item("I1"), item("T1"))))

    mismatched = runner.invoke(app, ["doctor"])
    write_svg(root, "I1", "T1")
    matched = runner.invoke(app, ["doctor"])

    assert "⚠ a: threat model item 'T1' has no marker on the drawing" in mismatched.output
    assert "has no marker" not in matched.output
    assert mismatched.exit_code == matched.exit_code


# --- the pages' examples pass the check (C15) ------------------------------------


_SKILLS = Path(str(files("wfctl"))) / "agents" / "skills"


def test_the_pages_example_item_and_marker_pass_the_check(tmp_path: Path) -> None:
    """C15. The pages and the check both define what a code is. If they drift,
    an author who copies the example gets a warning."""
    reference = (_SKILLS / "architecture-decisions" / "references" / "threat-model.md").read_text()
    style = (_SKILLS / "design-levels" / "references" / "drawing-style.md").read_text()
    example = re.search(r"^1\. (\(I1\) .*)$", reference, re.M)
    marker = re.search(r"```svg\n(\s*<circle .*?)```", style, re.S)
    assert example and marker

    path = tmp_path / "drawings" / "a-data-flow.svg"
    path.parent.mkdir(parents=True)
    path.write_text(f"{_SVG_HEAD}{marker.group(1)}</svg>\n")
    record = write_record(tmp_path, threat_model(catch=(example.group(1),)))

    assert marker_warnings(tmp_path) == []
    assert marker_blockers(record) == []


# --- records that stay quiet (C4, C5, C6, C12) ------------------------------------


def test_a_record_with_no_threat_model_gets_no_marker_warning(tmp_path: Path) -> None:
    """C4. A drawing without a threat model can carry a label that looks like
    a code, such as a step named `S1`."""
    write_svg(tmp_path, "I1")
    record = write_record(tmp_path)

    assert marker_warnings(tmp_path) == []
    assert marker_blockers(record) == []


@pytest.mark.parametrize(
    "codes, markers",
    [(("I1",), ("I2",)), (("",), ())],
    ids=["mismatched", "uncoded"],
)
def test_an_accepted_record_gets_no_marker_warning(
    tmp_path: Path, codes: tuple[str, ...], markers: tuple[str, ...]
) -> None:
    """C5. An accepted record's text is frozen, so a warning on it could only
    be cleared by a superseding record."""
    write_svg(tmp_path, *markers, plain=() if markers else ("a word label",))
    write_record(
        tmp_path,
        threat_model(catch=tuple(item(c) for c in codes)),
        status="accepted",
        log=f"{_PROPOSED_LOG}\n- 2026-03-15  accepted    — x",
    )

    assert marker_warnings(tmp_path) == []


@pytest.mark.parametrize("code", ["", "I1"], ids=["uncoded", "coded"])
def test_a_record_drawn_as_a_fence_gets_no_marker_warning(tmp_path: Path, code: str) -> None:
    """C6. A fence has no label that is exactly a code, so without this rule
    every record with an ASCII drawing would warn about every item."""
    write_record(
        tmp_path,
        threat_model(catch=(item(code),)),
        boundary="```mermaid\nflowchart LR\n  A --> B\n```\n",
    )

    assert marker_warnings(tmp_path) == []


_ARCH_ROOT = Path(__file__).resolve().parents[1] / "docs" / "architecture"


def test_no_record_in_this_repository_gets_a_marker_problem() -> None:
    """C12 and SC-003. Each record is read with its real status, so a check
    that fired on accepted records would fail here."""
    records = _arch.load_records(_ARCH_ROOT)

    for record in records:
        assert [f.message for f in _arch.validate([record]) if is_marker_message(f.message)] == []
        assert [b for b in _arch.accept_blockers(record) if is_marker_message(b)] == []


def test_the_reader_finds_the_items_in_every_existing_threat_model() -> None:
    """C12. The existing records carry no codes, so the check above passes even
    if the reader finds no items at all. This is what fails when it misreads
    their numbering."""
    records = [
        r for r in _arch.load_records(_ARCH_ROOT)
        if _arch.has_threat_model(r.body)
    ]

    assert records
    for record in records:
        found = [items for _, items in _threat_codes.readings(record.body)]
        assert found and all(found), record.slug


# --- a threat model that names no threat (#960) -----------------------------------


_NO_THREAT = "the threat model lists nothing under 'Must keep catching' or 'Accepts'"
_FENCE = "```mermaid\nflowchart LR\n  A --> B\n```\n"


def no_threat_warnings(root: Path) -> list[str]:
    return [
        f.message for f in _arch.validate(_arch.load_records(root))
        if f.message.startswith(_NO_THREAT)
    ]


def no_threat_blockers(path: Path) -> list[str]:
    return [
        b for b in _arch.accept_blockers(_arch.parse_record(path)) if b.startswith(_NO_THREAT)
    ]


@pytest.mark.parametrize("drawn", ["svg", "fence"])
def test_a_proposed_threat_model_that_names_no_threat_warns_and_is_refused(
    tmp_path: Path, drawn: str
) -> None:
    """#960. With no items, the code check has nothing to compare, so a threat
    model naming no threat reached the user with no warning from doctor or
    accept. The rule reads the lists, not the drawing, so a fenced drawing
    doesn't turn it off the way it turns off the marker check."""
    if drawn == "svg":
        write_svg(tmp_path, "L1")
    record = write_record(
        tmp_path,
        threat_model(let=(item("L1"),)),
        boundary=_LINK if drawn == "svg" else _FENCE,
    )

    assert no_threat_warnings(tmp_path) == [_NO_THREAT]
    assert no_threat_blockers(record) == [
        f"{_NO_THREAT}: list at least one form the control must keep catching, or, "
        "for a change that removes the control, the forms it gives up under 'Accepts'"
    ]


def test_a_threat_model_with_no_list_headings_names_no_threat(tmp_path: Path) -> None:
    """A section holding only prose has no list to hold an item, which is the
    same gap as three empty lists."""
    record = write_record(
        tmp_path, "## Threat model\n\nWho the control defends against.\n\n", boundary=_FENCE
    )

    assert no_threat_warnings(tmp_path) == [_NO_THREAT]
    assert len(no_threat_blockers(record)) == 1


@pytest.mark.parametrize(
    "tm",
    [
        threat_model(accepts=(item(""),)),
        threat_model(catch=(item(""),), bullet=True),
    ],
    ids=["accepts-only", "catch-only-bulleted"],
)
def test_a_threat_model_naming_one_threat_in_either_list_passes(tmp_path: Path, tm: str) -> None:
    """A record that removes a control catches nothing afterwards and lists
    what it gave up under `Accepts`, which the threat model guide allows
    (`design/960-threat-model-names-a-threat.md`). A bulleted item is an item."""
    record = write_record(tmp_path, tm, boundary=_FENCE)

    assert no_threat_warnings(tmp_path) == []
    assert no_threat_blockers(record) == []


def test_an_accepted_threat_model_that_names_no_threat_is_not_reported(tmp_path: Path) -> None:
    """#960's Shape. An accepted record's text can't be edited, so a warning
    would fail every doctor run with only a superseding record to clear it.
    The refusal stays off on a re-accept for the same reason."""
    record = write_record(
        tmp_path,
        threat_model(),
        status="accepted",
        boundary=_FENCE,
        log=f"{_PROPOSED_LOG}\n- 2026-03-15  accepted    — x",
    )

    assert no_threat_warnings(tmp_path) == []
    assert no_threat_blockers(record) == []


def test_no_record_in_this_repository_names_no_threat() -> None:
    """Every threat model here lists at least five forms under `Must keep
    catching`, so the rule fails no record already on `main`."""
    for record in _arch.load_records(_ARCH_ROOT):
        assert [f for f in _arch.validate([record]) if f.message.startswith(_NO_THREAT)] == []
        assert [b for b in _arch.accept_blockers(record) if b.startswith(_NO_THREAT)] == []


def test_check_accept_refuses_a_threat_model_that_names_no_threat(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#960, through the command a person runs before an accept, so the
    refusal reaches the console and the exit code."""
    root = repo_of(agent_dir) / "docs" / "architecture"
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(root))
    monkeypatch.setenv("NO_COLOR", "1")
    write_record(root, threat_model(let=(item("L1"),)), boundary=_FENCE)

    result = runner.invoke(app, ["arch", "check-accept", "a"])

    assert result.exit_code == 1, result.output
    assert _NO_THREAT in " ".join(result.output.split())


def _catch_only(lines: str) -> str:
    return (
        "## Threat model\n\n### Defends against\n\nAn agent that runs the form by mistake.\n\n"
        f"### Must keep catching\n\n{lines}\n### Accepts\n\n### Must let through\n\n"
    )


@pytest.mark.parametrize("marker", ["1.", "1. ", "-"], ids=["numbered", "trailing-space", "bulleted"])
def test_a_list_marker_with_no_text_names_no_threat(tmp_path: Path, marker: str) -> None:
    """Review of #960. An item with nothing after its marker named no form,
    and it still counted, so a record listing only `1.` passed both doctor and
    accept."""
    record = write_record(tmp_path, _catch_only(f"{marker}\n"), boundary=_FENCE)

    assert no_threat_warnings(tmp_path) == [_NO_THREAT]
    assert len(no_threat_blockers(record)) == 1


def test_an_item_whose_text_starts_on_the_line_under_its_marker_names_a_threat(
    tmp_path: Path,
) -> None:
    """Markdown lets an empty marker's text start on the next line, indented to
    the text column, so that item names a form like any other."""
    record = write_record(
        tmp_path, _catch_only("1.\n   A form the control reads: `form x`\n"), boundary=_FENCE
    )

    assert no_threat_warnings(tmp_path) == []
    assert no_threat_blockers(record) == []


def test_a_record_with_no_drawing_is_still_refused_for_naming_no_threat(tmp_path: Path) -> None:
    """The rule reads no drawing, unlike the marker check, so a record with
    nothing under `## Boundary` hears it beside the missing drawing."""
    record = write_record(tmp_path, threat_model(let=(item("L1"),)), boundary="")

    assert no_threat_warnings(tmp_path) == [_NO_THREAT]
    assert len(no_threat_blockers(record)) == 1


@pytest.mark.parametrize(
    "lines",
    ["1.\n   <!-- placeholder -->\n", "- <!-- placeholder -->\n", "1. <!--\n   placeholder\n   -->\n"],
    ids=["under-marker", "same-line", "multi-line"],
)
def test_an_item_holding_only_a_comment_names_no_threat(tmp_path: Path, lines: str) -> None:
    """Security review of #960. An HTML comment doesn't render, so an item
    holding only one names no form, and it passed doctor and the accept check
    the way a lone marker did."""
    record = write_record(tmp_path, _catch_only(lines), boundary=_FENCE)

    assert no_threat_warnings(tmp_path) == [_NO_THREAT]
    assert len(no_threat_blockers(record)) == 1


def test_an_empty_marker_whose_text_is_a_nested_list_names_a_threat(tmp_path: Path) -> None:
    """Security review of #960. The nested item is the outer item's text, so
    the record names a form. Counting only a plain line under the marker
    refused it."""
    record = write_record(
        tmp_path, _catch_only("-\n  - A form the control reads: `form x`\n"), boundary=_FENCE
    )

    assert no_threat_warnings(tmp_path) == []
    assert no_threat_blockers(record) == []


@pytest.mark.parametrize(
    "lines",
    [
        "-\n  -\n",
        "1.\n   1.\n",
        "- -\n",
        "1. -\n",
        "- 1.\n",
        "-\n  - <!-- x -->\n",
        "- - <!-- x -->\n",
    ],
    ids=["nested-bullet", "nested-number", "same-line", "number-bullet", "bullet-number",
         "nested-comment", "same-line-comment"],
)
def test_a_nested_marker_with_no_text_names_no_threat(tmp_path: Path, lines: str) -> None:
    """Code review of #960. Once a nested item counted as the outer item's
    text, a nested marker with nothing after it counted too, so empty bullets
    one level down passed doctor and the accept check."""
    record = write_record(tmp_path, _catch_only(lines), boundary=_FENCE)

    assert no_threat_warnings(tmp_path) == [_NO_THREAT]
    assert len(no_threat_blockers(record)) == 1


@pytest.mark.parametrize(
    "lines",
    [
        "-\n  <!-- a note\n  more -->\n  A form the control reads: `form x`\n",
        "-\n  <!-- a note\n  more --> A form the control reads: `form x`\n",
        "- <!--> A form the control reads: `form x`\n",
        "- <!---> A form the control reads: `form x`\n",
    ],
    ids=[
        "comment-the-walker-hides",
        "text-on-the-closing-line",
        "short-comment",
        "short-comment-dash",
    ],
)
def test_text_after_a_closed_comment_names_a_threat(tmp_path: Path, lines: str) -> None:
    """Code review of #960. `core.walk_markdown` hides the rest of a comment
    that starts within 3 spaces of the margin, closing line included, so the
    reader never saw it close and read the form after it as comment. A form on
    the closing line itself, after the `-->`, was dropped with that line, though
    GitHub renders it. `<!-->` and `<!--->` are whole comments in CommonMark,
    and were read as never closing."""
    record = write_record(tmp_path, _catch_only(lines), boundary=_FENCE)

    assert no_threat_warnings(tmp_path) == []
    assert no_threat_blockers(record) == []


def test_text_after_a_comment_that_closes_outside_the_item_names_no_threat(
    tmp_path: Path,
) -> None:
    """Code review of #960. A comment's HTML block takes no lazy line, so a
    closing line indented less than the item's text ends the item, and the
    text after its `-->` renders outside the list. Crediting the item with it
    passed a record whose only item is empty."""
    lines = "-\n  <!-- a note\nmore --> A form the control reads: `form x`\n"
    record = write_record(tmp_path, _catch_only(lines), boundary=_FENCE)

    assert no_threat_warnings(tmp_path) == [_NO_THREAT]
    assert len(no_threat_blockers(record)) == 1


def test_a_paragraph_after_a_comment_that_closes_outside_the_item_names_no_threat(
    tmp_path: Path,
) -> None:
    """Review of #999. A closing line indented less than the item's text ends
    the item, but the reader kept treating the item as open, so an indented
    paragraph further down, outside the list, named the empty item."""
    lines = "-\n  <!-- a note\nmore --> Outside prose.\n\n  Another outside paragraph.\n"
    record = write_record(tmp_path, _catch_only(lines), boundary=_FENCE)

    assert no_threat_warnings(tmp_path) == [_NO_THREAT]
    assert len(no_threat_blockers(record)) == 1


def test_a_threat_model_heading_inside_a_comment_is_no_threat_model(tmp_path: Path) -> None:
    """Review of #999. Keeping a comment's closing line let a `## Threat model`
    on that line open the section, so a record with no threat model was warned
    about and refused as naming no threat."""
    record = write_record(tmp_path, "<!--\n## Threat model -->\n\n", boundary=_FENCE)

    assert not _arch.has_threat_model(record.read_text())
    assert no_threat_warnings(tmp_path) == []
    assert no_threat_blockers(record) == []
