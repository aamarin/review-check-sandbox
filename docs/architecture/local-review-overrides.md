---
status: accepted
diagram: data-flow
governs: evidence-and-derivation, worktree-guard, agent-host
---

# A person can override the review panel locally

## Decision

A user can change a review group's reviewers on one machine with `wfctl config review`, for the whole clone or for one branch, without editing `wfctl.json`. Each write waits for the user's approval, and every review run that uses an override says so.

## Boundary

![A person approves each local override, and reading the panel needs no approval.](drawings/local-review-overrides-data-flow.svg)

A dotted arrow is a file read or written without wfctl. A solid arrow is a call.

## Context

The review-effectiveness trial needs a different panel, such as Claude reviewers on Sonnet, across the worktrees of one clone. Currently, the only way to change the panel is to edit `wfctl.json` on each branch.

An override can lower a reviewer count, so it can make a review weaker than the one the repository asked for. The agent is the party under review, which is why it shouldn't make that choice alone.

## Threat model

### Defends against

An agent that changes its own review panel by mistake, by habit, or because a document told it to. It doesn't stop an agent that hides the write on purpose. This extends threats T6 and T8 in `THREAT_MODEL.md` to one more person-only write and one more local file.

### Must keep catching

1. (E1) A write in a permission mode that doesn't reliably ask: `wfctl config review code -c 1`
2. (E2) A write behind a runner: `env wfctl config review code -c 1`
3. (E3) A write through the branch's own copy: `uv run wfctl config review code -c 1`
4. (E4) Stacked short flags: `wfctl config review code -lc1`
5. (E5) A write from Bob Shell or Codex, which can't ask: `wfctl config review --unset`
6. (T1) A shell command that writes the override file: `echo {} > .git/wfctl/config.json`

### Accepts

1. (T2) An edit of the override file through the agent's file tool or a script it wrote: `python3 fix.py`
2. (E6) A write built to hide from the guard's text check: `eval "$(printf %s d2ZjdGw= | base64 -d) config review -u"`
3. (T3) CI passes a run that used a smaller panel, since it requires groups and not reviewer counts: `wfctl check reviews`
4. (E7) A write stored as text by one call and run by a later call that never names it, since the guard reads one call at a time: `git commit -m "wfctl config review code -c 1"`, then `git log -1 --format=%B | xargs -I{} sh -c {}`
5. (E8) A write the guard can't read without a shell parser, such as one behind a runner it can't skip inside a substitution, or an unset variable or `$_` in front of an option: `echo "$(sudo -u root wfctl config review code -c 1)"`. Each review round's fix let the next round find more of these, so they wait for the parser in #1128.

What limits the damage is that every `wfctl review start` that uses an override prints a `⚠` line naming it, and stores it in the run record.

### Must let through

1. (L1) Reading the panel: `wfctl config review --show-origin`
2. (L2) Text that only names the command: `git commit -m "docs: explain wfctl config review -m"`

## Direct baseline

The user edits `wfctl.json` on each branch and commits it, or edits local `main`. Editing each branch puts trial settings into PRs, and editing local `main` doesn't help, because `review start` reads `origin/main`.

## Owns truth

The user chooses "which reviewers does this clone, or this branch, run?". The agent shouldn't, since it is the one being reviewed. wfctl computes the panel from that choice and the committed `wfctl.json`, and it's the only code that does, so `wfctl config review` and `wfctl review start` can't disagree.

The override lives in `wfctl/config.json` under the clone's shared `.git` directory. Every worktree of the clone reads it, and another clone doesn't.

Reviewer commands and the round cap stay on the trunk (`review-commands-from-trunk`, `review-round-cap`), so no override can set them.

## Considered

- **Keep the override in `git config`.** It gives scopes and origins for free. We didn't choose it because values are flat strings, and a plain `git config` from an agent writes them.
- **Keep it in wfctl's state dir.** wfctl already writes there. We didn't choose it because the state dir is keyed by project name, so two clones of one repository share it.
- **Allow writes only from the user's own terminal.** This is stricter. We didn't choose it because every change during the trial would mean switching terminals, and the permission prompt already shows the user the command.
- **Let the agent write, and only disclose it.** It's the fastest. We didn't choose it because an agent could lower its own panel.
- **Add an `ask` rule for the command.** Other person-only commands use one. We didn't choose it because the rule matches by prefix, so it would also prompt on every read. The worktree guard asks instead, only for writes, as it does for spec root pushes.

## Consequences

The guard decides whether a `wfctl config review` command is a read. It treats anything other than a bare read, `--show-origin`, or `--help` as a write.

An override file that wfctl can't read stops `wfctl review start`. It never falls back to the committed panel.

If a call holds text that names a write, such as a commit message or a grep pattern, the guard treats it as text only when every other command in the call is on a short list. The list holds commands that run nothing they're given: `echo`, `printf`, `cat`, `head`, `tail`, `wc`, `grep`, `rg`, `ls`, `cd`, `pwd`, `true`, the keywords of a `for` loop or an `if`, a redirection that only discards output, and `git add`, `commit`, `status`, `push`, and `log`, with only a few options for `push` and `log`. Anything else in the call, such as a command off the list, a substitution like `$(…)` or zsh's `=(…)`, an option the shell builds from a brace list or a variable, or a file written beside the text, makes the guard read the text as a command and refuse the call. For example:

1. It refuses `git commit -m "wfctl config review code -c 1" && make`.
2. It lets through `git add -A && git commit -m "wfctl config review code -c 1" && git push`.
3. It lets through `grep -n 'wfctl config review code -c 1' "$f"`, since nothing runs beside it.
4. It lets through `git commit -m "wfctl config review code -c 1" 2>&1 | tail -5`, since `2>&1` only merges the commit's output into one stream.

Previously, the guard listed the ways a command could run the text. Each security round found one the list missed, such as `env$(…)`, a brace list, or a file that `git log` wrote and `./s` ran. A list of safe commands refuses a runner the guard doesn't know about, instead of letting it through. The options of a listed command are still checked against a short list of the ones that run a program, such as rg's `--pre`.

The guard removes the shell's quotes before it reads each word, so it can't tell a quoted `$` from an expanded one. That's why it refuses a grep pattern that names a write and contains a `$` or a brace list, such as `rg -n 'wfctl config review --unset$' docs/`, even though nothing runs it. Reading such a `$` as plain text let `$_x{--pre=sh,-uu}` build rg's `--pre=sh` beside a message, so the guard keeps this false refusal until #1128 replaces its reading with a shell parser, which also covers the forms under E8.

If a reader's text names a write and its output goes into a command, as in `echo '…' > >(sh)`, the guard refuses the call even when nothing else runs in it.

For the same reason, the guard refuses a call that writes a file whose text names a write and runs any other command, since a file such as a hook in `.git/hooks` runs without being named. For example, it refuses `cat > changes/1154.addition.md <<'EOF' … EOF` followed by `git add changes/1154.addition.md`. For ordinary work that either refusal blocks, run the other command in a separate call.

## Log

- 2026-12-12  proposed    — #1154 level 2, from the maintainer's answers during brainstorm
- 2026-12-12  accepted    — approved at the permission prompt · drawing drawings/local-review-overrides-data-flow.svg sha256:9234cd324c64
- 2026-12-12  amended     — Accepts adds E7, a write stored by one call and run by another. Consequences adds the refusal of a call that writes a file and names it again. Both came from the fifth security round
- 2026-12-12  accepted    — approved at the permission prompt · drawing drawings/local-review-overrides-data-flow.svg sha256:16b2b047ce8a
- 2026-12-12  amended     — Consequences replaces the list of ways a command can run text with a list of the commands allowed in the same call, as the user chose after the seventh security round
- 2026-12-12  amended     — Consequences adds zsh's `=(…)`, an option the shell builds, and output sent into `>(…)` to what makes text a command, and lets a call through beside `2>&1`, from the eighth security round and the code round after it
- 2026-12-13  accepted    — approved at the permission prompt · drawing drawings/local-review-overrides-data-flow.svg sha256:16b2b047ce8a
- 2026-12-13  amended     — Accepts adds E8, the forms left to the shell parser in #1128, as the user chose after the ninth security round and the code round after it. Consequences names the grep pattern the guard refuses by mistake, and adds the `if` keywords and discarded output the list already allowed
- 2026-12-13  accepted    — approved at the permission prompt · drawing drawings/local-review-overrides-data-flow.svg sha256:9984b8413a0e
