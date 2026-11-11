import threading
import time
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.db import connection, transaction

from core.models import Tournament
from core.tests.factories import TournamentFactory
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


@pytest.mark.parametrize("args", [()])
def test_reports_clean_when_no_orphans(args):
    TournamentFactory.create_batch(2)
    assert "No orphans" in _audit(*args)


def test_report_truncates_long_orphan_lists():
    _orphans(25)
    output = _audit()
    assert "Found 25 tournament(s)" in output
    assert "showing first 20" in output


def test_repair_creates_missing_templates_only():
    healthy = TournamentFactory()
    healthy_pk = healthy.schedule_template.pk
    orphans = _orphans(2)
    output = _audit("--repair")
    assert "Attempted 2 insert(s); 2 tournament(s) now have a template." in output
    assert ScheduleTemplate.objects.filter(tournament__in=orphans).count() == 2
    assert ScheduleTemplate.objects.get(tournament=healthy).pk == healthy_pk


def test_repair_tolerates_concurrent_insert_race():
    [orphan] = _orphans(1)
    real_bulk_create = ScheduleTemplate.objects.bulk_create

    def racing_bulk_create(objs, *args, **kwargs):
        ScheduleTemplate.objects.create(tournament=orphan)
        return real_bulk_create(objs, *args, **kwargs)

    with patch.object(ScheduleTemplate.objects, "bulk_create", side_effect=racing_bulk_create):
        _audit("--repair")
    assert ScheduleTemplate.objects.filter(tournament=orphan).count() == 1
    from auditlog.models import LogEntry

    template = ScheduleTemplate.objects.get(tournament=orphan)
    creates = LogEntry.objects.get_for_object(template).filter(action=LogEntry.Action.CREATE)
    assert creates.count() == 1  # the racing save logged it; the repair must not again


def test_repair_records_each_created_template_in_the_audit_log():
    from auditlog.models import LogEntry

    [orphan] = _orphans(1)
    _audit("--repair")
    template = ScheduleTemplate.objects.get(tournament=orphan)
    [entry] = LogEntry.objects.get_for_object(template).filter(action=LogEntry.Action.CREATE)
    assert entry.additional_data["tournament_id"] == orphan.pk
    assert entry.additional_data["source"] == "cli"


def _archived_orphan():
    live, archived = _orphans(2)
    archived.is_archived = True
    archived.save()
    return live, archived


def test_repair_skips_archived_tournaments_and_reports_them():
    live, archived = _archived_orphan()
    output = _audit("--repair")
    assert "Attempted 1 insert(s); 1 tournament(s) now have a template." in output
    assert "Skipped 1 archived tournament(s)" in output
    assert archived.slug in output
    assert ScheduleTemplate.objects.filter(tournament=live).exists()
    assert not ScheduleTemplate.objects.filter(tournament=archived).exists()


def test_repair_with_only_archived_orphans_writes_nothing():
    (archived,) = _orphans(1)
    archived.is_archived = True
    archived.save()
    output = _audit("--repair")
    assert not ScheduleTemplate.objects.filter(tournament=archived).exists()
    assert "Skipped 1 archived tournament(s)" in output


def test_repair_force_writes_to_archived_tournaments():
    _live, archived = _archived_orphan()
    output = _audit("--repair", "--force")
    assert "Skipped" not in output
    assert ScheduleTemplate.objects.filter(tournament=archived).exists()


def test_a_plain_report_still_lists_archived_orphans():
    _archived_orphan()
    assert "Found 2 tournament(s)" in _audit()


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
