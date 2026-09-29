# Deploying rcj-scoreboard on Portainer

The production stack (issue #37, design spec §15) is
`docker-compose.portainer.yml`: a `web` container (gunicorn, non-root,
WhiteNoise-compressed static files) and a `db` container (Postgres 16),
with named volumes for the database and for uploaded robot photos.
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
   - **Cap the request body size**, e.g. nginx `client_max_body_size
     12m`. Robot photo uploads are limited to 10 MB at the form layer,
     but Django enforces that only after parsing the body to temp
     storage — the proxy cap is the real guard against oversized
     uploads.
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
- **Uploaded photos** live in the `media_data` volume mounted at
  `/data/media` (`MEDIA_ROOT`). They are private tournament content
  served through an authorization-checked Django view — the proxy must
  NOT serve `/media/` directly.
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
