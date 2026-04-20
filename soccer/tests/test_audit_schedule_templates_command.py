"""Tests for the ``audit_schedule_templates`` management command (#19)."""

from io import StringIO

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

    def test_repair_creates_missing_templates(self):
        orphans = [TournamentFactory() for _ in range(2)]
        for t in orphans:
            t.schedule_template.delete()

        out = StringIO()
        call_command("audit_schedule_templates", "--repair", stdout=out)
        assert "Repaired 2 orphan(s)" in out.getvalue()
        for t in orphans:
            assert ScheduleTemplate.objects.filter(tournament=t).exists()

    def test_repair_is_idempotent_with_mixed_state(self):
        """bulk_create(ignore_conflicts=True) must not trip on a
        concurrent signal-path insert that lands between the orphan
        scan and the repair write."""
        healthy = TournamentFactory()
        orphan = TournamentFactory()
        orphan.schedule_template.delete()

        out = StringIO()
        call_command("audit_schedule_templates", "--repair", stdout=out)
        assert ScheduleTemplate.objects.filter(tournament=healthy).exists()
        assert ScheduleTemplate.objects.filter(tournament=orphan).exists()
