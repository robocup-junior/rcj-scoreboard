"""Backup policy and error paths. scripts/check-backup.sh exercises PostgreSQL in CI."""

import fnmatch
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import Mock

import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.backends.postgresql.client import DatabaseClient

from core.backups.models import BackupRun
from core.forms.tournament import TournamentUpdateForm
from core.management.commands import backup_nightly
from core.tests.tournament_views_helpers import _update_payload


def test_go_live_must_be_a_tournament_day(tournament):
    outside = tournament.end_date + timedelta(days=1)
    form = TournamentUpdateForm(
        _update_payload(tournament, goes_live_on=outside), instance=tournament
    )
    assert "goes_live_on" in form.errors


def test_host_marks_local_tournament_window(host_client, tournament):
    live = date(2027, 3, 5)
    host_client.post(
        f"/t/{tournament.slug}/edit/",
        _update_payload(
            tournament,
            timezone="Asia/Tokyo",
            start_date=live,
            end_date=date(2027, 3, 6),
            goes_live_on=live,
        ),
    )
    begins = datetime(2027, 3, 3, 15, tzinfo=UTC)
    ends = datetime(2027, 3, 7, 15, tzinfo=UTC)
    assert not backup_nightly.tournament_requested(begins - timedelta(minutes=1))
    assert backup_nightly.tournament_requested(begins)
    assert backup_nightly.tournament_requested(ends - timedelta(minutes=1))
    assert not backup_nightly.tournament_requested(ends)


def test_rotation_keeps_latest_per_day_and_month(tmp_path):
    now = datetime(2027, 1, 31, 12, tzinfo=UTC)

    def file(when, kind="daily"):
        path = tmp_path / f"rcj-{kind}-{when:%Y%m%dT%H%M%S.%fZ}.dump"
        path.touch()
        return path

    for day in range(31):
        file(now - timedelta(days=day))
    for month in range(1, 13):
        file(datetime(2026, month, 20, tzinfo=UTC))
    file(now - timedelta(minutes=55), "live")
    file(now - timedelta(hours=47), "hourly")
    file(now - timedelta(days=6, hours=23), "manual")
    (tmp_path / "rcj-manual.dump").touch()
    expired = {
        file(now - timedelta(hours=1), "live"),
        file(now - timedelta(hours=48), "hourly"),
        file(now - timedelta(days=7), "manual"),
        file(now - timedelta(hours=1)),
        file(now - timedelta(days=30)),
        file(datetime(2026, 12, 19, tzinfo=UTC)),
        file(datetime(2025, 12, 31, tzinfo=UTC)),
    }
    assert set(backup_nightly.expired(tmp_path.iterdir(), now)) == expired


@pytest.fixture
def postgres_dump(monkeypatch, settings, tmp_path_factory, db):
    database = {"NAME": "test_db", "PASSWORD": "test_password", "OPTIONS": {"sslmode": "require"}}
    connection = Mock(vendor="postgresql", settings_dict=database, client=DatabaseClient)
    monkeypatch.setattr(backup_nightly, "connection", connection)
    monkeypatch.delenv("BACKUP_S3_BUCKET", raising=False)
    settings.MEDIA_ROOT = tmp_path_factory.mktemp("media")
    return Mock()


@pytest.mark.parametrize("requested", [False, True])
def test_between_hour_dumps_follow_the_tournament_window(
    tmp_path, postgres_dump, monkeypatch, requested
):
    monkeypatch.setattr(backup_nightly, "tournament_requested", lambda now: requested)
    monkeypatch.setattr(backup_nightly, "dump", lambda path: path.write_bytes(b"dump"))
    out = StringIO()
    call_command("backup_nightly", "--live", directory=tmp_path, stdout=out)
    assert len(list(tmp_path.glob("rcj-live-*.dump"))) == int(requested)
    assert BackupRun.objects.filter(kind="live", status="ok").count() == int(requested)
    assert len(list(tmp_path.glob("rcj-live-*.media"))) == int(requested)
    # Cron mails any output: skipped and successful runs print nothing by default.
    assert out.getvalue() == ""
    if requested:
        call_command("backup_nightly", "--live", directory=tmp_path, stdout=out, verbosity=2)
        assert out.getvalue().startswith("Saved ")


def test_failed_dump_leaves_previous_files_intact(tmp_path, postgres_dump, monkeypatch):
    previous = tmp_path / "rcj-hourly-20250315T030000.000000Z.dump"
    previous.write_bytes(b"backup")

    def fail(*args, stdout, **kwargs):
        stdout.write(b"incomplete")
        raise subprocess.CalledProcessError(1, "pg_dump", stderr=b"server version mismatch\n")

    monkeypatch.setattr(backup_nightly.subprocess, "run", fail)
    with pytest.raises(CommandError, match="pg_dump"):
        call_command("backup_nightly", directory=tmp_path)
    assert list(tmp_path.iterdir()) == [previous]
    run = BackupRun.objects.get()
    assert run.status == "failed" and run.error.endswith("server version mismatch")


def test_a_manual_run_fills_the_row_the_page_created(tmp_path, postgres_dump, monkeypatch):
    monkeypatch.setattr(backup_nightly, "dump", lambda path: path.write_bytes(b"dump"))
    run = BackupRun.objects.create(kind="manual")
    call_command("backup_nightly", run=run.pk, directory=tmp_path)
    run.refresh_from_db()
    (path,) = tmp_path.glob("rcj-manual-*.dump")
    assert (run.status, run.file_name, run.size) == ("ok", path.name, 4)
    with pytest.raises(CommandError, match="no running manual backup"):
        call_command("backup_nightly", run=run.pk, directory=tmp_path)


def test_a_run_rotating_beside_another_one_still_succeeds(tmp_path, postgres_dump, monkeypatch):
    monkeypatch.setattr(backup_nightly, "dump", lambda path: path.write_bytes(b"dump"))
    old = tmp_path / "rcj-live-20250315T030000.000000Z.dump"
    old.write_bytes(b"old")
    (tmp_path / "rcj-live-20250315T030000.000000Z.media/badges").mkdir(parents=True)
    expired, stale_media = backup_nightly.expired, backup_nightly.stale_media

    def removed_first(found, remove):  # the other run removes each file just before this one
        for path in found:
            remove(path)
            yield path

    monkeypatch.setattr(
        backup_nightly, "expired", lambda *a: removed_first(expired(*a), Path.unlink)
    )
    monkeypatch.setattr(
        backup_nightly, "stale_media", lambda *a: removed_first(stale_media(*a), shutil.rmtree)
    )
    call_command("backup_nightly", directory=tmp_path)
    assert BackupRun.objects.get().status == "ok"
    assert sorted(p.suffix for p in tmp_path.iterdir()) == [".dump", ".media"]


@pytest.mark.sweep
def test_pg_dump_warnings_still_reach_cron_mail(tmp_path, monkeypatch, capsys):
    def warn(args, *, check, env, stdout, stderr):
        stdout.write(b"dump")
        return subprocess.CompletedProcess(args, 0, stderr=b"pg_dump: warning: x\n")

    monkeypatch.setattr(backup_nightly.subprocess, "run", warn)
    backup_nightly.dump(tmp_path / "rcj-daily-20270301T020000.000000Z.dump")
    assert capsys.readouterr().err == "pg_dump: warning: x\n"


def test_offsite_failure_preserves_private_local_dump(tmp_path, postgres_dump, monkeypatch):
    def write(args, *, check, env, stdout, stderr):
        assert check and args[-1] == "test_db"
        assert env["PGPASSWORD"] == "test_password" and "test_password" not in args
        assert env["PGSSLMODE"] == "require"
        stdout.write(b"dump")
        return subprocess.CompletedProcess(args, 0, stderr=b"")

    monkeypatch.setattr(backup_nightly.subprocess, "run", write)
    monkeypatch.setenv("BACKUP_S3_BUCKET", "backups")
    monkeypatch.setenv("BACKUP_S3_ENDPOINT", "https://s3.example.test")
    monkeypatch.setitem(sys.modules, "boto3", postgres_dump)
    store = postgres_dump.client.return_value
    store.upload_file.side_effect = OSError("offline")
    with pytest.raises(OSError, match="offline"):
        call_command("backup_nightly", directory=tmp_path)
    (path,) = tmp_path.glob("rcj-daily-*.dump")
    assert path.read_bytes() == b"dump"
    assert path.stat().st_mode & 0o077 == 0
    postgres_dump.client.assert_called_once_with("s3", endpoint_url="https://s3.example.test")
    store.upload_file.assert_called_once_with(str(path), "backups", path.name)
    run = BackupRun.objects.get()
    assert (run.status, run.file_name, run.uploaded) == ("failed", path.name, False)
    assert run.error.startswith(f"Saved {path.name}, but the upload to backups failed.")


def test_a_media_snapshot_shares_unchanged_files_with_the_one_before(tmp_path):
    media = tmp_path / "media"
    (media / "badges/1").mkdir(parents=True)
    (media / "badges/1/kept.png").write_bytes(b"kept")
    (media / "changed.png").write_bytes(b"old")
    first = tmp_path / "rcj-daily-20270301T020000.000000Z.media"
    backup_nightly.snapshot_media(media, first)
    (media / "changed.png").write_bytes(b"newer")
    (media / "badges/1/added.png").write_bytes(b"added")
    second = tmp_path / "rcj-daily-20270302T020000.000000Z.media"
    backup_nightly.snapshot_media(media, second)

    kept = (first / "badges/1/kept.png").stat()
    assert (second / "badges/1/kept.png").stat().st_ino == kept.st_ino
    # Snapshots link to each other only: writing to an upload never changes one.
    assert (media / "badges/1/kept.png").stat().st_nlink == 1
    assert (first / "changed.png").read_bytes() == b"old"
    assert (second / "changed.png").read_bytes() == b"newer"
    assert (second / "badges/1/added.png").read_bytes() == b"added"
    assert not (first / "badges/1/added.png").exists()


def test_a_media_snapshot_copies_what_a_backup_beside_it_rotated_away(tmp_path, monkeypatch):
    media = tmp_path / "media"
    media.mkdir()
    (media / "kept.png").write_bytes(b"kept")
    first = tmp_path / "rcj-live-20270301T100000.000000Z.media"
    backup_nightly.snapshot_media(media, first)
    unchanged = backup_nightly._unchanged

    def rotated_after_the_check(old, stat):
        found = unchanged(old, stat)
        shutil.rmtree(first)  # the other run's rotation, between the check and the link
        return found

    monkeypatch.setattr(backup_nightly, "_unchanged", rotated_after_the_check)
    second = tmp_path / "rcj-manual-20270301T110000.000000Z.media"
    backup_nightly.snapshot_media(media, second)
    assert (second / "kept.png").read_bytes() == b"kept"


def test_a_media_snapshot_expires_with_its_dump(tmp_path, postgres_dump, monkeypatch, settings):
    (Path(settings.MEDIA_ROOT) / "kept.png").write_bytes(b"kept")
    old = "rcj-hourly-20250315T030000.000000Z"
    (tmp_path / f"{old}.dump").write_bytes(b"old")
    backup_nightly.snapshot_media(Path(settings.MEDIA_ROOT), tmp_path / f"{old}.media")
    (tmp_path / "rcj-live-20250316T030000.000000Z.media.partial").mkdir()  # a crashed run
    monkeypatch.setattr(backup_nightly, "dump", lambda path: path.write_bytes(b"dump"))

    call_command("backup_nightly", directory=tmp_path)

    (dump,) = tmp_path.glob("rcj-daily-*.dump")
    assert sorted(path.name for path in tmp_path.iterdir()) == [dump.name, f"{dump.stem}.media"]
    assert (tmp_path / f"{dump.stem}.media/kept.png").read_bytes() == b"kept"


@pytest.mark.sweep
def test_a_missing_media_directory_fails_after_the_dump(
    tmp_path, postgres_dump, monkeypatch, settings
):
    settings.MEDIA_ROOT = tmp_path / "missing"
    backups = tmp_path / "backups"
    backups.mkdir()
    monkeypatch.setattr(backup_nightly, "dump", lambda path: path.write_bytes(b"dump"))
    with pytest.raises(CommandError, match="missing media directory"):
        call_command("backup_nightly", directory=backups)
    assert [path.suffix for path in backups.iterdir()] == [".dump"]


@pytest.mark.sweep
def test_a_failed_media_snapshot_still_rotates_old_dumps(
    tmp_path, postgres_dump, monkeypatch, settings
):
    settings.MEDIA_ROOT = tmp_path / "missing"
    backups = tmp_path / "backups"
    backups.mkdir()
    old = "rcj-live-20250315T030000.000000Z"
    (backups / f"{old}.dump").write_bytes(b"old")
    (backups / f"{old}.media").mkdir()
    monkeypatch.setattr(backup_nightly, "dump", lambda path: path.write_bytes(b"dump"))
    with pytest.raises(CommandError, match="missing media directory"):
        call_command("backup_nightly", directory=backups)
    (dump,) = backups.iterdir()
    assert dump.name.startswith("rcj-daily-") and dump.suffix == ".dump"


def test_a_failed_media_snapshot_still_uploads_the_dump(
    tmp_path, postgres_dump, monkeypatch, settings
):
    settings.MEDIA_ROOT = tmp_path / "missing"
    monkeypatch.setenv("BACKUP_S3_BUCKET", "bucket")
    uploaded = []
    monkeypatch.setattr(backup_nightly, "upload", lambda path, bucket: uploaded.append(path))
    monkeypatch.setattr(backup_nightly, "dump", lambda path: path.write_bytes(b"dump"))
    with pytest.raises(CommandError, match="missing media directory"):
        call_command("backup_nightly", directory=tmp_path / "backups")
    assert [path.suffix for path in uploaded] == [".dump"]


def test_a_media_folder_that_cannot_be_read_fails_the_snapshot(tmp_path, monkeypatch):
    media = tmp_path / "media"
    (media / "badges").mkdir(parents=True)
    real = os.scandir

    def scandir(path):
        if isinstance(path, str | os.PathLike) and Path(path).name == "badges":
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    target = tmp_path / "rcj-daily-20270301T020000.000000Z.media"
    with pytest.raises(PermissionError):
        backup_nightly.snapshot_media(media, target)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["media"]


@pytest.fixture
def copy_backups(tmp_path):
    """Run the host job with a local stand-in for rclone, even on CI without rclone."""
    for folder in ("dumps", "uploads"):
        (tmp_path / folder).mkdir()
    rclone = tmp_path / "rclone"
    rclone.write_text(
        """#!/bin/sh
case "$1" in
    listremotes)
        echo 'private:'
        if [ "$*" != "listremotes --type crypt --exact" ]; then echo 'plain:'; fi ;;
    lsf) echo "$RECENT" ;;
    copy|sync)
        echo "$@"
        if [ "$1" = "$FAIL" ]; then exit 7; fi ;;
    *) exit 2 ;;
esac
"""
    )
    rclone.chmod(0o700)

    def run(remote="private", recent="rcj-live-20270303T150000.000000Z.dump", fail=""):
        return subprocess.run(
            [settings.BASE_DIR / "scripts/copy-backups.sh", "dumps", "uploads", remote],
            cwd=tmp_path,
            env={"PATH": f"{tmp_path}:{os.defpath}", "RECENT": recent, "FAIL": fail},
            text=True,
            capture_output=True,
        )

    return run


@pytest.mark.sweep
def test_offsite_media_uses_same_crypt_remote_and_separate_history(copy_backups):
    result = copy_backups()
    assert result.returncode == 0, result.stderr
    dumps, media = result.stdout.splitlines()
    assert dumps.startswith("copy dumps private: ")
    assert "--immutable" in dumps and "--max-age 1h" in dumps
    assert re.fullmatch(
        r"sync uploads private:media --backup-dir private:media-versions/\d{8}T\d{6}Z", media
    )


@pytest.mark.sweep
@pytest.mark.parametrize("kind", ["daily", "hourly", "live", "manual"])
def test_offsite_copies_every_kind_of_dump(copy_backups, kind):
    name = f"rcj-{kind}-20270303T150000.000000Z.dump"
    result = copy_backups(recent=name)
    assert result.returncode == 0, result.stderr
    # rclone's filter: one brace group of kinds, then a glob; check the dump falls inside it.
    pattern = re.search(r"--include /(\S+)", result.stdout.splitlines()[0])[1]
    prefix, kinds, rest = re.fullmatch(r"(.*)\{(.*)\}(.*)", pattern).groups()
    assert any(fnmatch.fnmatchcase(name, prefix + k + rest) for k in kinds.split(","))


@pytest.mark.sweep
def test_offsite_rejects_plain_remote_before_either_transfer(copy_backups):
    result = copy_backups(remote="plain")
    assert result.returncode == 1
    assert not result.stdout


@pytest.mark.sweep
def test_offsite_skips_media_without_recent_dumps(copy_backups):
    result = copy_backups(recent="")
    assert result.returncode == 0
    assert not result.stdout


@pytest.mark.sweep
def test_missing_media_reports_failure_after_copying_dumps(copy_backups, tmp_path):
    (tmp_path / "uploads").rename(tmp_path / "unmounted")
    result = copy_backups()
    assert result.returncode != 0 and result.stderr
    assert result.stdout.startswith("copy dumps private: ")
    assert "sync" not in result.stdout


@pytest.mark.sweep
@pytest.mark.parametrize("fail", ["copy", "sync"])
def test_offsite_transfer_failure_reaches_cron(copy_backups, fail):
    result = copy_backups(fail=fail)
    assert result.returncode == 7
    assert result.stdout.splitlines()[-1].startswith(f"{fail} ")
