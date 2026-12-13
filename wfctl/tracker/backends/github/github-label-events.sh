#!/usr/bin/env bash
# Print every time one label was added to or removed from an issue, oldest
# first, as the event and its time separated by a tab:
#
#   labeled	2026-12-10T01:31:55Z
#   unlabeled	2026-12-11T09:00:00Z
#
# Nothing printed with exit 0 means the label was never added. A non-zero exit
# means the timeline couldn't be read.
#
# `{owner}` and `{repo}` are gh's placeholders, filled from the current
# repository. The label reaches the filter through the environment, so a label
# holding a quote can't change the filter.
set -euo pipefail

id=${1:-}
label=${2:-}
if [[ -z "$id" || -z "$label" ]]; then
  echo "usage: github-label-events.sh <issue> <label>" >&2
  exit 2
fi

LABEL="$label" gh api --paginate "repos/{owner}/{repo}/issues/$id/timeline" --jq '
  .[] | select((.event == "labeled" or .event == "unlabeled") and .label.name == env.LABEL)
  | .event + "\t" + .created_at'
