#!/usr/bin/env bash
set -euo pipefail

# Run the Playwright browser smoke tests (tests/browser) inside the official Playwright image.
# For local runs. Needs docker or podman; nothing is installed on the host. Extra arguments go to
# pytest:
#
#   scripts/browser-tests.sh -k enter_results
#
# Environment:
#   BROWSER_WORKERS         pytest-xdist workers, each with its own database, live server and
#                           browser (default 4). Pass `-n 0` for one process, e.g. with -s or --pdb.
#   BROWSER_TRACE=1         Record a Playwright trace per test (about a third slower); a failure then
#                           leaves <test>.trace.zip next to its screenshots. Without it a failure
#                           leaves a screenshot and the HTML of every page.
#   DATABASE_URL            Postgres to use. Unset: this script starts a throwaway postgres:16.
#   BROWSER_TESTS_NETWORK   Container network for the test container. Set it when DATABASE_URL
#                           is only reachable from that network. Default: a throwaway
#                           network created for this run (rootless podman's default network
#                           gives containers no IP to reach each other on).
#   BROWSER_ARTIFACTS_DIR   Where failure screenshots and traces land (default test-results/browser).
#   CONTAINER_RUNTIME       docker or podman (default: whichever is installed, docker first).
#
# The checkout is copied in with `docker cp`, not bind-mounted, and artifacts are copied back out
# the same way. CI does not use this script: its runner has no Docker, so the browser-smoke job in
# ci.yml runs the same pytest command directly.

# Keep in step with `playwright==` in pyproject.toml (dependency group "browser"): the image
# ships the browsers for exactly that Playwright release.
PLAYWRIGHT_VERSION="1.64.1"
IMAGE="mcr.microsoft.com/playwright/python:v${PLAYWRIGHT_VERSION}-noble"
UV_VERSION="0.11.31"

cd "$(git rev-parse --show-toplevel)"

RT="${CONTAINER_RUNTIME:-}"
if [ -z "$RT" ]; then
  if command -v docker >/dev/null 2>&1; then RT=docker; else RT=podman; fi
fi
ARTIFACTS="${BROWSER_ARTIFACTS_DIR:-test-results/browser}"
SUFFIX="$$-$(date +%s)"
PG_CONTAINER=""
OWN_NETWORK=""
RUN_CONTAINER="rcj-browser-tests-$SUFFIX"

cleanup() {
  "$RT" rm -f "$RUN_CONTAINER" >/dev/null 2>&1 || true
  if [ -n "$PG_CONTAINER" ]; then "$RT" rm -f -v "$PG_CONTAINER" >/dev/null 2>&1 || true; fi
  if [ -n "$OWN_NETWORK" ]; then "$RT" network rm "$OWN_NETWORK" >/dev/null 2>&1 || true; fi
}
trap cleanup EXIT

NETWORK="${BROWSER_TESTS_NETWORK:-}"
if [ -z "$NETWORK" ]; then
  OWN_NETWORK="rcj-browser-net-$SUFFIX"
  "$RT" network create "$OWN_NETWORK" >/dev/null
  NETWORK="$OWN_NETWORK"
fi
NET_ARGS=(--network "$NETWORK")

container_ip() {
  "$RT" inspect "$1" --format '{{range .NetworkSettings.Networks}}{{println .IPAddress}}{{end}}' \
    | head -n1
}

if [ -z "${DATABASE_URL:-}" ]; then
  PG_CONTAINER="rcj-browser-pg-$SUFFIX"
  # Throwaway test data: the data dir lives in memory and nothing waits for disk.
  "$RT" run -d --name "$PG_CONTAINER" "${NET_ARGS[@]}" --tmpfs /var/lib/postgresql/data \
    -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=rcj_scoreboard_ci \
    postgres:16 -c fsync=off -c synchronous_commit=off -c full_page_writes=off >/dev/null
  # TCP check: the first-boot init server answers on the unix socket only.
  for _ in $(seq 1 120); do
    "$RT" exec "$PG_CONTAINER" pg_isready -h 127.0.0.1 -U postgres -d rcj_scoreboard_ci \
      >/dev/null 2>&1 && break
    sleep 1
  done
  "$RT" exec "$PG_CONTAINER" pg_isready -h 127.0.0.1 -U postgres -d rcj_scoreboard_ci
  DATABASE_URL="postgres://postgres:postgres@$(container_ip "$PG_CONTAINER"):5432/rcj_scoreboard_ci"
fi

# --shm-size instead of --ipc=host: Chromium needs more than the 64 MB default /dev/shm, and
# host IPC would be shared with everything else on the host.
"$RT" create --name "$RUN_CONTAINER" "${NET_ARGS[@]}" --shm-size=1g --workdir /work \
  -e DATABASE_URL="$DATABASE_URL" \
  -e BROWSER_ARTIFACTS_DIR=/work/test-results/browser \
  -e BROWSER_WORKERS="${BROWSER_WORKERS:-4}" -e BROWSER_TRACE \
  -e UV_PYTHON_PREFERENCE=only-managed \
  -e UV_CACHE_DIR=/uvcache -e UV_LINK_MODE=copy -e UV_PYTHON_INSTALL_DIR=/uvcache/python \
  -v rcj-browser-uv-cache:/uvcache \
  "$IMAGE" \
  bash -euc '
    # uv is kept in the cache volume: downloading it takes up to a minute. Renamed when complete,
    # so a run beside this one never starts half a file.
    uv="/uvcache/uv-'"$UV_VERSION"'"
    if [ ! -x "$uv" ]; then
      pip install --quiet --break-system-packages "uv=='"$UV_VERSION"'"
      cp "$(command -v uv)" "$uv.$HOSTNAME"
      mv "$uv.$HOSTNAME" "$uv"
    fi
    ln -sf "$uv" /usr/local/bin/uv
    uv sync --frozen --group browser
    uv run --frozen --group browser pytest tests/browser -v -p no:cacheprovider \
      -n "$BROWSER_WORKERS" --dist loadgroup -o addopts="" --create-db --no-migrations "$@"
  ' bash "$@" >/dev/null

# Tracked plus untracked-but-not-ignored files: the working tree as it is, minus .venv etc.
git ls-files -z --cached --others --exclude-standard --deduplicate \
  | tar --null --files-from=- --ignore-failed-read --transform 's,^,work/,' -cf - \
  | "$RT" cp - "$RUN_CONTAINER":/

rc=0
"$RT" start -a "$RUN_CONTAINER" || rc=$?

mkdir -p "$ARTIFACTS"
"$RT" cp "$RUN_CONTAINER":/work/test-results/browser/. "$ARTIFACTS" 2>/dev/null || true
if [ "$rc" -ne 0 ]; then echo "Browser tests failed; screenshots and traces (if any) are in $ARTIFACTS" >&2; fi
exit "$rc"
