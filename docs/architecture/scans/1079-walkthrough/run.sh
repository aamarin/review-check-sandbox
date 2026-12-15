#!/usr/bin/env bash
# Run every check in the walkthrough and print each exit code.
#   LEAN=/path/to/bin/lean TLA2TOOLS=/path/to/tla2tools.jar bash run.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

check() { # label, then the command
  local label="$1"; shift
  "$@" >"$TMP/out" 2>&1
  local code=$?
  echo "== $label: exit $code"
  grep -E "depends on|does not depend|error:|warning:|is violated|No error has been found|distinct states found|^Error: TLC|TLC found an error|^[0-9]+ states;|passed|^FAILED" "$TMP/out" |
    sed -e "s#$HERE/##g" -e 's#^FAILED .*::#FAILED #' -e 's# in [0-9.]*s$##' -e 's#^.*Progress.*: ##'
}

tlc() { # module, configuration, then any extra command to run TLC under
  local module="$1" config="$2"; shift 2
  check "TLC $module $config" "$@" java -XX:+UseParallelGC -cp "$TLA2TOOLS" tlc2.TLC \
    -workers 1 -metadir "$TMP/states" -config "$HERE/cfg/$config.cfg" "$HERE/$module.tla"
}

for f in Approval Broken Sorry Ledger; do check "Lean $f" "$LEAN" "$HERE/$f.lean"; done
check "Lean Sorry, warnings as errors" "$LEAN" -DwarningAsError=true "$HERE/Sorry.lean"
for gate in bound any; do check "Python search $gate" python3 -I "$HERE/approval_search.py" "$gate"; done
for c in bound any never never_reach bound_reach; do tlc Approval "$c"; done
tlc Approval huge timeout 5
for c in ledger ledger_perbatch ledger_perbatch_unique ledger_invalid; do tlc Ledger "$c"; done
check "Hypothesis" uv run --no-project --with hypothesis==6.173.3 --with pytest==9.0.2 \
  pytest -q -p no:cacheprovider "$HERE/ledger_properties.py"
