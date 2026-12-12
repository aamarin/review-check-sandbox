"""The override file, and the one function that applies it to the review panel.

`wfctl config review` and `wfctl review start` both read the panel from
`apply_overrides`, so a rule that holds here holds for both.
"""
import json
from pathlib import Path

import pytest

from tests.conftest import git_repo
from wfctl._review_config import Group, parse
from wfctl.evidence import OverrideError, apply_overrides, load_overrides, save_overrides

BRANCH = "1154-config-command"


def _groups(review: dict | None = None) -> list[Group]:
    groups, problems = parse(json.dumps({"review": review or {}}))
    assert problems == []
    return groups


def _mixed() -> list[Group]:
    return _groups({
        "commands": {"codex": "codex exec"},
        "groups": [{"group": "security", "reviewers": [
            {"name": "claude", "count": 2}, {"name": "codex", "count": 2}]}],
    })


def _data(clone: dict | None = None, branch: dict | None = None) -> dict:
    return {"clone": clone or {}, "branches": {BRANCH: branch} if branch else {}}


def _roster(groups: list[Group], name: str) -> list[tuple[str, str, str]]:
    group = next(g for g in groups if g.name == name)
    return [(r.id, r.model, r.requested_model) for r in group.reviewers]


def test_no_override_leaves_every_group_as_committed() -> None:
    panel = apply_overrides(_groups(), _data(), BRANCH)

    assert panel.groups == _groups()
    assert panel.lines == {}
    assert panel.problems == []


@pytest.mark.parametrize(
    "clone, branch, expected_count, expected_model, sources",
    [
        ({"claude": {"model": "sonnet"}}, None, 3, "sonnet", ("wfctl.json", "clone")),
        ({"claude": {"model": "sonnet"}}, {"claude": {"model": "opus"}}, 3, "opus",
         ("wfctl.json", "branch")),
        ({"claude": {"model": "sonnet"}}, {"claude": {"count": 1}}, 1, "sonnet",
         ("branch", "clone")),
        (None, {"claude": {"count": 2}}, 2, "", ("branch", None)),
    ],
)
def test_branch_beats_clone_beats_committed_for_each_field(
    clone, branch, expected_count, expected_model, sources,
) -> None:
    data = _data({"code": clone} if clone else None, {"code": branch} if branch else None)

    panel = apply_overrides(_groups(), data, BRANCH)

    roster = _roster(panel.groups, "code")
    assert len(roster) == expected_count
    assert {m for _, _, m in roster} == {expected_model}
    assert panel.sources[("code", "claude")] == {"count": sources[0], "model": sources[1]}


def test_a_branch_override_does_not_apply_on_another_branch() -> None:
    data = _data(branch={"code": {"claude": {"count": 1}}})

    panel = apply_overrides(_groups(), data, "99-other")

    assert panel.groups == _groups()


def test_dropping_one_agent_of_a_mixed_group_numbers_the_ids_again() -> None:
    data = _data({"security": {"claude": {"count": 0}}})

    panel = apply_overrides(_mixed(), data, BRANCH)

    assert _roster(panel.groups, "security") == [("s1", "codex", ""), ("s2", "codex", "")]


def test_two_agents_at_different_scopes_both_apply() -> None:
    data = _data({"security": {"codex": {"count": 1}}}, {"security": {"claude": {"count": 1}}})

    panel = apply_overrides(_mixed(), data, BRANCH)

    assert [m for _, m, _ in _roster(panel.groups, "security")] == ["claude", "codex"]


def test_an_added_agent_comes_after_the_committed_ones() -> None:
    data = _data({"code": {"codex": {"count": 1}}})

    panel = apply_overrides(_groups(), data, BRANCH)

    assert [m for _, m, _ in _roster(panel.groups, "code")] == ["claude"] * 3 + ["codex"]
    assert panel.problems == []


@pytest.mark.parametrize("count, fine", [(1, True), (20, True), (0, False), (21, False)])
def test_a_stored_override_must_leave_between_1_and_20_reviewers(count, fine) -> None:
    data = _data({"code": {"claude": {"count": count}}})

    panel = apply_overrides(_groups(), data, BRANCH)

    assert (panel.problems == []) is fine
    if not fine:
        assert "wfctl config review code --unset" in panel.problems[0]


def test_a_model_only_override_for_an_absent_agent_is_a_problem() -> None:
    # Skipping it would run a panel the user did not ask for.
    groups = _groups({
        "commands": {"codex": "codex exec"},
        "groups": [{"group": "code", "reviewers": [{"name": "codex", "count": 1}]}],
    })
    data = _data({"code": {"claude": {"model": "sonnet"}}})

    panel = apply_overrides(groups, data, BRANCH)

    assert panel.problems
    assert "wfctl config review code --unset" in panel.problems[0]


def test_a_group_no_list_has_is_a_problem_that_names_the_removal() -> None:
    data = _data({"gone": {"claude": {"count": 1}}})

    panel = apply_overrides(_groups(), data, BRANCH)

    assert "wfctl config review gone --unset" in panel.problems[0]


def test_each_override_has_a_line_naming_how_to_remove_it() -> None:
    data = _data(
        {"code": {"claude": {"model": "sonnet"}}},
        {"security": {"claude": {"count": 1}}},
    )

    panel = apply_overrides(_groups(), data, BRANCH)

    assert panel.lines["code"] == [
        "code: claude reviewers use sonnet (clone override). "
        "Remove it with `wfctl config review code --unset`"
    ]
    assert panel.lines["security"] == [
        "security: 1 claude reviewer instead of 3 (branch override). "
        "Remove it with `wfctl config review security --unset -b`"
    ]


def test_dropped_and_added_agents_have_their_own_lines() -> None:
    data = _data({"security": {"codex": {"count": 0}}, "code": {"codex": {"count": 2}}})

    panel = apply_overrides(_mixed(), data, BRANCH)

    assert panel.lines["security"] == [
        "security: codex reviewers dropped (clone override). "
        "Remove it with `wfctl config review security --unset`"
    ]
    assert panel.lines["code"] == [
        "code: 2 codex reviewers added (clone override). "
        "Remove it with `wfctl config review code --unset`"
    ]


# --- the file -------------------------------------------------------------------


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return git_repo(tmp_path / "repo")


def _file(repo: Path) -> Path:
    path = repo / ".git" / "wfctl" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def test_a_clone_without_the_file_has_no_overrides(repo) -> None:
    assert load_overrides(repo) == _data()


def test_saved_overrides_read_back_from_the_common_git_dir(repo) -> None:
    data = _data({"code": {"claude": {"model": "sonnet"}}})

    save_overrides(repo, data)

    assert load_overrides(repo) == data
    assert _file(repo).exists()


def test_saving_nothing_deletes_the_file(repo) -> None:
    save_overrides(repo, _data({"code": {"claude": {"count": 1}}}))

    save_overrides(repo, _data())

    assert not _file(repo).exists()


@pytest.mark.parametrize(
    "text",
    [
        "",
        "{",
        "[]",
        '{"version": 2, "review": {}}',
        '{"version": 1, "review": {"clone": {}}, "extra": 1}',
        '{"version": 1, "review": {"clone": {"code": {"claude": {"count": "3"}}}}}',
        '{"version": 1, "review": {"clone": {"code": {"claude": {"count": -1}}}}}',
        '{"version": 1, "review": {"clone": {"code": {"claude": {"colour": "red"}}}}}',
        '{"version": 1, "review": {"clone": {"code": {"claude": {"model": "gpt"}}}}}',
        '{"version": 1, "review": {"clone": {"code": {"codex": {"model": "sonnet"}}}}}',
    ],
)
def test_a_file_wfctl_cannot_read_raises_and_names_the_path(repo, text) -> None:
    _file(repo).write_text(text)

    with pytest.raises(OverrideError, match="config.json"):
        load_overrides(repo)


def test_every_installable_agent_has_a_reviewer_model_entry() -> None:
    from wfctl.cli import _AGENT_TARGETS
    from wfctl.evidence import REVIEWER_MODELS

    assert set(_AGENT_TARGETS) - {"none"} <= set(REVIEWER_MODELS)


@pytest.mark.parametrize(
    "review, problem",
    [
        ('[]', "only 'clone' and 'branches'"),
        ('{"branches": []}', "must be an object"),
        ('{"clone": {"code": []}}', "maps each group to its agents"),
    ],
)
def test_a_misshapen_scope_says_what_is_wrong_with_it(repo, review, problem) -> None:
    _file(repo).write_text(f'{{"version": 1, "review": {review}}}')

    with pytest.raises(OverrideError, match=problem):
        load_overrides(repo)


def test_a_file_that_is_not_text_cannot_be_read(repo) -> None:
    _file(repo).write_bytes(b"\xff\xfe")

    with pytest.raises(OverrideError, match="can't be read"):
        load_overrides(repo)


def test_outside_a_repository_there_is_no_override_file(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))

    with pytest.raises(OverrideError, match="can't find the git directory"):
        load_overrides(tmp_path)


def test_a_branch_count_that_restores_the_committed_one_is_still_said() -> None:
    data = _data({"code": {"claude": {"count": 1}}}, {"code": {"claude": {"count": 3}}})

    panel = apply_overrides(_groups(), data, BRANCH)

    assert "branch override" in " ".join(panel.lines["code"])


def test_a_huge_count_is_a_problem_without_building_the_roster() -> None:
    data = _data({"code": {"claude": {"count": 10**12}}})

    panel = apply_overrides(_groups(), data, BRANCH)

    assert str(10**12) in panel.problems[0]


@pytest.mark.parametrize("version", ["true", "1.0"])
def test_a_version_that_only_equals_1_is_refused(repo, version: str) -> None:
    _file(repo).write_text(f'{{"version": {version}, "review": {{}}}}')

    with pytest.raises(OverrideError, match="version"):
        load_overrides(repo)
