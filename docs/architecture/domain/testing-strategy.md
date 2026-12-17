# Testing strategy notes

These are the notes the `testing-strategy` skill gathered while drafting
`testing-policy.md`. They inform the policy and bind nothing. The policy
records are what bind a change.

## Evidence

- The definition of done is `uv run pytest -q`, `uv run ruff check`, and
  `uv run mypy` all green, plus a committed release note (`AGENTS.md`,
  "Definition of done").
- `wfctl verify` runs five commands: `pytest`, `ruff`, `mypy`, the release
  note check, and the import check (`wfctl.json`, `verify`).
- wfctl records the verification result itself and reads completion from that
  record (`wfctl-runs-the-verification.md`).
- `main` requires six checks before a merge: `test (3.11)`, `test (3.13)`,
  `wheel`, `lint`, `release-note`, and `review`
  (`.github/rulesets/main.json`).
- CI runs the suite on Python 3.11 and 3.13, and the `wheel` job builds the
  wheel and checks what it installs into a scratch repository. A local
  `wfctl verify` does neither (`.github/workflows/ci.yml`).
- The tests live in `tests/` and run with `pytest`. There's one snapshot file,
  `tests/pipeline_payload_snapshot.json`, and one property-based suite,
  `tests/test_plan_corrections_properties.py`, which uses `hypothesis`. There's
  no end-to-end suite (`tests/`, `pyproject.toml`).
- `tests/conftest.py` sets `NO_COLOR` and removes `FORCE_COLOR` for every run.
- `pyproject.toml` registers five markers, for tests that step around a
  conftest stub or shell out to `mypy` or a wheel build.
- There's no coverage or mutation threshold, and CI doesn't measure coverage
  (`pyproject.toml`, `.github/workflows/ci.yml`).
- A change that skips Spec Kit commits a failing test before the fix, and a
  copy edit or another change with nothing to run says so and moves on
  (`.agents/skills/design-passes`, step 4).
- A change under `wfctl/agents/` also needs `uv run wfctl install-skills` and a
  manual run of what changed. A change to `wfctl.json` needs
  `uv run wfctl check config` (`AGENTS.md`, "Definition of done").
- Test names are sentences, docstrings say why the test exists, and output
  tests pin `NO_COLOR` (`AGENTS.md`, "Testing conventions").
- The PR template asks for the tests that back each claim and a negative case
  checked by hand (`.github/pull_request_template.md`, "Validation").
- An accepted record requires a test comparing the required `spec.md` and
  `plan.md` sections against the shipped templates
  (`required-sections-are-wfctls.md`).
- A person accepts a decision record, so an exception to a rule is authorized
  by the maintainer accepting a record (`a-human-accepts-a-decision.md`).
- Facts a later area interview may rest on. They were recorded before the
  repo-wide policy was accepted, so no interview has been offered yet, and the
  next run offers them:
  1. `install-and-drift` has its own CI job, `wheel`, which checks the
     installed tree (`.github/workflows/ci.yml`).
  2. `worktree-guard` blocks `gh pr create` and `gh pr merge` and refuses
     notes writes, which makes it a safety check (`AGENTS.md`, "Safety").
  3. `architecture-records` has its own CI step, the import check, and three
     commands that wait on a person (`AGENTS.md`, "Imports and the Context
     Map").
  4. The `security` review group in `wfctl.json` names no context, so the
     maintainer says which area it covers before it counts as evidence.

## Answers

- 2026-11-28. Should a behavior change commit a failing test before the code,
  on both the spec pipeline and the design passes? Yes, on both routes.
- 2026-11-28. Who validates the agent's claim that a change has no runtime or
  agent-facing effect? The code review group, and the maintainer confirms it
  at the PR. This replaces the first answer the same day, which named the
  code review group alone, since that left no person seeing an exempt change
  before it merged.
- 2026-11-28. Should the policy set a coverage or mutation threshold? No
  threshold, but coverage is tracked so a drop is visible. A follow-up issue
  adds coverage reporting to CI.
- 2026-11-28. Should the test-writing conventions in `AGENTS.md` (`NO_COLOR`,
  sentence test names, docstrings that say why) be policy rules? No, they stay
  as advice in `AGENTS.md`.

## Areas

evidence-and-derivation: interview not yet offered
architecture-records: interview not yet offered
design-method: interview not yet offered
install-and-drift: interview not yet offered
session-continuity: interview not yet offered
attention: interview not yet offered
worktree-guard: interview not yet offered
