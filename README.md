# wfctl

An opinionated software engineering system for CLI coding agents.

It starts each change from the problem it solves, the value it brings, and the risks it carries, and then carries those decisions into the design, tests, and review. It combines structured development practices, evidence-based progress, and human oversight that carry across sessions and parallel worktrees.

*The agent can produce evidence, but it doesn't get to certify what that evidence proves.*

wfctl doesn't run your agents. It builds on [Spec Kit](https://github.com/github/spec-kit), [Superpowers](https://github.com/obra/superpowers), and [workmux](https://github.com/raine/workmux), and provides the engineering method, workflow obligations, and evidence checks that connect their work into one development process.

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)

## The method: business-driven engineering

wfctl carries a business-driven software engineering method into each project. Before we choose a technical solution, we establish the problem, the value to the project and its stakeholders, the risks, and the outcome we want. Those answers carry through requirements, architecture, planning, implementation, testing, and review.

Business value doesn't mean a financial return on every change. It includes creating or preserving value, reducing risk, and using resources responsibly. That's why the method applies to internal tools, infrastructure, and open-source projects as much as to commercial software.

![Objectives and risk shape every step, and lessons change the work or the method only once the maintainer approves them.](docs/drawings/readme-method.svg)

### What comes first

Value and risk decide the order of the work. User-facing behavior and business risk usually set the delivery order. A technical prerequisite, a security fix, or reliability and maintenance work goes first when the reason is stated, such as a data migration that a feature can't ship without.

wfctl doesn't rank work. You decide the order when you file and plan the work, and the `writing-an-issue` skill asks each issue it drafts to state its goal and why it matters before it proposes a fix, unless the repository has its own issue template. Within a feature, the spec ranks its user stories by priority and says why each one matters, and the tasks follow that order and their dependencies. A risk moves work earlier only when the agent or you put it there. The decompose step keeps a feature in one PR by default, and asks you before it splits a large one.

### Proportional effort

Effort scales with the value, uncertainty, complexity, and risk of the change. We start with the simplest approach that's enough and go deeper when the evidence calls for it. Tokens, context, elapsed time, your attention, and maintenance are design constraints from the start, not costs we count afterwards. Today that shows up in five places:

1. A change that alters no behavior, makes no significant design decision, and moves no ownership skips the spec steps, after recording why (using `wfctl spec none`). It still runs the design passes, review, and verification.
2. Each change gets a test plan before its code. Its depth follows the route and the testing policy: a full plan on the spec route, a light plan on the shorter route for a small change, and an exemption claim only when the policy grants one, such as for this README. The agent can plan deeper when the risk calls for it.
3. Domain modeling runs only where a capability's complexity is in its business rules, and a generic subdomain is bought or kept simple.
4. Skills keep their core instructions short and load references only when a step needs them. Each session reads the accepted records and the artifacts already written instead of rediscovering them.
5. Mechanical obligations are deterministic checks, such as `wfctl verify` and the import check. Agent and human judgment go where they add value, and review rounds are capped.

A budget never waives verification, security, or your authority. The review round cap is a budget, so once it's reached the review ends and a sign-off covers whatever the last round didn't read. You give that sign-off, or the agent does under auto-approve unless a blocker, a security finding, or a material finding that wasn't fixed or couldn't be checked is open, as Who does what below says.

Whether this lowers the total cost of a change is measured, not assumed. [#873](https://github.com/aamarin/wfctl/issues/873) researches a shared proportionality policy for review and verification, [#1038](https://github.com/aamarin/wfctl/issues/1038) measures review yield, rework, and token cost, and [#1062](https://github.com/aamarin/wfctl/issues/1062) pilots collecting that evidence during development. The first two are planned, and the #1062 pilot is running.

### Through the lifecycle

Each stage asks a question about value or risk, and a skill or a check carries it today, except where the table says planned.

| Stage | What the method asks | What carries it today |
|-------|----------------------|-----------------------|
| Issue intake | State the problem, the motivation, the scope, and the expected outcome before prescribing a fix. | The `writing-an-issue` skill drafts issues in that shape, or in the repository's own issue template, and searches for an existing issue before filing. |
| Brainstorming and domain modeling | Work out what the business concepts mean, who owns them, and what must stay true. | `/speckit.brainstorm` runs four design levels, and `model-the-domain` builds the shared vocabulary and contexts where the rules are complex. |
| Architecture and software design | Decide who owns each piece of truth and how the code is structured, against the qualities the change has to keep. | Architecture records, which bind later work through `wfctl arch context` once you accept them. Design records explain structural choices and don't bind. |
| Specification | Turn the design into requirements and acceptance scenarios. | Spec Kit's specify and clarify. Clarify writes a scan file recording what it covered. |
| Planning and decomposition | Plan the implementation and split it into PRs. | Plan, plan review, tasks, analyze, and decompose. |
| Testing | Start from stakeholder value, critical behavior, and risk, and refine the obligations as the design firms up. | `testing-strategy`, `test-planning`, and `testing-review`, described below. Starting the strategy from stakeholders is planned. |
| Implementation and refactoring | Build to the plan, then improve the structure without changing behavior. | `/speckit.implement`, then a `clean-code` refactor pass before verification. |
| Independent review | Have reviewers who didn't write the change read it. | The review panel runs its groups in fresh contexts, and a new commit reopens the review. |
| Verification | Run the repository's own checks against the final tree. | `wfctl verify` records a verdict against that tree. |
| Continuous improvement | Use retained evidence and past defects to propose changes to the method, and change it only once they're approved. | Planned. [#1055](docs/architecture/scans/1055-evaluation.md) tested what the existing artifacts can show and proposed a retrospective method, [#1062](https://github.com/aamarin/wfctl/issues/1062) is piloting it, and [#1042](https://github.com/aamarin/wfctl/issues/1042) would keep defect evidence after a worktree is removed. |

Testing shows the whole method in one place ([#623](https://github.com/aamarin/wfctl/issues/623)). Today the `testing-strategy` skill drafts a repository's testing policy from what the repository already states and an interview with you, and the policy becomes accepted records you approve. Starting that strategy from the stakeholders, the critical behavior, and the risks is #623's direction and still planned. Before any code, each change gets a test plan listing the behaviors it must show and where each one comes from, and an independent reviewer assesses that plan. The plan's obligations become implementation tasks, and the implementing agent records which tests failed before the change and pass after it. A repository can add a testing review group that checks the finished tests against the plan. Only a person can accept a risk the plan leaves untested.

### Who does what

The method works because five parties each do a different job:

1. **The shared method** is the skills. They're the same in every repository, and wfctl installs and updates them.
2. **The repository's own strategy** is its domain model, accepted records, testing policy, and `wfctl.json`. They belong to the repository that uses wfctl, so each project supplies its own stakeholders, constraints, and technology choices, and every agent reuses those approved decisions.
3. **The agent** does the work. It runs each step and writes the artifacts and the code.
4. **wfctl** checks the workflow evidence. It reads which steps left what on disk, and whether the verification verdict and the review cover the newest commit.
5. **You**, the maintainer, decide. You accept records, sign off, answer the questions a plan escalates, and approve changes to the method. If you turn on auto-approve, the agent can accept a record its own branch adds, except one with a threat model, a testing policy, or one that replaces another record. It can also sign off once every review group that still owes commits has used its rounds, as long as each group's last round completed and reported no blocker or security finding, it hasn't left a material finding that wasn't fixed or couldn't be checked, and only once between your own sign-offs. wfctl can't tell whether a finding is material, so the agent judges that one. wfctl marks each record and sign-off the agent makes, and the PR body names them, so you review them before you merge.

A passing check means the evidence exists and is current. It doesn't prove that a change delivers its value or that the software is correct, and that judgment stays with you.

Decisions and open questions travel in files, so any agent in any session or worktree reads the same ones. Accepted records and `design.md` hold the decisions, scan files hold what each review covered and found, a test plan's open clarifications hold the questions only a person can answer, and the session handoff holds what the files don't.

## What wfctl is

wfctl is a command-line interface (CLI) for developers who build software with CLI coding agents, such as Claude Code or Codex, and who often run several of them at once. It does two things:

1. It installs the skills and slash commands that carry a design method into your project.
2. It reads the files that work leaves in your repository, and reports where each feature sits in a fixed pipeline of ten steps.

```text
brainstorm → specify → clarify → plan → tasks → analyze → decompose → implement → review → pre-open
```

This is `wfctl status` on an open branch in this repository:

```
#473  473-steps-unreachable-by-model
will never merge, force-push, close an issue, or delete a branch
or worktree — those are yours, and no setting changes it
your agent decides which commands may run — wfctl can't see
its rules and says nothing about them
────────────────────────────────────
brainstorm   ▶  ← current
  architecture      ●
  software-design   ●
  design-doc        ▶  /speckit.brainstorm
specify      ○
clarify      ○
plan         ○
  plan-review       ○
  plan-walkthrough  ○
tasks        ○
analyze      ○
decompose    ○
implement    ○
────────────────────────────────────
artifacts written     ○  missing spec.md, plan.md, tasks.md
definition of done    ●  passed at 40eb0a2
architecture accepted ○  mirror-supersedes-the-wrapper (proposed)
records committed     ○  1 uncommitted: mirror-supersedes-the-wrapper.md
plan findings decided –  no plan review report
next: /speckit.brainstorm
```

● means done, ▶ means in progress, and ○ means pending. Nothing on that screen came from the agent. wfctl builds each row from the branch when you ask, using the spec files, the verdict that `wfctl verify` recorded, and the architecture records in force.

## Why it exists

An agent, Spec Kit, and workmux each solve part of the problem. Each leaves a gap that wfctl fills.

1. An agent working alone designs while it codes, reports its own work as done, and loses what it decided when its session ends. You find out whether the design was thought through, the tests passed, or the review covered the last commit by reading its transcript.
2. Spec Kit gives the agent the steps from specify to implement. It starts at the spec, so nothing makes the agent think through architecture first. It also records where a run is, not whether the work behind each step is finished.
3. workmux gives each feature its own worktree and tmux session, so agents can work in parallel. It doesn't know what any of those worktrees has produced.

wfctl connects the three, so you no longer read the agent's transcript to know whether design was done, tests passed, or the review covered the last commit.

wfctl is for developers who run several agents in parallel, whether the agents work on their own or with the developer closely involved. Its skills, steps, and sub-steps let you choose how involved you are in each feature. It matters most in three situations:

1. An agent's session restarts partway through its work, and the next session starts from what reached disk.
2. Several agents work in parallel worktrees, each on its own feature.
3. A session carries out a decision made in an earlier session, on one of several features in flight.

## What it adds

wfctl rests on four ideas.

1. **Design before code.** Agents brainstorm, model the domain, and record architecture decisions before Spec Kit writes a spec. They decompose the work into PRs before coding, and they refactor before verifying.
2. **Evidence, not claims.** wfctl reads each step's state from the files on disk. "Done" is a verdict that `wfctl verify` recorded, and a review counts only for the commits it covered.
3. **You keep the judgment calls.** Accepting an architecture record, signing off on unreviewed work, and approving new imports between wfctl's modules are yours. Anything skipped needs a written reason, such as `wfctl spec none --reason "…"` for a change that needs no spec.
4. **Work that survives sessions.** A restarted session picks up from a handoff and from state that wfctl re-derives from the files. A new commit reopens its review.

## How the tools fit together

| Who | What it owns |
|-----|--------------|
| Spec Kit | The steps from specify to analyze, plus implement, and the templates behind them. wfctl wraps them and doesn't fork them. |
| Upstream skills | Superpowers' brainstorming and finishing a branch, with a few skills from other projects. Each is credited in [NOTICES.md](wfctl/agents/skills/NOTICES.md). |
| workmux and tmux | Creating and removing worktrees, and the tmux session for each one. |
| Your agent | Running the work, and deciding which commands may run through its own permission layer. |
| wfctl | The design method, the pipeline's step order, the checks on what each step left behind, the review panel, and the handoff between sessions. |
| You | Accepting records, signing off on unreviewed work, and acting on a block an agent reports. |

## How it works

You install the skills once per repository, and everything after that runs from inside your agent.

![You install the skills once per repository, then drive every feature through the pipeline and open each change as a PR.](docs/drawings/readme-lifecycle.svg)

While a feature moves through the pipeline, both halves of wfctl work. The skills carry the design method into each step, and wfctl judges each step by what the step left on disk. wfctl names the next step, and the agent runs it. The orchestrate skill can carry the agent through all ten steps on its own, and it stops for a person when a step is blocked or stalls.

![wfctl reads the files the agent wrote and reports the step, and the agent can't certify its own work.](docs/drawings/readme-evidence-loop.svg)

Spec Kit runs the steps in the lower row. The steps in the upper row are wfctl's design method, and they include the refactor pass that runs over the finished code before implement is done. wfctl reads the evidence from all ten steps, whoever ran them.

![wfctl adds the top row and reads the evidence from all ten steps, whoever ran them.](docs/drawings/readme-pipeline.svg)

## A feature from start to finish

This follows one feature in a personal finance app, from its objective to what you can observe after it ships.

The objective is that members can trust their balances. Today a cash purchase never reaches the ledger, because the app only imports transactions from the bank, so balances drift from what the member spent. Issue 42 asks for manual transaction entry. Its value is an accurate balance, and its main risk is that the bank later imports the same purchase and the balance counts it twice.

1. `workmux add 42-manual-entry --base main` creates the worktree and installs the skills into it. In the worktree, `/start-session` loads the accepted architecture records and reports where the branch stands.
2. `/speckit.brainstorm` runs the design levels. Domain modeling separates a manual entry from an imported transaction, and the agent proposes an architecture record saying the import owns matching one to the other. The record stays `proposed` until you accept it.
3. Spec Kit writes the spec, with a requirement that an imported transaction matching a manual entry's amount and date is offered as a match instead of being added again. Clarify writes a scan file, and wfctl keeps the step open until the scan has a verdict line and a coverage row with a status.
4. The test plan turns the double-counting risk into obligations, such as "importing a matching transaction leaves the balance unchanged", and it's refined as the spec and plan firm up. Plan review has an independent reviewer assess the test plan before any code.
5. The tasks build the matching before the entry form, because the form shouldn't reach members before the match that protects their balances. That order is the agent's judgment from the risk, and you can check it in the tasks. Decompose keeps the feature in one PR, since it's small enough not to split.
6. Implement builds the tasks, and the agent refactors the result. `wfctl verify` runs the repository's checks, including the new tests, and records a verdict against that tree. If the context window fills partway, the restart hook has the agent write a handoff and starts a new session, which re-derives where things stand from the files.
7. The review panel runs on the branch. If the agent commits again, `wfctl status` shows review as pending, because no review covers the new commit. The worktree guard blocks `gh pr create` and `gh pr merge` until every review group has covered the newest commit or you've signed off. You accept the record with `wfctl arch accept` and sign off with `wfctl review sign-off`.
8. After the PR merges, the tests show that a matching import leaves the balance unchanged. They don't show that members trust their balances. You judge that from use, such as fewer reports of balances that don't match the bank, and a defect found there can become evidence for the next change to the work or the method.

## Install and quick start

You need Python 3.11+, Git, and [uv](https://docs.astral.sh/uv/) (or pip).

```bash
# Recommended: uv tool
uv tool install git+https://github.com/aamarin/wfctl.git

# Or pip
pip install git+https://github.com/aamarin/wfctl.git
```

These install from the default branch, which can include changes merged since the last release. To pin a release, append `@<tag>` to the URL. To upgrade a uv install, run `uv tool install --upgrade git+https://github.com/aamarin/wfctl.git`.

Then install the skills into your project. You run this once per repository:

```bash
cd your-project
wfctl install-skills --agent claude   # drop --agent if you are not on Claude Code
```

The first interactive run asks which issue tracker to wire up and where specs should live. It records both answers.

If you create worktrees with [workmux](https://github.com/raine/workmux), also run `wfctl install-config workmux` once. It seeds a `.workmux.yaml` whose `post_create` hook installs the skills into each new worktree, and `install-skills` alone doesn't create that file.

Drive the pipeline from inside your agent with slash commands:

```
/start-session                                        # session context + freshness check
/speckit.brainstorm  "add manual transaction entry"   # design, gated in four levels
/speckit.specify                                      # turn the design into a spec
/speckit.plan                                         # design the implementation
/plan-review                                          # review the plan against the spec
/speckit.tasks                                        # break into ordered tasks
/speckit.implement                                    # build it
/end-session                                          # summary + memory candidates
```

`wfctl status` shows your position, and `wfctl resume` says what to run next. They're the two commands you'll type by hand most.

A small change, such as a bug fix or a copy edit, takes a shorter route. Run `/start-session`, answer the spec question with `wfctl spec none --reason "…"` before any code, write the change, and open it with the `opening-a-change` skill. The review panel and the release note still apply.

## Limits

1. wfctl checks files. Some checks prove only that an artifact exists or is current, and none proves the software is correct or that a change delivered its value. Qualitative judgment comes from the agent reviewers and from you.
2. `wfctl status` shows one branch. There's no view across worktrees yet, so finding the one that needs you means checking each (#487).
3. The review panel runs each group up to 4 times in a delivery by default (`review.rounds` in `wfctl.json`). At the cap, you can add rounds (`wfctl review authorize rounds`), open the issue's next delivery (`wfctl review authorize delivery`), or sign off. The cap limits how many runs happen, not how many tokens they use.
4. The restart hook works only in the Claude layer. Other agent hosts are untested.
5. wfctl gates one outward action, opening or merging a PR. Your agent's permission layer decides everything else, and wfctl records those actions without blocking them.
6. `wfctl arch accept`, `wfctl review sign-off`, `wfctl review authorize`, and `wfctl arch approve-imports` wait on you. The guard lets an agent run one only in its plain form and only where Claude Code asks you first. In a Claude Code mode that doesn't ask first, such as auto mode, or a host that can't ask, you run them in your own terminal.
7. The ten steps are fixed. A repository can add its own passes under any step except review and pre-open.
8. The method is language-agnostic, and wfctl has been used on C++, firmware, and full-stack web apps. The pattern-selection skill has a reference for Python, TypeScript, and C++, and any other language gets only the skill's core.

## Reference

- [docs/reference.md](docs/reference.md) covers the pipeline model, every command, the environment variables, the issue tracker integration, and how `install-skills` writes files into your repo.
- [Review groups](docs/reference.md#review-groups-review) explains how a review runs and lists every setting under `review`.
- [The architectural contract](docs/reference.md#the-architectural-contract-arch-root-arch-context) explains how records are written and accepted.
- [Outward actions](docs/reference.md#outward-actions-report-action-report-block) explains `report-action` and `report-block`.
- [docs/architecture/domain/vision.md](docs/architecture/domain/vision.md) and [wfctl.md](docs/architecture/domain/wfctl.md) describe what wfctl owns and the seven contexts it divides into.

## Development

```bash
git clone https://github.com/aamarin/wfctl.git
cd wfctl
uv run pytest -q
```

Without uv, run `pip install -e ".[dev]"` and then `pytest`. See [AGENTS.md](AGENTS.md) for session state, worktrees, the import check against the Context Map, and release mechanics.

## Contributing

Issues and PRs are welcome. For significant changes, open an issue first.

## License

wfctl is MIT licensed. See [LICENSE](LICENSE).
