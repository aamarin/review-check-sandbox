# The same rule in Lean, TLA+, and Python

This walkthrough checks two small rules with each method, so #1079's comparison rests on runs you can repeat. Both rules are invented for the comparison, and nothing in wfctl reads these files. The findings are in `docs/architecture/scans/1079-evaluation.md`, under Session 2026-12-15.

1. **Approval.** A person signs off on one revision, and work may start only on that revision. The broken version accepts any earlier sign-off.
2. **Ledger.** An import posts each balanced transaction once, matched by ID. The broken version looks IDs up once, before the batch, so a transaction repeated inside the batch posts twice.

## Files

| File | What it holds |
|---|---|
| `Approval.tla`, `Ledger.tla`, `cfg/` | The TLA+ models, with one TLC configuration per check |
| `Approval.lean`, `Ledger.lean` | The Lean models and their proofs |
| `Broken.lean` | The proof that works for the correct approval rule, tried on the broken one |
| `Sorry.lean` | A false theorem left unproved with `sorry` |
| `approval_search.py` | An exhaustive search of the approval rule in plain Python |
| `ledger_properties.py` | Property-based tests that compare two ledger imports with a reference model |
| `run.sh` | Runs every check and prints each exit code |
| `results.txt` | The output of `run.sh` on 2026-12-15 |

## Rerunning it

You need Java 11 or later, `uv`, Python 3.11 or later, GNU `timeout`, and these two downloads. Put them outside the repository.

| Tool | Download | SHA-256 |
|---|---|---|
| TLC 1.7.4 | https://github.com/tlaplus/tlaplus/releases/download/v1.7.4/tla2tools.jar | `936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88` |
| Lean 4.37.0 | https://github.com/leanprover/lean4/releases/download/v4.37.0/lean-4.37.0-linux.tar.zst | `7b808df6098591a7f3ce1d473e7a6d55043683fc9fb35242db744ce871f25a43` |

GitHub publishes the Lean digest, and the download matched it. GitHub publishes no digest for TLC 1.7.4, so that value is the hash of the file we downloaded on 2026-12-15. It shows whether you have the same file, not whether the file is authentic.

```bash
LEAN=/path/to/lean-4.37.0-linux/bin/lean TLA2TOOLS=/path/to/tla2tools.jar \
  bash docs/architecture/scans/1079-walkthrough/run.sh
```

`uv` downloads Hypothesis and pytest at the versions `run.sh` pins, not their dependencies. The whole run takes about 20 seconds. The state counts for `huge` differ on every run, since `timeout` stops it after 5 seconds.

## What each check shows

| Check | Exit code | Meaning |
|---|---|---|
| Lean `Approval` | 0 | The correct rule is safe for any number of revisions. The broken rule has a counterexample, which the author had to write. |
| Lean `Broken` | 1 | Lean rejects the proof for the broken rule. It doesn't show a counterexample. |
| Lean `Sorry` | 0 | A false theorem left unproved still exits 0, with a warning. With `-DwarningAsError=true` it exits 1. |
| Lean `Ledger` | 0 | An import keeps the total, a second import changes nothing, and no ID posts twice, for every ledger and batch. |
| Python `bound`, `any` | 0, 1 | The search visits the same 25 states as TLC, and finds sign, edit, start for the broken rule. |
| TLC `bound`, `any` | 0, 12 | The same results as the Python search, up to 5 revisions. |
| TLC `never` | 0 | A rule that never lets work start also passes. |
| TLC `never_reach`, `bound_reach` | 0, 12 | "Work never starts" should fail. It fails for `bound`, so work can start. It holds for `never`, which shows the pass above is empty. |
| TLC `huge` | 124 | `timeout` stopped the run, so there is no result. |
| TLC `ledger` | 0 | All three properties hold for the 7,381 batches of up to 4 transactions. |
| TLC `ledger_perbatch` | 0 | The broken import still balances, and importing twice still changes nothing. |
| TLC `ledger_perbatch_unique` | 12 | Only the property that each ID posts once catches the broken import. |
| TLC `ledger_invalid` | 255 | The configuration file can't be read, so nothing was checked. |
| Hypothesis | 1 | The broken import passes the "import twice" test and fails the comparison with the model. The correct import passes both. |
