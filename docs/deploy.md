# Deploying rcj-scoreboard on Portainer

The production stack (issue #37, design spec §15) is
`docker-compose.portainer.yml`: a `web` container (gunicorn, non-root,
WhiteNoise-compressed static files) and a `db` container (Postgres 16),
with named volumes for database backups, the database and uploaded files (robot photos,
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
   of the request holding one of the worker's threads for the whole batch.
   The settings module refuses to boot with `DEBUG=False` and dev-ish
   values (dev SECRET_KEY, a `change-me` placeholder left in
   `DJANGO_SECRET_KEY`, the `DATABASE_URL` password or
   `EMAIL_HOST_PASSWORD`, loopback/`*` ALLOWED_HOSTS) — see the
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
   URL into the secret `PORTAINER_WEBHOOK_URL` of this repo's `production`
   environment (*Settings → Environments*), which only `main` may deploy to.
   `.github/workflows/deploy.yml` POSTs to it on every push to `main`;
   Portainer then pulls and redeploys.
   The job then waits up to 10 minutes until the footer of the public site names the pushed
   commit or a newer one, and fails if it does not. The address of the site is in that file. If
   the job fails, compare the footer with `main`. When it names an older commit, look at the
   stack's log in Portainer, then "Pull and redeploy". The footer names a commit only with
   `PORTAINER_URL`, `PORTAINER_API_KEY` and `PORTAINER_STACK_ID` set.
   The repository is public, and the self-hosted runner only runs code on
   `main`: the deploy on each push, and the nightly `ci.yml` and `sweeps.yml`
   runs. No workflow has a "Run workflow" button, and none runs on that
   runner for a pull request; the only pull request workflow,
   `assign-linked-issues.yml`, runs on a GitHub-hosted runner and never
   checks out PR code.
   - Only the `rcj-scoreboard-maintainers` team can update `main`, through a
     pull request with one approving review (the repository's rulesets).
   - The self-hosted jobs run in the organization's `rcj-scoreboard-runners`
     runner group (`runner-5` and `runner-6` of the
     robocup-junior/portainer-github-runner stack). The jobs ask for the
     `sandbox` label, which only runners without Docker access have. Those
     start clean for every job. Only this repository can use the group, and under *Workflow access* only its `ci.yml`, `sweeps.yml` and
     `deploy.yml` on `refs/heads/main`, so a workflow file pushed on another
     branch never gets a runner. A new workflow that needs the runner has to
     be added there after it reaches `main`.
   - `PORTAINER_WEBHOOK_URL` is a secret of the `production` environment,
     which only `main` may deploy to.
4. **Front with a TLS-terminating reverse proxy** (nginx/traefik/Caddy):
   - Forward to the stack's `APP_PORT` (default 8000). This port should be
     reachable only through the proxy.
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
   - Pass WebSockets through on `/live/`, for the live scores on public
     pages. Traefik and Caddy do it by default; nginx needs the block
     below. Without it the scores still arrive, but only about every
     20 s, and each open page costs a request each time.
   - Set `X-Forwarded-For` on both WebSockets too. Each web process keeps
     at most 5,000 pages and 200 phones connected, and of these at most
     1,000 pages and 50 phones from one address, so that one address
     cannot take every place. Without the header every visitor counts as
     the proxy's address. A page or phone that gets no place still works:
     the page asks for the scores about every 20 s, and the app sends
     its events over HTTPS.
   - Pass WebSockets through on `/api/v1/soccer/match/live/` too, for the
     live events from referees' phones. nginx needs the second block below,
     with the forwarded headers: rate limits and the HTTPS check apply to
     these messages as well. Without it the app sends the events over HTTPS.
   - Accounts created by login requests are capped site-wide:
     `LOGIN_EMAILS_PER_HOUR` (default 500). Past it, an address with no
     account gets no account and no mail, and the "link sent" page tells every
     visitor that new addresses cannot be served right now. Existing accounts
     are never blocked by it, and invite mails sent when an organizer adds a person
     do not count. Raise it for a very large event.
   - One client address can ask for 200 sign-in e-mails and type 600 codes an hour, enough for
     a hall behind one address. Applications sent without signing in have the same limit of 200.
     One mailbox gets 5 e-mails an hour.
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
     | `volunteer/accommodation/` (a volunteer's proof of travel: up to 10 files of 50 MB in one request) | 50 MB, 500 MB per request | `520m` |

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
     location ~ ^/t/[^/]+/volunteer/accommodation/$ {
         client_max_body_size 520m;       # proof of travel: 10 files of 50 MB
         proxy_pass http://127.0.0.1:8000;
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
     location = /live/ {                  # live scores
         proxy_pass http://127.0.0.1:8000;
         proxy_http_version 1.1;
         proxy_set_header Upgrade $http_upgrade;
         proxy_set_header Connection "upgrade";
         proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
     }
     location = /api/v1/soccer/match/live/ {   # referees' phones
         proxy_pass http://127.0.0.1:8000;
         proxy_http_version 1.1;
         proxy_set_header Upgrade $http_upgrade;
         proxy_set_header Connection "upgrade";
         proxy_set_header Host $host;
         proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
         proxy_set_header X-Forwarded-Proto $scheme;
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
     the web workers' threads for its full duration.
5. **Create the first site admin.** No account is granted admin rights
   automatically. Once the stack is up, open a console on the `web`
   container (Portainer → *Containers* → `web` → *Console*) and run
   `python manage.py createsuperuser`. Further admins can be promoted
   from Django admin afterwards. Region admins are granted there too (Django admin, *Region admins*); the app has no page for it.

## What happens on each deploy

- Every push to `main` deploys; the tests do not run first. They run
  nightly on `main` (`ci.yml`), so check the next morning's run after a
  merge.
- Portainer pulls the repo, rebuilds the image (dependency install and
  `collectstatic` happen at build time, off the startup critical path)
  and recreates the containers.
- `scripts/start-web.sh` waits for Postgres, runs
  `manage.py migrate --noinput` and `createcachetable`, then execs gunicorn.
  Other one-off commands are not run on start; see the manual list below.
- Health: Docker probes `/healthz/` (200 = DB reachable, 503
  otherwise); `db` has a `pg_isready` healthcheck and `web` waits for
  it to be healthy.
- The `scheduler` container (same image, `scripts/run-scheduler.sh`) is recreated with
  `web`. It runs `manage.py check` once: if that fails, the container stops with the error in
  its log and Docker restarts it. Its commands and its healthcheck then pass `--skip-checks`.
  Until `web` has migrated, the commands fail and the next round tries again. The
  healthcheck is `send_due_notifications --check` (see Operational notes, Notifications).

Some of the release notes below say a change lives in core `0001_initial` until the first production deploy.
That was the old practice. Now a PR with model changes adds one new migration per app, and migrations on `main`
stay as they are (AGENTS.md § Migrations).

## Undoing the archive delete switch release (#753, migration core 0015_archive_policy)

- **Stop deleting, keep the release:** in Django admin (`/admin/`) → Site settings, untick
  "Archiving deletes personal data" and save. The next archive on every worker deletes
  nothing; there is no environment variable to change.
- **Remove the release:** while the #753 image still runs, open a console on `web` and run
  `python manage.py migrate core 0014_artwork_files`, then deploy the previous image. Do not
  archive in between: the running code reads the site settings table that reversing drops.
  Reversing 0015 drops the site settings table (the switch setting is gone), removes the
  tournament field `archived_without_deletion` (which archives were made without deletion is
  no longer recorded), and reinstalls the dietary and symposium triggers without the policy
  check. From then on every archive clears unretained dietary and symposium answers, and the
  previous code deletes personal data on every archive, as before #753.
- **Deleted data cannot be brought back** by either step, nor by unarchiving: what an archive
  or "Delete kept data" deleted is gone, except from a database backup.

## Notes for the accommodation release (Prehistoriq shape 4, migration core 0013_accommodation)

This release lets volunteers ask for a bed and give a proof of travel, and those who confirm
beds confirm them against blocks of beds. Migration core `0013_accommodation` adds the
`core_accommodationblock`, `core_accommodationrequest` and `core_prooffile` tables, a block
column on `core_person` and `core_role`, `beds_loc_only` on `core_role`, and the bed and
availability settings on `core_tournament`. The new columns that can't be empty have a default in
the database, so code that does not know them can still add tournaments and roles.

- **Mail:** a confirmed bed, or a change of its nights, sends its volunteer a mail, and the LOC
  can write to the volunteers from Mail. Going back does not take back a mail already sent:
  before going back, tell the volunteers with a confirmed bed whether it still holds.
- **Going back on PostgreSQL:** keep the schema. `0013_accommodation` has already set the
  delete rules the previous app needs. Stop web writes and scheduled jobs. On the web container
  with the production media volume mounted, run `python manage.py prepare_accommodation_rollback`
  to count files.
  Once you have approval to **permanently erase all travel proofs**, repeat with `--apply`.
  This removes files, links and passwords for every tournament. It keeps bookings, dates and
  blocks. If the command fails, keep writes paused, correct the storage problem and run it
  again. Do not start the old app until it succeeds.
- The previous app can now delete a volunteer with a booking or a tournament with blocks.
  PostgreSQL removes the bookings with their owners and clears staff references when an
  account is deleted. Do not run the old app alongside uploads: it cannot clean up files.
  Pause archiving until the accommodation-aware archive job is back. Do not mix releases
  on SQLite.
- Keep the migrations, models and `proof_file_path` in any roll-forward revert PR.
  Redeploying restores access to the surviving bookings, not to the erased proofs.
- **Proxy:** remove the `location ~ ^/t/[^/]+/volunteer/accommodation/$` block from the nginx
  config (see the upload size table above).

## Notes for the volunteer form release (#841, #842, #843, #852; migration core 0023_volunteer_form)

- **Deploy:** adds the answers of the new form to `core_person`, and moves `arrival_at` and
  `departure_at` there from `core_accommodationrequest` with the stored times. A database trigger
  clears the travel answers and `other_limitations` when a tournament is archived, for volunteers
  without "Retain my data", unless the site keeps data at the archive.
- **Going back:** roll forward (AGENTS.md § Migrations). A revert PR restores the old code and
  adds one core migration that undoes `0023`; `0023` and `core/migrations/_archive_guards.py` stay
  as they are. `makemigrations core` on the restored models writes the schema part. By hand, put
  these in order: drop the `core_archive_application` trigger and its function first (what `remove`
  in `0023` does), because archiving a tournament would fail if the function outlived the columns
  it names; add `arrival_at` and `departure_at` to `core_accommodationrequest` again; copy the
  times back (what `to_request` in `0023` does); delete the bed requests in the state `asked` of
  people who are not accepted, with their audit entries, because the old code lists every request
  among the beds to confirm; then drop the new columns of `core_person`. Put
  `_archive_guards.suspend` before the changes of the tables and `_archive_guards.restore` after
  them, as `0023` does. The `migrate` at container start applies it before gunicorn starts. The
  times of volunteers without a bed request, and all new answers, are lost.
- The built-in privacy notice names the other limitations now. A site that kept the earlier text
  shows the new sentence only after a site admin saves the notice. Do that before a tournament asks.
- The addresses `/volunteer/checklist/`, `/volunteer/accommodation/` and `/volunteer/retract/`
  redirect to the matching section of `/volunteer/`; the accommodation address still takes the
  uploads, so the upload limit above stays.

## Notes for the Cvent registration release (Prehistoriq shape 7)

This release tracks where an accepted volunteer of an international tournament stands with their
RoboCup registration in Cvent, one registration case per volunteer. Migration core
`0011_registration` adds the `core_registrationcase` table and two columns on `core_person`
(`registration_support`, `symposium_attending`). Both columns default to false in the database,
so code that does not know them can still add people.

Apply `0011_registration` with the new image before running the previous application on
PostgreSQL. When older workers archive a tournament, the database clears symposium
attendance for volunteers without retention consent.
It keeps registration cases and requests for registration support.
Leave the schema and migration history in place. Do not drop the registration
table or the two answers. The previous application ignores them, and they will be available
again when you redeploy. Keep the migration files and models in a roll-forward revert PR.

Deleting a volunteer or tournament also deletes the corresponding cases, even from the previous
application. Deleting a staff account clears its name from the case without deleting the case.
These database rules are PostgreSQL-only. Do not run mixed releases on SQLite. A rollback cannot
recall a registration email or a CSV already shared.

## Notes for the tournament export release (#646)

Archive reminders are sent as a new message kind (`OutboundEmail.kind` `archive_prompt`), added by
core migration `0005_outboundemail_archive_prompt_kind`. Choices are not stored in the database,
so `migrate` records the migration without changing a table.

Before removing reminder support, pause the notifier and wait for running passes to finish.
Older workers cannot render `archive_prompt` messages. In `python manage.py shell`, check
the count, then mark the pending reminders as dropped to keep their delivery history:

```python
from core.models import OutboundEmail

pending = OutboundEmail.objects.filter(kind="archive_prompt", status__in=["queued", "sending"])
print(pending.count())
# After checking the count:
pending.update(status="dropped", reason="Archive reminder rollback")
```

Keep migration `0005` on `main`. Deploy the change that disables reminders before restarting
the notifier. You cannot recall delivered mail or ZIPs that hosts already downloaded.

The tournament ZIP now holds judging: each submitted version of a team's document answers, the
files and inline images it handed in (under `documents/`), each submitted review with its
reviewer's name in `reviewers.csv`, and each submitted interview score with its interviewer's name
in `interviewers.csv` and the team results in `interview-results.csv`. A download can be much
larger than before. A handed-in file missing from storage is skipped and listed in the ZIP's
`README.md` instead of failing the download.

## Notes for the backups release (#644)

A tournament can set the date its five-minute backups start (`Tournament.goes_live_on`). Until the
first production deploy the change lives in core `0001_initial`, not in a new migration, so
`migrate` does nothing on a database that already has core `0001` applied, and the app then fails
on the missing `core_tournament.goes_live_on` column. Wipe it (`down -v`) and migrate fresh, or run
`ALTER TABLE core_tournament ADD COLUMN goes_live_on date NULL;` once. Nothing is deployed yet.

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
A run keeps its code when its league is renamed, so a match code a run holds is refused: on a
match save, on a league rename and on a CatiGoal import. Both identifiers work in Jump to.

Migration rescue `0003_run_numbers` adds the columns, numbers the existing runs after the highest
number their tournament has handed out, codes them per stage (both in creation order), and then
makes the columns required. `migrate` at container start runs it; nothing to do by hand.

To undo this change, roll forward as AGENTS.md § Migrations describes. Open a new PR that
restores the old code and adds a rescue migration that removes `tournament_id`, `number` and
`code` from `rescue_rescuerun` and drops the `RescueRunCounter` table. Keep `0003_run_numbers`
on `main`; the deploy's forward `migrate` then applies the new migration with no manual step.
Do not migrate rescue back by hand. The running app still reads and writes these columns, and
the stack builds `main`, so it cannot be pointed at an older image.

## Notes for the Documents deadline bar (#650)

The optional deadline for new documents lives on each league. Before the first production
deploy we keep these columns in core `0001_initial`. On databases that already applied it,
run this once before starting the new code. Existing documents keep their deadlines.
Keep the blank zone default, so that code from before this change can still create leagues if a roll-forward revert leaves the column in place.

```sql
ALTER TABLE core_league
    ADD COLUMN document_deadline timestamp with time zone,
    ADD COLUMN document_deadline_zone varchar(64) NOT NULL DEFAULT '';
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

## Notes for the rescue map format (#666)

`RescueMap.definition` holds the `rcj-rescue-map` document now; maps are not converted. A stored
map in the old CMS shape is read as an empty map of its league and size (the Maps page still lists
it, the editor opens blank): redraw it, or wipe the local demos. Map files import and export in the
new format only; CMS exports are refused with a sentence. No data migration is involved for maps. The bundled
library has the Maze rules as two sets, "Rescue Maze 2026" and "Rescue Maze 2027" (the same scoring
graph, the 2027 victim markers). After this release is deployed, "Load the bundled rule sets" (Settings,
Rescue rule sets) updates "Rescue Maze 2026" in place and adds "Rescue Maze 2027"; nothing else is
needed, and tournament copies are untouched.

## Notes for the referee role release (#590)

Availability moves from referees to people. Until the first production deploy the change lives in
the initial migrations, not in new ones: core `0001_initial` drops `Person.days_available`, adds
`Person.application_decided` and the referee answer fields and creates `PersonAvailability`, core
`0002_initial` adds its person link and constraint, and soccer `0001_initial` drops
`RefereeAvailability`. `migrate` does nothing on a database that already has them applied,
and the app then fails on the missing columns and table. Such a database (the Portainer test
stack, local demos) is wiped (`down -v`) and migrated fresh; the days and referee availability
entered in it before are not carried over.

## Notes for the map builder release (#666)

Rescue `0002_map_builder_tiles_element_types_layouts` drops `RescueMap.duration_seconds` (unused: a
run's length comes from its round or its stage's rule set now) and adds `RescueMap.course_check`,
`RescueRuleSet.layout` and `RescueRuleSetVersion.layout` (JSON, default empty: the judge-screen layout
is generated from the rules until somebody stores one), the tile library (`RescueTileDesign`) and the
element library (`RescueElementType`). The two layout columns have a database default (`{}`), so the
release before this one, which knows no `layout`, can still create rule sets. `migrate` does all of it;
there is no data step. The libraries start empty: the site admin presses "Load the bundled tiles" and
"Load the bundled types". Reversing the migration removes the two tables and the three columns and
re-adds `duration_seconds` at its default (480); the durations it held are not restored. Maps saved in
map format v2 by this release look empty to the code before it: after a revert they are redrawn.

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
run it with `docker compose exec db psql -U rcj -d rcj`, or `uv run python manage.py dbshell`),
or drop and recreate the `rcj` database and run `migrate` (plus `seed_demo` for the demo tournament).
Test databases kept by `--reuse-db` (`test_*` on the same Postgres): run pytest once with
`--create-db`.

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

## Notes for the volunteer applications release (migration core 0007)

- **Mail:** volunteers get an e-mail when they apply, are accepted, are declined or get a role,
  and approvers get a daily digest. Going back does not recall mail already sent.
- **Notifier:** the stack's `scheduler` service queues these mails
  (`generate_regular_notifications`, every five minutes) and sends them
  (`send_due_notifications`, every minute); no cron line is needed. Sending starts switched
  off: mail is queued and listed under Outgoing messages, but none goes out until a site
  admin switches on "Send messages" in Django admin (`/admin/`) → Site settings (see the
  notes for the scheduler release, migration core 0017).
- **Going back:** roll forward, as AGENTS.md § Migrations says. A revert PR restores the old
  code and adds one core migration. `makemigrations` writes the drop of what `0007` added (the
  approval groups, group members, comments, decisions and drafts tables, and the new columns on
  person, role and tournament). Add by hand, as its first operation, a `RunPython` step that
  moves every Held person back to Waiting (`held` to `applied`) and writes its audit entry.
  Container-start `migrate` applies it. The old code also runs before that migration: the
  columns `0007` adds to person and tournament that cannot be empty (`applied_late`,
  `held_side`, `vetoed_side`, `approval_mode`, `approval_hold_hours`) have database defaults,
  so its inserts still work. The revert loses what those tables and columns hold:
  approval groups and their members, comments, decisions, drafts, the late flag on each person
  and each tournament's approval settings. Mail templates with the new purposes and outbound
  mail of kind `volunteer` stay in the database, with values the old code does not list.

## Notes for the visa letters release (#851, migration core 0028_visa_letters)

- The Cvent file has a 16th, last column, "Visa Invitation Letter" (Yes or No). International
  tournaments start with Cvent as the sender, so volunteers who asked only for a visa letter are now
  on the Cvent registration page and in that file.
- **Going back:** the migration that reverts this one deletes the uploaded letters' rows. Their files
  stay in `visa-letters/` under `MEDIA_ROOT` and can hold passport details: delete that folder too.
  If you go back to the old app but keep the schema, deleting a volunteer keeps their letter, and
  deleting a tournament deletes the rows of its letters but not the files: then delete the files in
  that folder that no row of `core_visaletter` names.

## Notes for the volunteer form settings release (#853, migration core 0029_volunteer_form_settings)

- **After the deploy of #841 to #853:** the built-in privacy notice says more than before: bed and
  proof of travel, Cvent, visa letters, the contact page, applications sent without signing in, the
  profile, and what stays after the archive. A site that kept the earlier text shows the new one
  only once a site admin saves it in the Django admin. Do that after the last of these releases. A
  tournament with its own notice needs the same additions.
- Adds the table `core_formtext` and `on_volunteer_form` on `core_role`, which starts ticked for
  every role.
- **Going back:** roll forward (AGENTS.md § Migrations). A revert PR restores the old code and adds a
  core migration that drops both; `makemigrations core` on the restored models writes it. The old code
  offers every role again and shows the built-in texts, and the organizers' own texts are lost.

## Notes for the waiting lists release (#845, #846; migration core 0024_waiting_lists)

- **Going back:** the old code does not know the status and the bed request state `waitlist`: those
  people would be on no tab, and its accommodation page fails on such a request. The migration that
  reverts this one starts with a `RunPython` step that moves everyone on the waiting list back to
  Waiting (`waitlist` to `applied`), sets those requests back to `asked`, clears their `decided_by`
  and `decided_at`, and writes the audit entries.

## Notes for the sign-in libraries release (migrations account 0001 to 0009, from django-allauth)

- The migrations belong to django-allauth and add its tables `account_emailaddress` and
  `account_emailconfirmation`. Both stay empty: the address of an account is on the account.
- Migration `account` 0006 also changes accounts: it writes every `core_user.email` in small
  letters. The scoreboard has saved addresses that way all along, so this touches only addresses
  that came into the database another way. The activity log gets no entry for it.
- People who are signed in stay signed in. A sign-in e-mail sent before the deploy no longer
  works; ask for a new one.
- **Going back:** the old code ignores the two tables. Addresses that 0006 changed stay in small
  letters: nothing keeps the old spelling. The old code finds the accounts all the same, as it
  ignores case.

## Notes for applying without signing in (#849, migration core 0027_unconfirmed_application)

- **Going back:** the migration that reverts this one deletes the applications whose address is not
  confirmed yet. Their links stop working, and those people have to apply again.
- `LOGIN_EMAILS_PER_HOUR` also counts applications sent by addresses that have no account.

## Notes for the profile and past tournaments release (#848, #850; migration core 0026_profile_and_past_tournaments)

- Past RoboCup tournaments are one list for the whole site now. The migration adds 59 of them; site
  admins change the list under Past tournaments.
- Each tournament's own list goes. What volunteers had ticked stays in their details as "Volunteer",
  under the name and year it had, even when the site's list spells that tournament differently.
  Two ticks of the same year whose names differ only in upper and lower case become one.
- An import preview of volunteers that was open during the upgrade asks for the file again.
- **Going back:** the migration that reverts this one deletes every volunteer profile and the
  region of every application, and brings back the old tables empty. The answers about past
  tournaments, with the ticks moved by it, are lost.

## Notes for the contact page release (#847, migration core 0025_enquiry_without_tournament)

- **Going back:** the old code shows questions without a tournament nowhere, and leaves them
  alone. The migration that reverts this one makes `Enquiry.tournament` required again and fails
  while such questions exist: hand them to a tournament or delete them on Questions first, while
  this release still runs, because the old code has no Questions page. It also sets enquiries of
  the category `visa` to `general`, and ends with the `set_delete_actions` step of 0025, because
  altering the foreign key drops its cascade in the database.

## Notes for the volunteer to-dos release (#723, migration core 0012)

- **Deploy:** core `0012_volunteer_todo` adds response times, skip notes and timestamps for changes and
  assignments. It dates existing assignments to the deploy. The scheduled job releases an
  assignment only if the reply falls due after that time.
- **Going back:** roll forward (AGENTS.md § Migrations). A revert PR restores the old code but
  keeps this release's `templates/enquiries/detail.html`: the scheduled job writes staff notes
  without an author, and the previous template fails on those notes. The revert also adds a
  core migration that drops the columns `0012_volunteer_todo` adds; `makemigrations core` on the restored
  models writes it. The `migrate` that `scripts/start-web.sh` runs at container start applies
  it, and gunicorn starts only after it, so no page request runs the old code while the dropped
  columns still exist. That migration deletes the skip notes, the change and assignment times
  and the tournaments' response times. A command run in the web container before `migrate`
  finishes does run the old code against those columns: a cron `docker exec` job, or a
  `manage.py` command typed by hand. So does a separate worker container, if one runs the same
  image. Their inserts still work, because the skip note is the only new column that cannot be
  empty, and it has a database default. Deleting a user also works: on PostgreSQL, 0012 has the
  database clear the three user links it adds, which the old code doesn't know about.
- **Assignees:** the drop also deletes who the scheduled job took an overdue enquiry from. To
  give the enquiries nobody has claimed since back to that person, run this in `psql` with
  writes paused, before the revert is deployed:

  ```sql
  UPDATE core_enquiry SET assignee_id = unassigned_from_id
  WHERE assignee_id IS NULL AND unassigned_from_id IS NOT NULL;
  ```

## Notes for the scheduler release (#184, migration core 0017)

- **Deploy:** redeploy the stack from `docker-compose.portainer.yml`; it adds the `scheduler`
  service next to `web`. Check in Portainer that the `scheduler` container is up and turns
  healthy within a few minutes. Remove any cron line or worker container that already runs
  `send_due_notifications` or `generate_regular_notifications`: running them twice is safe,
  but it is not needed. Core `0017_mail_sending_switch` adds the switch with a database
  default (off), so the previous release still saves Site settings while the deploy runs.
- **Switch sending on:** sign in as a site admin, open Django admin (`/admin/`) → Site
  settings and tick "Send messages". The change applies to the next pass of the scheduler
  and the audit log keeps it as a site entry. Mail leaves the server only when this switch is
  on and `RCJ_PRODUCTION=1` is set; with either one off, nothing is delivered. The switch
  stops the outbox (scheduled and queued mail), not mail a person sends from a page:
  sign-in links, a message sent from the compose page, an enquiry reply and the volunteer
  mails sent by a button still go out at once (in test mode they are only marked sent).
- **Sending messages page:** site admins find it in the sidebar (`/mail-sending/`). It shows
  when the scheduler last ran, warns when that is more than `NOTIFIER_STALE_SECONDS` ago (3
  minutes by default), shows the switch and the queue, and "Run now" runs both commands once
  (each on its own, so one failing does not stop the other). Run now runs inside the page
  request, so it sends at most `MAIL_BATCH_SECONDS / EMAIL_TIMEOUT` messages (9 by default)
  and leaves the rest to the scheduler: use it to check the scheduler, not as the way to send.
- **Going back:** roll forward (AGENTS.md § Migrations). The previous release ignores the
  column, so any revert, with or without dropping it, loses the switch: the old code sends
  whatever is queued as soon as anything calls `send_due_notifications`. Before deploying a
  revert, stop the `scheduler` service and check Outgoing messages; drop the queued mail that
  must not go out. Reminders that expired while sending was off are gone and do not come back.

## Notes for the On site release (#722)

Let `manage.py migrate` finish core `0010_onsite` before starting workers that collect
dietary requirements. The web container does this at startup.

When a host archives a tournament from the Archive page or Django admin, the database clears
any dietary choices and notes that an older worker missed. Volunteers who ticked "Retain my
data" keep their answers. Current workers log the changes in Activity with the values hidden.
Older workers do not log the fields that the database clears. They also omit volunteers with
only dietary data from the count, but the database still clears those answers.

`0010` installs the database trigger that does this. It fires only when a tournament changes
from not archived to archived, so it never touches tournaments that were archived before. Those
hold no dietary answers: the fields are new in `0010` and start empty. There is no need to
reopen them.

Going back is a roll forward (AGENTS.md § Migrations). A revert PR restores the old code and
adds one core migration that undoes `0010`. `0010` stays on `main`. The previous release can
still add tournaments and people before that migration runs, and the trigger keeps clearing
dietary answers when it archives a tournament. In the new migration, drop the
`core_archive_diet` trigger and its function first (what `remove_guard` in `0010` does), then
the columns. A plpgsql function keeps naming a dropped column, so archiving a tournament would
fail if the function outlived `dietary` and `dietary_note`. Undoing `0010` removes the trigger,
the check-in, food voucher and dietary question switches, every volunteer's dietary choices
and notes, and all check-in points, check-ins and voucher records. Neither going back nor
unarchiving restores cleared answers.

## Notes for the live scores release (#909, migration soccer 0004)

- **Going back:** roll forward, as AGENTS.md § Migrations says. The revert PR's migration drops
  the two new tables, and the log of live events with them. While the tables are there, the old
  code cannot delete a match that was scored live, because their rows point at it.

  ```sql
  DROP TABLE soccer_livestate, soccer_liveevent;
  ```

## Notes for the game controllers release (#912, migration soccer 0005)

- **Going back:** roll forward, as AGENTS.md § Migrations says. The code before this release
  cannot save a live score while the new columns of `soccer_livestate` are there, and it cannot read what some
  controllers wrote. So the revert PR's migration removes both, and the three new tables with the
  controllers' tokens, updates and team names. Saved results stay.

  ```sql
  DELETE FROM soccer_livestate WHERE source = 'controller';
  DELETE FROM soccer_liveevent WHERE key LIKE 'gc:%';
  DROP TABLE soccer_controllerupdate, soccer_livefeedtoken, soccer_controllerteam;
  ALTER TABLE soccer_livestate DROP COLUMN source, DROP COLUMN turned, DROP COLUMN follows_plan,
    ALTER COLUMN remaining_ms SET NOT NULL;
  ALTER TABLE soccer_liveevent ALTER COLUMN remaining_ms SET NOT NULL;
  ```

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

Gunicorn loads `gunicorn.conf.py` from the project root. It holds every Gunicorn option (port,
worker class, workers, timeouts), for `scripts/start-web.sh` and the image's own command. Each master creates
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
  does not hold a web thread for long. Under load the same input can return a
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
  places at once. The stack's `scheduler` service (`scripts/run-scheduler.sh`, a plain loop,
  no cron) runs it every minute. Volunteer application timers (a hold that ran out, the daily
  list of pending applications, draft reminders) are queued by
  `python manage.py generate_regular_notifications`, which sends nothing itself; a second
  loop of the same service runs it every five minutes, side by side with the first, so that
  a failing or slow run of one never stops or delays the other. Each mail is queued once, so
  repeated runs are safe. Each step of a tournament (hold expiries, bed changes, the digest,
  draft reminders, overdue enquiries) is saved on its own: one that fails is logged with the
  tournament's id and tried again on the next run, and the others still go through. If the scheduler stops,
  messages stay queued, held applications stay held past their hold, the Notifications
  settings page shows "Not sending" and the Sending messages page (site admins,
  `/mail-sending/`) warns once the last run is more than `NOTIFIER_STALE_SECONDS` old (3
  minutes by default); its "Run now"
  runs both commands once. A Run now pass counts as a run, so it hides that warning (and
  the "Not sending" state) for that long even when the scheduler has stopped; both pages
  then say the last pass was a manual Run now and when the scheduler itself last ran, and
  the container healthcheck counts only the scheduler's own runs.
  **Sending switch:** the outbox sends nothing until a site admin switches on "Send
  messages" in Django admin (`/admin/`) → Site settings. While it is off, the pass still
  runs, plans and queues, records its heartbeat, and marks the due mail "Sending is switched
  off in Site settings."; the Outgoing messages pages list it. A due scheduled message stays
  scheduled (and can still be held) until sending is on; its recipients are worked out then.
  The switch stops the outbox
  (scheduled and queued mail), not mail a person sends from a page (sign-in links, compose,
  enquiry replies, volunteer mails sent by a button). There is no environment variable for
  it, and the audit log keeps each change as a site entry.

  **Enquiries by e-mail** (#690). Use a dedicated inbox. Keep `ENQUIRY_MAILBOXES` in the
  deployment's private environment. For each address, put the tournament's numeric database
  ID in `tournament_ids` (see `.env.portainer.example`). To find the IDs, run
  `python manage.py shell -c "from core.models import Tournament; print(list(Tournament.objects.values_list('id', 'slug')))"`.
  Use IDs from this deployment, not slugs. A missing, empty or invalid list disables the
  address even if an organizer selected it before. Add the IDs to existing entries before
  upgrading. Restart the web and mail processes after changing access.

  To share one inbox, list only tournaments whose organizers agree to share incoming mail,
  for example `"tournament_ids": [42, 57]`. Each organizer then selects that address on
  **Enquiry mailbox**. Agree which tournament takes mail from unknown senders. If several
  or none opt in, the one with the latest start date takes it. Before assigning an inbox to
  another event, stop fetching and move the previous event's mail out of the selected
  folder. A signed answer that cannot reach its original enquiry stays flagged in the inbox.

  `python manage.py fetch_enquiry_mail` stores unread mail as enquiries and marks it read.
  It sends nothing. **Test mode does not prevent IMAP changes.** If the server refuses to mark
  a message read, the next run retries without storing it twice. For mail without a usable
  Message-ID, the command uses the folder's IMAP UIDVALIDITY and the message UID.
  The `scheduler` service does not run it. Run it every few minutes on a cron line of its
  own, for example `*/5 * * * * docker exec <web> python manage.py fetch_enquiry_mail`, not
  chained to either command above: a mail server that hangs (each call gives up after 20 s)
  must not delay the notifications. A mailbox that cannot be read is noted on the
  tournament's "Enquiry mailbox" page and tried again on the next run; the next mailbox is
  still read. An e-mail that cannot be processed (it names no sender address, or storing it
  fails) is set aside: it stays in the mailbox, unread, with the IMAP flag `\Flagged` (a
  star or a flag in a mail program), and later runs skip it. The same page shows how many
  are set aside and why. Removing the flag in a mail program makes the next run try the
  e-mail again. The command also skips an unread e-mail that a person flagged by hand.

  Before rolling back enquiries, stop new replies and pause `fetch_enquiry_mail` and
  `send_due_notifications`. Check pending replies against the mail server's delivery log.
  Finish or cancel them on this version so the old worker cannot send them without their
  reply headers. Back up the database to keep the enquiries and T-shirt settings.

  Going back is a roll forward (AGENTS.md § Migrations). A revert PR restores the
  application-flow code and adds a core migration that drops what `0008` adds: the tables of
  enquiries, their messages and the tournaments' enquiry mailboxes, and the column
  `tshirts_enabled`. `makemigrations core` on the restored models writes it. The `migrate` that
  `scripts/start-web.sh` runs at container start applies it before gunicorn starts. It deletes
  every enquiry with its messages, the mailbox each tournament selected, and whether a
  tournament's volunteers get a T-shirt. Sent answers stay in the outbox with the kind
  `enquiry`, a value the old code does not list.

  Apply `core.0008_enquiries` before accepting enquiries. PostgreSQL then handles
  deletes even for workers that do not know about the enquiry tables.
  The database supplies the default for `tshirts_enabled`. Deleting a person
  removes their enquiries and messages. Deleting a tournament also removes its mailbox
  settings and all its enquiries, including those from unknown senders. Deleting a user
  account or an outbox entry clears the links to it without deleting the conversation.
  On SQLite, stop older workers before accepting enquiries.

  Remove the fetch cron entry and `ENQUIRY_MAILBOXES`, then restart the notification worker.
  A rollback cannot recall sent mail or restore IMAP flags.
  Check the inbox in a mail client before handing it back to other readers.

  **Test mode:** unless `RCJ_PRODUCTION=1` is set, no mail is delivered (and with it set, the
  outbox still waits for the sending switch above): outgoing mail is
  marked sent with the reason "would have been sent (test mode)" and every signed-in user
  sees a "Test mode" strip. Without `PUBLIC_BASE_URL`, links in mail and calendar feeds use
  the address the instance's pages are served on (for example `http://localhost:8040`),
  which the notifier command finds in the shared cache (`CACHE_URL`); only before the first
  page was served, or with the default per-process cache, do they fall back to
  `http://localhost:8000`. Production
  **must** set `RCJ_PRODUCTION=1`.
  **Archive deletion:** archiving a tournament deletes personal data (team contacts' Discord
  and phone, the details of volunteers without "Retain my data", unsent application drafts,
  proofs of travel, the addresses of visitors who follow teams, and those addresses in the
  audit log) only when a site admin switches it on in Django admin (`/admin/`) → Site settings
  → "Archiving deletes personal data". It is off until then; there is no environment variable
  for it. A change applies to the next archive on every worker at once, and the audit log keeps
  each change as a site entry. While it is off, archiving only makes the tournament read-only
  and drops its queued mail, and the Archive page says so. After switching it on, an archived
  tournament's Archive page offers "Delete kept data" for what its archive kept
  (`docs/data-protection.md`, 2026-12-17). Apply `0015_archive_policy` and restart all web
  workers before archiving. Older workers do not know the switch and can still delete data.
  The database uses the policy recorded at archive time for dietary and symposium answers.
  Changing the setting later does not delete those answers by itself.
  `PUBLIC_BASE_URL` should be set (links in mails cannot come from a request; without it
  mail waits in the outbox, marked "PUBLIC_BASE_URL is not set"); the
  `NOTIFY_*` and `FOLLOW_EMAILS_PER_HOUR` limits are in `.env.portainer.example`.
  `send_due_notifications --check`, the scheduler's healthcheck, exits 1 when the scheduler
  did not run `send_due_notifications` in the last `NOTIFIER_STALE_SECONDS` (180) or
  `generate_regular_notifications` in the last 15 minutes, when the last pass had a planner
  error, or when `PUBLIC_BASE_URL` is not set in production. A Run now does not count. It
  also needs both loops: with a host cron line instead of the scheduler, run both commands
  there, or the check stays red. `--dry-run` writes and sends
  nothing. Its forecast includes newly due notifications and the existing queue under current
  send limits. Due scheduled mailings are not expanded, and the command warns when they are
  omitted. Delivery is at-least-once: a crash between the SMTP send and the status update
  can resend one message. Notification mail is tracked (sent, opened, link clicked) like
  composed mail, and the mail says so; see `docs/data-protection.md`.
- **Push notifications of the RefMate app** (#746) use the same notifier. Outgoing
  messages lists them with the channel "push", one row for each person and message, however many
  phones they have. They need a Firebase project, which a site admin enters in Django admin
  (`/admin/`) → Site settings → Push notifications of the RefMate app. Without one the app still
  signs in and shows the calendar, and `/api/v1/app/session/` answers `"push": null`.
  - *Firebase project:* create one in the Firebase console and add an Android app and an iOS app
    with the package name and bundle ID of the RefMate build that people install
    (`com.robocup.rcj_soccer` and `com.robocup.rcjScoreboard` for the one in the stores).
  - *Values for the app* (public): from the Firebase console → Project settings. A kind of phone
    has all of its values or none; one without values does not offer push.
  - *Service account key* (secret): Project settings → Service accounts → Generate new private key.
    Upload the file in Site settings and then delete it. The scoreboard checks that it belongs to
    the same project, stores it encrypted and shows only its account and the start of its key ID.
    Uploading another file replaces it. The encryption uses `DJANGO_SECRET_KEY`: after a change of
    that key, upload the file again. The page shows the last problem while sending.
  - *iPhones* also need an APNs key (`.p8`) in the Firebase console → Project settings → Cloud
    Messaging. It has to come from the Apple developer team that signs the app, so another
    team's Firebase project can reach Android phones but not iPhones with the app from the App Store.
  - *Limit:* `PUSH_SEND_PER_MINUTE` (300) messages, each to all phones of one person. The switch for sending mail and the test mode above
    also hold for push. The server must reach `fcm.googleapis.com` and `oauth2.googleapis.com`.
  - *Check it:* "Send a test message to my phones" in Site settings sends one message to each phone
    of your own account on which notifications are on, and says whether the push service accepted
    it. `python manage.py send_test_push referee@example.org` does the same for another account.
    Both send in test mode too.
  - *Going back:* roll forward (AGENTS.md § Migrations). A revert PR restores the old code and adds
    a migration with these steps, in this order: set the status of the rows of
    `core_outboundemail` with the channel `push` that are `queued` or `sending` to `dropped`,
    because the old code would send them as e-mail; delete the table `core_appdevice`, whose rows
    would block deleting an account; remove the nine `push_*` columns from `core_sitesettings`.
    Messages that were sent cannot be taken back.
- **Archive reminders** use the same notifier. On day 30 after the tournament
  ends in its local time zone, a pass queues a reminder for each active host
  with email. It links to the archive confirmation page. Hosts decide whether
  to archive. Run the notifier daily or more often. If it misses that whole
  day, it skips the reminder to avoid emailing past hosts on rollout.
- **Database** lives in the `postgres_data` volume. Install the [backup cron
  schedule](runbook-restore.md) on the Docker host for nightly dumps and optional
  five-minute copies during tournaments. The stack mounts `backup_data` at `/backups`.
  The encrypted rclone job copies dumps and uploads together to Google Drive or Nextcloud.
  Direct S3 uploads cover only dumps. Test a restore every quarter.
- **Scaling**: `GUNICORN_WORKERS` (default 2) times `WEB_THREADS` (default 4)
  pages can be built at the same time, plus 2 requests from referees' phones
  per worker, which never wait for pages. The default held 500 pages open on
  live scores in a load test, with 20 matches running and 5 page views a
  second. Raise the workers on a machine with more cores. PostgreSQL needs up
  to 8 connections per worker with the defaults.
- **Web server**: gunicorn runs `rcj_scoreboard.asgi` with uvicorn workers.
  Only the WebSockets at `/live/` and `/api/v1/soccer/match/live/` are async;
  every other request, and each message from a phone, runs the same Django as
  `rcj_scoreboard.wsgi`, in a thread. gunicorn's `timeout` therefore
  does not end a request that takes too long. A request whose body stops
  arriving for 60 seconds, or arrives slower than 10 kB a second, is given up.
  Live scores reach the open pages through PostgreSQL's `LISTEN`/`NOTIFY`, so
  `DATABASE_URL` must be a direct connection, not PgBouncer in transaction mode.
- **Sentry** remains an opt-in item for Phase 2.

- **iCal export** (issue #411). Team, referee, league and event calendars are served from
  private bearer URLs (`/ical/<token>.ics`); the app fetches nothing from outside. Setting:
  `ICAL_EXPORT_MAX_EVENTS` (5000). Set `PUBLIC_BASE_URL` so exported event ids carry the site's
  host name. The app's own logs redact the links (`/ical/[redacted]`); keep the reverse proxy's
  access log private or have it drop that path, because it records full request paths. The
  per-token rate limit needs the shared cache (`CACHE_URL`), as the other rate limits do.
  Subscribing a tournament to outside calendars (import) is not built; it is on the backlog.

- **Licences of the iCal libraries.** `icalendar` is BSD.
- **Licence of the push library.** `google-auth` is Apache 2.0.

## Camera
Camera features (robot photos, the module QR scanner) use the browser's HTML5 camera access, which browsers allow only on HTTPS pages (or localhost). Without HTTPS the pages fall back to the file field and say why.

## Limits per visitor

Each web process has `WEB_THREADS` threads (default 4) that build pages. So that one visitor who
sends very many requests does not keep the others waiting, visitors take turns for these threads,
and there are two limits (`core/visitor_limits.py`). The app counts in the memory of each process,
so with two processes a visitor can get twice the numbers below. A request costs no database query
for this.

**Turns** only make a request wait. One internet address can use all threads but one at the same
time (3 of 4), and one session cookie half of them, rounded down (2 of 4). That also holds while
nobody else is waiting, so a thread is free when somebody else comes. Requests above that wait in
a queue. A free thread takes the next request from the address that has waited longest since its
last turn. Within an address, three groups alternate: requests with a session cookie (one cookie
after the other), requests without one, and the requests that are never refused (below). The app
does not check whether a session cookie is real, so a made-up one gets a turn too, but only among
those of its own address. With `WEB_THREADS=1`, every request can use the only thread. When
somebody leaves or reloads a page that is still waiting, the old request leaves the queue; a save
stays in it.

**Limits.** A request above one of them gets a page with the status 429 that says when to try
again, or JSON if the request does not ask for HTML.

| Setting | Default, for each process | Counts |
|---|---|---|
| `PAGES_PER_MINUTE_PER_SESSION` | 600 | requests with the same session cookie in a clock minute |
| `PAGES_AT_ONCE_PER_ADDRESS` | 3000 | requests of one address that run or wait at the same moment |

Requests that save (every POST and PUT) count in the same totals, but they are refused only above
twice these numbers. The page after a refused save has a button that sends the form again with
everything that was entered.

`0` switches a limit off. `VISITOR_LIMITS=0` switches off both limits and the turns.

These requests are never refused and do not count for the limits, but they take turns: everything
under `/api/`, the live scores that a page asks for, the health check, metrics and static files.
The referee app and the game controllers have threads of their own and do not wait in this queue.
Sign-in, calendar feeds and the public forms have stricter limits of their own in addition.

**Why the people at a tournament venue do not reach the limits**

- *A session cookie belongs to one browser.* A page view is one request that counts, on some pages
  two, so someone who opens a page every second sends up to 120 a minute. Some pages check the
  input while somebody types, after a pause of 0.15 to 0.4 seconds; at three keys a second that is
  180 a minute at most. A team's document with 100 uploaded pictures adds 100. One person who does
  all of this in the same minute sends 400. Other browsers send far fewer: a TV 2 a minute, a
  livestream overlay 6, and the import of a team list takes 2 or 3 in all.
- *Everybody at a venue can have the same address.* 1,000 people who open a page in the same
  second, with two requests each, are 2,000 at the same moment, even if one process gets them all.
- There is no limit on how many requests an address may send in a minute. At the start of a round,
  a venue sends more than the server can answer at once, and so does one visitor who sends very
  many, so a limit on requests per minute cannot tell them apart. The turns leave a thread for the
  visitors at other addresses in both cases.

**The proxy has to send `X-Forwarded-For`**, and `TRUSTED_PROXY_HOPS` has to be the number of
proxies that add to it (1 in this stack; step 4 at the top of this page). Otherwise every visitor
seems to come from the proxy's address. The app notices this when the header has fewer addresses
than `TRUSTED_PROXY_HOPS`, or when there is a header although `TRUSTED_PROXY_HOPS` is 0. It then
does not apply `PAGES_AT_ONCE_PER_ADDRESS`, so that the site does not refuse everybody. The turns
and the limit for a session cookie stay, but the turns cannot tell these visitors apart by
address. The app cannot notice a proxy that sends no header while `TRUSTED_PROXY_HOPS` is 0. Then
the whole site shares the limit of one address.

The app logs a warning for each kind of refusal and for a missing or unexpected header, at most
once a minute in each process. The warning does not name the visitor's address. For a refusal,
look for the status 429 in the proxy's access log.
