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
   `docker exec <web> ls -lt /backups` after the next 02:00 on the Docker host.
   A missing daily dump needs investigation even if no cron error arrived.

The job uses `DATABASE_URL`. Each custom-format dump has a UTC timestamp and is readable
only by its owner. A failed dump leaves previous backups alone. Each successful dump
keeps the last daily copy for each of the latest 30 days with backups and the last
daily copy for each of the latest 12 completed months with backups. These can overlap.
Rotation runs after each successful dump. Hourly snapshots expire after 48 hours and
the extra five-minute snapshots expire after one hour. Reserve this directory for one
scoreboard instance.

## During tournaments

Set **Settings → Dates and hours → Go-live date for five-minute backups** to a day
in the tournament. The window starts the day before that date and ends after the day
following the tournament, in its local time zone. Leave the date blank to opt out.
Archived tournaments never request extra backups.

Install the updated cron file even if you previously enabled hourly backups. Cron
runs one job at each five-minute mark, regardless of how many tournaments are live.
The 02:00 daily job always runs. At the start of other hours `--hourly` takes a snapshot
inside the window. Every five minutes from :05 to :55, `--live` takes extra snapshots
inside the same window. Times in cron use the Docker host's clock.

Before opening the event, time a dump with a representative database. Each is a full
copy. Budget for 30 daily, 12 monthly, 48 hourly and about 11 intervening copies
plus a new dump in progress. During the event, monitor the newest local and remote
timestamps and investigate missed jobs or runs approaching five minutes.

## Encrypted off-host copies with rclone

A local volume cannot survive loss of the host. For an encrypted copy to a federation
Drive folder or another provider, run the uploader on the Docker host. Keep its credentials
out of the web container.

1. As the cron user, use `rclone config` to create a private destination remote, then an
   [rclone crypt remote](https://rclone.org/crypt/) named `rcj-crypt` over a dedicated
   directory such as `federation:Scoreboard/Winter-Open`. Use standard filename encryption.
   Protect the config and store the crypt password and salt separately for recovery.
2. Install [the copy script](../scripts/copy-backups.sh) and find the host path for the
   local Docker volume. Replace `<web>` with the container name.

   ```sh
   sudo install -m 0755 scripts/copy-backups.sh /usr/local/sbin/rcj-copy-backups
   docker inspect -f '{{range .Mounts}}{{if eq .Destination "/backups"}}{{.Source}}{{end}}{{end}}' <web>
   ```

3. Run `sudo /usr/local/sbin/rcj-copy-backups /path/from/inspect rcj-crypt` after a
   fresh backup. Use an rclone version supporting `listremotes --type crypt --exact`.
   Confirm `sudo rclone lsf rcj-crypt:` lists the dump, then uncomment the last line of
   the cron file, fill in the host path and reinstall it. If needed, set `RCLONE_CONFIG`
   to the private config path in cron. Keep credentials out of the cron file.
4. The copy job runs two minutes after each scheduled slot and retries files from the
   last hour. It rejects a plain remote. It never deletes remote files. Allow up to
   288 full copies per 24 hours and set a separate remote retention policy.
   After a longer outage, copy any older retained dump with
   `sudo rclone copy /path/to/FILE.dump rcj-crypt:` before local rotation.
5. To recover, run `umask 077` in a private directory and use the crypt remote on
   the recovery machine, e.g. `rclone copyto rcj-crypt:FILE.dump ./backup.dump`.
   Restore the decrypted file as below.

## Alternative S3 or Backblaze upload

The direct S3 option uploads each dump without rclone encryption. For this option, set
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
   For disaster recovery, fetch the file from the crypt remote or private bucket.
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
test run. It cannot verify the production scheduler, off-host destination or media volume.

To disable backups, remove the host cron file. Keep the volume and remote copies
until the operator has verified another copy and reviewed the retention policy.
