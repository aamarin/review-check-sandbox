"""`check-body` counts a required disclosure only where the reader sees it.

#1109 has PR bodies collapse supporting detail into `<details>` blocks. Before
it, every disclosure finder but the `change_sections` one searched the raw
body, so an agent could satisfy the check with a record slug or a sign-off
reason tucked into a comment or a collapsed block, which is the one place the
maintainer wouldn't read it. `_sections.visible` decides what is visible, and
`tests/test_sections.py` pins its edge cases. These tests pin that
`check-body` hands that text to every disclosure finder, and the raw body to
the drawing check, which judges what the author wrote wherever it sits.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from wfctl.cli import app

runner = CliRunner()

# The five functions that look for the six disclosures FR-012 names.
# `_exception_findings` covers both design exception reasons and plan sign-off
# reasons.
FINDERS = (
    "_section_findings",
    "_exception_findings",
    "_agent_accept_findings",
    "_pre_open_findings",
)

DISCLOSURE = "agent accepted decision-x"

# A drawing `_shape` rejects: misaligned columns in a fenced block.
BROKEN_DRAWING = "```\nA   ok. Then more.\nB   also. Also more.\nC   yes. Yes more.\n```\n"


def _repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: dict | None = None) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    if config is not None:
        (repo / "wfctl.json").write_text(json.dumps(config))
    monkeypatch.setenv("WFCTL_REPO_ROOT", str(repo))


def _spy(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    seen: dict[str, str] = {}
    for name in FINDERS:
        def record(body: str, name: str = name) -> list[str]:
            seen[name] = body
            return []
        monkeypatch.setattr(f"wfctl.cli.{name}", record)
    return seen


@pytest.mark.parametrize(
    "hidden",
    [
        f"<details>\n<summary>More</summary>\n\n{DISCLOSURE}\n</details>\n",
        f"<!-- {DISCLOSURE} -->\n",
        f'<DETAILS class="x">\n\n{DISCLOSURE}\n',
    ],
    ids=["details", "comment", "unclosed-uppercase-details"],
)
def test_every_disclosure_finder_reads_only_visible_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hidden: str,
) -> None:
    """C9, C10, and C25 at the wiring. A finder handed the raw body would find
    the disclosure in the hidden block and pass a body whose reader never sees
    it."""
    _repo(tmp_path, monkeypatch)
    seen = _spy(monkeypatch)
    body = tmp_path / "body.md"
    body.write_text(f"## Summary\n\nA change.\n\n{hidden}")

    runner.invoke(app, ["check-body", str(body)])

    assert set(seen) == set(FINDERS)
    for name, text in seen.items():
        assert DISCLOSURE not in text, name
        assert "A change." in text, name


def test_a_disclosure_after_a_closed_block_reaches_every_finder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C11. Hiding the block must not hide what follows it."""
    _repo(tmp_path, monkeypatch)
    seen = _spy(monkeypatch)
    body = tmp_path / "body.md"
    body.write_text(
        f"## Summary\n\n<details>\n<summary>More</summary>\n\nx\n</details>\n\n{DISCLOSURE}\n"
    )

    runner.invoke(app, ["check-body", str(body)])

    for name, text in seen.items():
        assert DISCLOSURE in text, name


def test_a_broken_drawing_inside_details_is_still_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C30. The drawing rule judges what the author drew, collapsed or not, so
    it keeps reading the raw body."""
    _repo(tmp_path, monkeypatch)
    _spy(monkeypatch)
    body = tmp_path / "body.md"
    body.write_text(
        f"## Summary\n\nA change.\n\n<details>\n<summary>Drawing</summary>\n\n{BROKEN_DRAWING}</details>\n"
    )

    result = runner.invoke(app, ["check-body", str(body)])

    assert result.exit_code == 1
    assert "line " in result.output, result.output


@pytest.mark.parametrize(
    ("where", "found"),
    [
        ("visible", False),
        ("details", True),
        ("comment", True),
    ],
)
def test_a_required_section_counts_only_where_it_is_visible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str, found: bool,
) -> None:
    """The sixth disclosure end to end: a `change_sections` heading inside a
    collapsed block or a comment is missing (C9, C10)."""
    monkeypatch.setattr("wfctl.cli._pre_open_findings", lambda body: [])
    _repo(tmp_path, monkeypatch, {"change_sections": ["Needs a spec?"]})
    section = "## Needs a spec?\nNo. It moves no boundary.\n"
    wrapped = {
        "visible": section,
        "details": f"<details>\n<summary>More</summary>\n\n{section}</details>\n",
        "comment": f"<!--\n{section}-->\n",
    }[where]
    body = tmp_path / "body.md"
    body.write_text(f"## Summary\n\nA change.\n\n{wrapped}")

    result = runner.invoke(app, ["check-body", str(body)])

    assert ('"Needs a spec?" is missing' in result.output) is found, result.output


SMALL_FIX = """## Summary

check-body missed a required section when it was the last heading in the body.
It now finds it, so a PR that answers the section no longer fails the check.

## Validation

A new test covers a body whose last heading is the required one. It failed
before the fix and passes after it. The full suite passes.

## Engineering details

### Needs a spec?

No. It fixes the section scan's end-of-body case and moves no boundary.

### Moves a boundary?

No. The scan stays inside check-body, which reads the same body as before.

## Related work

- Closes #N
"""


def test_a_four_section_bug_fix_body_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C7. The small-fix body from design.md, under this repo's own
    `change_sections`: no evidence section is required beyond what the change
    produced (FR-013)."""
    monkeypatch.setattr("wfctl.cli._pre_open_findings", lambda body: [])
    own = json.loads((Path(__file__).resolve().parent.parent / "wfctl.json").read_text())
    _repo(tmp_path, monkeypatch, {"change_sections": own["change_sections"]})
    body = tmp_path / "body.md"
    body.write_text(SMALL_FIX)

    result = runner.invoke(app, ["check-body", str(body)])

    assert result.exit_code == 0, result.output


def test_an_old_agent_sign_off_file_asks_nothing_of_the_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C18 (FR-010). The agent can no longer sign off, so a file an older wfctl
    left in the state folder accepted nothing, and a finding asking the body to
    name it would have the agent describe a sign-off that no longer counts."""
    from tests._review_rounds import review_cwd
    from tests.test_review import commit
    from wfctl.core import resolve_agent_dir

    monkeypatch.setattr("wfctl.cli._pre_open_findings", lambda body: [])
    repo = review_cwd(tmp_path, monkeypatch)
    head = commit(repo, "a")
    path = resolve_agent_dir(repo, "637-x") / "reviews" / "agent-sign-off.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"sha": head, "at": "2026-12-01T00:00:00Z", "after": None}))
    body = tmp_path / "body.md"
    body.write_text("## Summary\n\nA change.\n")

    result = runner.invoke(app, ["check-body", str(body)])

    assert result.exit_code == 0, result.output
    assert "the body looks right" in result.output, result.output
    assert "sign-off" not in result.output, result.output
