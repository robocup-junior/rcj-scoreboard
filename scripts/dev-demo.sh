#!/usr/bin/env bash
set -euo pipefail

# Reset-and-launch for local development and manual testing on a Linux or WSL desktop.
#
# Opens a tmux session with two panes:
#   top    "Guide"       resets local state, installs deps, migrates, seeds demo data,
#                        starts the server, opens Firefox, then walks you through a
#                        step-by-step test script (one step per screen)
#   bottom "Server log"  the Django dev server output (login links and emails land here)
#
# Demo data: `manage.py seed_demo` builds the tournament "Demo Open 2027" (slug demo-open-2027,
# four soccer leagues, 8 tables, 12 referees, round 1 of a Swiss stage placed and published)
# with one account, the host demo-host@example.org. Accounts have no password: sign in with a
# magic link (the "email" lands in the server log; the guide spots it and opens it for you).
# Needs Docker, and host port 5432 free: the database is the `db` service of compose.yml.
#
# Usage: scripts/dev-demo.sh [CHECKOUT]       run against another checkout or worktree,
#                                             e.g. scripts/dev-demo.sh .claude/worktrees/221-demo
#        PORT=8010 scripts/dev-demo.sh        (PORT=8000 by default)
#        KEEP_DB=1 scripts/dev-demo.sh        keep the database and media (seeds only if the
#                                             demo tournament is missing)
#        RESET_VENV=1 scripts/dev-demo.sh     also delete .venv
#        BROWSER_CMD=firefox scripts/dev-demo.sh   force a browser (default: Windows
#                                             Firefox under WSL if installed, else firefox)
# Stop with: press q in the Guide pane, or: tmux kill-session -t rcj-scoreboard

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
if [ "${1:-}" = "--wizard" ]; then TARGET="${DEMO_DIR:-$SCRIPT_DIR/..}"; else TARGET="${1:-$SCRIPT_DIR/..}"; fi
ROOT="$(cd "$TARGET" && pwd)"
cd "$ROOT"

SESSION="rcj-scoreboard"
PORT="${PORT:-8000}"
EMAIL="demo-host@example.org"
SLUG="demo-open-2027"
ERR=$'\e[31m' END=$'\e[0m'   # the EXIT trap runs after wizard() returned, so no locals
BASE="http://127.0.0.1:${PORT}"   # keep the host fixed: the login cookie is per-host
LOG="${ROOT}/.dev-server.log"
SETUP_LOG="${ROOT}/.dev-setup.log"
WAIT_SECONDS=600
WIN_FIREFOX="/mnt/c/Program Files/Mozilla Firefox/firefox.exe"

pick_browser() {
  if [ -n "${BROWSER_CMD:-}" ]; then
    printf '%s' "$BROWSER_CMD"
  elif grep -qi microsoft /proc/version 2>/dev/null && [ -x "$WIN_FIREFOX" ]; then
    printf '%s' "$WIN_FIREFOX"
  else
    printf 'firefox'
  fi
}

wizard() {
  local b=$'\e[1m' g=$'\e[32m' y=$'\e[33m' c=$'\e[36m' r=$'\e[31m' d=$'\e[2m' z=$'\e[0m'
  local server_pane link key kept=0 browser
  browser="$(pick_browser)"

  step() { printf '\n%s%s%s\n' "$b$c" "$*" "$z"; }
  ok()   { printf '  %s✓%s %s\n' "$g" "$z" "$*"; }
  say()  { printf '  %s\n' "$*"; }
  todo() { printf '\n  %s➜ %s%s\n' "$b$y" "$*" "$z"; }

  trap 'rc=$?; if [ "$rc" -ne 0 ]; then printf "\n%s✗ Setup failed (exit %s).%s Details: %s\n  Press enter to close this pane.\n" "$ERR" "$rc" "$END" "$SETUP_LOG"; read -r; fi' EXIT

  # Run a noisy command quietly; show its tail only if it fails.
  quiet() {
    if ! "$@" >>"$SETUP_LOG" 2>&1; then
      printf '  %s✗ failed:%s %s\n' "$r" "$z" "$*"
      tail -n 15 "$SETUP_LOG" | sed 's/^/    /'
      return 1
    fi
  }

  open_url() { "$browser" --new-tab "$1" >/dev/null 2>&1 & }
  open_private() { "$browser" -private-window "$1" >/dev/null 2>&1 & }

  quit_all() {
    printf '\n  Stopping the server and closing the session...\n'
    tmux kill-session -t "$SESSION"
    exit 0
  }

  # The server log with the console emails' quoted-printable encoding undone.
  decoded_log() {
    uv run python -c 'import quopri, sys; sys.stdout.write(quopri.decodestring(open(sys.argv[1], "rb").read()).decode("utf-8", "replace"))' "$LOG"
  }

  latest_login_link() {
    decoded_log | grep -oE 'http://[^[:space:]]+/accounts/login/verify/\?[^[:space:]]+' | tail -n 1 || true
  }

  # Print the last email the console backend wrote to the server log.
  last_email() {
    decoded_log | uv run python -c '
import re, sys
mails = re.findall(r"^Content-Type: .*?(?=^-{70,}$)", sys.stdin.read(), re.S | re.M)
if not mails:
    print("  (no emails in the server log yet)")
else:
    head, _, body = mails[-1].partition("\n\n")
    keep = [l for l in head.splitlines() if l.startswith(("Subject:", "To:"))]
    print("\n".join("  " + l for l in keep + [""] + body.strip().splitlines()[:25]))
'
  }

  # Is the seeded tournament in the database?
  demo_seeded() {
    uv run python manage.py shell -c "import sys; from core.models import Tournament; sys.exit(not Tournament.objects.filter(slug='${SLUG}').exists())" >>"$SETUP_LOG" 2>&1
  }

  clear
  printf '%sRCJ Scoreboard — local demo%s  %s(%s)%s\n' "$b" "$z" "$d" "$ROOT" "$z"
  say "This guide sets everything up and tells you what to do. Press q at any time to stop and close."
  say "Browser: ${browser}"

  : > "$SETUP_LOG"
  # The database is the Postgres of compose.yml; SQLite cannot run the migrations.
  quiet docker compose up -d --wait db
  if [ "${KEEP_DB:-0}" = "1" ]; then
    step "1/4  Keeping the existing database and media (KEEP_DB=1)"
    kept=1
    if [ -f .env ] && grep -q '^DATABASE_URL=postgres' .env; then
      ok "Left .env, the database and media alone"
    else
      cp .env.example .env
      ok "No .env pointing at Postgres (a missing or SQLite one): wrote a fresh .env from .env.example"
    fi
  else
    step "1/4  Resetting local state"
    rm -f .env "$LOG"
    rm -rf media staticfiles
    if [ "${RESET_VENV:-0}" = "1" ]; then rm -rf .venv; fi
    quiet docker compose exec -T db psql -U rcj -d postgres \
      -c 'DROP DATABASE IF EXISTS rcj WITH (FORCE)' -c 'CREATE DATABASE rcj'
    cp .env.example .env
    ok "Emptied the compose Postgres, removed media; wrote a fresh .env from .env.example"
  fi

  step "2/4  Installing dependencies (first run can take a minute)"
  quiet uv sync
  ok "Python packages installed into .venv"

  step "3/4  Preparing the database"
  quiet uv run python manage.py migrate --noinput
  ok "Migrations applied (Postgres)"
  if [ "$kept" = 1 ] && demo_seeded; then
    ok "Kept the existing data (the demo tournament is there)"
  else
    quiet uv run python manage.py seed_demo
    ok "Demo data seeded: tournament ${SLUG}, host ${EMAIL}"
  fi

  step "4/4  Starting the server"
  : > "$LOG"
  server_pane="$(tmux split-window -d -v -l 30% -P -F '#{pane_id}' -c "$ROOT" \
    "PYTHONUNBUFFERED=1 uv run python manage.py runserver 127.0.0.1:${PORT} 2>&1 | tee '${LOG}'; echo; echo '[server exited - press enter]'; read -r")"
  tmux select-pane -t "$server_pane" -T " Server log "
  for _ in $(seq 1 120); do
    curl -fs -o /dev/null "${BASE}/healthz/" && break
    sleep 0.5
  done
  curl -fs -o /dev/null "${BASE}/healthz/" || { say "Server did not come up; check the Server log pane below."; return 1; }
  ok "Server is up at ${BASE}"

  magic_link_login
  todo "Press enter to start the test guide (q quits)."
  read -r -s -n1 key || true
  [ "$key" = q ] && quit_all
  test_guide
}

# Sign in as the host with a magic link: the link lands in the server log and we open it.
magic_link_login() {
  step "Sign in"
  open_url "${BASE}/accounts/login/"
  ok "Opened the sign-in page"
  todo "In the browser, type  ${EMAIL}  and submit the form."
  say "There is no password: the login link is \"emailed\" to the server log below,"
  say "and this guide will spot it and open it for you."
  say "(Links only work in the browser that requested them, so don't copy it elsewhere.)"
  printf '\n'

  local deadline=$((SECONDS + WAIT_SECONDS)) start=$SECONDS
  link=""
  while [ "$SECONDS" -lt "$deadline" ]; do
    if grep -q 'verify/?token' "$LOG" 2>/dev/null; then
      link="$(latest_login_link)"
      [ -n "$link" ] && break
    fi
    printf '\r  waiting for the login email... %ss ' $((SECONDS - start))
    if read -r -s -n1 -t 1 key && [ "$key" = q ]; then quit_all; fi
  done
  printf '\r\033[K'

  if [ -z "$link" ]; then
    printf '  %sNo login email after %ss.%s Submit %s on the sign-in page, then re-run this script if it still does not appear.\n' "$y" "$WAIT_SECONDS" "$z" "$EMAIL"
    printf '  Press q to close.\n'
    while read -r -s -n1 key; do [ "$key" = q ] && quit_all; done
  fi

  ok "Login email received"
  open_url "$link"
  ok "Opened the login link"
  say "If the browser did not open it, paste this into the same browser window:"
  say "$link"
}

# One screen per test step. Fields: title | who | path | what to do and what to expect.
test_guide() {
  local i=0 n key
  local steps=(
    "Landing page, signed out|nobody (private window: P)|/|The home page offers to sign in, join with a code or follow. Nothing is tournament-specific yet."
    "Make the tournament public|demo-host@example.org|/t/${SLUG}/edit/|Tick 'Public tournament' under Setup options and save. The seed leaves it off, so until then every tournament page asks signed-out visitors to sign in."
    "Public tournament page|nobody (private window: P)|/t/${SLUG}/|Demo Open 2027 shows its dates (9-11 April 2027), 27 teams in 4 leagues and a 'Find your team' picker. No organizer controls appear."
    "Public schedule|nobody (private window: P)|/t/${SLUG}/schedule/|The calendar loads the published round 1 matches, 39 of them on the first day (Friday 9 April), over Tables 1-8. Click a match for its details. A team's own schedule is at /t/${SLUG}/leagues/SIR/teams/1/schedule/."
    "Host dashboard|demo-host@example.org|/t/${SLUG}/|The dashboard has the organizer view: leagues, teams, referees and a to-do list. You are already signed in from the previous screen."
    "A league and its Swiss stage|demo-host@example.org|/t/${SLUG}/leagues/SIR/|Soccer Infrared has 7 teams and a Swiss stage of 3 rounds with round 1 generated. Open the stage to see the pairings; the next round stays locked until round 1 has results."
    "Teams|demo-host@example.org|/t/${SLUG}/leagues/SIR/teams/|7 teams with seed, country region and contacts. Open one team's edit page, then its schedule."
    "Tables and availability|demo-host@example.org|/t/${SLUG}/fields/|Tables 1-8, each open 09:00-17:00 on all 3 days. Tables 1-4 serve the 2v2 leagues, tables 5-8 the entry leagues."
    "Schedule calendar|demo-host@example.org|/t/${SLUG}/calendar/|The grid shows round 1 placed on the tables. Move a match to another slot, then unplace it again; the grid warns about clashes."
    "Referees|demo-host@example.org|/t/${SLUG}/referees/|12 referees: one inactive (Liam Lopez), two with a conflict of interest (Maria Alvarez with Madrid Machines, Hiro Hayashi with Tokyo Tigers). Open a referee to see leagues and availability."
    "Create a join link|demo-host@example.org|/t/${SLUG}/people/join-links/new/|The seed makes no link. Give it a label and save: the link's page opens with its /join/CODE/ address, a QR code and the 8-character code. Copy the address."
    "Join with the link|a new person (private window: P)|/join/|Type the code from the previous step (or paste the full address into the browser). Signed out you are sent to sign in: submit any address such as guest@example.org, press m to open the magic link (it only works in the browser that asked for it, so ask in the private window), then fill in the volunteer form (pick at least one league under 'Leagues you can referee')."
    "Decide the request|demo-host@example.org|/t/${SLUG}/people/applications/|The new request is listed. Approve it (or decline); the person shows up under People. Press e to read the email the volunteer gets."
    "Ask to organize your own tournament|a signed-in non-host (private window: P)|/tournaments/request/|A signed-in person gets the organizer request form instead of a 403. Fill in Region, name, web address and both dates (a message is optional), then send. It is listed under Your requests as pending. The seed has no region admin or site admin, so nobody is emailed and nobody can review it."
  )
  n=${#steps[@]}

  while true; do
    local IFS='|'
    # shellcheck disable=SC2206
    local f=(${steps[$i]})
    unset IFS
    clear
    printf '%sTest guide%s  %sstep %d/%d%s   %s%s%s\n\n' "$b" "$z" "$d" $((i + 1)) "$n" "$z" "$d" "$BASE" "$z"
    printf '  %s%s%s\n' "$b$c" "${f[0]}" "$z"
    printf '  %sas:%s   %s\n' "$d" "$z" "${f[1]}"
    printf '  %sopen:%s %s%s\n\n' "$d" "$z" "$BASE" "${f[2]}"
    printf '%s\n' "${f[3]}" | fold -s -w 88 | sed 's/^/  /'
    printf '\n  %sAccount:%s demo-host@example.org is the only seeded one (no password, magic link).\n' "$d" "$z"
    printf '  %sTo be someone else:%s use a private window (P) and sign in at /accounts/login/ with any address.\n' "$d" "$z"
    printf '\n  %s[o]%s open  %s[P]%s open in private window  %s[a]%s sign-in page  %s[m]%s open latest magic link\n' "$b" "$z" "$b" "$z" "$b" "$z" "$b" "$z"
    printf '  %s[e]%s last email  %s[enter/n]%s next  %s[p]%s previous  %s[q]%s quit\n' "$b" "$z" "$b" "$z" "$b" "$z" "$b" "$z"
    read -r -s -n1 key || true
    case "$key" in
      o) open_url "${BASE}${f[2]}" ;;
      P) open_private "${BASE}${f[2]}" ;;
      a) open_url "${BASE}/accounts/login/?next=${f[2]}" ;;
      m)
        link="$(latest_login_link)"
        if [ -n "$link" ]; then open_url "$link"; else say "No login link in the server log yet."; sleep 2; fi
        ;;
      e) clear; last_email; printf '\n  press any key\n'; read -r -s -n1 _ || true ;;
      ""|n) [ "$i" -lt $((n - 1)) ] && i=$((i + 1)) ;;
      p) [ "$i" -gt 0 ] && i=$((i - 1)) ;;
      q) quit_all ;;
    esac
  done
}

if [ "${1:-}" = "--wizard" ]; then
  wizard
  exit 0
fi

for cmd in uv tmux curl; do
  command -v "$cmd" >/dev/null || { echo "error: '$cmd' is required but not installed" >&2; exit 1; }
done
browser="$(pick_browser)"
[ -x "$browser" ] || command -v "$browser" >/dev/null || { echo "error: browser '$browser' not found; set BROWSER_CMD" >&2; exit 1; }

# Only ever touch our own session.
tmux kill-session -t "$SESSION" 2>/dev/null || true

if (exec 3<>"/dev/tcp/127.0.0.1/${PORT}") 2>/dev/null; then
  echo "error: port ${PORT} is already in use; pick another with PORT=<n>" >&2
  exit 1
fi

# Pass settings explicitly: a running tmux server would not inherit our environment.
tmux new-session -d -s "$SESSION" -x "$(tput cols)" -y "$(tput lines)" -c "$ROOT" \
  "env PORT='${PORT}' RESET_VENV='${RESET_VENV:-0}' KEEP_DB='${KEEP_DB:-0}' BROWSER_CMD='${BROWSER_CMD:-}' DEMO_DIR='${ROOT}' bash '${SCRIPT_DIR}/dev-demo.sh' --wizard"
tmux set-option -wt "$SESSION" pane-border-status top
tmux set-option -t "$SESSION" mouse on
tmux select-pane -t "${SESSION}:0.0" -T " Guide "

if [ -n "${TMUX:-}" ]; then
  exec tmux switch-client -t "$SESSION"
else
  exec tmux attach-session -t "$SESSION"
fi
