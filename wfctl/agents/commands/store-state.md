---
description: Commit and push the state dir by running `wfctl store state` once and reporting what it printed. Use only when the user asks to store, push, or back up the wfctl state, such as "push up the state repo". Never start it on your own.
---

## User Input

```text
$ARGUMENTS
```

Read what the user typed as part of the request.

## 1. Before the store

One command does the whole store, `wfctl store state`. It commits and pushes the
session state of every worktree on this machine, not only this one. If
`WFCTL_STATE_DIR` is set, or this branch's state dir is its own repository, it
covers only that folder. If you don't know whether either one applies, go by
every worktree.

Read what the user asked for before you run it:

1. They asked for a backup and set no limit on it. Tell them what the store
   covers, then run it without waiting for a reply.
2. They asked for only one worktree's state, or some other part of it. Do not
   run the store yet, because it would push more than they asked for. Explain
   that wfctl can't store only that part, ask whether to store all of it, and
   stop. Run the store only after the user says yes. wfctl's auto-approve isn't
   that yes. Do not suggest another way to push only that part, such as setting
   `WFCTL_STATE_DIR` to that worktree's folder. wfctl commits nothing from a
   folder inside a larger repository, so that usually stores nothing.

Run nothing else that writes to the state repository. Do not run `git add`,
`git commit`, or `git push` there yourself, because wfctl first checks whose
repository it is, and a command run by hand skips that check.

## 2. Run the store

```bash
wfctl store state
```

Wait for it to finish before you report. A slow remote can take a few minutes,
so give it the longest time limit your host allows. A second store must never
start while the first one is running. If the host stops it first, say you can't
tell whether the state is backed up, and leave the next step to the user.

Repeat the output word for word. Then tell the user which of these it is:

1. The output starts with `✓` and names the remote branch, such as
   `origin/main` or "the upstream branch", the command exits 0, and there's no
   other line, except one that says review reports are "still in the state
   repository". The state is backed up. Then say whether this store added
   anything. If the line says the store committed or pushed something, say this
   store made a new backup. If it says "state is stored", say the state was
   already stored and this store added nothing new.
2. The output starts with `✓` and names the remote branch, but the command exits
   1 or prints any other line. Say the remote has what the store sends, and do
   not call the state backed up.
3. The output starts with `✓` and names no remote branch. Nothing was waiting
   to be stored, so claim nothing about a backup or a remote.
4. The output starts with anything else, including output you don't recognize.
   The state isn't backed up, even when the command exits 0. If the output says
   there was nothing to store or nothing was committed, say nothing was stored.

Whichever it is, tell the user what every later line means. A file that stayed
on this machine can be the only copy. Review reports still in the state
repository are the opposite case. An older wfctl committed them, so they can
already be on the remote.

For outcomes 1 and 2 above, add that the store never sends wfctl's private
folder, which holds review reports and held security findings. Also say that if
any folder in the state dir is its own Git repository, the backup doesn't include
that folder's files. The store usually prints nothing about either one, so its
output can't tell you whether there is such a folder. Do not say that nothing was
left out.

Leave any step the output suggests to the user, such as deleting a lock file or
storing again. Do not run the store again, and do not push another way.

## 3. When your host refuses the command

The store pushes to a remote, so your host can refuse to run it. Then wfctl
never started, and there is no output to repeat. Tell the user what the host
said, that the state isn't backed up, and that they can run `wfctl store state`
in their own shell. Then stop. Do not push another way, such as with `git push`
or another client, and do not record the refusal with wfctl.
