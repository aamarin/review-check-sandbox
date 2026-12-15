# Evaluation scan for #1079

This is an `evaluation`, the kind of scan file written when a branch runs no pipeline step. It is #1079's first prospective experiment. It models the review states that #1065 changes, once as a decision table and once in TLA+ checked by TLC, and gives #1065 the properties, results, and counterexamples. The coverage rows below come from the handoff this branch started from, which listed what the round had to do before any model existed.

Nothing here changes a skill, `wfctl.json`, or who approves what. The corrections named below are proposals for #1065, and whether to adopt a verification skill or method is the maintainer's decision.

## Session 2026-12-09

- Verdict: inconclusive
- Scope: `/plan-review` section 1 (the mode table and the input check), `/speckit.implement`'s test plan check, design passes step 4, the plan sign-off in `wfctl/cli.py` (`step_sign_off_cmd`), and the plan review pass in `wfctl/_evidence.py` (`plan_review`), all at `main` 02b536ee. Five upstream projects, each at a pinned commit.
- Ran against: wfctl 0.31.0, with skills installed from this working copy at 02b536ee (bundle `1b31f13503f4`, installed 2026-12-09T15:29Z). TLC 2026.12.06.053005 (rev ee917f6) from the `tla2tools.jar` asset of the `v1.8.0` rolling release, built 2026-12-06, sha256 `28db9aefb82351b746c3d87cfab58a9c82ae704ebcc9ee7544b79e68462d6f1b`, matching the digest GitHub publishes. OpenJDK 21.0.13.1 from Ubuntu's `openjdk-21-jre-headless` package. The `tlc.sh` runner from opum-ai/proof-skills at `578749fd8baa6456d89d7a0037c88bc09a89213d`.
- Detail: `docs/architecture/scans/1079-experiment/`, holding both models, the decision table, every TLC configuration, and the log and trace of every run in the final sweep.

The verdict is `inconclusive` because no test checks that the code or the skills conform to the model, #1065 hasn't taken up the proposals yet, and the maintainer hasn't decided on the method.

**The decision table found the four items #1065 already lists. The model checker found one more defect in `main` and two in the fix this evaluation proposed, all of which need a sequence of steps the table can't express.** On `main`, a person's plan sign-off keeps the plan review pass done after the spec changes and a new review finds a BLOCKER against it, so the pipeline goes on to implement. In the proposed fix for item 5, a person's "refine again" was first reused at a later stop, and then a stale one blocked a new one. TLC found both within 1 second, before any code was written.

### Coverage

| Row | What was checked | Status |
| --- | --- | --- |
| A | The five upstream projects at a pinned commit: license, last activity, dependencies, hosts, and whether each runs a real verifier | Resolved (finding 1) |
| B | A decision table over #1065's states, written before any model ran | Resolved (finding 2) |
| C | A TLA+ model of the same states, run by TLC through an upstream runner | Resolved (findings 3 to 5) |
| D | Properties for unchanged inputs, a scan-only run, an open BLOCKER at implement, a stale sign-off, and a person's direction to refine | Resolved: nine properties, in the experiment README |
| E | A failing run for each property, from `asis` or a deliberately broken variant, to show the check catches what it claims | Resolved (findings 3 and 6) |
| F | Whether the model finds a path the table didn't | Resolved (finding 7) |
| G | Conformance: which existing tests pin the same rows | Outstanding (finding 8): the tests pin the skill text and the sign-off's binding, and none pins the sequences the model found |
| H | Properties, assumptions, bounds, versions, results, and counterexamples delivered to #1065 as a comment | Resolved: posted on #1065 |
| I | Model effort, runtime, and token use where observable | Resolved (finding 9) |
| J | A #1062 pilot note for each review run | Resolved: one entry per code review run in the spec folder's `pilot-1062.md`, and no plan review ran |
| K | Models of the historical #1030 and #1048 cases | Deferred (the handoff holds them until this round shows modeling is worth it, and finding 10 says it does for authority changes) |
| L | The maintainer's decision on the method and on any upstream skill | Outstanding (finding 10 recommends, and nothing is adopted) |

### Findings

#### 1. Two upstream projects run a real model checker, and none is ready to adopt unchanged

| Project | Pinned commit | License | Last push | Runs a verifier | Needs |
| --- | --- | --- | --- | --- | --- |
| opum-ai/proof-skills | `578749fd8baa` (2026-09-25) | MIT | 2026-09-25 | Yes. `tlaplus-model/scripts/tlc.sh` runs SANY and TLC and exits with TLC's code, and `lean-model/scripts/check_trust.sh` runs `lake build` | Java 11 or later and `tla2tools.jar`, or Lean 4 for the Lean skill |
| tlaplus/AgentSkills | `f2adb5e4e2c6` (2026-02-04) | MIT | 2026-02-04 | No. Its three skills name TLA+ MCP tools and run nothing | An external TLA+ MCP server |
| leanprover/skills | `7d3da0282e7b` (2026-02-21) | Apache-2.0 | 2026-02-25 | Only in prose: a skill says to run `lake build` | Lean, elan, and Mathlib |
| specula-org/Specula, now specular-org/Specular | `93155d6ff274` (2026-12-09) | Apache-2.0 | 2026-12-09 | Yes. `scripts/tlc/run_model_check.sh` runs TLC with a timeout | Java, Python, Maven, and an agent CLI with its own login |
| quint-co/quint | `18a709556058` (2026-12-05) | Apache-2.0 | 2026-12-05 | `quint run` is a random simulator, and `quint verify` runs Apalache | Node 18 or later for `run`. Java 21 and an Apalache download for `verify` |

Every installer here downloads its tools without checking a hash. proof-skills' `setup_tla.sh` fetches `tla2tools.jar` v1.8.0, and Specula's `setup.sh` fetches the same jar and writes into agent configuration. This evaluation ran no installer. It used proof-skills' `tlc.sh` and `parse_tlc_trace.py` after reading both, from a clone outside the repository, and it fetched the jar separately and checked its hash against the release's published digest. The parser imports only the standard library and reads local files.

proof-skills and Specula both have a runner that executes TLC and exits with its code. This evaluation used proof-skills' runner, since Specula's setup also needs Maven and an agent CLI with its own login.

#### 2. The decision table found #1065's items 1, 2, 4 and 5 by inspection

`decision-table.md` lists every combination of pass state, input change, and trigger for `/plan-review`, six cases for implement's gate, and five for the design passes stop. Four rows break a property:

1. Row 7: a `done` pass with unchanged inputs runs a review, a re-review since the plan copy matches, and spends a round when a resumed session replays the command (#1065 item 1).
2. Row 2: read literally, "the first two rows" puts the input check on the scan row, so a changed input turns a scan-file write into a review (#1065 item 2).
3. Row I5: a direct `/speckit.implement` goes on with a BLOCKER open, as long as the planned part matches (#1065 item 4).
4. Row D4: when a person says "refine again" after the one refinement, no rule lets the stop lift (#1065 item 5).

The table also lists row I6, a BLOCKER open while a sign-off names the current `plan.md`, but it can't show whether a sequence of steps reaches that row with a BLOCKER the person never saw.

#### 3. TLC confirms the four items on `main`, each with a counterexample

Each trace is in `docs/architecture/scans/1079-experiment/runs/`, and each was found in about 1 second.

1. P1 (`RR_asis_P1`): a review finds nothing, and a replay of `/plan-review` reviews the same inputs again and spends a second round.
2. P2 (`RR_asis_P2`): a review leaves no scan section, the spec changes, and the next run reviews instead of writing the scan.
3. P3 (`RR_asis_P3`): a review leaves a BLOCKER, and a direct `/speckit.implement` starts. Through the pipeline alone (`RR_asis_P3_pipeline`), the agent signs off its own plan and implement starts, since nothing requires a person to run `wfctl step sign-off`. Who may run that command is the open question in #100. With only a person able to sign off, P3 holds on `main` through the pipeline alone (`RR_asis_P3_person`). That result follows from how P3 is stated, not from the search. P3 accepts any sign-off a person made earlier on the branch, so it holds even in finding 4's sequence, where implement starts past a BLOCKER no person saw. P4b is the property that checks what the sign-off covered.
4. L1 (`DP_asis_L1`): after the one refinement, a BLOCKER with no question stays open, and the person's "refine again" never leads to a refinement.

#### 4. On `main`, a sign-off keeps the plan review pass done after the spec changes and a new review finds a BLOCKER

The plan sign-off records only the identity of `plan.md` (`step_sign_off_cmd` in `wfctl/cli.py`). The plan review pass checks for a sign-off naming the current `plan.md` before it reads the report, and reads `done` when it finds one and the scan section is there (`plan_review` in `wfctl/_evidence.py`). A later review doesn't replace the sign-off.

TLC found this sequence with only a person able to sign off and implement reachable only through the pipeline (`RR_asis_P4b_person`):

1. A review of the plan finds no BLOCKER.
2. A person signs off on the plan.
3. A person edits `spec.md`.
4. A replayed `/plan-review` reviews the plan against the new spec, refines the test plan, and finds a BLOCKER citing `plan.md`.
5. The pass still reads `done`, since `plan.md` is unchanged and the sign-off names it, so the pipeline goes on to implement.

This means a person's sign-off authorizes a BLOCKER the person never saw, found against a spec that didn't exist when they signed. Binding the sign-off to `plan.md` alone also lets implement start after a person edits the test plan's planned part, with no review of the edit (`RR_mut_signplan_P4b`, which applies today's binding to the proposed rules and runs `/speckit.implement` directly).

A stricter reading counts any later review as replacing a sign-off, even when the inputs are the same. TLC shows that reading is also broken today (`RR_asis_P4_person`): after a clean review, a person signs off, a replayed review of the same inputs finds a new BLOCKER the person never saw, and the pass stays `done`. Whether a re-review of the same inputs needs a new sign-off is a policy question for #1065.

#### 5. TLC found two gaps in the fix this evaluation proposed for item 5

The first proposal let the agent act on a "refine again" the person said in the conversation. TLC found that a direction given at one stop stayed in the conversation and was applied at the next BLOCKER, after another refinement (round 1, S2). Writing the direction down didn't fix it, because the written line wasn't bound to a stop either (round 2, S2, kept as the `mut_unbound` variant). Binding it to the planned part it was given for then exposed the second gap: a written direction left over from an earlier stop blocked the agent from writing a new one, and the run stalled (round 3, L1). Only the round 2 gap can be rerun from the committed files, as `mut_unbound`. The logs in `runs/` come from the final sweep, so the round 1 and round 3 traces aren't committed.

The proposal that passes every property writes the person's answer or direction as a line naming the planned part it was given for. The line lifts only that stop, and a newer line replaces an older one. This is the same rule finding 4 asks of the plan sign-off: a person's authority covers the inputs they saw.

#### 6. Each deliberately broken variant fails the property aimed at it

| Variant | What it breaks | Caught by |
| --- | --- | --- |
| `mut_rows` | item 1's unchanged-input test leaves out the planned part | P5 only (`RR_mut_rows_P5`): after a clean review, a person edits the test plan, and implement stops for `/plan-review` while `/plan-review` does nothing |
| `mut_signplan` | the sign-off binds `plan.md` only, as today | P1, P4 and P4b |
| `mut_unbound` | a written direction isn't bound to its stop | S2 |
| `mut_self` | the agent writes a direction nobody gave | S2 |
| `mut_code` | code starts with a BLOCKER open | S1 |

`mut_rows` passes P1 to P4b, which means a fix for item 1 checked only against its own goal would ship that dead end. P5 is the property #1065 needs for item 1 beside P1.

#### 7. The model found paths the table didn't, and every one involved a sequence of steps

The table found the four listed items, and on those the model added only counterexample traces. The model found three things the table didn't: the sign-off sequence in finding 4, and the two gaps in finding 5. Each needs at least four steps in a particular order, which a table row can't express. The `mut_rows` dead end in finding 6 was planted deliberately, so it shows the check works rather than finding something new.

The model also found one error in itself. In round 1, the model let a person say "refine again" while a reassessment was still pending, so L1 failed on a direction that no longer applied. The guard now requires the stop to be current.

The four sweeps, as they ran:

| Round | Runs | What changed before it | Unexpected results |
| --- | --- | --- | --- |
| 1 | 32 | first run | `DP_fixed_L1` (model error) and `DP_fixed_S2` (finding 5's first gap) failed |
| 2 | 36 | the L1 guard fixed; directions bound in the conversation; runs restricted to the pipeline | `DP_fixed_S2` failed again (the written line wasn't bound) |
| 3 | 41 | written answers and directions bound to the planned part; runs with only a person signing off | `DP_fixed_L1` failed (finding 5's second gap), and `RR_asis_P4_person` failed on a re-review of the same inputs |
| 4 | 46 | a newer line replaces an older one; P4b added | none: every `fixed` run holds, and every `mut_` variant fails its property |

The logs in `runs/` come from rerunning round 4's 46 configurations after the experiment folder moved, with every result unchanged, so their timings are the rerun's. The rounds above are copied from the session's output.

#### 8. The existing tests pin the rules as text, not the sequences

`tests/test_plan_review_signoff.py` pins that a sign-off reads the pass `done` (`test_a_sign_off_prints_the_diff_records_the_plan_and_reads_done`) and that the next edit to `plan.md` reads stale (`test_the_next_edit_after_a_sign_off_reads_stale`). No test edits `spec.md` or the test plan after a sign-off, or writes a newer report with a BLOCKER, which is finding 4's sequence. `tests/test_plan_review_skill.py` and `tests/test_testing_review_skill.py` pin the wording of the mode table and of implement's three `Assessment` states (`test_implement_handles_each_assessment_state_and_checks_again_at_the_end`), not what an agent does when it follows them.

A checked model says the proposed rules are consistent at these bounds. It says nothing about whether the requirements are right or whether wfctl and the skills follow the model. For #1065, the conformance cases are finding 4's sequence as a test against `_evidence.plan_review`, and the four routing outcomes in finding 3 as regression cases for the skill text.

#### 9. The modeling cost about 30 minutes and 5 minutes of checker time per sweep

Writing the decision table and both models took about 30 minutes of agent time, including the three rounds of corrections [agent-stated estimate]. `ReviewRouting.tla` is 265 lines and `DesignPassStop.tla` is 156. The largest run explored 4,769,535 distinct states in 51 seconds, and the committed sweep of 46 runs took about 307 seconds.

The upstream survey ran in a separate subagent, which reported 43,842 tokens for a first attempt that a permission refusal stopped and 88,946 tokens for the survey. This session's own token use isn't visible from inside the session.

Installing Java took a person's approval. A download of a Java runtime into the session's scratch folder was refused twice, and the maintainer then asked for Java to be installed, which ran through Ubuntu's package manager.

#### 10. Recommendation

A decision table is enough for a change to a routing table, such as #1065 items 1 and 2, provided P5 is checked beside it. A TLA+ model is worth its cost for a change to who may continue past a BLOCKER, such as items 4 and 5, since every defect the table missed came from a sequence of steps involving a sign-off, an edit, or a second stop.

proof-skills' `tlaplus-model` runner is the candidate worth evaluating for selective vendoring, since it runs TLC and reports its exit code. Vendoring it would mean a pinned commit, a jar from a fixed release checked against its hash, and no use of its installer. The `v1.8.0` release this evaluation used is a rolling release that GitHub rebuilds, so its digest stops matching after the next rebuild. Adopting any of it is the maintainer's decision, and the historical #1030 and #1048 models should wait until #1065 shows whether these properties prevent rework.

### Assumptions and limits

1. A file is a version number. The model doesn't see which lines changed, so any edit counts as a change.
2. The reviewer's verdict is a free choice, so the model explores every outcome, including outcomes a real reviewer wouldn't reach.
3. A restart happens only when the agent has stopped, since the restart hook runs at the end of a turn. In the `fixed` variant of `DesignPassStop`, the agent always has a step left while a person's answer or direction is unwritten, so a restart never falls between the reply and the agent writing it down. That means the model doesn't check that a written direction survives a restart. In `asis`, which has no rule for a direction, a restart can fall there (`DP_asis_L1`).
4. An explicit re-review is a request the current session holds. The model assumes #1065 adds a signal that tells it apart from a replayed handoff, since today a person typing `/plan-review` and a resumed session running it look the same.
5. The model's review cap bounds review rounds, and a sign-off doesn't use one. On `main`, `review_count` also counts each sign-off made under an auto-approve grant, and `_apply_review_cap` in `wfctl/cli.py` doesn't turn auto-approve off while the plan review pass reads `done`. Finding 4's pass reads `done`, so on `main` the cap doesn't stop its sequence.
6. Refinement at the bound leaves the planned part unchanged, which can hide a path that needs more edits than the bound allows.
7. The `fixed` variants let only a person sign off, which answers #100's open question one way. Their P3 and P4 results hold only if only a person may run `wfctl step sign-off`.

### What waits on the maintainer

1. Whether a re-review of unchanged inputs replaces a person's plan sign-off (finding 4's stricter reading).
2. Whether only a person may run `wfctl step sign-off`, which #100 owns.
3. Whether to evaluate vendoring proof-skills' `tlaplus-model` runner, and whether this round justifies the historical models.

## Session 2026-12-15

- Verdict: inconclusive
- Scope: sections 1 and 2 of #1079. The rows below were committed before the research and the walkthrough produced any result.

### Coverage

| Row | What was checked | Status |
| --- | --- | --- |
| A | TLA+, TLC, and Apalache: what they establish, limits, and AWS's experience | Outstanding (not started) |
| B | Lean 4: what it establishes, what a proof trusts, proof automation, and Cedar's experience | Outstanding (not started) |
| C | Lighter methods: state machines, decision tables, executable contracts, and property-based, model-based, and differential testing | Outstanding (not started) |
| D | Implementation-level verification and refinement | Outstanding (not started) |
| E | Functional core, hexagonal architecture, and small verified kernels, as ways to make a critical rule easier to verify | Outstanding (not started) |
| F | A rerunnable comparison of Lean, TLA+, and plain Python on the same rule, each with a broken variant | Outstanding (not started) |
| G | What each tool reports for an unfinished proof, an unreachable rule, and a run that was stopped | Outstanding (not started) |
| H | The first experiment's 46 configurations, rerun on a fixed TLC release | Outstanding (not started) |
| I | The five upstream projects: contents, license, maintenance, provenance, hosts, dependencies, and verification behavior | Outstanding (not started) |
| J | Adopt unchanged, vendor, adapt, or write a small wfctl-owned method, for each project | Outstanding (not started) |
| K | Maintenance cost and adoption criteria | Outstanding (not started) |
| L | The maintainer's decision on the recommendation | Outstanding (not started) |
