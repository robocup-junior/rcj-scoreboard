"""One PostgreSQL backup per call, with a snapshot of the uploads beside it. See
docs/runbook-restore.md for the cron schedule."""

import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

from auditlog.context import disable_auditlog
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone

from core.backups.models import BackupRun
from core.models import Tournament, tournament_tz

#: Where the dumps and their media snapshots go, unless ``--directory`` says otherwise.
DIRECTORY = Path("/backups")
_DUMP = re.compile(r"rcj-(daily|hourly|live|manual)-(\d{8}T\d{6}\.\d{6}Z)\.dump")
#: How long each kind of snapshot is kept; the daily ones follow their own day and month rule.
_KEEP = {"live": timedelta(hours=1), "hourly": timedelta(hours=48), "manual": timedelta(days=7)}
#: A dump's media snapshot, or one a stopped run left half made.
_MEDIA = re.compile(r"(rcj-(?:daily|hourly|live|manual)-(\d{8}T\d{6}\.\d{6}Z))\.media(\.partial)?")


def tournament_requested(now):
    tournaments = Tournament.objects.filter(is_archived=False, goes_live_on__isnull=False)
    for event in tournaments.only("slug", "timezone", "goes_live_on", "end_date"):
        today = now.astimezone(tournament_tz(event)).date()
        if event.goes_live_on - timedelta(days=1) <= today <= event.end_date + timedelta(days=1):
            return True
    return False


def expired(dumps, now):
    """Keep one hour of live dumps, 48 hours of hourly dumps, 7 days of manual dumps, and of the
    daily dumps 30 days and 12 completed months."""
    days, months = set(), set()
    for path in sorted(dumps, reverse=True):
        match = _DUMP.fullmatch(path.name)
        if not match or not path.is_file():
            continue
        kind, stamp = match.groups()
        when = datetime.fromisoformat(stamp)
        if kind != "daily":
            if now - when >= _KEEP[kind]:
                yield path
            continue
        day = when.date()
        month = day.replace(day=1)
        keep_day = len(days) < 30 and day not in days
        keep_month = month < now.date().replace(day=1) and len(months) < 12 and month not in months
        if keep_day:
            days.add(day)
        if keep_month:
            months.add(month)
        if not keep_day and not keep_month:
            yield path


def dump(path):
    # Reuse dbshell's connection options, including the password and TLS settings in env.
    args, env = connection.client.settings_to_cmd_args_env(connection.settings_dict, [])
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        partial = Path(tmp.name)
        try:
            finished = subprocess.run(
                ["pg_dump", "--no-password", "--format=custom", *args[1:]],
                check=True,
                env={**os.environ, **(env or {})},
                stdout=tmp,
                stderr=subprocess.PIPE,  # kept for the run's error, which the backup page shows
            )
            sys.stderr.write(finished.stderr.decode(errors="replace"))  # warnings reach cron mail
            if not tmp.tell():
                raise CommandError("pg_dump produced an empty file.")
            partial.replace(path)
        finally:
            partial.unlink(missing_ok=True)


def _unchanged(old: Path, stat) -> bool:
    try:
        before = old.stat()
    except FileNotFoundError:
        return False
    return (before.st_size, before.st_mtime_ns) == (stat.st_size, stat.st_mtime_ns)


def snapshot_media(media_root: Path, target: Path) -> None:
    """Copy ``media_root`` to the new directory ``target``. A file with the same path, size and
    modification time in the newest snapshot beside ``target`` is hard-linked to it instead,
    so each snapshot stores only the files that changed since the one before."""
    if not media_root.is_dir():
        raise CommandError(f"Cannot back up uploads: missing media directory {media_root}")
    stamps = {
        m[2]: path
        for path in target.parent.iterdir()
        if (m := _MEDIA.fullmatch(path.name)) and not m[3]
    }
    previous = stamps[max(stamps)] if stamps else None
    partial = target.with_name(f"{target.name}.partial")
    try:
        for folder, _, files in os.walk(media_root, onerror=_raise):
            relative = Path(folder).relative_to(media_root)
            (partial / relative).mkdir(mode=0o700, parents=True)
            for name in files:
                source, copy = Path(folder, name), partial / relative / name
                old = previous / relative / name if previous else None
                if not (old and _unchanged(old, source.stat()) and _linked(old, copy)):
                    shutil.copy2(source, copy)
        partial.rename(target)
    finally:
        shutil.rmtree(partial, ignore_errors=True)


def _linked(old: Path, copy: Path) -> bool:
    try:
        os.link(old, copy)
    except FileNotFoundError:  # a backup running beside this one rotated the snapshot away
        return False
    return True


def _raise(exc):
    """``os.walk`` skips a folder it cannot list; a snapshot missing that folder must fail."""
    raise exc


def _removed_meanwhile(function, path, exc):
    """``shutil.rmtree`` skips what a backup running beside this one removed first."""
    if not isinstance(exc, FileNotFoundError):
        raise exc


def stale_media(directory: Path):
    """Media snapshots, whole or half made, whose dump is gone: they expire with it."""
    for path in directory.iterdir():
        match = _MEDIA.fullmatch(path.name)
        if match and not (directory / f"{match[1]}.dump").exists():
            yield path


def upload(path, bucket):
    try:
        import boto3
    except ImportError as exc:
        raise CommandError("Install the backups extra to upload to S3.") from exc

    client = boto3.client("s3", endpoint_url=os.getenv("BACKUP_S3_ENDPOINT") or None)
    client.upload_file(str(path), bucket, path.name)


class Command(BaseCommand):
    help = "Dump the PostgreSQL database and rotate local snapshots."

    def add_arguments(self, parser):
        parser.add_argument("--directory", type=Path, default=DIRECTORY)
        parser.add_argument(
            "--media-root",
            type=Path,
            default=None,
            help="The uploads to snapshot beside each dump. Default: MEDIA_ROOT.",
        )
        window = parser.add_mutually_exclusive_group()
        window.add_argument(
            "--hourly", action="store_true", help="Tournament window only. Keep for 48 hours."
        )
        window.add_argument(
            "--live", action="store_true", help="Between hourly snapshots. Keep for one hour."
        )
        window.add_argument(
            "--run",
            type=int,
            metavar="ID",
            help="The manual run the backup page started (BackupRun id). Keep for 7 days.",
        )

    def handle(self, *args, **options):
        if connection.vendor != "postgresql":
            raise CommandError("Backups require PostgreSQL.")
        now = timezone.now()
        kind = "daily"
        if options["run"]:
            kind = "manual"
        elif options["hourly"] or options["live"]:
            if not tournament_requested(now):
                return
            kind = "hourly" if options["hourly"] else "live"
        # BackupRun is the record of each run; the audit log only gets the site admin's
        # "Back up now" (written by the page when it creates the manual run).
        with disable_auditlog():
            run = self._run(options["run"], kind, now)
            try:
                self._back_up(run, now, options)
            except BaseException as exc:
                run.finish(error=_describe(exc))
                raise
            run.finish()

    def _run(self, pk, kind, now):
        if pk is None:
            return BackupRun.objects.create(kind=kind, started_at=now)
        try:
            return BackupRun.objects.get(pk=pk, kind=kind, status=BackupRun.Status.RUNNING)
        except BackupRun.DoesNotExist:
            raise CommandError(f"There is no running manual backup {pk}.") from None

    def _back_up(self, run, now, options):
        directory = Path(options["directory"])
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = directory / f"rcj-{run.kind}-{now:%Y%m%dT%H%M%S.%fZ}.dump"
        try:
            dump(path)
        except (OSError, subprocess.CalledProcessError) as exc:
            detail = (getattr(exc, "stderr", None) or b"").decode(errors="replace").strip()
            raise CommandError(
                f"Could not create {path}: {exc}" + (f"\n{detail}" if detail else "")
            ) from exc
        run.file_name, run.size = path.name, path.stat().st_size
        # After the dump: a file uploaded in between is an extra file in the snapshot. A file
        # deleted in between (a withdrawn travel proof) is missing from it, though the dump
        # still names it.
        media = path.with_suffix(".media")
        failed = None
        try:
            snapshot_media(Path(options["media_root"] or settings.MEDIA_ROOT), media)
        except CommandError as exc:
            failed = exc
        except OSError as exc:
            failed = CommandError(f"Could not create {media}: {exc}")
        # A failed snapshot still rotates and uploads the dump, then reports: a snapshot
        # failing every five minutes must neither fill the backup volume nor stop the
        # off-host dumps. "Back up now" can run beside a scheduled run, and both rotate the same
        # directory: a file the other run removed first is not an error.
        for old in expired(directory.glob("rcj-*.dump"), now):
            old.unlink(missing_ok=True)
        for old in stale_media(directory):
            shutil.rmtree(old, onexc=_removed_meanwhile)
        # Cron mails any output, so stay silent on success unless asked.
        verbose = options["verbosity"] >= 2
        if verbose and not failed:
            self.stdout.write(f"Saved {path} and {media.name}")
        if bucket := os.getenv("BACKUP_S3_BUCKET"):
            try:
                upload(path, bucket)
            except Exception as exc:
                exc.add_note(f"Saved {path.name}, but the upload to {bucket} failed.")
                raise
            run.uploaded = True
            if verbose:
                self.stdout.write(f"Uploaded {path.name} to {bucket}")
        if failed:
            raise failed


def _describe(exc: BaseException) -> str:
    """The run's error: the message, after the notes saying which step failed."""
    message = str(exc) if isinstance(exc, CommandError) else f"{type(exc).__name__}: {exc}"
    return "\n".join([*getattr(exc, "__notes__", ()), message]).strip()
