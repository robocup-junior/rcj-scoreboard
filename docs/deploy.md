# Deploying rcj-scoreboard on Portainer

The production stack (issue #37, design spec §15) is
`docker-compose.portainer.yml`: a `web` container (gunicorn, non-root,
WhiteNoise-compressed static files) and a `db` container (Postgres 16),
with named volumes for the database and for uploaded files (robot photos,
Rescue cabinet/document/survey uploads).
House style matches `rcj-slot-manager`.

## One-time setup

1. **Create the stack.** Portainer → *Stacks* → *Add stack* →
   *Repository*, pointing at this repo (`main` branch, compose path
   `docker-compose.portainer.yml`).
2. **Set environment variables.** Copy `.env.portainer.example` into
   the stack's *Environment variables* section and fill in real values.
   Required: `DJANGO_SECRET_KEY`, `POSTGRES_PASSWORD`, `ALLOWED_HOSTS`,
   `CSRF_TRUSTED_ORIGINS`, plus the mail settings (magic-link login
   sends email; without a working SMTP host nobody can log in).
   Optional `EMAIL_TIMEOUT` (seconds, default 10) bounds each SMTP
   connect/send, and `MAIL_BATCH_SECONDS` (default 90) bounds a whole bulk
   mail request: teams not reached in time are listed for a resend instead
   of the gunicorn worker (120 s timeout) being killed mid-batch. Keep
   `MAIL_BATCH_SECONDS + EMAIL_TIMEOUT` below 120.
   The settings module refuses to boot with `DEBUG=False` and dev-ish
   values (dev SECRET_KEY, loopback/`*` ALLOWED_HOSTS) — see the
   production-safety tripwires at the bottom of
   `rcj_scoreboard/settings.py`. Rate-limit counters (login, referee API)
   live in the stack's Postgres via `CACHE_URL` (default
   `dbcache://rcj_cache_table`; `start-web.sh` creates the table), and
   settings also refuse a process-local cache when `DEBUG=False`.
   Database-cache increments are not atomic, so the limits are
   approximate when requests overlap, which is acceptable for hourly
   abuse limits.
3. **Enable the stack webhook.** Stack → *Webhooks* → enable, copy the
   URL into this repo's GitHub Actions secret `PORTAINER_WEBHOOK_URL`.
   The `deploy` job in `.github/workflows/ci.yml` POSTs to it after
   every green build of `main`; Portainer then pulls and redeploys.
4. **Front with a TLS-terminating reverse proxy** (nginx/traefik/Caddy):
   - Forward to the stack's `APP_PORT` (default 8000).
   - Set `X-Forwarded-Proto` (and strip it from inbound requests). The
     stack sets `USE_X_FORWARDED_PROTO=1` so Django trusts it for
     `request.is_secure()` and the CSRF origin check.
   - Set `X-Forwarded-For` (append the client address; nginx
     `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for`,
     traefik and Caddy do it by default). Rate limits identify clients
     by it — the stack defaults `TRUSTED_PROXY_HOPS=1` for exactly this
     one proxy; raise it only if you chain more proxies in front.
   - **Cap the request body size.** Django enforces the per-file limits
     only after the body has been parsed to temp storage, so the proxy
     cap is the real guard against oversized uploads. Keep a small
     default and raise it only on the routes that accept large files:

     | Route (under `/t/<slug>/`) | Largest file (form limit) | Proxy cap |
     |---|---|---|
     | everything else (robot photos 10 MB, answer images 5 MB) | 10 MB | `12m` |
     | `rescue/team/<pk>/<token>/survey/<pk>/` (survey file) | 20 MB | `25m` |
     | `rescue/cabinet/league/<abbrev>/`, `rescue/cabinet/team/<pk>/` (host Cabinet) | 100 MB | `105m` |
     | `rescue/team/<pk>/<token>/document/` (document portal: picture 5, pdf 20, zip 50, movie 500 MB) | 500 MB | `520m` |

     Each cap is the largest file on that route plus headroom for the
     multipart encoding and the form's text fields. The document portal
     posts every file question in one request, so a team uploading
     several large files at once can exceed `520m`; they get an nginx
     413 and should save the files one at a time (already uploaded files
     are kept when a later save leaves that input empty). nginx example:

     ```nginx
     client_max_body_size 12m;

     location ~ ^/t/[^/]+/rescue/team/\d+/[^/]+/document/$ {
         client_max_body_size 520m;
         proxy_pass http://127.0.0.1:8000;   # same proxy_* headers as below
     }
     location ~ ^/t/[^/]+/rescue/cabinet/(league/[^/]+|team/\d+)/$ {
         client_max_body_size 105m;
         proxy_pass http://127.0.0.1:8000;
     }
     location ~ ^/t/[^/]+/rescue/team/\d+/[^/]+/survey/\d+/$ {
         client_max_body_size 25m;
         proxy_pass http://127.0.0.1:8000;
     }
     location / {
         proxy_pass http://127.0.0.1:8000;
     }
     ```

     Leave nginx request buffering on (the default,
     `proxy_request_buffering on`): the proxy receives the whole upload
     before forwarding it, so a slow 500 MB upload does not hold one of
     the sync gunicorn workers (`--timeout 120`) for its full duration.
5. **Create the first site admin.** No account is granted admin rights
   automatically. Once the stack is up, open a console on the `web`
   container (Portainer → *Containers* → `web` → *Console*) and run
   `python manage.py site_admin grant you@example.org`. It creates the
   account if there is none; there is no password, so sign in with the
   emailed link as usual. Further site admins are granted (and revoked)
   the same way, from the console only; see
   [Break-glass fixes](#break-glass-fixes).

## What happens on each deploy

- CI (`lint-and-test`) must pass first; the `deploy` job only runs on
  `push` to `main`.
- Portainer pulls the repo, rebuilds the image (dependency install and
  `collectstatic` happen at build time, off the startup critical path)
  and recreates the containers.
- `scripts/start-web.sh` waits for Postgres, runs
  `manage.py migrate --noinput`, then execs gunicorn.
- Health: Docker probes `/healthz/` (200 = DB reachable, 503
  otherwise); `db` has a `pg_isready` healthcheck and `web` waits for
  it to be healthy.

## Operational notes

- **Logs** are structured JSON on stdout (`docker logs`-friendly;
  spec §15). `DJANGO_LOG_LEVEL` controls verbosity; `LOG_JSON=0`
  switches back to plain lines if needed.
- **Uploaded files** (robot photos, Rescue cabinet, document and survey
  uploads) live in the `media_data` volume mounted at `/data/media`
  (`MEDIA_ROOT`). They are private tournament content served through
  authorization-checked Django views — the proxy must NOT serve `/media/`
  directly.
- **Database** lives in the `postgres_data` volume. Backups (nightly
  `pg_dump` + tournament-window hourly) are tracked separately in
  issue #39 and are not part of this stack yet.
- **Django admin is off.** `/admin/` is not mounted in production. Fixes
  that have no page in the app yet are management commands, and
  re-enabling admin is the last resort; see
  [Break-glass fixes](#break-glass-fixes).
- **Scaling**: `GUNICORN_WORKERS` (default 2) is plenty for a
  single-tournament host; raise it on bigger machines.
- **Deviation from issue #37**: the web service runs plain gunicorn
  WSGI workers, not gunicorn+uvicorn — the app is WSGI
  (`rcj_scoreboard.wsgi`), has no async views, and the sibling
  projects deploy the same way. Revisit if/when something needs ASGI.
- **Metrics** (`/metrics/`, issue #44) and **Sentry** are Phase 2 /
  opt-in items, not included here.

## Break-glass fixes

Production runs without Django admin: `/admin/` is mounted only when
`DJANGO_ADMIN_ENABLED` is set. It defaults to `DEBUG`, so local
development keeps it and the production stack (`DEBUG` empty) does not.
The few fixes that have no page in the app yet are management commands.
Run them from a console on the `web` container (Portainer →
*Containers* → `web` → *Console*):

| Command | What it does |
|---|---|
| `python manage.py site_admin grant EMAIL` | Make EMAIL a site admin. Creates a passwordless account if there is none |
| `python manage.py site_admin revoke EMAIL` / `list` | Take site admin away / list the site admins |
| `python manage.py region_admin grant EMAIL REGION` | Make EMAIL an admin of REGION (a slug from `core/regions.py`, e.g. `germany`) |
| `python manage.py region_admin revoke EMAIL [REGION]` | Take one region, or every region, away from EMAIL |
| `python manage.py region_admin list [EMAIL] [--region REGION]` | List region admins |
| `python manage.py user show EMAIL` | The account and everything it holds: site admin, regions, hosted tournaments, staff roles |
| `python manage.py user deactivate EMAIL` / `reactivate EMAIL` | A deactivated account cannot sign in and holds no rights |
| `python manage.py user set-email EMAIL NEW_EMAIL` | Change the address the account signs in with (accounts are not merged) |
| `python manage.py user set-name EMAIL FIRST LAST` | Set the name (`''` clears one) |
| `python manage.py tournament host add SLUG EMAIL` / `host remove SLUG EMAIL` | Add or remove a host, e.g. when the last host has left |
| `python manage.py tournament unarchive SLUG` | Make an archived tournament editable again |
| `python manage.py tournament set-region SLUG REGION` | Move a tournament to another region (its region admins change with it) |

Every write action takes `--dry-run`: run it first, read what it would
change, then run it again without the flag. Running a command twice is
harmless: the second run reports that nothing changed. Each change is
printed and logged as a JSON line from the `core.break_glass` logger
with `"via": "cli"` (in `docker logs web`). Changes to a tournament also
show in its Activity, as made by "Server command line".

### Last resort: Django admin

For anything the commands do not cover, Django admin can be switched on
for a short while:

1. Take a backup of the database first.
2. Set `DJANGO_ADMIN_ENABLED=1` in the stack's environment variables and
   restart `web` (Portainer → *Stacks* → *Update the stack*). While it is
   on, every start prints the system-check warning
   `rcj_scoreboard.W001`.
3. Sign in to the app with the emailed link as a site admin, then open
   `/admin/`. Only active site admins (superusers) get in; `is_staff`
   alone grants nothing.
4. Fix the data, and note down what you changed. **Admin edits bypass
   the archive lock**: admin edits an archived tournament as if it were
   open. Admin changes to accounts, region admins, hosts, field playing
   times and Soccer stage settings leave no entry in Activity.
5. Remove `DJANGO_ADMIN_ENABLED` (or set it to `0`) and restart `web`
   again. Check that `/admin/` is a 404.

`python manage.py shell` remains for anything else.
