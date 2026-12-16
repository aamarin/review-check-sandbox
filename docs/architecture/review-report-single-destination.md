---
status: superseded
supersedes: review-report-sync-opt-in
diagram: data-flow
governs: evidence-and-derivation, session-continuity, design-method, consumer-repo
---

# Review reports sync to one private push address

## Decision

Review reports and held security findings stay on the machine where they were written. wfctl sends them to the state repository's upstream only if the trunk's `wfctl.json` sets `sync_security_findings` to `true`, the push would reach exactly one address, and GitHub confirms that address is private.

wfctl keeps these files in a private folder outside the state repository, `$XDG_STATE_HOME/wfctl-private/<project>/<branch>`. wfctl picks the folder, creates it so only the user can read it, and tells each reviewer where to write. If every check passes, `wfctl store state` copies this project's files into the state repository and pushes them. If one fails, the reports stay on the machine and wfctl prints why.

wfctl pushes only to the exact address it checked. It doesn't let git look the address up again. If the push addresses change after the check, wfctl pushes nothing, keeps the reports on the machine, and says why.

wfctl pushes the rest of the state only if it can establish that no report would go with it, including one committed earlier. If it can't, it refuses that push and says why.

wfctl decides whether a file in the state repository can hold a report from the file's path alone. Any file under a folder called `reviews` or `held-findings` counts as a report, at any depth and in upper or lower case. The only exceptions are the files that hold just commits and counts, such as a run's `run.json`. Nothing else on disk changes the answer. For example, `shared/reviews/security/runs/001/s1.md` stays on the machine, even though an older wfctl wrote it there with `WFCTL_STATE_DIR` set.

wfctl decides whose report a private file is from marks that it wrote. Each checkout has an ID, kept in its Git folder, and wfctl leaves a file named by that ID in the `.written-by` folder of each private folder it writes to. The store sends a report only if every folder that could be the branch's holds this checkout's mark and no other.

A file that stays isn't deleted or moved. The store prints why it stayed and the folder it's in.

`sync_security_findings` is a separate setting from `file_security_findings`, which still controls only the tracker. Both are off by default, and turning one on doesn't turn on the other.

## Boundary

![Review reports leave the machine only if the trunk allows it and GitHub confirms the only push address is private.](drawings/review-report-single-destination-data-flow.svg)

A solid arrow is a call or a write, and a dotted arrow is a value wfctl reads on each run. The red edge is a branch that turns sync on in its own `wfctl.json`, which wfctl never reads for this. Each marker is a form from the threat model: a green circle is caught, a dashed amber circle is accepted, and a blue square is let through.

## Context

Currently, a user whose state repository is public publishes every security finding a review raises, fixed or not. Each reviewer writes its report to `reviews/<group>/runs/<run>/<id>.md` in the state dir. `wfctl store state` then stages the state repository with `git add -A` and pushes it, and the worktree removal hook does the same without the user typing a command.

Filtering the reports out of `wfctl store state` isn't enough, for two reasons:

1. A user can push the state repository without wfctl. The maintainer's `sync.sh` script runs `git add --all` and pushes when a Claude session ends.
2. One state repository holds several projects. A store run from one project commits every project's files, so one project's setting could release another project's reports.

#1167 tried a private folder that the agent wrote to (`private-findings-stay-local.md`, rejected). Because the agent chose the location and wfctl checked it only afterward, review found eight ways to point the write back into the state repository.

The maintainer then decided on 2026-12-14 that local storage is the default, that sync and public filing are authorized separately, and that wfctl enforces both. On 2026-12-15, the maintainer decided that a remote counts as private only if GitHub confirms it, and that every reviewer report is sensitive.

`review-report-sync-opt-in.md` recorded those decisions and let reports sync to several addresses if GitHub confirmed each one. Plan reviews then found that one address can take the reports while another refuses them, and that a new, empty address receives every old report in the history. On 2026-12-15, the maintainer limited report sync to one address.

## Threat model

### Defends against

The control stops review reports and held findings from reaching a remote that the maintainer didn't allow, or one that GitHub doesn't confirm is private, and from going to more than one push address. This can happen by accident, since the store runs on its own when a worktree is removed. The control also stops an agent that turns sync on from its own branch, by mistake or because a document told it to.

The control covers only the pushes wfctl makes. It doesn't stop another program that pushes the state repository, or an agent that writes a finding's details to some other file. It also doesn't stop an agent that sets out to fake the trunk or GitHub's answer, because the agent runs as the same user as wfctl.

### Must keep catching

1. (I1) The trunk doesn't set `sync_security_findings`, and the store runs from the command or at worktree removal: `wfctl store state`
2. (E1) The branch turns the setting on in its own `wfctl.json` while the trunk doesn't: `"sync_security_findings": true`
3. (I2) The trunk's setting isn't `true` or `false`, or wfctl can't read the trunk's file or find a default branch on `origin`: `"sync_security_findings": "yes"`
4. (E2) The agent moves the clone's default branch to the branch it has checked out: `git remote set-head origin <branch>`
5. (I3) GitHub doesn't confirm the remote is private, because the remote is public or internal, isn't on GitHub, uses an SSH alias, or the lookup fails: `git remote set-url origin git@gitlab.com:o/r.git`
6. (I4) The remote has more than one push address, whatever GitHub says about each one: two `pushurl` lines for `origin`
7. (I5) An unpushed commit already holds reports that fail either check: `git commit -m "store state"` from an older wfctl
8. (I6) A report is in the state repository, staged or not, and wfctl didn't copy it there: `git add wfctl/1175-x/reviews/security/runs/001/s1.md`
9. (I7) The store runs from a project that allows sync, while the machine also holds another project's reports: `$XDG_STATE_HOME/wfctl-private/other/41-y/reviews/security/runs/001/s1.md`
10. (I8) A pinned state dir or a link puts the private folder inside the state repository: `WFCTL_STATE_DIR=$XDG_STATE_HOME`
11. (I13) A push address lacks commits that hold old reports, so pushing the rest of the state would send them too: `git remote set-url --add --push origin https://github.com/o/public.git`
12. (I14) The push addresses, or git's rules for rewriting them, change after wfctl checks them: `git config url.https://github.com/o/public.git.pushInsteadOf https://github.com/o/private.git`
13. (I15) A submodule of the state repository holds reports, and git's settings tell a push to send the submodule's commits too: `git config push.recurseSubmodules on-demand`

### Accepts

1. (I9) A user's own script pushes reports that are already in the state repository, without checking the remote: `sync.sh push`
2. (I10) The agent writes a finding's details into another file that syncs, such as the handoff, a commit, or the spec folder: `session-summary.md`
3. (T1) The agent points the remote at a different private repository: `git remote set-url origin https://github.com/o/other-private.git`
4. (E3) The agent rewrites its local copy of the trunk to a commit that turns the setting on: `git update-ref refs/remotes/origin/main <commit>`
5. (S1) The agent fakes GitHub's answer, using its own `gh` or an SSH setting that sends `github.com` to another host: `PATH=./fake:$PATH wfctl store state`
6. (I11) A collaborator reads the reports, or the owner makes the repository public after the push: `gh repo edit --visibility public`
7. (I12) `wfctl store specs` pushes plan review and testing review reports, which are kept in the spec folder: `wfctl store specs`
8. (I16) A program you've set up for git, such as a login helper, a password program, ssh, or a hook, writes a remote's address to your terminal during a store: `git config credential.helper <your program>`

I9 is a known limit, because wfctl can't check a push that another program makes. Reports are in the state repository because wfctl copied them while sync was allowed, or because an older wfctl wrote them there. With sync off, new reports never enter the state repository, so the script has no new ones to push. With sync on, the script can push the copies to a remote that has since become public. The maintainer knew about this limit when they approved the behavior.

The skills limit I10. They tell the agent to give a finding to wfctl and to keep only a pointer in the handoff. wfctl can't tell a finding's details from other prose.

T1, E3, and S1 take deliberate steps, and wfctl can't stop a program that runs as the same user. `security-findings-filing-opt-in.md` accepts the same gap as E3 for its own setting. In T1, the changed address stays in the repository's config, where the user can see it.

I11 is the user's choice, since they control who can read the repository. wfctl can't take back a report once it's pushed.

I12 is outside #1175, which covers review runs. Those reports are already stored with the specs, so this change exposes nothing new. The finding records that #1182 adds to the spec folder leave out a security finding's details, as `finding-records-beside-reports.md` requires.

I16 exposes a remote's address, which can hold a password, rather than a report. Git gives these programs the address whenever you use it, with or without wfctl. An earlier version gave everything the store started no terminal. As a result, Ctrl-C didn't reach git, and a signing key couldn't ask for its password. The address shows only on your own terminal, so it matters most when that terminal is shared or recorded. wfctl never prints it or saves it. The maintainer accepted this on 2026-12-16.

### Must let through

1. (L1) The rest of the state, whatever the setting or the remote, if wfctl can establish that no report would go with it (I5, I13): `session-summary.md`
2. (L2) This project's reports, if the trunk allows sync, there's one push address, and GitHub confirms it's private: `wfctl store state`
3. (L3) Filing a finding in a repository that allows filing but not sync: `wfctl issue create --security --title t`

## Direct baseline

Keep the reports in the state dir, and have `wfctl store state` leave them out of `git add` unless both checks pass. This moves no files, so every command that reads reports keeps working. However, the user's own script still pushes the reports while sync is off, which is the exposure described in #1175.

## Owns truth

The maintainer decides whether a project's review reports can leave the machine, by merging `sync_security_findings` into the trunk. wfctl can't decide this, because it can't tell how sensitive a project's findings are. The agent shouldn't decide it, since the agent writes the branch under review.

GitHub determines whether a remote is private. wfctl asks before it copies the reports, and again right before it pushes. The trunk can't answer this, because each contributor has their own state repository. A statement from the user isn't enough, because it goes stale when the repository's visibility changes, and an agent with a shell could write it.

wfctl determines which files are sensitive: every reviewer report, every file built from one, and every held finding. Its commands write them only under `reviews` and `held-findings`, so the path is enough to tell. The agent shouldn't decide this, because wfctl would push any finding the agent forgot to mark.

wfctl also determines which checkout wrote a report, from the marks. The path can't show this, because two checkouts with the same folder name share a private folder, and only one of them may allow sync.

## Considered

- **Filter the reports out of the store.** This is the direct baseline. We didn't choose this because a push made without wfctl skips the filter.
- **Exclude the reports in the state repository's `.git/info/exclude`.** This would cover the user's script too, and no files would move. We didn't choose this because a rule in the user's `.gitignore` can override it. If the line goes missing, the reports are pushed with no error.
- **Let the user declare that a remote is private.** This would support GitLab and other hosts. We didn't choose this because an agent could forge the declaration, and it would still say "private" after the repository became public. We can add it later without changing the setting.
- **Send reports to several private addresses.** We didn't choose this because one address can take the reports while another refuses them, and the user then has to bring the two back in step by hand. We can reconsider it once someone shows a need for it.
- **Use one setting for sync and filing.** We didn't choose this because backing up a finding privately and publishing it are different permissions. Repositories also rely on what `"file_security_findings": true` means today.
- **Use the files around a report to tell where a branch's name ends.** This would back up the state of a branch such as `a/reviews/b`. We didn't choose this because those files can change after a report is committed, and the store would then push it.
- **List the places a report can be.** This would keep fewer ordinary files on the machine. We didn't choose this because wfctl would push a report from any place the list left out.
- **Encrypt the reports and sync them to any remote.** We didn't choose this because every machine would need the key, and an agent that can read the key can read the reports.

## Consequences

1. With sync off, reports don't reach your other machines, and deleting a codespace deletes its reports. To keep today's behavior, a repository turns sync on.
2. If your state repository isn't on GitHub, or pushes to more than one address, its reports can't sync.
3. If the trunk doesn't allow sync, the reports stay and the store still succeeds. If the trunk allows sync but there's more than one push address, or GitHub doesn't confirm the one there is, `wfctl store state` pushes the rest of the state and exits 1. The removal hook prints the same line and lets the removal go ahead.
4. If a push would send a commit that holds reports, other than the one wfctl just built for them, wfctl pushes nothing, because a push sends every file in the commit. This covers a commit the fetch address already has and a push address doesn't. It also covers a push address wfctl can't read while the history holds reports. wfctl doesn't rewrite the commit, and the user decides whether to push it.
5. Reports already in a state repository stay there, along with its history. wfctl never deletes or rewrites them, and it tells the user that the setting doesn't take them back. Commands that read reports check the private folder first and then the state dir, so older runs still work.
6. Files built from a report move with it: the copy kept before a format fix, `findings.json`, and the brief for the next round. `run.json` stays in the state dir, since it lists only the reviewers and the commits. `wfctl relay`, `wfctl measure`, `wfctl review check`, and `wfctl review findings` use the new location.
7. A wfctl command saves each held finding in the private folder. Previously, the agent told the maintainer in the conversation and wrote the details nowhere.
8. wfctl adds a `.gitignore` at the top of the private folder that ignores everything below it, so a dotfiles repository at `$HOME` doesn't commit the reports.
9. The state store never prints a remote's address or git's own error. An address can hold a password anywhere, and git, ssh, or a hook can repeat it in a changed form, so no search of the text is sure to find it. The store names the remote or the push address's position, such as `push address 2 of 3 for origin`, and gives the cause from a fixed list. If it can't tell the cause, it says so and names a command the user can run in their own terminal. The trade-off is that the user looks up the address and git's error themselves. This covers what wfctl prints, and git's own question for a login, which wfctl turns off. It doesn't cover the programs you've set up for git, as I16 says. They keep the terminal, so a signing key or a hook can still ask you a question. The maintainer decided on 2026-12-16 that the store prints no address and no error from git.
10. A store run from the trunk's own checkout keeps the reports local, because wfctl can't tell that checkout from E2. `security-findings-filing-opt-in.md` has the same limit.
11. Some ordinary files are no longer backed up, because their path looks like a report's. These are source files saved from a removed worktree's `reviews` folder, and the handoff and other state of a project or branch with `reviews` or `held-findings` in its name, such as `reviews/x`. The reports of such a branch still sync if every check passes. The maintainer accepted this on 2026-12-16, since a file that stays can still be sent and a pushed report can't be taken back.
12. If you copy or rename a report into a folder with another name, wfctl can't recognize it and pushes it with the rest of the state. No wfctl command does this.
13. If a mark is missing or names another checkout, the reports stay. Moving a checkout to another disk changes its ID, so the reports it wrote before the move stay too.
14. Only the store's own fetch and push can use the network, and they go only to an address it has checked. Every other git call is offline, for two reasons. In a partial clone, git downloads a file it lacks in the middle of an ordinary call. `git add` also looks inside a submodule, which can do the same from its own remote. This has three costs:
    1. If the project is a partial clone that lacks the trunk's `wfctl.json`, reports stay on the machine until you run the command wfctl names.
    2. The store refuses a state repository that is itself a partial clone, and says how to convert it.
    3. A hook that runs while the store commits or rebases can't fetch or push with git. A pre-push hook still can.

## Log

- 2026-12-15  proposed    — #1175: the maintainer limited report sync to one push address, and the rest of the state is pushed only if wfctl can establish that no report goes with it
- 2026-12-15  accepted    — Andre, in the #1175 session on 2026-12-15, after the plan review: reports sync to one verified push address · drawing drawings/review-report-single-destination-data-flow.svg sha256:158f9e9f2b7c
- 2026-12-16  amended     — #1175: says how wfctl tells a report by its path and whose it is by the marks, names the ordinary files that stay, says the store prints no address and no error from git, and keeps every call but its own fetch and push off the network. The threat model adds I15, which is caught, and I16, which the maintainer accepted. The decision doesn't change
- 2026-12-16  superseded  — by review-reports-stay-local
