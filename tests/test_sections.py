"""Tests for `wfctl._sections`, the reader of `change_sections` and the checker
of a PR body against it.

Everything here is a pure function of a string or a temporary directory, which
is why the cases can name every state in `data-model.md` rather than the two a
CLI run would reach. The CLI wiring is asserted in `test_shape.py` and
`test_cli_status.py`.
"""
from __future__ import annotations

from typing import Callable

import json
from pathlib import Path

import pytest

from wfctl import _sections

NAME = "Needs a spec?"

MISSING = f'"{NAME}" is missing. This repository asks every pull request to answer it.'
EMPTY = f'"{NAME}" is empty. The template\'s comment under that heading says what to write.'
NA = f'"{NAME}" holds N/A. The template\'s comment under that heading says what to write.'
NO_REASON = (
    f'"{NAME}" answers yes or no with no reason. '
    "The template's comment under that heading says what to write."
)

COMMENT = (
    "<!--\nDid this change need a full spec? Answer yes or no, then give the reason.\n-->"
)


def _write_config(root: Path, data: object) -> None:
    (root / "wfctl.json").write_text(json.dumps(data))


# --- load_required ----------------------------------------------------------


def test_no_wfctl_json_requires_nothing(tmp_path: Path) -> None:
    assert _sections.load_required(tmp_path) == ([], [])


def test_an_absent_key_requires_nothing(tmp_path: Path) -> None:
    """The repository that never opted in sees no change (SC-003), so an absent
    key and a file without it must be the same answer as no file at all."""
    _write_config(tmp_path, {"verify": ["true"]})
    assert _sections.load_required(tmp_path) == ([], [])


def test_an_empty_list_requires_nothing(tmp_path: Path) -> None:
    _write_config(tmp_path, {"change_sections": []})
    assert _sections.load_required(tmp_path) == ([], [])


def test_a_valid_list_is_returned_in_order(tmp_path: Path) -> None:
    _write_config(tmp_path, {"change_sections": [NAME, "Rollout"]})
    assert _sections.load_required(tmp_path) == ([NAME, "Rollout"], [])


def test_a_duplicate_heading_is_kept_once(tmp_path: Path) -> None:
    """Listing a heading twice would otherwise report its findings twice."""
    _write_config(tmp_path, {"change_sections": [NAME, NAME]})
    assert _sections.load_required(tmp_path) == ([NAME], [])


def test_a_string_instead_of_a_list_is_a_problem(tmp_path: Path) -> None:
    _write_config(tmp_path, {"change_sections": "x"})
    assert _sections.load_required(tmp_path) == (
        [],
        ["wfctl.json: 'change_sections' must be a list of section headings"],
    )


def test_a_non_string_entry_is_a_problem_and_drops_every_name(tmp_path: Path) -> None:
    """A half-valid declaration yields no names at all, the way
    `_change.load_required` does: findings justified from a file the reader
    could not fully read are worse than none."""
    _write_config(tmp_path, {"change_sections": [NAME, 2]})
    assert _sections.load_required(tmp_path) == (
        [],
        ["wfctl.json: 'change_sections' entry 2 must be a section heading, got int"],
    )


def test_an_empty_entry_is_a_problem(tmp_path: Path) -> None:
    _write_config(tmp_path, {"change_sections": [NAME, "  "]})
    assert _sections.load_required(tmp_path) == (
        [],
        ["wfctl.json: 'change_sections' entry 2 is empty"],
    )


def test_a_malformed_wfctl_json_is_left_to_doctor(tmp_path: Path) -> None:
    (tmp_path / "wfctl.json").write_text("{not json")
    assert _sections.load_required(tmp_path) == ([], [])


# --- body_findings ----------------------------------------------------------


def _body(section: str) -> str:
    return f"# Pull Request\n\n## Summary\n\nsomething\n\n{section}\n"


def test_a_body_with_no_required_sections_has_no_findings() -> None:
    assert _sections.body_findings(_body(""), []) == []


def test_a_deleted_heading_is_missing() -> None:
    """The template's own rule is "N/A over deletion", so a deleted heading is
    the one state no template instruction can produce and a check must catch."""
    assert _sections.body_findings(_body(""), [NAME]) == [MISSING]


def test_a_section_holding_only_its_comment_is_empty() -> None:
    body = _body(f"## {NAME}\n{COMMENT}\n")
    assert _sections.body_findings(body, [NAME]) == [EMPTY]


def test_a_single_line_comment_is_empty() -> None:
    body = _body(f"## {NAME}\n<!-- say why -->\n")
    assert _sections.body_findings(body, [NAME]) == [EMPTY]


def test_a_section_with_nothing_under_it_is_empty() -> None:
    assert _sections.body_findings(_body(f"## {NAME}\n"), [NAME]) == [EMPTY]


@pytest.mark.parametrize(
    "answer", ["N/A", "n/a", "NA", "N/A.", "  na  ", "None", "none."]
)
def test_every_spelling_of_n_a_is_flagged(answer: str) -> None:
    body = _body(f"## {NAME}\n{COMMENT}\n{answer}\n")
    assert _sections.body_findings(body, [NAME]) == [NA]


@pytest.mark.parametrize("answer", ["No.", "YES", "no!", "yes", "No", "No,", "No;", "Yes:"])
def test_a_bare_yes_or_no_is_flagged(answer: str) -> None:
    """A yes or no with no reason leaves a reviewer nothing to compare with the
    diff, which is the contradiction the answer exists to expose."""
    body = _body(f"## {NAME}\n{COMMENT}\n{answer}\n")
    assert _sections.body_findings(body, [NAME]) == [NO_REASON]


@pytest.mark.parametrize(
    ("answer", "finding"),
    [
        ("**No.**", NO_REASON),
        ("*No*", NO_REASON),
        ("_Yes._", NO_REASON),
        ("**N/A**", NA),
        ("**No**.", NO_REASON),
        ("_None_.", NA),
        ("`No`", NO_REASON),
        ("> No", NO_REASON),
        ("- No", NO_REASON),
        ("- [ ] No", NO_REASON),
        ("[x] Yes", NO_REASON),
        ("1. No", NO_REASON),
        ("2) Yes", NO_REASON),
        ("~~No~~", NO_REASON),
        ("<strong>No</strong>", NO_REASON),
        ("<details>No</details>", NO_REASON),
    ],
)
def test_a_bare_answer_in_markdown_markup_is_flagged(answer: str, finding: str) -> None:
    """Bolding a one-word answer, or writing it as a list item or a quote, is a
    common way to fill a template section. The plan review found "**No.**"
    passing as answered (PR-024), and the review panel then found "**No**." and
    "- No" passing after that fix, and later a numbered item, strikethrough, and
    HTML tags."""
    body = _body(f"## {NAME}\n{COMMENT}\n{answer}\n")
    assert _sections.body_findings(body, [NAME]) == [finding]


def test_a_section_holding_only_a_sub_heading_is_empty() -> None:
    """A lower-level heading stays inside the section, so a body that kept only
    the template's sub-heading would otherwise read as an answer."""
    body = _body(f"## {NAME}\n{COMMENT}\n### Why\n")
    assert _sections.body_findings(body, [NAME]) == [EMPTY]


@pytest.mark.parametrize("rule", ["---", "***", "___", "- - -"])
def test_a_section_holding_only_a_horizontal_rule_is_empty(rule: str) -> None:
    """A rule renders as a line and nothing else, so a reviewer sees an empty
    section."""
    body = _body(f"## {NAME}\n{COMMENT}\n{rule}\n")
    assert _sections.body_findings(body, [NAME]) == [EMPTY]


def test_text_after_an_unclosed_comment_is_not_an_answer() -> None:
    """GitHub hides everything after an unclosed `<!--`, so the reviewer sees an
    empty section even though the text is in the body."""
    body = _body(f"## {NAME}\n<!-- say why\nNo, small change.\n")
    assert _sections.body_findings(body, [NAME]) == [EMPTY]


def test_an_emphasized_answer_with_a_reason_passes() -> None:
    body = _body(f"## {NAME}\n{COMMENT}\n**No**, small change.\n")
    assert _sections.body_findings(body, [NAME]) == []


def test_an_answer_with_a_reason_passes() -> None:
    body = _body(f"## {NAME}\n{COMMENT}\nNo, small change.\n")
    assert _sections.body_findings(body, [NAME]) == []


def test_the_full_example_from_the_spec_passes() -> None:
    answer = "No. It fixes an off-by-one in check-body and moves no boundary."
    body = _body(f"## {NAME}\n{COMMENT}\n{answer}\n")
    assert _sections.body_findings(body, [NAME]) == []


def test_a_heading_inside_a_fence_does_not_count() -> None:
    """A body quoting the template inside a fenced block has not answered it.
    `_md.walk` is the fence reader the other body checks share."""
    body = _body(f"```\n## {NAME}\nNo, small change.\n```\n")
    assert _sections.body_findings(body, [NAME]) == [MISSING]


def test_a_commented_out_heading_does_not_count() -> None:
    """GitHub does not render an HTML comment, so a heading inside one is not a
    section the reviewer can read."""
    body = _body(f"<!--\n## {NAME}\nNo, small change.\n-->")
    assert _sections.body_findings(body, [NAME]) == [MISSING]


def test_a_heading_inside_a_pre_block_neither_opens_nor_ends_a_section() -> None:
    """Code run 003 on #975. `check-body` shares the walk the record readers
    use, which now hides a `<pre>` block's lines the way GitHub does, and no
    test pinned what that changes for a PR body. GitHub shows a `## ` line
    inside a `<pre>` block as code, so it doesn't answer the section, and it
    doesn't cut off the answer above it."""
    hidden = _body(f"<pre>\n## {NAME}\nNo, small change.\n</pre>")
    quoted = _body(f"## {NAME}\n<pre>\n## Other\n</pre>\nNo, small change.\n")

    assert _sections.body_findings(hidden, [NAME]) == [MISSING]
    assert _sections.body_findings(quoted, [NAME]) == []


def test_a_third_level_heading_matches() -> None:
    body = _body(f"### {NAME}\nNo, small change.\n")
    assert _sections.body_findings(body, [NAME]) == []


def test_the_heading_match_ignores_case_and_surrounding_space() -> None:
    body = _body("##   NEEDS A SPEC?  \nNo, small change.\n")
    assert _sections.body_findings(body, [NAME]) == []


def test_a_section_ends_at_the_next_heading_of_the_same_level() -> None:
    """The answer under the next heading belongs to that heading, so this
    section is empty even though the body has prose after it."""
    body = _body(f"## {NAME}\n{COMMENT}\n## Next\nNo, small change.\n")
    assert _sections.body_findings(body, [NAME]) == [EMPTY]


def test_a_section_ends_at_a_higher_level_heading() -> None:
    body = _body(f"### {NAME}\n# Top\nNo, small change.\n")
    assert _sections.body_findings(body, [NAME]) == [EMPTY]


def test_a_lower_level_heading_stays_inside_the_section() -> None:
    """A reason may be broken up under sub-headings, and cutting the section at
    the first one would report a written answer as empty."""
    body = _body(f"## {NAME}\n### Why\nNo, small change.\n")
    assert _sections.body_findings(body, [NAME]) == []


def test_findings_follow_the_order_of_the_required_list() -> None:
    body = _body(f"## {NAME}\nN/A\n")
    assert _sections.body_findings(body, ["Rollout", NAME]) == [
        '"Rollout" is missing. This repository asks every pull request to answer it.',
        NA,
    ]


# --- templates and template_problems ----------------------------------------


def _template(root: Path, rel: str, text: str = "## Summary\n") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_templates_finds_the_single_file_layout(tmp_path: Path) -> None:
    found = _template(tmp_path, ".github/pull_request_template.md")
    assert _sections.templates(tmp_path) == [found]


def test_templates_matches_the_path_case_insensitively(tmp_path: Path) -> None:
    found = _template(tmp_path, "docs/Pull_Request_Template.md")
    assert _sections.templates(tmp_path) == [found]


def test_templates_finds_a_gitlab_merge_request_template(tmp_path: Path) -> None:
    found = _template(tmp_path, ".gitlab/merge_request_templates/default.md")
    assert _sections.templates(tmp_path) == [found]


def test_templates_finds_files_in_the_multi_template_directory(tmp_path: Path) -> None:
    """GitHub's multi-template layout names its files `bug.md` and `feature.md`,
    which match only through the directory they sit in."""
    bug = _template(tmp_path, ".github/PULL_REQUEST_TEMPLATE/bug.md")
    feature = _template(tmp_path, ".github/PULL_REQUEST_TEMPLATE/feature.md")
    assert _sections.templates(tmp_path) == [bug, feature]


def test_templates_ignores_anything_under_dot_git(tmp_path: Path) -> None:
    _template(tmp_path, ".git/pull_request_template.md")
    assert _sections.templates(tmp_path) == []


def test_templates_does_not_look_four_levels_down(tmp_path: Path) -> None:
    """The search mirrors `find -maxdepth 3` in `opening-a-change` Step 2, so a
    template the skill would not find is not one `check config` reports on."""
    _template(tmp_path, "a/b/c/pull_request_template.md")
    assert _sections.templates(tmp_path) == []


def test_no_template_is_one_finding(tmp_path: Path) -> None:
    assert _sections.template_problems(tmp_path, [NAME]) == [
        "wfctl.json: 'change_sections' lists sections, but no PR template was found"
    ]


def test_nothing_listed_is_never_a_finding(tmp_path: Path) -> None:
    assert _sections.template_problems(tmp_path, []) == []


def test_a_template_with_every_listed_section_has_no_finding(tmp_path: Path) -> None:
    _template(tmp_path, ".github/pull_request_template.md", f"## {NAME}\n<!-- c -->\n")
    assert _sections.template_problems(tmp_path, [NAME]) == []


def test_a_template_missing_a_listed_section_is_named(tmp_path: Path) -> None:
    _template(tmp_path, ".github/pull_request_template.md")
    assert _sections.template_problems(tmp_path, [NAME]) == [
        f"wfctl.json: 'change_sections' lists \"{NAME}\", which "
        ".github/pull_request_template.md doesn't have"
    ]


def test_an_empty_section_in_a_template_is_not_a_finding(tmp_path: Path) -> None:
    """A template's sections are meant to be empty. Only a missing one means a
    PR written from it can never pass."""
    _template(tmp_path, ".github/pull_request_template.md", f"## {NAME}\n")
    assert _sections.template_problems(tmp_path, [NAME]) == []


def test_each_template_missing_the_section_is_its_own_finding(tmp_path: Path) -> None:
    """Any template in a multi-template directory can be the one a change
    uses, so a gap in one is not covered by another that has the section."""
    _template(tmp_path, ".github/PULL_REQUEST_TEMPLATE/bug.md", f"## {NAME}\n")
    _template(tmp_path, ".github/PULL_REQUEST_TEMPLATE/feature.md")
    assert _sections.template_problems(tmp_path, [NAME]) == [
        f"wfctl.json: 'change_sections' lists \"{NAME}\", which "
        ".github/PULL_REQUEST_TEMPLATE/feature.md doesn't have"
    ]


def test_a_shadowed_template_is_not_checked(tmp_path: Path) -> None:
    """`opening-a-change` lets `.github/` win over `docs/` and the repository
    root, so a root template missing the section is never the one a change
    uses, and failing `check config` on it would fail a valid setup."""
    _template(tmp_path, ".github/pull_request_template.md", f"## {NAME}\n")
    _template(tmp_path, "pull_request_template.md")
    _template(tmp_path, "docs/pull_request_template.md")
    assert _sections.template_problems(tmp_path, [NAME]) == []


def test_docs_and_the_root_win_over_anywhere_else(tmp_path: Path) -> None:
    _template(tmp_path, "docs/pull_request_template.md", f"## {NAME}\n")
    _template(tmp_path, "other/pull_request_template.md")
    assert _sections.template_problems(tmp_path, [NAME]) == []


def test_an_unreadable_template_is_a_finding(tmp_path: Path) -> None:
    """Skipping a template that can't be read would let `check config` pass
    without checking any heading, when that template is the only one."""
    path = tmp_path / ".github/pull_request_template.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"## Summary\n\xff\xfe\n")
    assert _sections.template_problems(tmp_path, [NAME]) == [
        "wfctl.json: 'change_sections' lists sections, but "
        ".github/pull_request_template.md can't be read as UTF-8 text"
    ]


# --- visible ------------------------------------------------------------------
#
# `check-body` looks for each required disclosure in this text only, so a
# disclosure an agent tucked into a comment or a collapsed block doesn't pass
# (#1109). Each case below is a form GitHub hides, or one it shows that a
# careless strip would hide.

SLUG = "decision-x"


@pytest.mark.parametrize(
    "body",
    [
        f"<!-- {SLUG} -->",
        f"intro\n<!--\n{SLUG}\n-->\n",
        f"intro\n<!-- never closed\n{SLUG}\n",
        f"<details>\n<summary>More</summary>\n\n{SLUG}\n</details>\n",
        f"<details open>\n<summary>More</summary>\n\n{SLUG}\n</details>\n",
        f'<DETAILS class="x">\n<SUMMARY>More</SUMMARY>\n\n{SLUG}\n</DETAILS>\n',
        f"<details>\n<summary>More</summary>\n\n{SLUG}\n",
        "<details>\n<summary>Outer</summary>\n<details>\n<summary>Inner</summary>\n"
        f"</details>\n{SLUG}\n</details>\n",
    ],
    ids=[
        "one-line-comment", "comment", "unclosed-comment", "details",
        "details-open", "uppercase-with-attribute", "unclosed-details", "nested",
    ],
)
def test_hidden_text_is_not_visible(body: str) -> None:
    """Each form GitHub hides from the reader, or collapses by default, so a
    disclosure placed there alone isn't one the maintainer reads."""
    assert SLUG not in _sections.visible(body)


def test_text_after_a_closed_details_block_is_visible() -> None:
    """Hiding a collapsed block must stop at its closing tag. If it ran past
    `</details>`, a disclosure written in plain view below the block would read
    as hidden, and check-body would report a body that answered it."""
    body = f"<details>\n<summary>More</summary>\n\nhidden\n</details>\n\n{SLUG}\n"
    assert SLUG in _sections.visible(body)


def test_a_summary_line_stays_visible() -> None:
    """GitHub shows a collapsed block's summary, so a disclosure written there is
    in front of the reader."""
    body = f"<details>\n<summary>Accepted {SLUG}</summary>\n\nhidden\n</details>\n"
    shown = _sections.visible(body)
    assert SLUG in shown
    assert "hidden" not in shown


@pytest.mark.parametrize(
    "quoted", ["<details>", "<!-- never closed"], ids=["details", "comment"],
)
def test_a_tag_quoted_in_a_fence_hides_nothing(quoted: str) -> None:
    """A fenced block shows its text as code, so a `<details>` or `<!--` quoted
    there opens nothing, and the text after the fence is still in view."""
    body = f"```\n{quoted}\n```\n\n{SLUG}\n"
    assert SLUG in _sections.visible(body)


@pytest.mark.parametrize(
    "quoted",
    ["`<details>`", "`<!--`", "``a `<details>` tag``"],
    ids=["details", "comment", "double-backtick"],
)
def test_a_tag_quoted_in_inline_code_hides_nothing(quoted: str) -> None:
    """Security review run 001 on #1109 (s1, s2): an inline code span shows its
    text as code too, and the skill itself writes `` `<details>` `` in running
    text. Before the fix, `visible` read the span as an opener that never
    closed and dropped the rest of the body, so a correct body failed."""
    body = f"Use a {quoted} block for method notes.\n\n{SLUG}\n"
    shown = _sections.visible(body)
    assert SLUG in shown
    assert quoted in shown


@pytest.mark.parametrize(
    "opener", ["<!--", "<details>"], ids=["comment", "details"],
)
def test_an_escaped_backtick_opens_no_code_span(opener: str) -> None:
    """Security review run 002 (s2, s3): GitHub shows `` \\` `` as a literal
    backtick, so the tag after it is live and hides what follows. Reading it
    as a code span kept the hidden text visible to `check-body`."""
    closer = "-->" if opener == "<!--" else "</details>"
    body = f"Text \\`{opener}\\` x\n{SLUG}\n{closer}\nAfter.\n"
    assert SLUG not in _sections.visible(body)


@pytest.mark.parametrize("slashes", [1, 3], ids=["one", "three"])
def test_an_odd_run_of_backslashes_escapes_the_backtick(slashes: int) -> None:
    """Security review run 003 (s1, s2): CommonMark escapes a backtick after
    an odd run of backslashes, so the comment after it is live."""
    escape = "\\" * slashes
    body = f"Text {escape}`<!--{escape}` x\n{SLUG}\n-->\nAfter.\n"
    assert SLUG not in _sections.visible(body)


@pytest.mark.parametrize(
    "opener", ["<!--", "<details>"], ids=["comment", "details"],
)
def test_a_backtick_in_an_html_attribute_opens_no_code_span(opener: str) -> None:
    """Security review run 005 (s2, s3): CommonMark reads a raw HTML tag first
    when its `<` comes before the backtick, so a backtick in an attribute value
    opens no code span. Pairing it with a later backtick masked the tag after
    it, and the text that tag hides counted as visible."""
    closer = "-->" if opener == "<!--" else "</details>"
    body = f'Intro <a title="`">{opener}` x\n{SLUG}\n{closer}\nAfter.\n'
    assert SLUG not in _sections.visible(body)


@pytest.mark.parametrize(
    "opener", ["<!--", "<details>"], ids=["comment", "details"],
)
def test_a_tag_with_backticks_in_two_attributes_opens_no_code_span(opener: str) -> None:
    """Code review run 005 (c2): the open-tag search started inside the tag
    after the first skip, so a second attribute's backtick paired with a later
    one and masked the opener between them."""
    closer = "-->" if opener == "<!--" else "</details>"
    body = f'<b title="`" alt="`">{opener}` x\n{SLUG}\n{closer}\nAfter.\n'
    assert SLUG not in _sections.visible(body)


@pytest.mark.parametrize(
    "line",
    [
        "When n<k `</details>` stays code.",
        'A <span title="`</details>`">t</span> quote.',
    ],
    ids=["incomplete-tag", "quoted-attribute"],
)
def test_a_closer_after_an_open_tag_closes_nothing(line: str) -> None:
    """Code review run 005 (c1, c2): the fix for a backtick in an attribute
    left the span after an unclosed `<x` unmasked, so a `</details>` GitHub
    shows as code or attribute text ended the collapsed block early."""
    body = f"<details><summary>s</summary>\n\n{line}\n\n{SLUG}\n\n</details>\n"
    assert SLUG not in _sections.visible(body)


def test_a_closer_on_the_middle_line_of_a_wrapped_span_closes_nothing() -> None:
    """Code review run 005 (c3): only a line with an unpaired backtick was in
    doubt, so a span wrapped over three lines left its middle line's closer
    live."""
    body = f"<details>\nhidden\n\n`a\nx </details>\nb`\n\n{SLUG}\n"
    assert SLUG not in _sections.visible(body)


def test_a_tab_indented_fence_under_a_list_item_is_code() -> None:
    """Code review run 005 (c1): the deep-fence pattern matched spaces only,
    so a tab-indented fence was never found and its closer stayed live."""
    body = (
        "<details><summary>s</summary>\n\n- a\n\n\t```\n\t</details>\n\t```\n\n"
        f"{SLUG}\n\n</details>\n"
    )
    assert SLUG not in _sections.visible(body)


def test_a_list_item_with_five_spaces_after_its_marker_starts_code() -> None:
    """Code review run 005 (c2): CommonMark puts the content column one past
    the marker when five or more spaces follow it, so the continuation line
    is code. Counting every space put the column too far right."""
    body = (
        "<details><summary>s</summary>\n\n-     code line\n      </details>\n\n"
        f"{SLUG}\n\n</details>\n"
    )
    assert SLUG not in _sections.visible(body)


@pytest.mark.parametrize(
    "body",
    [
        f"- <details>\n  `<details>` x\n  </details>\n  {SLUG}\n  </details>\n",
        f"> <div>\n> `<details>` {SLUG}\n",
        f"Notes on a `flag\n`<details>` x\n{SLUG}\n</details>\nend\n",
    ],
    ids=["list-item-html-block", "blockquote", "wrapped-span"],
)
def test_an_opener_in_a_span_on_a_line_in_doubt_stays_live(body: str) -> None:
    """Security review run 006 (s2): spans were masked whole before the line's
    doubt was read, so an opener GitHub reads as live was taken for code and
    the text it hides counted."""
    assert SLUG not in _sections.visible(body)


def test_a_closer_in_a_span_on_a_lone_tag_line_closes_nothing() -> None:
    """Security review run 006 (s3): a lone inline tag marks the lines after
    it as raw HTML, even where it continues a paragraph and GitHub shows the
    backticks as a code span. The quoted closer there ended the block early."""
    body = (
        "<details>\n<summary>Notes</summary>\n\nSupporting detail\n<br>\n"
        f"`</details>` {SLUG}\n</details>\n"
    )
    assert SLUG not in _sections.visible(body)


def test_a_closer_in_a_quoted_attribute_closes_nothing() -> None:
    """Security review run 006 (s1): a `</details>` inside an attribute value
    is text to GitHub, and it closed the block for `visible()`."""
    body = f'<details>\n\nA <span title="</details>">t</span> x\n\n{SLUG}\n\n</details>\n'
    assert SLUG not in _sections.visible(body)


@pytest.mark.parametrize(
    "opener", ["``` aa ```", "    ``` x`y"], ids=["top-level", "deep"],
)
def test_a_backtick_in_a_fences_info_string_opens_no_fence(opener: str) -> None:
    """Code review run 006 (c1, c2): GitHub reads that line as a paragraph,
    so the `<details>` after it is live. The walk read a fence there and
    masked the opener."""
    lead = "- a\n\n" if opener.startswith(" ") else ""
    body = f"{lead}{opener}\n<details>\n{SLUG}\n</details>\n\n```\nx\n```\n"
    assert SLUG not in _sections.visible(body)


def test_a_summary_inside_another_element_stays_hidden() -> None:
    """Code review run 006 (c1): a browser shows only the block's own
    `<summary>` child. One inside a `<div>` is collapsed content, and the
    widget shows its default label."""
    body = f"<details>\n<div><summary>{SLUG}</summary></div>\n</details>\n"
    assert SLUG not in _sections.visible(body)


def test_a_long_line_of_spans_after_an_open_tag_reads_in_linear_time() -> None:
    """Code review run 006 (c1, c3): each span searched the line from its
    start for an open tag, so a body at GitHub's 65,536-character cap took
    seconds."""
    assert _growth(lambda n: "<a " + "`x` " * n, 2000) < 8


def test_a_span_starting_inside_a_comment_hides_nothing_after_it() -> None:
    """Security review run 007 (s1): a backtick inside one comment paired with
    one inside a later comment, and masking that span hid the second
    comment's opener from the strip. GitHub reads the first comment first, so
    both comments render as nothing."""
    body = f"Note <!-- a `b --> x <!-- c` {SLUG} -->\n"
    assert SLUG not in _sections.visible(body)


def test_quoting_a_comment_opener_in_running_text_hides_nothing() -> None:
    """Code review run 007 (c3): e8bcf009 read every position after a quoted
    `` `<!--` `` as inside a comment, so each later span's `<details>` stayed
    live and the rest of the body read as hidden. GitHub reads the span
    first, since its backtick comes before the `<`."""
    body = f"Use `<!--` to open a comment and `<details>` to fold one.\n\n{SLUG}\n"
    assert SLUG in _sections.visible(body)


@pytest.mark.parametrize(
    "body",
    [
        f"Note <!-- a > `b --> x <!-- c` {SLUG} -->\n",
        f'Note <a title="x>y `b"> x <!-- c` {SLUG} -->\n',
        f'<details>\n<a title="a>b </details>"> {SLUG}\n</details>\n',
    ],
    ids=["gt-in-comment", "gt-in-attribute-span", "gt-in-attribute-closer"],
)
def test_a_gt_inside_a_comment_or_quoted_attribute_ends_nothing(body: str) -> None:
    """Code review run 007 (c1): any `>` ended the open tag or comment, but a
    comment ends only at `-->` and a quoted attribute value can hold `>`."""
    assert SLUG not in _sections.visible(body)


@pytest.mark.parametrize(
    "lead",
    ["See [log](https://x/y`z) for details", "See <?x `y ?> for details"],
    ids=["link-destination", "processing-instruction"],
)
def test_a_backtick_in_a_link_or_instruction_opens_no_span(lead: str) -> None:
    """Code review run 007 (c2): GitHub reads the link or `<?…?>` first, so
    its backtick opens no span and the `<details>` after it is live."""
    body = f"{lead} <details><summary>More</summary> `\n\n{SLUG}\n"
    assert SLUG not in _sections.visible(body)


@pytest.mark.parametrize(
    "line",
    [f"text </details foo> {SLUG}", f"see </details/> {SLUG}", f"[r]: </details>\n{SLUG}"],
    ids=["attribute", "slash", "reference-definition"],
)
def test_a_malformed_or_hidden_closer_closes_nothing(line: str) -> None:
    """Security review run 008 (s1): CommonMark allows no attribute and no
    slash on a closing tag, so GitHub shows those as text, and it hides a
    link reference definition whole. Each read as a closer."""
    body = f"<details>\n<summary>x</summary>\n\n{line}\n\n</details>\n"
    assert SLUG not in _sections.visible(body)


@pytest.mark.parametrize(
    "lead", ["- a\n  - b\n\n", "1.  item\n\n"], ids=["nested-item", "wide-marker"],
)
def test_an_html_block_indented_under_a_list_item_keeps_its_opener_live(lead: str) -> None:
    """Security review run 008 (s2): a `<div>` indented four spaces under a
    list item whose content starts at column 4 opens an HTML block on GitHub,
    so the backticks after it are text and the `<details>` is live. The walk
    reads block tags only within three spaces of the margin."""
    body = f"{lead}    <div>\n    `<details>` {SLUG}\n    </div>\n"
    assert SLUG not in _sections.visible(body)


@pytest.mark.parametrize(
    "lead",
    ["See <http://a`b>", "Mail <a`b@c.d>", "See <![CDATA[`]]>", "See <!X `>"],
    ids=["uri-autolink", "email-autolink", "cdata", "declaration"],
)
def test_a_backtick_in_an_autolink_cdata_or_declaration_opens_no_span(lead: str) -> None:
    """Code review run 008 (c2, c3): GitHub reads each of these first, so its
    backtick opens no span and the `<details>` after it is live."""
    body = f"{lead} <details> `x`\n\n{SLUG}\n"
    assert SLUG not in _sections.visible(body)


@pytest.mark.parametrize(
    "body",
    [
        "Dropped the stray <!-- from the template.\n\n<details>\n<summary>Log</summary>\n\n"
        f"noise\n\n<!-- end -->\n\n{SLUG}\n",
        "Escaped \\<!-- here.\n\n<details>\n<summary>Log</summary>\n\n"
        f"noise\n\n<!-- end -->\n\n{SLUG}\n",
        f"Note <!--> <details> --> {SLUG}\n",
        f"Note <!---> <details> --> {SLUG}\n",
        f"<!-- a --!> <details> b -->\n\n{SLUG}\n",
    ],
    ids=["stray-opener", "escaped-opener", "empty-comment", "empty-comment-dash", "bang-closer"],
)
def test_a_comment_ends_where_github_ends_it(body: str) -> None:
    """Code review run 008 (c1): an inline `<!--` with no `-->` before the
    paragraph ends is text, and so is an escaped one, so a later `-->` closes
    nothing. `<!-->` and `<!--->` are whole comments, and `--!>` ends one.
    Each paired with a later `-->` and removed a live `<details>`."""
    assert SLUG not in _sections.visible(body)


def test_a_summary_on_the_openers_own_line_stays_visible() -> None:
    """A `<details>` in running text closes its paragraph in the browser, so
    the `<summary>` after it is the block's first child and shows. The first
    cut of the markdown-it-py reader compared the two tags' HTML pieces rather
    than the paragraph they share, and dropped the summary."""
    shown = _sections.visible(f"text <details><summary>{SLUG}</summary> hid </details> after\n")
    assert SLUG in shown
    assert "hid" not in shown


def test_a_nul_byte_in_the_body_closes_no_block() -> None:
    """Security review run 003 (s3): the mask character is NUL, so a NUL the
    author wrote came back as `<` and `\\x00/details>` closed the block."""
    body = f"<details>\n\x00/details>\n{SLUG}\n</details>\nAfter.\n"
    assert SLUG not in _sections.visible(body)


@pytest.mark.parametrize(
    "body",
    [
        f"<!-- hidden -\x00->\n{SLUG}\n",
        f"<details>\n</det\x00ails>\n{SLUG}\n</details>\nAfter.\n",
        "Accepted `decision\x00-x`.\n",
    ],
    ids=["comment closer", "details closer", "split slug"],
)
def test_a_nul_byte_joins_nothing(body: str) -> None:
    """Security review run 004 (s1, s2, s3): GitHub reads a NUL as U+FFFD, so
    a NUL inside `-->`, `</details>`, or a slug leaves each one broken.
    Deleting it joined the two halves into something GitHub never shows."""
    assert SLUG not in _sections.visible(body)


def test_a_self_closing_details_tag_still_opens_a_block() -> None:
    """Code review run 001 (c1, c2, c3): a browser opens `<details/>` as a
    collapsed block, so the text after it stays hidden on GitHub."""
    body = f"<details/>\n{SLUG}\n</details>\nAfter.\n"
    assert SLUG not in _sections.visible(body)


def test_a_fence_nested_in_a_list_hides_nothing() -> None:
    """Code review run 001 (c3): a fence indented four spaces under a nested
    list item is code on GitHub, so a `<details>` quoted in it opens nothing.
    Before the fix, every disclosure after it read as missing."""
    body = (
        "- item\n\n  - nested\n\n    ```html\n    <details>\n    ```\n\n"
        f"{SLUG}\n"
    )
    assert SLUG in _sections.visible(body)


_F = "```"


@pytest.mark.parametrize(
    "body",
    [
        f"Intro:\n\n    {_F}\n    x\n\n<details>\n\n{SLUG}\n\n</details>\n",
        f"- item\n\n    {_F}\n    code\n\nback at margin\n\n<details>\n{SLUG}\n</details>\n",
        f"Summary\n\n    {_F}\n\nDone.\n\n<details>\n{SLUG}\n</details>\n",
        f"1. item\n\n    {_F}\n    <x>\n   {_F}\n\n<details>\n{SLUG}\n</details>\n",
        f"- item\n  {_F}\n  code\n\nback\n\nreason <!-- {SLUG} --> end\n",
        f"- item\n  {_F}\n\nback <!-- {SLUG} -->\n\n{_F}\n",
    ],
    ids=[
        "indented fence never closes",
        "list fence ends with its item",
        "one indented fence line",
        "closer less indented than opener",
        "shallow list fence ends with its item",
        "walk closes a fence GitHub ended",
    ],
)
def test_a_fence_that_ends_with_its_container_masks_nothing_after_it(body: str) -> None:
    """Code review run 002 (c1, c2, c3): GitHub ends a fence nested in a list
    when the list item ends, and an indented block at the first line indented
    less. A fence read as running past that point masked a live `<details>` or
    comment after it, so a hidden disclosure counted. A fence now masks only
    when it closes with nothing inside it indented less than its opener."""
    assert SLUG not in _sections.visible(body)


def test_a_code_span_in_a_div_block_is_raw_html() -> None:
    """Code review run 002 (c3): GitHub reads a `<div>` block as raw HTML up to
    the next blank line, so backticks there are plain text and a `<details>`
    between them opens a collapsed block."""
    body = f"<div>\n`<details>`\n{SLUG}\n`</details>`\n</div>\n"
    assert SLUG not in _sections.visible(body)


def test_a_code_span_inside_a_pre_block_is_raw_html() -> None:
    """Security review run 003 (s3): GitHub reads a `<pre>` block as raw HTML,
    so backticks there are literal and the tag between them is live."""
    body = f"<pre>`<!--` x\n{SLUG}\n--> y</pre>\n\nAfter.\n"
    assert SLUG not in _sections.visible(body)


def test_only_the_outer_blocks_own_summary_stays_visible() -> None:
    """Security review run 002 (s3): GitHub shows only the outer block's
    summary, so a `<summary>` belonging to a nested block stays hidden."""
    body = f"<details>\n<details><summary>{SLUG}</summary>\nx\n</details>\n</details>\nAfter.\n"
    assert SLUG not in _sections.visible(body)


def test_a_required_heading_after_an_inline_comment_opener_still_counts() -> None:
    """The same span ahead of a `change_sections` heading left `_section`
    finding no heading at all."""
    body = "Quote `<!--` here.\n\n## Needs a spec?\nNo, it moves no boundary.\n"
    assert _sections._section(body, "Needs a spec?") is not None


def test_a_commented_heading_after_a_fenced_comment_opener_still_counts() -> None:
    """Plan review PR-026: `_section` stripped comments across fences, so an
    unclosed `<!--` quoted in a fence hid every heading after it, and a body
    that answered the section read as missing it."""
    body = _body(f"```\n<!-- never closed\n```\n\n## {NAME}\nNo, small change.\n")
    assert _sections.body_findings(body, [NAME]) == []


def test_a_required_section_inside_details_is_missing() -> None:
    """The issue asks that no required answer sit in a collapsed block, since
    the maintainer doesn't see it without expanding the block. A heading there
    has to read as missing, or check-body passes a body whose answer is
    hidden."""
    body = _body(
        f"<details>\n<summary>More</summary>\n\n## {NAME}\nNo, small change.\n</details>\n"
    )
    assert _sections.body_findings(_sections.visible(body), [NAME]) == [MISSING]


def test_a_stray_closing_details_tag_hides_nothing() -> None:
    """Gap analysis on #1109. A `</details>` with no opener before it, such as
    one left behind when an author deleted the block's first line, closes
    nothing, so the text around it stays visible."""
    body = "Before.\n</details>\nThe agent accepted `x`.\n"
    assert "The agent accepted `x`." in _sections.visible(body)
    assert "Before." in _sections.visible(body)


def test_a_template_whose_listed_section_sits_in_a_collapsed_block_is_named(
    tmp_path: Path,
) -> None:
    """Code review run 003 (c2): `check-body` reads a body's visible text, so a
    listed heading the template keeps inside `<details>` fails every PR written
    from it. `check config` now reads the template the same way."""
    _template(
        tmp_path, ".github/pull_request_template.md",
        f"<details>\n<summary>More</summary>\n\n## {NAME}\n\n</details>\n",
    )
    assert _sections.template_problems(tmp_path, [NAME]) == [
        f"wfctl.json: 'change_sections' lists \"{NAME}\", which "
        ".github/pull_request_template.md doesn't have"
    ]


@pytest.mark.parametrize(
    "body",
    [
        f"<div>\n{_F}\n<details>\n{SLUG}\n</details>\n{_F}\n</div>\n",
        f"<div>\n    {_F}\n    <details>\n    {_F}\n{SLUG}\n</div>\n",
        f"Para\n    ~~~\n    <details>\n    ~~~\n\n{SLUG}\n\n</details>\n",
    ],
    ids=["fence in a div block", "deep fence in a div block", "deep fence after a paragraph"],
)
def test_a_fence_github_reads_as_html_or_text_masks_nothing(body: str) -> None:
    """Code review run 003 (c1, c2): GitHub reads a `<div>` block as raw HTML,
    and a deep fence line right after a paragraph as more of the paragraph, so
    a `<details>` in either is live. Masked as code, it let a hidden disclosure
    count."""
    assert SLUG not in _sections.visible(body)


@pytest.mark.parametrize(
    "closer",
    ["    </details>", "\\</details>", f"> {_F}\n> </details>\n> {_F}"],
    ids=["indented", "escaped", "fenced in a blockquote"],
)
def test_a_closer_github_may_show_as_text_closes_nothing(closer: str) -> None:
    """Code review run 003 (c3): leaving a tag live is the safe reading only for
    an opener. A `</details>` GitHub shows as text, read as live, ended the
    collapsed block early, so a disclosure GitHub hides counted."""
    body = f"<details>\n<summary>s</summary>\n\n{closer}\n\n{SLUG}\n</details>\n"
    assert SLUG not in _sections.visible(body)


def test_a_body_of_unclosed_deep_fences_reads_in_linear_time() -> None:
    """Code review run 003 (c1, c3): each unclosed deep fence searched to the end
    of the body for a closer, so a 64 KB body of them took about a minute."""
    assert _growth(lambda n: "    ```a\n" * n, 500) < 8


@pytest.mark.parametrize(
    "body",
    [
        f"<div>\n{_F}\na\n{_F}\n</div>\n\n<details>\n{SLUG}\n</details>\n\n{_F}\ncode\n{_F}\n",
        f"<details>\n<summary>s</summary>\n\nx\n\n\t</details>\n\n{SLUG}\n</details>\n",
        f"<details>\n<summary>s</summary>\n\ntext `a\nfoo </details>` b\n\n{SLUG}\n</details>\n",
    ],
    ids=["closing fence in a div block", "tab-indented closer", "closer in a wrapped span"],
)
def test_a_hidden_disclosure_found_in_round_four_stays_hidden(body: str) -> None:
    """Code review run 004 (c1, c3): a closed fence in a `<div>` block had its
    closing line read as a new opener, a tab counted as no indent, and a code
    span wrapped across a line left its `</details>` live. Each let a
    disclosure GitHub keeps collapsed count."""
    assert SLUG not in _sections.visible(body)


@pytest.mark.parametrize(
    "body",
    [
        f"- a\n\n    <details>\n    <summary>s</summary>\n\n    hid\n\n    </details>\n\n{SLUG}\n",
        f"<details>\n<summary>s</summary>\nhid\n    </details>\n\n{SLUG}\n",
        f"Text\n\n    <details>x</details>\n\n{SLUG}\n",
    ],
    ids=["collapsed block in a list item", "closer in its own HTML block", "opener and closer on one line"],
)
def test_text_after_a_closed_indented_block_stays_visible(body: str) -> None:
    """Code review run 004 (c1, c2): every closer indented four spaces was read
    as code, so a collapsed block under a list item, or one GitHub reads as
    HTML, never closed and every disclosure after it read as missing."""
    assert SLUG in _sections.visible(body)


@pytest.mark.parametrize(
    "body",
    [
        f"<details><summary>Notes</summary>\n<table><tr><td>x</td></tr>\n</details>\n\nRecords: {SLUG}\n",
        f"<details>\n<summary>s</summary>\n<table><tr><td>\n</details>\n\n{SLUG}\n",
        f"<details>\n<summary>s</summary>\n<object>\n</details>\n\n{SLUG}\n",
        f"<details>\n<summary>s</summary>\n<template>\n</details>\n\n{SLUG}\n",
        f"<details>\n<summary>s</summary>\n<select>\n</details>\n\n{SLUG}\n",
    ],
    ids=["unclosed table", "unclosed cell", "object", "template", "select"],
)
def test_a_closer_inside_an_unclosed_table_or_object_closes_nothing(body: str) -> None:
    """Security review run 009 (s2): a browser ignores `</details>` while a
    table, a cell, an `<object>`, a `<template>`, or a `<select>` opened inside
    the block is still open, so the text after it stays collapsed. Every
    closer ended the block, and a disclosure GitHub hides counted."""
    assert SLUG not in _sections.visible(body)


@pytest.mark.parametrize(
    "body",
    [
        f"<details>\n\n| a | b |\n|---|---|\n| x | </details> |\n\n{SLUG}\n",
        f"| <details>`</details>` {SLUG} | </details> |\n|---|---|\n",
    ],
    ids=["closer in a cell", "closer quoted in an earlier cell"],
)
def test_a_closer_in_a_table_cell_closes_only_its_own_cells_block(body: str) -> None:
    """Security review run 009 (s1): a `</details>` in a markdown table cell
    ended a block opened outside the table, though GitHub keeps the text after
    it collapsed. A later cell was also placed at the first match in its row,
    so its closer could land on a quoted one in an earlier cell's code span."""
    assert SLUG not in _sections.visible(body)


def test_a_closed_table_inside_a_block_lets_its_closer_through() -> None:
    """The fix for run 009 must not keep a block open past an ordinary closed
    table, or every disclosure after a collapsed table reads as missing."""
    body = f"<details>\n<summary>s</summary>\n<table><tr><td>x</td></tr></table>\n</details>\n\n{SLUG}\n"
    assert SLUG in _sections.visible(body)


def test_a_block_opened_and_closed_in_one_cell_hides_only_that_cell() -> None:
    """A `<details>` that opens and closes inside one cell is an ordinary
    collapsed block, so the text after the table stays visible."""
    body = f"| <details>hid</details> | b |\n|---|---|\n\n{SLUG}\n"
    assert SLUG in _sections.visible(body)


_FILTERED = ["script", "style", "textarea", "title", "xmp", "iframe", "noembed", "noframes", "plaintext"]


@pytest.mark.parametrize("closed", [True, False], ids=["closed", "unclosed"])
@pytest.mark.parametrize("tag", _FILTERED)
def test_a_comment_or_block_after_a_filtered_tag_stays_hidden(tag: str, closed: bool) -> None:
    """Security review run 011 (s1, s2, s3): GitHub's tagfilter escapes these
    nine tags, so they show as text and a comment or `<details>` after one
    still hides what it wraps. Run 010 read them as a browser's raw-text
    elements and skipped to their closer, so the hidden text counted."""
    closer = f"</{tag}>" if closed else ""
    comment = f"Use a <{tag}> here. <!-- {SLUG} --> {closer}\n"
    block = f"The form uses a <{tag}> field.\n\n<details><summary>R</summary>\n\n{SLUG}\n\n</details>\n{closer}\n"
    assert SLUG not in _sections.visible(comment)
    assert SLUG not in _sections.visible(block)


@pytest.mark.parametrize("tag", _FILTERED)
def test_a_comment_in_a_filtered_tags_attribute_stays_hidden(tag: str) -> None:
    """GitHub escapes only the filtered tag's `<`, so a comment quoted in its
    attribute reaches the browser as a comment. Read as a tag, the comment
    sat inside an attribute value and counted."""
    body = f'A <{tag} title="<!-- {SLUG} -->"> field.\n'
    assert SLUG not in _sections.visible(body)


@pytest.mark.parametrize("tag", ["script", "textarea", "style", "title", "xmp"])
def test_a_closer_after_a_filtered_tag_still_closes_its_block(tag: str) -> None:
    """GitHub shows a filtered tag as text, so a `</details>` after it ends
    the block. Run 010 kept the block open, which refused a body whose
    disclosure a reader can see."""
    body = f"<details>\n<{tag}></details></{tag}>\n\n{SLUG}\n"
    assert SLUG in _sections.visible(body)


def test_a_lowercase_declaration_before_an_opener_hides_no_opener() -> None:
    """Security review run 010 (s1): markdown-it-py follows CommonMark 0.31,
    which reads `<!x ...>` as one declaration, but GitHub shows `<!x` as text
    and opens the `<details>` after it. The opener was lost, so the block's
    contents counted."""
    body = f"Note <!x <details><summary>Review</summary>\n\n{SLUG}\n\n</details>\n"
    assert SLUG not in _sections.visible(body)


@pytest.mark.parametrize(
    "inner",
    ["<svg><desc>", "<svg><foreignObject>", "<math><mi>", "<math><mtext>"],
)
def test_a_closer_inside_an_open_svg_or_math_text_element_closes_nothing(inner: str) -> None:
    """Security review run 010 (s1, s2): SVG's `<desc>` and `<foreignObject>`,
    and MathML's text elements, bound a browser's search for an open
    `<details>` the way a table cell does, so the closer is ignored. SVG's
    `<title>` would too, but GitHub escapes every `<title>` as text."""
    body = f"<details>{inner}</details>{SLUG}\n"
    assert SLUG not in _sections.visible(body)


@pytest.mark.parametrize("pipes", [1, 40])
def test_escaped_pipes_in_a_cell_keep_its_block_hidden(pipes: int) -> None:
    """Security review run 010 (s2): markdown-it-py gives a cell's text with
    each `\\|` turned into `|`, so the cell wasn't found in its row and every
    cut landed to the left of where it belonged. The end of a collapsed block
    then stayed in the visible text."""
    body = "| a " + "\\|" * pipes + f" <details>{SLUG}</details> | z |\n|---|---|\n"
    assert SLUG not in _sections.visible(body)


def test_text_after_escaped_pipes_and_a_closed_block_stays_visible() -> None:
    """The fix for run 010 must still place a cell's later text correctly, so
    a disclosure after a closed block in the same cell counts."""
    body = "| a \\| b <details>hid</details> " + SLUG + " | z |\n|---|---|\n"
    assert SLUG in _sections.visible(body)


@pytest.mark.parametrize(
    "body",
    [
        f"> > > > > > > > \x00 <!--{SLUG}-->\n",
        f"- - - - - - \x00 <!--{SLUG}-->\n",
        "para\n" + " " * 40 + f"\x00 <!-- {SLUG} -->\n",
        "> > > > > > \x00 <details>\n>\n> " + SLUG + "\n",
    ],
    ids=["nested quote", "nested list", "indented continuation", "block in a quote"],
)
def test_a_nul_byte_after_container_markers_keeps_hidden_text_hidden(body: str) -> None:
    """Security review run 012 (s1, s3): markdown-it-py reads a NUL as U+FFFD
    before it parses, but the body kept the NUL, so the line's text wasn't
    found in its source and every cut on it landed left by the width of the
    quote markers or indent. A comment narrower than that stayed visible."""
    assert SLUG not in _sections.visible(body)


def test_a_comment_after_a_source_tag_stays_hidden() -> None:
    """Security review run 012 (s2): GitHub's list of tags that start an HTML
    block has `source`, which CommonMark 0.31 dropped. On GitHub the line is
    raw HTML and the back-quoted comment is live, so it hides the slug."""
    body = f"<source> `<!--` {SLUG} `-->`\n"
    assert SLUG not in _sections.visible(body)


def test_a_back_quoted_closer_after_a_search_tag_closes_nothing() -> None:
    """Security review run 012 (s2): CommonMark 0.31 added `search` to its
    block tags and GitHub didn't. On GitHub the line is a paragraph, so the
    back-quoted `</details>` is code and the slug stays collapsed."""
    body = f"<details>\n\n<search> `</details>` {SLUG}\n"
    assert SLUG not in _sections.visible(body)


def test_a_comment_line_over_a_delimiter_row_stays_a_comment() -> None:
    """Code review run 009 (c1): GitHub reads a table header only from a
    paragraph line, but the table rule ran before the HTML block rule, so a
    `<!--` line with a pipe became a table cell and the text after it
    counted."""
    body = f"Intro\n\n<!-- note | x\n|---|---|\n\n## Spec\n{SLUG}\n"
    assert SLUG not in _sections.visible(body)


@pytest.mark.parametrize("opener", ["<div><?", "<div><!x", "<div x"], ids=["processing", "declaration", "tag"])
def test_a_piece_left_open_ends_at_the_markup_github_adds_after_it(opener: str) -> None:
    """Code review run 009 (c1): GitHub writes `<p>` and other markup between
    blocks, and a bogus comment or a tag left open ends at its `>`. Read as
    one text, the open piece ran into the next block and swallowed its
    `<details>` opener, so the block's contents counted."""
    body = f"{opener}\n\nText\n\n<details>\n\n{SLUG}\n\n</details>\n"
    assert SLUG not in _sections.visible(body)


def test_a_comment_opened_in_a_summary_runs_past_it() -> None:
    """Code review run 009 (c1): the summary was cleaned by reading its slice
    on its own, which closed a comment GitHub keeps open to the end of the
    body."""
    body = f"<details><summary>a <!-- x\n\n{SLUG}\n"
    assert SLUG not in _sections.visible(body)


def test_a_body_of_many_inline_tags_reads_in_linear_time() -> None:
    """Code review run 009 (c1, c2, c3): each tag looked up its piece by
    scanning every piece before it, so a body of inline tags at GitHub's
    65,536-character cap took about 19 seconds."""
    assert _growth(lambda n: "<b>x</b> " * n, 500) < 8


@pytest.mark.parametrize("underline", ["---", "==="])
def test_a_table_above_a_setext_underline_stays_a_table(underline: str) -> None:
    """Code review run 010 (c2, c3): the table rule ran after the setext
    heading rule, so a table with a `---` or `===` line below it read as a
    heading. A `</details>` in one of its cells then closed the block, while
    GitHub renders a table and keeps the text after the closer collapsed."""
    body = f"<details>\n\n| a |\n|---|\n| </details> |\n{underline}\n\n{SLUG}\n</details>\n"
    assert SLUG not in _sections.visible(body)


def test_a_closer_in_a_header_cell_above_a_rule_closes_nothing() -> None:
    """Code review run 010 (c3): the same reorder made a header row with a
    closer in it, followed later by a `---` line, read as a heading."""
    body = f"<details>\n\nx | </details> {SLUG}\n--|--\nfoo\n---\n"
    assert SLUG not in _sections.visible(body)


def test_a_summary_after_space_inside_bold_text_is_hidden() -> None:
    """Code review run 010 (c1): a browser rebuilds an open `<strong>` inside
    the block, and with any text before `<summary>` the summary lands inside
    it. GitHub then shows its default "Details" label, not the summary."""
    body = f"**Note <details> <summary>{SLUG}</summary>body</details>**\n"
    assert SLUG not in _sections.visible(body)


def test_an_unclosed_summary_tag_shows_no_text() -> None:
    """Code review run 010 (c2): a `<summary` with no `>` was read as a
    summary that ran to the body's last character, which then counted."""
    body = "<details><summary title='a\n\nhidden text Z"
    assert "Z" not in _sections.visible(body)


def test_a_cell_of_many_escaped_pipes_reads_in_linear_time() -> None:
    """Code review run 010 (c2): each inline tag in a table cell counted the
    escaped pipes before it one at a time, so a 65,000-character cell took
    about 11 seconds."""
    assert _growth(lambda n: "| a |\n|---|\n| " + "\\|<b>" * n + " |\n", 1000) < 8


def test_many_summaries_between_comments_read_in_linear_time() -> None:
    """Code review run 010 (c3): each block's summary scanned every comment in
    the body, so doubling a body of blocks and comments took four times as
    long. A local file passed to check-body has no length cap."""
    assert _growth(lambda n: "<details><summary>s</summary></details>\n<!-- c -->\n" * n, 500) < 8


@pytest.mark.parametrize("piece", ["<!X  ", "<![CDATA[ "], ids=["declaration", "cdata"])
def test_a_declaration_after_an_open_comment_is_text(piece: str) -> None:
    """Code review run 010 (c1): after a `<!--` that never closes, GitHub shows
    a later declaration or CDATA section in the same paragraph as text. Read
    as markup, it swallowed the `<details>` opener after it, and the block's
    contents counted."""
    body = f"a <!--{piece}<details>\n{SLUG}\n"
    assert SLUG not in _sections.visible(body)


def test_a_declaration_before_an_open_comment_in_link_text_stays_hidden() -> None:
    """Code review run 011 (c1): markdown-it-py scans a link's text once to
    find its end and then reads it again with the same state. The scan marked
    the paragraph at the open `<!--`, so on the second read the declaration
    before it was text, while GitHub hides it."""
    assert SLUG not in _sections.visible(f"[<!X {SLUG}> <!-- z](u)\n")


def _growth(make: "Callable[[int], str]", n: int) -> float:
    """How much longer `visible` takes on a body four times as long.

    A fixed time limit passed a quadratic reader at the size tested (code
    review run 011, c2 and c3), and failed a linear one on a slow CI machine,
    where a read that takes 0.1 seconds locally took 2 seconds against a
    1-second limit (#1152). So these tests compare two sizes instead. A
    linear reader takes about 4 times as long, and a quadratic one about 16.

    Each test picks the smaller size so that the reader it guards, made
    quadratic again, takes a few seconds at the larger one, and the current
    reader takes a few milliseconds at the smaller one, well above the 1 ms
    floor below.

    Each size is timed three times with garbage collection off, and the
    fastest counts. One timing failed a linear reader twice on CI's full 3.13
    run, with ratios of 33 and 19 (#1152).
    """
    import gc
    import time

    def timed(size: int) -> float:
        body = make(size)
        took = []
        for _ in range(3):
            gc.collect()
            gc.disable()
            try:
                started = time.perf_counter()
                _sections.visible(body)
                took.append(time.perf_counter() - started)
            finally:
                gc.enable()
        return min(took)

    return timed(4 * n) / max(timed(n), 1e-3)


def test_many_summaries_read_in_linear_time() -> None:
    """Code review run 011 (c2, c3): each outermost block copied the rest of
    the tag list, and the HTML pieces were joined one append at a time."""
    assert _growth(lambda n: "<details><summary>s</summary></details>\n<!-- c -->\n" * n, 4000) < 8


def test_comments_closed_by_the_bang_closer_read_in_linear_time() -> None:
    """Code review run 011 (c2): each `<!--` searched to the end of the body
    for a `-->` that never came, when every comment closed with `--!>`."""
    assert _growth(lambda n: "<!-- a --!>\n" * n, 4000) < 8


@pytest.mark.parametrize(
    "piece",
    ["x <!-- a ", "[<!--x](y) ", "x <? a ", "x <![CDATA[ a "],
    ids=["comment", "comment-in-link-text", "processing", "cdata"],
)
def test_many_unclosed_openers_in_one_paragraph_read_in_linear_time(piece: str) -> None:
    """Code review run 012 (c1, c2, c3): markdown-it-py's inline HTML rule
    searched the rest of the body for a closer at each opener that never
    closed, so a body four times as long took about 15 times as long. A local
    file passed to check-body has no length cap."""
    assert _growth(lambda n: piece * n, 1500) < 8


@pytest.mark.parametrize(
    "before",
    [
        "<details><summary>s</summary>x</details>",
        "Some text <details>x</details>",
        "<!-- c -->",
    ],
    ids=["block", "inline", "comment"],
)
def test_text_after_hidden_markup_on_its_line_is_not_a_heading(before: str) -> None:
    """CodeRabbit on PR #1146: cutting the hidden part moved the rest of its
    line to the start of a line, so `check-body` read a section heading that
    GitHub shows as plain text."""
    body = _body(f"{before} ## {NAME}\nNo, small change.\n")
    assert _sections._section(_sections.visible(body), NAME) is None


def test_a_wide_table_row_reads_in_linear_time() -> None:
    """CodeRabbit on PR #1146: each cell copied its whole source row, so one
    wide row took quadratic time. The cells are long, so the copying outweighs
    the parsing at a size the test can afford."""
    cell = "a" * 400 + "|"
    assert _growth(lambda n: "|" + cell * n + "\n|" + "-|" * n + "\n|" + cell * n + "\n", 1000) < 6
