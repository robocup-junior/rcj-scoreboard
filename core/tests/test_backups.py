"""The backup page's rules: health, stuck runs and "Back up now". The command is in
test_backup_nightly."""

import time
import types
from datetime import UTC, datetime, timedelta

import django_ratelimit.core
import pytest
from auditlog.models import LogEntry
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from core.backups import launch
from core.backups.health import Health, backup_health
from core.backups.launch import close_stuck_runs, start_manual_backup
from core.backups.models import BackupRun

NOW = datetime(2027, 3, 5, 10, 40, tzinfo=UTC)
START = reverse("core:backup_start")


def ago(**kwargs):
    return NOW - timedelta(**kwargs)


@pytest.mark.parametrize(
    ("last_good", "in_window", "problems"),
    [
        ({"daily": ago(hours=25)}, False, 0),
        ({"daily": ago(hours=27), "hourly": ago(minutes=40)}, False, 1),
        ({"daily": ago(hours=8), "hourly": ago(minutes=40), "live": ago(minutes=5)}, True, 0),
        # The hourly run takes the :00 slot that the five-minute run skips.
        ({"daily": ago(hours=8), "hourly": ago(minutes=12), "live": ago(minutes=16)}, True, 0),
        # The daily run stands in for the 02:00 hourly one.
        ({"daily": ago(minutes=10)}, True, 0),
        ({"daily": ago(hours=8), "hourly": ago(minutes=40), "live": ago(minutes=16)}, True, 1),
        ({"daily": ago(hours=8), "hourly": ago(hours=3), "live": ago(minutes=5)}, True, 1),
        # A manual backup is not the schedule keeping up.
        ({"daily": ago(hours=27), "manual": ago(minutes=1)}, True, 3),
    ],
)
def test_health_follows_the_schedule(last_good, in_window, problems):
    health = backup_health(last_good, any_run=True, in_window=in_window, now=NOW)
    assert len(health.problems) == problems
    assert health.level == ("danger" if problems else "ok")


@pytest.mark.sweep
def test_a_fresh_install_is_amber_not_red():
    assert backup_health({}, any_run=False, in_window=True, now=NOW).level == "warn"
    assert backup_health({}, any_run=True, in_window=False, now=NOW).level == "danger"


@pytest.mark.django_db
@pytest.mark.parametrize(("minutes", "status"), [(59, "running"), (61, "failed")])
def test_a_run_without_a_result_after_an_hour_failed(minutes, status):
    now = timezone.now()
    run = BackupRun.objects.create(kind="live", started_at=now - timedelta(minutes=minutes))
    close_stuck_runs(now)
    run.refresh_from_db()
    assert run.status == status


def test_back_up_now_starts_one_manual_run_at_a_time(admin_client, admin_user):
    BackupRun.objects.create(kind="live")  # a scheduled run does not block it
    admin_client.post(START)
    admin_client.post(START)
    (run,) = BackupRun.objects.filter(kind="manual")
    assert (run.status, run.started_by) == ("running", admin_user)
    entry = LogEntry.objects.get_for_object(run).get()
    assert (entry.action, entry.actor) == (LogEntry.Action.CREATE, admin_user)


@pytest.fixture
def _one_ratelimit_window(monkeypatch):
    cache.clear()
    frozen = time.time()
    monkeypatch.setattr(django_ratelimit.core, "time", types.SimpleNamespace(time=lambda: frozen))
    yield
    cache.clear()


@pytest.mark.usefixtures("_one_ratelimit_window")
def test_back_up_now_is_limited_to_four_an_hour(admin_client):
    for _ in range(4):
        admin_client.post(START)
        BackupRun.objects.get(status="running").finish()
    admin_client.post(START)
    assert BackupRun.objects.count() == 4


def test_a_run_that_cannot_start_is_failed_not_left_running(
    admin_user, monkeypatch, django_capture_on_commit_callbacks
):
    def refuse(*args, **kwargs):
        raise OSError("no such file")

    monkeypatch.setattr(launch.subprocess, "Popen", refuse)
    with django_capture_on_commit_callbacks(execute=True):
        run = start_manual_backup(admin_user)
    run.refresh_from_db()
    assert run.status == "failed" and "no such file" in run.error


@pytest.mark.parametrize(
    ("health", "shown"),
    [(Health("warn", ("No backup has run yet.",)), False), (Health("danger", ("Late.",)), True)],
)
def test_home_tells_a_site_admin_when_backups_fall_behind(admin_client, monkeypatch, health, shown):
    monkeypatch.setattr("core.views.tournament.current_health", lambda now: health)
    response = admin_client.get("/", HTTP_REFERER="http://testserver/")
    assert ("data-backup-problems" in response.content.decode()) is shown
