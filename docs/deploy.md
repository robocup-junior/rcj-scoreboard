# Deploying rcj-scoreboard on Portainer

The production stack (issue #37, design spec §15) is
`docker-compose.portainer.yml`: a `web` container (gunicorn, non-root,
WhiteNoise-compressed static files), a `db` container (Postgres 16)
and a `backup` container (see [Backups](#backups)), with named volumes
for the database, for uploaded files (robot photos, Rescue
cabinet/document/survey uploads) and for backups.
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
   `python manage.py createsuperuser`. Further admins can be promoted
   from Django admin afterwards.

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
- **Database** lives in the `postgres_data` volume; the `backup`
  service dumps it (and the uploaded files) into the `backups` volume,
  see [Backups](#backups) below.
- **Scaling**: `GUNICORN_WORKERS` (default 2) is plenty for a
  single-tournament host; raise it on bigger machines.
- **Deviation from issue #37**: the web service runs plain gunicorn
  WSGI workers, not gunicorn+uvicorn — the app is WSGI
  (`rcj_scoreboard.wsgi`), has no async views, and the sibling
  projects deploy the same way. Revisit if/when something needs ASGI.
- **Metrics** (`/metrics/`, issue #44) and **Sentry** are Phase 2 /
  opt-in items, not included here.

## Backups

The `backup` service (`Dockerfile.backup`: the `postgres:16` image plus
`scripts/backup.sh` and `scripts/restore.sh`) writes into the `backups`
volume:

| Directory  | What                                                     | Kept (env)                  |
|------------|----------------------------------------------------------|-----------------------------|
| `daily/`   | `pg_dump -Fc` at `BACKUP_NIGHTLY_HOUR` (UTC, default 3)  | 30 (`BACKUP_KEEP_DAILY`)    |
| `monthly/` | the first daily dump of each month (a hard link)         | 12 (`BACKUP_KEEP_MONTHLY`)  |
| `hourly/`  | `pg_dump -Fc` on the hour while hourly mode is on        | 72 (`BACKUP_KEEP_HOURLY`)   |
| `media/`   | `tar` of `/data/media` (uploaded files), with each daily | 7 (`BACKUP_KEEP_MEDIA`)     |

- Each `BACKUP_KEEP_*` count must be a whole number of at least 1
  (no leading zeros); otherwise the service logs which one is wrong and
  stops before writing or pruning any dump.
- **Hourly mode** (`BACKUP_HOURLY`): `auto` (default) turns it on while
  any tournament's `start_date`–`end_date` lies within
  `BACKUP_WINDOW_DAYS` (default 1) of today, so no one has to remember
  to flip it; `on` / `off` force it either way. If the tournament query
  itself fails, `auto` logs the error and takes the hourly dump anyway.
- On start (every redeploy), and on any hour after a failed nightly
  dump, the service takes a daily dump if the newest one is over 24
  hours old. Its healthcheck turns *unhealthy* once the newest daily
  dump is over 25 hours old — watch for that in Portainer.
- Dumps are written as `*.partial` and renamed when complete, so a
  `*.dump` file is never truncated.
- **Media** is covered by the nightly tar only (not hourly): files
  uploaded since the last night are lost if the host's disk is. The
  uploads are mostly compressed already (JPEG photos, PDFs, zips,
  videos), so the tar is uncompressed. Each archive holds every upload,
  Rescue documents of up to 500 MB included, so mind the volume size
  and lower `BACKUP_KEEP_MEDIA` if needed.

### Off-host copy (operator step, required)

The `backups` volume lives on the same Docker host as the database, so
on its own it protects against mistakes (a bad migration, a deleted
tournament), not against losing the host. Copy it off the host with
whatever the server already uses, e.g. a host cron job running
`rclone sync` or `restic backup` over the volume's directory
(`docker volume inspect rcj-scoreboard_backups --format '{{ .Mountpoint }}'`;
the prefix is the Portainer stack name). Retention on the remote side is
configured there, not here.

## Restoring from a backup

All commands run in the `backup` container (Portainer → *Containers* →
`backup` → *Console*, `/bin/bash`), which already has the database
credentials. `ls /backups/*/` lists the available dumps.

### Verify a dump (do this once a quarter)

```sh
restore.sh verify /backups/daily/rcj_scoreboard-<stamp>.dump
```

`restore.sh verify` restores the dump into a throwaway database, prints
the table / migration / tournament counts and drops it again; the live
database is not touched. CI runs the same round trip on every push
(the "Backup/restore smoke test" step).

### Restore the database

1. **Stop `web`** (Portainer → *Containers* → `web` → *Stop*) so nobody
   writes while the data is swapped.
2. In the `backup` console:

   ```sh
   restore.sh restore /backups/daily/rcj_scoreboard-<stamp>.dump rcj_scoreboard
   ```

   The dump is loaded into a scratch database first; only if
   that succeeds is `rcj_scoreboard` dropped and the new copy renamed
   into place. A broken dump therefore leaves the live database as it
   was. Should the swap itself fail (dropping `rcj_scoreboard` or the
   rename), the script names the scratch database that holds the
   restored data; if `rcj_scoreboard` is gone, rename it by hand with
   `ALTER DATABASE ... RENAME`.
   To inspect an old state without replacing anything, restore
   into another name instead (e.g. `... rcj_scoreboard_20260930`) and
   drop it afterwards with `dropdb`.
3. **Start `web`** again. `start-web.sh` runs `migrate`, so an older
   dump is brought up to the deployed schema.

### Restore uploaded files

The `backup` container mounts the uploaded files read-only; extract with a
one-off container from the Docker host instead (stack name prefix as
above):

```sh
docker run --rm \
  -v rcj-scoreboard_media_data:/data/media \
  -v rcj-scoreboard_backups:/backups:ro \
  postgres:16 tar --numeric-owner -xpf /backups/media/media-<stamp>.tar -C /data/media
```

`--numeric-owner` keeps the files' uid (the web image's `app` user), so the
restored files stay readable by `web`.
