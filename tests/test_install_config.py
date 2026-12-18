"""Tests for `wfctl install-config` — seed standardized repo config."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.conftest import repo_of
from wfctl.cli import app

runner = CliRunner()

_WORKMUX_YAML = "worktree_dir: wt\nagent: claude\n"


def _install(bundle: Path, *extra: str, yaml: str = _WORKMUX_YAML):
    """Seed the fake bundle with the workmux config, then install it.

    The `bundle` fixture ships skills and commands only, so the config every
    test here needs is written on the way in rather than by each test.
    """
    cfg = bundle / "agents" / "configs" / "workmux"
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / ".workmux.yaml").write_text(yaml)
    return runner.invoke(
        app, ["install-config", "workmux", *extra]
    )


def test_seed_writes_workmux_and_gitignores_wt(bundle: Path, agent_dir: Path) -> None:
    repo_root = repo_of(agent_dir)
    result = _install(bundle)
    assert result.exit_code == 0
    assert "worktree_dir: wt" in (repo_root / ".workmux.yaml").read_text()
    assert "wt/" in (repo_root / ".gitignore").read_text().splitlines()  # created (absent before)


def test_gitignore_appended_when_line_missing(bundle: Path, agent_dir: Path) -> None:
    repo_root = repo_of(agent_dir)
    (repo_root / ".gitignore").write_text("*.log\n")
    _install(bundle)
    lines = (repo_root / ".gitignore").read_text().splitlines()
    assert "*.log" in lines and "wt/" in lines


def test_gitignore_no_duplicate_when_present(bundle: Path, agent_dir: Path) -> None:
    repo_root = repo_of(agent_dir)
    (repo_root / ".gitignore").write_text("wt/\n")
    _install(bundle)
    assert (repo_root / ".gitignore").read_text().splitlines().count("wt/") == 1


def test_gitignores_the_directory_the_config_names(bundle: Path, agent_dir: Path) -> None:
    """The negative case, and the one #35 is about.

    Asserting the default still lands proves nothing here — `wt/` is what the
    bug produces. A config declaring anything else must be what gets ignored,
    and the literal must not appear beside it.
    """
    repo_root = repo_of(agent_dir)
    result = _install(bundle, yaml="worktree_dir: trees\nagent: claude\n")
    assert result.exit_code == 0
    lines = (repo_root / ".gitignore").read_text().splitlines()
    assert "trees/" in lines
    assert "wt/" not in lines


def test_a_repos_own_worktree_dir_survives_a_reseed(bundle: Path, agent_dir: Path) -> None:
    """#35's actual symptom, and the one a template-only fix leaves standing.

    `--force` re-seeds from the bundle. Before this, that reset `worktree_dir`
    to the template's `wt` and gitignored `wt/`, so a repo whose worktrees lived
    in `trees/` had them relocated by a command it ran for the agent key, and
    the directory they were really in stayed tracked.
    """
    repo_root = repo_of(agent_dir)
    (repo_root / ".workmux.yaml").write_text("worktree_dir: trees\nagent: claude\n")
    result = _install(bundle, "--force")
    assert result.exit_code == 0
    assert "worktree_dir: trees" in (repo_root / ".workmux.yaml").read_text()
    lines = (repo_root / ".gitignore").read_text().splitlines()
    assert "trees/" in lines
    assert "wt/" not in lines


def test_a_worktree_dir_git_cannot_ignore_is_reported(bundle: Path, agent_dir: Path) -> None:
    """workmux documents absolute paths, `~` and `{project}` as legal here, and
    none survives as a gitignore pattern. `check-ignore` cannot evaluate them, so
    `_ensure_gitignored` reads its own non-zero exit as "write it" and lands a
    line matching nothing while the real directory stays tracked."""
    repo_root = repo_of(agent_dir)
    (repo_root / ".workmux.yaml").write_text(
        "worktree_dir: ~/.workmux/{project}\nagent: claude\n"
    )
    result = _install(bundle, "--force")
    assert result.exit_code == 0
    assert "nothing gitignored" in result.output
    assert not (repo_root / ".gitignore").exists()


def test_a_worktree_dir_the_pattern_language_would_read_is_reported(
    bundle: Path, agent_dir: Path
) -> None:
    """`.gitignore` is a pattern language, not a list of paths.

    Verified against real git: a repo holding `trees[1]/` in `.gitignore` still
    reports the `trees[1]/` directory untracked, because `[1]` is a character
    class and the rule written was `trees1/`. A rule that matches nothing, with
    the real directory left tracked — reached through the pattern syntax rather
    than through the path, and the same failure either way.
    """
    repo_root = repo_of(agent_dir)
    (repo_root / ".workmux.yaml").write_text("worktree_dir: 'trees[1]'\nagent: claude\n")
    result = _install(bundle, "--force")
    assert result.exit_code == 0
    assert "nothing gitignored" in result.output
    assert not (repo_root / ".gitignore").exists()
    assert "worktree_dir: 'trees[1]'" in (repo_root / ".workmux.yaml").read_text(), (
        "refusing to ignore it is not a reason to drop it from the config"
    )


def test_a_quoted_value_survives_the_round_trip(bundle: Path, agent_dir: Path) -> None:
    """Read, carried, and read again — the three points the value passes
    through. `'team''s trees'` truncated at the first read to `team`, ignored
    `team/`, and the next re-seed wrote the truncation back as the setting."""
    repo_root = repo_of(agent_dir)
    (repo_root / ".workmux.yaml").write_text(
        "worktree_dir: 'team''s trees'\nagent: claude\n"
    )
    _install(bundle, "--force")
    assert "worktree_dir: 'team''s trees'" in (repo_root / ".workmux.yaml").read_text()
    assert "team's trees/" in (repo_root / ".gitignore").read_text().splitlines()


@pytest.mark.parametrize("declared", ["./wt", "wt//", ".//wt", "wt/./"])
def test_a_dot_segment_does_not_reach_the_ignore_rule(
    bundle: Path, agent_dir: Path, declared: str
) -> None:
    """Git normalises nothing in a pattern, so every spelling of `wt` has to be
    normalised before it is written.

    Verified against real git: `./wt/` in a `.gitignore` leaves `wt/` untracked,
    and `check-ignore` then exits 1 — "not ignored" — so a second re-seed
    appends the same dead rule again. The check and the write are now one
    canonical form rather than two readings of the input.
    """
    repo_root = repo_of(agent_dir)
    (repo_root / ".workmux.yaml").write_text(f"worktree_dir: '{declared}'\nagent: claude\n")
    result = _install(bundle, "--force")
    assert result.exit_code == 0
    assert (repo_root / ".gitignore").read_text().splitlines() == ["wt/"]


def test_the_ignore_rule_is_not_appended_twice(bundle: Path, agent_dir: Path) -> None:
    """A rule git cannot match is a rule `check-ignore` reports as absent, so
    the un-normalised form grew a duplicate line on every re-seed."""
    repo_root = repo_of(agent_dir)
    (repo_root / ".workmux.yaml").write_text("worktree_dir: './wt'\nagent: claude\n")
    _install(bundle, "--force")
    _install(bundle, "--force")
    assert (repo_root / ".gitignore").read_text().splitlines().count("wt/") == 1


def test_no_worktree_dir_says_so_rather_than_guessing(bundle: Path, agent_dir: Path) -> None:
    """A silent `wt/` fallback ignores a directory nothing uses and leaves the
    real one tracked — the same failure, minus the evidence."""
    repo_root = repo_of(agent_dir)
    result = _install(bundle, yaml="agent: claude\n")
    assert result.exit_code == 0
    assert "no worktree_dir" in result.output
    assert not (repo_root / ".gitignore").exists()


def test_refuses_existing_without_force(bundle: Path, agent_dir: Path) -> None:
    repo_root = repo_of(agent_dir)
    (repo_root / ".workmux.yaml").write_text("mine: true\n")
    result = _install(bundle)
    assert result.exit_code != 0
    assert ".workmux.yaml" in result.output
    assert (repo_root / ".workmux.yaml").read_text() == "mine: true\n"  # untouched


def test_force_overwrites(bundle: Path, agent_dir: Path) -> None:
    repo_root = repo_of(agent_dir)
    (repo_root / ".workmux.yaml").write_text("mine: true\n")
    result = _install(bundle, "--force")
    assert result.exit_code == 0
    assert "worktree_dir: wt" in (repo_root / ".workmux.yaml").read_text()


def test_seeding_never_touches_the_manifest(bundle: Path, agent_dir: Path) -> None:
    """install-config is seed-once: no manifest entry, no backup, no uninstall.

    Both commands now read the same bundle, and this one runs the same copy loop
    over it, so a manifest write is a plausible thing to grow here by analogy —
    and would put files the user owns under `uninstall-skills`. Asserted for
    both states, since "absent" and "unchanged" are different bugs.
    """
    repo_root = repo_of(agent_dir)
    manifest = repo_root / ".wf-skills-manifest.json"

    assert _install(bundle).exit_code == 0
    assert not manifest.exists()

    before = json.dumps({"base": {"items": []}})
    manifest.write_text(before)
    assert _install(bundle, "--force").exit_code == 0
    assert manifest.read_text() == before


def _seed_github(bundle: Path, body: str = "# Pull Request\n") -> Path:
    cfg = bundle / "agents" / "configs" / "github" / ".github"
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "pull_request_template.md").write_text(body)
    return cfg


def test_nested_config_lands_at_its_path_in_the_repo(bundle: Path, agent_dir: Path) -> None:
    """A source directory's structure is the structure that lands in the repo."""
    repo_root = repo_of(agent_dir)
    _seed_github(bundle)

    result = runner.invoke(app, ["install-config", "github"])
    assert result.exit_code == 0
    assert (repo_root / ".github" / "pull_request_template.md").read_text() == "# Pull Request\n"


def test_nested_config_merges_into_a_directory_the_repo_already_has(
    bundle: Path, agent_dir: Path
) -> None:
    """An existing `.github/` is not a conflict — the file inside it would be.

    Every repo worth seeding a PR template into already has `.github/`, so a
    conflict check on the top-level directory name would refuse all of them. The
    workflows beside the template must also survive the copy.
    """
    repo_root = repo_of(agent_dir)
    workflow = repo_root / ".github" / "workflows" / "ci.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("name: CI\n")
    _seed_github(bundle)

    result = runner.invoke(app, ["install-config", "github"])
    assert result.exit_code == 0
    assert (repo_root / ".github" / "pull_request_template.md").exists()
    assert workflow.read_text() == "name: CI\n"


def test_install_skills_leaves_an_edited_pr_template_as_it_was(
    bundle: Path, agent_dir: Path
) -> None:
    """C22, #1109. A repository picks up the new template only by running
    `install-config github --force` itself, so the skills install, which every
    session start can run, must never touch the file."""
    repo_root = repo_of(agent_dir)
    existing = repo_root / ".github" / "pull_request_template.md"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"# Ours\n\n## Summary\n")
    _seed_github(bundle)

    result = runner.invoke(app, ["install-skills", "--yes"])
    assert result.exit_code == 0, result.output
    assert existing.read_bytes() == b"# Ours\n\n## Summary\n"


def test_nested_config_refuses_an_existing_file_by_its_repo_path(
    bundle: Path, agent_dir: Path
) -> None:
    repo_root = repo_of(agent_dir)
    existing = repo_root / ".github" / "pull_request_template.md"
    existing.parent.mkdir(parents=True)
    existing.write_text("mine\n")
    _seed_github(bundle)

    result = runner.invoke(app, ["install-config", "github"])
    assert result.exit_code != 0
    # Named as the repo sees it, not by the bundle-relative path or a bare filename.
    assert ".github/pull_request_template.md" in result.output
    assert existing.read_text() == "mine\n"


def test_unknown_config_name(agent_dir: Path) -> None:
    result = runner.invoke(app, ["install-config", "nope"])
    assert result.exit_code != 0
    assert "workmux" in result.output


def test_not_a_git_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WFCTL_REPO_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)  # a fresh, non-git directory
    result = runner.invoke(app, ["install-config", "workmux"])
    assert result.exit_code != 0


def test_agent_flag_substituted(bundle: Path, agent_dir: Path) -> None:
    repo_root = repo_of(agent_dir)
    _install(bundle, "--agent", "bob")
    text = (repo_root / ".workmux.yaml").read_text()
    assert "agent: bob" in text
    assert "agent: claude" not in text


def test_agent_defaults_from_manifest(bundle: Path, agent_dir: Path) -> None:
    repo_root = repo_of(agent_dir)
    (repo_root / ".wf-skills-manifest.json").write_text(json.dumps({"bob": {"items": []}}))
    _install(bundle)
    assert "agent: bob" in (repo_root / ".workmux.yaml").read_text()


def test_seeded_config_does_not_invent_an_agent(agent_dir: Path) -> None:
    """A repo that installed no agent layer made no choice to mirror.

    Before the layer split a bare install recorded `claude`, so seeding
    `agent: claude` reflected reality. It no longer does — the default install
    is agent-agnostic — and .workmux.yaml is committed, so asserting an agent
    would put a claim the repo's own install contradicts into every checkout.
    """
    import json
    import os
    from wfctl.cli import _resolve_config_agent

    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    manifest = repo_root / ".wf-skills-manifest.json"

    manifest.write_text(json.dumps({"base": {"items": []}}))
    assert _resolve_config_agent(repo_root, None) is None, "bare install must not name an agent"

    manifest.write_text(json.dumps({"base": {}, "claude": {}}))
    assert _resolve_config_agent(repo_root, None) == "claude", "a sole agent is mirrored"

    manifest.write_text(json.dumps({"base": {}, "claude": {}, "copilot": {}}))
    assert _resolve_config_agent(repo_root, None) is None, "several agents — picking one is arbitrary"

    manifest.write_text(json.dumps({"base": {"items": []}}))
    assert _resolve_config_agent(repo_root, "bob") == "bob", "an explicit flag always wins"


def test_legacy_none_manifest_is_not_treated_as_an_agent(bundle: Path, agent_dir: Path) -> None:
    """A pre-split `--agent none` install must not seed `agent: none`.

    Before the layer split, `--agent none` recorded a `none` entry owning
    `.agents/*`. `none` names the absence of an agent, so mirroring it writes a
    pane command literally called `none` into a version-controlled .workmux.yaml.
    """
    repo_root = repo_of(agent_dir)
    (repo_root / ".wf-skills-manifest.json").write_text(
        json.dumps({"none": {"items": [{"path": ".agents/skills/x", "backup": None}]}})
    )
    _install(bundle)
    text = (repo_root / ".workmux.yaml").read_text()
    assert "agent: none" not in text
    assert "# agent: claude" in text, "no agent to mirror — the key stays commented out"


# --- window_prefix substitution (#17) --------------------------------------
#
# The template ships `# window_prefix: "<project>__"` — a literal a human is
# expected to replace, and nobody does at seed time. These assert the seam that
# fills it, plus the guard for when the upstream template moves out from under us.

_TEMPLATE_WITH_PREFIX = (
    '# Per-project tmux session/window name prefix (workmux default: "wm-").\n'
    '# window_prefix: "<project>__"\n'
    "worktree_dir: wt\n"
    "      - command: <agent>\n"
    "agent: claude\n"
)


def test_window_prefix_gets_the_real_project_name_active(bundle: Path, agent_dir: Path) -> None:
    """Active, not commented — a project name is derivable, unlike `agent:`."""
    repo_root = repo_of(agent_dir)
    result = _install(bundle, yaml=_TEMPLATE_WITH_PREFIX)
    assert result.exit_code == 0
    text = (repo_root / ".workmux.yaml").read_text()
    assert f"window_prefix: '{repo_root.name}__'" in text
    assert "# window_prefix:" not in text


def test_no_placeholder_survives_a_normal_seed(bundle: Path, agent_dir: Path) -> None:
    repo_root = repo_of(agent_dir)
    _install(bundle, yaml=_TEMPLATE_WITH_PREFIX)
    assert "<project>" not in (repo_root / ".workmux.yaml").read_text()


def test_workmux_own_agent_token_is_not_flagged(bundle: Path, agent_dir: Path) -> None:
    """`<agent>` is workmux's runtime token, resolved by workmux — not ours to
    substitute, and warning about it would be a false positive on every seed."""
    result = _install(bundle, yaml=_TEMPLATE_WITH_PREFIX)
    assert "<agent>" not in result.output
    assert "still contains" not in result.output


def test_placeholder_warning_when_the_template_renames_the_key(bundle: Path, agent_dir: Path) -> None:
    """The template versions independently. A renamed key defeats a key-presence
    check at exactly the moment the placeholder does ship, so the check watches
    for the survivor instead."""
    repo_root = repo_of(agent_dir)
    renamed = _TEMPLATE_WITH_PREFIX.replace("window_prefix:", "session_prefix:")
    result = _install(bundle, yaml=renamed)
    assert result.exit_code == 0, "a drifted template warns, it does not fail the seed"
    assert "still contains" in result.output
    assert f"window_prefix: '{repo_root.name}__'" in result.output, "remediation is paste-ready"


def test_no_sanitize_notice_when_the_name_is_already_safe(bundle: Path, agent_dir: Path) -> None:
    """The common path stays silent; only a changed name is worth a line."""
    result = _install(bundle, yaml=_TEMPLATE_WITH_PREFIX)
    assert "tmux rewrites" not in result.output


def test_sanitize_notice_when_the_project_name_has_a_dot(bundle: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """tmux silently rewrites `.` and `:`, then cannot be targeted by the original
    name. Sanitizing keeps the written value equal to what tmux will create."""
    import subprocess

    repo_root = tmp_path / "my.project"
    repo_root.mkdir()
    subprocess.run(["git", "init", str(repo_root)], check=True, capture_output=True)
    monkeypatch.setenv("WFCTL_REPO_ROOT", str(repo_root))
    monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "state"))

    result = _install(bundle, yaml=_TEMPLATE_WITH_PREFIX)
    assert result.exit_code == 0
    assert "tmux rewrites" in result.output
    assert "window_prefix: 'my_project__'" in (repo_root / ".workmux.yaml").read_text()


def test_shipped_github_config_matches_this_repos_own_copy() -> None:
    """The bundle is what `install-config github` seeds; the repo-root copy is the
    one people actually edit. 77ea0c5 edited only the latter, so for two weeks
    every consumer was seeded superseded guidance and re-seeding here would have
    replaced the newer text with the older — with nothing anywhere to notice it.

    Scoped to `github` because it is the only config that seeds verbatim:
    `workmux` is a template whose keys are substituted per repo.

    Two sections are exempt, in one file. This repository's pull request
    template drops "Type of Change" because the release note carries that
    information here, and the template wfctl ships keeps it for the projects it
    seeds. This repository's "Engineering details" holds "Needs a spec?" and
    "Moves a boundary?", which the repo opts into through `change_sections` in
    `wfctl.json`, and carries no omit marker, since a section holding a required
    answer can't be left out (#1109). The shipped one leaves both answers out,
    since a section no project asked for would be one more for every new
    repository's PRs to fill, and keeps the marker. Comparing the two with those sections removed from each keeps
    the guard on every other line, which is where the drift it was written for
    can still happen.
    """
    root = Path(__file__).resolve().parent.parent
    bundle = root / "wfctl" / "agents" / "configs" / "github"
    shipped = sorted(p for p in bundle.rglob("*") if p.is_file())
    assert shipped, "the github config ships no files"
    for src in shipped:
        rel = src.relative_to(bundle)
        theirs, ours = src.read_text(), (root / rel).read_text()
        if rel == Path(".github/pull_request_template.md"):
            theirs, ours = _without_exempt_sections(theirs), _without_exempt_sections(ours)
        assert theirs == ours, (
            f"{rel} has drifted between the bundle and this repo's copy — diff the "
            f"two, decide which is newer, and copy that one over the other. "
            f"`install-config github --force` only writes bundle → repo, which is "
            f"the wrong direction when the repo's copy is the newer one, and that "
            f"is the direction the drift went last time"
        )


def _without_section(template: str, heading: str) -> str:
    """The template with one `##` section cut out.

    The section runs from its heading to the next one, so a section added after
    it later is still compared.
    """
    before, found, rest = template.partition(f"## {heading}\n")
    if not found:
        return template
    return before + "## " + rest.partition("\n## ")[2]


def _without_exempt_sections(template: str) -> str:
    for heading in ("Type of Change", "Engineering details"):
        template = _without_section(template, heading)
    return template


def test_shipped_pull_request_template_still_asks_for_the_type_of_change() -> None:
    """This repository's own template drops the section, which is only right
    here. The copy wfctl seeds into other projects keeps it, so the exemption
    above must not turn into the shipped template losing the section too."""
    root = Path(__file__).resolve().parent.parent
    shipped = root / "wfctl" / "agents" / "configs" / "github" / ".github" / "pull_request_template.md"

    assert "## Type of Change\n" in shipped.read_text()


def test_this_repos_pull_request_template_drops_the_type_of_change() -> None:
    """The release note's category says what kind of change this is, so asking
    for it a second time in the description is a copy that can disagree."""
    root = Path(__file__).resolve().parent.parent

    assert "## Type of Change" not in (root / ".github" / "pull_request_template.md").read_text()


# --- the PR templates' sections and omit markers (#1109) ----------------------
#
# The template owns the sections, their order, and which ones a change can
# leave out (`template-marks-optional-sections`). The skill names none of them,
# so these tests are the only place the shape is pinned.

_ROOT = Path(__file__).resolve().parent.parent
_SHIPPED_TEMPLATE = _ROOT / "wfctl/agents/configs/github/.github/pull_request_template.md"
_OWN_TEMPLATE = _ROOT / ".github/pull_request_template.md"
_MARKER = "Omit this section when"


def _sections_of(template: str) -> list[tuple[int, str, list[str]]]:
    """Each heading outside comments and fences, as (level, name, its own lines).

    A heading's own lines run to the next heading of any level, so a marker
    under `Before / After` doesn't count for `Summary`.
    """
    from wfctl import core

    found: list[tuple[int, str, list[str]]] = []
    for line in core.walk_markdown(template):
        if not line.inside and not line.fence and line.text.startswith("#"):
            hashes, _, name = line.text.partition(" ")
            found.append((len(hashes), name.strip(), []))
        elif found:
            found[-1][2].append(line.text)
    return found


def _marked(template: str) -> dict[str, bool]:
    return {
        name: any(text.strip().startswith(_MARKER) for text in lines)
        for _, name, lines in _sections_of(template)
    }


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        (
            _SHIPPED_TEMPLATE,
            ["Summary", "Capabilities delivered", "Limitations and decisions", "Validation",
             "Engineering details", "Type of Change", "Related work"],
        ),
        (
            _OWN_TEMPLATE,
            ["Summary", "Capabilities delivered", "Limitations and decisions", "Validation",
             "Engineering details", "Related work"],
        ),
    ],
    ids=["shipped", "own"],
)
def test_each_pr_template_has_exactly_the_new_sections_in_order(
    template: Path, expected: list[str],
) -> None:
    """C1. Exactly these, so a template that kept an old section beside the new
    ones fails, and a one-line fix's body stays at 4 sections (SC-001)."""
    sections = _sections_of(template.read_text())
    assert [name for level, name, _ in sections if level == 2] == expected
    assert ("Before / After" in [name for level, name, _ in sections if level == 3])


def test_this_repos_required_sections_sit_visible_under_engineering_details() -> None:
    """C1. `change_sections` lists both, and `check-body` counts them only
    outside a collapsed block, so the template must put them there."""
    sections = _sections_of(_OWN_TEMPLATE.read_text())
    names = [name for _, name, _ in sections]
    assert "Engineering details" in names and "Related work" in names, names
    engineering = names.index("Engineering details")
    related = names.index("Related work")
    for required in ("Needs a spec?", "Moves a boundary?"):
        assert engineering < names.index(required) < related
    before_required = _OWN_TEMPLATE.read_text().split("### Moves a boundary?")[0]
    assert before_required.lower().count("<details") == before_required.lower().count("</details")


@pytest.mark.parametrize(
    ("template", "marked", "unmarked"),
    [
        (
            _SHIPPED_TEMPLATE,
            ["Before / After", "Capabilities delivered", "Limitations and decisions",
             "Engineering details", "Type of Change"],
            ["Summary", "Validation", "Related work"],
        ),
        (
            _OWN_TEMPLATE,
            ["Before / After", "Capabilities delivered", "Limitations and decisions"],
            ["Summary", "Validation", "Engineering details", "Related work",
             "Needs a spec?", "Moves a boundary?"],
        ),
    ],
    ids=["shipped", "own"],
)
def test_omit_markers_sit_on_the_optional_sections_only(
    template: Path, marked: list[str], unmarked: list[str],
) -> None:
    """C3. A marked section is one the skill may leave out, so a marker on
    Validation would drop the evidence, and a missing one on Type of Change
    would have every change answer it (FR-003, FR-004)."""
    markers = _marked(template.read_text())
    assert [name for name in marked if not markers.get(name, False)] == []
    assert [name for name in unmarked if markers.get(name, False)] == []


def test_no_required_section_or_its_parent_carries_an_omit_marker() -> None:
    """C4. A marker on the section holding a `change_sections` heading would let
    the skill drop the answer `check-body` requires (FR-005)."""
    required = json.loads((_ROOT / "wfctl.json").read_text())["change_sections"]
    sections = _sections_of(_OWN_TEMPLATE.read_text())
    for index, (level, name, _) in enumerate(sections):
        if name not in required:
            continue
        chain = [name]
        for parent_level, parent, _ in reversed(sections[:index]):
            if parent_level < level:
                chain.append(parent)
                level = parent_level
        markers = _marked(_OWN_TEMPLATE.read_text())
        assert [section for section in chain if markers.get(section, False)] == [], name
