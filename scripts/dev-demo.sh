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
# Demo data: if the checkout has the `seed_demo` management command (#221), every demo
# account gets the password demo-pass-221 and you log in at /admin/login/. Otherwise
# only the superuser test@example.com is created and you sign in with a magic link.
#
# Usage: scripts/dev-demo.sh [CHECKOUT]       run against another checkout or worktree,
#                                             e.g. scripts/dev-demo.sh .claude/worktrees/221-demo
#        PORT=8010 scripts/dev-demo.sh        (PORT=8000 by default)
#        KEEP_DB=1 scripts/dev-demo.sh        keep the existing database; skip reset + seed
#        RESET_VENV=1 scripts/dev-demo.sh     also delete .venv
#        BROWSER_CMD=firefox scripts/dev-demo.sh   force a browser (default: Windows
#                                             Firefox under WSL if installed, else firefox)
# Needs Docker: the database is the `db` service of compose.yml (Postgres 16 on port 5432).
# Stop with: press q in the Guide pane, or: tmux kill-session -t rcj-scoreboard

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
if [ "${1:-}" = "--wizard" ]; then TARGET="${DEMO_DIR:-$SCRIPT_DIR/..}"; else TARGET="${1:-$SCRIPT_DIR/..}"; fi
ROOT="$(cd "$TARGET" && pwd)"
cd "$ROOT"

SESSION="rcj-scoreboard"
PORT="${PORT:-8000}"
EMAIL="test@example.com"
PASSWORD="demo-pass-221"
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
  local server_pane link key seeded=0 kept=0 join_code="" browser
  browser="$(pick_browser)"

  step() { printf '\n%s%s%s\n' "$b$c" "$*" "$z"; }
  ok()   { printf '  %s✓%s %s\n' "$g" "$z" "$*"; }
  say()  { printf '  %s\n' "$*"; }
  todo() { printf '\n  %s➜ %s%s\n' "$b$y" "$*" "$z"; }

  trap 'rc=$?; if [ "$rc" -ne 0 ]; then printf "\n%s✗ Setup failed (exit %s).%s Details: %s\n  Press enter to close this pane.\n" "$r" "$rc" "$z" "$SETUP_LOG"; read -r; fi' EXIT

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

  latest_login_link() {
    uv run python -c '
import quopri, re, sys
text = quopri.decodestring(open(sys.argv[1], "rb").read()).decode("utf-8", "replace")
found = re.findall(r"http://\S+/accounts/login/verify/\?\S+", text)
print(found[-1] if found else "")
' "$LOG"
  }

  # Print the last email the console backend wrote to the server log.
  last_email() {
    uv run python -c '
import quopri, re, sys
text = quopri.decodestring(open(sys.argv[1], "rb").read()).decode("utf-8", "replace")
mails = re.findall(r"^Content-Type: .*?(?=^-{70,}$)", text, re.S | re.M)
if not mails:
    print("  (no emails in the server log yet)")
else:
    head, _, body = mails[-1].partition("\n\n")
    keep = [l for l in head.splitlines() if l.startswith(("Subject:", "To:"))]
    print("\n".join("  " + l for l in keep + [""] + body.strip().splitlines()[:25]))
' "$LOG"
  }

  clear
  printf '%sRCJ Scoreboard — local demo%s  %s(%s)%s\n' "$b" "$z" "$d" "$ROOT" "$z"
  say "This guide sets everything up and tells you what to do. Press q at any time to stop and close."
  say "Browser: ${browser}"

  : > "$SETUP_LOG"
  # The database is the Postgres of compose.yml (.env.example points at it); SQLite cannot run
  # the migrations.
  quiet docker compose up -d --wait db
  if [ "${KEEP_DB:-0}" = "1" ] && [ -f .env ]; then
    step "1/4  Keeping the existing database (KEEP_DB=1)"
    kept=1
    ok "Left .env, the database and media alone"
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
  if [ "$kept" = 1 ]; then
    if [ -f core/management/commands/seed_demo.py ]; then seeded=1; fi
    ok "Kept the existing data"
  elif [ -f core/management/commands/seed_demo.py ]; then
    quiet uv run python manage.py seed_demo
    seeded=1
    join_code="$(grep -oE '/join/[A-Z0-9]+/' "$SETUP_LOG" | tail -1 | cut -d/ -f3)"
    ok "Demo data seeded: 2 tournaments, 8 accounts (password ${PASSWORD})"
  else
    DJANGO_SUPERUSER_EMAIL="$EMAIL" quiet uv run python manage.py createsuperuser --noinput
    ok "Superuser created: ${EMAIL} (no demo data: this checkout has no seed_demo command)"
  fi
  if [ "$seeded" = 1 ] && [ -z "$join_code" ]; then
    join_code="$(uv run python manage.py shell -c "from core.models import Tournament; print(Tournament.objects.filter(slug='rcj-demo-open-2026').values_list('join_code', flat=True).first() or '')" 2>/dev/null | tail -1)"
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

  if [ "$seeded" = 1 ]; then
    step "Sign in"
    open_url "${BASE}/admin/login/?next=/t/rcj-demo-open-2026/"
    ok "Opened the password sign-in page"
    todo "Log in as ${EMAIL} / ${PASSWORD}."
    say "Every demo account uses the same password. To be two people at once, use a private"
    say "window for the second one (the test guide's P key opens the step in one)."
    todo "Press enter to start the test guide (q quits)."
    read -r -s -n1 key || true
    [ "$key" = q ] && quit_all
    test_guide
  else
    magic_link_login
    step "You're set"
    say "App:          ${BASE}/   (admin: ${BASE}/admin/)"
    say "Switch panes: Ctrl-b then ↑ / ↓        Scroll a pane: Ctrl-b then [   (q exits scroll)"
    say "Leave it running: Ctrl-b then d   (re-attach with: tmux attach -t ${SESSION})"
    todo "Press q here to stop the server and close everything."
    while read -r -s -n1 key; do [ "$key" = q ] && quit_all; done
  fi
}

# The original flow for checkouts without seed_demo: sign in with a magic link.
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
  local code="${join_code:-<join code>}" i=0 n key
  local steps=(
    "Landing page, signed out|nobody (private window: P)|/|The home page shows the start choices (organize / join / follow). 'Join a tournament' has a code box. Pick 'Sign in to organize' and check that signing in brings you back where you started."
    "Ask to organize a tournament|guest@example.com|/tournaments/request/|A signed-in non-admin gets the organizer request form instead of a 403. Submit one; it shows as pending."
    "Review organizer requests|test@example.com|/tournaments/requests/|'Porto Regional Open 2027' from org@example.com is pending. Open it: approve with the prefilled create form, or decline. Press e to read the email the requester gets."
    "Setup checklist|test@example.com|/t/setup-in-progress-cup/|The dashboard checklist lists Leagues, an optional 'Time window' step ('not set'), Fields, Referees, Teams, Stages. Compare with /t/rcj-demo-open-2026/ where most steps are done and the window reads 09:00-17:00."
    "Daily time window|test@example.com|/t/setup-in-progress-cup/edit/|Set 'Day starts at' 09:00 and 'Day ends at' 17:00 and save. The checklist step now shows the hours. Try only one of the two, or end before start: friendly errors."
    "League picker|test@example.com|/t/setup-in-progress-cup/leagues/select/|Soccer Open, Lightweight and Entry can be ticked; Rescue and OnStage are listed as coming soon. Tick two and save, then untick one: it is deleted. A league with teams, stages or fields stays locked."
    "League with its own hours|test@example.com|/t/rcj-demo-open-2026/leagues/LW/edit/|The 'Daily hours' panel holds Lightweight's own 10:00-16:00, and the help text names the tournament's hours. Both or neither."
    "Fill field availability|test@example.com|/t/rcj-demo-open-2026/leagues/OPEN/fields/|Press 'Fill availability from time window': Fields 1 and 2 get 09:00-17:00 on all 3 days. Press it again: nothing is added. Do the same for LW (Fields 3-4 get 10:00-16:00)."
    "Format suggestions (slice 5)|test@example.com|/t/rcj-demo-open-2026/leagues/OPEN/|With 10 teams and no stages the league shows 'Suggested formats', ranked by fit with the field time (fill availability first, else the fit is unknown). Apply one: the stages are created."
    "Host join panel + QR|test@example.com|/t/rcj-demo-open-2026/referees/|The join panel shows /join/${code}/, a copy button, a QR code and the code, with New link and Turn off (both ask first), and says who else sees the link. Pending volunteer requests are listed at the top."
    "Members see the join link|ref@example.com or editor@example.com (P)|/t/rcj-demo-open-2026/|Members get an 'Invite referees' panel with the link and QR. As the host, untick 'Show the referee join link to members' on the tournament edit page and it disappears for them. Signed out, it never shows."
    "Join as a referee with the code|guest@example.com (P, signed out)|/join/${code}/|Signed out, you are sent to sign in with a note that you are joining as a referee. Use the magic link (press m after submitting guest@example.com). Fill in name + leagues: you land on My schedule; the host gets a toast and sees you active, with availability from the time window."
    "Volunteer QR on the public page|signed out (P)|/t/rcj-demo-open-2026/|Below the leagues there is a 'Volunteer' panel with a link and QR. As a user who has not asked yet, /t/rcj-demo-open-2026/volunteer/ shows the volunteer form (name, up to three role wishes, days, details, note) and then a pending status page. vol1 sees pending; vol3 sees declined and can ask again."
    "Approve and deny volunteers|test@example.com|/t/rcj-demo-open-2026/referees/|The dashboard counts pending requests. Approve Vera Lopes: she becomes an active referee. Deny Marco Rossi (asks first). Press e after each to read the email; vol2 now sees the decline on /t/rcj-demo-open-2026/volunteer/."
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
    printf '\n  %sAccounts (password %s):%s test@ (host)  editor@  ref@  vol1@ vol2@ vol3@  org@  guest@  — all @example.com\n' "$d" "$PASSWORD" "$z"
    printf '  %sSwitch user:%s log out (top bar), then /admin/login/ — or use a private window (P).\n' "$d" "$z"
    printf '\n  %s[o]%s open  %s[P]%s open in private window  %s[a]%s password login page  %s[m]%s open latest magic link\n' "$b" "$z" "$b" "$z" "$b" "$z" "$b" "$z"
    printf '  %s[e]%s last email  %s[enter/n]%s next  %s[p]%s previous  %s[q]%s quit\n' "$b" "$z" "$b" "$z" "$b" "$z" "$b" "$z"
    read -r -s -n1 key || true
    case "$key" in
      o) open_url "${BASE}${f[2]}" ;;
      P) open_private "${BASE}${f[2]}" ;;
      a) open_url "${BASE}/admin/login/?next=${f[2]}" ;;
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
