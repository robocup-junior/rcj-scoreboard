"""Tests for the ``audit_schedule_templates`` management command (#19)."""

from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command

from core.tests.factories import TournamentFactory
from soccer.models import ScheduleTemplate


@pytest.mark.django_db
class TestAuditScheduleTemplatesCommand:
    def test_reports_clean_when_no_orphans(self):
        TournamentFactory.create_batch(3)  # signal auto-creates templates
        out = StringIO()
        call_command("audit_schedule_templates", stdout=out)
        assert "No orphans" in out.getvalue()

    def test_reports_orphans_without_repair(self):
        t = TournamentFactory()
        t.schedule_template.delete()
        out = StringIO()
        call_command("audit_schedule_templates", stdout=out)
        output = out.getvalue()
        assert "Found 1 tournament(s)" in output
        assert "--repair" in output
        # Still orphaned — report-only.
        assert not ScheduleTemplate.objects.filter(tournament=t).exists()

    def test_report_preview_truncates_large_orphan_lists(self):
        """The report-only path must not flood logs with 10k pks."""
        orphans = [TournamentFactory() for _ in range(25)]
        for t in orphans:
            t.schedule_template.delete()

        out = StringIO()
        call_command("audit_schedule_templates", stdout=out)
        output = out.getvalue()
        assert "Found 25 tournament(s)" in output
        assert "showing first 20" in output

    def test_repair_creates_missing_templates(self):
        orphans = [TournamentFactory() for _ in range(2)]
        for t in orphans:
            t.schedule_template.delete()

        out = StringIO()
        call_command("audit_schedule_templates", "--repair", stdout=out)
        output = out.getvalue()
        assert "Attempted 2 insert(s)" in output
        assert "2 tournament(s) now have a template" in output
        for t in orphans:
            assert ScheduleTemplate.objects.filter(tournament=t).exists()

    def test_repair_leaves_healthy_rows_alone(self):
        """The healthy tournament's template is never part of the
        orphan scan and must remain intact. This is the happy-path
        mixed-state smoke: not a real concurrency test — see
        ``test_repair_tolerates_concurrent_insert_race`` for that."""
        healthy = TournamentFactory()
        orphan = TournamentFactory()
        orphan.schedule_template.delete()

        out = StringIO()
        call_command("audit_schedule_templates", "--repair", stdout=out)
        assert ScheduleTemplate.objects.filter(tournament=healthy).exists()
        assert ScheduleTemplate.objects.filter(tournament=orphan).exists()
        assert ScheduleTemplate.objects.count() == 2

    def test_repair_tolerates_concurrent_insert_race(self):
        """Simulate the race codex flagged: a signal-path insert lands
        for one of the orphans *after* the scan picked it up but
        *before* bulk_create runs. With ignore_conflicts=True the
        repair pass must not raise; without it the same setup would
        trip the OneToOne unique constraint."""
        orphan = TournamentFactory()
        orphan.schedule_template.delete()
        assert not ScheduleTemplate.objects.filter(tournament=orphan).exists()

        real_bulk_create = ScheduleTemplate.objects.bulk_create

        def racing_bulk_create(objs, *args, **kwargs):
            # Simulate a concurrent signal-path insert before the
            # command's bulk_create touches the table.
            ScheduleTemplate.objects.create(tournament=orphan)
            return real_bulk_create(objs, *args, **kwargs)

        out = StringIO()
        with patch.object(ScheduleTemplate.objects, "bulk_create", side_effect=racing_bulk_create):
            call_command("audit_schedule_templates", "--repair", stdout=out)

        # The race winner's row exists and is the only one.
        assert ScheduleTemplate.objects.filter(tournament=orphan).count() == 1
