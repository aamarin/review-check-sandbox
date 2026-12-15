"""The panel step of `opening-a-change` stays where it was put, and stays
readable.

That the step names the panel skill at all is asserted in
`test_skill_cross_references`, beside the other reference this file makes. What
is here is what that file has no opinion on: where the step sits relative to the
one that fills the body, and whether the sentences pointing at steps by number
still resolve.

A skill is discovered by matching its description against what a reader said,
which is a mechanism with no input in an unattended run: nothing is typed, so
nothing matches, and the panel never runs while the change reports success
(#187). The reference from `opening-a-change` is the whole of the replacement.
It is one line of prose in a file nothing else reads, so dropping it restores
the defect and breaks no other test here.
"""
import re
from importlib.resources import files
from pathlib import Path

# Through `files("wfctl")`, not `install.BUNDLE_ROOT`: conftest's autouse
# `bundle` fixture repoints that at a fake tree, and what ships is the question
# here. Same reason as `test_skill_cross_references`.
_WFCTL = Path(str(files("wfctl")))
_SKILL = _WFCTL / "agents" / "skills" / "opening-a-change" / "SKILL.md"

_HEADING = re.compile(r"^## Step (\d+): (.*)$", re.MULTILINE)


def _steps() -> list[tuple[int, str]]:
    return [(int(n), title) for n, title in _HEADING.findall(_SKILL.read_text())]


def test_the_panel_runs_before_the_body_is_filled() -> None:
    """A finding the panel raises is applied as a commit, and the body describes
    the branch. A panel that runs after the body is written describes a tree its
    own fixes have since moved, against a change reviewers were already asked to
    read."""
    titles = [title.lower() for _, title in _steps()]
    # `next` with a default, so a retitled step fails with the list of titles
    # rather than erroring out of a generator with no diagnostic attached.
    panel = next((i for i, t in enumerate(titles) if "review panel" in t), -1)
    body = next((i for i, t in enumerate(titles) if "fill every section" in t), -1)
    assert panel >= 0 and body >= 0, titles

    # Position in the file, not the number in the heading: an agent reads the
    # steps in the order they are written, and a block moved without renumbering
    # would satisfy a comparison of the numbers while reversing the order.
    assert panel < body, titles


def test_the_steps_are_numbered_in_order_from_one() -> None:
    """A duplicated or skipped heading number leaves two steps answering to one
    reference. Guards the headings only; the references that read them are the
    test below, which is the half this one used to claim and not cover."""
    assert [n for n, _ in _steps()] == list(range(1, len(_steps()) + 1))


def test_the_in_file_step_references_point_at_the_step_they_name() -> None:
    """Three sentences in this file send the reader to a step by number, and
    inserting the panel step renumbered every one of them. A renumbering that
    updates the headings and misses a sentence reads as correct until it is
    followed — and the same insertion did miss two references of this shape in
    `cli.py` and `test_skill_commands.py`, which is how the hazard is known to
    be real rather than imagined.

    Resolved through the headings rather than pinned to a number, so a later
    insertion moves the expectation with the file. Scoped to the three
    references by their own wording: two more sentences near the top say "its
    Step 4" and "Its Step 1" about `finishing-a-development-branch`, and a
    blanket sweep would resolve those against the wrong file.
    """
    text = _SKILL.read_text()
    by_title = {title.lower(): n for n, title in _steps()}
    sidebar, open_it = by_title["fill the sidebar"], by_title["open it"]

    assert f"attribute Step {sidebar} cannot set" in text
    assert f"The sidebar is Step {sidebar}" in text
    assert f"push again before Step {open_it}" in text


def _prose() -> str:
    return " ".join(_SKILL.read_text().split())


def test_the_panel_step_runs_every_group_wfctl_lists_with_none_skipped() -> None:
    """FR-001. A group skipped because a diff looked small is the silent,
    per-run decision the panel step exists to remove, and the guard would
    refuse the PR afterwards anyway."""
    prose = _prose()

    assert "```bash wfctl review groups ```" in prose
    assert "Run each group, in that order," in prose
    assert "Run every group on every change, with no condition that skips one" in prose


def test_the_security_groups_fixes_are_committed_before_the_code_group_starts() -> None:
    """FR-003. The code group reviews the security group's fixes, and wfctl
    records commits rather than a working tree, so an uncommitted fix reaches no
    reviewer."""
    assert "Commit each group's fixes before the next group starts." in _prose()


def test_the_findings_reach_the_person_as_one_table_naming_id_and_model() -> None:
    """FR-004. With several groups and models, a reviewer named by id alone
    doesn't say which model raised a finding."""
    assert (
        "Report one table covering every group, one row per finding, naming each "
        "reviewer by its id and model, such as `s3 codex`."
    ) in _prose()


def test_the_panel_step_says_wfctl_enforces_the_round_cap() -> None:
    """FR-013. wfctl counts each group's runs and refuses one past
    `review.rounds`, so the skill no longer carries a cap of its own for the
    agent to track. At the cap the user has three choices, and a sign-off isn't
    offered as a way to get more review, since it merges commits nobody read
    (#1207)."""
    prose = _prose()

    assert "**wfctl stops a group after the repository's round cap.**" in prose
    assert "refuses one past `review.rounds`" in prose
    assert "The agent shouldn't run any of these commands unless the user asks." in prose
    for command in (
        "wfctl review authorize rounds <count> --delivery <number>",
        "wfctl review authorize delivery <number>",
        "wfctl review sign-off --head <sha>",
    ):
        assert command in prose
    assert "Don't offer a sign-off as the way to get more review" in prose
    assert "Stop after three complete rounds" not in prose
    assert "#626" not in prose
    assert "you track this limit yourself" not in prose


def test_the_panel_step_lists_the_refusals_over_who_ran_a_round() -> None:
    """The agent's sign-off reads only its own branch's reports, so it refuses when
    another branch ran a counted round or nothing records which branch did. The list
    of refusals went out of date when the second one was added (code review c1 and
    c2 on #1207, run 002)."""
    assert (
        "It also refuses when another branch for the issue ran any of a group's rounds, "
        "when an older wfctl didn't record which branch ran them, when the user's last "
        "sign-off came from an older wfctl, or when this branch ran reviews under an "
        "earlier name"
    ) in _prose()


def test_the_panel_step_runs_each_group_once_per_round() -> None:
    """FR-013. Security used to run again over its own fixes before code
    started, which made a group's run count differ from the branch's round
    count. Its fixes now wait for its next run."""
    prose = _prose()

    assert "Each group runs once per round, in order." in prose
    assert "Security doesn't run again before code starts." in prose
    assert "needs another security run" not in prose


def test_the_guard_refusal_bullet_points_at_the_cap_refusal() -> None:
    """FR-013. The bullet names what `review start` prints at the cap rather
    than a count the skill keeps."""
    prose = _prose()

    assert (
        "If `review start` refuses a group at the round cap, ask the user which of "
        "its three choices they want, or under auto-approve sign off yourself, as "
        "Step 1 says."
    ) in prose
    assert "After three complete rounds" not in prose


def test_an_error_refusal_is_reported_rather_than_retried_in_another_spelling() -> None:
    """FR-015. A spelling that slips past a broken check opens a PR the record
    says is unreviewed, and the way past a broken check is the person's own
    terminal."""
    prose = _prose()

    assert "Stop and tell the person, naming the error the refusal printed." in prose
    assert "Don't retry the command in another spelling." in prose
    assert "Leave that pull request to the checkout on the trunk branch." in prose
