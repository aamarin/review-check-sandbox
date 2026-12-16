# wfctl domain model

State: accepted
Contexts: evidence-and-derivation, architecture-records, design-method, install-and-drift, session-continuity, attention, worktree-guard
Outside parties: workmux, trackers, spec-kit, agent-host, consumer-repo, upstream-projects
Person who knows the domain: Andre Marin
Accepted: 2026-10-25, for #649. The user accepted the six bounded contexts and the outside parties as names that records and branches can use. The items under "Recommendation" aren't accepted, and each one becomes its own follow-up work.
Amended: 2026-11-01, for #544. When the contexts were checked against the code, one capability had no context, so the user accepted the worktree guard as a seventh context. The user also agreed that the event log belongs to Evidence and derivation, and on 2026-11-02 named the package each context moves into. Also on 2026-11-02, the page gained the Shared packages table, which names the two packages any context may import, and the Record row in the vocabulary now says what a context's package may not export. The import check reads both. On 2026-11-16, for #766, the user agreed that the approval mode belongs to Evidence and derivation, since the gates it decides on belong there. On 2026-11-29, for #745, the page moved to the shorter domain model template and gained a drawing of the Context Map laid out by stability. On 2026-12-15, for #1207, the vocabulary gained the Delivery term.
Last checked against the code: 2026-11-29, 6e8b1f60, for the imports between contexts. The rest was last checked on 2026-11-01, b82fec7.
Records this model draws on: `a-rule-is-expressed-as-a-check`, `install-modes`, `knowledge-placement`, `layer-model`, `no-hardcoded-agent`, `pattern-selection-routes-by-language`, `pipeline-state-is-one-payload`, `required-sections-are-wfctls`, `session-identity-from-named-agent`, `session-state-is-re-derived`, `supervisory-screen-owns-grouping`, `vendor-upstream-skills`, `wfctl-runs-the-verification`

## Domain vision statement

The vision statement and each capability's classification are in
[vision.md](vision.md), so this page doesn't repeat them. This page lists the
bounded contexts those capabilities belong to. That gives each architecture
record a stable name for what it governs.

## Decision frame

Business outcome: when an agent starts work on wfctl, it sees the architecture
records that apply to its change, and each record names what it governs.

Decision this round supports: which bounded contexts wfctl has, and how a record
names the context or boundary it governs.

In scope: wfctl's own contexts, the parties outside wfctl, a context map, and
where each of the 13 accepted records belongs.

Out of scope: the 41 proposed records, the 31 level-3 records under `design/`,
the record format, the `arch context` command, and the
`software-design-decisions` skill. The proposed records are left as proposed on
purpose. Each of these items changes in follow-up work once this model is
reviewed.

Constraints: contexts follow language, rules, ownership, and rate of change, not
modules. Andre rejected a module list as the scope because it skips the modeling
work instead of doing it.

## Evidence

One numbered entry per claim, so later sections can point back to it as E1, E2.

1. A feature is a piece of work or functionality, usually tied to an issue. An issue can be split into sub-issues, so features and issues aren't one-to-one. — `stated`, from Andre, 2026-09-29. Contradicts: none.
2. `wfctl doctor` reports that two spec directories claim issue 11. It also reports that issues 17 and 24 are each claimed by one directory and by a row in another feature's Issue Grouping Map. — `observed`, from `wfctl doctor`, 2026-09-29. Contradicts: none.
3. When the restart hook clears the pane, "the session" means the agent conversation. — `stated`, from Andre, 2026-09-29. Contradicts: none.
4. Work is done when it meets the agreed completion criteria, its tests are written and passing, and it's ready for review. A workflow step being done means something else. An issue is closed when its PR merges or it's superseded, and that isn't called done. — `stated`, from Andre, 2026-09-29. Contradicts: none.
5. Printing all 13 accepted records at the start of a session is noise. The user wants the records for the boundaries the branch changes, and a branch can change several. — `stated`, from Andre, 2026-09-29. Contradicts: none.
6. The design method skills wrap Spec Kit. The brainstorm runs before Spec Kit's steps, and a review runs before the spec is finalized. As a result, the spec that reaches implementation is more detailed. Spec Kit stays mostly unchanged, while the skills around it keep changing. — `stated`, from Andre, 2026-09-29. Contradicts: none.
7. Session continuity depends on workmux lifecycle hooks to create a branch and to remove worktrees and stale specs. — `stated`, from Andre, 2026-09-29. Contradicts: none.
8. workmux may add a sidebar that could replace wfctl's dashboard. No design for it exists yet. — `stated`, from Andre, 2026-09-29. Contradicts: none.
9. The workmux `post_create` hook runs `wfctl install-skills` in a new worktree. — `observed`, from `.workmux.yaml`, `post_create`. Contradicts: none.
10. Of the 13 accepted records, 8 govern a boundary between wfctl and an outside party, 2 govern a boundary between two of wfctl's own contexts, 1 governs a single context, and 2 apply to the whole repository. — `inferred`, from the placement list on this page. Contradicts: none.
11. Pattern selection is meant to be language agnostic. It recognizes common problems that software development already has a documented pattern for. The Python catalog is one reference for it, not the goal. — `stated`, from Andre, 2026-09-29. Contradicts: none since #416, which replaced `python-pattern-selection` with `pattern-selection`, a skill whose route table reaches references for Python, TypeScript, and C++. The record `pattern-selection-routes-by-language` covers it.
12. The C++ design book is Iglberger's *C++ Software Design*. The level-3 record template cites it, and the level-4 skill's C++ reference names it as further reading. The level-4 skill's Python reference cites Ayeva and Kasampalis, *Mastering Python Design Patterns*. — `observed`, from `software-design-decisions/design-record-template.md` and `pattern-selection/references/cpp.md` and `python.md`. Contradicts: none.
13. The large modules have long comments that explain what the code does, which is a code smell. Currently, only an agent can maintain the code. It should be restructured so it's readable without those comments and its interacting pieces are modular. — `stated`, from Andre, 2026-09-29. Contradicts: none.
14. `cli.py` has 7,420 of wfctl's 17,804 lines. The next largest are `_evidence.py` at 1,514, `_pipeline.py` at 1,120, and `_arch.py` at 983. — `observed`, from `wc -l wfctl/*.py` at 63345fe. Contradicts: none.
15. The user asked whether the six contexts leave out automated architecture checks, such as fitness functions that find violations or drift. — `stated`, from Andre, 2026-09-29. Contradicts: none.
16. The references already cite fitness functions from *Building Evolutionary Architectures*, and name `a-rule-is-expressed-as-a-check` as wfctl's version of that claim. No record in wfctl declares a fitness function that checks it. — `observed`, from `docs/references/README.md`, "Keeping an architecture true while it changes". Contradicts: none.
17. The six bounded contexts hold, and the user can't name a missing one. — `stated`, from Andre, 2026-09-29. Contradicts: none.
18. `cli.py` has 8,983 of wfctl's 27,203 lines. The next largest are `_evidence.py` at 2,092, `_review.py` at 1,527, `_pipeline.py` at 1,303, and `_paths.py` at 1,179. — `observed`, from `wc -l wfctl/*.py` at b82fec7. Contradicts: none.
19. The cross-worktree guard (`_guard.py` and `_hook.py`) decides whether a shell command may change another worktree. Its rules sort commands into ones that only read and ones that write. None of the six contexts uses those terms. — `observed`, from the `_guard.py` module docstring, b82fec7. Contradicts: E17.
20. The status code reads three session facts through `_session.py`: the blocks an agent reported, the approval mode, and whether a session is open. As a result, Evidence and derivation imports from Session continuity, which is the reverse of R6. — `observed`, from function-local imports of `_session` in `_pipeline.py`, `_contract.py`, `_tracker.py`, and `_review_notes.py`, b82fec7. Contradicts: R6.
21. `_paths.py` holds four kinds of lookup: the repo, branch, and trunk; the arch root and which records a branch changed; the spec folder for a feature, including the Issue Grouping Map; and the state dir. — `observed`, from the top-level functions in `_paths.py`, b82fec7. Contradicts: none.
22. The guard is its own context. The event log records things that happened, so it belongs to Evidence and derivation. Session continuity keeps only the handoff. — `stated`, from Andre, 2026-11-01. Contradicts: E17, E20.
23. Since 2026-09-29, Evidence and derivation's modules have had 148 commits, Session continuity's 34, the worktree guard's 32, `core`'s 24, Architecture records' 16, Install and drift's 10, and `tracker`'s 4. All 24 of `core`'s commits went to `_paths.py`. Design method's skills, under `wfctl/agents/skills/`, have had 76. — `observed`, from `git log --follow --no-merges` on each context's modules at 6e8b1f60. Contradicts: none.
24. `core` and `tracker` import each other. `_paths.py` imports `_tracker` inside four functions, and `_tracker.py` imports `_io`, `_manifest`, and `_paths`. — `observed`, from the import check's graph at 6e8b1f60. Contradicts: none.

Labels: `observed`, `stated`, `inferred`, `open`. A decided claim links to its
record instead of carrying a label.

## Scenarios

One numbered entry per scenario, so later sections can point back to it as S1, S2.

1. **An agent wants to start work on the restart hook with the decisions that apply to it.** They start a session. The rules that apply: the branch names an issue, and the session shows the records for the boundaries the branch changes. The result is that the session starts and shows the records that apply.
   - If the branch lists no contexts, every accepted record prints no matter what the branch changes, and the agent has to judge which ones are relevant.
   - Evidence: E5.
2. **A developer wants a new branch that's ready to work in.** They create a worktree, then start a session. The rules that apply: workmux creates the worktree, its `post_create` hook installs the skills, and the branch name includes the issue. The result is that the worktree exists with the skills installed, and the session starts.
   - If no agent is set in the environment, the worktree gets `.agents/` but no `.claude/`, and the hook still exits 0.
   - Evidence: E7, E9.
3. **An agent wants a finished spec to count as done.** They write the artifact, then verify. The rules that apply: a step is done when its artifact is on disk in the expected shape, and the agent never certifies its own work as complete. The result is that the step shows as done, and wfctl records a verification verdict against the tree it ran on.
   - If a write is truncated, it leaves a file that exists but doesn't have a spec's content.
   - Evidence: E4.

### Behavior

Question answered: where does a piece of work get its meaning as it moves from a branch to a verdict?

```mermaid
flowchart LR
    W["Worktree created"] --> S["Session starts"]
    S --> D["Design passes run"]
    D --> P["Spec Kit steps write artifacts"]
    P --> E["Status derived from artifacts"]
    E --> V["Verdict recorded"]
    V --> R["Ready for review"]
```

What it shows: three outside parties act along one line; workmux at the start, Spec Kit in the middle, and the consumer repo at the verdict. wfctl derives the status in between.

## Ubiquitous Language

One entry per term, alphabetical.

- **Another worktree** (Worktree guard): a worktree other than the one the agent's session runs in. The guard refuses a command there unless it only reads. For example, `cat ../432-start-session-loads-issue-context/AGENTS.md` is allowed, and `sed -i` on the same file is refused. Not to be confused with the spec store, which the guard lets every worktree commit to. Evidence: E19.
- **Attention** (Attention): a worktree needs a person, and the reason why. For example, a pipeline blocked on a manual step. Not to be confused with activity, since a busy agent isn't asking for anything. Evidence: `supervisory-screen-owns-grouping`.
- **Closed** (outside wfctl, at the tracker): the PR merged, or the issue was superseded. Only a person decides to close it. For example, issue 541 closes when its PR merges. Not to be confused with done. Evidence: E4.
- **Delivery** (Evidence and derivation): a piece of work on an issue that the maintainer authorized, with its own budget of review rounds. An issue can have several, one after another. For example, #1079 shipped its research as delivery 1 and its next part as delivery 2. Not to be confused with a branch, since a delivery keeps its rounds when its branch is renamed, or with `delivery.md`, which plans an epic's issues. `wfctl measure` uses "delivery" for the work on one branch. Evidence: `delivery-rounds-limit-agent-sign-off`.
- **Done (step)** (Evidence and derivation): a workflow step has its evidence on disk in the expected shape. For example, `specify` shows as done once `spec.md` has its required sections. Not to be confused with verified. Evidence: E4.
- **Done (work)** (Evidence and derivation): the agreed criteria are met, the tests pass, and the work is ready for review. For example, a branch with its checks passing and a PR open. Not to be confused with closed. Evidence: E4.
- **Drift** (Install and drift): the installed skills differ from the bundle the running wfctl ships. For example, `doctor` reporting that a skill is behind. Not to be confused with architectural drift, where the code moves away from a record. That's a failing fitness function, so "drift" has two meanings. Evidence: `doctor`, E15.
- **Event log** (Evidence and derivation): the things that happened on a branch, one line per event, such as a session starting, a push, or a block an agent reported. For example, `wfctl end` appends a stop event. Not to be confused with the handoff, which is prose a person or agent writes for the next session. Evidence: E20, E22.
- **Feature** (Evidence and derivation): a unit of work. The issue, the branch, and the spec directory are three ways to refer to it. For example, 541 is an issue, `541-bounded-contexts` is its branch, and its spec directory has the same name. Not to be confused with the issue alone, since one feature can group several issues. Evidence: E1, E2.
- **Fitness function** (Architecture records): a check that objectively tests whether the code still follows one record. It relates to a record the way a unit test relates to a function (Ford, Parsons, Kua, and Sadalage, *Building Evolutionary Architectures*, ch. 2). For example, an import contract that fails when session code imports an evidence module's internals. Not to be confused with the verify command, which checks the change rather than a record. Evidence: `a-rule-is-expressed-as-a-check`, `docs/references/README.md`.
- **Handoff** (Session continuity): the prose a session leaves for the next one. It's the one thing wfctl can't derive. For example, the Next Session TODO in the session summary. Not to be confused with session state that wfctl can recompute. Evidence: `session-state-is-re-derived`.
- **Pattern** (Design method): a documented solution to a common problem, recognized at level 4 once the boundary above it is settled. It's language agnostic, and a catalog for one language is one reference for it. For example, using a callable instead of writing a Strategy hierarchy. Not to be confused with "Python pattern", since the Python catalog is one reference. Evidence: E11, E12.
- **Record** (Architecture records): one durable architecture decision, with a status of proposed, accepted, superseded, rejected, or retired. For example, `install-modes`. Not to be confused with a design write-up, which belongs to one feature. "Record" on its own means this, a lasting decision at level 2 or level 3. Anything Evidence and derivation keeps about one branch always has a qualifier, such as review run, verdict, or completion record. No context's package outside `arch` exports a bare `Record`, `record`, `records`, or `load_record`. A person's "doesn't apply" answer is a decision about one branch, so it belongs to Evidence and derivation and isn't a record. Evidence: `knowledge-placement`, `contexts-are-packages`.
- **Session** (Session continuity): an agent conversation. wfctl records the ID its caller supplies. For example, the restart hook clears the pane, and a new session continues from the handoff. Not to be confused with the tmux pane or the workmux worktree. Evidence: E3.
- **Step** (Evidence and derivation): one stage of the pipeline, in one of four states: done, in progress, pending, or skipped. For example, `plan` is in progress. Not to be confused with a glyph, since the renderer chooses the glyph. Evidence: `pipeline-state-is-one-payload`.
- **Verdict** (Evidence and derivation): the recorded result of running the repo's verification command, along with the tree it ran against. For example, a passing run against a named commit. Not to be confused with an agent's statement that it finished. Evidence: `wfctl-runs-the-verification`.

## Subdomains

none — the classification is the table in [vision.md](vision.md), with one row per capability, and this page doesn't repeat it.

## Bounded Contexts

| Context | Package | Purpose | Owned language and facts | Includes | Excludes | Owner |
| --- | --- | --- | --- | --- | --- | --- |
| Evidence and derivation | `evidence` | Determine what has happened, based on what the durable artifacts prove. | Feature, step, done, verdict, the status payload, the event log, the approval mode | Status and gate derivation, `verify` with its verdict, the review records, the checks a PR must pass before it opens or merges, where specs are stored, the event log, and the approval mode | Running the steps, and deciding that a change is finished | wfctl |
| Architecture records | `arch` | Keep decisions as obligations that later work is checked against. | Record, status, what a record governs | The records, `arch context`, `arch none`, and where each record belongs | Deciding whether to accept a record, which a person does | wfctl |
| Design method | `design` | Make the spec that reaches implementation more detailed and better thought through. | Design level, domain model, refactor pass | The skills for brainstorm, the four design levels, domain modeling, decompose, and the refactor pass | The Spec Kit steps, which it wraps without forking | wfctl |
| Install and drift | `install` | Install wfctl's skills and config into a project, and report when they fall out of date. | Layer, mirror, seed, manifest, drift | `install-skills`, `doctor`, the manifest | What the skills say, which belongs to the design method | wfctl |
| Session continuity | `session` | Carry work from one agent session to the next. This is the one part wfctl can't derive. | Session, handoff, restart | `/start-session`, `/end-session`, the restart hook, the check that a session's issue is open, and saving specs before a worktree is removed | Where the pipeline stands, the event log, and the approval mode. It reads all three from evidence and derivation. | wfctl |
| Attention | `attention` | Show which worktree needs a person, and why. | Attention group, silent agent | The supervisory grouping and the dashboard that shows it | Deciding anything, since it only shows what the other contexts derive | wfctl |
| Worktree guard | `guard` | Keep each agent's changes inside its own worktree. | Another worktree, a command that reads, a command that writes | The hook that runs before every shell command, and the rules that sort commands | The checks a PR must pass, and the review and record evidence those checks read. The guard runs those checks, but they belong to evidence and derivation. | wfctl |

### Shared packages

Two packages belong to no context. Any context may import them, but neither may
import a context, because then every context would depend on that one.

| Package | Pattern | Holds |
| --- | --- | --- |
| `core` | Shared Kernel | The repo, branch, and trunk lookups, atomic writes, and the manifest every context reads |
| `tracker` | Anticorruption Layer | The translation between wfctl's issue and change verbs and each tracker's own commands |

Six parties outside wfctl each use their own language:

1. workmux, which manages the worktree lifecycle
2. the trackers (GitHub, Jira, Gerrit)
3. Spec Kit
4. the agent host
5. the consumer repository
6. the upstream projects that skills are derived from

### Context Map

Question answered: where do meaning, authority and translation change?

```mermaid
flowchart LR
    SK["Spec Kit (outside)"]
    WM["workmux (outside)"]
    HOST["Agent host (outside)"]
    REPO["Consumer repo (outside)"]
    TR["Trackers (outside)"]
    UP["Upstream projects (outside)"]
    DM["Design method"]
    AR["Architecture records"]
    EV["Evidence and derivation"]
    IN["Install and drift"]
    SC["Session continuity"]
    AT["Attention"]
    WG["Worktree guard"]

    SK -->|"steps and templates"| EV
    DM -->|"design.md, reviews around its steps"| SK
    DM -->|"proposes records"| AR
    AR -->|"obligations"| EV
    DM -->|"skill source"| IN
    EV -->|"status payload"| SC
    EV -->|"status payload"| AT
    WM -->|"lifecycle hooks"| SC
    WM -->|"post_create"| IN
    WM -->|"agent state"| AT
    HOST -->|"session id"| SC
    REPO -->|"verify command"| EV
    IN -->|"writes files"| REPO
    TR -->|"issue and pull request state"| AT
    UP -->|"derived skills and scripts"| DM
    HOST -->|"each shell command, before it runs"| WG
    WM -->|"the worktrees git knows about"| WG
    EV -->|"the checks a PR must pass"| WG
```

The import check reads this drawing. An arrow between two of wfctl's contexts
lets the context at its head import the context at its tail, so each arrow runs
from the context that is imported to the context that imports it.

#### Which way the imports point

The drawing below shows the contexts laid out by how often their code changes,
with one arrow for each import the code has today. Contexts that rarely change
are above the dotted line, and contexts that change often are below it. Each
arrow runs from the context that imports to the context it imports, which is
the reverse of the drawing above. So a sound arrow points up, or stays inside
its band. An arrow from a context above the line to one below it would be red,
because a change to the context that changes often could then break the one
that rarely does.

![No context that rarely changes imports one that changes often, so no arrow is red](../drawings/wfctl-context-map-stability.svg)

What it shows:

1. No arrow is red. Every import between contexts points up the page or stays
   inside its band.
2. Every import between contexts matches an arrow in the drawing above, and
   the import check's baseline lists no import that breaks the map. The
   drawing above has three arrows with no import behind them: Design method to
   Architecture records, Design method to Install and drift, and Evidence and
   derivation to Attention. Design method is made of skills rather than Python,
   and Attention has no package yet, so neither one has imports to draw. Both
   have dashed boxes.
3. The two shared packages import each other (E24). The import check allows
   it, since the rule says only that a shared package may not import a
   context. However, neither package can change or move without the other.
   This cycle is tracked in #901.
4. `core` sits above the line by its count, but all 24 of its commits went to
   `_paths.py` (E23). Its other three modules haven't changed since 2026-09-29.
   Splitting `_paths.py` is still open (E21).

The counts are commits since 2026-09-29 to each context's modules, following
files that moved into a package, and to `wfctl/agents/skills/` for Design
method. The line falls between 24 commits and 32. The wiring, `cli.py` and
`_entry.py`, imports every context, so the drawing leaves it out.

#### Relationships

One entry per arrow in the Context Map drawing, numbered so other sections can
point back to it as R1, R2.

- **R1: Spec Kit → Evidence and derivation** (Conformist, since Spec Kit is another project and wfctl has no say in its steps): files in the spec directory, translated by wfctl, which pins section names and checks them against the template it ships (`required-sections-are-wfctls`). If upstream renames a heading, a test in wfctl's own suite fails.
- **R2: Design method → Spec Kit** (wfctl adds a layer on top of Spec Kit and doesn't fork it, per `vendor-upstream-skills`): `design.md` goes in before the steps, and reviews run around them, translated by wfctl. If someone edits a derived skill in place, the next upstream pull reverts the edit.
- **R3: Design method → Architecture records** (same owner; skills propose records, and a person accepts them): a proposed record written to the arch root, translated by wfctl. If a person hasn't decided on a proposed record, the branch that wrote it pauses.
- **R4: Architecture records → Evidence and derivation** (same owner): `arch context` shows the accepted records in every session, and the "architecture accepted" fact reads the records this branch changed, translated by wfctl. Only the branch's own records can pause it. A record counts as decided once it's accepted, superseded, rejected, or retired.
- **R5: Design method → Install and drift** (same owner): skill source under `wfctl/agents/`, shipped as package data, translated by wfctl. If a skill is fixed in source, it reaches a repo only when `install-skills` runs there.
- **R6: Evidence and derivation → Session continuity** (same owner, and the payload is the published language): one status payload (`pipeline-state-is-one-payload`), translated by wfctl. wfctl re-derives session state on every read (`session-state-is-re-derived`).
- **R7: Evidence and derivation → Attention** (same owner): the same status payload, translated by wfctl. The screen shows what wfctl derives and doesn't decide anything.
- **R8: workmux → Session continuity** (Conformist): lifecycle hooks for creating branches and removing worktrees, translated by wfctl. If a worktree is made with bare `git worktree add`, it skips the hooks and registers no tmux session, and nothing reports it.
- **R9: workmux → Install and drift** (Conformist): the `post_create` hook running `install-skills`, translated by wfctl. The hook exits 0 even when it installs less than intended.
- **R10: workmux → Attention** (Conformist): agent state reported through hooks, translated by wfctl. An interrupted agent fires no hook, so it can show as working for days.
- **R11: Agent host → Session continuity** (Conformist): an opaque session ID (`session-identity-from-named-agent`), translated by wfctl, which maps the agent named in `WFCTL_AGENT` to the variable its host exports and records the ID as given. wfctl refuses a conversation that presents a different ID. If `WFCTL_SESSION_ID` is unset and wfctl has no variable for the agent, the holder shows as `unknown`, and the gates work as they did before session IDs existed.
- **R12: Consumer repo → Evidence and derivation** (Customer-supplier; the repo supplies the command, and wfctl records the verdict): a declared verification command, translated by wfctl. If no command is declared, wfctl reports the change as unverified.
- **R13: Install and drift → Consumer repo** (wfctl owns either a whole file or one entry in a file the repo owns, per `install-modes`): the manifest and three install modes, translated by wfctl. Overwriting a repo's own file loses its work, so wfctl backs up what it overwrites.
- **R14: Trackers → Attention** (Conformist): the tracker verbs, translated by wfctl. The screen has no facts about a PR until the tracker responds.
- **R15: Upstream projects → Design method** (Conformist; wfctl layers its changes over what it takes and doesn't fork, per `vendor-upstream-skills`): derived skills, plus the shell scripts and templates the Spec Kit runtime is built from, each with attribution, translated by wfctl. If someone edits a derived file in place, the next upstream pull reverts the edit, and no conflict shows up.
- **R16: Agent host → Worktree guard** (Conformist): a managed hook that runs before every shell command, translated by wfctl, which reads the command text from the host's hook payload. The guard sees the command as text. A relative path that leads out of the worktree contains no worktree root, so the guard can't tell it apart from a path inside the worktree.
- **R17: workmux → Worktree guard** (Conformist): the worktree list git reports, for the worktrees workmux created, translated by wfctl. The guard doesn't protect a worktree that git doesn't know about.
- **R18: Evidence and derivation → Worktree guard** (same owner): the guard calls the review and record checks before `gh pr create` or `gh pr merge` runs, translated by wfctl. If a check can't reach an answer, for example because a `gh` call timed out, the guard refuses the command with an error instead of allowing it.

## Invariants and Aggregates

none — this round stayed at the strategic level, so it didn't do tactical design.

## Where the accepted records land

Andre reviewed the six contexts on 2026-09-29 and confirmed they hold. Each placement below is this model's reading of the record. No record was changed to fit it.

- `pipeline-state-is-one-payload` governs Evidence and derivation, toward Session continuity and Attention. Every view reads the same payload.
- `session-state-is-re-derived` governs Session continuity and Evidence and derivation. Session continuity reads its state from evidence and derivation, and keeps only the handoff.
- `pattern-selection-routes-by-language` governs inside Design method, between level 3 and level 4. It replaced `level-4-owns-pattern-selection` in #416 and keeps that record's rule that level 4 handles pattern selection, now in every language. Three skills have to follow it: `architecture-design` excludes "local pattern selection" by name, `software-design-decisions` leaves out a choice with no credible alternative, and `pattern-selection` is the skill it governs. Several parts of one context share this rule, so it needs a record even though it crosses no context boundary.
- `install-modes` governs Install and drift and the consumer repo. It decides whether wfctl or the repo owns a file.
- `layer-model` governs Install and drift and the consumer repo. It separates source from generated output.
- `no-hardcoded-agent` governs Install and drift and workmux. Committed hook config is shared across developers.
- `required-sections-are-wfctls` governs Evidence and derivation and Spec Kit. wfctl pins section names that upstream could rename.
- `wfctl-runs-the-verification` governs Evidence and derivation and the consumer repo. The repo declares the command, and wfctl records the verdict.
- `session-identity-from-named-agent` governs Session continuity and the agent host. The host supplies the ID, and wfctl knows which variable carries it.
- `supervisory-screen-owns-grouping` governs Attention, workmux, and the trackers. wfctl groups the worktrees, and the others supply facts.
- `vendor-upstream-skills` governs Design method and the upstream projects. It requires attribution and layering, not forking.
- `a-rule-is-expressed-as-a-check` governs the whole repository. It applies to every rule wfctl ships, whatever context the rule belongs to, and it's written as a repo-wide claim.
- `knowledge-placement` governs the whole repository. It covers where anyone writing in this repository puts a fact, and no context in wfctl reads or enforces it. The code cites it only to explain where a comment goes.

Proposed records are left as proposed on purpose, so they aren't placed here.

## Implementation feedback

- S2: `.workmux.yaml` runs `install-skills` from `post_create`, and passes `--agent` only when `WFCTL_AGENT` is set. This shows R9 holds. When no agent is set, the hook fails silently on that edge. Status: consistent.
- E1: `wfctl doctor` reports features that claim the same issue. This shows the code already runs into features with several issues, and works around them with a grouping map. The language says a feature is a unit of work, and the issue is only one way to refer to it. Status: open.
- E10: the placement list above shows most records govern a boundary with an outside party. If records could name only wfctl's own contexts, 8 of the 13 would have nothing to name. Status: open.
- E19: `_guard.py` and `_hook.py` at b82fec7 show the guard had no context. The user added Worktree guard as the seventh. Status: consistent.
- E20: the status code imported `_session` for the event log's facts until #766. Checked against #766's code on 2026-11-16, the status code reads them from `wfctl.evidence`. The code reversed R6, and the model keeps R6 as drawn and moves the event log into Evidence and derivation. #766 moved the event log's readers and writers and the approval mode into the `evidence` package, so the status code no longer imports session continuity. Status: consistent.
- E21: `_paths.py` at b82fec7 serves three contexts and a shared core. It splits along those lines, so no context uses it to reach into another context's lookups. Status: open until #544's moves.
- E19, E20: where the review, spec storage, and tracker modules sit shows the review records and PR checks belong to Evidence and derivation. Spec storage does too, because the status code checks whether specs were stored. Saving specs before a worktree is removed belongs to Session continuity. The tracker dispatch is a translation layer for an outside party. Several contexts share it, and it isn't a context. Status: consistent.
- E23, E24: the imports between contexts at 6e8b1f60, drawn by stability under the Context Map, show no import from a context that rarely changes to one that changes often. The two shared packages import each other, which #901 tracks. Status: consistent, apart from #901.

## Recommendation: how a record declares what it governs

This is a recommendation, not a change. Each item becomes its own follow-up work
once the user has reviewed the contexts.

1. A record gets a `governs` field that lists every context or outside party it applies to. One name means the record sits inside one context. Two or more mean it governs a boundary, and `repository` means the whole repository. A record can name an outside party, since 8 of the 13 accepted records need one. It can also apply to more than two parties, as `supervisory-screen-owns-grouping` and `pipeline-state-is-one-payload` do. The names come from this page's Bounded Contexts table and its list of parties outside wfctl. `wfctl check` reports a name on neither list as a finding, in line with `a-rule-is-expressed-as-a-check`.
2. A branch lists the contexts it changes, in the same place where it already says whether a boundary moves. `arch context` first prints the records whose `governs` field names one of those contexts, and shows the rest as a count. If the branch has no list, `arch context` prints everything, as it does today. We considered mapping changed paths to contexts. We didn't recommend it while the modules overlap contexts, because it's a module list under another name. Once item 6 gives each context its own package, the package a change modifies identifies its context. Then wfctl can derive the list instead of the branch writing it.
3. The level-3 bar changes from "credible alternatives were weighed" to "a second module has to follow the choice". When only one module needs to know about a choice, its reasoning goes in that module's docstring, and it doesn't get a record. A level-3 record names the context it's in.
4. A level-2 record governs a boundary, or one context when several parts inside it have to follow the rule. `level-4-owns-pattern-selection` was the example among the 13, and `pattern-selection-routes-by-language` replaced it in #416. Both govern the design method alone, and the three skills named in their placement follow them. A record that can name neither is reported as a finding, instead of quietly getting a different scope.
5. A record can also govern the whole repository, when it applies to anyone writing in it rather than to one context. `knowledge-placement` and `a-rule-is-expressed-as-a-check` are the two examples. `arch context` prints a repository-wide record in every session.
6. Each context gets its own package in the code, and a check enforces the Context Map's relationships as import contracts. Currently, `arch context` prints a record and the brainstorm gate requires a decision on the boundary, but nothing checks afterward that the code follows it. With one package per context, a module in one context that imports another context's internals is visible in the code. That makes it a check, as `a-rule-is-expressed-as-a-check` requires. The restructure also addresses E13 and E14. Much of what the long comments explain is how the pieces depend on each other, and a package boundary makes that explicit.
7. A record can name the fitness function that checks it. wfctl runs that function the way it runs the verification command, and reads its verdict as evidence. This adds no context. Declaring the check belongs to Architecture records, and running it and recording the verdict belong to Evidence and derivation. That makes it a new mechanism on R4. The import contracts in item 6 are the first fitness functions wfctl's own code would have.

The follow-up issues for the record format, `arch context`, and the
`software-design-decisions` skill aren't filed yet. Whether the pipeline should
require a context map is tracked in #543, and the restructure in item 6 is
tracked in #544.

## Decisions

none — this round accepted no record. The 13 accepted records are placed above and aren't repeated here.

## Open questions

1. Does a workmux sidebar replace the dashboard, and if so, does Attention shrink or go away? It matters because it changes what wfctl owns in the Attention context. Andre can answer it, and a design of the sidebar, or a trial of it, would settle it.
2. Where does a branch list the contexts it changes? It matters because `arch context` can't use `governs` without that list. Answered by `domain-page-names-contexts`: a branch lists them in one `Contexts` line in `design.md`.
3. Which of a feature's issues claims the spec directory when the feature groups several issues? It matters because the `doctor` reports in E2 show that the code and the language disagree. Andre can answer it, and settling the language, then adding a check, would settle it.
4. The record and the skill say "Python pattern selection", while the goal is language agnostic. It matters because the term has two meanings, and an agent working in another language gets no pattern guidance. Answered by `pattern-selection-routes-by-language`: one `pattern-selection` skill serves every language, with a reference for each language that has one.
5. Should one of the two meanings of "drift" get a new name? It matters because once fitness functions report architectural drift, `doctor`'s drift and a failing fitness function would share a word with different meanings. Andre can answer it, and a fitness function shipped under item 7 would settle it.

## What reopens this model

- workmux ships a sidebar that replaces wfctl's dashboard.
- Spec Kit changes its steps or template headings, which would make R1's upstream unstable.
- A branch changes a capability that has no context on this page.
- A record doesn't fit any boundary on the map.
- `resume`, or another command, keeps a position it didn't derive, which would move it out of the evidence and derivation context.
- An arrow in the stability drawing turns red, or the line between the bands moves past a context.
