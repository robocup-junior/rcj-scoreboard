import threading
import time
from io import StringIO
from unittest.mock import patch

import pytest
from auditlog.models import LogEntry
from django.core.management import call_command
from django.db import connection, transaction

from core.models import Tournament
from core.tests.factories import TournamentFactory
from soccer.management.commands import audit_schedule_templates as audit_command
from soccer.models import ScheduleTemplate

pytestmark = pytest.mark.django_db


def _orphans(n):
    tournaments = TournamentFactory.create_batch(n)
    ScheduleTemplate.objects.filter(tournament__in=tournaments).delete()
    return tournaments


def _audit(*args):
    out = StringIO()
    call_command("audit_schedule_templates", *args, stdout=out)
    return out.getvalue()


def test_report_lists_orphans_archived_too_and_truncates_long_lists(monkeypatch):
    TournamentFactory.create_batch(2)
    assert "No orphans" in _audit()
    _live, archived = _orphans(2)
    archived.is_archived = True
    archived.save()
    assert "Found 2 tournament(s)" in _audit(), "a plain report still lists archived orphans"
    monkeypatch.setattr(audit_command, "_PREVIEW", 2)
    _orphans(1)
    output = _audit()
    assert "Found 3 tournament(s)" in output
    assert "showing first 2" in output


@pytest.mark.sweep
def test_repair_creates_missing_templates_only_and_skips_archived_unless_forced():
    healthy = TournamentFactory()
    healthy_pk = healthy.schedule_template.pk
    [archived] = _orphans(1)
    archived.is_archived = True
    archived.save()
    output = _audit("--repair")
    assert "Skipped 1 archived tournament(s)" in output and archived.slug in output
    assert not ScheduleTemplate.objects.filter(tournament=archived).exists()

    [live] = _orphans(1)
    output = _audit("--repair")
    assert "Attempted 1 insert(s); 1 tournament(s) now have a template." in output
    assert "Skipped 1 archived tournament(s)" in output
    assert not ScheduleTemplate.objects.filter(tournament=archived).exists()
    assert ScheduleTemplate.objects.get(tournament=healthy).pk == healthy_pk
    template = ScheduleTemplate.objects.get(tournament=live)
    [entry] = LogEntry.objects.get_for_object(template).filter(action=LogEntry.Action.CREATE)
    assert entry.additional_data["tournament_id"] == live.pk
    assert entry.additional_data["source"] == "cli"

    output = _audit("--repair", "--force")
    assert "Skipped" not in output
    assert ScheduleTemplate.objects.filter(tournament=archived).exists()


def test_repair_tolerates_concurrent_insert_race():
    [orphan] = _orphans(1)
    real_bulk_create = ScheduleTemplate.objects.bulk_create

    def racing_bulk_create(objs, *args, **kwargs):
        ScheduleTemplate.objects.create(tournament=orphan)
        return real_bulk_create(objs, *args, **kwargs)

    with patch.object(ScheduleTemplate.objects, "bulk_create", side_effect=racing_bulk_create):
        _audit("--repair")
    assert ScheduleTemplate.objects.filter(tournament=orphan).count() == 1
    template = ScheduleTemplate.objects.get(tournament=orphan)
    creates = LogEntry.objects.get_for_object(template).filter(action=LogEntry.Action.CREATE)
    assert creates.count() == 1  # the racing save logged it; the repair must not again


@pytest.mark.skipif(connection.vendor != "postgresql", reason="needs PostgreSQL row locks")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("force", [False, True])
def test_repair_rechecks_archive_after_waiting_for_the_tournament_lock(force):
    [orphan] = _orphans(1)
    state = {}
    done = threading.Event()

    def repair():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                state["pid"] = cursor.fetchone()[0]
            state["output"] = _audit("--repair", *(["--force"] if force else []))
        except Exception as exc:
            state["error"] = exc
        finally:
            done.set()
            connection.close()

    thread = threading.Thread(target=repair, daemon=True)
    blocked = False
    with transaction.atomic():
        locked = Tournament.objects.select_for_update().get(pk=orphan.pk)
        locked.is_archived = True
        locked.save(update_fields=["is_archived", "updated_at"])
        thread.start()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not done.is_set():
            if (pid := state.get("pid")) is not None:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT count(*) FROM pg_locks WHERE pid = %s AND NOT granted", [pid]
                    )
                    blocked = bool(cursor.fetchone()[0])
                if blocked:
                    break
            time.sleep(0.05)
    thread.join(timeout=30)

    assert not thread.is_alive(), "The repair command did not finish"
    assert "error" not in state, state
    assert blocked, "The repair did not wait for the archive transaction"
    orphan.refresh_from_db()
    assert orphan.is_archived
    assert ScheduleTemplate.objects.filter(tournament=orphan).exists() is force
    if not force:
        assert "Skipped 1 archived tournament(s)" in state["output"]
        assert orphan.slug in state["output"]
