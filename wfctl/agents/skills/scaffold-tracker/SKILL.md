---
name: scaffold-tracker
description: Author a new issue-tracker backend for `wfctl issue` by generating a `.agents/trackers/NAME.json` verb→command map. Use when a repo uses a tracker other than GitHub (e.g. a private Jira CLI) and needs the session skills to reconcile against it.
---

# Scaffold an issue-tracker backend

`wfctl issue <verb>` delegates issue operations to a backend. The GitHub backend
is built into wfctl and updates with it. Any other backend is defined per repo by
`.agents/trackers/<name>.json`, and this skill authors one for any other tracker
(a private Jira CLI, Linear, a custom script) so the session skills work
unchanged.

## The verb contract

The session skills speak the standard verbs below. A backend implements the
subset it supports — the presence of a verb key is its declaration, so a backend
cannot lie about what it can do.

The table is the list. Nothing here or in the steps restates how many there are:
a count written beside a table is a second copy of it, and the copy is what goes
stale — which it did, one release after `start` and `stop` were added.

| Verb      | Meaning                     | Params available for `{...}` substitution |
|-----------|-----------------------------|-------------------------------------------|
| `list`    | list open issues            | (none)                                    |
| `view`    | show one issue              | `{id}`                                     |
| `close`   | close an issue with comment | `{id}`, `{comment}`                        |
| `comment` | comment on an issue         | `{id}`, `{body}`                           |
| `create`  | open a new issue            | `{title}`, `{body}`                        |
| `label`   | add/remove a label          | `{id}`, `{action}` (add\|remove), `{label}`|
| `edit`    | change an issue's title or body, one field per call | `{id}`, `{field}` (title\|body), `{value}` |
| `labels`  | list one issue's labels      | `{id}`                                     |
| `label-events` | when one label was added and removed | `{id}`, `{label}` (both required) |
| `fields`  | one issue's attributes, as JSON | `{id}`                                  |
| `content` | one issue's title and body, as text | `{id}`                              |
| `state`   | whether an issue is open     | `{id}`                                     |
| `start`   | work on an issue has begun  | `{id}`                                     |
| `stop`    | work on an issue has stopped| `{id}`                                     |
| `parent`  | one issue's parent, one line | `{id}`                                    |
| `search`  | find open and closed issues matching some words, one line per match | `{query}` (required), `{limit}`; exit 3 for partial results |
| `attach`  | upload a drawing and write the body that references it | `{id}`, `{file}`, `{alt}`, `{body_file}` (all required) |

Each verb maps to an **argv list** (never a shell string). `{name}` placeholders
are substituted per-token from the CLI options, so free text like a comment body
is always one inert argument — no shell injection, no quoting to get right.
Substitution is within-token, so `"--{action}-label"` becomes `--add-label`.

`edit` takes all three of `{id}`, `{field}`, and `{value}`, and `wfctl
tracker-check` reports an `edit` that leaves one out. wfctl calls it once for
each field the caller passes, title first, with `{field}` set to `title` or
`body`, so `"--{field}"` becomes `--title` or `--body`. If your tracker's flags
aren't named `--title` and `--body`, such as Jira's `--summary`, point the verb
at a script shipped beside your config that maps the field name to your own
flag: `["bash", ".agents/trackers/jira-issue-edit.sh", "{id}", "{field}",
"{value}"]`. A template that writes `{value}` to one fixed flag would put the
body over the title when both are given.

`search` takes `{query}`, and `wfctl tracker-check` reports a `search` that
leaves it out, since a search without the words returns issues unrelated to
them. Pass `{limit}` through as well: wfctl always fills it with a whole number
of 1 or more, and reads a page that reaches it as possibly incomplete. Search
open and closed issues in the current repository or project only, and print
one line per match with the issue's key first, then its state and title, such
as `#127 closed Budget cents round down`. Print nothing when nothing matches,
and exit 0. Exit 3 when your tracker reports partial results or more matches
exist than you printed, and any other non-zero status when the search fails.
wfctl reports exit 3 as `incomplete` and every other failure as `failed`, and
it never reads either as "no match". If your query language puts the words
inside a quoted string, point `search` at a script that removes quotes and
operators from them first, as `github-issue-search.sh` drops `repo:` words.
Otherwise a word such as `x" OR project = OTHER` widens the search past your
project. An unverified Jira example, for a script that does this, is
`["bash", "{backend_dir}/jira-issue-search.sh", "{query}", "{limit}"]`, running
`jira issue list --jql "project = KEY AND text ~ \"$words\"" --paginate
"0:$limit" --plain`.

`labels` must print **one label per line and nothing else** — it is read by a
program rather than by a person. Point it at whatever produces that (`--jq` for
`gh`, a script for a backend with no such flag); do not point it at a command
whose human-readable output happens to contain the labels somewhere. A backend
that cannot produce the list leaves the verb out.

`fields` must print **one JSON object and nothing else**, whose values are
scalars or arrays of scalars. The key names are yours — wfctl neither supplies
nor validates them, so a tracker with topics and hashtags reports topics and
hashtags. What it must not return is an object, or an array of them: comparing
two of those means knowing which key inside identifies one, and that key is your
vocabulary living inside wfctl. Flatten before you hand it over (`--jq` for
`gh`), and wfctl reports a payload that did not as a problem with this file.

`fields` and `labels` overlap and are both kept; a backend may declare either,
both, or neither.

`state` must print **exactly one of `open`, `closed`, or `missing`** and exit 0.
Those are wfctl's words, not your tracker's; map your vocabulary onto them, so a
Jira `Done` prints `closed`. `wfctl start` reads it in a linked worktree to
decide whether a session may open, and refuses on `closed` and `missing`.

1. `missing` means the tracker has no issue by that key, including a key that
   names something other than an issue, such as a pull request.
2. Anything else, a non-zero exit, or no answer within 15 seconds is read as no
   answer, and `wfctl start` warns and opens the session anyway.
3. Print `missing` only when you can positively recognise the tracker saying so.
   When a missing issue and a failed request look the same, exit non-zero. A
   false `missing` refuses a session on an issue that is open, where a false
   "no answer" only warns.

A backend that cannot tell leaves `state` out, and `wfctl start` checks the
branch's key alone. The GitHub backend's `state` is a script for the reason in
rule 3: `gh` exits 1 alike for an unknown number and a dead connection, and only
its error text tells them apart.

`content` prints **the issue's title and body and nothing else**: the title,
a blank line, then the body. A test plan hashes this output to tell when the
issue's text changed, so leave out every other field, such as labels, links,
assignees, or a comment count. Any of those can change while the text stays
the same, and the plan would then read as stale. Print plain text rather than
JSON, so an upgrade to the tracker's client doesn't change the hash by
reformatting it. A tracker that can't print the two fields alone leaves the
verb out.

`attach` uploads one drawing, an SVG, PNG, GIF, or JPEG file, to an issue
that exists. It writes the body in `{body_file}` to the issue, with the
body's reference to `{file}` rewritten to the uploaded copy's full URL,
such as `https://...`, and `{alt}` as the alt text. wfctl reads a reference
with no URL scheme as a local file that didn't upload, so a path such as
`/uploads/flow.svg` reports `not-shown`. The GitHub backend does both with `gh issue edit {id}
--body-file {body_file} --attach {file}#{alt}`. wfctl checks the file and the
reference before it calls `attach`, and afterward reads the body back through
`content` to see whether the drawing shows. A backend that maps `attach`
without `content` is refused as unsupported, since wfctl can't tell whether
the upload worked. Exit non-zero when the upload fails.

`wfctl issue create --attach` files the issue first and then attaches to it,
so it relies on two things from your other verbs:

1. `create` prints the new issue's reference as its first line, in a form
   your `attach` and `content` take as `{id}`, such as its URL or its key.
   Print anything else, such as a board notice, after that line.
2. `content` prints the title, a blank line, and then the body, as above.
   wfctl reads everything after the first blank line as the body.

`parent` prints **one line naming the issue's parent**, such as an epic, or
nothing and exit 0 when the issue has none. `wfctl status --session` prints the
line as written and never parses it, so the words are the backend's own. Exit
non-zero only when the backend couldn't find out; the report then prints
`Parent: failed`, which a reader can tell apart from `Parent: none`. A tracker
with no parent concept leaves the verb out, and the report prints
`Parent: unsupported`.

`label-events` prints one line per change to `{label}` on the issue, oldest
first: `labeled` or `unlabeled`, a tab, and the time, such as
`2026-12-10T01:31:55Z`. Print nothing and exit 0 when the label was never added,
and exit non-zero when the history couldn't be read. `wfctl measure` counts only
the time the `measure` label was on. A tracker that doesn't record label history
leaves the verb out, and nothing is then collected automatically.

`start` and `stop` are events, not values: they say *when*, and the backend
decides what that means. wfctl wires them into worktree creation and removal, so
neither takes a status to write — a board name in the caller would make every
consumer of this contract know one tracker's column vocabulary. Where the
tracker has no board at all, leave both out; the caller carries on.

A verb whose backend needs more than one call is still one argv. Point it at a
script the backend ships beside its config and pass `{id}` as an argument rather
than building a shell string — the GitHub backend's `start` does exactly that,
because setting a Projects v2 column takes a query for the item id and then a
mutation, and `gh` has no by-issue-number form of the write.

`start` and `stop` are also the two verbs whose id defaults to the issue key on
the current branch, since the worktree hooks that call them have no other issue
in mind. Nothing else defaults: `wfctl issue close` with no id would close the
wrong thing.

## Optional: `changes` (PRs / patchsets)

`wfctl change` lists/views code changes through a **parallel `changes` section**,
so PRs (GitHub) and patchsets (Gerrit) share one abstraction. Same argv-list
rules; these verbs:

| Verb     | Meaning                          | Params |
|----------|----------------------------------|--------|
| `list`   | list open changes                | (none) |
| `view`   | show one change                  | `{id}` |
| `fields` | one change's attributes, as JSON | `{id}` |
| `branch` | the branch's open change, one line | `{branch}` |
| `content` | one change's title and body, as text | `{id}` |
| `attach` | upload a drawing and write the body that references it | `{id}`, `{file}`, `{alt}`, `{body_file}` (all required) |

```json
"changes": {
  "list": ["gh", "pr", "list", "--state", "open", "--author", "{me}"],
  "view": ["gh", "pr", "view", "{id}"],
  "fields": ["gh", "pr", "view", "{id}", "--json", "labels,assignees,milestone",
             "--jq", "{labels:[.labels[].name],assignees:[.assignees[].login],milestone:(.milestone.title//null)}"]
}
```

`view` and `fields` answer different readers. `view` prints whatever your client
shows a person; `fields` is parsed by `wfctl change check`, which compares a
change's attributes against the issue it answers to. Declare `fields` on both
sections or on neither — a check with only one side has nothing to compare.

`branch` prints **one line naming the branch's open change, its check state,
and its count of unresolved review threads**, or nothing and exit 0 when the
branch has no open change. An unresolved thread is one that isn't resolved,
whether or not it has a reply. Print at most one change: count only changes from
this repository, not from a fork whose branch has the same name, and print the
most recently updated one when more than one counts. `wfctl status --session`
prints the line as written, so the backend chooses the words, such as
`#712 Session report · checks: failing · 2 unresolved review threads`.

`attach` and `content` follow the same rules as the issue verbs, and
`wfctl change attach` needs both. `content` prints the change's title, a
blank line, and its body, and the attach reads the body back from it.
GitHub maps them to `gh pr edit` and `gh pr view {id} --json title,body`.

`check` is **not** a verb you declare. `wfctl change check` is wfctl's own, and a
config naming it is rejected.
Gerrit example — `"list": ["ssh","gerrit","gerrit","query","status:open","owner:{me}"]`.
Omit the whole section if the backend has no change concept.

## Optional: `identity` and `{me}`

To scope a `list` (issues or changes) to the current user, set a top-level
`identity` string and use `{me}` in the command. wfctl fills `{me}` from
`identity` for every verb. Each backend keys on what it needs:

```json
"identity": "@me"        // GitHub: @me · Gerrit: "self" or your email
```
`"--author", "{me}"` → `--author @me`; `"owner:{me}"` → `owner:self`. A command
that uses `{me}` with no `identity` set is skipped with a warning and never
runs, so set `identity` whenever any command references `{me}`.

## Optional: `key_pattern`

wfctl derives the issue key from the branch name (`{key}-{slug}`) to label the
session and find the branch's spec folder. The default shape is `\d+` — a plain
GitHub issue number. If this tracker's keys are **not** plain numbers (e.g. Jira
`PROJ-123`, Linear `ENG-42`), add a top-level `key_pattern` — a regex, anchored
at the start of the branch, matching just the key:

```json
"key_pattern": "[A-Z]+-\\d+"
```

The slug is optional and may follow with a `-` or `_`. Omit `key_pattern` for a
numeric tracker; an invalid or missing value falls back to `\d+`.

## Steps

1. **Ask for the tracker name** (lowercase, e.g. `jira`, `linear`). The file will
   be `.agents/trackers/<name>.json`. Don't use `github`: that name always runs
   the backend built into wfctl, so a `github.json` here is never read.

2. **Ask which of the verbs in the table above this backend supports** — every
   row, not the ones that look familiar. Only include verbs the backend can
   actually do; omit the rest, and `wfctl issue` skips what is unsupported.

   `start` and `stop` are the two most often skipped, because they are the two
   that describe an event rather than an operation the tracker's CLI names. Ask
   for them anyway: a backend that leaves them out gets worktree hooks that
   no-op, on a tracker that may well have had a board all along.

3. **For each supported verb, ask for the concrete command** as an argv list,
   using the `{...}` placeholders from the table above where the backend needs
   them. Example, for a Jira CLI invoked as `jiractl`:
   - `view`  → `["jiractl", "show", "{id}"]`
   - `comment` → `["jiractl", "comment", "{id}", "--message", "{body}"]`
   - (a tracker may map `{id}` onto its own key format, e.g. `PROJ-{id}`)

4. **Write** `.agents/trackers/<name>.json`:
   ```json
   {
     "verbs": {
       "view": ["jiractl", "show", "{id}"],
       "comment": ["jiractl", "comment", "{id}", "--message", "{body}"]
     }
   }
   ```

5. **Validate before finishing.** A malformed config does not crash `wfctl issue`
   — it *silently disables the tracker* (the loader treats invalid JSON as "no
   config" and every verb no-ops). So catch problems here:

   ```bash
   wfctl tracker-check <name>
   ```

   It prints `OK: <verbs>` on success, or `INVALID:` with the specific problems
   and a non-zero exit. Fix any reported issue and re-run until it passes. Do not
   silently "fix" a deliberately omitted verb — omission is how a backend declares
   it doesn't support that operation.

6. **Point the repo at it:** run `wfctl install-skills --tracker <name>` (or edit
   the `"tracker"` key in `.wf-skills-manifest.json`) so `wfctl issue` uses this
   backend. Verify with a read-only call, e.g. `wfctl issue view <some-id>`.
