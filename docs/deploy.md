# Deploying rcj-scoreboard on Portainer

The production stack (issue #37, design spec §15) is
`docker-compose.portainer.yml`: a `web` container (gunicorn, non-root,
WhiteNoise-compressed static files) and a `db` container (Postgres 16),
with named volumes for the database and for uploaded files (robot photos,
Cabinet and document uploads).
House style matches `rcj-slot-manager`.

## One-time setup

1. **Create the stack.** Portainer → *Stacks* → *Add stack* →
   *Repository*, pointing at this repo (`main` branch, compose path
   `docker-compose.portainer.yml`).
2. **Set environment variables.** Copy `.env.portainer.example` into
   the stack's *Environment variables* section and fill in real values.
   Required: `DJANGO_SECRET_KEY`, `POSTGRES_PASSWORD`, `ALLOWED_HOSTS`,
   `CSRF_TRUSTED_ORIGINS`, plus the mail settings (magic-link sign-in
   sends email; without a working SMTP host nobody can sign in).
   Optional `EMAIL_TIMEOUT` (seconds, default 10) bounds each SMTP
   connect/send, and `MAIL_BATCH_SECONDS` (default 90) bounds a whole bulk
   mail request: teams not reached in time are listed for a resend instead
   of the gunicorn worker (120 s timeout) being killed mid-batch. Keep
   `MAIL_BATCH_SECONDS + EMAIL_TIMEOUT` below 120.
   The settings module refuses to boot with `DEBUG=False` and dev-ish
   values (dev SECRET_KEY, loopback/`*` ALLOWED_HOSTS) — see the
   production-safety tripwires at the bottom of
   `rcj_scoreboard/settings.py`. Rate-limit counters (sign-in, referee API)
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
     are never blocked by it, and invite mails sent when an organizer adds a person
     do not count. Raise it for a very large event.
   - **Cap the request body size.** Django enforces the per-file limits
     only after the body has been parsed to temp storage, so the proxy
     cap is the real guard against oversized uploads. Keep a small
     default and raise it only on the routes that accept large files:

     | Route (under `/t/<slug>/`) | Largest file (form limit) | Proxy cap |
     |---|---|---|
     | everything else (answer images 5 MB) | 10 MB | `12m` |
     | `inspection/teams/<pk>/photos/` (robot and team photos, kept as originals) | 20 MB | `25m` |
     | `cabinet/everyone/`, `cabinet/sport/<sport>/`, `cabinet/league/<abbrev>/`, `cabinet/team/<pk>/` (host Cabinet uploads) | 100 MB | `105m` |
     | `leagues/<abbrev>/documents/<pk>/files/` (Cabinet picker upload in the description editor) | 100 MB | `105m` |
     | `team/<pk>/documents/<pk>/answer-file/` (portal file answer, one file per request: the largest `max_file_mb` an organizer sets on a question; the shipped templates go up to 500 MB, the default is 20 MB) | the largest `max_file_mb` set on a question (500 MB in the shipped templates) | that size plus 20 MB headroom (`520m` for 500 MB) |
     | `team/<pk>/documents/<pk>/upload-image/` (answer images) | 5 MB | default |

     Each cap is the largest file on that route plus headroom for the
     multipart encoding and the form's text fields. Django's own limits in
     `rcj_scoreboard/settings.py` do not replace these caps:
     `DATA_UPLOAD_MAX_MEMORY_SIZE` (2.5 MiB) bounds only the non-file part
     of a request (form fields, JSON), and `FILE_UPLOAD_MAX_MEMORY_SIZE`
     (2.5 MiB) only decides when an upload is spooled to a temp file, so a
     10 MB robot photo passes Django and must also fit the proxy's
     `client_max_body_size`. If you lower a proxy cap below a form's limit,
     uploads that size get a 413 from the proxy. The document portal uploads each file question in its own request, so a single file is the most `520m` has to hold. nginx example:

     ```nginx
     client_max_body_size 12m;

     location ~ ^/t/[^/]+/team/\d+/documents/\d+/answer-file/$ {
         client_max_body_size 520m;
         proxy_pass http://127.0.0.1:8000;   # same proxy_* headers as below
     }
     location ~ ^/t/[^/]+/cabinet/(everyone|sport/[^/]+|league/[^/]+|team/\d+)/$ {
         client_max_body_size 105m;
         proxy_pass http://127.0.0.1:8000;
     }
     location ~ ^/t/[^/]+/leagues/[^/]+/documents/\d+/files/$ {
         client_max_body_size 105m;       # Cabinet picker upload
         proxy_pass http://127.0.0.1:8000;
     }
     location ~ ^/t/[^/]+/inspection/teams/\d+/photos/$ {
         client_max_body_size 25m;       # robot and team photos: 20 MB limit in the app
         proxy_pass http://127.0.0.1:8000;
     }
     location / {
         proxy_pass http://127.0.0.1:8000;
     }
     ```

     Robot photos are stored as the originals (JPEG/PNG/WebP, up to 20 MB
     each, EXIF/GPS stripped on upload) with a 480 px thumbnail beside them;
     the pages show the thumbnails. Files above `FILE_UPLOAD_MAX_MEMORY_SIZE`
     (set explicitly since #407) are spooled to a temp file by Django, which
     is fine. Plan the `MEDIA_ROOT` volume and its backups for 3-12 MB per
     photo.

     After a deploy that raises the Activity tag version (`TAG_VERSION` in
     `core/activity/tags.py`; #399), run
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
   from Django admin afterwards. Region admins are granted there too (Django admin, *Region admins*); the app has no page for it.

## What happens on each deploy

- CI (`lint-and-test`) must pass first; the `deploy` job only runs on
  `push` to `main`.
- Portainer pulls the repo, rebuilds the image (dependency install and
  `collectstatic` happen at build time, off the startup critical path)
  and recreates the containers.
- `scripts/start-web.sh` waits for Postgres, runs
  `manage.py migrate --noinput` and `createcachetable`, then execs gunicorn.
  Other one-off commands are not run on start; see the manual list below.
- Health: Docker probes `/healthz/` (200 = DB reachable, 503
  otherwise); `db` has a `pg_isready` healthcheck and `web` waits for
  it to be healthy.

## Notes for the standings template release (#639)

Hosts can upload a PDF template for printed standings (`StandingsTemplate`). Until the first
production deploy the change lives in core `0001_initial`, not in a new migration, so `migrate`
does nothing on a database that already has core `0001` applied, and the app then fails on the
missing `core_standingstemplate` table. On such a database (the Portainer test stack, local
demos) create the table once in `psql` (`docker exec -it <db> psql -U rcj -d rcj_scoreboard`):

```sql
CREATE TABLE "core_standingstemplate" ("id" bigint NOT NULL PRIMARY KEY GENERATED BY DEFAULT AS IDENTITY, "filename" varchar(255) NOT NULL, "background" bytea NOT NULL, "digest" varchar(64) NOT NULL, "box" jsonb NOT NULL, "updated_at" timestamp with time zone NOT NULL, "tournament_id" bigint NOT NULL UNIQUE);
ALTER TABLE "core_standingstemplate" ADD CONSTRAINT "core_standingstempla_tournament_id_932cb7a3_fk_core_tour" FOREIGN KEY ("tournament_id") REFERENCES "core_tournament" ("id") DEFERRABLE INITIALLY DEFERRED;
```

These are the statements `python manage.py sqlmigrate core 0001` prints for the table.

To go back: the old code leaves the table in place, and a tournament with a saved sheet then
cannot be deleted (the database refuses because of the sheet's row). To keep the sheets, save
them first with `docker exec <web> python manage.py dumpdata core.StandingsTemplate >
standings-templates.json`. Once the revert is deployed, run `DROP TABLE
"core_standingstemplate";` in `psql`. To go forward again, run the two statements above before
the new code starts, then `docker exec -i <web> python manage.py loaddata --format json - <
standings-templates.json` if you saved them (first remove the entries of tournaments deleted in
the meantime; `loaddata` refuses a sheet whose tournament is gone).


## Notes for the venue screens release (#642)

Saved venue screens add three tables: `ScreenConfig`, `ScreenGroup` and `Screen`. Until the first
production deploy they live in core `0001_initial`, not in a new migration, so `migrate` does
nothing on a database that already has core `0001` applied, and the Screens page then fails on the
missing tables. Wipe such a database (`down -v`) and migrate fresh. Nothing is deployed yet.

To go back to a version without screens on a database you keep, empty the saved screens first:
code from before #642 never reads these tables, but their rows stop it from deleting a league or a
tournament they point to. In `psql`:

```sql
TRUNCATE core_screen, core_screengroup, core_screenconfig CASCADE;
```

## Notes for the file upload questions release (Shape 26)

A document or template no longer has Hand in, File formats or Max file mb: a `file` question
carries its own `formats`, `max_file_mb` and `max_files`, the picture, video, PDF and zip types
became that one type, `select` became `choice`, and a question may hold several files. Until the
first production deploy the change lives in documents `0001_initial`, not in a new migration, so
`migrate` does nothing on a database that already has documents `0001` applied. Wipe such a
database (`down -v`) and migrate fresh, or keep its data: in `docker exec -i <web> python
manage.py shell`, convert every row's blocks first (the old settings are still in the columns,
read with a raw cursor because Django reads jsonb as text there), then drop the columns:

```python
import json
from django.db import connection, transaction
from documents.library.legacy import upgrade_blocks

with transaction.atomic(), connection.cursor() as cursor:
    for table, formats in (("documents_documenttype", "formats"), ("documents_document", "file_formats")):
        cursor.execute(f"select id, blocks, {formats}, max_file_mb from {table}")
        for pk, blocks, old_formats, size in cursor.fetchall():
            new = upgrade_blocks(json.loads(blocks), json.loads(old_formats), size)
            cursor.execute(f"update {table} set blocks = %s::jsonb where id = %s", [json.dumps(new), pk])
        cursor.execute(f"alter table {table} drop column hand_in, drop column {formats}, drop column max_file_mb")
    cursor.execute("alter table documents_submissionfile drop constraint documents_submissionfile_one_per_question")
```

Answers already given stay as they are (a `select` answer is a string, which a `choice` reads).
Template files exported before this release still import: the import upgrades them.

## Notes for the required checklist version release

Every inspection record now has to name the checklist version it was recorded against
(`inspection_inspection.checklist_version_id` is NOT NULL). The app has always saved one; only
records from before version pinning lack it, and the record page, the photo plan and the referee
app's API no longer handle a record without one. Until the first production deploy the change
lives in inspection `0001_initial`, not in a new migration, so `migrate` does nothing on a
database that already has inspection `0001` applied, and the column there stays nullable. Wipe it
(`down -v`) and migrate fresh, or, if it has no record without a version, run once:

```sql
ALTER TABLE inspection_inspection ALTER COLUMN checklist_version_id SET NOT NULL;
```

## Notes for the unique match numbers release

The database now keeps match numbers and match codes unique per tournament: a match carries
its tournament (`soccer_match.tournament_id`, copied from its stage) and two unique constraints
use it. Until the first production deploy the change lives in soccer `0001_initial`, not in a
new migration, so `migrate` does nothing on a database that already has soccer `0001` applied,
and the app then fails on the missing column. Existing databases need a reset: wipe them
(`down -v`) and migrate fresh.

## Notes for the badges release

Badges have kinds (with a colour band or artwork), hosts add other badges for people with no
role, and the badge size is set per tournament. Until the first production deploy the change
lives in core `0001_initial`, not in a new migration: it creates `BadgeKind`, `CustomBadge` and
`BadgeLayout`. `migrate` does nothing on a database that already has core `0001` applied, and the
badge pages then fail on the missing tables. Wipe it (`down -v`) and migrate fresh.

The PDF is drawn on the server with ReportLab, in Source Sans Pro (from the
`font-source-sans-pro` package) and the built-in CJK fonts; the image has no extra system
packages to install.

## Notes for the run numbers release (#651)

Rescue runs take numbers from the same sequence as soccer matches (`RescueRun.number`) and get a
code like `RL#1:05` (`RescueRun.code`: league code, stage order, the stage's next sequence from
`RescueRunCounter`). A run carries its tournament (`rescue_rescuerun.tournament_id`, copied from
its stage), and two unique constraints keep numbers and codes unique per tournament, as for
soccer matches. A new code skips one that another run or match of the tournament already holds.
Both identifiers work in Jump to.

Until the first production deploy these changes live in rescue `0001_initial`, so `migrate`
does nothing on a database that already has rescue `0001` applied. Recreate disposable databases
(the Portainer test stack, local demos) with `down -v` and migrate fresh. To keep a database's
results instead, stop the app, take a snapshot, and run this once on PostgreSQL. It numbers the
existing runs after the highest number their tournament has handed out and codes them per stage,
both in creation order:

```sql
BEGIN;
SET CONSTRAINTS ALL IMMEDIATE;
LOCK TABLE soccer_scheduletemplate, soccer_match, rescue_rescuerun IN SHARE ROW EXCLUSIVE MODE;
ALTER TABLE rescue_rescuerun
    ADD COLUMN "number" integer NULL CHECK ("number" >= 0),
    ADD COLUMN "code" varchar(40) NULL,
    ADD COLUMN "tournament_id" bigint NULL;
CREATE TABLE "rescue_rescueruncounter" ("stage_id" bigint NOT NULL PRIMARY KEY, "last_sequence" integer NOT NULL CHECK ("last_sequence" >= 0));
UPDATE rescue_rescuerun AS run SET tournament_id = league.tournament_id
FROM core_stage AS stage JOIN core_league AS league ON league.id = stage.league_id
WHERE stage.id = run.stage_id AND run.tournament_id IS NULL;
-- Numbers: after the highest the tournament has handed out, in creation order.
WITH top AS (
    SELECT t.id AS tournament_id, GREATEST(
        (SELECT max(last_match_number) FROM soccer_scheduletemplate WHERE tournament_id = t.id),
        (SELECT max("number") FROM soccer_match WHERE tournament_id = t.id),
        (SELECT max("number") FROM rescue_rescuerun WHERE tournament_id = t.id), 0) AS top
    FROM core_tournament AS t
)
UPDATE rescue_rescuerun AS run SET "number" = numbered.n
FROM (
    SELECT run.id, top.top + row_number() OVER (PARTITION BY run.tournament_id ORDER BY run.id) AS n
    FROM rescue_rescuerun AS run JOIN top USING (tournament_id) WHERE run."number" IS NULL
) AS numbered
WHERE numbered.id = run.id;
UPDATE soccer_scheduletemplate AS template SET last_match_number = runs.top
FROM (SELECT tournament_id, max("number") AS top FROM rescue_rescuerun GROUP BY tournament_id) AS runs
WHERE runs.tournament_id = template.tournament_id AND runs.top > template.last_match_number;
-- Codes: league code, stage order, then the stage's next sequence (01, 02, ...), skipping a
-- code another run or match of the tournament holds, as the app does.
DO $$
DECLARE
    run record;
    seq integer;
    new_code text;
BEGIN
    FOR run IN
        SELECT r.id, r.stage_id, r.tournament_id, league.abbrev, stage."order"
        FROM rescue_rescuerun AS r
        JOIN core_stage AS stage ON stage.id = r.stage_id
        JOIN core_league AS league ON league.id = stage.league_id
        WHERE r.code IS NULL ORDER BY r.id
    LOOP
        INSERT INTO rescue_rescueruncounter (stage_id, last_sequence) VALUES (run.stage_id, 0)
        ON CONFLICT (stage_id) DO NOTHING;
        SELECT last_sequence INTO seq FROM rescue_rescueruncounter WHERE stage_id = run.stage_id;
        LOOP
            seq := seq + 1;
            new_code := run.abbrev || '#' || run."order" || ':'
                || lpad(seq::text, GREATEST(2, length(seq::text)), '0');
            EXIT WHEN NOT EXISTS (SELECT FROM rescue_rescuerun
                                  WHERE tournament_id = run.tournament_id AND code = new_code)
                  AND NOT EXISTS (SELECT FROM soccer_match
                                  WHERE tournament_id = run.tournament_id AND code = new_code);
        END LOOP;
        UPDATE rescue_rescuerun SET code = new_code WHERE id = run.id;
        UPDATE rescue_rescueruncounter SET last_sequence = seq WHERE stage_id = run.stage_id;
    END LOOP;
END $$;
ALTER TABLE "rescue_rescueruncounter" ADD CONSTRAINT "rescue_rescueruncounter_stage_id_b7e9428c_fk_core_stage_id" FOREIGN KEY ("stage_id") REFERENCES "core_stage" ("id") DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE rescue_rescuerun
    ALTER COLUMN "number" SET NOT NULL,
    ALTER COLUMN "code" SET NOT NULL,
    ALTER COLUMN "tournament_id" SET NOT NULL;
ALTER TABLE "rescue_rescuerun" ADD CONSTRAINT "rescue_rescuerun_tournament_id_7c51b868_fk_core_tournament_id" FOREIGN KEY ("tournament_id") REFERENCES "core_tournament" ("id") DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "rescue_rescuerun" ADD CONSTRAINT "rescue_run_tournament_code_uniq" UNIQUE ("tournament_id", "code");
ALTER TABLE "rescue_rescuerun" ADD CONSTRAINT "rescue_run_tournament_number_uniq" UNIQUE ("tournament_id", "number");
CREATE INDEX "rescue_rescuerun_number_bbf684a9" ON "rescue_rescuerun" ("number");
CREATE INDEX "rescue_rescuerun_code_d0a8ec44" ON "rescue_rescuerun" ("code");
CREATE INDEX "rescue_rescuerun_code_d0a8ec44_like" ON "rescue_rescuerun" ("code" varchar_pattern_ops);
COMMIT;
```

To roll back to the previous version, stop the app and run this. It keeps the numbers and codes
but lets the previous version create runs without them and delete stages:

```sql
BEGIN;
ALTER TABLE rescue_rescuerun
    ALTER COLUMN "number" DROP NOT NULL,
    ALTER COLUMN "code" DROP NOT NULL,
    ALTER COLUMN "tournament_id" DROP NOT NULL;
ALTER TABLE rescue_rescueruncounter
    DROP CONSTRAINT "rescue_rescueruncounter_stage_id_b7e9428c_fk_core_stage_id";
COMMIT;
```

To return to this version after a rollback, stop the app and run this. It removes the counters
of stages deleted meanwhile and numbers and codes the runs created meanwhile:

```sql
BEGIN;
SET CONSTRAINTS ALL IMMEDIATE;
LOCK TABLE soccer_scheduletemplate, soccer_match, rescue_rescuerun, rescue_rescueruncounter IN SHARE ROW EXCLUSIVE MODE;
-- Counters of stages deleted meanwhile.
DELETE FROM rescue_rescueruncounter AS counter
WHERE NOT EXISTS (SELECT FROM core_stage WHERE id = counter.stage_id);
UPDATE rescue_rescuerun AS run SET tournament_id = league.tournament_id
FROM core_stage AS stage JOIN core_league AS league ON league.id = stage.league_id
WHERE stage.id = run.stage_id AND run.tournament_id IS NULL;
-- Numbers: after the highest the tournament has handed out, in creation order.
WITH top AS (
    SELECT t.id AS tournament_id, GREATEST(
        (SELECT max(last_match_number) FROM soccer_scheduletemplate WHERE tournament_id = t.id),
        (SELECT max("number") FROM soccer_match WHERE tournament_id = t.id),
        (SELECT max("number") FROM rescue_rescuerun WHERE tournament_id = t.id), 0) AS top
    FROM core_tournament AS t
)
UPDATE rescue_rescuerun AS run SET "number" = numbered.n
FROM (
    SELECT run.id, top.top + row_number() OVER (PARTITION BY run.tournament_id ORDER BY run.id) AS n
    FROM rescue_rescuerun AS run JOIN top USING (tournament_id) WHERE run."number" IS NULL
) AS numbered
WHERE numbered.id = run.id;
UPDATE soccer_scheduletemplate AS template SET last_match_number = runs.top
FROM (SELECT tournament_id, max("number") AS top FROM rescue_rescuerun GROUP BY tournament_id) AS runs
WHERE runs.tournament_id = template.tournament_id AND runs.top > template.last_match_number;
-- Codes: league code, stage order, then the stage's next sequence (01, 02, ...), skipping a
-- code another run or match of the tournament holds, as the app does.
DO $$
DECLARE
    run record;
    seq integer;
    new_code text;
BEGIN
    FOR run IN
        SELECT r.id, r.stage_id, r.tournament_id, league.abbrev, stage."order"
        FROM rescue_rescuerun AS r
        JOIN core_stage AS stage ON stage.id = r.stage_id
        JOIN core_league AS league ON league.id = stage.league_id
        WHERE r.code IS NULL ORDER BY r.id
    LOOP
        INSERT INTO rescue_rescueruncounter (stage_id, last_sequence) VALUES (run.stage_id, 0)
        ON CONFLICT (stage_id) DO NOTHING;
        SELECT last_sequence INTO seq FROM rescue_rescueruncounter WHERE stage_id = run.stage_id;
        LOOP
            seq := seq + 1;
            new_code := run.abbrev || '#' || run."order" || ':'
                || lpad(seq::text, GREATEST(2, length(seq::text)), '0');
            EXIT WHEN NOT EXISTS (SELECT FROM rescue_rescuerun
                                  WHERE tournament_id = run.tournament_id AND code = new_code)
                  AND NOT EXISTS (SELECT FROM soccer_match
                                  WHERE tournament_id = run.tournament_id AND code = new_code);
        END LOOP;
        UPDATE rescue_rescuerun SET code = new_code WHERE id = run.id;
        UPDATE rescue_rescueruncounter SET last_sequence = seq WHERE stage_id = run.stage_id;
    END LOOP;
END $$;
ALTER TABLE "rescue_rescueruncounter" ADD CONSTRAINT "rescue_rescueruncounter_stage_id_b7e9428c_fk_core_stage_id" FOREIGN KEY ("stage_id") REFERENCES "core_stage" ("id") DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE rescue_rescuerun
    ALTER COLUMN "number" SET NOT NULL,
    ALTER COLUMN "code" SET NOT NULL,
    ALTER COLUMN "tournament_id" SET NOT NULL;
COMMIT;
```

## Notes for the round-robin legs release

A round robin can have 1 to 10 legs (a triple round robin is 3). Until the first production deploy
the change lives in soccer `0001_initial`, not in a new migration, so `migrate` does nothing on a
database that already has soccer `0001` applied. That database keeps the old check that allows
only 1 or 2 legs, and saving a stage with 3 fails. Wipe it (`down -v`) and migrate fresh, or run
once:

```sql
ALTER TABLE soccer_soccerstageconfig DROP CONSTRAINT soccer_stageconfig_rr_legs_valid;
ALTER TABLE soccer_soccerstageconfig ADD CONSTRAINT soccer_stageconfig_rr_legs_valid
    CHECK (rr_legs IS NULL OR rr_legs >= 1);
```

## Notes for the rescue rule set release (#595)

Rescue scoring runs on rule sets stored as graphs. Until the first production deploy the change
lives in rescue `0001_initial` (the same one the CMS import removal note below edits), not in a
new migration: it creates `RescueRuleSet`, `RescueRuleSetVersion` and `RescueStageRules` and adds
`RescueRun.rule_version`. `migrate` does nothing on a database that already has rescue `0001` applied, and the app then fails on
`rescue_rescuerun.rule_version_id`, and its existing stages have no rule set link. Such a database
(the Portainer test stack, local demos) is wiped (`down -v`) and migrated fresh, or brought over by
a one-off script; nothing is deployed yet.

Rule graphs are never converted when their format changes: a stored graph in an older format
is unreadable (the Rules page says so) and is rebuilt in the rule builder. The bundled library rule
sets (`rescue/rules/library/rcj-rule-sets.json`) are not loaded by `migrate`: the site admin's
Rescue rule sets page (under Settings in the sidebar) loads them with its "Load the bundled
rule sets" button, which adds or updates them by name, and the first stage of a league type that
finds its default set missing loads that one itself.

## Notes for the CMS import removal (#612)

The `import_cms` command is gone, and with it the unused `RescueRun.external_ref` column. Until
the first production deploy the change lives in rescue `0001_initial`, not in a new migration, so
`migrate` does nothing on a database that already has rescue `0001` applied. That database keeps
`rescue_rescuerun.external_ref` as a NOT NULL column with no default, and creating a run fails.
Wipe it (`down -v`) and migrate fresh, or run
`ALTER TABLE rescue_rescuerun DROP COLUMN external_ref;` once. Nothing is deployed yet.

## Notes for the referee role release (#590)

Availability moves from referees to people. Until the first production deploy the change lives in
the initial migrations, not in new ones: core `0001_initial` drops `Person.days_available`, adds
`Person.application_decided` and the referee answer fields and creates `PersonAvailability`, core
`0002_initial` adds its person link and constraint, and soccer `0001_initial` drops
`RefereeAvailability`. `migrate` does nothing on a database that already has them applied,
and the app then fails on the missing columns and table. Such a database (the Portainer test
stack, local demos) is wiped (`down -v`) and migrated fresh; the days and referee availability
entered in it before are not carried over.

## Notes for the rounds-per-stage release (#582)

Rescue rounds belong to a stage now (`RescueRound.stage`, unique per stage). Until the first
production deploy the change lives in rescue `0001_initial`, not in a new migration, so
`migrate` does nothing on a database that already has rescue `0001` applied, and the app then
fails on `rescue_rescueround.stage_id`. Such a database is either wiped (`down -v`, as the
Portainer test stack is) or brought over, keeping its runs, by the one-off script kept with the
demo scenario (`demo-scenario/fixes/rounds-per-stage.py`, run with `manage.py shell`): it splits
each tournament round per stage that has runs in it, copies rounds without runs to every Rescue
run stage, and writes an Activity entry per tournament.

The same release removes the run statuses Ready and Cancelled (the choices are in `0001_initial`
too). A kept database still holds runs with those values and no rule handles them: convert Ready
runs to Not started (`pending`) and delete the Cancelled runs, with the one-off script kept next
to the project notes (`project-map/582-statuses.py`, run with `manage.py shell`), or wipe it.

## Notes for the migration reset release (#556)

The migrations of core, soccer, rescue, documents, inspection and interviews were replaced by
fresh initial migrations (core `0001`, `0002`; one `0001` per other app) plus core `0003` (the system mail
templates and the two Activity log indexes). The schema they build is the one the old chain
built, apart from index, constraint and sequence names (see the PR). An existing database keeps
its tables and data; only its `django_migrations` rows change. Without that change `migrate`
fails on core `0002_initial` (`column ... already exists`).

1. Before merging, check the running stack has every old migration applied (the last ones are
   core `0085`, soccer `0070`, rescue `0023`, documents `0002`, inspection `0001`, interviews `0001`): on the Docker host,
   `docker exec <web> python manage.py showmigrations | grep '\[ \]'` prints nothing. (`<web>`
   and `<db>` are the stack's containers, as in the commands above; a Portainer stack has no
   compose file in the host's working directory, so `docker compose exec` does not work there.)
   Also check both Activity log indexes exist and are valid, because core `0003` only creates
   a missing one, in the blocking way, inside start-up:
   `docker exec <db> psql -U rcj -d rcj_scoreboard -c "SELECT c.relname, i.indisvalid FROM
   pg_index i JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname IN
   ('core_logentry_tournament_ts', 'core_logentry_involves_gin');"` must list both with `t`.
   If one is missing or `f`, build it by hand first in `psql` (drop an invalid leftover with
   `DROP INDEX CONCURRENTLY <name>;`), as in the core `0058` note below; the tournament index is
   `CREATE INDEX CONCURRENTLY core_logentry_tournament_ts ON auditlog_logentry
   ((additional_data -> 'tournament_id'), "timestamp" DESC);`.
2. Rewrite the rows (one transaction; the old rows stay in a backup table):

   ```sh
   docker exec <db> psql -U rcj -d rcj_scoreboard -v ON_ERROR_STOP=1 -c "
   BEGIN;
   CREATE TABLE django_migrations_before_reset AS SELECT * FROM django_migrations;
   DELETE FROM django_migrations
     WHERE app IN ('core', 'soccer', 'rescue', 'documents', 'inspection', 'interviews');
   INSERT INTO django_migrations (app, name, applied) VALUES
     ('core', '0001_initial', CURRENT_TIMESTAMP), ('core', '0002_initial', CURRENT_TIMESTAMP),
     ('soccer', '0001_initial', CURRENT_TIMESTAMP), ('rescue', '0001_initial', CURRENT_TIMESTAMP),
     ('documents', '0001_initial', CURRENT_TIMESTAMP), ('inspection', '0001_initial', CURRENT_TIMESTAMP),
     ('interviews', '0001_initial', CURRENT_TIMESTAMP);
   COMMIT;"
   ```

   Do it right before merging, and merge nothing else until this release is deployed: the
   running old code never reads these rows, but an old container that restarts after this step
   (a redeploy of another main commit, a host reboot) fails its `migrate`.
3. Merge. On start, `migrate` applies only core `0003`: it keeps the existing system mail
   templates and finds both indexes already there.
4. Check: `showmigrations | grep '\[ \]'` prints nothing again. Once all is well,
   `DROP TABLE django_migrations_before_reset;`.

Release notes below that name migrations by number (core `0058`, `0083`, ...) mean the chain
before this reset; those migrations are now part of the initial ones.

To go back to the old code instead: restore the rows from the backup table
(`DELETE FROM django_migrations; INSERT INTO django_migrations SELECT * FROM
django_migrations_before_reset;`) before the old code starts.

Local and demo databases: the same SQL (user and database from `compose.yml`: `-U rcj -d rcj`;
for the default SQLite `db.sqlite3` run it via `uv run python manage.py dbshell`),
or drop the database (SQLite: delete `db.sqlite3`) and run `migrate` (plus `seed_demo` for the demo tournament). Test
databases kept by `--reuse-db` (local SQLite `test_db.sqlite3*`, or `test_*` on Postgres): run
pytest once with `--create-db`.

## Notes for the people-and-misc release (migrations core 0058, 0060, 0061)

- **Join links:** core `0060` drops `Tournament.join_code`. Printed QR codes and shared
  join links of the old kind stop working at deploy; organizers create new links on the referee
  list and re-share them.
- **Team country:** core `0061` copies `Team.country` into `Team.regions` (teams with no
  regions only) and drops the column; the reverse does nothing. Countries with no RCJ
  region are lost and appear once each in the migrate log at `WARNING`
  ("Team.country dropped without a region"). The write is not audited. Referee conflicts
  follow team regions, so after deploy check each tournament's referee conflicts.
- **Activity index:** core `0058` builds a GIN index concurrently on PostgreSQL, inside
  `migrate`, so inside startup. It never makes a start hang: it waits at most 5 s for a lock
  and builds for at most 180 s. If either runs out, the migration logs a warning
  ("the core_logentry_involves_gin index was not built"), drops the half-built index and the
  start goes on without it. The Activity filters then work, only slower on a large log.
  Build it later, on a quiet day, by hand (no timeout, the table stays writable):
  `CREATE INDEX CONCURRENTLY IF NOT EXISTS core_logentry_involves_gin ON auditlog_logentry
  USING gin ((additional_data -> 'involves') jsonb_path_ops);` If a restart cut a manual build
  short, drop the invalid leftover first (`DROP INDEX CONCURRENTLY core_logentry_involves_gin;`).
  Expected build time is seconds for tens of thousands of entries. After deploy run
  `python manage.py backfill_activity_tags --apply` to tag old entries.

## Notes for the people release (migrations core 0083, 0084, soccer 0070)

- **People start fresh:** core `0083` deletes every staff grant, volunteer, volunteer request,
  volunteer role and assignment, documents reviewer row with its review assignments and confirmed conflicts (submitted
  reviews stay, marked as no longer covered) and soccer referee, and with each
  referee its match assignments, availability, eligibility, team conflicts, team-event duties
  and referee calendar feeds. Nothing is copied over and the reverse does nothing. After deploy
  organizers set up again, per tournament: people and their roles (or a slot-manager sync),
  referees and their match assignments, document reviewers and their review assignments. Referee calendar URLs stop
  working; referees subscribe to new ones. Each tournament's Activity shows what it lost.
- **Kept:** core `0084` gives every tournament the built-in roles. The default roles keep the
  host's exclusions, and each join link keeps the roles of its old keys; a link with a soccer
  key also gets Referee, as it made referees before.
- **Result API tokens** check their creator's rights on every call. A token keeps working only
  once its creator holds a scoring role again.

## Notes for the rescue publishing release (migration rescue 0019)

- **Rescue publishing:** rescue `0019` drops `RescueRankingConfig.disclose` and adds the
  per-league publishing settings and published rounds. A stage ranking that was disclosed is no
  longer public after deploy: the committee ticks the rounds to publish on the Ranking page's
  Runs tab and publishes the Overall ranking on its Overall tab.

## Prometheus metrics

Staff can sign in to Django and open `/metrics/`. Other visitors go to the
admin login page. Keep using `/healthz/` for the public database probe.

For Prometheus, generate a dedicated token with `openssl rand -hex 32`.
Set `PROMETHEUS_METRICS_TOKEN` in the web environment and redeploy. Store the
same token in a file readable only by Prometheus. Add this job to
[`scrape_configs`](https://prometheus.io/docs/prometheus/latest/configuration/configuration/#scrape_config)
with your own hostname and file path.

```yaml
scrape_configs:
  - job_name: rcj-scoreboard
    scheme: https
    metrics_path: /metrics/
    authorization:
      type: Bearer
      credentials_file: /run/secrets/rcj_metrics_token
    static_configs:
      - targets: ["scores.example.org"]
```

The proxy must forward the `Authorization` header. The token grants access
only to `/metrics/`. Invalid credentials return HTTP 401. Leave the variable
empty to allow only staff sessions. To revoke a token, clear or replace the
variable and redeploy.

Gunicorn loads `gunicorn.conf.py` from the project root. Each master creates
a fresh temporary directory for its workers' metrics. A scrape combines all
workers in that container. Scrape each replica separately. Restarting the
master resets the counters.

In addition to Django request counts and latencies, use these PromQL queries.

| Measure | Query |
| --- | --- |
| Committed soccer result writes, including reopens, per minute | `sum(rate(rcj_match_writes_total[5m])) * 60` |
| Referee app retries served from stored results over five minutes | `sum(increase(rcj_idempotency_replays_total[5m]))` |
| 95th percentile of soccer auto-placement time in seconds, excluding previews | `histogram_quantile(0.95, sum by (le) (rate(rcj_autoplace_duration_seconds_bucket[5m])))` |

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
- **Uploaded files** (robot photos, Cabinet, document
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
  **Test mode:** unless `RCJ_PRODUCTION=1` is set, no mail is delivered: outgoing mail is
  marked sent with the reason "would have been sent (test mode)" and every signed-in user
  sees a "Test mode" strip. Without `PUBLIC_BASE_URL`, links in mail and calendar feeds use
  the address the instance's pages are served on (for example `http://localhost:8040`),
  which the notifier command finds in the shared cache (`CACHE_URL`); only before the first
  page was served, or with the default per-process cache, do they fall back to
  `http://localhost:8000`. Production
  **must** set `RCJ_PRODUCTION=1` (the variable name is to be confirmed with mrshu).
  `PUBLIC_BASE_URL` should be set (links in mails cannot come from a request; without it
  mail waits in the outbox, marked "PUBLIC_BASE_URL is not set"); the
  `NOTIFY_*` and `FOLLOW_EMAILS_PER_HOUR` limits are in `.env.portainer.example`.
  `send_due_notifications --check` exits 1 when no pass ran in the last
  `NOTIFIER_STALE_SECONDS` (180), for use as a healthcheck; `--dry-run` writes and sends
  nothing. Its forecast includes newly due notifications and the existing queue under current
  send limits. Due scheduled mailings are not expanded, and the command warns when they are
  omitted. Delivery is at-least-once: a crash between the SMTP send and the status update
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
- **Sentry** remains an opt-in item for Phase 2.

- **iCal export** (issue #411). Team, referee, league and event calendars are served from
  private bearer URLs (`/ical/<token>.ics`); the app fetches nothing from outside. Setting:
  `ICAL_EXPORT_MAX_EVENTS` (5000). Set `PUBLIC_BASE_URL` so exported event ids carry the site's
  host name. The app's own logs redact the links (`/ical/[redacted]`); keep the reverse proxy's
  access log private or have it drop that path, because it records full request paths. The
  per-token rate limit needs the shared cache (`CACHE_URL`), as the other rate limits do.
  Subscribing a tournament to outside calendars (import) is not built; it is on the backlog.

- **Licences of the iCal libraries.** `icalendar` is BSD.

## Camera
Camera features (robot photos, the module QR scanner) use the browser's HTML5 camera access, which browsers allow only on HTTPS pages (or localhost). Without HTTPS the pages fall back to the file field and say why.
