"""The server's site tasks (``core.site_tasks.server``): backups late or never run, a disk almost
full. The backup schedule's own rules are in test_backups."""

import shutil
from datetime import timedelta

import pytest
from django.utils import timezone

from core.backups.models import BackupRun
from core.management.commands import backup_nightly
from core.site_tasks import server
from tests.helpers import get_home, site_rules

pytestmark = pytest.mark.django_db


def _rules(disk_limit=10):
    return site_rules(disk_full=disk_limit)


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
    page = get_home(admin_client)
    assert ('data-site-task="backups_late"' in page.content.decode()) is shown


@pytest.mark.usefixtures("_plenty_of_disk")
@pytest.mark.parametrize(
    ("test_copy", "keys", "after_a_failure"),
    [(False, ["backups_never"], ["backups_never"]), (True, [], ["backups_late"])],
)
def test_no_backup_ever_counts_only_on_the_real_server(settings, test_copy, keys, after_a_failure):
    settings.MAIL_TEST_MODE = test_copy
    assert _keys() == keys
    # A failed run is no backup; a test copy says only what it always said: none is recent.
    BackupRun.objects.create(kind="daily", status="error", started_at=timezone.now())
    assert _keys() == after_a_failure
    _daily(hours=1)
    assert _keys() == []


@pytest.mark.usefixtures("_plenty_of_disk")
def test_backups_switched_off_build_no_item(settings, monkeypatch):
    settings.MAIL_TEST_MODE = False
    _daily(hours=27)
    assert server.tasks(timezone.now(), site_rules("backups_late")) == []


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


def test_a_disk_this_process_cannot_see_keeps_its_acknowledgement(monkeypatch, tmp_path):
    """The scheduler's container may not mount the backup directory the web pages see."""
    from core.models import TodoDismissal
    from core.site_tasks import lapse_solved

    missing = tmp_path / "backups"
    monkeypatch.setattr(backup_nightly, "DIRECTORY", missing)
    TodoDismissal.objects.create(key=f"disk_full:{missing}")
    assert lapse_solved(timezone.now()) == 0


def test_an_acknowledged_late_backup_shows_again_after_a_day_or_when_it_recurs():
    from core.models import TodoDismissal
    from core.site_tasks import lapse_solved, site_tasks

    def acknowledge():
        TodoDismissal.objects.create(key="backups_late")

    def acked(now):
        return next(t.acked for t in site_tasks(now) if t.step == "backups_late")

    _daily(hours=49)
    acknowledge()
    now = timezone.now()
    assert lapse_solved(now + timedelta(hours=23)) == 0 and acked(now + timedelta(hours=23))
    assert lapse_solved(now + timedelta(hours=25)) == 1 and not acked(now + timedelta(hours=25))

    acknowledge()
    _daily(hours=1)  # recovered
    assert lapse_solved(timezone.now()) == 1
    assert not acked(now + timedelta(days=3))  # and late again
