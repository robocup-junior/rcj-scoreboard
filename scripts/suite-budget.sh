#!/usr/bin/env bash
# Warn, never fail, when a test suite takes more than 4 minutes on the reference PC
# (docs/TESTING.md). Reads the time from pytest's summary line in the suite's log:
#
#   scripts/suite-budget.sh pytest|browser rcjserver|nightly LOG
BUDGET=240
PLAYBOOK=https://github.com/robocup-junior/rcj-scoreboard/blob/main/docs/TESTING.md
suite=${1:-} machine=${2:-} log=${3:-}

# factor = reference time / this machine's time (docs/TESTING.md § Machine factors)
note=
case "$machine:$suite" in
  rcjserver:pytest) factor=0.53 ;;
  rcjserver:browser) factor=0.63 ;;
  nightly:pytest | nightly:browser) factor=1.0 note=", factor not calibrated" ;;
  *) echo "suite-budget: unknown suite or machine: '$suite' '$machine'"; exit 0 ;;
esac

secs=$(grep -aE "(passed|failed|errors?).* in [0-9.]+s" "$log" 2>/dev/null | tail -1 |
  sed -E 's/.* in ([0-9.]+)s.*/\1/')
[ -n "$secs" ] || exit 0

prefix="WARNING: "
[ -n "${GITHUB_ACTIONS:-}" ] && prefix="::warning title=Test time budget::"
awk -v s="$secs" -v f="$factor" -v b="$BUDGET" -v p="$prefix" -v n="$suite" \
  -v m="$machine$note" -v url="$PLAYBOOK" 'BEGIN {
  if (s * f > b)
    printf "%sthe %s suite took %.0f s on %s, %.0f s on the reference PC, over the %d s budget. See %s\n",
      p, n, s, m, s * f, b, url
}'
exit 0
