# Evaluation scan for #1079

This is an `evaluation`, the kind of scan file written when a branch runs no pipeline step. Session 2026-12-09 is #1079's first prospective experiment, and Session 2026-12-15 researches the methods and the upstream skills. The experiment models the review states that #1065 changes, once as a decision table and once in TLA+ checked by TLC, and gives #1065 the properties, results, and counterexamples. The experiment's coverage rows come from the handoff its branch started from, which listed what the round had to do before any model existed.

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

proof-skills' `tlaplus-model` runner is the candidate worth evaluating for selective vendoring, since it runs TLC and reports its exit code. Vendoring it would mean a pinned commit, a jar from a fixed release checked against its hash, and no use of its installer. The `v1.8.0` release this evaluation used is a rolling release that GitHub rebuilds, so its digest stops matching after the next rebuild. The 2026-12-15 session reverses this recommendation, because running the runner showed it reports "no violation" for a broken model. Adopting any of it is the maintainer's decision, and the historical #1030 and #1048 models should wait until #1065 shows whether these properties prevent rework.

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
- Scope: sections 1 and 2 of #1079, the research into methods and the review of existing agent skills. Sections 3 to 5 haven't started. The rows below were committed at de6fa197, before the research and the walkthrough produced any result.
- Ran against: Lean 4.37.0 (commit 8ace68f1). TLC 1.7.4 (rev 5a47802), and the `v1.8.0` jar built on 2026-12-15 (rev 5e4bb0c). OpenJDK 21.0.13.1, Hypothesis 6.173.3, and pytest 9.0.2. The upstream skills at the commits in finding 8.
- Detail: `docs/architecture/scans/1079-walkthrough/`, holding the models, the proofs, the tests, `run.sh`, and its output.

The verdict is `inconclusive` because we have no measurement showing that any of these methods reduces rework in wfctl. The maintainer approved all three recommendations on 2026-12-15, and they're listed under Maintainer decisions.

**We recommend starting with the lightest method that can express the property, and using TLA+ or Lean only when that method falls short.** For most wfctl rules, that's a decision table, or a short exhaustive search in plain Python. Once production code exists, comparing it with a small reference model is the only method here that checks the code. TLA+ is worth its cost when a failure needs a particular order of steps. Lean is worth its cost when a small, stable rule has to hold for every size of input, and we found no wfctl rule that needs it today.

**We recommend writing a small wfctl-owned method rather than adopting any of the five upstream skills.** None meets the requirements as shipped. The closest one, proof-skills, reports "no violation" in two cases where nothing was established, and its parse check passes a broken model. The method can reuse text from proof-skills and Quint with attribution.

### Coverage

| Row | What was checked | Status |
| --- | --- | --- |
| A | TLA+, TLC, and Apalache: what they establish, limits, and AWS's experience | Resolved (finding 2), except AWS's 2025 paper, which we couldn't open |
| B | Lean 4: what it establishes, what a proof trusts, proof automation, and Cedar's experience | Resolved (finding 3) |
| C | Lighter methods: state machines, decision tables, executable contracts, and property-based, model-based, and differential testing | Resolved (finding 4), except statecharts, where we couldn't open a primary source |
| D | Implementation-level verification and refinement | Resolved (finding 5) |
| E | Functional core, hexagonal architecture, and small verified kernels, as ways to make a critical rule easier to verify | Resolved (finding 6): we found no measured evidence |
| F | A rerunnable comparison of Lean, TLA+, and plain Python on the same rule, each with a broken variant | Resolved (finding 1) |
| G | What each tool reports for an unfinished proof, an unreachable rule, and a run that was stopped | Resolved (finding 7) |
| H | The first experiment's 46 configurations, rerun on a fixed TLC release | Resolved (finding 10): every result matches |
| I | The five upstream projects: contents, license, maintenance, provenance, hosts, dependencies, and verification behavior | Resolved (findings 8 and 9). Specular's full pipeline was read only in part |
| J | Adopt unchanged, vendor, adapt, or write a small wfctl-owned method, for each project | Resolved (finding 9) |
| K | Maintenance cost and adoption criteria | Resolved (finding 11), with wfctl's own cost not measured |
| L | The maintainer's decision on the recommendation | Resolved: approved on 2026-12-15 |

### How claims are marked

Each claim in the tables has one of three labels. Every source was read on 2026-12-15, and every run was made that day. The links are under Sources.

1. **Verified**: we read it in the source named, or ran it ourselves.
2. **Assumed**: our judgment, which follows from the evidence but isn't stated by a source or shown by a run.
3. **Unverified**: we looked for support and couldn't open or find it.

### Findings

#### 1. On the same rule, plain Python found what TLC found, and Lean removed the size limit at a higher cost

The first example is an approval rule: a person signs off on one revision, and work may start only on that revision. The broken version accepts any earlier sign-off, which is the kind of mistake the first experiment found on `main`.

| Question | Plain Python search | TLA+ with TLC | Lean 4 |
| --- | --- | --- | --- |
| Is the correct rule safe? | Yes, up to 5 revisions (25 states) | Yes, up to 5 revisions (the same 25 states) | Yes, for any number of revisions |
| Is the broken rule caught? | Yes, with the steps: sign, edit, start | Yes, with the same steps | The proof fails with a type error. The author has to find the steps. |
| Length | 35 lines | 25 lines and a configuration file | 63 lines, including the counterexample and two checks for empty results |

The second example is a ledger import that posts each balanced transaction once. Its broken version looks IDs up once, before the batch, so a transaction repeated inside the batch posts twice. It showed three things:

1. **The choice of property matters more than the choice of tool.** The broken import still balances, and importing the same batch twice still changes nothing. TLC confirmed both for all 7,381 batches of up to 4 transactions. Only a third property, that each ID posts once, catches the error. We first wrote the Lean model with the two weaker properties, and added the third after the Python test failed.
2. **Only the test against the code checks the code.** The Hypothesis test ran two separate Python imports against the reference model. It failed on the broken one with a two-transaction batch, `[(0, [0, 0]), (0, [0, 0])]`. The TLA+ and Lean models say nothing about either Python function.
3. **Lean's proofs were longer than its model.** The ledger's definitions take about 20 lines, and the proofs take about 70.

Both rules are small and were chosen by us, so they show what each method can say, not how often it finds defects in practice.

#### 2. TLA+ finds ordering mistakes in a design, and says nothing about the code

| Claim | Label | Source |
| --- | --- | --- |
| AWS used TLA+ on 10 large systems. Its paper's table credits it with finding bugs in S3, DynamoDB, EBS, and a lock manager, some needing 35 steps to reach. | Verified | AWS 2014 |
| AWS engineers got useful results in 2 to 3 weeks of learning. | Verified | AWS 2014 |
| Asked how they know the code implements the verified design, the AWS authors answer "that we don't". | Verified | AWS 2014 |
| AWS had no feasible way to model emergent behavior, such as a slowdown caused by retries. | Verified | AWS 2014 |
| AWS missed a liveness bug because nobody checked liveness. | Verified | AWS 2014 |
| TLC checks one finite model at a time. A finite model can hide a liveness violation, and symmetry reduction can make liveness checking wrong. | Verified | Lamport, *Specifying Systems*, sections 14.3.4 and 14.3.5 |
| Apalache checks executions up to a length, 10 steps by default, or an inductive invariant. It needs Java 21, and it doesn't support recursive operators, which our ledger model uses. | Verified from its docs, not run | Apalache |
| AWS's 2025 account of P, trace checking, and simulation changes this picture. | Unverified | ACM refused the download |

Connecting a model to code afterwards is where the cost varies most. MongoDB spent 10 weeks trying to check server traces against a specification and abandoned it. In the same paper, MongoDB generated 4,913 tests from a small specification of array merges. Those tests covered all 86 branches, where 36 handwritten tests had covered 18. The specification took about 40 hours to write, and the work found an infinite loop. Microsoft's CCF team made trace checking work in about two engineer-months, and its verification work as a whole found six bugs.

We take from this that a model should stay small, and that tests derived from it are a cheaper link to the code than trace checking (assumed). For wfctl, this matches finding 8 of the first session: the model found the stale sign-off, and no test checks that the code follows the model.

#### 3. Lean proves a rule for every input, and Cedar still relies on testing to check its code

| Claim | Label | Source |
| --- | --- | --- |
| Cedar's proofs found 4 bugs, all in the validator. Testing found 21 more. | Verified | Cedar 2024 |
| Of the 21, 10 came from comparing the Rust code with the Lean model, and 11 from other properties, such as parsing what was printed. | Verified | Cedar 2024, Table 2 |
| Cedar's parser has no Lean model. The team chose not to prove the Rust code, because those tools were "not (yet) up to the task". | Verified | Cedar 2024 |
| The comparison missed a non-termination bug, because its generators were very unlikely to produce the input. The proof work found it. | Verified | Cedar 2024 |
| Cedar had 3.4 lines of proof for each line of model in 2024. The repository now has 104,033 lines under `Cedar/Thm` and 2,250 under `Cedar/Spec`. | Verified, counted at commit b182068 | Cedar 2024, cedar-spec |
| Lean releases about once a month, and Mathlib says its declarations "get moved or renamed". | Verified | Lean and Mathlib |
| Lean publishes no compatibility promise between versions. | Unverified, since we found no statement either way | Lean |
| Why Cedar moved from Dafny to Lean. | Unverified. AWS says why it chose Lean, but not why it left Dafny. | AWS blog, 2024 |

A Lean proof trusts a small kernel, so a mistake in proof automation can't make a false theorem pass. It still depends on three things a reader has to check. The theorem has to state the intended property. `#print axioms` has to list only the standard axioms, since `sorry` adds `sorryAx` and `native_decide` adds trust in the compiler. And the production code has to match the model.

Lean's automation covers narrow kinds of goals. `omega` handles linear arithmetic, `decide` evaluates a finite check, `bv_decide` handles fixed-width numbers, and `simp` and `grind` search more generally. Our ledger proofs needed induction written by hand.

#### 4. Lighter methods cover most needs, and the best evidence is for comparing code with a small model

| Method | What it establishes | What it doesn't | Evidence |
| --- | --- | --- | --- |
| Decision table | Every combination of conditions has one outcome | Whether a sequence of steps reaches a row | Verified in the first session: four known defects found, and three sequence defects missed |
| Explicit state machine, searched exhaustively | Every reachable state up to a bound is safe | Larger sizes, and whether the code matches | Verified for our example in finding 1. We found no measured evidence for statecharts (unverified). |
| Executable contracts | A condition holds on each run that executes it | Runs that never happen | Verified that they're used and stable (21 projects). We found no study showing fewer defects (unverified). |
| Property-based testing | A property holds on the generated inputs | Inputs the generator rarely produces | Verified in a Jane Street study of 30 interviews, which measured opinions and not defects |
| Model-based and differential testing | The code matches a reference on the generated inputs | The same limit, and whether the reference is right | Verified: the strongest record of the lighter methods, below |

Amazon's S3 ShardStore team compared production Rust code with small reference models written in the same language. Their paper reports 16 issues kept out of production. The checks came to about 13% of the code base, and two experts spent nine months building them. Engineers with no formal methods background later took over most of the work. The authors state the limit plainly: success "does not mean the code is correct, only that they could not find a bug".

Compiler testing shows that proof and testing find different things. Csmith reported more than 325 compiler bugs. CompCert, the verified compiler, was the only one where it found no wrong-code errors, and the bugs it did find there were in the unverified part.

#### 5. Verifying the implementation is out of proportion for wfctl

The tools that prove production code correct mostly need another language, or a supported subset of one. wfctl is written in Python, and the repositories that use it can be in any language.

| Tool | What it checks | Limit | License and latest release |
| --- | --- | --- | --- |
| Dafny | Code written in Dafny, which compiles to Python, Java, Go, C#, and JavaScript | Doesn't check existing Python | MIT, 4.11.0 (2025-08-25) |
| Verus | A subset of Rust | Its README warns that features may be broken or missing | MIT, 2026-12-13 build |
| Kani | Rust harnesses, up to bounds | Some Rust features aren't supported | Apache-2.0, 0.68.0 (2026-09-16) |
| Aeneas | Translates safe Rust to Lean and other provers | Its front end is beta, and it has no stable release | Apache-2.0, nightly tags |
| CrossHair | Searches Python for inputs that break a contract, using a solver | Finding nothing proves nothing | Mostly MIT, 0.0.118 (2026-12-11) |
| Nagini | Statically typed Python | We found no stated limit (unverified) | MPL-2.0, 1.3.1 (2026-07-06) |
| deal | Python contracts at run time, with an experimental prover | Its docs say the prover "will work for only 1% of your code" | MIT, 4.24.6 (2025-11-30) |

These facts are verified from each project's own pages, and we ran none of the tools.

The cost of full verification is high even for small systems. seL4's proof took about 20 person-years for a kernel that took 2.2 to build, and it has 480,000 lines of proof for about 10,000 lines of code. A 2017 study found 16 bugs in three verified distributed systems. None was in the verified protocols. They were in the specifications, the verification tools, and the code connecting each system to the outside world. This means a proof moves the risk to the edges, which for wfctl are Git, the filesystem, and the agent host.

If a Python rule needs more than testing, CrossHair is the one to try first, since it works on existing functions and Hypothesis can use it as a backend (assumed).

#### 6. The architecture approaches help testing, and nobody has measured whether they make verification cheaper

| Approach | What its author claims | What it doesn't provide |
| --- | --- | --- |
| Functional core, imperative shell | The functional parts are easy to test without test doubles | Any check of the shell |
| Hexagonal architecture | An application can be developed and tested apart from its devices and databases | Any claim of correctness |
| Small verified kernel | A small part can be verified alone, as in seL4, Lean's kernel, and Cedar's authorizer | Any assurance about the code around it |

The claims are verified in the authors' own pages and papers, though for functional core we read only the public description and not the paid screencast. We found no study comparing verification cost with and without one of these designs (unverified). ShardStore, seL4, and Cedar each say their design made checking practical, but none has a baseline.

What the three share is narrower than an architecture: the critical rule is a deterministic function with no input or output. That's enough to use a table, a search, a property test, or a proof on it. We recommend asking for that one condition, only for rules that justify a check, and not for any architectural pattern. #1096 owns the guidance on Ports and Adapters and on kernels, so this finding is input to that work and changes none of it.

#### 7. A zero exit code doesn't mean the property holds

Each row is a run we made, except the cells marked "Not run". The walkthrough doesn't rerun four of them: the TLC `-coverage 1` run, the Lean theorem that assumes something impossible, the `-simulate` run, and the exit code 151 on the `v1.8.0` jar. We ran those by hand. In the first four, a tool exits 0 even though the property isn't established or the result is empty.

| Case | Lean | TLC |
| --- | --- | --- |
| The proof is unfinished | Exits 0 with a warning, for a theorem that is false. `-DwarningAsError=true` makes it exit 1. | Doesn't apply |
| The rule never lets anything happen | Exits 0, with only a standard axiom listed | Exits 0. `-coverage 1` shows the action ran 0 times. |
| The theorem assumes something impossible | Exits 0, with no axioms listed | Not run |
| Only random samples were checked | Doesn't apply | Exits 0 on a broken model |
| The run was stopped | Not run | `timeout` exits 124. The log shows progress and no verdict. |
| The configuration can't be read | Doesn't apply | Exits 255 on 1.7.4 and 151 on the `v1.8.0` jar |

The second and third rows matter most, since no exit code or axiom list catches them. The check that does is a property that should fail, such as "work never starts". In the walkthrough it fails for the correct rule and holds for the empty one.

As a result, any method we write has to record four things beside the exit code: the bounds, whether the search finished, a property that failed as expected, and a broken variant the check caught. How wfctl would record that belongs to section 5.

#### 8. Four of the five upstream projects haven't changed since the last session

| Project | Commit read | License | Maintenance and owner | Hosts | Verifier |
| --- | --- | --- | --- | --- | --- |
| leanprover/skills | `7d3da0282e7b` (2026-02-21) | Apache-2.0. The copyright line is the unfilled template. | 1 contributor, no releases. The official Lean organization. | Claude Code, Codex CLI, and Gemini CLI claimed. Plain skill files. | None. One of nine skills is about proving, and it has no check for `sorry` or axioms. |
| tlaplus/AgentSkills | `f2adb5e4e2c6` (2026-02-04) | MIT, "TLA+" | 3 contributors, no releases. The `tlaplus` organization. | Any host with the TLA+ MCP server | Only through that server, "if available" |
| opum-ai/proof-skills | `578749fd8baa` (2026-09-25) | MIT, Opum AI | 1 contributor, 2 tags. Created and last changed on the same day. | Claude Code only. Paths use `${CLAUDE_SKILL_DIR}`. | Yes, scripts for TLC and Lean |
| specular-org/Specular, formerly Specula | `24a2a1d1e4a0` (2026-12-14) | Apache-2.0, "The Specular Authors" | 14 contributors, 7 releases, 17 commits since the last session | 8 agents through adapters. `specular-lite` works on any host. | Yes, for finding concurrency bugs in existing code |
| quint-co/quint | `18a709556058` (2026-12-05) | Apache-2.0 | 92 contributors, frequent releases. Quint Co, formerly part of Informal Systems. | Claude Code, Cursor, Codex CLI, and Gemini CLI claimed. Plain skill files. | Through the `quint` command, Apalache, or Lean |

Everything in the table is verified from the files and GitHub's API. None of the five names Bob Shell, which wfctl also supports. A host that isn't named may still read plain skill files (assumed), and we tested none.

No project has a NOTICE file, and no skill needs an API key of its own. Specular's full pipeline starts coding agents, so it uses a model provider through them. These dependencies would need care:

1. **proof-skills** installs Lean by piping a script from a `master` branch into a shell, and downloads TLC, Java, and the TLA+ community modules without checking a hash.
2. **Specular** writes to the home folder configuration of several agents during setup. `specular-lite` doesn't, and it checks the hash of everything it downloads except the TLC jar.
3. **Quint**'s installer copies skills from an unpinned `main` branch.

#### 9. A small wfctl-owned method is a better fit than any of the five

The first session named proof-skills' `tlc.sh` as the candidate to vendor. We read both of its runners, ran them on failing cases, and no longer recommend that. The table shows what we found.

| Script | Case | Result |
| --- | --- | --- |
| `tlc.sh --sany-only` | A model that uses an undefined name | Prints "SANY ok" and exits 0. The script relies on the parser's exit code, which is 0 for this error on both TLC versions. A full run does catch it, with exit 150. |
| `tlc.sh -- -simulate` | The broken approval rule, one random trace of 2 steps | Prints "no violation" and exits 0 |
| `tlc.sh` | A rule that never lets work start | Prints "no violation" and exits 0. The log's coverage shows the action never ran, and the summary doesn't. |
| `tlc.sh` under `timeout` | A model too large to finish | Exits 124 and stops Java. With `timeout --foreground`, which signals only the script, Java keeps running. |
| `tlc.sh` | TLC 1.7.4 | Can't run, since that release has no `-dumpTrace` option |
| `check_trust.sh` | A clean proof, `sorry`, an added axiom, and `native_decide` | Correct in all four cases |
| `check_trust.sh` | A theorem that assumes something impossible | Reports "ok", since the axioms are clean |

The proof-skills instructions do tell the agent to check for empty results and to state the bounds, so these are gaps between the instructions and the scripts. Running TLC directly takes one command and returns its own exit code, so the wrapper adds little.

| Project | Recommendation | Reason |
| --- | --- | --- |
| opum-ai/proof-skills | Adapt its text, not `tlc.sh` | Its honesty rules, its three checks that a model can fail, and `check_trust.sh` are the best of the five. It supports one host and depends on one contributor. |
| quint-co/quint | Adapt its result words | It defines separate words for proved, checked, bounded, tested, undecided, and not finished. The language itself would add another toolchain. |
| specular-org/Specular | Don't use | It finds concurrency bugs in existing code, which isn't this need. Its rule that a run record isn't a verdict is worth keeping in mind. |
| leanprover/skills | Don't use now | It helps write Lean, and we don't recommend Lean for a wfctl rule yet. If that changes, look at `lean-proof` again. |
| tlaplus/AgentSkills | Don't use | It needs a separate MCP server and runs no check itself. |

We weighed four options:

1. **Adopt unchanged.** We don't recommend this, since no project supports every host wfctl supports and reports every outcome correctly.
2. **Vendor at a pinned commit.** We don't recommend this, because `vendor-upstream-skills` prefers a layer over editing an upstream file, and `tlc.sh` needs edits. `check_trust.sh` could be vendored later if a Lean case comes up.
3. **Adapt the whole skill.** We don't recommend this, since the two proof-skills method skills bring Claude-only paths, installers, and a report format that wfctl would have to remove.
4. **Write a small wfctl-owned method.** We recommend this. It runs the tool the repository already has, reuses the text named above with attribution, and ships no installer.

MIT and Apache-2.0 both allow the reuse. MIT asks us to keep the copyright notice. Apache-2.0 asks us to include the license, keep notices, and mark changed files. wfctl already does both in `wfctl/agents/skills/NOTICES.md`. We copied no upstream text into this repository.

Where the method belongs and what it produces are sections 4 and 5, which come after this delivery.

#### 10. The first experiment now has a fixed tool version, and its results hold

The first session warned that the `v1.8.0` jar would change, and it has. Its digest was `28db9aef…` on 2026-12-09 and is `23fd7a13…` after a rebuild on 2026-12-15, so the rerun steps in the experiment's README stop at the hash check.

The same day, TLA+ published `v1.8.0` as its latest release, no longer a pre-release. Whether the jar will still be rebuilt under that tag is unverified. GitHub doesn't mark the release as immutable.

We reran all 46 configurations on TLC 1.7.4, whose jar hasn't changed since August 2024. Every verdict matches: 17 violations and 29 that hold. Each of the 29 visited the same number of distinct states as before. The experiment's README now gives a command that works with 1.7.4.

This closes the portability gap in the epic. It doesn't check the code, so row G of the first session, conformance for #1065, is still outstanding.

#### 11. Maintenance cost and adoption criteria

| Cost | TLA+ with TLC | Lean 4 |
| --- | --- | --- |
| Install | A 2.3 MB jar and Java 11 or later | A 661 MB download, 3.3 GB unpacked |
| Upgrades | 1.7.3 and 1.7.4 in August 2024, then no release marked latest until 2026-12-15 | About one release a month. Cedar pins a version and was one behind on 2026-12-15. |
| When the rule changes | Edit the model and rerun | Edit the model and repair each proof that breaks |
| Learning | 2 to 3 weeks at AWS | No figure found (unverified) |

These figures are verified except where marked. The larger cost is keeping a model in step with the code. Nothing in wfctl detects that drift today, and a stale model is worse than none if someone trusts it (assumed).

The evidence supports the order below. Each step is used only when the one before it can't express the property. Section 3 would turn this into criteria.

| Use | When | Don't use when |
| --- | --- | --- |
| A decision table | A rule depends on a combination of conditions | The failure needs a sequence of steps |
| An exhaustive search in the repository's language | The rule has steps and few states | The steps run concurrently, or a property is about something eventually happening |
| Tests against a reference model | Production code exists and a simpler version of it can be written | No simpler version exists |
| TLA+ with TLC | The order of steps, a restart, concurrency, or who holds authority decides the outcome, and a mistake is costly | The rule is a routing table, or nobody will maintain the model |
| Lean | A small, stable, pure rule has to hold for every size, and a mistake is costly enough to pay for proofs | The rule still changes often, or a bounded check is enough |

A change that meets none of these gets ordinary tests and review. Whatever the method, production code still needs its own tests.

This research used four subagents, which reported about 607,000 tokens in total. This session's own use isn't visible from inside it.

### Assumptions and limits

1. Subagents read most sources and the upstream files. The main session checked the quotes and figures from the AWS 2014, Cedar, ShardStore, MongoDB, CCF, seL4, and EuroSys 2017 papers against the text, and read the runners, licenses, and skill files behind finding 9. It didn't repeat the rest.
2. AWS, Cedar, ShardStore, and CCF are reports by the teams that did the work, with no comparison group. They show that a method can work, not how often it does.
3. The walkthrough is small and synthetic. It isn't the pilot in section 6, and it doesn't cover the #1030 and #1048 cases.
4. We didn't run Apalache, Quint, the tools in finding 5, or any upstream skill end to end through an agent.
5. We found nothing that shows formal verification would have prevented the rework in #1030 and #1048. It's still a candidate. #1038 and #1062 measure results, and this scan adds no measurement of its own.

### Maintainer decisions

The maintainer approved three recommendations on 2026-12-15:

1. The order of methods in finding 11 is the starting point for section 3.
2. We write a small wfctl-owned method that works with any language, instead of vendoring an upstream skill.
3. We report the `tlc.sh` problems we reproduced in finding 9 to opum-ai/proof-skills, without details from any private repository.

The method is written in a later delivery, after sections 3 to 5 settle when it applies, where it belongs, and what evidence it records.

### Sources

Every page was read on 2026-12-15.

1. TLA+
   - AWS 2014: https://lamport.azurewebsites.net/tla/formal-methods-amazon.pdf
   - *Specifying Systems*: https://lamport.azurewebsites.net/tla/book-02-08-08.pdf
   - MongoDB 2020: https://arxiv.org/pdf/2006.00915
   - CCF 2025: https://www.usenix.org/system/files/nsdi25-howard.pdf
   - Releases: https://github.com/tlaplus/tlaplus/releases and https://github.com/apalache-mc/apalache
   - AWS 2025, not opened: https://queue.acm.org/detail.cfm?id=3712057
2. Lean and Cedar
   - Cedar 2024: https://arxiv.org/pdf/2407.01688
   - cedar-spec: https://github.com/cedar-policy/cedar-spec
   - AWS blog, 2024: https://aws.amazon.com/blogs/opensource/lean-into-verified-software-development/
   - Validating a proof: https://lean-lang.org/doc/reference/latest/ValidatingProofs/
   - Tactics: https://lean-lang.org/doc/reference/latest/Tactic-Proofs/Tactic-Reference/
   - Mathlib as a dependency: https://github.com/leanprover-community/mathlib4/wiki/Using-mathlib4-as-a-dependency
3. Lighter methods
   - ShardStore 2021: https://www.cs.utexas.edu/~bornholt/papers/shardstore-sosp21.pdf
   - Property-based testing at Jane Street, 2024: https://harrisongoldste.in/papers/icse24-pbt-in-practice.pdf
   - Csmith 2011: https://www.cs.utah.edu/~regehr/papers/pldi11-preprint.pdf
   - Contracts in practice: https://arxiv.org/pdf/1211.4775
4. Implementation-level verification
   - seL4 2014: https://sel4.systems/Research/pdfs/comprehensive-formal-verification-os-microkernel.pdf
   - EuroSys 2017: https://unsat.cs.washington.edu/papers/fonseca-dsbugs.pdf
   - Tools: https://github.com/dafny-lang/dafny, https://github.com/verus-lang/verus, https://github.com/model-checking/kani, https://github.com/AeneasVerif/aeneas, https://github.com/pschanely/CrossHair, https://github.com/marcoeilers/nagini, and https://github.com/life4/deal
5. Architecture
   - Functional core: https://www.destroyallsoftware.com/screencasts/catalog/functional-core-imperative-shell
   - Hexagonal architecture: https://alistair.cockburn.us/hexagonal-architecture/
