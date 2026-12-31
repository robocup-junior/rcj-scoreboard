"""The server's site tasks (``core.site_tasks.server``): backups late or never run, a disk almost
full. The backup schedule's own rules are in test_backups."""

import shutil
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.backups.models import BackupRun
from core.management.commands import backup_nightly
from core.site_tasks import server
from core.site_tasks.limits import SiteKind, SiteRules

pytestmark = pytest.mark.django_db


def _rules(disk_limit=10):
    kinds = {kind.name: kind for kind in server.KINDS}
    kinds["disk_full"] = SiteKind("disk_full", "", limit=disk_limit)
    return SiteRules(kinds)


def _keys(**kwargs):
    return [item.key for item in server.tasks(timezone.now(), _rules(**kwargs))]


@pytest.fixture
def _plenty_of_disk(monkeypatch):
    monkeypatch.setattr(shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(100, 0, 100))


def _daily(**ago):
    BackupRun.objects.create(
        kind="daily", status="ok", started_at=timezone.now() - timedelta(**ago)
    )


@pytest.mark.usefixtures("_plenty_of_disk")
@pytest.mark.parametrize(("hours", "shown"), [(25, False), (27, True)])
def test_a_daily_backup_missed_shows_on_the_start_page(admin_client, hours, shown):
    # Replaces the start page's own backup line.
    _daily(hours=hours)
    page = admin_client.get(reverse("core:home"), HTTP_REFERER="http://testserver/")
    assert ('data-site-task="backups_late"' in page.content.decode()) is shown


@pytest.mark.usefixtures("_plenty_of_disk")
@pytest.mark.parametrize(("test_copy", "keys"), [(False, ["backups_never"]), (True, [])])
def test_no_backup_ever_counts_only_on_the_real_server(settings, test_copy, keys):
    settings.MAIL_TEST_MODE = test_copy
    assert _keys() == keys
    _daily(hours=1)
    assert _keys() == []


@pytest.mark.usefixtures("_plenty_of_disk")
def test_backups_switched_off_build_no_item(settings, monkeypatch):
    settings.MAIL_TEST_MODE = False
    _daily(hours=27)
    rules = _rules()
    del rules.kinds["backups_late"]
    assert server.tasks(timezone.now(), rules) == []


@pytest.mark.parametrize(
    ("free", "limit", "shown"), [(9, 10, True), (10, 10, False), (15, 20, True)]
)
def test_a_disk_almost_full_shows_once_per_disk(
    settings, monkeypatch, tmp_path, free, limit, shown
):
    _daily(hours=1)
    settings.MEDIA_ROOT = tmp_path
    monkeypatch.setattr(backup_nightly, "DIRECTORY", tmp_path / "backups")
    (tmp_path / "backups").mkdir()  # the same disk as the uploads: one item
    monkeypatch.setattr(
        shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(100, 100 - free, free)
    )
    assert _keys(disk_limit=limit) == ([f"disk_full:{tmp_path}"] if shown else [])


def test_a_missing_backup_directory_is_skipped(settings, monkeypatch, tmp_path):
    _daily(hours=1)
    settings.MEDIA_ROOT = tmp_path
    monkeypatch.setattr(backup_nightly, "DIRECTORY", tmp_path / "missing")
    monkeypatch.setattr(shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(100, 99, 1))
    assert _keys() == [f"disk_full:{tmp_path}"]
