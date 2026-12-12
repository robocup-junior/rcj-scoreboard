# Back up and restore the scoreboard database

A dump covers **all tournaments** in one PostgreSQL database, including contact details,
credentials stored by the application and queued mail. Keep it private. Back up the
`media_data` volume separately for robot photos, Cabinet files and document uploads.
Keep the stack configuration and secrets separately too.

## Enable nightly backups

1. Deploy the Portainer stack. Its web container has PostgreSQL 16 client tools and a
   `backup_data` volume at `/backups`. Use `docker ps` to find the web container name.
2. On the Docker host, edit `RCJ_WEB` in [the cron file](../scripts/backup.cron) to match.
   Install that file with `sudo install -m 0644 scripts/backup.cron /etc/cron.d/rcj-backup`.
   Confirm cron is running and route failed jobs to an operator.
3. Run a first backup with `docker exec <web> python manage.py backup_nightly`. Check
   `docker exec <web> ls -lt /backups` after the next 02:17 on the Docker host.
   A missing daily dump needs investigation even if no cron error arrived.

The job uses `DATABASE_URL`. Each custom-format dump has a UTC timestamp and is readable
only by its owner. A failed dump leaves previous backups alone. Each successful dump
keeps the last daily copy for each of the latest 30 days with backups and the last
daily copy for each of the latest 12 completed months with backups. These can overlap.
Hourly copies expire after 48 hours. Reserve this directory for one scoreboard instance.

Cron calls the same command with `--hourly` at 17 minutes past each hour except
02:17, when the daily job runs.
An organizer can enter **Settings → Dates and hours → Go-live date for hourly backups**
on a tournament. Hourly copies start the day before that date and continue through
the day after the tournament ends, in its local time zone. Leave the date blank to
opt out. Archived tournaments never request hourly copies. One dump covers every
tournament even if several request hourly backups.

## Keep a copy off the Docker host

A local volume cannot survive loss of the host. To upload each new dump, set
`BACKUP_S3_BUCKET` to a private bucket name, `AWS_DEFAULT_REGION` to its region, and
provide `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` in the stack environment.
For Backblaze B2 or another S3-compatible store, also set `BACKUP_S3_ENDPOINT` to its
HTTPS S3 endpoint. The web image includes the SDK. Outside Docker, install it with
`uv sync --extra backups`.

Use a dedicated bucket and set its lifecycle policy. The command uploads each file
under its name and never deletes remote objects. If an upload fails, the job exits
with an error and keeps the local dump. Copy that file to the bucket before it expires.
Check that a downloaded object restores successfully.

## Restore into a new database

Use an isolated PostgreSQL 16 server and a trusted dump. Start with the same application
version as the dump. Keep the web service and mail jobs disconnected from this copy.
Running the app with production mail enabled could send old notifications again.

1. Copy the chosen file to a private directory on a machine with PostgreSQL 16 client
   tools. For a local copy, use `docker cp <web>:/backups/<file> ./backup.dump`.
   For disaster recovery, download the file from the private bucket.
2. Set `PGHOST`, `PGPORT`, `PGUSER` and a private `PGPASSFILE` for the **destination**.
   The role must be able to create a database and should own the restored objects.
   Set `PGDATABASE` to a **new** name. The script ignores the web service's `DATABASE_URL`.
3. Run the restore from this checkout.

   ```sh
   PGDATABASE=rcj_recovery scripts/restore.sh ./backup.dump
   ```

   `createdb` stops if the name exists. The restore runs in one transaction. If a
   restore fails after database creation, retry with a new name. The operator can
   inspect and remove the failed empty database separately.
4. Check `psql -d rcj_recovery -c 'SELECT slug, end_date FROM core_tournament ORDER BY end_date DESC LIMIT 5'`.
   Compare the latest match results with the event records. Restore the corresponding
   media copy and check that a document opens in an isolated app with mail disabled.
5. For a real recovery, stop writes and scheduled jobs before switching the stack to the
   verified database and media. Review queued mail before resuming the notifier.
   Keep the old database available until the organizer confirms the results.

## Quarterly drill

At least once per quarter, an operator restores a recent off-host dump using the steps
above. Record UTC time, operator, dump timestamp, elapsed time, checks and outcome in
the operations log. Never put personal data or credentials in that record.
The CI check in `scripts/check-backup.sh` exercises a throwaway database on every
test run. It cannot verify the production scheduler, bucket or media volume.

To disable backups, remove the host cron file. Keep the volume and bucket until the
operator has verified another copy and reviewed the retention policy.
