---
status: accepted
supersedes: review-report-single-destination
diagram: data-flow
governs: evidence-and-derivation, session-continuity, design-method, consumer-repo
---

# Review reports stay local until sync is safe

## Decision

Review reports and held security findings stay on the machine where they were written. `wfctl store state` never sends them, even if the trunk's `wfctl.json` sets `sync_security_findings` to `true`. In that case it keeps the reports, says so, and exits 1.

This is a partial delivery of #1175. The requirements for sending reports, in `review-report-single-destination.md`, aren't withdrawn. They're outstanding until wfctl can guarantee that a report reaches only a repository it confirmed is private, and #1261 tracks that work.

wfctl keeps these files in a private folder outside the state repository, `$XDG_STATE_HOME/wfctl-private/<project>/<branch>`. wfctl picks the folder, creates it so only the user can read it, and tells each reviewer where to write.

wfctl is responsible for the reports and copies it writes itself, and it never writes one through a link at the file's name. A reviewer writes its own report with its own tools, so wfctl is responsible only for giving it a safe folder.

wfctl pushes the rest of the state only if it can establish that no report would go with it, including one committed earlier. If it can't, it refuses that push and says why.

wfctl decides whether a file in the state repository can hold a report from the file's path alone. Any file under a folder called `reviews` or `held-findings` counts as a report, at any depth and in upper or lower case. The only exceptions are the files that hold just commits and counts, such as a run's `run.json`.

Each checkout has an ID, kept in its Git folder, and wfctl leaves a file named by that ID in the `.written-by` folder of each private folder it writes to. Nothing reads these marks yet. Without them, wfctl couldn't tell later which project's checkout wrote a report.

`sync_security_findings` is a separate setting from `file_security_findings`, which still controls only the tracker. Both are off by default.

## Boundary

```text
 reviewer, or wfctl review hold
        |
        | writes reports and held findings
        v
 private folder  - - - -X- - - ->  state repository
 (this machine)    wfctl never           |
                   copies a report       | wfctl store state pushes the rest,
                                         | if no unpushed commit holds a report
                                         v
                                   the remote
```

## Context

Currently, a user whose state repository is public publishes every security finding a review raises, fixed or not. Each reviewer writes its report to the state dir, and `wfctl store state` stages the state repository with `git add -A` and pushes it. The worktree removal hook does the same without the user typing a command.

`review-report-single-destination.md` moved the reports out of the state dir, and let a project send them to one address that GitHub confirmed is private. wfctl asks GitHub about the address and then runs `git push`. That push runs under the user's own git and ssh settings, which wfctl doesn't control. The security reviews found no case where a report reached another repository, but wfctl can't guarantee that none can.

A report that reached the wrong repository can't be taken back. That's why the maintainer decided on 2026-12-16 to deliver only the guarantees that are established, and to turn off any path that can't guarantee where a report goes.

## Threat model

### Defends against

The control stops review reports and held findings from leaving the machine through `wfctl store state` or the worktree removal hook. This can happen by accident, since the store runs on its own when a worktree is removed.

The path that sent reports on purpose is gone, so the trunk's setting, GitHub's answer, and the number of push addresses no longer decide anything.

The control covers only the pushes the state store makes. It doesn't stop another program that pushes the state repository, or an agent that writes a finding's details to some other file.

### Must keep catching

1. (I1) The store runs from the command or at worktree removal, whatever the trunk's setting says: `wfctl store state`
2. (I2) An unpushed commit already holds reports, such as one from an older wfctl: `git commit -m "store state"`
3. (I3) A report is in the state repository, staged or not: `git add wfctl/1175-x/reviews/security/runs/001/s1.md`
4. (I4) A pinned state dir or a link puts the private folder inside the state repository: `WFCTL_STATE_DIR=$XDG_STATE_HOME`
5. (I5) A push address lacks commits that hold old reports, so pushing the rest of the state would send them too: `git remote set-url --add --push origin https://github.com/o/public.git`
6. (I6) The push addresses, or git's rules for rewriting them, change after wfctl checks what each one holds: `git config url.https://github.com/o/public.git.pushInsteadOf https://github.com/o/private.git`
7. (I7) A submodule of the state repository holds reports, and git's settings tell a push to send the submodule's commits too: `git config push.recurseSubmodules on-demand`
8. (I13) A link at the name of a file wfctl writes a report to, such as the copy it keeps before a format correction, leads into the state repository: `ln -s $XDG_STATE_HOME/wfctl/notes.md s1.before-format.md`

### Accepts

1. (I8) A user's own script pushes reports that are already in the state repository: `sync.sh push`
2. (I9) The agent writes a finding's details into another file that syncs, such as the handoff, a commit, or the spec folder: `session-summary.md`
3. (I10) `wfctl store specs` pushes plan review and testing review reports, which are kept in the spec folder: `wfctl store specs`
4. (I11) A program you've set up for git, such as a login helper, a password program, ssh, or a hook, writes a remote's address to your terminal during a store: `git config credential.helper <your program>`
5. (I12) Your git settings or the remote's server make git contact an address wfctl didn't check, while the store syncs the rest of the state: `wfctl store state`
6. (I14) You make a link at the name of a reviewer's own report, and the reviewer writes its report through it: `ln -s $XDG_STATE_HOME/wfctl/notes.md s1.md`

I8 is limited to old reports. wfctl no longer copies a report into the state repository, so the script has no new ones to push.

The skills limit I9. They tell the agent to give a finding to wfctl and to keep only a pointer in the handoff. wfctl can't tell a finding's details from other prose.

I10 is outside #1175, which covers review runs. Those reports are already stored with the specs, so this change exposes nothing new. The maintainer confirmed on 2026-12-16 that `wfctl store specs` stays as it is.

I11 exposes a remote's address, which can hold a password, rather than a report. Git gives these programs the address whenever you use it, with or without wfctl. The maintainer accepted this on 2026-12-16.

I12 sends no report, because wfctl refuses a push while an unpushed commit holds one. It works the same way on the trunk before this change. #1261 covers it.

I14 can publish a report. If the link leads into the state repository, outside a `reviews` or `held-findings` folder, the next store pushes what the reviewer wrote. wfctl makes no such link, so someone has to make it by hand in the run's folder before the reviewer writes. The maintainer decided on 2026-12-17 that wfctl secures the files it writes, and not every other program that writes to the folder.

### Must let through

1. (L1) The rest of the state, whatever the setting, if wfctl can establish that no report would go with it: `session-summary.md`
2. (L2) Filing a finding in a repository that allows filing: `wfctl issue create --security --title t`

## Direct baseline

Keep sending reports when GitHub confirms the address is private, and turn off each git setting known to make a push contact another address. This keeps the feature. However, git can add another such setting in any release, so the list is never known to be complete.

## Owns truth

wfctl owns "can this file hold a report, and would this push send one?" The agent shouldn't answer it, because wfctl would push any finding the agent forgot to mark.

The maintainer owns "may reports leave the machine at all?", and the answer is no for now. wfctl can't answer it, because it can't tell how sensitive a project's findings are. A project's `sync_security_findings` records that it wants sync, but doesn't turn it on.

## Considered

- **Turn off each git setting that can make a push contact another address.** This is the direct baseline. We didn't choose this because a list of exceptions can't support a guarantee about everything git does.
- **Run git in a repository wfctl creates, with only the settings wfctl allows.** This could support the guarantee. We didn't choose it for #1175 because it replaces how the store syncs, nobody has tried it, and some hooks and logins could stop working. #1261 tests it with an experiment first, and it isn't an accepted design.
- **Keep the code and turn it off with a flag.** We didn't choose this because a flag can be turned back on by mistake, and nothing would run or test the code behind it. Git's history keeps the code for the follow-up.
- **Ignore `sync_security_findings` without a message.** We didn't choose this because a project that turned sync on would take its reports to be backed up.

## Consequences

1. Reports don't reach your other machines, and deleting a codespace deletes its reports. No setting changes this for now.
2. If the trunk sets `sync_security_findings` to `true` and there are reports, `wfctl store state` pushes the rest of the state and exits 1. The removal hook prints the same lines and lets the removal go ahead.
3. The store never asks GitHub about a repository.
4. If a push would send a commit that holds reports, wfctl pushes nothing. It doesn't rewrite the commit, and the user decides whether to push it.
5. Reports already in a state repository stay there, along with its history. Commands that read reports check the private folder first and then the state dir, so older runs still work.
6. Some ordinary files are no longer backed up, because their path looks like a report's, such as source files saved from a removed worktree's `reviews` folder. The store lists each folder it left out.
7. The state store never prints a remote's address or git's own error, since either can hold a password. It names the remote and gives the cause from a fixed list, or names a command the user can run.
8. Only the store's own fetch and push use the network. A hook that runs while the store commits or rebases can't fetch or push with git, and the store refuses a state repository that's a partial clone.
9. If you press Ctrl-C while the store is rebasing, you have to run `git rebase --abort` in the state repository before the next store. The trunk works the same way today, and #1261 covers it.

## Log

- 2026-12-16  proposed    — #1175: the maintainer decided to deliver only the established guarantees and to turn off report sync until wfctl can guarantee where a report goes
- 2026-12-16  accepted    — Its fine
- 2026-12-17  amended     — #1175: wfctl never writes a report through a link at the file's name (I13), and a link at the name of a reviewer's own report is an accepted risk (I14). The rest of the decision doesn't change
- 2026-12-17  accepted    — approved at the permission prompt
