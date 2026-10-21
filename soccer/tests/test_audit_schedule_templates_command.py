from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command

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


@pytest.mark.parametrize("args", [(), ("--repair",)])
def test_reports_clean_when_no_orphans(args):
    TournamentFactory.create_batch(2)
    assert "No orphans" in _audit(*args)


def test_report_only_lists_orphans_without_touching_them():
    [orphan] = _orphans(1)
    output = _audit()
    assert "Found 1 tournament(s)" in output
    assert "--repair" in output
    assert not ScheduleTemplate.objects.filter(tournament=orphan).exists()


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
