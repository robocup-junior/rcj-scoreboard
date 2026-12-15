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
# ~/.cache/rcj-impact/maps/<sha>.json.gz. Later runs for the same base reuse it.
#
# It runs everything when the change touches models, migrations, settings, urls.py, apps.py,
# signals.py, conftest.py, pyproject.toml or uv.lock, or a non-Python file that no rule in
# tests/impact_rules.toml covers. The map holds no sweep tests: they are deselected as in a plain
# run, and `-m ""` runs all of them.
# Browser tests (tests/browser) never run here. A selected run is a progress signal; the full
# suite in CI is the gate.
#
# Only one pytest runs at a time: the script waits while another pytest runs on this machine.
#
# Environment: IMPACT_CACHE (default ~/.cache/rcj-impact), IMPACT_WORKERS (default: by the
# number of selected tests), IMPACT_WAIT=0 (do not wait for other pytest runs).
set -euo pipefail

own=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd) # the checkout this script comes from
cache=${IMPACT_CACHE:-$HOME/.cache/rcj-impact}
base_ref=origin/main
if [ $# -gt 0 ] && [ "${1#-}" = "$1" ]; then
  base_ref=$1
  shift
fi

root=$(git rev-parse --show-toplevel)
cd "$root"
base=$(git merge-base "$base_ref" HEAD)
map=$cache/maps/$base.json.gz
state=$cache/state/$(printf %s "$root" | md5sum | cut -c1-12)
tool=$cache/tool
mkdir -p "$cache/maps" "$state" "$tool"

# A checkout that already has the plugin registers it through conftest.py; load it only into a
# tree without it. Ask for each tree: the base being recorded may predate the plugin.
plugin_for() {
  plugin=(-p impact_plugin)
  if [ -f "$1/tests/impact_plugin.py" ]; then plugin=(); fi
}
common=(--dist loadgroup -q -p no:cacheprovider --create-db)
# Path options below use "=": pytest finds its rootdir (and so the Django settings) before it
# knows plugin options, and would take a separate path value for a test path.

# `pgrep -f pytest` would also match any process that merely mentions pytest in an argument
# (an agent's prompt), so look at the first arguments.
pytest_running() {
  local cmdline args arg
  for cmdline in /proc/[0-9]*/cmdline; do
    mapfile -d '' -t args <"$cmdline" 2>/dev/null || continue
    for arg in "${args[@]:0:6}"; do
      case $arg in pytest | */pytest | py.test) return 0 ;; esac
    done
  done
  return 1
}
exec 9>"$cache/pytest.lock"
flock 9
while [ "${IMPACT_WAIT:-1}" != 0 ] && pytest_running; do
  echo "impact-run: another pytest is running; waiting" >&2
  sleep 20
done
# Under the lock: a run from another checkout must not swap the files a running run imports.
cp "$own"/tests/impact.py "$own"/tests/impact_plugin.py "$own"/tests/impact_rules.toml "$tool"/

if [ ! -f "$map" ]; then
  echo "impact-run: no map for ${base:0:12}; recording one (a full run with coverage)" >&2
  rec=$(mktemp -d "${TMPDIR:-/tmp}/impact-record.XXXXXX")
  # An interrupted recording must not leave the worktree registered.
  trap 'git worktree remove --force "$rec/tree" 2>/dev/null; rm -rf "$rec"' EXIT
  git worktree add -q --detach "$rec/tree" "$base"
  rc=0
  plugin_for "$rec/tree"
  start=$SECONDS
  # pytest runs last in the subshell, so rc is its exit status.
  (
    cd "$rec/tree"
    PYTHONPATH=$tool uv run -q python -m pytest "${plugin[@]}" --impact-record \
      --impact-commit="$base" --impact-map="$map.tmp" -n auto "${common[@]}" >"$rec/log" 2>&1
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
  mv "$map.tmp" "$map"
fi

plugin_for "$root"
export PYTHONPATH=$tool IMPACT_DIR=$state
sel=$state/selection.json
uv run -q python "$tool/impact.py" select --map "$map" --out "$sel" 2>"$state/summary.txt" \
  || { cat "$state/summary.txt" >&2; exit 2; }
cat "$state/summary.txt" >&2

# Each xdist worker builds its own test database, so a small selection gets fewer workers.
workers=${IMPACT_WORKERS:-}
if [ -z "$workers" ]; then
  count=$(sed -n 's/^impact: \([0-9]*\) of .*/\1/p' "$state/summary.txt")
  if [ -z "$count" ]; then
    workers=auto
  else
    workers=$(( (count + 149) / 150 ))
    [ "$workers" -lt 2 ] && workers=2
    [ "$workers" -gt "$(nproc)" ] && workers=$(nproc)
  fi
fi
exec uv run -q python -m pytest "${plugin[@]}" --impact-selection="$sel" -n "$workers" \
  "${common[@]}" "$@"
