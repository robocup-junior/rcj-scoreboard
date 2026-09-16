"""Tests for ScheduleTemplate model and auto-creation signal (#19)."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from core.models import Tournament
from core.tests.factories import TournamentFactory
from soccer.models import (
    ScheduleTemplate,
)
from soccer.models.schedule import _ensure_schedule_template


@pytest.mark.django_db
class TestScheduleTemplateAutoCreate:
    def test_tournament_creation_auto_creates_template(self):
        t = TournamentFactory()
        tmpl = t.schedule_template
        assert tmpl.default_match_duration == datetime.timedelta(minutes=25)
        assert tmpl.break_between_matches == datetime.timedelta(minutes=5)
        assert tmpl.autoplace_enabled is True

    def test_resaving_tournament_preserves_edited_template_settings(self):
        """The ``created`` guard must skip the insert on Tournament
        re-saves so edited template values (autoplace toggled off,
        overridden durations) survive unrelated Tournament updates.
        Stronger than a count-based test: a naive ``get_or_create`` on
        every save would pass the count assertion but still clobber
        edited values via the ``defaults`` branch."""
        t = TournamentFactory()
        tmpl = t.schedule_template
        tmpl.autoplace_enabled = False
        tmpl.default_match_duration = datetime.timedelta(minutes=10)
        tmpl.save()

        t.name = f"{t.name} (renamed)"
        t.save()

        tmpl.refresh_from_db()
        assert tmpl.autoplace_enabled is False
        assert tmpl.default_match_duration == datetime.timedelta(minutes=10)

    def test_onetoone_uniqueness(self):
        t = TournamentFactory()
        with pytest.raises(IntegrityError):
            ScheduleTemplate.objects.create(tournament=t)

    def test_cascade_delete(self):
        t = TournamentFactory()
        tmpl_pk = t.schedule_template.pk
        t.delete()
        assert not ScheduleTemplate.objects.filter(pk=tmpl_pk).exists()

    def test_raw_signal_does_not_create_template(self):
        """``loaddata`` fires ``post_save`` with ``raw=True``; the
        receiver must skip so a fixture can carry its own
        ``ScheduleTemplate`` without tripping the OneToOne constraint
        and without being clobbered by default values.
        """
        t = TournamentFactory()
        t.schedule_template.delete()
        assert not ScheduleTemplate.objects.filter(tournament=t).exists()

        # Simulate the signal the way Django's fixture deserializer does.
        _ensure_schedule_template(sender=Tournament, instance=t, created=True, raw=True)
        assert not ScheduleTemplate.objects.filter(tournament=t).exists()


@pytest.mark.django_db
class TestScheduleTemplateValidation:
    """Reject nonsense values that would otherwise quietly corrupt
    the generated schedule grid downstream of #26."""

    def test_rejects_zero_match_duration(self):
        t = TournamentFactory()
        tmpl = t.schedule_template
        tmpl.default_match_duration = datetime.timedelta(0)
        with pytest.raises(ValidationError):
            tmpl.full_clean()

    def test_rejects_negative_match_duration(self):
        t = TournamentFactory()
        tmpl = t.schedule_template
        tmpl.default_match_duration = datetime.timedelta(minutes=-5)
        with pytest.raises(ValidationError):
            tmpl.full_clean()

    def test_rejects_negative_break(self):
        t = TournamentFactory()
        tmpl = t.schedule_template
        tmpl.break_between_matches = datetime.timedelta(seconds=-1)
        with pytest.raises(ValidationError):
            tmpl.full_clean()

    def test_allows_zero_break(self):
        """Back-to-back matches are a legitimate tournament layout."""
        t = TournamentFactory()
        tmpl = t.schedule_template
        tmpl.break_between_matches = datetime.timedelta(0)
        tmpl.full_clean()  # must not raise

    def test_db_constraint_blocks_direct_save_of_negative_match_duration(self):
        """MinValueValidator only guards full_clean; the DB-level
        CheckConstraint is the true safety net against direct ORM
        writes that skip validation (``save()`` without full_clean,
        ``QuerySet.update``, ``bulk_create``)."""
        t = TournamentFactory()
        tmpl = t.schedule_template
        tmpl.default_match_duration = datetime.timedelta(minutes=-5)
        with pytest.raises(IntegrityError):
            tmpl.save()

    def test_db_constraint_blocks_queryset_update_with_negative_break(self):
        t = TournamentFactory()
        with pytest.raises(IntegrityError):
            ScheduleTemplate.objects.filter(pk=t.schedule_template.pk).update(
                break_between_matches=datetime.timedelta(seconds=-1),
            )


@pytest.mark.django_db
class TestScheduleTemplateAuditlog:
    """auditlog registration keeps a trail of host edits so operators
    can answer 'why did generated schedules change?' after the fact."""

    def test_updating_template_produces_update_entry(self):
        t = TournamentFactory()
        tmpl = t.schedule_template
        tmpl.autoplace_enabled = False
        tmpl.save()
        entries = LogEntry.objects.get_for_object(tmpl)
        updates = [e for e in entries if e.action == LogEntry.Action.UPDATE]
        assert len(updates) == 1
        assert "autoplace_enabled" in updates[0].changes_dict


@pytest.mark.django_db
class TestScheduleTemplateFactory:
    def test_factory_returns_existing_template(self):
        from soccer.tests.factories import ScheduleTemplateFactory

        t = TournamentFactory()
        existing_pk = t.schedule_template.pk
        tmpl = ScheduleTemplateFactory(tournament=t)
        assert tmpl.pk == existing_pk
        assert ScheduleTemplate.objects.filter(tournament=t).count() == 1
