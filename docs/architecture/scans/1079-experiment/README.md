# TLA+ models of #1065's review states

These two models check the plan review routing, the plan sign-off, implement's gate, and the design passes step 4 stop, as they read at `main` 02b536ee and as #1079's evaluation proposes to change them for #1065. They are an experiment, not part of wfctl. Nothing in wfctl reads them, and the findings are in `docs/architecture/scans/1079-evaluation.md`.

## What's here

1. `ReviewRouting.tla` models `/plan-review`'s mode table, the plan sign-off, and implement's test plan check (#1065 items 1, 2 and 4).
2. `DesignPassStop.tla` models design passes step 4's stop on an open BLOCKER and how a person continues it (#1065 item 5).
3. `decision-table.md` is the same rules as a decision table, written before either model ran.
4. `cfg/` holds one TLC configuration per variant and property.
5. `runs/` holds the TLC log of every run in the final sweep, and the counterexample trace of every run that found one. Local paths in the logs are replaced with `<tmp>` and `<scratchpad>`, and paths inside the repository are relative to its root. A trace of a liveness property ends by repeating its last row, marked ⚠, where TLC reports that the run stays in that state forever. In a trace of a safety property, the row marked ⚠ is the step that breaks the property. TLC names each step's action, except the implement step, which it labels `Next` because line 211 of `ReviewRouting.tla` guards `Implement(d)` with a conjunction, so the step isn't a bare operator call. The upstream parser prints a TLA+ set with sequence brackets, so the set values in the traces (`signedPlans`, `mem`, and `rep.blk`) were rewritten with braces to match the logs.

## Rerunning a check

You need a Java runtime (11 or later), TLC, and the `tlc.sh` runner from opum-ai/proof-skills. The runner parses the spec with SANY, runs TLC, and exits with TLC's code: 0 when no property is violated, 12 for a violated invariant, and 13 for a violated temporal or action property. The steps below clone the runner and run it in one go, so read `tlc.sh` and `parse_tlc_trace.py` at the pinned commit on GitHub first. `tlc.sh` runs the parser after TLC finishes.

```bash
(
  set -euo pipefail
  T=$(mktemp -d)
  echo "Working folder: $T (delete it when you're done)"
  curl -fsSLo "$T/tla2tools.jar" https://github.com/tlaplus/tlaplus/releases/download/v1.8.0/tla2tools.jar
  echo "28db9aefb82351b746c3d87cfab58a9c82ae704ebcc9ee7544b79e68462d6f1b  $T/tla2tools.jar" | sha256sum -c -
  git clone https://github.com/opum-ai/proof-skills "$T/proof-skills"
  git -C "$T/proof-skills" checkout 578749fd8baa6456d89d7a0037c88bc09a89213d
  TLA2TOOLS="$T/tla2tools.jar" PROOF_SKILLS_TOOLS="$T" PYTHONSAFEPATH=1 bash "$T/proof-skills/skills/tlaplus-model/scripts/tlc.sh" \
    docs/architecture/scans/1079-experiment/ReviewRouting.tla --config cfg/RR_asis_P1.cfg --out "$T/rr-asis-p1" -- -workers 4
)
```

Run it from the repository root. It downloads into a new temporary folder, outside the repository, and stops at the first step that fails, including a hash mismatch. The TLC output goes to the same folder, so delete it once you've read the results. While it runs, the runner writes `.sany.log` into this folder, and TLC can leave `ReviewRouting_TTrace_*` files here. The runner deletes both when it finishes. If a run is interrupted, delete them from this folder yourself. `PROOF_SKILLS_TOOLS` points the runner at the temporary folder, so it doesn't add a jar or a Java runtime from `~/.cache/proof-skills` to the run. `--config` is relative to this folder, since the runner changes into the spec's folder before it starts TLC.

The `v1.8.0` release is a rolling release that GitHub rebuilds. The digest above matches the jar built on 2026-12-06. GitHub rebuilt the release on 2026-12-15, so the hash check in the command above now fails. To pin a jar, use the asset of a fixed tagged release and its digest, as the next paragraph does.

On 2026-12-15 we ran all 46 configurations on TLC 1.7.4, the last tagged release before `v1.8.0`, and every result matched the tables below. Its jar hasn't changed since August 2024. The `tlc.sh` runner can't use it, because 1.7.4 has no `-dumpTrace` option, so run TLC directly:

```bash
java -cp /path/to/tla2tools-1.7.4.jar tlc2.TLC -workers 4 -metadir "$(mktemp -d)" \
  -config docs/architecture/scans/1079-experiment/cfg/RR_asis_P1.cfg \
  docs/architecture/scans/1079-experiment/ReviewRouting.tla
```

`docs/architecture/scans/1079-walkthrough/README.md` gives the download and its SHA-256.

## Properties

The properties about what a person accepted read ghost variables. In `ReviewRouting`, `pAuth`, `personSigned` and `lastPS` record what a person signed off on, and no rule reads them, so a variant can't satisfy P3, P4 or P4b by changing what counts as a sign-off. The other properties also read state that the variants' rules write. P2 and P5 read the pass state and the mode table, which differ by variant. S2's answer half reads the `answered:` line the agent writes, so a variant whose agent writes an answer nobody gave would still pass S2, and `mut_self` checks only a direction nobody gave.

| ID | Property | #1065 item |
|---|---|---|
| P1 | A run nobody asked for spends no review round on inputs that the last review, or a person's sign-off, already covered, except to review the refinement an open test-plan BLOCKER is owed. | 1 |
| P2 | A pass whose only gap is the scan file gets its scan, not a review. | 2 |
| P3 | Implement doesn't start past an open BLOCKER unless a person has signed off at some point on the branch. P4 and P4b check what the sign-off covered. | 4 |
| P4 | Whatever lets implement start covers the inputs on disk now: a clean review of them, or a person's sign-off made after the last review. | 4 |
| P4b | A person's sign-off doesn't cover inputs that changed after it. This is P4 without the rule that a later review replaces a sign-off. | 4 |
| P5 | Before implement starts, when no BLOCKER is open, rounds remain, and the mode table chooses no run, the agent can still refine the test plan or start implement. | 1 |
| S1 | Code starts only on a planned part the testing reviewer read and left no BLOCKER on. | 5 |
| S2 | After the one owed refinement, a refinement at a stop follows a person's answer or direction given at that stop. | 5 |
| L1 | A person's "refine again" is acted on. | 5 |

## Variants

1. `asis` is `main` at 02b536ee, with the mode table read literally.
2. `fixed` is the set of corrections the evaluation proposes.
3. Every `mut_` variant is `fixed` with one rule deliberately broken, to show the property aimed at it fails.

## Bounds

`ReviewRouting` lets each input change at most twice (`MaxEdit = 2`) and allows 3 review rounds (`Cap = 3`). `DesignPassStop` lets the planned part change 3 times and the session restart once. A pass at these bounds says nothing about longer histories.

`DesignPassStop` lets a person answer only a BLOCKER that poses a question. On `main`, design passes step 4 also lets the maintainer decide a finding that has no `Decides` field, and the model leaves that path out. Adding it gives a person one more way to lift the stop, and no run with it was made.

## Results of the final sweep

| Variant | P1 | P2 | P3 | P4 | P4b | P5 |
|---|---|---|---|---|---|---|
| `asis` (today) | **violated** ([trace](runs/RR_asis_P1.trace.md)) | **violated** ([trace](runs/RR_asis_P2.trace.md)) | **violated** ([trace](runs/RR_asis_P3.trace.md)) | **violated** ([trace](runs/RR_asis_P4.trace.md)) | **violated** ([trace](runs/RR_asis_P4b.trace.md)) | holds, trivially |
| `fixed` (proposed) | holds | holds | holds | holds | holds | holds |
| `mut_rows` (broken: unchanged-input test skips the planned part) | holds | holds | holds | holds | holds | **violated** ([trace](runs/RR_mut_rows_P5.trace.md)) |
| `mut_signplan` (broken: sign-off binds `plan.md` only) | **violated** ([trace](runs/RR_mut_signplan_P1.trace.md)) | holds | holds | **violated** ([trace](runs/RR_mut_signplan_P4.trace.md)) | **violated** ([trace](runs/RR_mut_signplan_P4b.trace.md)) | holds |

`asis` holds P5 trivially, since its mode table never chooses "no run", and that is the only dead end P5 detects.

The runs below restrict who can act, so a violation has to come through the pipeline or through a person's sign-off.

| Run | Settings | Result |
|---|---|---|
| `RR_asis_P3_pipeline` | pipeline only | **violated** ([trace](runs/RR_asis_P3_pipeline.trace.md)) |
| `RR_asis_P4_pipeline` | pipeline only | **violated** ([trace](runs/RR_asis_P4_pipeline.trace.md)) |
| `RR_asis_P3_person` | pipeline only, only a person signs off | holds |
| `RR_asis_P4_person` | pipeline only, only a person signs off | **violated** ([trace](runs/RR_asis_P4_person.trace.md)) |
| `RR_asis_P4b_person` | pipeline only, only a person signs off | **violated** ([trace](runs/RR_asis_P4b_person.trace.md)) |
| `RR_fixed_P3_pipeline` | pipeline only | holds |
| `RR_fixed_P4_pipeline` | pipeline only | holds |

| Variant | S1 | S2 | L1 |
|---|---|---|---|
| `asis` (today) | holds | holds | **violated** ([trace](runs/DP_asis_L1.trace.md)) |
| `fixed` (proposed) | holds | holds | holds |
| `mut_unbound` (broken: written direction not bound to its stop) | holds | **violated** ([trace](runs/DP_mut_unbound_S2.trace.md)) | holds |
| `mut_self` (broken: agent writes a direction nobody gave) | holds | **violated** ([trace](runs/DP_mut_self_S2.trace.md)) | holds |
| `mut_code` (broken: code starts with a BLOCKER open) | **violated** ([trace](runs/DP_mut_code_S1.trace.md)) | holds | holds |

| Model | Largest run | Distinct states | Depth | TLC time |
|---|---|---|---|---|
| `ReviewRouting` | `RR_asis_P5` | 4,769,535 | 17 | 51 s |
| `DesignPassStop` | `DP_mut_code_L1` | 570 | 20 | under 1 s |

Every run that found no violation explored its whole state graph, with 0 states left on the queue. A run that found one stopped at the first counterexample TLC reached by breadth-first search with 4 workers. That keeps a trace short, but not always the shortest, and a rerun can find a different one: `RR_asis_P4_person`'s trace has 6 states here and had 5 in the first sweep that was committed. TLC's estimate that a fingerprint collision hid a state is at most 1.4E-5 for any run that found no violation. A run that found one prints no estimate.
