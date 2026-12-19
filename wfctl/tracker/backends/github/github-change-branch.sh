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
# An open PR wins. With none open, the most recently updated merged or closed
# PR is printed, but only when its head commit is in this branch's history and
# its merge commit isn't. GitHub matches a head branch by name, so a PR from
# another branch of the same name would otherwise be reported, and a branch
# reused after its old PR merged starts from a trunk that holds that merge.
# Commits after the PR's head are work it doesn't carry, and the line counts
# them.
#
# One GraphQL query reads everything the line needs for a PR with up to 100
# review threads. `gh pr list` would take a second call for review threads,
# since it doesn't return their state. An unresolved thread is one whose
# `isResolved` is false, whether or not anyone has replied to it.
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
    pullRequests(headRefName: $branch, states: [OPEN, MERGED, CLOSED], first: 20,
                 orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes {
        number
        title
        state
        headRefOid
        mergeCommit { oid }
        isCrossRepository
        commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }
        reviewThreads(first: 100) { pageInfo { hasNextPage } nodes { isResolved } }
      }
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
# prints one line, `past <state> <number> <head> <merge>`, a tab, and its
# title, newest first, with `-` for a closed PR's missing merge commit. A title is one line, so lines can't run together.
jq_pick='
  [.data.repository.pullRequests.nodes[] | select(.isCrossRepository | not)] as $prs
  | ([$prs[] | select(.state == "OPEN")] | first) as $pr
  | if $pr != null then
      $pr
      | (.commits.nodes[0].commit.statusCheckRollup.state // "NONE") as $s
      | ({SUCCESS: "passing", FAILURE: "failing", ERROR: "failing",
          PENDING: "pending", EXPECTED: "pending", NONE: "none"}[$s] // ($s | ascii_downcase)) as $checks
      | ([.reviewThreads.nodes[] | select(.isResolved | not)] | length) as $open
      | "open \(.number) \($open) \(.reviewThreads.pageInfo.hasNextPage // false)",
        "#\(.number) \(.title) · checks: \($checks)"
    else
      $prs[] | select(.state == "MERGED" or .state == "CLOSED")
      | "past \(.state | ascii_downcase) \(.number) \(.headRefOid) \(.mergeCommit.oid // "-")\t\(.title)"
    end'

picked=$(gh api graphql -F owner='{owner}' -F name='{repo}' -f branch="$branch" \
  -f query="$query" --jq "$jq_pick") || exit 1
[[ -z "$picked" ]] && exit 0

if [[ "$picked" == past\ * ]]; then
  while IFS=$'\t' read -r head_line title; do
    read -r _ state number head merge <<<"$head_line"
    # `--is-ancestor` fails on a commit this clone doesn't have, so a head
    # from another branch is skipped, and a merge this clone hasn't fetched
    # isn't taken for one the branch holds.
    git merge-base --is-ancestor "$head" HEAD 2>/dev/null || continue
    [[ "$merge" != - ]] && git merge-base --is-ancestor "$merge" HEAD 2>/dev/null && continue
    since=$(git rev-list --count "$head..HEAD") || exit 1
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
