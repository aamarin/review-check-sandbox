"""Tests for wfctl install-skills command."""
from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Iterator
from importlib.metadata import version
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.conftest import repo_of
from wfctl.cli import (
    _MIRRORED_SKILLS,
    _free_backup_path,
    _recorded_items,
    app,
)

runner = CliRunner()


@contextlib.contextmanager
def _edit_manifest(repo_root: Path) -> Iterator[dict]:
    """Round-trip the manifest so a test can bend one field and write it back.

    doctor's states differ only in what the record claims versus what the bundle
    now hashes to. Bending the record reaches states the bundle cannot be edited
    into — a version that is not the running one, a key that predates it.
    """
    path = repo_root / ".wf-skills-manifest.json"
    manifest = json.loads(path.read_text())
    yield manifest
    path.write_text(json.dumps(manifest))


def test_install_skills_copies_skills(agent_dir: Path) -> None:
    import os
    repo_root = os.environ["WFCTL_REPO_ROOT"]
    result = runner.invoke(app, ["install-skills"])
    assert result.exit_code == 0
    assert (Path(repo_root) / ".agents" / "skills" / "test-skill" / "SKILL.md").exists()


def test_install_skills_copies_commands(agent_dir: Path) -> None:
    import os
    repo_root = os.environ["WFCTL_REPO_ROOT"]
    runner.invoke(app, ["install-skills", "--agent", "claude"])
    assert (Path(repo_root) / ".claude" / "commands" / "test-cmd.md").exists()


def test_install_skills_gitignores_installed_paths(agent_dir: Path) -> None:
    """Installed skill/command paths and the manifest/backup dir land in .gitignore,
    so a sync never dirties whatever branch happens to be checked out."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    result = runner.invoke(app, ["install-skills", "--agent", "claude"])
    assert result.exit_code == 0
    gitignore = (repo_root / ".gitignore").read_text().splitlines()
    assert ".agents/skills/test-skill" in gitignore
    assert ".claude/commands/test-cmd.md" in gitignore
    assert ".wf-skills-manifest.json" in gitignore
    assert ".wf-skills-backup/" in gitignore


def test_install_skills_does_not_gitignore_tracker_config(
    bundle: Path, agent_dir: Path
) -> None:
    """A custom backend's config is project-owned and meant to be committed, not
    managed as install-skills output — must not end up in .gitignore."""
    import os

    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    trackers = repo_root / ".agents" / "trackers"
    trackers.mkdir(parents=True)
    (trackers / "hub.json").write_text('{"verbs": {"list": ["true"]}}\n')
    result = runner.invoke(
        app, ["install-skills", "--tracker", "hub"]
    )
    assert result.exit_code == 0
    gitignore = (repo_root / ".gitignore").read_text() if (repo_root / ".gitignore").exists() else ""
    assert ".agents/trackers/hub.json" not in gitignore.splitlines()


def test_install_skills_does_not_gitignore_the_definition_of_done(agent_dir: Path) -> None:
    """`wfctl.json` is hand-authored and must stay tracked (FR-011).

    Satisfied by construction today: the ignore list is built by appending each
    path install-skills is about to write, and it never writes this one. The
    assertion pins the property rather than that implementation — the list is
    assembled inside two loops, and a future change that ships a starter config
    would silently ignore the file every CI run and every fresh clone depends on.
    """
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    (repo_root / "wfctl.json").write_text('{"verify": [["pytest", "-q"]]}\n')

    result = runner.invoke(app, ["install-skills", "--agent", "claude"])
    assert result.exit_code == 0

    gitignore = (repo_root / ".gitignore")
    lines = gitignore.read_text().splitlines() if gitignore.exists() else []
    assert "wfctl.json" not in lines
    assert not any(line.strip().rstrip("/") == "wfctl.json" for line in lines)

    tracked = subprocess.run(
        ["git", "-C", str(repo_root), "check-ignore", "wfctl.json"],
        capture_output=True, text=True,
    )
    assert tracked.returncode != 0, "wfctl.json is ignored by some rule"


def test_install_skills_no_tracker_without_a_human(bundle: Path, agent_dir: Path) -> None:
    """A non-interactive install never commits a tracker config nobody asked for."""
    import json
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    result = runner.invoke(app, ["install-skills"])
    assert result.exit_code == 0
    assert not (repo_root / ".agents" / "trackers" / "github.json").exists()
    manifest = json.loads((repo_root / ".wf-skills-manifest.json").read_text())
    assert "tracker" not in manifest


@pytest.mark.parametrize("answer,expected", [("y\n", True), ("n\n", False)])
def test_install_skills_prompts_for_tracker(bundle: Path, 
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, answer: str, expected: bool
) -> None:
    """First interactive install offers the GitHub tracker, and records the answer.

    Either answer is a choice, so both are recorded — see
    test_declining_the_tracker_is_not_asked_again for why declining writes a
    key at all.
    """
    import json
    import os
    from wfctl import cli
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    result = runner.invoke(
        app, ["install-skills"],
        # "1" answers the spec-location question that follows: this test is about
        # the tracker, and option 1 records no spec_root, so it changes nothing here.
        input=answer + "1\nn\n",
    )
    assert result.exit_code == 0
    # Either way nothing is copied: the GitHub backend runs from wfctl's package.
    assert not (repo_root / ".agents" / "trackers").exists()
    manifest = json.loads((repo_root / ".wf-skills-manifest.json").read_text())
    assert manifest["tracker"] == ("github" if expected else None)
    if not expected:  # declining points at both ways back in
        assert "--tracker github" in result.output
        assert "/scaffold-tracker" in result.output


def test_install_skills_keeps_existing_tracker_config(bundle: Path, agent_dir: Path) -> None:
    """Once a custom tracker is chosen, a plain re-install leaves its config
    alone — local edits to it survive."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    cfg = repo_root / ".agents" / "trackers" / "hub.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text('{"verbs": {"list": ["gh", "issue", "list"]}}\n')
    runner.invoke(
        app,
        ["install-skills", "--tracker", "hub"],
    )

    cfg.write_text('{"verbs": {"list": ["gh", "issue", "list", "--limit", "30"]}}\n')
    result = runner.invoke(app, ["install-skills"])
    assert result.exit_code == 0
    assert "--limit" in cfg.read_text()


def test_install_skills_tracker_none_opts_out(bundle: Path, agent_dir: Path) -> None:
    """--tracker none opts out without a prompt."""
    import json
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    result = runner.invoke(
        app, ["install-skills", "--tracker", "none"]
    )
    assert result.exit_code == 0
    manifest = json.loads((repo_root / ".wf-skills-manifest.json").read_text())
    assert "tracker" not in manifest
    assert not (repo_root / ".agents" / "trackers" / "github.json").exists()


@pytest.fixture
def declared_mirror(monkeypatch: pytest.MonkeyPatch) -> None:
    """Narrow the discoverable set to the one skill these tests create.

    The real set names skills that the `bundle` fixture does not ship, so a test
    left reading it would assert against the installer's production list rather
    than the fixture in front of it.
    """
    monkeypatch.setattr("wfctl.cli._MIRRORED_SKILLS", frozenset({"native-skill"}))


def test_install_skills_skips_native_mirror_by_default(
    agent_dir: Path, declared_mirror: None
) -> None:
    """A skill absent from the declared set stays reference-only."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    runner.invoke(app, ["install-skills"])
    assert not (repo_root / ".claude" / "skills").exists()


def test_install_skills_mirrors_native_skill_for_claude(
    bundle: Path, agent_dir: Path, declared_mirror: None
) -> None:
    """A name in the declared set also mirrors to .claude/skills/<name>.

    The fixture's frontmatter carries nothing wfctl wrote, which is the point:
    membership is decided by name alone, so a vendored skill taken unmodified can
    be mirrored and stay mirrored across an upstream replacement (FR-004). The
    frontmatter mechanism this replaced could not express that.
    """
    import os
    native = bundle / "agents" / "skills" / "native-skill"
    native.mkdir(parents=True)
    (native / "SKILL.md").write_text("---\nname: native-skill\n---\nBody.\n")

    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    result = runner.invoke(app, ["install-skills", "--agent", "claude"])
    assert result.exit_code == 0
    # Still gets the reference-only mirror every agent gets...
    assert (repo_root / ".agents" / "skills" / "native-skill" / "SKILL.md").exists()
    # ...plus the Claude-native discovery mirror.
    assert (repo_root / ".claude" / "skills" / "native-skill" / "SKILL.md").exists()
    # The undeclared skill from the base fixture is not mirrored.
    assert not (repo_root / ".claude" / "skills" / "test-skill").exists()


def test_install_skills_bob_ignores_declared_mirror_set(
    bundle: Path, agent_dir: Path, declared_mirror: None
) -> None:
    """The .claude/skills mirror is Claude-specific; bob never gets it."""
    import os
    native = bundle / "agents" / "skills" / "native-skill"
    native.mkdir(parents=True)
    (native / "SKILL.md").write_text("---\nname: native-skill\n---\nBody.\n")

    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    result = runner.invoke(
        app, ["install-skills", "--agent", "bob"]
    )
    assert result.exit_code == 0
    assert not (repo_root / ".claude").exists()


def test_uninstall_removes_native_skill_mirror(
    bundle: Path, agent_dir: Path, declared_mirror: None
) -> None:
    import os
    native = bundle / "agents" / "skills" / "native-skill"
    native.mkdir(parents=True)
    (native / "SKILL.md").write_text("---\nname: native-skill\n---\nBody.\n")

    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    runner.invoke(app, ["install-skills", "--agent", "claude"])
    assert (repo_root / ".claude" / "skills" / "native-skill").exists()

    runner.invoke(app, ["uninstall-skills", "--agent", "claude"])
    assert not (repo_root / ".claude" / "skills" / "native-skill").exists()


# The mirrored skills that also ship a command wrapper — the set
# `_mirror_supersedes_wrapper` acts on. Pinned rather than derived, because
# deriving it from the two directories is what the tests below would then be
# asserting against itself: the intersection is exactly the thing that has to be
# noticed when it changes.
_SUPPRESSED_ON_A_MIRRORING_LAYER = frozenset({
    "architecture-decisions",
    "architecture-design",
    "clean-code",
    "design-levels",
    "fanning-out-code-review",
    "idea-refine",
    "model-the-domain",
    "opening-a-change",
    "pattern-selection",
    "python-package-layout",
    "software-design-decisions",
    "start-session",
    "threat-baseline",
    "worktree-handoff",
})


def test_every_suppressed_wrapper_still_ships_in_the_bundle() -> None:
    """The wrappers the Claude layer skips are still in the bundle for the layers
    that need them.

    Suppression is per layer and works only because the file still exists. The
    base layer's `.agents/commands/` installs it for every agent, and `wfctl
    check config` reads that directory to decide whether a declared pass's
    command is installed. Delete the wrapper from the bundle and a pass naming
    it reads as uninstalled in every repo.

    That is not hypothetical: it is what the first version of #170's fix did, and
    it is invisible to every other test here. Deleting five of the seven that
    existed then left the suite at 838 passed, because the install-level tests
    build their own wrapper inside the `bundle` fixture and never read the
    shipped tree.

    Resolved from the installed package for `test_every_declared_mirror_names_a_
    shipped_skill`'s reason: the autouse `bundle` fixture repoints `BUNDLE_ROOT`
    at a fixture tree holding none of these names.
    """
    import wfctl
    from wfctl.cli import _MIRRORED_SKILLS

    agents = Path(wfctl.__file__).parent / "agents"
    assert _SUPPRESSED_ON_A_MIRRORING_LAYER <= _MIRRORED_SKILLS
    missing = sorted(
        n for n in _SUPPRESSED_ON_A_MIRRORING_LAYER
        if not (agents / "commands" / f"{n}.md").exists()
    )

    assert missing == []


def test_the_pinned_set_is_the_whole_intersection() -> None:
    """A wrapper added for a mirrored skill and left out of the pin above fails
    here rather than nowhere.

    The set's own comment says the intersection "is exactly the thing that has to
    be noticed when it changes", and until #373 nothing noticed: the other test
    asks only that every pinned name still ships a file, so a name missing from
    the pin is a name it never looks for. Checked by mutation — dropping
    `using-superpowers` from the pin left all 158 tests in this file green, and
    #373 added six wrappers whose pin entries no test would have required.

    The pin stays a literal list. What is derived here is the comparison, not the
    set: deriving the set would make the test assert the directories against
    themselves, which is the trap the comment warns about. Deriving one side and
    pinning the other is what turns a silent change into a red run naming it.

    Resolved from the installed package for the reason the two tests above give.
    """
    import wfctl
    from wfctl.cli import _MIRRORED_SKILLS

    commands = Path(wfctl.__file__).parent / "agents" / "commands"
    intersection = {n for n in _MIRRORED_SKILLS if (commands / f"{n}.md").exists()}

    assert intersection == set(_SUPPRESSED_ON_A_MIRRORING_LAYER)


def test_no_suppressed_wrapper_carries_more_than_a_pointer() -> None:
    """A wrapper that is suppressed must hold nothing its skill does not.

    Suppression drops the whole file, so anything the wrapper carries beyond
    "read the skill" is dropped with it — silently, and only on the mirroring
    layer. `end-session.md` is the live example: it carries an `allowed-tools:`
    pre-approval its SKILL.md does not, so adding that name to `_MIRRORED_SKILLS`
    would revoke it on the Claude layer with the suite still green.

    `start-session.md` was the other, and #204 mirrored it — by moving the key
    onto the SKILL.md first, which is what this test asks for. It is the worked
    example of paying the price rather than exempting the name.

    `description`, `disable-model-invocation`, and `allowed-tools` are the keys
    a pointer may carry — the first two identify the command, and `allowed-tools`
    scopes Claude Code's auto-approval. Any other key is content that would be
    silently dropped on suppression.
    """
    import wfctl
    from wfctl.arch import _records as _arch
    from wfctl.cli import _MIRRORED_SKILLS

    # Derived from `_MIRRORED_SKILLS`, not from the pinned set above: the whole
    # failure is a name being *added* to that set, and a loop over the pinned
    # names would never see the addition it exists to catch.
    commands = Path(wfctl.__file__).parent / "agents" / "commands"
    carrying = {}
    _POINTER_KEYS = {"description", "disable-model-invocation", "allowed-tools"}
    for name in sorted(n for n in _MIRRORED_SKILLS if (commands / f"{n}.md").exists()):
        keys = set(_arch._frontmatter((commands / f"{name}.md").read_text()))
        extra = sorted(keys - _POINTER_KEYS)
        if extra:
            carrying[name] = extra

    assert carrying == {}


def test_every_declared_mirror_names_a_shipped_skill() -> None:
    """A name in `_MIRRORED_SKILLS` that matches no skill directory fails here.

    The failure it catches is silent: rename or remove a skill and its entry in
    the set becomes a no-op, so the skill simply stops being discoverable and
    every other test still passes. The set is a declaration, and a declaration
    nothing checks is a comment.

    Resolved from the installed package, not `BUNDLE_ROOT` — the autouse
    `bundle` fixture repoints that at a fixture tree with none of these names in
    it, which would make this assert against the fixture instead of the bundle.
    """
    import wfctl
    from wfctl.cli import _MIRRORED_SKILLS

    skills_root = Path(wfctl.__file__).parent / "agents" / "skills"
    missing = sorted(n for n in _MIRRORED_SKILLS if not (skills_root / n).is_dir())

    assert missing == []


def test_the_mirror_suppresses_the_wrapper_it_collides_with(
    bundle: Path, agent_dir: Path, declared_mirror: None
) -> None:
    """A mirrored skill's wrapper does not land in `.claude/commands/`.

    Both files claim one `/name`, and which wins is not wfctl's to set: Claude
    Code documents the skill as winning, and a session on 2026-09-04 got the
    wrapper, whose `disable-model-invocation` refused the Skill tool for the very
    skill it points at, while another session the same day got the skill (#170).
    Shipping both is shipping the tie.

    The `.agents/` assertion is the half that keeps this honest. Deleting the
    wrapper from the bundle passes the first assertion too, and takes the base
    layer's copy with it, which `wfctl check config` reads.
    """
    import os
    native = bundle / "agents" / "skills" / "native-skill"
    native.mkdir(parents=True)
    (native / "SKILL.md").write_text("---\nname: native-skill\n---\nBody.\n")
    (bundle / "agents" / "commands" / "native-skill.md").write_text(
        "---\ndisable-model-invocation: true\n---\nRead the skill.\n"
    )

    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    result = runner.invoke(app, ["install-skills", "--agent", "claude"])
    assert result.exit_code == 0
    assert not (repo_root / ".claude" / "commands" / "native-skill.md").exists()
    assert (repo_root / ".agents" / "commands" / "native-skill.md").exists()


def test_an_unmirrored_wrapper_still_reaches_the_claude_layer(
    bundle: Path, agent_dir: Path, declared_mirror: None
) -> None:
    """Suppression is scoped to the colliding name, not to the command layer.

    Worth its own test because the guard sits in the loop that builds every
    layer's plan: a predicate that returned True too broadly would empty
    `.claude/commands/` entirely, and the collision test above would still pass —
    it only ever asserts a file is absent.
    """
    import os
    (bundle / "agents" / "commands" / "plain-command.md").write_text("Body.\n")

    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    result = runner.invoke(app, ["install-skills", "--agent", "claude"])
    assert result.exit_code == 0
    assert (repo_root / ".claude" / "commands" / "plain-command.md").exists()


def test_installed_tree_is_never_a_mirror_source(
    agent_dir: Path, declared_mirror: None
) -> None:
    """A skill sitting in the destination `.agents/skills/` but in no bundle is
    never mirrored.

    Worth a test because the mirror set is computed from the wheel's own bundle,
    and nothing in the code says so out loud. A future change that walked the
    installed tree instead would still pass every other test here — the
    declaration and its reader would disagree, and the only symptom would be a
    hand-authored directory quietly becoming discoverable.
    """
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    squatter = repo_root / ".agents" / "skills" / "native-skill"
    squatter.mkdir(parents=True)
    (squatter / "SKILL.md").write_text("---\nname: native-skill\n---\nBody.\n")

    result = runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])

    assert result.exit_code == 0
    # Asserted first: if the install had removed the squatter, the real
    # assertion below would hold for a reason that has nothing to do with FR-008.
    assert squatter.exists()
    assert not (repo_root / ".claude" / "skills" / "native-skill").exists()


def test_removed_source_options_are_an_error(agent_dir: Path) -> None:
    """`--repo`/`--ref` fail loudly rather than being accepted and ignored.

    Both commands took them, and both are in people's shell history and in
    scripts. Typer rejects an unknown option with exit 2 and names it, which is
    the whole behaviour — asserted rather than assumed, because a stray
    `**kwargs` or a re-added option would silently make an install read from
    the network again.
    """
    for argv in (["install-skills", "--repo", "x"], ["install-config", "workmux", "--ref", "y"]):
        result = runner.invoke(app, argv)
        assert result.exit_code == 2, argv
        assert "No such option" in result.output, argv
        # Not the flag as written: typer highlights it, and the ANSI it inserts
        # lands between the two dashes. The stem is what survives that.
        assert argv[-2].lstrip("-") in result.output, argv


def test_no_module_can_still_clone_the_archived_upstream() -> None:
    """No module holds the wf-skills clone URL any more (FR-003, SC-006).

    The URL, not the bare `aamarin/wf-skills`, which FR-003 does not forbid:
    `_bundle.BUNDLE_SOURCE` records the revision this tree was copied from, and
    `_archive.py` cites an issue in that repo. Neither reaches a network. What
    must not come back is the thing an option default or a `git clone` would
    need, and that always carries the host.

    Only `wfctl/*.py` is scanned: the vendored trees are wf-skills' own content,
    and a skill documenting its origin is not a runtime source.
    """
    root = Path(__file__).resolve().parent.parent / "wfctl"
    offenders = [
        f"{p.relative_to(root).as_posix()}:{n}"
        for p in root.rglob("*.py")
        if p.relative_to(root).parts[0] not in ("agents", "specify")
        for n, line in enumerate(p.read_text().splitlines(), 1)
        if "github.com/aamarin/wf-skills" in line
    ]
    assert offenders == [], f"can still clone the archived upstream: {offenders}"


def test_install_skills_reports_what_it_installed(agent_dir: Path, tmp_path: Path) -> None:
    """The summary names the source it installed from.

    The single `Installed N item(s)` total this used to assert is gone: N
    conflated skills, commands, runtime files and the tracker config into one
    number that read as a skill count. Per-layer, per-kind counts are asserted
    by test_install_summary_reports_per_layer_counts.
    """
    result = runner.invoke(
        app,
        ["install-skills", "--agent", "claude"],
    )
    assert result.exit_code == 0
    assert f"Installed from wfctl {version('wfctl')}" in result.output


def _running_from(monkeypatch: pytest.MonkeyPatch, raw: str | None) -> None:
    """Replace conftest's release with another install record."""
    from wfctl import install
    from wfctl.install import _provenance

    origin = _provenance.parse(raw)
    monkeypatch.setattr(install, "read", lambda: origin)


def test_a_release_names_its_repository_and_commit(agent_dir: Path) -> None:
    """#76. The version alone is the same for a release and for a working copy
    that has not bumped, so the line has to carry the origin to be evidence."""
    result = runner.invoke(app, ["install-skills", "--yes"])
    assert f"Installed from wfctl {version('wfctl')} — aamarin/wfctl @ 4ca1604" in result.output


def test_a_working_copy_says_so_and_names_its_directory(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The line #76 was opened for: impossible to read as the release."""
    _running_from(
        monkeypatch,
        '{"url":"file:///Users/me/wfctl/wt/69-machine-checked-done","dir_info":{"editable":true}}',
    )
    result = runner.invoke(app, ["install-skills", "--yes"])
    assert (
        f"Installed from wfctl {version('wfctl')} — working copy wt/69-machine-checked-done"
        in result.output
    )


def test_an_index_install_still_says_where_it_came_from(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No record at all is a shape with a name, not a reason to print nothing."""
    _running_from(monkeypatch, None)
    result = runner.invoke(app, ["install-skills", "--yes"])
    assert f"Installed from wfctl {version('wfctl')} — package index" in result.output


def test_install_skills_bob_writes_skills_to_bob_dir(agent_dir: Path) -> None:
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    result = runner.invoke(
        app, ["install-skills", "--agent", "bob"]
    )
    assert result.exit_code == 0
    assert (repo_root / ".bob" / "skills" / "test-skill" / "SKILL.md").exists()
    assert not (repo_root / ".claude").exists()


def test_the_bob_layer_installs_no_commands(agent_dir: Path) -> None:
    """Bob Shell reads no command directory itself. When it starts, it copies
    command files from `.bob/`, `.agents/` and `.claude/` into its skills
    folder, skipping any name that already has a skill. The base layer's
    `.agents/commands/` already carries every wrapper, so a `.bob/commands/`
    copy added nothing, and the layer ships skills only (#552). Renaming the
    dotted wrappers to hyphens, which #552 first asked for, would give each the
    name of a skill that already exists, and Bob would skip it."""
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])

    result = runner.invoke(app, ["install-skills", "--agent", "bob", "--yes"])

    assert result.exit_code == 0
    assert (repo_root / ".bob" / "skills").is_dir()
    assert not (repo_root / ".bob" / "commands").exists()
    assert (repo_root / ".agents" / "commands" / "test-cmd.md").exists()


def _install_bob_with_commands(*args: str) -> None:
    """An install from before the bob layer dropped `.bob/commands/`."""
    from wfctl import cli

    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(cli._AGENT_TARGETS, "bob", [
            ("agents/skills", ".bob/skills"),
            ("agents/commands", ".bob/commands"),
        ])
        result = runner.invoke(app, ["install-skills", "--agent", "bob", "--yes", *args])
    assert result.exit_code == 0


def test_prune_clears_the_commands_an_earlier_bob_install_wrote(
    agent_dir: Path,
) -> None:
    """A repo installed before the bob layer dropped its commands still has them
    on disk and on record. They take the same path as any target wfctl stops
    shipping: doctor names them and the `--agent bob` prune, and the prune
    removes them. Without this, every existing Bob install would keep its dead
    wrappers until someone deleted them by hand.

    Doctor's exit code is asserted because `/start-session` acts on it, and a
    finding printed under exit 0 is one it never repairs."""
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    _install_bob_with_commands()
    assert (repo_root / ".bob" / "commands" / "test-cmd.md").exists()

    doctor = runner.invoke(app, ["doctor"])
    assert doctor.exit_code == 1
    assert ".bob/commands/test-cmd.md" in doctor.output
    assert "install-skills --agent bob --prune" in doctor.output

    result = runner.invoke(app, ["install-skills", "--agent", "bob", "--prune", "--yes"])

    assert result.exit_code == 0
    assert not (repo_root / ".bob" / "commands" / "test-cmd.md").exists()
    recorded = {i["path"] for i in _recorded_items(json.loads(
        (repo_root / ".wf-skills-manifest.json").read_text()
    ))}
    assert not any(p.startswith(".bob/commands/") for p in recorded)


def test_doctor_reports_old_bob_commands_from_a_named_source(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path
) -> None:
    """Doctor skips a layer installed with `--from` when it asks which recorded
    paths an install would still write, because it cannot walk that checkout.
    A retired directory needs no walk: the target table belongs to the running
    wfctl, not to the named source. Without this, the repo that develops wfctl
    is exactly where old Bob commands would go unreported, since its layers are
    installed from the working copy."""
    source = _named_source(tmp_path_factory.mktemp("named-source"))
    _install_bob_with_commands("--from", str(source))

    doctor = runner.invoke(app, ["doctor"])

    assert doctor.exit_code == 1
    assert ".bob/commands/test-cmd.md" in doctor.output
    assert f"install-skills --agent bob --from {source} --prune" in doctor.output


def test_install_skills_unknown_agent_exits_one(agent_dir: Path) -> None:
    result = runner.invoke(
        app, ["install-skills", "--agent", "nope"]
    )
    assert result.exit_code == 1


def test_install_skills_warns_on_missing_source_path(bundle: Path, agent_dir: Path) -> None:
    """A bundle missing a path a layer expects warns instead of skipping silently.

    Only reachable from a damaged install now that the source ships with the
    package, which is what the message says — the old wording sent people to
    look upstream for a problem on their own disk.
    """
    import shutil

    # Every layer's skills come from agents/skills, which this bundle lacks.
    shutil.rmtree(bundle / "agents" / "skills")
    result = runner.invoke(
        app, ["install-skills", "--agent", "bob"]
    )
    assert result.exit_code == 0
    assert "missing from this wfctl install" in result.output
    assert "agents/skills" in result.output


def test_uninstall_removes_only_the_named_layer(bundle: Path, agent_dir: Path) -> None:
    """Uninstalling an agent drops that agent's items and nothing else.

    Behavior change: `.agents/skills` used to go with `--agent claude`, because
    claude claimed it. The base layer owns it now, so it survives — as does the
    tracker selection, which `wfctl issue` reads without needing skills at all.
    """
    import json
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    runner.invoke(
        app,
        ["install-skills", "--tracker", "github"],
    )
    assert (repo_root / ".agents" / "skills" / "test-skill").exists()

    result = runner.invoke(app, ["uninstall-skills", "--agent", "claude"])
    assert result.exit_code == 0
    assert not (repo_root / ".claude" / "commands" / "test-cmd.md").exists()
    # Base layer untouched.
    assert (repo_root / ".agents" / "skills" / "test-skill").exists()
    assert (repo_root / ".agents" / "commands" / "test-cmd.md").exists()
    manifest = json.loads((repo_root / ".wf-skills-manifest.json").read_text())
    assert "claude" not in manifest
    assert "base" in manifest
    assert manifest["tracker"] == "github"


def test_install_backs_up_and_uninstall_restores_pre_existing_file(agent_dir: Path) -> None:
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])

    # A command of the same name already exists before wf-skills touches it.
    existing_cmd_dir = repo_root / ".claude" / "commands"
    existing_cmd_dir.mkdir(parents=True)
    (existing_cmd_dir / "test-cmd.md").write_text("# my own pre-existing command\n")

    result = runner.invoke(
        app,
        ["install-skills",
         "--agent", "claude", "--yes"],
    )
    assert result.exit_code == 0
    assert "Backed up 1" in result.output
    # Overwritten with wf-skills' version after install.
    assert (existing_cmd_dir / "test-cmd.md").read_text() == "# test-cmd\n"

    result = runner.invoke(app, ["uninstall-skills", "--agent", "claude"])
    assert result.exit_code == 0
    assert "restored 1" in result.output
    # Original content is back, not just deleted.
    assert (existing_cmd_dir / "test-cmd.md").read_text() == "# my own pre-existing command\n"
    assert not (repo_root / ".wf-skills-backup").exists()


def test_a_directory_backup_already_on_disk_is_kept_beside_the_new_one(
    agent_dir: Path,
) -> None:
    """An install crashed when a directory's backup path was already taken.

    A manifest that has lost its layers sends every pre-existing path through
    the backup step again, onto copies an earlier install left behind.
    `copytree` refused the existing destination with a FileExistsError, and the
    install stopped part-way. The earlier copy may be the only original left,
    and the live directory differs from it, so both copies have to survive.
    """
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    live = repo_root / ".agents" / "skills" / "test-skill"
    live.mkdir(parents=True)
    (live / "SKILL.md").write_text("# edited since the first backup\n")
    earlier = repo_root / ".wf-skills-backup" / ".agents" / "skills" / "test-skill"
    earlier.mkdir(parents=True)
    (earlier / "SKILL.md").write_text("# the first original\n")

    result = runner.invoke(app, ["install-skills", "--yes"])

    assert result.exit_code == 0, result.output
    assert (earlier / "SKILL.md").read_text() == "# the first original\n"
    second = earlier.with_name("test-skill.2")
    assert (second / "SKILL.md").read_text() == "# edited since the first backup\n"
    assert ".wf-skills-backup/.agents/skills/test-skill.2" in result.output

    result = runner.invoke(app, ["uninstall-skills", "--agent", "base"])
    assert result.exit_code == 0, result.output
    assert (live / "SKILL.md").read_text() == "# edited since the first backup\n"
    assert (earlier / "SKILL.md").read_text() == "# the first original\n"


def test_a_file_backup_already_on_disk_is_not_overwritten(agent_dir: Path) -> None:
    """A file's earlier backup was overwritten without any warning.

    `copy2` replaces an existing destination, so the earlier backup was lost
    while the run reported success. The manifest also has to record where the
    second copy actually went, because uninstall restores whatever path the
    manifest names.
    """
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    live = repo_root / ".claude" / "commands" / "test-cmd.md"
    live.parent.mkdir(parents=True)
    live.write_text("# edited since the first backup\n")
    earlier = repo_root / ".wf-skills-backup" / ".claude" / "commands" / "test-cmd.md"
    earlier.parent.mkdir(parents=True)
    earlier.write_text("# the first original\n")

    result = runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])

    assert result.exit_code == 0, result.output
    assert earlier.read_text() == "# the first original\n"
    second = earlier.with_name("test-cmd.md.2")
    assert second.read_text() == "# edited since the first backup\n"
    manifest = json.loads((repo_root / ".wf-skills-manifest.json").read_text())
    recorded = {i["path"]: i["backup"] for i in manifest["claude"]["items"]}
    assert recorded[".claude/commands/test-cmd.md"] == (
        ".wf-skills-backup/.claude/commands/test-cmd.md.2"
    )
    # A bare uninstall-skills means `--agent base`, which never restores a
    # claude-layer backup, so the report has to name the layer.
    header = next(line for line in result.output.splitlines() if "already had a backup" in line)
    assert "wfctl uninstall-skills --agent claude" in header
    assert (
        ".claude/commands/test-cmd.md → .wf-skills-backup/.claude/commands/test-cmd.md.2"
        in result.output
    )

    result = runner.invoke(app, ["uninstall-skills", "--agent", "claude"])
    assert result.exit_code == 0, result.output
    assert live.read_text() == "# edited since the first backup\n"
    assert earlier.read_text() == "# the first original\n"


def test_a_dangling_link_at_the_backup_path_counts_as_taken(tmp_path: Path) -> None:
    """`exists()` follows a link and reports a dangling one as free.

    Taking that answer would copy the backup through the link to wherever it
    points, outside `.wf-skills-backup/`, so a link of any kind marks the
    name as taken.
    """
    backup = tmp_path / "test-skill"
    backup.symlink_to(tmp_path / "nowhere")

    assert _free_backup_path(backup) == tmp_path / "test-skill.2"


def test_uninstall_with_nothing_installed_is_a_noop(agent_dir: Path) -> None:
    result = runner.invoke(app, ["uninstall-skills", "--agent", "claude"])
    assert result.exit_code == 0
    assert "Nothing installed" in result.output


def test_reinstall_does_not_re_backup_already_tracked_item(agent_dir: Path) -> None:
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])

    existing_cmd_dir = repo_root / ".claude" / "commands"
    existing_cmd_dir.mkdir(parents=True)
    (existing_cmd_dir / "test-cmd.md").write_text("# my own pre-existing command\n")

    runner.invoke(app, ["install-skills", "--yes"])
    # Second install of the same item should not report a fresh backup.
    result = runner.invoke(
        app, ["install-skills", "--yes"]
    )
    assert "Backed up" not in result.output

    # The original pre-existing content must still be recoverable.
    runner.invoke(app, ["uninstall-skills", "--agent", "claude"])
    assert (existing_cmd_dir / "test-cmd.md").read_text() == "# my own pre-existing command\n"


def test_install_prompts_before_overwriting_and_declining_aborts(    agent_dir: Path
) -> None:
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    existing_cmd_dir = repo_root / ".claude" / "commands"
    existing_cmd_dir.mkdir(parents=True)
    (existing_cmd_dir / "test-cmd.md").write_text("# my own pre-existing command\n")

    result = runner.invoke(
        app, ["install-skills", "--agent", "claude"], input="n\n"
    )
    assert result.exit_code != 0
    assert "test-cmd.md" in result.output
    # Declined — nothing touched, no manifest written.
    assert (existing_cmd_dir / "test-cmd.md").read_text() == "# my own pre-existing command\n"
    assert not (repo_root / ".wf-skills-manifest.json").exists()


def test_install_prompts_before_overwriting_and_confirming_proceeds(    agent_dir: Path
) -> None:
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    existing_cmd_dir = repo_root / ".claude" / "commands"
    existing_cmd_dir.mkdir(parents=True)
    (existing_cmd_dir / "test-cmd.md").write_text("# my own pre-existing command\n")

    result = runner.invoke(
        app, ["install-skills", "--agent", "claude"], input="y\n"
    )
    assert result.exit_code == 0
    assert (existing_cmd_dir / "test-cmd.md").read_text() == "# test-cmd\n"


def test_install_no_prompt_when_nothing_would_be_overwritten(    agent_dir: Path
) -> None:
    # No --yes, no input supplied — would hang/fail on an unexpected prompt.
    result = runner.invoke(app, ["install-skills"])
    assert result.exit_code == 0


def test_install_records_the_wfctl_version_and_bundle_hash(
    bundle: Path, agent_dir: Path
) -> None:
    """The manifest pins what a bundled install can be identified by.

    Both halves are needed and neither substitutes for the other: the version
    says which wfctl produced the tree, the hash says what that tree actually
    contained — which is what an editable install changes without the version
    moving. Asserts the removed keys are gone too, since a stale `commit`
    left behind would send `doctor` back to comparing against a repo that no
    longer exists.
    """
    import json
    import os

    from wfctl.install import _bundle

    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    runner.invoke(app, ["install-skills", "--agent", "claude"])
    entry = json.loads((repo_root / ".wf-skills-manifest.json").read_text())["claude"]
    assert entry["wfctl_version"] == version("wfctl")
    assert entry["content_hash"] == _bundle.content_hash(bundle)
    assert not {"repo", "ref", "commit"} & entry.keys()


def test_doctor_with_nothing_installed(agent_dir: Path) -> None:
    """No manifest yet — doctor reports that plainly instead of erroring."""
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0
    assert "Nothing installed" in result.output


# --- doctor and install-skills: the agent layer that was never installed (#178)
#
# `no-hardcoded-agent` keeps the flag omitted when `WFCTL_AGENT` is unset, and
# that is right. What these hold is the reporting: a base-only tree is named,
# naming it never becomes a finding, and it is not said to someone who already
# chose.
# ---------------------------------------------------------------------------

def test_doctor_names_a_missing_agent_layer_without_failing(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A base-only tree is reported, and still exits 0.

    #178: a worktree came up with `.agents/` and no `.claude/`, `post_create`
    exited 0, and the session's first command failed on a path nothing had
    installed. `doctor` — the one command a session start always reads — had said
    green over that exact tree. It says so now; it does not call it wrong,
    because `no-hardcoded-agent` makes an unset agent the normal state.

    The variable is cleared rather than assumed: it gates the notice, so a
    developer with it exported would otherwise see this pass or fail on their
    own shell rather than on the code.
    """
    monkeypatch.delenv("WFCTL_AGENT", raising=False)
    runner.invoke(app, ["install-skills"])
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0
    assert "no agent layer" in result.output
    assert "WFCTL_AGENT" in result.output, "the flag alone is the workaround, not the fix"


def test_doctor_is_silent_once_an_agent_layer_is_installed(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The notice is about an absent layer, not about every run.

    Left unguarded it would fire on a repo that installed `.claude/` and then ran
    a bare refresh — telling a developer who already made the choice to make it,
    on every session start, forever.

    The layer is asserted present first. Without that the test passes when the
    install fails outright: an empty manifest sends doctor down its `Nothing
    installed` early return, whose output does not carry the string either.
    """
    monkeypatch.delenv("WFCTL_AGENT", raising=False)
    runner.invoke(app, ["install-skills", "--agent", "claude"])
    assert (repo_of(agent_dir) / ".claude").is_dir()
    assert "no agent layer" not in runner.invoke(app, ["doctor"]).output


def test_doctor_is_silent_once_codex_has_its_rules_file(
    agent_dir: Path, bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex recorded no layer until its rules file shipped, and this test then
    checked that doctor didn't ask a Codex developer for a layer no `--agent`
    value could produce. Now the install records one, so the notice has nothing
    to report once it has run.
    """
    rules = bundle / "agents" / "codex" / "rules"
    rules.mkdir(parents=True)
    (rules / "wfctl.rules").write_text("# rules\n")
    monkeypatch.setenv("WFCTL_AGENT", "codex")
    runner.invoke(app, ["install-skills", "--agent", "codex"])
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0
    assert "no agent layer" not in result.output
    assert "no codex layer" not in result.output


def test_doctor_names_codex_install_for_a_worktree_from_before_its_rules_file(
    agent_dir: Path, bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A code reviewer found an older Codex worktree, with only the base layer,
    got told to set `WFCTL_AGENT`, which was already `codex`. The hint names the
    install for the agent the variable chose instead."""
    rules = bundle / "agents" / "codex" / "rules"
    rules.mkdir(parents=True)
    (rules / "wfctl.rules").write_text("# rules\n")
    monkeypatch.delenv("WFCTL_AGENT", raising=False)
    runner.invoke(app, ["install-skills"])
    monkeypatch.setenv("WFCTL_AGENT", "codex")
    output = runner.invoke(app, ["doctor"]).output
    assert "Set WFCTL_AGENT" not in output
    assert "install-skills --agent codex" in output


def test_base_only_install_names_the_variable_not_just_the_flag(agent_dir: Path) -> None:
    """The base-only hint has always named `--agent`; #178 is the half it missed.

    `--agent` fixes the worktree the developer is standing in. `WFCTL_AGENT` is
    what `post_create` reads, so it is the only one that fixes the next worktree
    too — and the hand-carried `WFCTL_AGENT=claude workmux add …` prefix is what
    its absence had people typing.
    """
    out = runner.invoke(app, ["install-skills"]).output
    assert "WFCTL_AGENT" in out
    assert "workmux add" in out


# --- doctor's four staleness states (data-model.md §3) ---
#
# All four turn on one comparison: the `content_hash` on record against the
# bundle's hash right now. Nothing is fetched, so each state is reached by
# either editing the bundle (a real hash change) or the record.

def test_doctor_reports_up_to_date(agent_dir: Path) -> None:
    """Nothing has moved since the install — the hash still matches."""
    runner.invoke(app, ["install-skills", "--agent", "claude"])
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0
    assert f"claude: skills current (wfctl {version('wfctl')})" in result.output


def test_doctor_reports_stale_across_versions(bundle: Path, agent_dir: Path) -> None:
    """A newer wfctl shipped different skills — name both versions, exit 1.

    The bundle is edited for real rather than the hash faked, so this asserts the
    comparison and not a string put there by the test.
    """
    repo_root = repo_of(agent_dir)
    runner.invoke(app, ["install-skills", "--agent", "claude"])

    (bundle / "agents" / "skills" / "test-skill" / "SKILL.md").write_text("# v2\n")
    with _edit_manifest(repo_root) as manifest:
        manifest["claude"]["wfctl_version"] = "0.0.1"

    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1
    assert f"installed by wfctl 0.0.1, running {version('wfctl')}" in result.output
    assert "wfctl install-skills" in result.output  # the remedy


def test_doctor_reports_stale_at_the_same_version(bundle: Path, agent_dir: Path) -> None:
    """Skills edited under one wfctl version — the editable-install case.

    Once skills live in this repo they are authored against an editable install,
    so equal versions with a changed tree is the state a contributor sees most.
    Reporting it as `installed by 0.15.0, running 0.15.0` would read as a bug.
    """
    runner.invoke(app, ["install-skills", "--agent", "claude"])
    (bundle / "agents" / "skills" / "test-skill" / "SKILL.md").write_text("# v2\n")

    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1
    assert "claude: bundled skills changed since install" in result.output
    assert "wfctl install-skills" in result.output
    assert "running" not in result.output, "no version comparison to imply"


def test_doctor_warns_on_a_record_without_a_fingerprint(agent_dir: Path) -> None:
    """A record written before content hashing is unmeasurable, not stale.

    Warn and leave the exit code alone: the layer may well be current, and
    exiting 1 on a manifest the user cannot have known to avoid would fail every
    pre-upgrade repo's CI over nothing.
    """
    repo_root = repo_of(agent_dir)
    runner.invoke(app, ["install-skills", "--agent", "claude"])
    with _edit_manifest(repo_root) as manifest:
        del manifest["claude"]["content_hash"]

    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0
    assert "claude: installed before content hashing" in result.output


# --- doctor: entries wfctl installed and no longer records (#38) -------------
#
# An upstream rename writes the new path and leaves the old file, then the
# manifest is replaced per layer and the old path falls out of the record.
# `uninstall-skills` reads only the current manifest, so nothing can reach the
# file afterwards. Simulated by dropping a path from the record.
#
# That simulation stopped being a faithful rename when #38's flag landed in
# v0.16.0: an install that stops shipping a path now keeps it on record marked
# `orphaned`, so a rename never empties the record again. What `_forget_one_item`
# reproduces today is the *pre-flag* orphan — installed by v0.15.0 or earlier and
# never recorded since — which is the only case the disk scan still owns.
#
# It is also indistinguishable from a skill someone hand-placed (#183): both are
# untracked paths in a wfctl destination that the record does not hold. So the
# scan names what it finds and exits 0, and only the flag returns a finding.
# Tests below assert that split; the pair at the end of this section is what
# keeps it from collapsing into "report nothing".


def _forget_one_item(repo_root: Path, suffix: str) -> str:
    """Drop the recorded entry ending in `suffix`, leaving the file on disk."""
    with _edit_manifest(repo_root) as manifest:
        for key, entry in manifest.items():
            if not isinstance(entry, dict) or "items" not in entry:
                continue
            for i, item in enumerate(entry["items"]):
                if item["path"].endswith(suffix):
                    del entry["items"][i]
                    return str(item["path"])
    raise AssertionError(f"no recorded item ends in {suffix!r}")


def test_doctor_names_an_installed_path_that_fell_out_of_the_record(
    agent_dir: Path,
) -> None:
    """Named, because nothing else ever will — the record does not hold it, so
    neither `--prune` nor `uninstall-skills` can reach it (#38).

    Exit 0, because the scan cannot tell this from a hand-placed skill (#183) and
    a wrong exit code here fails a consumer's build over their own file. The
    certainty lives in the flag, and the flag half still exits 1.
    """
    repo_root = repo_of(agent_dir)
    runner.invoke(app, ["install-skills", "--agent", "claude"])
    forgotten = _forget_one_item(repo_root, "test-cmd.md")

    result = runner.invoke(app, ["doctor"])

    assert forgotten in result.output
    assert "no longer shipped" not in result.output, (
        "the scan has not earned that claim — it did not see the install"
    )
    assert result.exit_code == 0


def test_doctor_never_removes_what_it_reports(agent_dir: Path) -> None:
    """Report-only, and the one property here whose violation destroys work.

    A consumer may have edited the file, and a path also falls out of the record
    when a layer is deselected rather than dropped upstream — this check cannot
    tell either case from a genuine rename, so it must not act on any of them.
    """
    repo_root = repo_of(agent_dir)
    runner.invoke(app, ["install-skills", "--agent", "claude"])
    forgotten = _forget_one_item(repo_root, "test-cmd.md")
    (repo_root / forgotten).write_text("edited by hand\n")

    runner.invoke(app, ["doctor"])

    assert (repo_root / forgotten).read_text() == "edited by hand\n"


def test_an_abandoned_directory_is_one_finding_however_many_files_it_holds(
    bundle: Path, agent_dir: Path
) -> None:
    """SC-007. A skill is installed and recorded as one directory, so a renamed
    one is one finding — not one per file inside it, which is what a recursive
    walk would produce and what makes a single upstream rename unreadable."""
    repo_root = repo_of(agent_dir)
    (bundle / "agents" / "skills" / "test-skill" / "extra.md").write_text("x\n")
    runner.invoke(app, ["install-skills", "--agent", "claude"])
    forgotten = _forget_one_item(repo_root, "skills/test-skill")
    held = [p for p in (repo_root / forgotten).rglob("*") if p.is_file()]

    out = runner.invoke(app, ["doctor"]).output

    assert len(held) > 1, "fixture must hold several files for this to mean anything"
    assert out.count(forgotten) == 1
    assert "1 path is not on record" in out


def test_doctor_does_not_report_a_command_the_user_wrote_themselves(
    agent_dir: Path,
) -> None:
    """`.claude/` is the user's own agent directory. wfctl copies into it, but a
    slash command someone authored there is not wfctl's abandoned output — and
    under this contract, reporting it would fail their build over their file."""
    repo_root = repo_of(agent_dir)
    runner.invoke(app, ["install-skills", "--agent", "claude"])
    mine = repo_root / ".claude" / "commands" / "my-own-thing.md"
    mine.parent.mkdir(parents=True, exist_ok=True)
    mine.write_text("mine\n")

    result = runner.invoke(app, ["doctor"])

    assert "my-own-thing" not in result.output
    assert result.exit_code == 0


def test_doctor_does_not_report_a_skill_the_repo_commits_beside_the_installed_ones(
    agent_dir: Path,
) -> None:
    """`.agents/skills/` is shared ground: a project may commit its own skills
    there, ignoring the tree and naming its own as exceptions.

    Found against pfms, which does exactly that and was told to delete eleven
    committed files — the four `pfms-*` skills, `verifier-storybook`, and the
    `speckit.git.*` commands — on doctor's say-so. Absent from the record and
    tracked means the repo owns it, not that wfctl orphaned it.

    Asserts the orphan beside it still reports, because the cheap wrong fix is a
    fallback that treats everything as tracked and silences the check outright.
    """
    repo_root = repo_of(agent_dir)
    runner.invoke(app, ["install-skills", "--agent", "claude"])
    forgotten = _forget_one_item(repo_root, "test-cmd.md")

    mine = repo_root / ".agents" / "skills" / "proj-own-skill"
    mine.mkdir(parents=True, exist_ok=True)
    (mine / "SKILL.md").write_text("# proj-own-skill\n")
    subprocess.run(
        ["git", "-C", str(repo_root), "add", "-f", ".agents/skills/proj-own-skill"],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_root), "commit", "-m", "add project skill"],
        check=True, capture_output=True,
    )

    result = runner.invoke(app, ["doctor"])

    assert "proj-own-skill" not in result.output
    assert forgotten in result.output, "an untracked orphan must still be named"
    assert result.exit_code == 0


def test_doctor_does_not_report_a_hand_authored_tracker_config(
    bundle: Path, agent_dir: Path
) -> None:
    """`.agents/trackers/` is shared ground wearing an owned tree's prefix.

    A Jira config hand-authored there, the way `/scaffold-tracker` documents, is
    the repository's. Scanning it would call the repo's own config abandoned and
    fail its build over a file wfctl never wrote.
    """
    repo_root = repo_of(agent_dir)
    mine = repo_root / ".agents" / "trackers" / "jira.json"
    mine.parent.mkdir(parents=True)
    mine.write_text('{"verbs": {"list": "jira issue list"}}\n')
    runner.invoke(app, ["install-skills", "--agent", "claude", "--tracker", "jira"])

    result = runner.invoke(app, ["doctor"])

    assert "jira.json" not in result.output
    assert result.exit_code == 0
    assert mine.exists(), "report-only, and this one is not wfctl's file at all"


def test_an_orphan_is_reported_even_as_its_directorys_last_recorded_entry(
    agent_dir: Path,
) -> None:
    """The scan reads fixed destinations, not the parents of recorded paths.

    Derived from the record, a directory whose last recorded entry falls out drops
    out of the scan with it — so the orphan goes unreported in exactly the case
    the check exists for. Here `.agents/commands/` holds one recorded file and it
    is the one that falls out.
    """
    repo_root = repo_of(agent_dir)
    runner.invoke(app, ["install-skills", "--agent", "claude"])
    forgotten = _forget_one_item(repo_root, ".agents/commands/test-cmd.md")
    remaining = [
        i["path"]
        for i in _recorded_items(_manifest(repo_root))
        if i["path"].startswith(".agents/commands/")
    ]

    result = runner.invoke(app, ["doctor"])

    assert remaining == [], "fixture must leave the directory with nothing recorded"
    assert forgotten in result.output
    assert result.exit_code == 0


def test_doctor_reports_a_mirror_left_behind_when_a_skill_stops_being_mirrored(
    bundle: Path, agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#110. `.claude/skills/` is a selective mirror, so its orphans have no twin.

    Every other agent destination copies a base source whole, and a rename there
    orphans the `.agents/` copy alongside it — which the scan already reports.
    Dropping a name from `_MIRRORED_SKILLS` orphans nothing under `.agents/`: the
    skill stays installed and recorded there, and only the `.claude/` copy falls
    off the record. Before this, nothing named it, ever.

    Un-mirrors for real rather than editing the record, because the install that
    stops mirroring is the link in the chain the fix depends on. That install now
    keeps the path on record flagged as dropped (#38), so this travels doctor's
    flag route; `_forget_one_item` covers the disk-scan route, which still owns
    orphans left by an install that predates the flag.

    Reads the name out of `_MIRRORED_SKILLS` rather than hardcoding one: a literal
    would keep passing as a no-op the day that skill stops being mirrored.
    """
    repo_root = repo_of(agent_dir)
    name = sorted(_MIRRORED_SKILLS)[0]
    skill = bundle / "agents" / "skills" / name
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(f"# {name}\n")
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    mirror = repo_root / ".claude" / "skills" / name
    assert mirror.is_dir(), "fixture must install the mirror before un-mirroring it"

    monkeypatch.setattr("wfctl.cli._MIRRORED_SKILLS", _MIRRORED_SKILLS - {name})
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])

    result = runner.invoke(app, ["doctor"])

    dropped = [
        i for i in _recorded_items(_manifest(repo_root))
        if i["path"] == f".claude/skills/{name}"
    ]
    assert dropped and dropped[0].get("orphaned"), (
        "the install must keep the path on record and flag it, or nothing names "
        "it after its own run"
    )
    assert mirror.exists(), "the copy stays on disk — that is the whole problem"
    assert f".claude/skills/{name}" in result.output
    assert result.exit_code == 1

    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes", "--prune"])

    assert not mirror.exists()
    assert runner.invoke(app, ["doctor"]).exit_code == 0


def test_a_skill_dropped_from_the_bundle_leaves_an_existing_install_on_prune(
    bundle: Path, agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#698 stops shipping skills a project already has, and the listing shrinks
    there only if the upgrade removes them.

    A mirrored skill lives in three places once installed: its `.agents/skills/`
    copy, its wrapper under `.agents/commands/`, and the `.claude/skills/`
    mirror. The upgrade reports all three and deletes nothing, since only the
    manifest says wfctl wrote them and only `--prune` acts on that. The project's
    own skill beside them and the tracker config stay, because nothing recorded
    them as wfctl's output. The tracker half is #209, where a second install once
    read the config as dropped and `--prune` would have deleted it.
    """
    repo_root = repo_of(agent_dir)
    name = "gone-skill"
    skill = bundle / "agents" / "skills" / name
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(f"# {name}\n")
    wrapper = bundle / "agents" / "commands" / f"{name}.md"
    wrapper.write_text(f"Read `.agents/skills/{name}/SKILL.md`.\n")
    monkeypatch.setattr("wfctl.cli._MIRRORED_SKILLS", frozenset({*_MIRRORED_SKILLS, name}))
    config = repo_root / ".agents" / "trackers" / "hub.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"verbs": {"list": ["true"]}}\n')
    runner.invoke(app, ["install-skills", "--agent", "claude", "--tracker", "hub", "--yes"])
    own = repo_root / ".claude" / "skills" / "my-own"
    own.mkdir(parents=True)
    (own / "SKILL.md").write_text("# my-own\n")
    dropped = [
        repo_root / ".agents" / "skills" / name,
        repo_root / ".agents" / "commands" / f"{name}.md",
        repo_root / ".claude" / "skills" / name,
    ]
    assert all(p.exists() for p in dropped), "fixture must install all three first"

    shutil.rmtree(skill)
    wrapper.unlink()
    monkeypatch.setattr("wfctl.cli._MIRRORED_SKILLS", _MIRRORED_SKILLS)
    upgrade = runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])

    assert all(str(p.relative_to(repo_root)) in upgrade.output for p in dropped)
    assert all(p.exists() for p in dropped), "a run without --prune deletes nothing"

    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes", "--prune"])

    assert not any(p.exists() for p in dropped)
    assert (own / "SKILL.md").exists()
    assert config.exists()


def test_an_unmirrored_skill_keeps_its_agents_copy_and_gains_its_wrapper(
    bundle: Path, agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Taking a skill out of the mirror is not dropping it, which is the
    `speckit-brainstorm` case in #698.

    The prune removes the `.claude/skills/` copy and must leave the `.agents/`
    copy, since the wrapper still reads it by path. A same-named wrapper was
    suppressed on the Claude layer while the mirror existed, and it now
    installs there, so the skill keeps a typed route.
    `test_doctor_reports_a_mirror_left_behind_when_a_skill_stops_being_mirrored`
    covers what `doctor` says in between.
    """
    repo_root = repo_of(agent_dir)
    name = "kept-skill"
    skill = bundle / "agents" / "skills" / name
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(f"# {name}\n")
    (bundle / "agents" / "commands" / f"{name}.md").write_text(
        f"Read `.agents/skills/{name}/SKILL.md`.\n"
    )
    monkeypatch.setattr("wfctl.cli._MIRRORED_SKILLS", frozenset({*_MIRRORED_SKILLS, name}))
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    assert not (repo_root / ".claude" / "commands" / f"{name}.md").exists()

    monkeypatch.setattr("wfctl.cli._MIRRORED_SKILLS", _MIRRORED_SKILLS)
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes", "--prune"])

    assert not (repo_root / ".claude" / "skills" / name).exists()
    assert (repo_root / ".agents" / "skills" / name / "SKILL.md").exists()
    assert (repo_root / ".claude" / "commands" / f"{name}.md").exists()


def test_doctor_does_not_report_a_claude_skill_the_user_wrote_themselves(
    agent_dir: Path,
) -> None:
    """The layer gate is not enough — `.claude/skills/` is shared ground in a repo
    that *did* install for claude, and that is the common repo.

    Claude Code and its plugins keep project-local skills there, and `.claude/` is
    commonly gitignored whole (this repo's own `.gitignore` does it), so
    `_tracked_paths` cannot exempt a hand-authored skill the way it can under
    `.agents/`. Reporting one claims wfctl installed it, tells the reader to
    delete it, and exits 1 in their CI — over their file.

    What separates the two is the base-layer copy: a mirror is a copy of a skill
    under `.agents/skills/`, and a skill someone wrote has no counterpart there.
    """
    repo_root = repo_of(agent_dir)
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    mine = repo_root / ".claude" / "skills" / "my-own-skill"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text("mine\n")
    assert not (repo_root / ".agents" / "skills" / "my-own-skill").exists(), (
        "a hand-authored claude skill has no base-layer copy — that is the tell"
    )

    result = runner.invoke(app, ["doctor"])

    assert "my-own-skill" not in result.output
    assert result.exit_code == 0


def test_doctor_does_not_report_a_claude_skill_in_a_bob_installed_repo(
    agent_dir: Path,
) -> None:
    """The mirror root is scanned only because the claude layer wrote to it.

    Under `--agent bob`, `.claude/` is entirely the user's — wfctl never put a
    file there — so a skill someone keeps in it is theirs, and reporting it would
    fail their build over their own work. The gate is the manifest's claude entry,
    not the directory's existence.

    Asserts an orphan in an owned tree still reports, because a gate that
    silenced the scan outright would pass the first assertion for the wrong
    reason.
    """
    repo_root = repo_of(agent_dir)
    runner.invoke(app, ["install-skills", "--agent", "bob", "--yes"])
    mine = repo_root / ".claude" / "skills" / "my-own-skill"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text("mine\n")
    forgotten = _forget_one_item(repo_root, ".agents/commands/test-cmd.md")

    result = runner.invoke(app, ["doctor"])

    assert "my-own-skill" not in result.output
    assert forgotten in result.output, "an orphan in an owned tree must still be named"


def test_doctor_does_not_report_a_hand_placed_skill_as_abandoned(
    agent_dir: Path,
) -> None:
    """#183. `.agents/skills/` is shared ground too, and the signal #87 used
    cannot reach here.

    #87 drew the line at git tracking, which works because a repo committing its
    own skills names them as exceptions to the gitignore. An *uncommitted*
    hand-placed skill has no such signal: being untracked is exactly what it
    shares with an orphan, so `_tracked_paths` passes it straight through.

    Before this, `doctor` told the reader wfctl had installed the skill, that it
    was dropped upstream, and to delete it — three claims about a file wfctl never
    wrote — and exited 1 every run, so the repo could never be green while the
    skill existed.

    The path is still named. Silence would be the other wrong answer, and the
    test below is what stops this one from being reached by turning the check
    off.
    """
    repo_root = repo_of(agent_dir)
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    mine = repo_root / ".agents" / "skills" / "my-own-skill"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text("# my-own-skill\n")

    result = runner.invoke(app, ["doctor"])

    assert "my-own-skill" in result.output, "named, but not as a finding"
    assert "no longer shipped" not in result.output
    assert "by hand" not in result.output, "naming a path is not advice to delete it"
    assert "--prune" not in result.output
    assert result.exit_code == 0


def test_doctor_still_fails_on_a_path_the_install_really_did_stop_shipping(
    bundle: Path, agent_dir: Path
) -> None:
    """The half of #183 that gets skipped: the fix must narrow the verdict, not
    silence the check.

    Renames a file the bundle ships between two real installs, so the flag is
    written by the code path that writes it in production rather than asserted
    into a fixture. That is the one case wfctl has evidence for — it watched the
    path stop being shipped — and it is the case that keeps exiting 1 with
    `--prune` as its remedy.
    """
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    _rename_shipped_command(bundle, "test-cmd.md", "speckit.test-cmd.md")
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])

    result = runner.invoke(app, ["doctor"])

    assert ".claude/commands/test-cmd.md" in result.output
    assert "no longer shipped" in result.output
    assert "wfctl install-skills --prune" in result.output
    assert result.exit_code == 1
    assert (repo_root / ".claude" / "commands" / "test-cmd.md").exists(), (
        "report-only: doctor never removes what it names"
    )


def test_doctor_keeps_the_two_halves_apart_when_one_run_holds_both(
    bundle: Path, agent_dir: Path
) -> None:
    """The case the old code spent bespoke wording on, and the one a later
    refactor would quietly re-merge.

    A `--prune` line attached to the informational block would send the reader to
    a command that removes what the manifest lists — precisely what those paths
    are not — and it is invisible in a run holding only one of the halves.
    """
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    _rename_shipped_command(bundle, "test-cmd.md", "speckit.test-cmd.md")
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    mine = repo_root / ".agents" / "skills" / "my-own-skill"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text("# my-own-skill\n")

    out = runner.invoke(app, ["doctor"]).output
    info, _, warning = out.partition("no longer shipped")

    assert "my-own-skill" in info and "my-own-skill" not in warning
    assert "test-cmd.md" in warning and "test-cmd.md" not in info
    assert "--prune" not in info, "the remedy must not attach to the named half"


def test_doctor_names_a_bracketed_path_verbatim(agent_dir: Path) -> None:
    """A path in this block is one wfctl did not write, so its name is entirely
    the user's — and it is printed through rich markup.

    Unescaped, `[draft]-skill` renders as `-skill`: a different path, in the one
    block whose whole job is naming the path, about a file the reader then goes
    looking for.

    Not the MarkupError a closing tag would raise. `[/x]` needs a slash, so no
    single path component can carry one, and the scan is one level deep — the
    crash is unreachable here even though the same string raises off a filesystem.
    """
    repo_root = repo_of(agent_dir)
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    (repo_root / ".agents" / "skills" / "[draft]-skill").mkdir(parents=True)

    result = runner.invoke(app, ["doctor"])

    assert "[draft]-skill" in result.output
    assert result.exit_code == 0


def test_the_prune_doctor_advises_names_the_layer_it_has_to_reach(
    bundle: Path, agent_dir: Path
) -> None:
    """`install-skills` diffs only the layers the run installs, so a bare
    `--prune` never touches `.claude/` — pinned one file over by
    `test_deselecting_an_agent_layer_does_not_orphan_the_paths_it_installed`.

    Advising the bare form for an agent-layer path is advice that runs, reports
    success, changes nothing, and leaves doctor exiting 1 on the next run.
    """
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    _rename_shipped_command(bundle, "test-cmd.md", "speckit.test-cmd.md")
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])

    out = runner.invoke(app, ["doctor"]).output

    assert "wfctl install-skills --agent claude --prune" in out


def test_the_prune_doctor_advises_keeps_the_source_the_layer_was_installed_from(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path
) -> None:
    """`--from` is one-shot, so a repair that omits it does not fail — it
    succeeds, reinstalls the running release over the branch under test, and
    reports the layer green.

    That is the repair destroying the thing it was called to check, and
    `/start-session` runs this line unattended. The stale-skills repair carries
    `--from` for exactly this reason; this one is the same command.

    Quoted, because a source under a directory holding a space printed as two
    arguments and the second was rejected.
    """
    source = _named_source(tmp_path_factory.mktemp("named source"))
    runner.invoke(app, ["install-skills", "--from", str(source), "--yes"])
    (source / "agents" / "commands" / "test-cmd.md").rename(
        source / "agents" / "commands" / "speckit.test-cmd.md"
    )
    runner.invoke(app, ["install-skills", "--from", str(source), "--yes"])

    out = runner.invoke(app, ["doctor"]).output

    assert "no longer shipped" in out, "fixture must produce a flagged path"
    assert f"--from '{source}' --prune" in out


def test_doctor_is_silent_when_every_installed_path_is_still_recorded(
    agent_dir: Path,
) -> None:
    runner.invoke(app, ["install-skills", "--agent", "claude"])

    result = runner.invoke(app, ["doctor"])

    assert "no longer shipped" not in result.output
    assert "not on record" not in result.output, (
        "the informational block must stay silent too — an assertion on the "
        "warning alone would pass with it printing on every clean repo"
    )
    assert result.exit_code == 0


# --- bundle-vs-manifest check (#494) ---
#
# The gap: after a bundle update renames a file, the old path stays in the
# manifest as a valid (non-orphaned) entry until `install-skills` runs. `doctor`
# now detects this by comparing each recorded path against the current bundle,
# and reports it with the same `install-skills --prune` remedy — before any
# install has been re-run.
#
# The key difference from the flagged-orphan path: here `install-skills` has
# *not* been re-run since the rename, so no `orphaned` flag is set in the
# manifest. The finding comes purely from the bundle-vs-manifest comparison.


def test_doctor_reports_a_recorded_path_the_bundle_no_longer_ships(
    bundle: Path, agent_dir: Path
) -> None:
    """A bundle rename before install-skills re-runs is reported by doctor.

    The incident that motivated #494: twelve hyphen-named commands stayed on
    disk and in the manifest after wfctl renamed them to dot-named. doctor said
    only "skills stale, reinstall" — it did not name the specific files.

    Simulated by installing, renaming the file in the bundle (not re-running
    install-skills), and asserting doctor names the old path.
    """
    runner.invoke(app, ["install-skills"])
    _rename_shipped_command(bundle, "test-cmd.md", "speckit.test-cmd.md")

    result = runner.invoke(app, ["doctor"])

    assert ".agents/commands/test-cmd.md" in result.output
    assert "no longer shipped" in result.output
    assert "wfctl install-skills --prune" in result.output
    assert result.exit_code == 1


def test_doctor_reports_a_bundle_drop_for_all_agent_layers(
    bundle: Path, agent_dir: Path
) -> None:
    """The check covers agent-layer paths, not only the base layer.

    A rename in agents/commands orphans both .agents/commands/<name> (base)
    and .claude/commands/<name> (agent layer). Both must be named.
    """
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    _rename_shipped_command(bundle, "test-cmd.md", "speckit.test-cmd.md")

    result = runner.invoke(app, ["doctor"])

    assert ".agents/commands/test-cmd.md" in result.output
    assert ".claude/commands/test-cmd.md" in result.output
    assert result.exit_code == 1


def test_doctor_is_silent_when_bundle_still_ships_every_recorded_path(
    agent_dir: Path,
) -> None:
    """No false positives: a clean install with no bundle change is still green.

    Pins the new comparison against the trivially-passing case — a bundle that
    still ships everything recorded.
    """
    runner.invoke(app, ["install-skills", "--agent", "claude"])

    result = runner.invoke(app, ["doctor"])

    assert "no longer shipped" not in result.output
    assert result.exit_code == 0


def test_doctor_reports_a_wrapper_the_claude_layer_no_longer_installs(
    bundle: Path, agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The source wrapper stays in the bundle, and the installer still stops
    emitting it for the Claude layer once its name is in `_MIRRORED_SKILLS`.

    A consumer who installed Claude before the name joined that set keeps two
    registrations for one slash command. The bundle file still exists, so a check
    that only asks whether the source exists reads the path as shipped, and
    `content_hash` does not cover the Python table either, so the layer reads
    current at the same time. Only asking what the installer would plan today
    names it.
    """
    repo_root = repo_of(agent_dir)
    # A second command keeps the Claude layer non-empty once the first is
    # suppressed; a layer that installs nothing reads as deselected, not diffed.
    (bundle / "agents" / "commands" / "other-cmd.md").write_text("# other\n")
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    assert (repo_root / ".claude" / "commands" / "test-cmd.md").exists()
    monkeypatch.setattr(
        "wfctl.cli._MIRRORED_SKILLS", frozenset({*_MIRRORED_SKILLS, "test-cmd"})
    )

    result = runner.invoke(app, ["doctor"])

    assert ".claude/commands/test-cmd.md" in result.output
    assert ".agents/commands/test-cmd.md" not in result.output, "base still ships it"
    assert "install-skills --agent claude --prune" in result.output
    assert result.exit_code == 1

    runner.invoke(app, ["install-skills", "--agent", "claude", "--prune", "--yes"])

    assert not (repo_root / ".claude" / "commands" / "test-cmd.md").exists()
    assert (repo_root / ".agents" / "commands" / "test-cmd.md").exists()
    assert runner.invoke(app, ["doctor"]).exit_code == 0, "the printed repair clears it"


def test_doctor_is_silent_on_a_pre_layer_manifest(
    bundle: Path, agent_dir: Path
) -> None:
    """A repo installed before the layer split is not reported as having dropped paths.

    That manifest records every `.agents/*` path under the agent key, while the
    installer now plans those same paths as `base`. A check that only asks the
    recorded layer's plan reads each still-shipped path as dropped, and doctor
    exits 1 on a valid install. The installer's own orphan diff is not keyed by
    layer for the same reason.
    """
    repo_root = repo_of(agent_dir)
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    manifest_file = repo_root / ".wf-skills-manifest.json"
    manifest = json.loads(manifest_file.read_text())
    legacy_items = [i for entry in manifest.values() for i in entry.get("items", [])]
    manifest_file.write_text(
        json.dumps({"claude": {**manifest["claude"], "items": legacy_items}})
    )

    result = runner.invoke(app, ["doctor"])

    assert "no longer shipped" not in result.output, result.output
    assert ".agents/commands/test-cmd.md" not in result.output


def test_doctor_skips_bundle_check_for_from_source_layers(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path
) -> None:
    """Layers installed from a named --from source are not checked against the
    running bundle — we cannot walk an arbitrary checkout from here.

    Confirmed by renaming a file in the running bundle after a --from install:
    the renamed path must not appear in doctor's output.
    """
    source = _named_source(tmp_path_factory.mktemp("named source"))
    runner.invoke(app, ["install-skills", "--from", str(source), "--yes"])

    # Rename in the *running* bundle — the --from source is unchanged.
    from wfctl import install
    running_bundle = install.BUNDLE_ROOT
    cmd = running_bundle / "agents" / "commands" / "test-cmd.md"
    if cmd.exists():
        cmd.rename(running_bundle / "agents" / "commands" / "speckit.test-cmd.md")

    result = runner.invoke(app, ["doctor"])

    # The --from layer is skipped; no false positive from the running bundle.
    assert "no longer shipped" not in result.output


def test_doctor_does_not_scan_for_abandoned_entries_with_nothing_installed(
    agent_dir: Path,
) -> None:
    """With no layers recorded, every file in the owned trees is unrecorded. The
    scan sits behind the manifest gate so it never reports all of them."""
    repo_root = repo_of(agent_dir)
    (repo_root / ".agents" / "commands").mkdir(parents=True)
    (repo_root / ".agents" / "commands" / "stray.md").write_text("x\n")

    result = runner.invoke(app, ["doctor"])

    assert "no longer shipped" not in result.output
    assert "Nothing installed" in result.output


# --- a bundle that is not there ---
#
# `_bundle.content_hash` raises rather than fingerprinting an empty tree, so
# both callers have to turn that into a CLI error. Reached by emptying the fake
# bundle, which is what a wheel that lost its vendored trees looks like.

def test_doctor_errors_on_a_missing_bundle(bundle: Path, agent_dir: Path) -> None:
    """A broken install exits 1 with the reason, not a traceback."""
    runner.invoke(app, ["install-skills", "--agent", "claude"])
    shutil.rmtree(bundle / "agents")

    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1
    assert "no bundled trees" in result.output
    assert "reinstall the package" in result.output


def test_install_skills_errors_on_a_missing_bundle(bundle: Path, agent_dir: Path) -> None:
    """Same for install-skills, and it leaves the repo untouched.

    The hash is taken before the copy for this reason: failing afterwards would
    leave files on disk with no manifest naming them, which uninstall cannot undo.
    """
    repo_root = repo_of(agent_dir)
    shutil.rmtree(bundle / "agents")

    result = runner.invoke(app, ["install-skills", "--agent", "claude"])
    assert result.exit_code == 1
    assert "no bundled trees" in result.output
    assert not (repo_root / ".wf-skills-manifest.json").exists()
    assert not (repo_root / ".agents").exists()


def test_reinstall_migrates_a_pre_change_record(agent_dir: Path) -> None:
    """One install is the whole migration, and it takes the dead keys with it.

    `repo`/`ref`/`commit` describe a fetch that no longer happens, so they are
    dropped rather than carried: a record asserting a commit the tool cannot act
    on is worse than one that says nothing about where the files came from.
    """
    repo_root = repo_of(agent_dir)
    runner.invoke(app, ["install-skills", "--agent", "claude"])
    with _edit_manifest(repo_root) as manifest:
        entry = manifest["claude"]
        del entry["content_hash"]
        del entry["wfctl_version"]
        entry["repo"] = "https://github.com/aamarin/wf-skills"
        entry["ref"] = "main"
        entry["commit"] = "9ee468a" + "0" * 33

    assert runner.invoke(app, ["install-skills", "--agent", "claude"]).exit_code == 0
    entry = json.loads((repo_root / ".wf-skills-manifest.json").read_text())["claude"]
    assert not {"repo", "ref", "commit"} & entry.keys()
    assert entry["wfctl_version"] == version("wfctl")
    assert entry["content_hash"]


def test_uninstall_restores_backups_recorded_before_the_change(agent_dir: Path) -> None:
    """A backup pointer written by the old code still restores after migrating.

    `items` is the one part of a record that cannot be recomputed: it names the
    user's file and where their copy of it went. A rewrite that dropped the dead
    provenance keys and took `backup` with it would lose their content silently,
    on the install that was meant to be a no-op.
    """
    repo_root = repo_of(agent_dir)
    mine = repo_root / ".agents" / "commands" / "test-cmd.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("# mine, not wfctl's\n")

    runner.invoke(app, ["install-skills", "--yes"])  # backs `mine` up
    with _edit_manifest(repo_root) as manifest:
        entry = manifest["base"]
        del entry["content_hash"]
        entry["commit"] = "9ee468a" + "0" * 33
    backup = json.loads((repo_root / ".wf-skills-manifest.json").read_text())
    recorded = {i["path"]: i["backup"] for i in backup["base"]["items"]}
    assert recorded[".agents/commands/test-cmd.md"], "precondition: a backup was taken"

    runner.invoke(app, ["install-skills", "--yes"])  # the migrating re-install
    assert runner.invoke(app, ["uninstall-skills", "--agent", "base"]).exit_code == 0
    assert mine.read_text() == "# mine, not wfctl's\n"


def test_doctor_says_nothing_about_a_layer_that_installed_nothing(agent_dir: Path) -> None:
    """`none` has no targets of its own, so there is no entry to check.

    doctor iterates the manifest's layer keys, so an entry written for an empty
    layer would produce a staleness verdict about a layer holding no files —
    and, being hash-compared like any other, could report it as stale.
    """
    repo_root = repo_of(agent_dir)
    assert runner.invoke(app, ["install-skills", "--agent", "none"]).exit_code == 0
    assert "none" not in json.loads((repo_root / ".wf-skills-manifest.json").read_text())
    assert "none:" not in runner.invoke(app, ["doctor"]).output


@pytest.mark.real_version_check
def test_doctor_skills_verdict_survives_an_offline_release_check(
    bundle: Path, agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The skills verdict is local, so losing the network must not weaken it.

    The release check needs `ls-remote`; the skills check no longer does. When
    the first goes dark it reports ⚠ and returns 0, and a stale layer still has
    to drive the exit code — otherwise `doctor` is quietly advisory offline.
    """
    runner.invoke(app, ["install-skills", "--agent", "claude"])
    (bundle / "agents" / "skills" / "test-skill" / "SKILL.md").write_text("# v2\n")
    monkeypatch.setattr(
        subprocess, "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, 1, stdout="", stderr="no route"),
    )

    result = runner.invoke(app, ["doctor"])
    assert "couldn't check releases" in result.output
    assert "claude: bundled skills changed since install" in result.output
    assert result.exit_code == 1


def test_layer_destinations_are_disjoint() -> None:
    """No two layers may write the same path.

    This is what makes the backup cross-attribution unreachable rather than
    patched: if the base layer and an agent layer never share a destination,
    one layer's install can never mistake another's files for the user's. The
    invariant is enforced here rather than in a comment, because a future agent
    entry would otherwise reintroduce the collision silently.
    """
    from wfctl import cli

    base = getattr(cli, "_BASE_TARGETS", [])
    assert base, "_BASE_TARGETS must exist and be non-empty"

    seen: dict[str, str] = {}
    collisions: list[str] = []
    for layer, targets in [("base", base), *cli._AGENT_TARGETS.items()]:
        for _src, dst in targets:
            if dst in seen:
                collisions.append(f"{dst!r}: claimed by both {seen[dst]!r} and {layer!r}")
            seen[dst] = layer

    assert not collisions, "layers share destinations:\n  " + "\n  ".join(collisions)


def test_bare_install_writes_agents_only(agent_dir: Path) -> None:
    """No --agent means no assistant-specific files."""
    import json
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    result = runner.invoke(app, ["install-skills"])
    assert result.exit_code == 0

    assert (repo_root / ".agents" / "skills" / "test-skill").exists()
    assert (repo_root / ".agents" / "commands" / "test-cmd.md").exists()
    assert not (repo_root / ".claude").exists()
    assert not (repo_root / ".bob").exists()
    assert not (repo_root / ".github").exists()

    manifest = json.loads((repo_root / ".wf-skills-manifest.json").read_text())
    assert list(manifest) == ["base"]
    for item in manifest["base"]["items"]:
        assert item["path"].startswith((".agents/", ".specify/")), item["path"]


def _summary_layers(output: str) -> dict[str, str]:
    """Parse the per-layer summary block into {layer: counts}.

    Scoped to the block after the ✓ line so assertions cannot be satisfied by
    the opt-in hint below it, which legitimately names the same agents.
    """
    lines = output.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("✓ Installed"))
    # Rich wraps the repo URL onto its own continuation line, so the summary
    # does not necessarily start immediately after the ✓. Take the run of
    # indented lines up to the blank that separates it from the opt-in hint.
    layers = {}
    for line in lines[start + 1:]:
        if not line.strip():
            break
        if not line.startswith("  "):
            continue
        layer, _, counts = line.strip().partition("  ")
        layers[layer] = counts.strip()
    return layers


def test_install_summary_reports_per_layer_counts(agent_dir: Path) -> None:
    """Counts are per layer and per kind, never one total that
    reads as a skill count. A layer contributing nothing is omitted, not `0`."""
    bare = runner.invoke(app, ["install-skills"])
    assert bare.exit_code == 0
    layers = _summary_layers(bare.output)
    assert list(layers) == ["base"], layers
    assert "1 skill" in layers["base"] and "1 command" in layers["base"]
    # A count is a bare number before a noun; `0.21.0 — ` in the ✓ line is not one.
    assert not re.search(r"(?<![\d.])0 [a-z]", bare.output)  # never a zero count anywhere

    claude = runner.invoke(
        app, ["install-skills", "--agent", "claude"]
    )
    assert claude.exit_code == 0
    layers = _summary_layers(claude.output)
    assert list(layers) == ["base", "claude"], layers
    assert "1 command" in layers["claude"]


def test_a_file_beside_the_skills_is_not_counted_as_one(
    agent_dir: Path, repo_root: Path, bundle: Path
) -> None:
    """`NOTICES.md` has to sit inside `agents/skills` to reach an installed
    project — `install-skills` mirrors that directory and nothing above it — and
    the loop that copies it plans every direct child under the source
    directory's kind. So the notice was installed correctly and counted as a
    skill, and a bare install reported one more skill than there are skill
    directories (#216).

    The count is what a reader checks the install against, and it is the only
    thing here that was wrong: the file lands either way."""
    (bundle / "agents" / "skills" / "NOTICES.md").write_text("# Third-party notices\n")

    result = runner.invoke(app, ["install-skills"])

    assert result.exit_code == 0
    counts = _summary_layers(result.output)["base"]
    installed = repo_root / ".agents" / "skills"
    assert (installed / "NOTICES.md").exists(), "the notice still has to be installed"
    assert "1 skill" in counts and "2 skill" not in counts, counts
    assert "1 notice" in counts, counts


def test_bare_install_prints_agent_optin_hint(agent_dir: Path) -> None:
    """After a base-only install, name every agent that has a layer and
    the command to add it. Derived from _AGENT_TARGETS so an agent added later
    is covered without editing this test."""
    from wfctl import cli
    bare = runner.invoke(app, ["install-skills"])
    opt_in = [a for a, targets in cli._AGENT_TARGETS.items() if targets]
    assert opt_in, "expected at least one agent with a layer of its own"
    for agent in opt_in:
        assert f"--agent {agent}" in bare.output
    assert "--agent none" not in bare.output  # no layer, nothing to opt into

    claude = runner.invoke(
        app, ["install-skills", "--agent", "claude"]
    )
    assert "install-skills --agent" not in claude.output


def test_upgrade_from_pre_layer_manifest_is_silent(agent_dir: Path) -> None:
    """A repo installed before the layer split upgrades quietly.

    The old shape recorded `.agents/*` under the agent key. This version plans
    those same paths as the base layer, so without unioning items across
    entries they read as files the user wrote — and the first install after
    upgrading would prompt to overwrite content wfctl installed itself, then
    back it up. The prompt aborts when there is no tty, which is how CI and
    workmux hooks would see it.
    """
    import json
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])

    # Install, then rewrite the manifest into the pre-split shape: one agent
    # entry owning every path, no `base` key.
    runner.invoke(
        app,
        ["install-skills", "--agent", "claude"],
    )
    manifest_file = repo_root / ".wf-skills-manifest.json"
    manifest = json.loads(manifest_file.read_text())
    legacy_items = [i for entry in manifest.values() for i in entry.get("items", [])]
    manifest_file.write_text(json.dumps({"claude": {**manifest["claude"], "items": legacy_items}}))

    backups_before = sorted(p.name for p in (repo_root / ".wf-skills-backup").glob("*"))

    # The upgrade path: a bare install, which is what the new default gives you.
    result = runner.invoke(app, ["install-skills"])

    assert result.exit_code == 0, result.output
    assert "will be overwritten" not in result.output
    assert "Backed up" not in result.output
    assert sorted(p.name for p in (repo_root / ".wf-skills-backup").glob("*")) == backups_before


def test_user_authored_file_is_still_backed_up(agent_dir: Path) -> None:
    """Unioning prior items must not relax detection of real user files.

    The guard on the test above — a path wfctl never installed is still foreign,
    still backed up, and still restored on uninstall.
    """
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])

    mine = repo_root / ".agents" / "commands" / "test-cmd.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("# mine, not wfctl's\n")

    result = runner.invoke(
        app, ["install-skills", "--yes"]
    )
    assert result.exit_code == 0
    assert "Backed up 1" in result.output
    assert mine.read_text() == "# test-cmd\n"

    result = runner.invoke(app, ["uninstall-skills", "--agent", "base"])
    assert result.exit_code == 0
    assert mine.read_text() == "# mine, not wfctl's\n"


def test_agent_copilot_writes_github_skills(agent_dir: Path) -> None:
    """One command, on a repo with no prior install, and the
    skills land unmodified — `.agents/skills/<name>/SKILL.md` is already the
    shape Copilot's skills layout expects, so there is nothing to transform."""
    import json
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    result = runner.invoke(
        app,
        ["install-skills", "--agent", "copilot"],
    )
    assert result.exit_code == 0

    installed = repo_root / ".github" / "skills" / "test-skill" / "SKILL.md"
    assert installed.exists()
    assert installed.read_text() == (repo_root / ".agents" / "skills" / "test-skill" / "SKILL.md").read_text()
    # Its own root only — no other agent's paths.
    assert not (repo_root / ".claude").exists()
    assert not (repo_root / ".bob").exists()

    manifest = json.loads((repo_root / ".wf-skills-manifest.json").read_text())
    assert sorted(manifest) == ["base", "copilot"]
    assert all(i["path"].startswith(".github/") for i in manifest["copilot"]["items"])


def test_agent_codex_names_the_trust_it_needs_and_installs_base(agent_dir: Path) -> None:
    """Codex ignores the project's `.codex/rules/` until the person trusts the
    project, and nothing else says so. A rules file Codex never loads asks
    nothing, so the install names the step. The base layer still lands, since
    Codex reads its skills from `.agents/`."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    result = runner.invoke(
        app,
        ["install-skills", "--agent", "codex"],
    )
    assert result.exit_code == 0
    assert "AGENTS.md" in result.output
    assert "trusted" in result.output

    assert (repo_root / ".agents" / "skills" / "test-skill").exists()


def test_unknown_agent_exits_listing_accepted_names(agent_dir: Path) -> None:
    """An unrecognised agent fails loudly and says what is accepted;
    `none` remains a valid way to ask for the base layer explicitly."""
    from wfctl import cli
    bad = runner.invoke(
        app,
        ["install-skills", "--agent", "nope"],
    )
    assert bad.exit_code == 1
    for name in cli._AGENT_TARGETS:
        assert name in bad.output, f"{name} missing from the accepted list"

    ok = runner.invoke(
        app, ["install-skills", "--agent", "none"]
    )
    assert ok.exit_code == 0


def test_backup_hint_names_a_command_that_restores(agent_dir: Path) -> None:
    """The restore hint must name the layer that took the backup, not --agent.

    A bare install backs up under `base`, so a hint built from the requested
    agent said `--agent none` — which matches no manifest entry and silently
    does nothing, leaving the user's file overwritten with no working way back.
    """
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])

    mine = repo_root / ".agents" / "commands" / "test-cmd.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("# mine, not wfctl's\n")

    result = runner.invoke(
        app, ["install-skills", "--yes"]
    )
    assert "uninstall-skills --agent base" in result.output
    assert "--agent none" not in result.output

    # Follow the printed instruction literally — it has to actually restore.
    assert runner.invoke(app, ["uninstall-skills", "--agent", "base"]).exit_code == 0
    assert mine.read_text() == "# mine, not wfctl's\n"


def test_overwrite_prompt_names_the_owning_layer(agent_dir: Path) -> None:
    """Same hint, on the pre-overwrite confirmation — the earlier of the two."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    mine = repo_root / ".agents" / "commands" / "test-cmd.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("# mine\n")

    result = runner.invoke(
        app, ["install-skills"], input="n\n"
    )
    assert "uninstall-skills --agent base" in result.output


def test_legacy_none_entry_is_dropped_once_base_owns_its_paths(    agent_dir: Path
) -> None:
    """A pre-split `none` entry must not double-book paths `base` now owns.

    Left in place, `uninstall-skills --agent none` deletes files `base` still
    claims — and `doctor` reports a phantom layer. It is dropped only after
    base has recorded every path it held, so nothing is orphaned.
    """
    import json
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    manifest_file = repo_root / ".wf-skills-manifest.json"

    runner.invoke(app, ["install-skills"])
    base = json.loads(manifest_file.read_text())["base"]
    manifest_file.write_text(json.dumps({"none": base}))  # the pre-split shape

    result = runner.invoke(app, ["install-skills"])
    assert result.exit_code == 0
    manifest = json.loads(manifest_file.read_text())
    assert "none" not in manifest
    assert {i["path"] for i in manifest["base"]["items"]} >= {i["path"] for i in base["items"]}


def test_legacy_entry_holding_an_unowned_path_survives(agent_dir: Path) -> None:
    """The guard on the test above: dropping an entry must never orphan a path.

    An entry base does not fully cover still owns something — including the
    backup pointer for a user file — so it stays and remains uninstallable.
    """
    import json
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    manifest_file = repo_root / ".wf-skills-manifest.json"

    runner.invoke(app, ["install-skills"])
    base = json.loads(manifest_file.read_text())["base"]
    stale = {**base, "items": [*base["items"], {"path": ".elsewhere/thing", "backup": None}]}
    manifest_file.write_text(json.dumps({"none": stale}))

    runner.invoke(app, ["install-skills"])
    assert "none" in json.loads(manifest_file.read_text())


def test_declining_the_tracker_is_not_asked_again(bundle: Path, 
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tracker question is asked once, not once per install.

    Declining used to write nothing, so the question came back on every
    upgrade and there was no way to answer it permanently: `--tracker none`
    clears the key rather than recording an opt-out.
    """
    import os
    from wfctl import cli
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])

    first = runner.invoke(
        app, ["install-skills"], input="n\n1\nn\n"
    )
    assert "No issue tracker configured" in first.output

    # No input at all: a re-prompt would abort on EOF rather than pass.
    again = runner.invoke(app, ["install-skills"])
    assert again.exit_code == 0
    assert "No issue tracker configured" not in again.output
    assert not (repo_root / ".agents" / "trackers" / "github.json").exists()


def test_uninstall_defaults_to_the_layer_a_bare_install_writes(    agent_dir: Path
) -> None:
    """`install-skills` then `uninstall-skills`, both bare, must round-trip.

    The default stayed `claude` after install's moved to the base layer, so a
    bare uninstall reported nothing to remove.
    """
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    runner.invoke(app, ["install-skills"])
    assert (repo_root / ".agents" / "skills" / "test-skill").exists()

    result = runner.invoke(app, ["uninstall-skills"])
    assert result.exit_code == 0
    assert not (repo_root / ".agents" / "skills" / "test-skill").exists()


def test_removing_base_under_an_agent_layer_asks_first(agent_dir: Path) -> None:
    """Agent layers are views of the base, not copies — their command wrappers
    point into .agents/skills. Removing the base underneath one leaves it
    installed and broken, and `uninstall-skills` with no flags now targets the
    base, so this is the least-typed command in the tool.
    """
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    runner.invoke(
        app, ["install-skills", "--agent", "claude"]
    )

    declined = runner.invoke(app, ["uninstall-skills"], input="n\n")
    assert declined.exit_code != 0, "declining must abort"
    assert "claude" in declined.output
    assert (repo_root / ".agents" / "skills" / "test-skill").exists(), "aborted — nothing removed"

    confirmed = runner.invoke(app, ["uninstall-skills"], input="y\n")
    assert confirmed.exit_code == 0
    assert not (repo_root / ".agents" / "skills" / "test-skill").exists()


def test_removing_base_alone_does_not_ask(agent_dir: Path) -> None:
    """The guard is about dependents, not about the base being special: with no
    agent layer installed there is nothing to break, so no prompt."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    runner.invoke(app, ["install-skills"])

    result = runner.invoke(app, ["uninstall-skills"])  # no input to give
    assert result.exit_code == 0
    assert not (repo_root / ".agents" / "skills" / "test-skill").exists()


def test_removing_an_agent_layer_never_asks(agent_dir: Path) -> None:
    """Nothing depends on an agent layer, so removing one is always safe."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    runner.invoke(
        app, ["install-skills", "--agent", "claude"]
    )
    result = runner.invoke(app, ["uninstall-skills", "--agent", "claude"])
    assert result.exit_code == 0
    assert (repo_root / ".agents" / "skills" / "test-skill").exists(), "base survives"


def test_install_preserves_spec_root(agent_dir: Path) -> None:
    """`spec_root` is a bare string beside the layer entries, not a layer.

    Anything iterating layers does `manifest[key].get("items", [])`, so a string
    key that is not registered as a non-layer raises AttributeError on the next
    install — an upgrade breaking on config the user set is the failure this
    guards.
    """
    import json
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    runner.invoke(app, ["install-skills"])

    manifest_file = repo_root / ".wf-skills-manifest.json"
    manifest = json.loads(manifest_file.read_text())
    manifest["spec_root"] = "~/Development/pfms-specs"
    manifest_file.write_text(json.dumps(manifest))

    upgrade = runner.invoke(app, ["install-skills"])
    assert upgrade.exit_code == 0, upgrade.output
    assert json.loads(manifest_file.read_text())["spec_root"] == "~/Development/pfms-specs"


def test_doctor_runs_over_a_manifest_carrying_spec_root(
    agent_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`doctor` enumerates layers through the same helper as install."""
    import json
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    runner.invoke(app, ["install-skills"])

    manifest_file = repo_root / ".wf-skills-manifest.json"
    manifest = json.loads(manifest_file.read_text())
    manifest["spec_root"] = str(tmp_path / "elsewhere")
    manifest_file.write_text(json.dumps(manifest))

    monkeypatch.chdir(repo_root)
    result = runner.invoke(app, ["doctor"])
    assert "AttributeError" not in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception


def test_uninstall_preserves_spec_root(agent_dir: Path) -> None:
    """Uninstalling a layer is not a reason to drop repo config.

    `uninstall` deletes only its own agent key, so this should already hold —
    pinned rather than trusted, since nothing else would catch a regression that
    silently discards a user's spec root.
    """
    import json
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    runner.invoke(
        app, ["install-skills", "--agent", "claude"]
    )

    manifest_file = repo_root / ".wf-skills-manifest.json"
    manifest = json.loads(manifest_file.read_text())
    manifest["spec_root"] = "~/Development/pfms-specs"
    manifest_file.write_text(json.dumps(manifest))

    result = runner.invoke(app, ["uninstall-skills", "--agent", "claude"])
    assert result.exit_code == 0, result.output
    assert json.loads(manifest_file.read_text())["spec_root"] == "~/Development/pfms-specs"


def _doctor_in(repo_root: Path, monkeypatch: pytest.MonkeyPatch):
    """Run doctor in `repo_root`, without the real network version check."""
    monkeypatch.setattr("wfctl.cli._check_wfctl_version", lambda: 0)
    monkeypatch.chdir(repo_root)
    return runner.invoke(app, ["doctor"])


def test_doctor_reports_specs_left_behind_after_a_root_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recording a root does not migrate anything, and the
    recorded root is the only one consulted — so in-repo specs become invisible.
    Silent invisibility is the failure class this whole issue is about, so the
    transition gets reported.

    Must fire with no layers installed: a repo can record a spec root without
    ever having installed skills, and `doctor` returns early on an empty
    manifest — so the check has to run before that gate.
    """
    import json
    import subprocess

    repo = tmp_path / "proj"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    (repo / ".wf-skills-manifest.json").write_text(json.dumps({"spec_root": str(tmp_path / "elsewhere")}))
    (repo / "specs" / "18-left-behind").mkdir(parents=True)
    (repo / "specs" / "7-also-left").mkdir(parents=True)

    result = _doctor_in(repo, monkeypatch)

    assert "spec_root" in result.output
    assert "2" in result.output, "says how many, so the scale is visible"
    assert str(tmp_path / "elsewhere") in result.output
    assert (repo / "specs" / "18-left-behind").exists(), "reports only — never moves or deletes"


def test_doctor_is_quiet_when_specs_dir_is_empty_or_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No leftovers, no warning — the common case must stay silent."""
    import json
    import subprocess

    repo = tmp_path / "proj"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    (repo / ".wf-skills-manifest.json").write_text(json.dumps({"spec_root": str(tmp_path / "elsewhere")}))

    assert "still holds" not in _doctor_in(repo, monkeypatch).output

    (repo / "specs").mkdir()  # present but empty
    assert "still holds" not in _doctor_in(repo, monkeypatch).output


def test_doctor_is_quiet_without_a_recorded_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In-repo specs are correct when no root is recorded — that is the default."""
    import subprocess

    repo = tmp_path / "proj"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    (repo / "specs" / "18-normal").mkdir(parents=True)

    assert "still holds" not in _doctor_in(repo, monkeypatch).output


def test_doctor_fails_over_stranded_specs_and_passes_without_a_recorded_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stranded specs fail the run; the same repo with no recorded root does not.

    One repo, two manifests, so the only difference between the passing and
    failing runs is the recorded root — the property under test. Asserting a
    constant 1 against a fixture that always strands would pass for a check that
    ignores the manifest entirely.

    Asserted the reverse until the exit-code contract landed. A spec directory the
    tool has stopped reading is exactly the silent failure the spec_root feature
    exists to remove, so it is a finding, not a note.
    """
    import json
    import subprocess

    repo = tmp_path / "proj"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    (repo / "specs" / "18-left-behind").mkdir(parents=True)

    (repo / ".wf-skills-manifest.json").write_text(json.dumps({}))
    assert _doctor_in(repo, monkeypatch).exit_code == 0

    (repo / ".wf-skills-manifest.json").write_text(json.dumps({"spec_root": str(tmp_path / "elsewhere")}))
    stranded = _doctor_in(repo, monkeypatch)

    assert "still holds" in stranded.output
    assert stranded.exit_code == 1


def test_doctor_does_not_warn_when_the_root_is_the_in_repo_specs_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A recorded root pointing at `<repo>/specs` strands nothing.

    Compared unresolved, it looked like a mismatch: a relative value comes back
    resolved while repo_root does not have to be (WFCTL_REPO_ROOT is taken
    verbatim, and /tmp is a symlink on macOS). Doctor then told the reader to
    move specs from a directory to itself — wrong advice from the command whose
    job is being trusted about repo state.
    """
    import json
    import os
    import subprocess

    real = tmp_path / "proj"
    real.mkdir()
    subprocess.run(["git", "init", str(real)], check=True, capture_output=True)
    (real / "specs" / "18-here").mkdir(parents=True)
    (real / ".wf-skills-manifest.json").write_text(json.dumps({"spec_root": "specs"}))

    # An unresolved path to the same repo, which is what an env override gives.
    link = tmp_path / "via-symlink"
    os.symlink(real, link)
    monkeypatch.setenv("WFCTL_REPO_ROOT", str(link))

    result = _doctor_in(link, monkeypatch)

    assert "still holds" not in result.output, result.output


def test_doctor_does_not_warn_for_a_transient_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The warning is about what a manifest records, not what resolution returns.

    WFCTL_SPEC_DIR is a per-invocation escape hatch. Keyed on the resolved root,
    a one-off `WFCTL_SPEC_DIR=... wfctl doctor` announced "spec_root is set" in a
    repo that records nothing — and anyone who exports the var in a shell profile
    would be nagged to move their specs into a transient directory, in every repo.
    """
    import subprocess

    repo = tmp_path / "proj"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    (repo / "specs" / "18-normal").mkdir(parents=True)
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(tmp_path / "transient"))

    assert "still holds" not in _doctor_in(repo, monkeypatch).output


# .gitignore coverage guard (#11). These assert on the resulting file contents,
# not on how coverage was determined, so a batched implementation must pass them
# unchanged.


def test_install_skills_skips_glob_covered_paths(agent_dir: Path) -> None:
    """A path an existing pattern already covers gets no line of its own.

    Regression test for #11 — fails against a literal-comparison guard.
    """
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    (repo_root / ".gitignore").write_text(".agents/\n")

    result = runner.invoke(app, ["install-skills"])
    assert result.exit_code == 0

    lines = (repo_root / ".gitignore").read_text().splitlines()
    assert ".agents/skills/test-skill" not in lines
    assert ".agents/commands/test-cmd.md" not in lines
    assert ".agents/" in lines, "the covering pattern itself is untouched"


def test_install_skills_second_run_leaves_gitignore_identical(    agent_dir: Path
) -> None:
    """Installing twice against an unchanged repo is a no-op on .gitignore."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])

    assert runner.invoke(
        app, ["install-skills"]
    ).exit_code == 0
    after_first = (repo_root / ".gitignore").read_bytes()

    assert runner.invoke(
        app, ["install-skills"]
    ).exit_code == 0
    assert (repo_root / ".gitignore").read_bytes() == after_first


def test_install_skills_creates_gitignore_when_absent(agent_dir: Path) -> None:
    """No .gitignore at all still gets one, listing every installed path."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    (repo_root / ".gitignore").unlink(missing_ok=True)

    result = runner.invoke(app, ["install-skills"])
    assert result.exit_code == 0

    lines = (repo_root / ".gitignore").read_text().splitlines()
    assert ".agents/skills/test-skill" in lines
    assert ".agents/commands/test-cmd.md" in lines
    assert ".wf-skills-manifest.json" in lines
    assert ".wf-skills-backup/" in lines


def test_install_skills_appends_uncovered_paths(agent_dir: Path) -> None:
    """An existing .gitignore that covers none of the install paths is appended to,
    unchanged from the behavior before the coverage guard."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    (repo_root / ".gitignore").write_text("*.log\n")

    result = runner.invoke(app, ["install-skills"])
    assert result.exit_code == 0

    lines = (repo_root / ".gitignore").read_text().splitlines()
    assert "*.log" in lines, "the unrelated pattern survives"
    assert ".agents/skills/test-skill" in lines
    assert ".agents/commands/test-cmd.md" in lines


def test_ensure_gitignored_handles_directory_form(repo_root: Path) -> None:
    """Directory-form entries need their trailing slash to resolve.

    git only matches the pattern with the slash when the directory does not yet
    exist on disk, which is the normal case at install time.
    """
    from wfctl.cli import _ensure_gitignored

    (repo_root / ".gitignore").write_text("wt/\n")
    assert _ensure_gitignored(repo_root, "wt/") is False, "covered, nothing written"
    assert _ensure_gitignored(repo_root, ".wf-skills-backup/") is True, "not covered, written"
    assert ".wf-skills-backup/" in (repo_root / ".gitignore").read_text().splitlines()
    assert (repo_root / ".gitignore").read_text().splitlines().count("wt/") == 1


def test_ensure_gitignored_appends_when_not_a_repo(tmp_path: Path, capsys) -> None:
    """Outside a git repo the check cannot answer: write the line, stay quiet.

    `check-ignore` exits 128 there and writes `fatal:` to stderr.
    """
    from wfctl.cli import _ensure_gitignored

    not_a_repo = tmp_path / "plain"
    not_a_repo.mkdir()
    capsys.readouterr()  # drop anything buffered before this call

    assert _ensure_gitignored(not_a_repo, "build/") is True
    assert (not_a_repo / ".gitignore").read_text() == "build/\n"

    captured = capsys.readouterr()
    assert "fatal" not in captured.err
    assert "fatal" not in captured.out


def test_install_skills_skips_tracked_path_covered_by_pattern(    agent_dir: Path
) -> None:
    """A tracked path matched by a pattern gets no entry — one would be inert.

    Covers `--no-index`; without it `check-ignore` reports a tracked path as not
    ignored and the guard appends a dead line.
    """
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])

    dest = repo_root / ".agents" / "skills" / "test-skill"
    dest.mkdir(parents=True)
    (dest / "SKILL.md").write_text("# placeholder\n")
    # -f because .agents/ is ignored below; a plain `add` would refuse.
    subprocess.run(
        ["git", "-C", str(repo_root), "add", "-f", ".agents/skills/test-skill/SKILL.md"],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_root), "commit", "-m", "track a skill"],
        check=True, capture_output=True,
    )
    (repo_root / ".gitignore").write_text(".agents/\n")

    # --yes: the pre-created destination reads as a foreign overwrite, which
    # otherwise prompts and aborts under the non-interactive test runner.
    result = runner.invoke(
        app, ["install-skills", "--yes"]
    )
    assert result.exit_code == 0
    assert ".agents/skills/test-skill" not in (
        repo_root / ".gitignore"
    ).read_text().splitlines()


def test_install_skills_appends_after_missing_trailing_newline(    agent_dir: Path
) -> None:
    """A .gitignore with no trailing newline must not get the first entry glued
    onto its last line."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    (repo_root / ".gitignore").write_text("*.log")  # deliberately no newline

    result = runner.invoke(app, ["install-skills"])
    assert result.exit_code == 0

    lines = (repo_root / ".gitignore").read_text().splitlines()
    assert "*.log" in lines, "not concatenated with the appended entry"
    assert ".wf-skills-manifest.json" in lines


def test_install_skills_reports_skipped_count(agent_dir: Path) -> None:
    """Entries skipped as already covered are counted in the output."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    (repo_root / ".gitignore").write_text(".agents/\n")

    result = runner.invoke(app, ["install-skills"])
    assert result.exit_code == 0
    # `.agents/` covers the skill and the command; the manifest and the backup
    # dir match nothing, so exactly two of the four are skipped.
    assert "2 ignore entries already covered" in result.output


def test_install_skills_silent_when_nothing_skipped(agent_dir: Path) -> None:
    """The clean case adds no output — no zero count."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    (repo_root / ".gitignore").unlink(missing_ok=True)

    result = runner.invoke(app, ["install-skills"])
    assert result.exit_code == 0
    assert "already covered" not in result.output


def test_ensure_gitignored_treats_dash_leading_paths_as_paths(repo_root: Path) -> None:
    """A path beginning with `-` is a path, not a flag.

    Covers the `--` separator; without it git parses the dash as an option
    (`-Z` exits 129) and the non-zero result reads as "not covered".
    """
    from wfctl.cli import _ensure_gitignored

    (repo_root / ".gitignore").write_text("-Z\n--no-index\n")
    assert _ensure_gitignored(repo_root, "-Z") is False, "covered, nothing written"
    assert _ensure_gitignored(repo_root, "--no-index") is False, "covered, nothing written"
    assert (repo_root / ".gitignore").read_text() == "-Z\n--no-index\n", "byte-identical"

    assert _ensure_gitignored(repo_root, "-unlisted") is True, "uncovered, written"
    assert "-unlisted" in (repo_root / ".gitignore").read_text().splitlines()


# --- Where this project's specs live: asked once, on first interactive setup ---


def _manifest(repo_root: Path) -> dict:
    import json
    return json.loads((repo_root / ".wf-skills-manifest.json").read_text())


def _install(*extra: str, answers: str = "") -> object:
    """Each `answers` string ends with `n` for the security findings question,
    which an attended install asks last."""
    return runner.invoke(
        app, ["install-skills", *extra],
        input=answers,
    )


def test_asked_marker_is_not_mistaken_for_an_installed_layer(
    agent_dir: Path, tmp_path: Path
) -> None:
    """`_layer_keys` returns every manifest key it does not know to skip, and its
    callers do `manifest[key].get("items", [])`. A bare `True` there raises
    AttributeError on sight — in doctor and in install-skills both."""
    import os
    from wfctl.cli import _layer_keys
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    (repo_root / ".wf-skills-manifest.json").write_text(
        '{"base": {"items": []}, "tracker": null, "spec_root_asked": true}\n'
    )

    assert "spec_root_asked" not in _layer_keys(_manifest(repo_root))
    # `exit_code is not None` was vacuous: CliRunner captures the exception and
    # still reports a code, so an AttributeError would have passed. Assert the
    # run actually succeeded and that nothing was raised.
    result = runner.invoke(app, ["doctor"])
    assert result.exception is None, result.exception
    assert result.exit_code == 0, result.output


def test_unknown_scalar_key_is_not_mistaken_for_an_installed_layer(
    agent_dir: Path, bundle: Path, tmp_path: Path
) -> None:
    """An unknown string-valued key at the manifest's top level must not crash install-skills.

    `_NON_LAYER_KEYS` names every known scalar, but a manifest from an older
    version can carry a key that was not yet in that set. If _layer_keys returns
    it, the caller does `manifest[key].get("items", [])` on a string and raises
    AttributeError — exactly the crash seen in hostboot on 0.24.0.
    """
    import os
    from wfctl.cli import _layer_keys
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    (repo_root / ".wf-skills-manifest.json").write_text(
        '{"base": {"items": []}, "tracker": "github", "future_scalar": "some-string"}\n'
    )

    assert "future_scalar" not in _layer_keys(_manifest(repo_root))
    result = runner.invoke(app, ["install-skills", "--agent", "bob", "--yes"])
    assert result.exception is None, result.exception
    assert result.exit_code == 0, result.output


def test_spec_location_is_not_asked_without_a_human(bundle: Path, agent_dir: Path) -> None:
    """Non-interactive installs record no location and no marker."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])

    assert _install().exit_code == 0

    m = _manifest(repo_root)
    assert "spec_root" not in m
    assert "spec_root_asked" not in m


def test_spec_location_is_not_asked_with_yes(    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--yes` suppresses the question the same way it suppresses the tracker's."""
    import os
    from wfctl import cli
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])

    assert _install("--yes").exit_code == 0

    assert "spec_root_asked" not in _manifest(repo_root)


def test_keeping_specs_in_the_repo_records_no_location(    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default answer must be indistinguishable from never having been asked.

    That is what makes it safe: `spec_root` stays absent, so resolution is
    byte-identical to a repo that predates the question.
    """
    import os
    from wfctl import cli
    from wfctl.core._paths import spec_root
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])

    assert _install(answers="n\n1\nn\n").exit_code == 0

    m = _manifest(repo_root)
    assert "spec_root" not in m, "option 1 must record no location"
    assert m["spec_root_asked"] is True
    assert spec_root(repo_root) == repo_root / "specs"


def test_choosing_a_durable_location_records_it_and_reports_the_files(
    agent_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Never created, never cloned, never checked for existence — a not-yet-existing
    root is the case the setting exists to support."""
    import os
    from wfctl import cli
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    target = tmp_path.parent / "nowhere-yet"

    result = _install(answers=f"n\n3\n{target}\nn\n")

    assert result.exit_code == 0
    m = _manifest(repo_root)
    assert m["spec_root"] == str(target)
    assert m["spec_root_asked"] is True
    assert not target.exists(), "the root must not be created"
    assert str(repo_root / ".wf-skills-manifest.json") in result.output


def test_the_question_is_asked_once(    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """post_create runs install-skills in every new worktree; a second prompt on
    every upgrade would be noise."""
    from wfctl import cli
    monkeypatch.setattr(cli, "_interactive", lambda: True)

    first = _install(answers="n\n1\nn\n")
    assert "Where should this project's specs live?" in first.output

    second = _install(answers="")
    assert second.exit_code == 0
    assert "Where should this project's specs live?" not in second.output


def test_an_existing_spec_root_counts_as_already_answered(    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue #26 requires the question be skipped when a root is already recorded.

    Repos that ran `wfctl spec-root` before this prompt existed have no marker.
    Asking them would be asking a question they answered more explicitly than the
    prompt can, and a wrong answer would silently relocate their specs.
    """
    import os
    from wfctl import cli
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    (repo_root / ".wf-skills-manifest.json").write_text(
        '{"spec_root": "/somewhere/durable"}\n'
    )

    # No answer supplied: a re-prompt would abort on EOF rather than pass.
    result = _install(answers="n\nn\n")

    assert result.exit_code == 0
    assert "Where should this project's specs live?" not in result.output
    assert _manifest(repo_root)["spec_root"] == "/somewhere/durable"


def test_option_two_with_an_absolute_path_keeps_its_clone_guidance(
    agent_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The option drives the guidance, not the path's shape.

    Both prompts accept absolute and relative input, so inferring the option from
    `is_absolute()` dropped the clone instructions for an absolute answer to
    option 2 — and handed them to a relative answer to option 3.
    """
    import os
    from wfctl import cli
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    target = tmp_path.parent / "abs-specs"

    result = _install(answers=f"n\n2\n{target}\nn\n")

    assert result.exit_code == 0
    assert "git clone" in result.output, "option 2 lost its guidance"
    assert _manifest(repo_root)["spec_root"] == str(target)


def test_option_three_with_a_relative_path_gets_no_clone_guidance(    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mirror case: a relative answer to option 3 is not a specs repo."""
    from wfctl import cli
    monkeypatch.setattr(cli, "_interactive", lambda: True)

    result = _install(answers="n\n3\n../elsewhere\nn\n")

    assert result.exit_code == 0
    assert "git clone" not in result.output


def test_option_two_clone_commands_are_anchored_to_the_main_checkout(    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`chosen` is stored relative to the main checkout, but these lines get
    pasted into whatever shell the user is standing in. Left relative, running
    them from a linked worktree would create the specs repo inside the worktree —
    the one place it must not go."""
    import os
    from wfctl import cli
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])

    result = _install(answers="n\n2\nproj-specs\n")

    assert f"git clone <url> {repo_root / 'proj-specs'}" in result.output

def _rename_shipped_command(bundle: Path, old: str, new: str) -> None:
    """Rename a file the bundle ships, which is what an upstream rename looks
    like from the installer's side.

    The rename happens between two real installs rather than in a hand-written
    manifest. The defect #38 reports is in what `install-skills` *writes*, so a
    fixture asserting what we think it wrote would restate the assumption that
    produced the bug instead of testing it.
    """
    commands = bundle / "agents" / "commands"
    (commands / old).rename(commands / new)


def test_a_path_the_install_stopped_shipping_is_named_and_left_alone(
    bundle: Path, agent_dir: Path
) -> None:
    """The default is report, not remove: a path also stops being shipped when
    the consumer edited it or when a layer was deselected, and the install
    cannot be sure which of those it is looking at."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    _rename_shipped_command(bundle, "test-cmd.md", "speckit.test-cmd.md")

    result = runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])

    assert result.exit_code == 0
    assert "no longer shipped" in result.output
    assert ".claude/commands/test-cmd.md" in result.output
    assert (repo_root / ".claude" / "commands" / "test-cmd.md").exists()


def test_a_reported_orphan_stays_on_record_so_the_prune_it_advises_can_reach_it(
    bundle: Path, agent_dir: Path
) -> None:
    """The report tells the reader to re-run with --prune, and replacing the
    layer wholesale would make that advice impossible to act on: the record
    naming the path is the only thing the next run could diff against, and
    dropping it in the same breath as reporting it is what put the original
    orphan out of reach in the first place."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    _rename_shipped_command(bundle, "test-cmd.md", "speckit.test-cmd.md")
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])

    recorded = {i["path"] for i in _recorded_items(json.loads(
        (repo_root / ".wf-skills-manifest.json").read_text()
    ))}

    assert ".claude/commands/test-cmd.md" in recorded


def test_prune_deletes_a_path_the_install_no_longer_ships(
    bundle: Path, agent_dir: Path
) -> None:
    """The half the automation needs. A prune that only ever reported would
    leave every orphan on disk, which is the state #38 exists to end."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    _rename_shipped_command(bundle, "test-cmd.md", "speckit.test-cmd.md")

    result = runner.invoke(app, ["install-skills", "--agent", "claude", "--yes", "--prune"])

    assert result.exit_code == 0
    assert not (repo_root / ".claude" / "commands" / "test-cmd.md").exists()
    assert (repo_root / ".claude" / "commands" / "speckit.test-cmd.md").exists()
    recorded = {i["path"] for i in _recorded_items(json.loads(
        (repo_root / ".wf-skills-manifest.json").read_text()
    ))}
    assert ".claude/commands/test-cmd.md" not in recorded


def test_deselecting_an_agent_layer_does_not_orphan_the_paths_it_installed(
    bundle: Path, agent_dir: Path
) -> None:
    """The diff is per-layer for this case. A path leaves the union of recorded
    paths when the user installs a *narrower* set of layers too, so a
    whole-manifest diff would report every path of the layer they deselected and
    --prune would delete a working install of it."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])

    result = runner.invoke(app, ["install-skills", "--yes", "--prune"])

    assert result.exit_code == 0
    assert "no longer shipped" not in result.output
    assert (repo_root / ".claude" / "commands" / "test-cmd.md").exists()


def test_prune_puts_back_the_file_it_overwrote_when_it_drops_the_path(
    bundle: Path, agent_dir: Path
) -> None:
    """Deleting the path and leaving the backup would strand the user's own file
    under .wf-skills-backup/ with its record gone — the same unreachable-output
    defect this flag exists to fix, one directory over."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    mine = repo_root / ".claude" / "commands" / "test-cmd.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("# mine\n")
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    _rename_shipped_command(bundle, "test-cmd.md", "speckit.test-cmd.md")

    result = runner.invoke(app, ["install-skills", "--agent", "claude", "--yes", "--prune"])

    assert result.exit_code == 0
    assert mine.read_text() == "# mine\n"


def test_prune_removes_a_symlinked_install_path_without_crashing(
    bundle: Path, agent_dir: Path
) -> None:
    """Linking installed paths in from a main checkout is a real layout — #38's
    own evidence found twelve worktrees doing it. `is_dir()` follows the link and
    `shutil.rmtree` refuses one, so the plain directory-or-file branch raised
    partway through `install-skills` and took the whole command down.

    The link goes; what it points at is never wfctl's to delete.
    """
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    runner.invoke(app, ["install-skills", "--yes"])
    installed = repo_root / ".agents" / "skills" / "test-skill"
    elsewhere = repo_root.parent / "main-checkout-skill"
    shutil.move(str(installed), str(elsewhere))
    installed.symlink_to(elsewhere)
    (bundle / "agents" / "skills" / "test-skill").rename(
        bundle / "agents" / "skills" / "renamed-skill"
    )

    result = runner.invoke(app, ["install-skills", "--yes", "--prune"])

    assert result.exit_code == 0, result.output
    assert not installed.is_symlink()
    assert (elsewhere / "SKILL.md").exists(), "the link's target is not ours to delete"


def test_prune_leaves_a_recorded_path_that_escapes_the_repo(
    bundle: Path, agent_dir: Path, tmp_path: Path
) -> None:
    """`Path` joining discards the repo root when the recorded path is absolute,
    so one hand-edited or corrupted manifest row would have --prune delete outside
    the project entirely. Nothing wfctl writes looks like this; the guard is on
    the delete because that is where being wrong is unrecoverable."""
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    outsider = tmp_path.parent / "not-ours.md"
    outsider.write_text("someone else's file\n")
    runner.invoke(app, ["install-skills", "--yes"])
    with _edit_manifest(repo_root) as manifest:
        manifest["base"]["items"].append({"path": str(outsider), "backup": None})

    result = runner.invoke(app, ["install-skills", "--yes", "--prune"])

    assert result.exit_code == 0
    assert outsider.exists(), "a path outside the repo is never wfctl's to remove"
    assert "outside this repo" in result.output


def test_doctor_names_the_agent_layer_in_the_command_it_advises(
    bundle: Path, agent_dir: Path
) -> None:
    """The bare form does not repair an agent layer's drift. `install-skills`
    rewrites the record only for layers it installed, so the advice a reader
    follows would report the same finding on every later session and re-run the
    same incomplete fix each time — the loop a review panel reproduced.

    Drift is created by changing the bundle between two real installs rather than
    by editing the record, because the recorded hash is what doctor reads.
    """
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    (bundle / "agents" / "skills" / "later-skill").mkdir(parents=True)
    (bundle / "agents" / "skills" / "later-skill" / "SKILL.md").write_text("# later\n")

    out = runner.invoke(app, ["doctor"]).output

    assert "update: wfctl install-skills --agent claude" in out
    base_line = [ln for ln in out.splitlines() if "update:" in ln and "--agent" not in ln]
    assert base_line, "the base layer still repairs with no flag"


def test_doctor_run_from_a_working_copy_repairs_with_the_working_copy(
    bundle: Path, agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`/start-session` runs doctor's repair line unattended. Printed by a
    working copy as a bare `wfctl install-skills`, it ran the release on PATH,
    which repaired the drift by installing the release over the branch."""
    import os

    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    _running_from(monkeypatch, f'{{"url":"{repo_root.as_uri()}","dir_info":{{"editable":true}}}}')
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    (bundle / "agents" / "skills" / "later-skill").mkdir(parents=True)
    (bundle / "agents" / "skills" / "later-skill" / "SKILL.md").write_text("# later\n")

    out = runner.invoke(app, ["doctor"]).output

    assert "update: uv run wfctl install-skills --agent claude" in out
    assert "update: wfctl install-skills" not in out


def test_every_install_command_a_working_copy_prints_runs_the_working_copy(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rule is every printed command that installs a bundle, not only the
    repair lines. The opt-in hint after an install and doctor's first-run line
    are what a reader runs next, and a bare `wfctl` in either is the release."""
    import os

    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    _running_from(monkeypatch, f'{{"url":"{repo_root.as_uri()}","dir_info":{{"editable":true}}}}')

    empty = runner.invoke(app, ["doctor"]).output
    assert "run `uv run wfctl install-skills` first" in empty

    installed = runner.invoke(app, ["install-skills", "--yes"]).output
    assert "uv run wfctl install-skills --agent claude" in installed
    assert "  wfctl install-skills" not in installed


# --- install-skills --from: the named source (#146) ---------------------------
#
# The autouse `bundle` fixture is the *running* wfctl's tree. Every test below
# needs a second one to point `--from` at, and needs its content to differ, or
# "installed from the source you named" and "installed from the running tool"
# produce the same bytes and no assertion can tell them apart.

_NAMED_SOURCE_SKILL = "# from the named source\n"


def _named_source(root: Path) -> Path:
    """A second bundle, shaped like conftest's but with distinguishable content."""
    skill = root / "agents" / "skills" / "test-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(_NAMED_SOURCE_SKILL)
    commands = root / "agents" / "commands"
    commands.mkdir(parents=True)
    (commands / "test-cmd.md").write_text("# test-cmd from the named source\n")
    return root


def test_install_from_a_named_source_copies_that_source(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path
) -> None:
    """The headline of #146: the installed tree is the one you pointed at.

    Asserts content rather than the summary line, because a run that printed the
    source and copied the running bundle would satisfy the line and none of the
    reason for it.
    """
    repo_root = repo_of(agent_dir)
    source = _named_source(tmp_path_factory.mktemp("named-source"))

    result = runner.invoke(app, ["install-skills", "--from", str(source)])

    assert result.exit_code == 0
    installed = repo_root / ".agents" / "skills" / "test-skill" / "SKILL.md"
    assert installed.read_text() == _NAMED_SOURCE_SKILL


def test_install_from_a_checkout_root_finds_the_package_inside_it(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path
) -> None:
    """`--from ../116-pr` names a worktree, and the trees are one level in.

    The spelling people actually have in hand — `resolve_root` covers the probe,
    this covers that `install-skills` goes through it rather than joining the
    path itself.
    """
    repo_root = repo_of(agent_dir)
    checkout = tmp_path_factory.mktemp("checkout")
    _named_source(checkout / "wfctl")

    result = runner.invoke(app, ["install-skills", "--from", str(checkout)])

    assert result.exit_code == 0
    installed = repo_root / ".agents" / "skills" / "test-skill" / "SKILL.md"
    assert installed.read_text() == _NAMED_SOURCE_SKILL


def test_a_named_source_is_recorded_absolute_and_a_default_records_nothing(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path
) -> None:
    """Absence of the key is what means "the default" — no sentinel, no migration.

    Both halves in one test because the pair is the contract: were the key
    written as `"default"` the first assertion would still pass, and every
    manifest predating this feature would read as unmeasurable.
    """
    repo_root = repo_of(agent_dir)
    source = _named_source(tmp_path_factory.mktemp("named-source"))
    manifest_path = repo_root / ".wf-skills-manifest.json"

    runner.invoke(app, ["install-skills", "--agent", "claude", "--from", str(source)])
    named = json.loads(manifest_path.read_text())
    for layer in ("base", "claude"):
        assert Path(named[layer]["source"]).is_absolute()
        assert Path(named[layer]["source"]) == source.resolve()

    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    default = json.loads(manifest_path.read_text())
    for layer in ("base", "claude"):
        assert "source" not in default[layer]


def test_doctor_reports_a_named_source_as_a_state_not_as_drift(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path
) -> None:
    """The whole point of the feature.

    Before this change the same situation was reported as drift on every run,
    because the only thing `doctor` could compare against was the running wheel.
    """
    source = _named_source(tmp_path_factory.mktemp("named-source"))
    runner.invoke(app, ["install-skills", "--from", str(source)])

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert f"base: skills current (from {source.resolve()})" in result.output


def test_a_relative_source_still_resolves_from_a_different_directory(
    tmp_path_factory: pytest.TempPathFactory,
    agent_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-004, which asserting the stored path is absolute does not reach.

    `doctor` runs from wherever the session is standing, and `/start-session`
    runs it unprompted. A source stored as typed would resolve against the wrong
    directory on every run after the install — including the very next one.
    """
    import os

    repo_root = repo_of(agent_dir)
    source = _named_source(tmp_path_factory.mktemp("named-source"))
    monkeypatch.chdir(repo_root)
    runner.invoke(app, ["install-skills", "--from", os.path.relpath(source, repo_root)])

    monkeypatch.chdir(repo_root / ".agents" / "skills")
    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert f"base: skills current (from {source.resolve()})" in result.output


def test_a_source_holding_neither_tree_leaves_the_repo_untouched(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path
) -> None:
    """A typo must not half-install, and must never fall back to the default.

    Falling back is the tempting behaviour and the wrong one: the run would
    report success over a tree the caller did not ask for, which is the exact
    confusion #146 opens with.
    """
    repo_root = repo_of(agent_dir)
    empty = tmp_path_factory.mktemp("not-a-checkout")

    result = runner.invoke(app, ["install-skills", "--from", str(empty)])

    assert result.exit_code != 0
    assert str(empty) in result.output
    assert str(empty / "wfctl") in result.output
    assert not (repo_root / ".agents").exists()
    assert not (repo_root / ".wf-skills-manifest.json").exists()


def test_a_bare_install_over_a_named_source_says_so_even_under_yes(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path
) -> None:
    """`--from` is one-shot, and the run that discards it must say so.

    Not gated on `--yes`, because the unattended session-start refresh is the
    case it exists for: `/start-session` passes `--yes`, so a suppressed notice
    would make the discard silent in the only place it happens automatically.
    """
    repo_root = repo_of(agent_dir)
    source = _named_source(tmp_path_factory.mktemp("named-source"))
    runner.invoke(app, ["install-skills", "--from", str(source)])

    result = runner.invoke(app, ["install-skills", "--yes"])

    assert result.exit_code == 0
    assert "Will replace an install from" in result.output
    assert str(source.resolve()) in result.output
    manifest = json.loads((repo_root / ".wf-skills-manifest.json").read_text())
    assert "source" not in manifest["base"]


def test_prune_diffs_against_the_named_source_not_the_running_bundle(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path
) -> None:
    """FR-012 holds today only because the prune diff reads from the plan.

    Nothing states that, so a later change routing the diff through
    `BUNDLE_ROOT` would restore the running tool as the authority and prune
    against a bundle nobody named. The renamed command still ships under the
    running bundle, so a prune reading that would keep the old path.
    """
    repo_root = repo_of(agent_dir)
    source = _named_source(tmp_path_factory.mktemp("named-source"))
    runner.invoke(app, ["install-skills", "--agent", "claude", "--yes", "--from", str(source)])
    _rename_shipped_command(source, "test-cmd.md", "speckit.test-cmd.md")

    result = runner.invoke(
        app, ["install-skills", "--agent", "claude", "--yes", "--prune", "--from", str(source)]
    )

    assert result.exit_code == 0
    assert not (repo_root / ".claude" / "commands" / "test-cmd.md").exists()
    assert (repo_root / ".claude" / "commands" / "speckit.test-cmd.md").exists()
    recorded = {i["path"] for i in _recorded_items(json.loads(
        (repo_root / ".wf-skills-manifest.json").read_text()
    ))}
    assert ".claude/commands/test-cmd.md" not in recorded


def test_doctor_reports_the_named_source_moving_on(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path
) -> None:
    """The edit-install-test loop, which is silent without this.

    Someone installs from a branch to try a skill, edits the skill, and has no
    signal that the installed copy is now behind. Reported as a finding rather
    than a warning: the repo genuinely holds something other than what its record
    names, which is the same condition as ordinary staleness.
    """
    source = _named_source(tmp_path_factory.mktemp("named-source"))
    runner.invoke(app, ["install-skills", "--from", str(source)])
    (source / "agents" / "skills" / "test-skill" / "SKILL.md").write_text("# moved on\n")

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 1
    assert f"base: source changed since install — {source.resolve()}" in result.output


def test_the_remedy_carries_the_source_only_for_the_layer_that_recorded_one(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path, bundle: Path
) -> None:
    """FR-008. The printed command is what the reader — or `/start-session` — runs.

    A remedy without `--from` repairs the drift by discarding the source that
    produced it, which destroys exactly the install the reader was testing. Both
    layers are asserted in one test because the failure is a line that is right
    for one kind of layer and wrong for the other, and only the pair catches
    `--from` leaking onto a default install.
    """
    source = _named_source(tmp_path_factory.mktemp("named-source"))
    runner.invoke(app, ["install-skills", "--agent", "claude", "--from", str(source)])
    # Base back on the default, claude still on the named source.
    runner.invoke(app, ["install-skills", "--yes"])
    (source / "agents" / "skills" / "test-skill" / "SKILL.md").write_text("# moved on\n")
    (bundle / "agents" / "skills" / "test-skill" / "SKILL.md").write_text("# also moved\n")

    remedies = {
        line.strip()
        for line in runner.invoke(app, ["doctor"]).output.splitlines()
        if line.strip().startswith("update:")
    }

    assert remedies == {
        f"update: wfctl install-skills --agent claude --from {source.resolve()}",
        "update: wfctl install-skills",
    }


def test_doctor_warns_rather_than_fails_when_the_recorded_source_is_gone(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path
) -> None:
    """A checkout that moved is not a defect in this repo.

    Reported as a warning and left out of the exit code, the way a record with no
    fingerprint already is: the layer may well be current, and the only thing
    that could say either way is the thing that is missing. Failing here would
    turn every session start red for a worktree someone tidied up.
    """
    source = _named_source(tmp_path_factory.mktemp("named-source"))
    runner.invoke(app, ["install-skills", "--from", str(source)])
    shutil.move(str(source), str(source.parent / "moved-away"))

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert f"base: installed from {source.resolve()} — source is gone" in result.output


def test_the_remedy_quotes_a_source_whose_path_holds_a_space(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path
) -> None:
    """FR-008 again, for the half of it that is not "carries `--from`".

    The line's contract is that running it repairs the install, and
    `/start-session` runs it unattended. Unquoted, a source under `my src` printed
    as `--from /…/my src` and typer rejected the run with `Got unexpected extra
    argument(s) (src)` — a remedy that parses as two arguments repairs nothing.
    """
    source = _named_source(tmp_path_factory.mktemp("named source") / "my src")
    runner.invoke(app, ["install-skills", "--from", str(source)])
    (source / "agents" / "skills" / "test-skill" / "SKILL.md").write_text("# moved on\n")

    remedy = next(
        line.strip()
        for line in runner.invoke(app, ["doctor"]).output.splitlines()
        if line.strip().startswith("update:")
    )

    assert remedy == (
        f"update: wfctl install-skills --from {shlex.quote(str(source.resolve()))}"
    )
    # The point of quoting: the line survives the trip back through a shell.
    assert shlex.split(remedy)[-1] == str(source.resolve())


def test_a_bracketed_source_path_survives_the_console(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path
) -> None:
    """Square brackets are legal in a directory name and are rich's markup syntax.

    Unescaped, `/x/[old]/wfctl` printed as `/x//wfctl` — a different path, with
    no error and nothing to tell the reader a path had been rewritten. Every
    source-bearing line is covered here because they took the escape separately
    and the install line took it last.
    """
    source = _named_source(tmp_path_factory.mktemp("bracketed") / "[old]")

    installed = runner.invoke(app, ["install-skills", "--from", str(source)])
    assert f"Installed from {source}" in installed.output
    # `--from` already names the bundle, so the running wfctl's origin is not news.
    assert "aamarin/wfctl @" not in installed.output

    current = runner.invoke(app, ["doctor"])
    assert f"skills current (from {source.resolve()})" in current.output

    (source / "agents" / "skills" / "test-skill" / "SKILL.md").write_text("# moved on\n")
    changed = runner.invoke(app, ["doctor"])
    assert f"source changed since install — {source.resolve()}" in changed.output
    assert str(source.resolve()) in shlex.split(
        next(line for line in changed.output.splitlines() if "update:" in line)
    )


def test_doctor_warns_rather_than_crashes_when_the_source_cannot_be_read(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path
) -> None:
    """FR-009 covers "can't check", not only "isn't there".

    A source on an unmounted volume or under a directory this user cannot read is
    unmeasurable for the same reason a moved one is, and has the same remedy.
    Catching only FileNotFoundError let a PermissionError out as a traceback, and
    `doctor` runs inside `/start-session` before it has reported anything.
    """
    source = _named_source(tmp_path_factory.mktemp("unreadable"))
    runner.invoke(app, ["install-skills", "--from", str(source)])
    # A file, not the directory holding it: `os.walk` skips a directory it cannot
    # descend and the hash merely comes out different, which is the "source
    # changed" verdict rather than this one. Reading a file is where it raises.
    unreadable = source / "agents" / "skills" / "test-skill" / "SKILL.md"
    unreadable.chmod(0o000)
    try:
        result = runner.invoke(app, ["doctor"])
    finally:
        unreadable.chmod(0o644)

    assert result.exit_code == 0
    assert f"base: installed from {source.resolve()} — source is gone" in result.output


def test_a_partial_named_source_is_not_reported_as_a_broken_wheel(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path
) -> None:
    """`resolve_root` admits a root holding one tree, so this state is reachable.

    The message was written when only a damaged wheel could reach it, and it sent
    the reader to reinstall wfctl over a defect in the path they had just typed.
    The default install's wording is asserted alongside, because the fix is a
    branch and a branch can take the wrong arm.
    """
    source = _named_source(tmp_path_factory.mktemp("agents-only"))

    named = runner.invoke(app, ["install-skills", "--from", str(source), "--yes"])

    assert f"missing from the source you named ({source.resolve()})" in named.output
    assert "missing from this wfctl install" not in named.output


def test_the_replacement_notice_is_future_tense(
    tmp_path_factory: pytest.TempPathFactory, agent_dir: Path
) -> None:
    """It prints before a confirm that can still abort the run.

    Past tense described something that had not happened yet, and on an abort
    would have been the last word about a replacement that never took place.
    """
    source = _named_source(tmp_path_factory.mktemp("named-source"))
    runner.invoke(app, ["install-skills", "--from", str(source)])

    result = runner.invoke(app, ["install-skills", "--yes"])

    assert f"Will replace an install from {source.resolve()}" in result.output


@pytest.mark.parametrize("chosen", ["github", None])
def test_install_skills_inherits_the_tracker_from_the_main_checkout(
    bundle: Path, agent_dir: Path, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, chosen: str | None,
) -> None:
    """A worktree comes up with the project's tracker without anyone answering.

    #184: every install in a worktree's lifecycle is non-interactive — post_create
    is a hook and /start-session passes --yes — so the prompt is never shown and
    the key is never written either way. The choice is the project's, so it is
    inherited the way `spec_root` is. `None` inherits too: a recorded decline is
    a decision, and copying it is what keeps the question closed.
    """
    import json
    import os
    import subprocess
    main = Path(os.environ["WFCTL_REPO_ROOT"])
    (main / ".wf-skills-manifest.json").write_text(json.dumps({"tracker": chosen}))
    wt = tmp_path / "wt" / "184-tracker"
    subprocess.run(
        ["git", "-C", str(main), "worktree", "add", "-b", "184-tracker", str(wt)],
        check=True, capture_output=True,
    )
    monkeypatch.setenv("WFCTL_REPO_ROOT", str(wt))

    result = runner.invoke(app, ["install-skills"])

    assert result.exit_code == 0, result.output
    manifest = json.loads((wt / ".wf-skills-manifest.json").read_text())
    assert manifest["tracker"] == chosen
    # The GitHub backend runs from wfctl's package, so inheriting it copies nothing.
    assert not (wt / ".agents" / "trackers").exists()


def test_a_bare_install_says_nothing_about_a_backend_it_cannot_fill(
    bundle: Path, agent_dir: Path
) -> None:
    """A recorded custom tracker does not turn every later install into a nag.

    The fill names `github` rather than whatever the manifest records, because
    the bundle ships nothing else to fill from. A wider gate would set `tracker`
    and install nothing — and further down a set `tracker` means "the caller
    selected this", which prints `selected tracker '<name>' but no config found`
    on a run that selected nothing. `/start-session` runs the bare form, so that
    is once per session start with no repair the fill can perform.
    """
    repo_root = repo_of(agent_dir)
    assert runner.invoke(app, ["install-skills", "--yes"]).exit_code == 0
    manifest_path = repo_root / ".wf-skills-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["tracker"] = "acme"
    manifest_path.write_text(json.dumps(manifest))

    result = runner.invoke(app, ["install-skills", "--yes"])

    assert result.exit_code == 0, result.output
    assert "selected tracker" not in result.output, result.output
    # And the choice survives the run that said nothing about it — the fill
    # declining to act is not the same as clearing the key.
    assert json.loads(manifest_path.read_text())["tracker"] == "acme"


def test_inherited_tracker_leaves_a_committed_config_alone(
    bundle: Path, agent_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project that commits its custom backend's config gets it back untouched.

    `.agents/trackers/` is deliberately not gitignored — see
    test_install_skills_does_not_gitignore_tracker_config — so a worktree checks
    the config out from git while its own manifest is still empty. Inheriting the
    name must not also re-plan a copy of it: the write lands on a tracked file
    that no manifest records, which the installer reads as a foreign overwrite.
    Under the TTY-less hook this feature exists to serve, that prompt aborts the
    entire install and no skills land at all; under --yes it replaces the
    project's own config with the bundle's stock one.
    """
    import json
    import os
    import subprocess
    main = Path(os.environ["WFCTL_REPO_ROOT"])
    committed = main / ".agents" / "trackers" / "hub.json"
    committed.parent.mkdir(parents=True)
    mine = '{"verbs": {"list": ["gh", "issue", "list", "--limit", "99"]}}\n'
    committed.write_text(mine)
    subprocess.run(["git", "-C", str(main), "add", "-Af"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(main), "commit", "-m", "commit the tracker config"],
        check=True, capture_output=True,
    )
    # After the commit, never in it: the manifest is gitignored by convention, so
    # a worktree that checked one out would have the key already and inherit
    # nothing — the shape that made an earlier draft of this test pass against
    # the very bug it exists to catch.
    (main / ".wf-skills-manifest.json").write_text(json.dumps({"tracker": "hub"}))
    wt = tmp_path / "wt" / "184-committed"
    subprocess.run(
        ["git", "-C", str(main), "worktree", "add", "-b", "184-committed", str(wt)],
        check=True, capture_output=True,
    )
    monkeypatch.setenv("WFCTL_REPO_ROOT", str(wt))

    # No --yes and no TTY: exactly what `post_create` runs.
    result = runner.invoke(app, ["install-skills"])

    assert result.exit_code == 0, result.output
    assert "Proceed?" not in result.output, "a tracked config is not a foreign overwrite"
    assert (wt / ".agents" / "trackers" / "hub.json").read_text() == mine
    manifest = json.loads((wt / ".wf-skills-manifest.json").read_text())
    assert manifest["tracker"] == "hub"
    # The install ran to completion rather than aborting partway.
    assert (wt / ".agents" / "skills" / "test-skill" / "SKILL.md").exists()


# --- doctor: a key two features both claim (#271)
#
# The scan itself is covered in `test_paths.py`. What these hold is that doctor
# carries it — that a collision reaches the exit code, and that the ordinary
# repo is not told anything.
# ---------------------------------------------------------------------------

def test_doctor_reports_a_key_an_own_dir_and_a_map_row_both_claim(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Named claimants and a stated winner, before the manifest gate.

    Ahead of the gate deliberately: a repo can decompose an epic onto a
    sub-issue that grew its own directory without ever having installed skills,
    so gating this on a manifest would hide it in exactly the repos wfctl only
    supplies the pipeline to.
    """
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    specs = repo_root / "specs"
    (specs / "200-child").mkdir(parents=True)
    (specs / "200-child" / "spec.md").write_text("# the child's own work\n")
    (specs / "100-parent").mkdir(parents=True)
    (specs / "100-parent" / "delivery.md").write_text(
        "## Issue Grouping Map\n\n| Issue | Tasks |\n|---|---|\n| **#200** — the child | T001 |\n"
    )
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(specs))

    result = runner.invoke(app, ["doctor"])

    # Named, not a finding: the shape includes a decomposed epic's finished
    # past, which has no clearing path, so holding it against the exit code
    # would fail the definition of done forever on any repo that has one.
    assert result.exit_code == 0
    assert "ℹ issue 200 is claimed by 2 features" in result.output
    assert str(specs / "200-child") in result.output
    assert str(specs / "100-parent") in result.output
    assert f"Resolution returns {specs / '200-child'}." in result.output


def test_doctor_says_nothing_about_a_key_only_one_feature_claims(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repo with one claimant per key is left alone and keeps its exit code.

    The pairing that matters: a check firing on the ordinary repo is noise, and
    noise is how the run carrying a real collision gets skimmed past.
    """
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    specs = repo_root / "specs"
    (specs / "100-epic").mkdir(parents=True)
    (specs / "100-epic" / "delivery.md").write_text(
        "## Issue Grouping Map\n\n| Issue | Tasks |\n|---|---|\n| **#200** — a child | T001 |\n"
    )
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(specs))

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert "claimed by" not in result.output


def test_doctor_names_no_winner_for_a_key_two_grouping_maps_claim(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second shape of #271, rendered.

    `resolve_spec_dir` refuses a key two maps claim, and the refusal is the part
    the branch already sees — the pipeline stops. What it does not see is the
    two rows that stopped it, which is the whole reason a person cannot fix it.
    """
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    specs = repo_root / "specs"
    for name in ("539-coa-taxonomy", "543-chart-consolidation"):
        (specs / name).mkdir(parents=True)
        (specs / name / "delivery.md").write_text(
            "## Issue Grouping Map\n\n| Issue | Tasks |\n|---|---|\n| **#544** — a child | T001 |\n"
        )
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(specs))

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert "ℹ issue 544 is claimed by 2 features" in result.output
    assert "Resolution returns nothing" in result.output
    assert "Resolution returns /" not in result.output


def test_doctor_names_no_winner_when_two_directories_carry_one_key(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two features that reused a key, which is what wfctl's own spec root holds.

    Neither existing branch is hurt — each resolves to its own directory by
    exact name. A third branch carrying the key gets whichever sorts first, and
    on the real spec root that is the directory belonging to the *other* issue.
    Naming a winner here would be naming one of two arbitrary answers.
    """
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    specs = repo_root / "specs"
    for name in ("11-agent-artifact-layout", "11-gitignore-glob-dedup"):
        (specs / name).mkdir(parents=True)
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(specs))

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert "ℹ issue 11 is claimed by 2 features" in result.output
    assert "depends on the branch name" in result.output


def test_doctor_names_no_winner_for_a_spec_dir_named_the_bare_key(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A directory named the bare key is reached by that branch and no other.

    `extract_issue_key` accepts a key with no slug and resolution's glob
    (`{key}[-_]*`) requires a separator, so `specs/200` wins for branch `200`
    and loses to the epic for branch `200-child`. The report named it the winner
    outright, which told the second branch the opposite of what it gets.
    """
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    specs = repo_root / "specs"
    (specs / "200").mkdir(parents=True)
    (specs / "100-parent").mkdir(parents=True)
    (specs / "100-parent" / "delivery.md").write_text(
        "## Issue Grouping Map\n\n| Issue | Tasks |\n|---|---|\n| **#200** — the child | T001 |\n"
    )
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(specs))

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert "ℹ issue 200 is claimed by 2 features" in result.output
    assert "depends on the branch name" in result.output
    assert "Resolution returns /" not in result.output


def test_doctor_survives_an_in_repo_specs_dir_it_cannot_list(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same `is_dir()`-then-`iterdir()` shape as the double-claim scan, in the
    check beside it.

    `is_dir()` answers whether the path is a directory, not whether this user can
    list it, so a `specs/` at mode 000 passed the guard and raised — out of the
    first command `/start-session` runs, before doctor reported anything. Found
    while fixing the same shape in the new scan; the two are one line apart in
    the run and were one line apart in the defect.
    """
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    in_repo = repo_root / "specs"
    in_repo.mkdir()
    elsewhere = repo_root / "elsewhere"
    elsewhere.mkdir()
    (repo_root / ".wf-skills-manifest.json").write_text(
        json.dumps({"spec_root": str(elsewhere)})
    )
    monkeypatch.delenv("WFCTL_SPEC_DIR", raising=False)
    in_repo.chmod(0o000)
    try:
        result = runner.invoke(app, ["doctor"])
    finally:
        # Restored so the tmp_path teardown can remove it.
        in_repo.chmod(0o755)

    assert result.exception is None
    assert "Permission denied" not in result.output


# --- #293: the speckit runtime scripts are recorded one file per entry ----------

_RUNTIME_SCRIPTS = ("check-prerequisites.sh", "common.sh", "setup-plan.sh")
_SCRIPTS_DIR = ".specify/scripts/bash"


def _add_runtime_scripts(bundle: Path, names: tuple[str, ...] = _RUNTIME_SCRIPTS) -> None:
    """Give the `bundle` fixture the speckit scripts it deliberately omits.

    The autouse fixture builds no `specify/` tree, so a test about how the scripts
    are recorded would otherwise install nothing and pass over an empty record.
    """
    scripts = bundle / "specify" / "scripts" / "bash"
    scripts.mkdir(parents=True, exist_ok=True)
    for name in names:
        (scripts / name).write_text(f"#!/usr/bin/env bash\n# {name}\n")


def _drop_runtime_script(bundle: Path, name: str) -> None:
    """Stop shipping one script, as a release that deleted it would."""
    (bundle / "specify" / "scripts" / "bash" / name).unlink()


def _record_scripts_as_one_folder(repo_root: Path) -> None:
    """Rewrite the record the way an install before #293 left it.

    That install named `.specify/scripts/bash` as one directory entry. The scripts
    stay on disk; only the record changes, which is the state a real upgrade
    meets and the one a fresh install can no longer produce.
    """
    with _edit_manifest(repo_root) as manifest:
        items = manifest["base"]["items"]
        items[:] = [i for i in items if not i["path"].startswith(f"{_SCRIPTS_DIR}/")]
        items.append({"path": _SCRIPTS_DIR, "backup": None})


def _script_paths() -> set[str]:
    return {f"{_SCRIPTS_DIR}/{n}" for n in _RUNTIME_SCRIPTS}


def _recorded_paths(repo_root: Path) -> set[str]:
    manifest = json.loads((repo_root / ".wf-skills-manifest.json").read_text())
    return {i["path"] for i in _recorded_items(manifest)}


def _install_claude(*extra: str) -> object:
    return runner.invoke(app, ["install-skills", "--agent", "claude", "--yes", *extra])


def _scripts_on_disk(repo_root: Path) -> set[str]:
    folder = repo_root / _SCRIPTS_DIR
    return {p.name for p in folder.iterdir()} if folder.is_dir() else set()


def test_a_script_the_bundle_stops_shipping_is_named_by_the_next_install(
    bundle: Path, agent_dir: Path
) -> None:
    """The defect #293 exists for: the record named `bash/` as one folder, so the
    comparison between two installs could not see a script leave it, and the dropped
    file stayed on disk with nothing reporting it."""
    _add_runtime_scripts(bundle)
    _install_claude()
    _drop_runtime_script(bundle, "common.sh")

    result = _install_claude()

    assert "no longer shipped" in result.output
    assert f"{_SCRIPTS_DIR}/common.sh" in result.output


def test_prune_removes_only_the_script_the_bundle_stopped_shipping(
    bundle: Path, agent_dir: Path
) -> None:
    """The removal half. Reporting alone leaves the dropped script on disk for good;
    deleting by directory would take the two scripts still shipped with it."""
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    _add_runtime_scripts(bundle)
    _install_claude()
    _drop_runtime_script(bundle, "common.sh")

    result = _install_claude("--prune")

    assert result.exit_code == 0
    assert _scripts_on_disk(repo_root) == {"check-prerequisites.sh", "setup-plan.sh"}


def test_doctor_reports_a_script_the_bundle_no_longer_ships_and_exits_1(
    bundle: Path, agent_dir: Path
) -> None:
    """Before the fix doctor said clean over the dropped script, which is the other
    half of the issue's title: nothing reported it, and nothing failed."""
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    _add_runtime_scripts(bundle)
    _install_claude()
    _drop_runtime_script(bundle, "common.sh")

    result = runner.invoke(app, ["doctor"])

    assert f"{_SCRIPTS_DIR}/common.sh" in result.output
    assert "no longer shipped" in result.output
    assert result.exit_code == 1
    assert (repo_root / _SCRIPTS_DIR / "common.sh").exists(), "doctor never removes"


def test_a_fresh_install_records_each_script_and_not_the_folder(
    bundle: Path, agent_dir: Path
) -> None:
    """Pins SC-004 and the `.gitignore` lines the plan calls the visible change.

    A folder entry anywhere under `.specify/` brings the defect back, and the
    ignore lines follow the record: one per script, none for the folder, so a
    developer's own script beside them shows in `git status`.
    """
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    _add_runtime_scripts(bundle)

    _install_claude()

    recorded = _recorded_paths(repo_root)
    assert _script_paths() <= recorded
    assert _SCRIPTS_DIR not in recorded
    ignored = (repo_root / ".gitignore").read_text().splitlines()
    assert all(f"{_SCRIPTS_DIR}/{n}" in ignored for n in _RUNTIME_SCRIPTS)
    assert _SCRIPTS_DIR not in ignored


def test_the_redo_takes_an_old_record_to_one_entry_per_script(
    bundle: Path, agent_dir: Path
) -> None:
    """The upgrade is a manual redo, not code, so this is the test that it works.

    Uninstall every layer, agent layers first, then install again. The old folder
    entry leaves with the uninstall; the fresh install records each script, and
    doctor has nothing to say.
    """
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    _add_runtime_scripts(bundle)
    _install_claude()
    _record_scripts_as_one_folder(repo_root)

    runner.invoke(app, ["uninstall-skills", "--agent", "claude"])
    runner.invoke(app, ["uninstall-skills"])
    _install_claude()

    recorded = _recorded_paths(repo_root)
    assert _scripts_on_disk(repo_root) == set(_RUNTIME_SCRIPTS)
    assert _script_paths() <= recorded
    assert _SCRIPTS_DIR not in recorded
    assert runner.invoke(app, ["doctor"]).exit_code == 0


def test_doctor_before_the_redo_lists_the_scripts_and_does_not_fail(
    bundle: Path, agent_dir: Path
) -> None:
    """Before the redo the old folder entry is still planned, so doctor must not call
    it dropped; the three scripts are simply not on record, and left alone."""
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    _add_runtime_scripts(bundle)
    _install_claude()
    _record_scripts_as_one_folder(repo_root)

    result = runner.invoke(app, ["doctor"])

    assert "no longer shipped" not in result.output
    assert f"{_SCRIPTS_DIR}/common.sh" in result.output
    assert result.exit_code == 0


def test_a_pruning_install_over_the_old_record_deletes_the_scripts_and_the_next_restores_them(
    bundle: Path, agent_dir: Path
) -> None:
    """Pins a cost the record accepts while wfctl has one user, not a behavior
    anyone wants. The old folder entry is no longer planned, so the prune that
    /start-session runs unattended deletes the folder; a second install puts the
    scripts back and records them per file."""
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    _add_runtime_scripts(bundle)
    _install_claude()
    _record_scripts_as_one_folder(repo_root)

    _install_claude("--prune")
    assert _scripts_on_disk(repo_root) == set()

    _install_claude()
    assert _scripts_on_disk(repo_root) == set(_RUNTIME_SCRIPTS)
    assert _script_paths() <= _recorded_paths(repo_root)


def _developer_script(repo_root: Path) -> Path:
    mine = repo_root / _SCRIPTS_DIR / "mine.sh"
    mine.write_text("#!/usr/bin/env bash\necho mine\n")
    return mine


def test_doctor_names_a_developers_own_script_and_leaves_it_alone(
    bundle: Path, agent_dir: Path
) -> None:
    """The directory entry used to claim the whole folder, so this script was either
    deleted or invisible. Now it is a path wfctl cannot show it wrote."""
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    _add_runtime_scripts(bundle)
    _install_claude()
    _developer_script(repo_root)

    result = runner.invoke(app, ["doctor"])

    assert "mine.sh" in result.output
    assert result.exit_code == 0


def test_prune_leaves_a_developers_own_script_in_the_folder(
    bundle: Path, agent_dir: Path
) -> None:
    """The safety property behind the whole change: deleting by record, never by
    looking at the directory."""
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    _add_runtime_scripts(bundle)
    _install_claude()
    mine = _developer_script(repo_root)

    _install_claude("--prune")

    assert mine.exists()


def test_uninstall_removes_the_recorded_scripts_and_keeps_a_developers_own(
    bundle: Path, agent_dir: Path
) -> None:
    """Improves on the folder entry, whose uninstall deleted the developer's script
    with wfctl's three."""
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    _add_runtime_scripts(bundle)
    _install_claude()
    _developer_script(repo_root)

    runner.invoke(app, ["uninstall-skills", "--agent", "claude"])
    runner.invoke(app, ["uninstall-skills"])

    assert _scripts_on_disk(repo_root) == {"mine.sh"}


def _link_scripts_in_from_a_main_checkout(repo_root: Path) -> Path:
    """Move the installed `bash/` out and leave a symlink in its place, which is how
    a worktree shares one set of scripts with its main checkout."""
    installed = repo_root / _SCRIPTS_DIR
    elsewhere = repo_root.parent / "main-checkout-bash"
    shutil.move(str(installed), str(elsewhere))
    installed.symlink_to(elsewhere)
    return elsewhere


def test_uninstall_does_not_delete_scripts_through_a_symlinked_folder(
    bundle: Path, agent_dir: Path
) -> None:
    """Recording the scripts one file per entry put the symlink above the recorded
    paths, so unlinking `bash/common.sh` followed it into the main checkout. The
    link is not on record, and the files behind it belong to whoever made it."""
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    _add_runtime_scripts(bundle)
    _install_claude()
    elsewhere = _link_scripts_in_from_a_main_checkout(repo_root)

    runner.invoke(app, ["uninstall-skills", "--agent", "claude"])
    result = runner.invoke(app, ["uninstall-skills"])

    assert {p.name for p in elsewhere.iterdir()} == set(_RUNTIME_SCRIPTS)
    assert "below a symlink" in result.output


def test_prune_does_not_delete_scripts_through_a_symlinked_folder(
    bundle: Path, agent_dir: Path
) -> None:
    """The same hazard on the other removal path: a script the bundle stops shipping
    is pruned by its recorded path, which runs through the link."""
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    _add_runtime_scripts(bundle)
    _install_claude()
    elsewhere = _link_scripts_in_from_a_main_checkout(repo_root)
    _drop_runtime_script(bundle, "common.sh")

    result = _install_claude("--prune")

    assert (elsewhere / "common.sh").exists()
    assert "below a symlink" in result.output


def test_install_writes_no_ignore_line_for_a_script_behind_a_symlinked_folder(
    tmp_path_factory: pytest.TempPathFactory, bundle: Path, agent_dir: Path
) -> None:
    """pfms links `bash/` into each worktree, and every install there appended the
    three script paths to `.gitignore` again (#574). Git refuses to check a path
    beyond a symlink and exits 128, which wfctl read as "not ignored". The line
    can never affect git, so each session had to revert `.gitignore` before
    committing."""
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    _add_runtime_scripts(bundle)
    elsewhere = tmp_path_factory.mktemp("main-checkout-bash")
    (repo_root / _SCRIPTS_DIR).parent.mkdir(parents=True)
    (repo_root / _SCRIPTS_DIR).symlink_to(elsewhere)

    first = _install_claude()
    after_first = (repo_root / ".gitignore").read_text()
    _install_claude()

    assert not _script_paths() & set(after_first.splitlines())
    # Nothing else in a fresh repo is ignored yet, so any count is the scripts
    # misreported as covered by `.gitignore`.
    assert "already covered" not in first.output
    assert (repo_root / ".gitignore").read_text() == after_first


def test_doctor_says_nothing_about_a_developer_script_committed_to_git(
    bundle: Path, agent_dir: Path
) -> None:
    """A tracked file is the repository's own and needs no mention, the same filter
    that keeps a committed template quiet."""
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    _add_runtime_scripts(bundle)
    _install_claude()
    mine = _developer_script(repo_root)
    subprocess.run(["git", "-C", str(repo_root), "add", "-f", str(mine)],
                   check=True, capture_output=True)

    result = runner.invoke(app, ["doctor"])

    assert "mine.sh" not in result.output
    assert result.exit_code == 0


def test_install_mirrors_threat_baseline_and_the_helper_but_not_upstreams_skill(
    bundle: Path, agent_dir: Path
) -> None:
    """Claude reads `threat-baseline` and `_lib` from `.claude/skills/`, and
    `threat-model` only from `.agents/skills/`.

    Upstream's bootstrap runs `python3 .claude/skills/_lib/checkpoint.py`, so a
    `_lib` that reaches only `.agents/skills/` leaves every checkpoint call
    failing on a missing file. Upstream's `threat-model` grants `Bash(git:*)`
    and `Bash(gh api:*)`, which Claude Code honors only on a skill under
    `.claude/skills/`, so mirroring it would let a push run with no prompt
    while the skill reads commit text anyone can write (#818 security review).
    The real names are copied into the fixture bundle and the real
    `_MIRRORED_SKILLS` decides, so a change to the set fails here.
    """
    import wfctl

    shipped = Path(wfctl.__file__).parent / "agents" / "skills"
    names = ("threat-model", "threat-baseline", "_lib")
    for name in names:
        shutil.copytree(shipped / name, bundle / "agents" / "skills" / name)

    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    result = runner.invoke(app, ["install-skills", "--agent", "claude"])

    assert result.exit_code == 0, result.output
    native = repo_root / ".claude" / "skills"
    assert not (native / "threat-model").exists()
    assert (repo_root / ".agents" / "skills" / "threat-model" / "SKILL.md").is_file()
    assert (native / "threat-baseline" / "SKILL.md").is_file()
    assert (native / "_lib" / "checkpoint.py").is_file()


def test_install_ignores_the_threat_model_checkpoints(agent_dir: Path) -> None:
    """A bootstrap run leaves `.threat-model-state/` out of `git status`.

    Upstream writes its per-stage checkpoints there, in the working directory,
    and wfctl doesn't install the folder, so no install record would add the
    ignore entry for it.
    """
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    runner.invoke(app, ["install-skills"])

    lines = (repo_root / ".gitignore").read_text().splitlines()
    assert ".threat-model-state/" in lines


# --- file_security_findings (#1057) ------------------------------------------------

_HAND_FORMATTED = '{\n  "verify": [\n    ["pytest", "-q"]\n  ],\n  "trunk": "main"\n}\n'
_SECURITY_QUESTION = "File security findings in this repository's tracker?"


@pytest.fixture
def answered_repo(agent_dir: Path) -> Path:
    """A repository that already answered the tracker and spec-location
    questions, so the only question an attended install can ask is the
    security one."""
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    (repo_root / ".wf-skills-manifest.json").write_text(
        json.dumps({"tracker": None, "spec_root_asked": True})
    )
    return repo_root


@pytest.mark.parametrize(("flag", "value"), [("on", "true"), ("off", "false")])
def test_the_security_flag_adds_one_line_to_a_hand_formatted_file(
    answered_repo: Path, flag: str, value: str,
) -> None:
    """C30 and C36. `json.dumps` would rewrite every line of a file someone
    formatted by hand, and the diff would hide the one line that changed. The
    line before the new key gains the comma JSON needs, and nothing else
    moves."""
    (answered_repo / "wfctl.json").write_text(_HAND_FORMATTED)

    result = runner.invoke(app, ["install-skills", "--security-findings", flag])

    assert result.exit_code == 0, result.output
    assert (answered_repo / "wfctl.json").read_text() == _HAND_FORMATTED.replace(
        '"trunk": "main"\n', f'"trunk": "main",\n  "file_security_findings": {value}\n',
    )
    assert (
        f"file_security_findings is {value}. It takes effect once this change "
        "merges into the trunk."
    ) in " ".join(result.output.split())


def test_the_security_flag_replaces_a_value_already_there(answered_repo: Path) -> None:
    """C36. Turning the setting on where it was off changes that one value."""
    text = _HAND_FORMATTED.replace(
        '"trunk": "main"\n', '"trunk": "main",\n  "file_security_findings": false\n',
    )
    (answered_repo / "wfctl.json").write_text(text)

    result = runner.invoke(app, ["install-skills", "--security-findings", "on"])

    assert result.exit_code == 0, result.output
    assert (answered_repo / "wfctl.json").read_text() == text.replace(
        '"file_security_findings": false', '"file_security_findings": true',
    )


def test_the_security_flag_creates_wfctl_json_when_there_is_none(answered_repo: Path) -> None:
    result = runner.invoke(app, ["install-skills", "--security-findings", "off"])

    assert result.exit_code == 0, result.output
    path = answered_repo / "wfctl.json"
    assert path.exists()
    assert path.read_text() == '{\n  "file_security_findings": false\n}\n'


@pytest.mark.parametrize("text", ["{not json\n", '{\n  "file_security_findings": "yes"\n}\n'])
def test_the_security_flag_leaves_a_file_it_cannot_edit_safely_alone(
    answered_repo: Path, text: str,
) -> None:
    """C36. A file that won't parse, or a value that isn't a boolean, needs a
    person to look at it. Overwriting it would lose what they meant, so the
    install warns and carries on."""
    (answered_repo / "wfctl.json").write_text(text)

    result = runner.invoke(app, ["install-skills", "--security-findings", "on"])

    assert result.exit_code == 0, result.output
    assert (answered_repo / "wfctl.json").read_text() == text
    assert "left wfctl.json alone" in result.output
    assert (answered_repo / ".agents" / "skills").exists()


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="root writes a 0o444 file")
def test_the_security_flag_warns_and_installs_when_wfctl_json_is_read_only(
    answered_repo: Path,
) -> None:
    """CodeRabbit on #1085. A read-only `wfctl.json` parses, so the edit got as
    far as the write, and the `PermissionError` there stopped the install
    before any skill was copied. The setting is the one thing the rest of the
    install doesn't depend on, so a failed write warns like a failed read."""
    path = answered_repo / "wfctl.json"
    path.write_text(_HAND_FORMATTED)
    path.chmod(0o444)
    try:
        result = runner.invoke(app, ["install-skills", "--security-findings", "on"])
    finally:
        path.chmod(0o644)

    assert result.exit_code == 0, result.output
    assert path.read_text() == _HAND_FORMATTED
    # Code run 004, c3: a write can fail after it truncates the file, so the
    # warning can't promise the file was left alone.
    assert "couldn't write wfctl.json" in " ".join(result.output.split())
    assert (answered_repo / ".agents" / "skills").exists()


def test_install_without_the_flag_leaves_wfctl_json_unchanged(answered_repo: Path) -> None:
    """C30. The worktree hook and `/start-session` run install-skills with no
    terminal, so a run nobody answered writes nothing."""
    (answered_repo / "wfctl.json").write_text(_HAND_FORMATTED)

    result = runner.invoke(app, ["install-skills"])

    assert result.exit_code == 0, result.output
    assert (answered_repo / "wfctl.json").read_text() == _HAND_FORMATTED
    assert _SECURITY_QUESTION not in result.output


@pytest.mark.parametrize(("answer", "value"), [("n\n", "false"), ("\n", "false"), ("y\n", "true")])
def test_an_attended_install_asks_once_and_writes_the_answer(
    answered_repo: Path, monkeypatch: pytest.MonkeyPatch, answer: str, value: str,
) -> None:
    """C30. The question defaults to no, and either answer is written, so the
    same repository isn't asked again."""
    from wfctl import cli
    monkeypatch.setattr(cli, "_interactive", lambda: True)

    result = runner.invoke(app, ["install-skills"], input=answer)

    assert result.exit_code == 0, result.output
    assert _SECURITY_QUESTION in result.output
    assert (answered_repo / "wfctl.json").exists()
    data = json.loads((answered_repo / "wfctl.json").read_text())
    assert data == {"file_security_findings": value == "true"}
    again = runner.invoke(app, ["install-skills"], input="y\n")
    assert _SECURITY_QUESTION not in again.output


@pytest.mark.parametrize("before", [None, _HAND_FORMATTED])
def test_answering_no_at_proceed_leaves_wfctl_json_as_it_was(
    answered_repo: Path, monkeypatch: pytest.MonkeyPatch, before: str | None,
) -> None:
    """#1083. The answer to the security question was written before the
    `Proceed?` prompt, so a user who stopped the install there had installed
    nothing and still had a changed or new `wfctl.json`, which they could
    commit without noticing."""
    from wfctl import cli
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    path = answered_repo / "wfctl.json"
    if before is not None:
        path.write_text(before)
    mine = answered_repo / ".agents" / "commands" / "test-cmd.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("# mine\n")

    result = runner.invoke(app, ["install-skills"], input="y\nn\n")

    assert _SECURITY_QUESTION in result.output
    assert "Proceed?" in result.output
    assert result.exit_code != 0
    if before is None:
        assert not path.exists()
    else:
        assert path.read_text() == before


@pytest.mark.parametrize("args", [["--yes"], []])
def test_the_security_question_is_never_asked_under_yes_or_with_the_key_set(
    answered_repo: Path, monkeypatch: pytest.MonkeyPatch, args: list[str],
) -> None:
    """C36. `--yes` is what an agent passes, and a key already set is a
    question the repository already answered."""
    from wfctl import cli
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    if not args:
        (answered_repo / "wfctl.json").write_text('{"file_security_findings": false}\n')

    result = runner.invoke(app, ["install-skills", *args], input="y\n")

    assert result.exit_code == 0, result.output
    assert _SECURITY_QUESTION not in result.output


def test_an_unknown_security_value_stops_before_anything_is_installed(
    answered_repo: Path,
) -> None:
    result = runner.invoke(app, ["install-skills", "--security-findings", "maybe"])

    assert result.exit_code == 2, result.output
    assert not (answered_repo / ".agents").exists()
    assert not (answered_repo / "wfctl.json").exists()


@pytest.mark.parametrize("text", [
    "[1]\n",
    '{"other": {"file_security_findings": false}, "file_security_findings": false}\n',
    # The real key spelled with an escape: the edit finds nothing in the first
    # file, and finds only the nested key in the second, which the check after
    # the edit has to catch.
    '{"file_security_finding\\u0073": false}\n',
    '{"other": {"file_security_findings": false}, "file_security_finding\\u0073": false}\n',
])
def test_the_security_flag_leaves_an_odd_but_valid_file_alone(
    answered_repo: Path, text: str,
) -> None:
    """A top level that isn't an object has nowhere to put the key, and a
    nested object or a string holding the same key would let the text edit
    change the wrong one. Each is left as it was, since a guess could rewrite
    the file."""
    (answered_repo / "wfctl.json").write_text(text)

    result = runner.invoke(app, ["install-skills", "--security-findings", "on"])

    assert result.exit_code == 0, result.output
    assert (answered_repo / "wfctl.json").read_text() == text
    assert "left wfctl.json alone" in result.output


def test_a_file_that_wont_parse_is_never_asked_about(
    answered_repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The answer couldn't be written there, so asking would waste the
    person's yes."""
    from wfctl import cli
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    (answered_repo / "wfctl.json").write_text("{not json\n")

    result = runner.invoke(app, ["install-skills"], input="y\n")

    assert result.exit_code == 0, result.output
    assert _SECURITY_QUESTION not in result.output


@pytest.mark.parametrize("make", [
    pytest.param(lambda p: p.mkdir(), id="a-directory"),
    pytest.param(lambda p: p.write_bytes(b'{"x": "\xff"}\n'), id="not-utf-8"),
])
def test_a_wfctl_json_that_cannot_be_read_is_left_alone(answered_repo: Path, make) -> None:
    """The install still finishes, since nothing else in it depends on the
    setting, and the warning says why the setting wasn't written."""
    path = answered_repo / "wfctl.json"
    make(path)

    result = runner.invoke(app, ["install-skills", "--security-findings", "on"])

    assert result.exit_code == 0, result.output
    assert "left wfctl.json alone" in result.output

# --- retiring the GitHub backend copies an older install recorded (#266) ---

_SOURCE = Path(__file__).resolve().parents[1]
_TRACKERS = ".agents/trackers"
_REMOVED = "Removed 7 github tracker files wfctl installed"


def _git_source(*args: str) -> str:
    # Every `log` here passes `--full-history`. Without it, git drops a merge
    # parent whose tree matches the merge at the path, and a branch that added
    # a file at `wfctl/agents/trackers/` then merged the move away loses that
    # file's whole history, so the blob test would pass with versions missing.
    return subprocess.run(
        ["git", "-C", str(_SOURCE), *args], capture_output=True, text=True, check=True,
    ).stdout


def _first_release_bytes(name: str) -> bytes:
    """The file as the commit that added it held it, which is an earlier release
    than the current one for every file that changed since."""
    added = _git_source(
        "log", "--full-history", "--diff-filter=A", "--format=%H", "--", f"wfctl/agents/trackers/{name}",
    ).split()[-1]
    return subprocess.run(
        ["git", "-C", str(_SOURCE), "show", f"{added}:wfctl/agents/trackers/{name}"],
        capture_output=True, check=True,
    ).stdout


def _an_older_github_install(repo_root: Path) -> list[str]:
    """What an older wfctl left behind: the seven files at `.agents/trackers/`,
    each holding bytes wfctl once shipped, recorded in the base layer, with the
    tracker set to `github`. Returns the seven recorded paths."""
    from wfctl.cli import _GITHUB_TRACKER_FILES

    assert runner.invoke(app, ["install-skills", "--yes"]).exit_code == 0
    folder = repo_root / _TRACKERS
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for name in _GITHUB_TRACKER_FILES:
        (folder / name).write_bytes(_first_release_bytes(name))
        paths.append(f"{_TRACKERS}/{name}")
    manifest = _manifest(repo_root)
    manifest["base"]["items"].extend({"path": p} for p in paths)
    manifest["tracker"] = "github"
    (repo_root / ".wf-skills-manifest.json").write_text(json.dumps(manifest))
    return paths


def _tracker_items(repo_root: Path) -> list[dict]:
    return [
        i for i in _manifest(repo_root)["base"]["items"]
        if i["path"].startswith(f"{_TRACKERS}/")
    ]


def test_the_shipped_versions_hold_every_committed_copy_of_the_github_backend() -> None:
    """Install tells a past release's copy from an edit by its blob id, so a
    version missing from the set would be backed up as if someone edited it,
    and the backup would come back on the next uninstall. The set is rebuilt
    from history here so a missed version fails CI instead of a user's install."""
    from wfctl.cli import _GITHUB_SHIPPED_BLOBS, _GITHUB_TRACKER_FILES

    shallow = _git_source("rev-parse", "--is-shallow-repository").strip()
    assert shallow == "false", (
        "this test reads every committed version of the GitHub backend, so it "
        "needs full history: set `fetch-depth: 0` on the CI checkout"
    )
    # A backend file the list doesn't name would never be retired, and doctor
    # wouldn't report its record either, so a name added at the old path by a
    # branch that merges later fails here.
    committed = {
        line.rpartition("/")[2]
        for line in _git_source(
            "log", "--full-history", "--format=", "--name-only", "--", "wfctl/agents/trackers/",
        ).splitlines()
        if line.rpartition("/")[2].startswith("github")
    }
    assert committed == set(_GITHUB_TRACKER_FILES)
    for name in _GITHUB_TRACKER_FILES:
        log = _git_source(
            "log", "--full-history", "--format=", "--raw", "--no-abbrev", "--", f"wfctl/agents/trackers/{name}",
        )
        ids = {
            blob for line in log.splitlines() if line.startswith(":")
            for blob in line.split()[2:4]
        } - {"0" * 40}
        assert _GITHUB_SHIPPED_BLOBS.get(name, frozenset()) == frozenset(ids), name


def test_a_bare_install_removes_the_github_copies_an_older_install_recorded(
    bundle: Path, agent_dir: Path,
) -> None:
    """Without `--prune` these copies used to stay on disk marked `orphaned`,
    looking live while wfctl ran its own backend, and `doctor` reported them on
    every run. They hold bytes wfctl shipped, so they go with no backup."""
    repo_root = repo_of(agent_dir)
    paths = _an_older_github_install(repo_root)

    result = runner.invoke(app, ["install-skills", "--yes"])

    assert result.exit_code == 0, result.output
    assert _REMOVED in " ".join(result.output.split())
    assert not any((repo_root / p).exists() for p in paths)
    assert _tracker_items(repo_root) == []
    assert not (repo_root / ".wf-skills-backup" / _TRACKERS).exists()
    assert "Backed up" not in result.output


@pytest.mark.parametrize("flags", [[], ["--prune"]])
def test_an_edited_github_copy_is_backed_up_and_recorded_before_it_goes(
    bundle: Path, agent_dir: Path, flags: list[str],
) -> None:
    """A repository may have edited a copy, such as its board column names.
    Deleting it would lose that work, so install moves it to the backup folder
    and keeps a record that `uninstall-skills` restores from. `--prune` used to
    delete an orphan with no backup, so it gets the same treatment here."""
    repo_root = repo_of(agent_dir)
    _an_older_github_install(repo_root)
    board = repo_root / _TRACKERS / "github-board.sh"
    edited = board.read_bytes() + b"# our columns\n"
    board.write_bytes(edited)

    result = runner.invoke(app, ["install-skills", "--yes", *flags])

    assert result.exit_code == 0, result.output
    backup = repo_root / ".wf-skills-backup" / _TRACKERS / "github-board.sh"
    assert not board.exists()
    assert backup.exists()
    assert backup.read_bytes() == edited
    assert _tracker_items(repo_root) == [{
        "path": f"{_TRACKERS}/github-board.sh",
        "backup": f".wf-skills-backup/{_TRACKERS}/github-board.sh",
        "retired": True,
    }]
    output = " ".join(result.output.split())
    assert "Backed up 1 pre-existing file(s)" in output
    assert _REMOVED in output


def test_a_github_copy_that_replaced_an_original_puts_the_original_back(
    bundle: Path, agent_dir: Path,
) -> None:
    """An older install that wrote over the repository's own `github.json` kept
    it as a backup. Dropping the record without restoring it would strand the
    repository's file in the backup folder with nothing left to restore it."""
    repo_root = repo_of(agent_dir)
    _an_older_github_install(repo_root)
    backup = repo_root / ".wf-skills-backup" / _TRACKERS / "github.json"
    backup.parent.mkdir(parents=True)
    backup.write_text('{"ours": true}\n')
    manifest = _manifest(repo_root)
    for item in manifest["base"]["items"]:
        if item["path"] == f"{_TRACKERS}/github.json":
            item["backup"] = f".wf-skills-backup/{_TRACKERS}/github.json"
    (repo_root / ".wf-skills-manifest.json").write_text(json.dumps(manifest))

    result = runner.invoke(app, ["install-skills", "--yes"])

    assert result.exit_code == 0, result.output
    assert (repo_root / _TRACKERS / "github.json").read_text() == '{"ours": true}\n'
    assert not backup.exists()
    assert _tracker_items(repo_root) == []


def test_a_second_install_after_the_cleanup_changes_nothing(
    bundle: Path, agent_dir: Path,
) -> None:
    """The cleanup runs once. A repeat that printed the lines again would read
    as wfctl deleting something new on every session start."""
    repo_root = repo_of(agent_dir)
    _an_older_github_install(repo_root)
    runner.invoke(app, ["install-skills", "--yes"])
    before = _manifest(repo_root)["base"]["items"]

    again = runner.invoke(app, ["install-skills", "--yes"])
    doctor = runner.invoke(app, ["doctor"])

    assert again.exit_code == 0, again.output
    assert "github tracker" not in again.output
    assert "Backed up" not in again.output
    assert _manifest(repo_root)["base"]["items"] == before
    assert _TRACKERS not in doctor.output


def test_a_symlinked_or_missing_github_copy_is_handled_without_a_backup(
    bundle: Path, agent_dir: Path, tmp_path: Path,
) -> None:
    """A recorded path that is a link has the link removed and never its target,
    as `--prune` does, since the link is what wfctl recorded. A recorded path
    already gone has its record dropped and isn't counted."""
    repo_root = repo_of(agent_dir)
    _an_older_github_install(repo_root)
    target = tmp_path / "elsewhere.sh"
    target.write_text("#!/usr/bin/env bash\n")
    parent = repo_root / _TRACKERS / "github-issue-parent.sh"
    parent.unlink()
    parent.symlink_to(target)
    (repo_root / _TRACKERS / "github-change-branch.sh").unlink()

    result = runner.invoke(app, ["install-skills", "--yes"])

    assert result.exit_code == 0, result.output
    assert not os.path.lexists(parent)
    assert target.exists()
    assert "Removed 6 github tracker files" in " ".join(result.output.split())
    assert _tracker_items(repo_root) == []
    assert "Backed up" not in result.output


def test_github_copies_below_a_symlink_are_left_and_kept_on_record(
    bundle: Path, agent_dir: Path, tmp_path: Path,
) -> None:
    """A path below a symlink may sit outside the repository, so install leaves
    it, as `--prune` does, and keeps its record unchanged so the next install
    tries again. Marking it `orphaned` would have `doctor` report it forever."""
    repo_root = repo_of(agent_dir)
    _an_older_github_install(repo_root)
    real = tmp_path / "real-trackers"
    shutil.move(str(repo_root / _TRACKERS), str(real))
    (repo_root / _TRACKERS).symlink_to(real, target_is_directory=True)
    before = _tracker_items(repo_root)

    result = runner.invoke(app, ["install-skills", "--yes"])
    doctor = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0, result.output
    assert f"{_TRACKERS} is a symlink, so {_TRACKERS}/github.json was left alone" in " ".join(result.output.split())
    assert "github tracker" not in result.output
    assert all((real / p.split("/")[-1]).exists() for p in (i["path"] for i in before))
    assert _tracker_items(repo_root) == before
    assert _TRACKERS not in doctor.output


def test_an_edited_github_copy_stays_when_the_backup_folder_is_a_symlink(
    bundle: Path, agent_dir: Path, tmp_path: Path,
) -> None:
    """Moving an edited copy into a symlinked backup folder would move it out of
    the repository. A repository can commit that link, and this step runs on
    every unattended install, so the copy stays where it is and keeps its record.
    The unedited copies never move into the backup folder, so they still go."""
    repo_root = repo_of(agent_dir)
    _an_older_github_install(repo_root)
    board = repo_root / _TRACKERS / "github-board.sh"
    edited = board.read_bytes() + b"# our columns\n"
    board.write_bytes(edited)
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo_root / ".wf-skills-backup").symlink_to(outside, target_is_directory=True)

    result = runner.invoke(app, ["install-skills", "--yes"])

    assert result.exit_code == 0, result.output
    assert board.read_bytes() == edited
    assert not (outside / _TRACKERS / "github-board.sh").exists()
    output = " ".join(result.output.split())
    assert f".wf-skills-backup is a symlink, so {_TRACKERS}/github-board.sh was left alone" in output
    assert [i["path"] for i in _tracker_items(repo_root)] == [f"{_TRACKERS}/github-board.sh"]
    assert not any(i.get("orphaned") for i in _tracker_items(repo_root))


def test_a_folder_at_a_recorded_github_path_is_backed_up_not_deleted(
    bundle: Path, agent_dir: Path,
) -> None:
    """wfctl recorded a file at the path, so a folder found there is the
    repository's own. Deleting it would lose its contents with no backup,
    where an edited file at the same path is kept."""
    repo_root = repo_of(agent_dir)
    _an_older_github_install(repo_root)
    board = repo_root / _TRACKERS / "github-board.sh"
    board.unlink()
    board.mkdir()
    (board / "notes.txt").write_text("ours\n")

    result = runner.invoke(app, ["install-skills", "--yes"])

    assert result.exit_code == 0, result.output
    backup = repo_root / ".wf-skills-backup" / _TRACKERS / "github-board.sh"
    assert (backup / "notes.txt").read_text() == "ours\n"
    assert not board.exists()


def test_a_recorded_backup_below_a_symlink_is_not_moved_into_the_repository(
    bundle: Path, agent_dir: Path, tmp_path: Path,
) -> None:
    """A manifest names the backup it restores, and a repository can commit both
    the manifest and a symlinked folder on that path. Restoring through the link
    would move a file from outside the repository and delete it there."""
    repo_root = repo_of(agent_dir)
    _an_older_github_install(repo_root)
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "github.json"
    victim.write_text('{"not": "yours"}\n')
    (repo_root / ".wf-skills-backup").mkdir()
    (repo_root / ".wf-skills-backup" / "lnk").symlink_to(outside, target_is_directory=True)
    manifest = _manifest(repo_root)
    for item in manifest["base"]["items"]:
        if item["path"] == f"{_TRACKERS}/github.json":
            item["backup"] = ".wf-skills-backup/lnk/github.json"
    (repo_root / ".wf-skills-manifest.json").write_text(json.dumps(manifest))

    result = runner.invoke(app, ["install-skills", "--yes"])

    assert result.exit_code == 0, result.output
    assert victim.read_text() == '{"not": "yours"}\n'
    assert (repo_root / _TRACKERS / "github.json").read_text() != victim.read_text()
    assert f".wf-skills-backup/lnk is a symlink, so {_TRACKERS}/github.json was left alone" in " ".join(result.output.split())


def test_a_recorded_backup_outside_the_backup_folder_is_not_restored(
    bundle: Path, agent_dir: Path,
) -> None:
    """Every backup wfctl makes is under `.wf-skills-backup/`, so a manifest
    naming one anywhere else was written by hand or committed. Restoring it
    would move any file in the repository into `.agents/trackers/` on an
    unattended install."""
    repo_root = repo_of(agent_dir)
    _an_older_github_install(repo_root)
    app_file = repo_root / "src" / "app.py"
    app_file.parent.mkdir()
    app_file.write_text("print('ours')\n")
    manifest = _manifest(repo_root)
    for item in manifest["base"]["items"]:
        if item["path"] == f"{_TRACKERS}/github.json":
            item["backup"] = "src/app.py"
    (repo_root / ".wf-skills-manifest.json").write_text(json.dumps(manifest))

    result = runner.invoke(app, ["install-skills", "--yes"])

    assert result.exit_code == 0, result.output
    assert app_file.read_text() == "print('ours')\n"
    assert (
        f"its recorded backup src/app.py is outside .wf-skills-backup, so "
        f"{_TRACKERS}/github.json was left alone"
    ) in " ".join(result.output.split())


def test_uninstall_restores_a_retired_github_copy_and_installs_leave_its_record(
    bundle: Path, agent_dir: Path,
) -> None:
    """The record of a backed-up copy exists only so uninstall can put the
    copy back. Later installs must carry it as it is: treating it as a copy to
    remove, or as an orphan, would lose the backup's only pointer. Nothing is
    written at its path, so it gets no ignore entry either."""
    repo_root = repo_of(agent_dir)
    _an_older_github_install(repo_root)
    board = repo_root / _TRACKERS / "github-board.sh"
    edited = board.read_bytes() + b"# our columns\n"
    board.write_bytes(edited)
    runner.invoke(app, ["install-skills", "--yes"])
    retired = _tracker_items(repo_root)

    again = runner.invoke(app, ["install-skills", "--yes"])
    doctor = runner.invoke(app, ["doctor"])

    assert _tracker_items(repo_root) == retired
    assert "github" not in again.output
    assert "github-board.sh" not in doctor.output
    gitignore = (repo_root / ".gitignore").read_text().splitlines()
    assert f"{_TRACKERS}/github-board.sh" not in gitignore

    result = runner.invoke(app, ["uninstall-skills", "--yes"])

    assert result.exit_code == 0, result.output
    assert board.read_bytes() == edited


# --- an unrecorded github.json is reported, not deleted (#266) ---

_UNUSED = ".agents/trackers/github.json isn't used — wfctl's built-in github backend is."


def test_an_unrecorded_github_json_is_kept_and_reported_as_unused(
    bundle: Path, agent_dir: Path,
) -> None:
    """A `github.json` wfctl has no record of may be one the repository
    committed, so install never deletes it. Since nothing reads it any more,
    `doctor` says so, or the user keeps editing a file that does nothing. The
    notice leaves the exit code alone, since the file breaks nothing."""
    repo_root = repo_of(agent_dir)
    runner.invoke(app, ["install-skills", "--tracker", "github", "--yes"])
    mine = repo_root / _TRACKERS / "github.json"
    mine.parent.mkdir(parents=True)
    mine.write_text('{"verbs": {}}\n')

    install = runner.invoke(app, ["install-skills", "--yes"])
    doctor = runner.invoke(app, ["doctor"])

    assert install.exit_code == 0, install.output
    assert mine.read_text() == '{"verbs": {}}\n'
    output = " ".join(doctor.output.split())
    assert _UNUSED in output
    assert "Delete it, or rename it to use it as a custom backend." in output
    assert doctor.exit_code == 0, doctor.output


def test_a_github_json_beside_another_backend_gets_no_notice(
    bundle: Path, agent_dir: Path,
) -> None:
    """On a custom backend, a file named `github.json` is the repository's
    business, and wfctl isn't running any GitHub backend it could be confused
    with."""
    repo_root = repo_of(agent_dir)
    folder = repo_root / _TRACKERS
    folder.mkdir(parents=True)
    (folder / "jira.json").write_text('{"verbs": {"list": ["true"]}}\n')
    (folder / "github.json").write_text('{"verbs": {}}\n')
    runner.invoke(app, ["install-skills", "--tracker", "jira", "--yes"])

    doctor = runner.invoke(app, ["doctor"])

    assert "isn't used" not in doctor.output


def test_an_edited_copy_beside_an_earlier_backup_keeps_both_files(
    bundle: Path, agent_dir: Path,
) -> None:
    """The case the user decided at specify: a recorded `github.json` the
    repository edited, whose item also holds a backup of the repository's own
    file from before an older install wrote over it. Install backs up the edit
    beside the earlier backup and restores the original, so neither is lost.
    `doctor` then reports the restored file as unused, and uninstall leaves both
    files where they are and names the backup, rather than writing the edit
    over the original."""
    repo_root = repo_of(agent_dir)
    _an_older_github_install(repo_root)
    config = repo_root / _TRACKERS / "github.json"
    config.write_text('{"edited": true}\n')
    earlier = repo_root / ".wf-skills-backup" / _TRACKERS / "github.json"
    earlier.parent.mkdir(parents=True)
    earlier.write_text('{"original": true}\n')
    manifest = _manifest(repo_root)
    for item in manifest["base"]["items"]:
        if item["path"] == f"{_TRACKERS}/github.json":
            item["backup"] = f".wf-skills-backup/{_TRACKERS}/github.json"
    (repo_root / ".wf-skills-manifest.json").write_text(json.dumps(manifest))

    runner.invoke(app, ["install-skills", "--yes"])
    doctor = runner.invoke(app, ["doctor"])

    second = earlier.with_name("github.json.2")
    assert config.read_text() == '{"original": true}\n'
    assert second.read_text() == '{"edited": true}\n'
    assert _UNUSED in " ".join(doctor.output.split())

    result = runner.invoke(app, ["uninstall-skills", "--yes"])

    assert config.read_text() == '{"original": true}\n'
    assert second.read_text() == '{"edited": true}\n'
    output = " ".join(result.output.split())
    assert (
        f"{_TRACKERS}/github.json exists, so its backup "
        f".wf-skills-backup/{_TRACKERS}/github.json.2 was left in place"
    ) in output


def _point_the_commands_backup_at(repo_root: Path, backup: str) -> None:
    """Rewrite the record of `.claude/commands/test-cmd.md` to name `backup`,
    as a committed or hand-edited manifest can."""
    with _edit_manifest(repo_root) as manifest:
        for item in manifest["claude"]["items"]:
            if item["path"] == ".claude/commands/test-cmd.md":
                item["backup"] = backup


def _a_backup_through_a_symlink(repo_root: Path, tmp_path: Path) -> Path:
    """Put the user's file outside the repository and a symlinked folder inside
    `.wf-skills-backup/` that reaches it. Returns the file outside."""
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "test-cmd.md"
    victim.write_text("# not yours\n")
    (repo_root / ".wf-skills-backup").mkdir(exist_ok=True)
    (repo_root / ".wf-skills-backup" / "lnk").symlink_to(outside, target_is_directory=True)
    _point_the_commands_backup_at(repo_root, ".wf-skills-backup/lnk/test-cmd.md")
    return victim


def test_prune_does_not_restore_a_backup_through_a_symlinked_folder(
    bundle: Path, agent_dir: Path, tmp_path: Path,
) -> None:
    """The retirement step refused this move, and `--prune` made it. Restoring
    through the link moves a file from outside the repository into it and
    deletes it where it was."""
    repo_root = repo_of(agent_dir)
    _install_claude()
    victim = _a_backup_through_a_symlink(repo_root, tmp_path)
    _rename_shipped_command(bundle, "test-cmd.md", "speckit.test-cmd.md")

    result = _install_claude("--prune")

    assert result.exit_code == 0, result.output
    assert victim.read_text() == "# not yours\n"
    assert (
        ".wf-skills-backup/lnk is a symlink, so .claude/commands/test-cmd.md was left alone"
    ) in " ".join(result.output.split())


def test_prune_does_not_restore_a_backup_outside_the_backup_folder(
    bundle: Path, agent_dir: Path,
) -> None:
    """Every backup wfctl makes is under `.wf-skills-backup/`, so a record
    naming `src/app.py` would move a file of the repository's own into
    `.claude/commands/` on an unattended install."""
    repo_root = repo_of(agent_dir)
    _install_claude()
    app_file = repo_root / "src" / "app.py"
    app_file.parent.mkdir()
    app_file.write_text("print('ours')\n")
    _point_the_commands_backup_at(repo_root, "src/app.py")
    _rename_shipped_command(bundle, "test-cmd.md", "speckit.test-cmd.md")

    result = _install_claude("--prune")

    assert result.exit_code == 0, result.output
    assert app_file.read_text() == "print('ours')\n"
    assert (
        "its recorded backup src/app.py is outside .wf-skills-backup, so "
        ".claude/commands/test-cmd.md was left alone"
    ) in " ".join(result.output.split())
    kept = [i for i in _manifest(repo_root)["claude"]["items"]
            if i["path"] == ".claude/commands/test-cmd.md"]
    assert kept and kept[0].get("orphaned"), (
        "a refused item stays on record, so the file it left isn't unrecorded"
    )


def test_uninstall_does_not_restore_a_backup_through_a_symlinked_folder(
    bundle: Path, agent_dir: Path, tmp_path: Path,
) -> None:
    """The same move on the teardown path, which reads the same record."""
    repo_root = repo_of(agent_dir)
    _install_claude()
    victim = _a_backup_through_a_symlink(repo_root, tmp_path)

    result = runner.invoke(app, ["uninstall-skills", "--agent", "claude"])

    assert result.exit_code == 0, result.output
    assert victim.read_text() == "# not yours\n"
    assert (
        ".wf-skills-backup/lnk is a symlink, so .claude/commands/test-cmd.md was left alone"
    ) in " ".join(result.output.split())


def test_uninstall_does_not_restore_a_backup_outside_the_backup_folder(
    bundle: Path, agent_dir: Path,
) -> None:
    """The same hand-edited record on the teardown path."""
    repo_root = repo_of(agent_dir)
    _install_claude()
    app_file = repo_root / "src" / "app.py"
    app_file.parent.mkdir()
    app_file.write_text("print('ours')\n")
    _point_the_commands_backup_at(repo_root, "src/app.py")

    result = runner.invoke(app, ["uninstall-skills", "--agent", "claude"])

    assert result.exit_code == 0, result.output
    assert app_file.read_text() == "print('ours')\n"
    assert (
        "its recorded backup src/app.py is outside .wf-skills-backup, so "
        ".claude/commands/test-cmd.md was left alone"
    ) in " ".join(result.output.split())


@pytest.mark.parametrize("backup", [".", 5, ".wf-skills-backup", ".wf-skills-backup/"])
@pytest.mark.parametrize("command", ["prune", "uninstall"])
def test_a_malformed_recorded_backup_is_left_alone_instead_of_crashing(
    bundle: Path, agent_dir: Path, backup: object, command: str,
) -> None:
    """A committed manifest reaches the unattended install `/start-session`
    runs. A `backup` of `.` has no first folder to compare, and a number isn't
    a path, so both raised partway through instead of printing a warning. The
    backup folder itself passed the check and would have moved every backup in
    it onto one installed path."""
    repo_root = repo_of(agent_dir)
    _install_claude()
    with _edit_manifest(repo_root) as manifest:
        for item in manifest["claude"]["items"]:
            if item["path"] == ".claude/commands/test-cmd.md":
                item["backup"] = backup
    if command == "prune":
        _rename_shipped_command(bundle, "test-cmd.md", "speckit.test-cmd.md")
        result = _install_claude("--prune")
    else:
        result = runner.invoke(app, ["uninstall-skills", "--agent", "claude"])

    assert result.exit_code == 0, result.output
    assert (repo_root / ".claude" / "commands" / "test-cmd.md").exists()
    assert "was left alone" in result.output


def test_uninstall_warns_about_a_retired_record_whose_backup_is_not_a_path(
    bundle: Path, agent_dir: Path,
) -> None:
    """Uninstall's warning for an occupied `retired` path printed the backup
    before anything checked it, so a number in a committed manifest raised
    partway through uninstall."""
    repo_root = repo_of(agent_dir)
    runner.invoke(app, ["install-skills", "--yes"])
    occupied = repo_root / _TRACKERS / "github-board.sh"
    occupied.parent.mkdir(parents=True, exist_ok=True)
    occupied.write_text("# ours\n")
    with _edit_manifest(repo_root) as manifest:
        manifest["base"]["items"].append(
            {"path": f"{_TRACKERS}/github-board.sh", "backup": 5, "retired": True}
        )

    result = runner.invoke(app, ["uninstall-skills", "--agent", "base"])

    assert result.exit_code == 0, result.output
    assert occupied.read_text() == "# ours\n"
    assert "was left in place" in result.output


# --- the shared correction method replaces the two copied review skills (#1167) ---

_RETIRED_SKILLS = ("requesting-code-review", "receiving-code-review")
_CORE_SKILL = "resolving-engineering-findings"
_LAYERS = ("base", "claude", "codex", "bob", "copilot")


def _shipped_bundle() -> Path:
    import wfctl

    return Path(wfctl.__file__).parent


def _bundle_with_the_retired_skills(tmp: Path) -> Path:
    """The current bundle plus the two retired skills and their wrappers, which
    is what an earlier wfctl installed."""
    old = tmp / "old-bundle"
    shutil.copytree(_shipped_bundle() / "agents", old / "agents")
    shutil.copytree(_shipped_bundle() / "specify", old / "specify")
    for name in _RETIRED_SKILLS:
        skill = old / "agents" / "skills" / name
        skill.mkdir(exist_ok=True)
        (skill / "SKILL.md").write_text(f"---\nname: {name}\n---\nBody.\n")
        (old / "agents" / "commands" / f"{name}.md").write_text(f"# {name}\n")
    return old


def _install_layer(layer: str, *extra: str) -> None:
    agent = [] if layer == "base" else ["--agent", layer]
    result = runner.invoke(app, ["install-skills", *agent, "--yes", *extra])
    assert result.exit_code == 0, result.output


def _installed_files(repo_root: Path) -> set[str]:
    """Every skill and command file an install left, across every layer's folder."""
    return {
        str(path.relative_to(repo_root))
        for folder in (".agents", ".claude", ".codex", ".bob", ".github")
        for path in (repo_root / folder).rglob("*")
        if path.is_file()
    }


def _old_then_new(
    monkeypatch: pytest.MonkeyPatch, tmp: Path, layer: str
) -> None:
    """Install what an earlier wfctl shipped, its mirror set included, then
    point back at the current bundle."""
    monkeypatch.setattr("wfctl.install.BUNDLE_ROOT", _bundle_with_the_retired_skills(tmp))
    monkeypatch.setattr(
        "wfctl.cli._MIRRORED_SKILLS", _MIRRORED_SKILLS | {"receiving-code-review"}
    )
    _install_layer(layer)
    monkeypatch.setattr("wfctl.install.BUNDLE_ROOT", _shipped_bundle())
    monkeypatch.setattr("wfctl.cli._MIRRORED_SKILLS", _MIRRORED_SKILLS)


def test_the_claude_layer_mirrors_the_shared_method(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude Code reads skills only from `.claude/skills/`, so a core
    left out of the mirror set is a method the Claude host never loads,
    while every caller still points at it (#595)."""
    monkeypatch.setattr("wfctl.install.BUNDLE_ROOT", _shipped_bundle())
    _install_layer("claude")

    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    assert (repo_root / ".claude" / "skills" / _CORE_SKILL / "SKILL.md").is_file()
    assert "receiving-code-review" not in _MIRRORED_SKILLS


@pytest.mark.parametrize("layer", _LAYERS)
def test_a_fresh_install_has_the_shared_method_and_neither_retired_skill(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, layer: str
) -> None:
    """A new project gets the one method and none of the two copied skills
    it replaced, so no caller can reach a retired copy by name (#595)."""
    monkeypatch.setattr("wfctl.install.BUNDLE_ROOT", _shipped_bundle())
    _install_layer(layer)

    installed = _installed_files(Path(os.environ["WFCTL_REPO_ROOT"]))
    assert f".agents/skills/{_CORE_SKILL}/SKILL.md" in installed
    assert [f for f in installed if any(r in f for r in _RETIRED_SKILLS)] == []


@pytest.mark.parametrize("layer", _LAYERS)
def test_an_upgrade_with_prune_matches_a_fresh_install(
    agent_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
    layer: str,
) -> None:
    """An upgraded project that still holds a retired file runs different
    instructions than a fresh one, with nothing to say so. The issue's
    criterion is that the upgrade removes them (#1167)."""
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    _old_then_new(monkeypatch, tmp_path_factory.mktemp("upgrade"), layer)
    _install_layer(layer, "--prune")
    upgraded = _installed_files(repo_root)

    for folder in (".agents", ".claude", ".codex", ".bob", ".github"):
        shutil.rmtree(repo_root / folder, ignore_errors=True)
    (repo_root / ".wf-skills-manifest.json").unlink()
    _install_layer(layer)

    assert upgraded == _installed_files(repo_root)


def test_the_prune_removes_the_retired_skills_and_their_wrappers(
    agent_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """A retired skill whose wrapper command survives can still be invoked
    by its slash command, so the prune has to remove both."""
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    _old_then_new(monkeypatch, tmp_path_factory.mktemp("prune"), "claude")
    gone = [
        repo_root / ".agents" / "skills" / "requesting-code-review",
        repo_root / ".agents" / "skills" / "receiving-code-review",
        repo_root / ".agents" / "commands" / "receiving-code-review.md",
        repo_root / ".claude" / "commands" / "requesting-code-review.md",
        repo_root / ".claude" / "skills" / "receiving-code-review",
    ]
    assert all(p.exists() for p in gone), "the old install must have all of them"

    _install_layer("claude", "--prune")

    assert [p for p in gone if p.exists()] == []


def test_the_prune_keeps_a_users_own_skill_at_a_retired_name(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The prune removes only files on wfctl's record, and a user who wrote
    their own skill under a retired name would otherwise lose it."""
    monkeypatch.setattr("wfctl.install.BUNDLE_ROOT", _shipped_bundle())
    _install_layer("claude")
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    own = repo_root / ".claude" / "skills" / "receiving-code-review"
    own.mkdir(parents=True, exist_ok=True)
    (own / "SKILL.md").write_text("# mine\n")

    _install_layer("claude", "--prune")

    assert (own / "SKILL.md").read_text() == "# mine\n"
