#!/usr/bin/env bash
# Print a branch's pull request as one line, or nothing when it has none:
#
#   #712 Session report · checks: failing · 2 unresolved review threads
#   merged #1243 Count review rounds per delivery · 2 commits since
#   closed #900 An abandoned attempt
#
# `wfctl status --session` prints this line under `PR:`. wfctl reads only the
# leading `merged` or `closed`, which are wfctl's words rather than GitHub's, so
# a line without one is an open PR, as it was before either word existed.
#
# An open PR wins. With none open, the merged or closed PR that ended last is
# printed, by its `closedAt`, which is also when a merged PR merged. A comment
# updates a PR, so ordering by last update let a comment on an abandoned PR hide
# a newer one that merged. A PR with no close time comes after those with one,
# and ties keep GitHub's order. The PR prints only when its head commit is on
# the branch's own line of commits, its first-parent history. GitHub matches a head branch by name, so a
# PR from another branch of the same name would otherwise be reported. A branch
# reused after its old PR merged starts from a trunk that holds that merge, and
# the old head is then reachable only through the merge's second parent. A
# branch that merges the trunk back in with a merge commit after its own PR
# merged keeps the head on its first-parent line, so its PR still prints. A
# branch with no commits since its PR merged fast-forwards when it pulls the
# trunk instead, and it then points at a trunk commit, the same as a reused
# name does. Git's history can't tell the two apart, so that branch prints
# nothing. The count is the branch's own commits since the PR's head, which
# the PR doesn't carry.
#
# One GraphQL query reads everything the line needs for a PR with up to 100
# review threads. `gh pr list` would take a second call for review threads,
# since it doesn't return their state. An unresolved thread is one whose
# `isResolved` is false, whether or not anyone has replied to it. Open PRs and
# past ones are two lists in that query, so an open PR can't fall off a page of
# more recently updated past ones.
#
# GraphQL returns at most 100 threads a page. When the PR has more, a second
# call pages through all of them and its count replaces the first page's,
# since a PR whose first 100 threads are resolved would otherwise print 0.
#
# GitHub matches a head branch by name alone, so a fork's PR from a branch with
# the same name matches too. `isCrossRepository` drops those. When more than one
# PR is still left, such as two from this branch into different bases, the most
# recently updated one is printed.
#
# `{owner}` and `{repo}` are gh's placeholders, filled from the current
# repository. A non-zero exit is any failure to get an answer, which the report
# prints as `PR: failed`.
set -uo pipefail

branch=${1:-}
if [[ -z "$branch" ]]; then
  echo "usage: github-change-branch.sh <branch>" >&2
  exit 2
fi

query='query($owner: String!, $name: String!, $branch: String!) {
  repository(owner: $owner, name: $name) {
    open: pullRequests(headRefName: $branch, states: OPEN, first: 20,
                       orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes {
        number
        title
        isCrossRepository
        commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }
        reviewThreads(first: 100) { pageInfo { hasNextPage } nodes { isResolved } }
      }
    }
    past: pullRequests(headRefName: $branch, states: [MERGED, CLOSED], first: 20,
                       orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes { number title state headRefOid closedAt isCrossRepository }
    }
  }
}'

threads_query='query($owner: String!, $name: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $endCursor) {
        pageInfo { hasNextPage endCursor }
        nodes { isResolved }
      }
    }
  }
}'

# The checks word is mapped here rather than in wfctl, which reads no tracker's
# vocabulary (`tracker-reads-report-failure`). An open PR prints two lines: the
# first carries what the shell needs to decide on a second call, and the second
# is the PR's part of the output. With no open PR, each merged or closed PR
# prints one line, `past <state> <number> <head>`, a tab, and its title, the
# last to close first. A title is one line, so lines can't run together.
jq_pick='
  ([.data.repository.open.nodes[] | select(.isCrossRepository | not)] | first) as $pr
  | if $pr != null then
      $pr
      | (.commits.nodes[0].commit.statusCheckRollup.state // "NONE") as $s
      | ({SUCCESS: "passing", FAILURE: "failing", ERROR: "failing",
          PENDING: "pending", EXPECTED: "pending", NONE: "none"}[$s] // ($s | ascii_downcase)) as $checks
      | ([.reviewThreads.nodes[] | select(.isResolved | not)] | length) as $open
      | "open \(.number) \($open) \(.reviewThreads.pageInfo.hasNextPage // false)",
        "#\(.number) \(.title) · checks: \($checks)"
    else
      [.data.repository.past.nodes[] | select(.isCrossRepository | not)]
      | to_entries | sort_by([(.value.closedAt // ""), -.key]) | reverse | .[].value
      | "past \(.state | ascii_downcase) \(.number) \(.headRefOid)\t\(.title)"
    end'

picked=$(gh api graphql -F owner='{owner}' -F name='{repo}' -f branch="$branch" \
  -f query="$query" --jq "$jq_pick") || exit 1
[[ -z "$picked" ]] && exit 0

if [[ "$picked" == past\ * ]]; then
  # The named branch, since `wfctl measure` asks about one that need not be
  # checked out. HEAD stands in when this clone has no such branch.
  tip=$(git rev-parse --verify --quiet "refs/heads/$branch") || tip=HEAD
  own=$(git rev-list --first-parent "$tip" 2>/dev/null) || exit 1
  while IFS=$'\t' read -r head_line title; do
    read -r _ state number head <<<"$head_line"
    grep -qx -- "$head" <<<"$own" || continue
    since=$(git rev-list --first-parent --count "$head..$tip") || exit 1
    line="$state #$number $title"
    if [[ "$since" != 0 ]]; then
      word=commits
      [[ "$since" == 1 ]] && word=commit
      line="$line · $since $word since"
    fi
    echo "$line"
    exit 0
  done <<<"$picked"
  exit 0
fi

{ read -r _ number open more; read -r line; } <<<"$picked"

if [[ "$more" == true ]]; then
  # `--paginate` prints one count per page, and awk adds them up.
  open=$(gh api graphql --paginate -F owner='{owner}' -F name='{repo}' -F number="$number" \
    -f query="$threads_query" \
    --jq '[.data.repository.pullRequest.reviewThreads.nodes[] | select(.isResolved | not)] | length' \
    | awk '{ n += $1 } END { print n + 0 }') || exit 1
fi

plural=s
[[ "$open" == 1 ]] && plural=
echo "$line · $open unresolved review thread$plural"
