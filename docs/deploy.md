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
   abuse limits. Settings give the database cache a default `TIMEOUT` of
   one hour and `MAX_ENTRIES` of 100000, so a counter lasts its whole
   hour instead of expiring after 5 idle minutes or being culled by a
   burst of clients; a `?timeout=` or `?max_entries=` in `CACHE_URL`
   overrides them.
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
     one proxy; raise it only if you chain more proxies in front. With
     `USE_X_FORWARDED_PROTO` on, settings refuse to boot when
     `TRUSTED_PROXY_HOPS` is 0, because every client would then share the
     proxy's one rate-limit bucket.
   - Accounts created by login requests are capped site-wide:
     `LOGIN_EMAILS_PER_HOUR` (default 500). Past it, an address with no
     account gets no account and no mail, and the "link sent" page tells every
     visitor that new addresses cannot be served right now. Existing accounts
     are never blocked by it, and invite mails sent when a host adds a person
     do not count. Raise it for a very large event.
   - **Cap the request body size.** Django enforces the per-file limits
     only after the body has been parsed to temp storage, so the proxy
     cap is the real guard against oversized uploads. Keep a small
     default and raise it only on the routes that accept large files:

     | Route (under `/t/<slug>/`) | Largest file (form limit) | Proxy cap |
     |---|---|---|
     | everything else (answer images 5 MB) | 10 MB | `12m` |
     | `leagues/<abbrev>/inspection/teams/<pk>/robots/<n>/photos/` (robot photos, kept as originals) | 20 MB | `25m` |
     | `rescue/team/<pk>/<token>/survey/<pk>/` (survey file) | 20 MB | `25m` |
     | `rescue/cabinet/league/<abbrev>/`, `rescue/cabinet/team/<pk>/` (host Cabinet) | 100 MB | `105m` |
     | `rescue/team/<pk>/<token>/document/` (document portal: picture 5, pdf 20, zip 50, movie 500 MB) | 500 MB | `520m` |

     Each cap is the largest file on that route plus headroom for the
     multipart encoding and the form's text fields. Django's own limits in
     `rcj_scoreboard/settings.py` do not replace these caps:
     `DATA_UPLOAD_MAX_MEMORY_SIZE` (2.5 MiB) bounds only the non-file part
     of a request (form fields, JSON), and `FILE_UPLOAD_MAX_MEMORY_SIZE`
     (2.5 MiB) only decides when an upload is spooled to a temp file, so a
     10 MB robot photo passes Django and must also fit the proxy's
     `client_max_body_size`. If you lower a proxy cap below a form's limit,
     uploads that size get a 413 from the proxy. The document portal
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
     location ~ ^/t/[^/]+/leagues/[^/]+/inspection/teams/\d+/robots/\d+/photos/$ {
         client_max_body_size 25m;       # robot photos: 20 MB limit in the app
         proxy_pass http://127.0.0.1:8000;
     }
     location / {
         proxy_pass http://127.0.0.1:8000;
     }
     ```

     Robot photos are stored as the originals (JPEG/PNG/WebP, up to 20 MB
     each, EXIF kept) with a 480 px thumbnail beside them; the pages show
     the thumbnails. Files above `FILE_UPLOAD_MAX_MEMORY_SIZE` (set
     explicitly since #407) are spooled to a temp file by Django, which is
     fine. Plan the `MEDIA_ROOT` volume and its backups for 3-12 MB per
     photo. Thumbnails for photos uploaded before the thumbnail feature
     are made automatically on each start (`backfill_robot_photo_thumbnails`
     in `scripts/start-web.sh`, backgrounded); no manual step is needed.

     Robot photo originals uploaded before EXIF/GPS stripping existed are
     cleaned by `python manage.py strip_robot_photo_metadata` (`--dry-run`
     first to count). This is a manual one-time command, not run on each
     start, because it reads every original. It is idempotent.

     After a deploy that raises the Activity tag version (`TAG_VERSION` in
     `core/activity_tags.py`; #399), run
     `python manage.py backfill_activity_tags` (a dry run that counts), then
     `python manage.py backfill_activity_tags --apply` once. It can run in
     the background, for example `docker exec -d <web> python manage.py
     backfill_activity_tags --apply`, and the site keeps working while it
     runs. It re-tags older Activity entries in batches
     (`--batch`, `--tournament <slug>`), is safe to re-run, and works on
     archived tournaments (it rewrites log entries only).

     Leave nginx request buffering on (the default,
     `proxy_request_buffering on`): the proxy receives the whole upload
     before forwarding it, so a slow 500 MB upload does not hold one of
     the sync gunicorn workers (`--timeout 120`) for its full duration.
5. **Create the first site admin.** No account is granted admin rights
   automatically. Once the stack is up, open a console on the `web`
   container (Portainer → *Containers* → `web` → *Console*) and run
   `python manage.py createsuperuser`. Further admins can be promoted
   from Django admin afterwards.

## What happens on each deploy

- CI (`lint-and-test`) must pass first; the `deploy` job only runs on
  `push` to `main`.
- Portainer pulls the repo, rebuilds the image (dependency install and
  `collectstatic` happen at build time, off the startup critical path)
  and recreates the containers.
- `scripts/start-web.sh` waits for Postgres, runs
  `manage.py migrate --noinput` and `createcachetable`, starts
  `backfill_robot_photo_thumbnails` in the background (idempotent; a failure
  is logged as a `WARNING` and never stops startup), then execs gunicorn.
  Other one-off commands are not run on start; see the manual list below.
- Health: Docker probes `/healthz/` (200 = DB reachable, 503
  otherwise); `db` has a `pg_isready` healthcheck and `web` waits for
  it to be healthy.

## Operational notes

- **Logs** are structured JSON on stdout (`docker logs`-friendly;
  spec §15). `DJANGO_LOG_LEVEL` controls verbosity; `LOG_JSON=0`
  switches back to plain lines if needed.
- **Referee planner** (#382): runs OR-Tools CP-SAT inside the web process. The
  `ortools` wheel (about 170 MB in the image with numpy and pandas) has CPython 3.14
  builds for linux x86_64 and aarch64, so the `python:3.14-slim` image needs no
  compiler. `REFEREE_SOLVER_ENABLED=0` hides the planner; it also hides itself, with
  the reason, if the library fails to import. A run plans one day or one stage (at most
  200 matches) and is capped by the plan setting's time limit, model build included, so it
  ends well inside gunicorn's 30 s worker timeout. Under load the same input can return a
  different, equally good plan, because the search stops on the clock. Whole-event planning
  waits for the background worker (#184).
- **Uploaded files** (robot photos, Rescue cabinet, document and survey
  uploads) live in the `media_data` volume mounted at `/data/media`
  (`MEDIA_ROOT`). They are private tournament content served through
  authorization-checked Django views — the proxy must NOT serve `/media/`
  directly.
- **Notifications** (#184: reminders and change notices) are queued in the database and sent
  by `python manage.py send_due_notifications`. One call is one idempotent pass (plan what
  is due, send what is queued, record a heartbeat), and it is safe to run from several
  places at once, so whatever scheduler the team picks can call it. **That choice is open**
  (a `notifier` container looping every minute, a host cron line such as
  `* * * * * docker exec <web> python manage.py send_due_notifications`, or a task queue;
  discussed on #184) and no worker is deployed yet: until something calls the command,
  messages stay queued and the Notifications settings page shows "Not running".
  `PUBLIC_BASE_URL` must be set (links in mails cannot come from a request); the
  `NOTIFY_*` and `FOLLOW_EMAILS_PER_HOUR` limits are in `.env.portainer.example`.
  `send_due_notifications --check` exits 1 when no pass ran in the last
  `NOTIFIER_STALE_SECONDS` (180), for use as a healthcheck; `--dry-run` writes and sends
  nothing. Delivery is at-least-once: a crash between the SMTP send and the status update
  can resend one message. Notification mail is tracked (sent, opened, link clicked) like
  composed mail, and the mail says so; see `docs/data-protection.md`.
- **Database** lives in the `postgres_data` volume. Backups (nightly
  `pg_dump` + tournament-window hourly) are tracked separately in
  issue #39 and are not part of this stack yet.
- **Scaling**: `GUNICORN_WORKERS` (default 2) is plenty for a
  single-tournament host; raise it on bigger machines.
- **Deviation from issue #37**: the web service runs plain gunicorn
  WSGI workers, not gunicorn+uvicorn — the app is WSGI
  (`rcj_scoreboard.wsgi`), has no async views, and the sibling
  projects deploy the same way. Revisit if/when something needs ASGI.
- **Metrics** (`/metrics/`, issue #44) and **Sentry** are Phase 2 /
  opt-in items, not included here.

- **iCal calendar feeds** (issue #411). Hosts subscribe a tournament to shared calendars
  (Settings, Event blocks, Calendar feeds). Syncing is one idempotent command; the app starts
  no worker of its own, so something has to call it. Pick whichever fits the deployment:
  - host cron: `*/5 * * * * docker exec <web> python manage.py sync_calendar_feeds --once`;
  - a loop container: `python manage.py sync_calendar_feeds` (checks every `--every` seconds,
    60 by default, and stops cleanly on SIGTERM);
  - the notifier tick of issue #184: its loop calls `core.periodic.run_tick()`, which runs the
    same job (`core/periodic.py` lists the tick tasks), so no second container is needed.

  A feed is checked when its own interval (at least 15 minutes) has passed, its tournament is
  not archived and today is within 14 days before the start to a day after the end. "Sync now"
  on the feed page works without any runner; until one has ticked in the last 20 minutes the
  feed pages say "Automatic sync is not running". `sync_calendar_feeds --dry-run` lists what
  would run. Settings: `ICAL_MAX_BYTES` (5 MB), `ICAL_MAX_EVENTS` (5000), `ICAL_FEEDS_PER_TOURNAMENT`
  (10), `ICAL_CONNECT_TIMEOUT` / `ICAL_READ_TIMEOUT` / `ICAL_FETCH_TIMEOUT` (5 / 10 / 15 s),
  `ICAL_ALLOWED_PORTS` (443; add a port for a self-hosted calendar on another https port),
  `ICAL_EXPORT_MAX_EVENTS` (5000). Feeds must be `https`. The server fetches the address a
  host typed in, so it only connects to public addresses (no private, loopback, link-local or
  cloud-metadata ranges, re-checked on every redirect); if a calendar is on an internal host
  it cannot be used. Set `PUBLIC_BASE_URL` so a feed that points at this site's own
  calendar export is refused and exported event ids carry the site's host name.
  Calendar export links (`/ical/<token>.ics`) are private bearer URLs. The app's own logs
  redact them (`/ical/[redacted]`); keep the reverse proxy's access log private or have it
  drop that path, because it records full request paths. The per-token rate limit needs the
  shared cache (`CACHE_URL`), as the other rate limits do.

- **Licences of the iCal libraries.** `icalendar` is BSD; `recurring-ical-events` is
  LGPL-3.0, pure Python and used unmodified as an ordinary dependency (installed from PyPI,
  not copied into the repository).
