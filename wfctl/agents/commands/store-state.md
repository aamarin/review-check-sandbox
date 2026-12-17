---
description: Commit and push the state dir by running `wfctl store state` once and reporting what it printed. Use only when the user asks to store, push, or back up the wfctl state, such as "push up the state repo". Never start it on your own.
---

## User Input

```text
$ARGUMENTS
```

Read what the user typed as part of the request.

## 1. Before the store

One command does the whole store, `wfctl store state`. By default, it commits and
pushes the session state of every worktree on this machine, not only this one. If
`WFCTL_STATE_DIR` is set, or this branch's state dir is its own repository, it
covers only that folder. If you don't know whether either one applies, say it can
push every worktree's state.

Read what the user asked for before you run it:

1. They asked for a backup and set no limit on it. Tell them what the store
   covers, then run it without waiting for a reply.
2. They asked for only one worktree's state, or some other part of it. Do not
   run the store yet, because it can push more than they asked for. Explain
   that wfctl has no way to pick out only that part, ask whether to store all of
   it, and stop. Run the store only after the user says yes. wfctl's
   auto-approve isn't that yes. Do not suggest another way to push only that
   part, such as setting `WFCTL_STATE_DIR` to that worktree's folder. With that
   setting, wfctl commits nothing if the folder is inside a larger repository,
   so it usually stores nothing.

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

Repeat the output word for word. Then tell the user only what the output shows.
Never call the state backed up, and never say that every worktree is stored or
that nothing was left out. The store doesn't say which folder it covered or list
everything it skipped, so its output can't show any of these, even when it says
the remote "has everything". If the user asks whether everything is backed up, say
you can't tell from the store.

The output is one of these:

1. It starts with `✓` and names the remote branch, such as `origin/main` or "the
   upstream branch". If the line says the store committed or pushed something, say
   this store sent that to the remote branch. If it says "state is stored", say the
   store found nothing new to send. If the command exits 1, say it also reported a
   problem.
2. It starts with `✓` and names no remote branch. Nothing was waiting to be
   stored, so claim nothing about a backup or a remote.
3. It starts with anything else, including output you don't recognize. The state
   isn't backed up, even when the command exits 0. If the output says there was
   nothing to store or nothing was committed, say nothing was stored.

Whichever it is, tell the user what every later line means. A file that stayed
on this machine can be the only copy. Review reports "still in the state
repository" are the opposite case. An older wfctl committed them, so they can
already be on the remote.

For outcome 1, add that this doesn't show a complete backup, and why. The store
never sends wfctl's private folder, which holds review reports and held security
findings. It also leaves out files Git ignores and files in a folder that's its
own Git repository, and it prints nothing about either one.

Leave any step the output suggests to the user, such as deleting a lock file or
storing again. Do not run the store again, and do not push another way.

## 3. When your host refuses the command

The store pushes to a remote, so your host can refuse to run it. Then wfctl
never started, and there is no output to repeat. Tell the user what the host
said, that the state isn't backed up, and that they can run `wfctl store state`
in their own shell. Then stop. Do not push another way, such as with `git push`
or another client, and do not record the refusal with wfctl.
