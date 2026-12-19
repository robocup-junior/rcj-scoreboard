#!/usr/bin/env bash
# Run only the tests affected by this worktree's changes since BASE. Run it from any folder of
# the worktree under test:
#
#   bash scripts/impact-run.sh [BASE] [pytest args...]
#
# It also works on a checkout without the tool (an older branch): run this file by its full path
# from that checkout; nothing is added to it.
#
# BASE (default origin/main) is a commit or branch; the change is everything between
# `git merge-base BASE HEAD` and the working tree (commits, edits, new files). So `origin/main`
# means "my branch", `HEAD~3` means "my last three commits".
#
# The first run for a base records a coverage map at that commit: one full run with per-test
# coverage (about twice the normal time) in a temporary detached worktree, stored as
# ~/.cache/rcj-impact/maps/<sha>.json.gz. Later runs for the same base reuse it; a map this
# version of the tool cannot use is recorded again. The recording needs PostgreSQL (migrations
# use Postgres functions): DATABASE_URL from the environment, else from this checkout's .env. A
# recording in which most tests failed is not kept.
#
# It runs everything when the change touches a file that the `run = "all"` rule in
# tests/impact_rules.toml lists, or a non-Python file that no rule there covers. The map holds no
# sweep tests: they are deselected as in a plain run, and `-m ""` runs all of them.
# Browser tests (tests/browser) never run here. A selected run is a progress signal, not a gate:
# run the full suite before a review (CONTRIBUTING.md § Run the checks yourself).
#
# Only one pytest runs at a time: the script waits while another pytest runs on this machine
# (IMPACT_WAIT=0 skips that wait on a shared machine; impact runs still go one at a time).
#
# Environment: IMPACT_CACHE (default ~/.cache/rcj-impact), IMPACT_WORKERS (default: by the
# number of selected tests), IMPACT_WAIT=0 (do not wait for other pytest runs).
set -euo pipefail

own=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd) # the checkout this script comes from
cache=${IMPACT_CACHE:-$HOME/.cache/rcj-impact}
mkdir -p "$cache"
cache=$(cd "$cache" && pwd) # recording runs in a different worktree
base_ref=origin/main
if [ $# -gt 0 ] && [ "${1#-}" = "$1" ]; then
  base_ref=$1
  shift
fi

root=$(git rev-parse --show-toplevel)
cd "$root"
base=$(git merge-base "$base_ref" HEAD)
map=$cache/maps/$base.json.gz
state=$cache/state/$(printf %s "$root" | git hash-object --stdin | cut -c1-12)
tool=$cache/tool
mkdir -p "$cache/maps" "$state" "$tool"

# The recording, the selection and the selected run all use this script's copy of the tool (in
# $tool), so they agree on the map format. `-p no:` keeps a tree's own copy, which conftest.py
# registers, from loading too: the base being recorded may have an older one, or none.
plugin=(-p no:tests.impact_plugin -p impact_plugin)
common=(--dist loadgroup -q -p no:cacheprovider --create-db)
# Path options below use "=": pytest finds its rootdir (and so the Django settings) before it
# knows plugin options, and would take a separate path value for a test path.

# Match the executable or Python entry point, not shell commands that mention pytest.
pytest_running() {
  ps -Aww -o args= | awk '
    $1 ~ /(^|\/)(pytest|py\.test)$/ { busy = 1 }
    $1 ~ /(^|\/)[Pp]ython[0-9.]*$/ {
      if ($2 ~ /(^|\/)(pytest|py\.test)$/ || ($2 == "-m" && $3 == "pytest")) busy = 1
    }
    END { exit !busy }
  '
}
# Keep the locked descriptor open in this shell across both pytest runs. macOS does
# not ship the flock command, but Python exposes the same system call.
exec 9>"$cache/pytest.lock"
python3 -c '
import fcntl, sys
try:
    fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    print("impact-run: waiting for the cache lock", file=sys.stderr)
    fcntl.flock(9, fcntl.LOCK_EX)
'
while [ "${IMPACT_WAIT:-1}" != 0 ] && pytest_running; do
  echo "impact-run: another pytest is running; waiting" >&2
  sleep 20
done
# Under the lock: a run from another checkout must not swap the files a running run imports.
cp "$own"/tests/impact.py "$own"/tests/impact_plugin.py "$own"/tests/impact_rules.toml "$tool"/
export PYTHONPATH=$tool IMPACT_DIR=$state
sel=$state/selection.json

# Exits 3 when there is no map for the base yet, or one this version cannot use.
select_tests() {
  uv run -q python "$tool/impact.py" select --map "$map" --out "$sel" 2>"$state/summary.txt"
}
rc=0
select_tests || rc=$?
if [ "$rc" = 3 ]; then
  [ ! -f "$map" ] || sed -n 1p "$state/summary.txt" >&2 # why the cached map cannot be used
  echo "impact-run: recording a map at ${base:0:12} (a full run with coverage)" >&2
  # The temporary worktree has no .env, so the database comes from here.
  db=${DATABASE_URL:-$(sed -n 's/^DATABASE_URL=//p' "$root/.env" 2>/dev/null | tail -n 1 | tr -d "\"'" || true)}
  case $db in
    postgres://* | postgresql://* | pgsql://*) ;;
    *)
      echo "impact-run: recording a map needs PostgreSQL; set DATABASE_URL (or put it in .env)" >&2
      exit 2
      ;;
  esac
  rec=$(mktemp -d "${TMPDIR:-/tmp}/impact-record.XXXXXX")
  # An interrupted recording must not leave the worktree registered.
  trap 'git worktree remove --force "$rec/tree" 2>/dev/null; rm -rf "$rec"' EXIT
  git worktree add -q --detach "$rec/tree" "$base"
  rc=0
  start=$SECONDS
  # pytest runs last in the subshell, so rc is its exit status.
  (
    cd "$rec/tree"
    DATABASE_URL=$db uv run -q python -m pytest "${plugin[@]}" --impact-record \
      --impact-commit="$base" --impact-map="$map.tmp" -n "${IMPACT_WORKERS:-auto}" \
      "${common[@]}" >"$rec/log" 2>&1
  ) || rc=$?
  echo "impact-run: recorded in $((SECONDS - start)) s; log $cache/maps/$base.log" >&2
  cp "$rec/log" "$cache/maps/$base.log" 2>/dev/null || true
  git worktree remove --force "$rec/tree"
  rm -rf "$rec"
  trap - EXIT
  # 1: some tests failed at the base. The map lists them and they always run.
  if [ "$rc" -gt 1 ] || [ ! -f "$map.tmp" ]; then
    echo "impact-run: recording failed (exit $rc); see $cache/maps/$base.log" >&2
    exit 2
  fi
  # Failed tests always run, so a map where most failed (a broken set-up) would select everything.
  # An unreadable map passes here; the selection below says so and runs everything.
  if ! uv run -q python -c 'import gzip, json, sys
try:
    d = json.load(gzip.open(sys.argv[1], "rt"))
except Exception:
    sys.exit(0)
sys.exit(2 * len(d["failed"]) > len(d["tests"]))' "$map.tmp"; then
    rm -f "$map.tmp"
    echo "impact-run: most tests failed while recording; map not kept; see $cache/maps/$base.log" >&2
    exit 2
  fi
  mv "$map.tmp" "$map"
  rc=0
  select_tests || rc=$?
  if [ "$rc" = 3 ]; then # the selection (written all the same) runs everything
    echo "impact-run: cannot use the map just recorded; running everything" >&2
    rc=0
  fi
fi
[ "$rc" = 0 ] || { cat "$state/summary.txt" >&2; exit 2; }

# Each xdist worker builds its own test database, so a small selection gets fewer workers.
workers=${IMPACT_WORKERS:-}
if [ -z "$workers" ]; then
  count=$(sed -n 's/^impact: \([0-9]*\) of .*/\1/p' "$state/summary.txt")
  if [ -z "$count" ]; then
    workers=auto
  else
    workers=$(( (count + 149) / 150 ))
    [ "$workers" -lt 2 ] && workers=2
    cpus=$(getconf _NPROCESSORS_ONLN)
    [ "$workers" -gt "$cpus" ] && workers=$cpus
  fi
fi
exec uv run -q python -m pytest "${plugin[@]}" --impact-selection="$sel" -n "$workers" \
  "${common[@]}" "$@"
