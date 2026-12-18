"""One PostgreSQL backup per call. See docs/runbook-restore.md for the cron schedule."""

import os
import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

from auditlog.context import disable_auditlog
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone

from core.backups.models import BackupRun
from core.models import Tournament, tournament_tz

_DUMP = re.compile(r"rcj-(daily|hourly|live|manual)-(\d{8}T\d{6}\.\d{6}Z)\.dump")
#: How long each kind of snapshot is kept; the daily ones follow their own day and month rule.
_KEEP = {"live": timedelta(hours=1), "hourly": timedelta(hours=48), "manual": timedelta(days=7)}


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
            subprocess.run(
                ["pg_dump", "--no-password", "--format=custom", *args[1:]],
                check=True,
                env={**os.environ, **(env or {})},
                stdout=tmp,
                stderr=subprocess.PIPE,  # kept for the run's error, which the backup page shows
            )
            if not tmp.tell():
                raise CommandError("pg_dump produced an empty file.")
            partial.replace(path)
        finally:
            partial.unlink(missing_ok=True)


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
        parser.add_argument("--directory", type=Path, default=Path("/backups"))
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
        # Cron mails any output, so stay silent on success unless asked.
        verbose = options["verbosity"] >= 2
        if verbose:
            self.stdout.write(f"Saved {path}")
        for old in expired(directory.glob("rcj-*.dump"), now):
            old.unlink()
        if bucket := os.getenv("BACKUP_S3_BUCKET"):
            try:
                upload(path, bucket)
            except Exception as exc:
                exc.add_note(f"Saved {path.name}, but the upload to {bucket} failed.")
                raise
            run.uploaded = True
            if verbose:
                self.stdout.write(f"Uploaded {path.name} to {bucket}")


def _describe(exc: BaseException) -> str:
    """The run's error: the message, after the notes saying which step failed."""
    message = str(exc) if isinstance(exc, CommandError) else f"{type(exc).__name__}: {exc}"
    return "\n".join([*getattr(exc, "__notes__", ()), message]).strip()
