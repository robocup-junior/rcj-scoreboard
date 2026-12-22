# Back up and restore the scoreboard database and uploads

A dump covers **all tournaments** in one PostgreSQL database, including contact details,
credentials stored by the application and queued mail. Beside each dump the job keeps a
snapshot of the `media_data` volume: team and robot photos, PDFs, badge and standings
artwork with the uploaded originals, Cabinet files and document submissions. A dump
names these files but does not contain them, so restore a dump together with its
snapshot. Enable the [encrypted copy job](#encrypted-off-host-copies-with-rclone) to
copy dumps and the entire `media_data` volume off the host. Keep the backups private
and store the stack configuration and secrets separately.

## Enable nightly backups

1. Deploy the Portainer stack. Its web container has PostgreSQL 16 client tools and a
   `backup_data` volume at `/backups`. Use `docker ps` to find the web container name.
2. On the Docker host, edit `RCJ_WEB` in [the cron file](../scripts/backup.cron) to match.
   Install that file with `sudo install -m 0644 scripts/backup.cron /etc/cron.d/rcj-backup`.
   Confirm cron is running and route failed jobs to an operator.
3. Run a first backup with `docker exec <web> python manage.py backup_nightly`. Check
   `docker exec <web> ls -lt /backups` after the next 02:00 on the Docker host.
   A missing daily dump needs investigation even if no cron error arrived.

Site admins see each run on the **Backups** page (`/backups/`, in the sidebar outside a
tournament): when it started, how long it took, its size, whether it reached S3, and the
error if it failed. The page turns red when the last good daily dump is more than 26 hours
old, and inside a tournament window when no snapshot started in the last 15 minutes or no
hourly one in the last 2 hours. A site admin's home page then lists it under "Your tasks".
A run with no result after an hour (the container restarted mid-dump) is marked failed.

**Back up now** on that page runs the same dump in the web container, for example before
a risky change. One manual backup runs at a time, and each site admin can start four an
hour.

The job uses `DATABASE_URL`. Each custom-format dump has a UTC timestamp and is readable
only by its owner. A failed dump leaves previous backups alone. Each successful dump
keeps the last daily copy for each of the latest 30 days with backups and the last
daily copy for each of the latest 12 completed months with backups. These can overlap.
Rotation runs after each successful dump. Hourly snapshots expire after 48 hours,
the extra five-minute snapshots after one hour, and manual dumps (`rcj-manual-*.dump`)
after 7 days. Reserve this directory for one scoreboard instance.

After each dump the job copies the uploads (`/data/media`) into a directory with the
same name, ending in `.media` instead of `.dump`. A file with the same path, size and
modification time as in the previous snapshot is a hard link to it, so the first
snapshot copies every upload and later ones store only new and changed files. A
snapshot expires with its dump. If the media directory is missing, a folder in it
cannot be read or the copy fails, the job reports an error, keeps the dump, still
rotates the older ones and still uploads the dump to S3 when `BACKUP_S3_BUCKET` is set.
A file deleted between the dump and the copy, such as a withdrawn travel proof, is
named by the dump but missing from its snapshot.

Going back to a release from before these snapshots leaves them behind: the older job
expires only `.dump` files, so each `.media` directory would stay in `/backups` for
good, with copies of uploads past their retention, travel proofs included. After going
back, keep only the snapshots you still need for a restore and delete the others.
`docker exec <web> sh -c 'rm -rf /backups/rcj-*.media /backups/rcj-*.media.partial'`
deletes them all.

## During tournaments

Set **Settings → Dates and hours → Go-live date for five-minute backups** to a day
in the tournament. The window starts the day before that date and ends after the day
following the tournament, in its local time zone. Leave the date blank to opt out.
Archived tournaments never request extra backups.

Cron runs one job at each five-minute mark, regardless of how many tournaments are live.
The 02:00 daily job always runs. At the start of other hours `--hourly` takes a snapshot
inside the window. Every five minutes from :05 to :55, `--live` takes extra snapshots
inside the same window. Times in cron use the Docker host's clock.

Before opening the event, time a dump with a representative database. Each is a full
copy. Budget for 30 daily, 12 monthly, 48 hourly and about 11 intervening copies
plus a new dump in progress, and for one copy of the uploads plus every upload made
since the oldest kept snapshot. During the event, watch the **Backups** page and the newest
remote timestamps, and investigate missed jobs or runs approaching five minutes.

## Encrypted off-host copies with rclone

Run the uploader on the Docker host as the cron user (root in the example). Use an
rclone version supporting `listremotes --type crypt --exact`.

1. Run `sudo rclone config` and create a private remote named `federation`. Choose
   one provider and use an account dedicated to backups.

   - **[Google Drive](https://rclone.org/drive/)** — Choose `drive`, authorize the
     account and select the federation's Shared Drive if applicable.
   - **[Nextcloud via WebDAV](https://rclone.org/webdav/#nextcloud)** — Choose
     `webdav` and vendor `nextcloud`. Copy the HTTPS WebDAV URL from **Files settings**
     (e.g. `https://cloud.example.org/remote.php/dav/files/USERNAME/`). Create a
     revocable [app password](https://docs.nextcloud.com/server/latest/user_manual/en/files/access_webdav.html)
     under **Personal settings → Security**. Enter the username and app password
     at rclone's prompts.

2. In the same config, create an [rclone crypt remote](https://rclone.org/crypt/)
   named `rcj-crypt` over a dedicated directory such as
   `federation:Scoreboard/Winter-Open`. Use standard filename encryption and encrypt
   directory names. Store the crypt password and distinct salt in a separate recovery
   vault. Keep the config owner-only (mode `0600`) and out of the web container. If
   needed, set only the config path in cron with `RCLONE_CONFIG`. Never put credentials
   in cron or shell arguments.
3. Install [the copy script](../scripts/copy-backups.sh). Find both host paths for
   the web container, substituting its name for `<web>`.

   ```sh
   sudo install -m 0755 scripts/copy-backups.sh /usr/local/sbin/rcj-copy-backups
   docker inspect -f '{{range .Mounts}}{{println .Destination .Source}}{{end}}' <web>
   ```

4. After a fresh dump, pass the host source for `/backups` first and the source for
   `/data/media` second. Check that the latter contains the expected uploads. The first
   run transfers all uploads, so complete it before the tournament.

   ```sh
   sudo /usr/local/sbin/rcj-copy-backups /path/to/backup_data/_data /path/to/media_data/_data rcj-crypt
   sudo rclone lsf rcj-crypt:
   sudo rclone size rcj-crypt:media
   ```

5. Verify the dump and media count, then uncomment the last line of the cron file,
   fill in both paths and reinstall it. The script rejects a plain remote. Use
   `rcj-crypt` for both providers.

### What each copy does

Two minutes after each scheduled slot, the job looks for completed dumps from the
last hour. If it finds any, it copies them to the root of `rcj-crypt:` without
propagating local rotation. It then runs [rclone sync](https://rclone.org/commands/rclone_sync/)
only against `rcj-crypt:media`. It scans the whole volume and sends only new or
changed files. [`--backup-dir`](https://rclone.org/docs/#backup-dir-string) moves
replaced or deleted files to `rcj-crypt:media-versions/YYYYMMDDTHHMMSSZ/`, preserving
their relative paths. The UTC timestamp records the run that displaced the old file.

If either transfer fails, the job exits with an error. Check both transfers even if
the dump arrived. The next run retries while a recent dump exists. After a longer
outage, copy any older retained dumps with `sudo rclone copy /path/to/FILE.dump rcj-crypt: --immutable`
before local rotation, then take a fresh dump and rerun the copy job.

Monitor the remote quota. Allow up to 288 full dumps per event day plus one current
media tree and its changes. Set retention for remote dumps and dated version folders
so the oldest retained dump still has its files. The job never prunes that history.
Use the version folder's UTC timestamp for retention and exclude current `media/`
from expiry. A photo moved into history today can have a years-old modification time.

## Alternative S3 or Backblaze upload

The direct S3 option uploads only database dumps without rclone encryption, never
the media snapshots. Enable the encrypted copy job above to include uploads. For
direct S3, set `BACKUP_S3_BUCKET` to a private bucket name, `AWS_DEFAULT_REGION` to its region, and
provide `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` in the stack environment.
For Backblaze B2 or another S3-compatible store, also set `BACKUP_S3_ENDPOINT` to its
HTTPS S3 endpoint. The web image includes the SDK. Outside Docker, install it with
`uv sync --extra backups`.

Use a dedicated bucket and set its lifecycle policy. The command uploads each file
under its name and never deletes remote objects. If an upload fails, the job exits
with an error and keeps the local dump. Copy that file to the bucket before it expires.
Check that a downloaded object restores successfully.

## Recover the encrypted dump and media

Use the recovery credentials to configure the same crypt remote on an isolated
machine. Work in a new private directory. Replace `FILE.dump` with the chosen name.

```sh
umask 077
rclone lsf rcj-crypt:
rclone copyto rcj-crypt:FILE.dump ./backup.dump
rclone copy rcj-crypt:media ./media
```

The dump and media scan happen in sequence. Check paths against the restored
database, especially for files changed during the run. For an older dump, look for
each missing or changed path in `rclone lsf -R rcj-crypt:media-versions`. Take the
first version of that path displaced **after** the desired recovery time. For
example, restore a previous PDF into the staging directory with

```sh
rclone copyto rcj-crypt:media-versions/20270303T150700Z/cabinet/1/everyone/artwork.pdf \
    ./media/cabinet/1/everyone/artwork.pdf
```

Each dated folder contains only changes. Check for files added after the dump
before copying the staged contents into a new, empty `media_data` volume mounted at
`/data/media`. Give the web container's `app` user ownership and keep the volume
private. Leave the live volume untouched during the drill.

## Restore into a new database

Use an isolated PostgreSQL 16 server and a trusted dump. Start with the same application
version as the dump. Keep the web service and mail jobs disconnected from this copy.
Running the app with production mail enabled could send old notifications again.

1. Copy the chosen file to a private directory on a machine with PostgreSQL 16 client
   tools. For a local copy, use `docker cp <web>:/backups/<file> ./backup.dump` and
   copy its snapshot with `docker cp <web>:/backups/<name>.media ./media`, where
   `<name>` is the dump's file name without `.dump`.
   For disaster recovery, fetch the dump from the crypt remote or private bucket and
   the media as described above.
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
   Compare the latest match results with the event records. Mount the recovered
   media in an isolated app with mail disabled and run `python manage.py check_media`
   there. It lists each file the database names that is missing from the media and
   fails if there is one. Then open a photo, a document and a badge sample.
5. For a real recovery, stop writes and scheduled jobs before switching the stack to the
   verified database and media. Review queued mail before resuming the notifier.
   Keep the old database available until the organizer confirms the results.

## Quarterly drill

At least once per quarter, an operator restores a recent off-host dump and its uploads
using the steps above. Record UTC time, operator, dump timestamp, elapsed time, checks
and outcome in the operations log. Never put personal data or credentials in that record.
The CI check in `scripts/check-backup.sh` exercises a throwaway database and a media
snapshot of one test file on every test run. It cannot verify the production
scheduler, off-host destination or media volume.

To disable backups, remove the host cron file. Keep the volume and remote copies
until the operator has verified another copy and reviewed the retention policy.
