"""Tests for ScheduleTemplate model and auto-creation signal (#19)."""

import datetime

import pytest
from django.db import IntegrityError

from core.tests.factories import TournamentFactory
from soccer.models import (
    _DEFAULT_BREAK,
    _DEFAULT_MATCH_DURATION,
    ScheduleTemplate,
)


@pytest.mark.django_db
class TestScheduleTemplateAutoCreate:
    def test_tournament_creation_auto_creates_template(self):
        t = TournamentFactory()
        tmpl = t.schedule_template
        assert tmpl.default_match_duration == datetime.timedelta(minutes=25)
        assert tmpl.break_between_matches == datetime.timedelta(minutes=5)
        assert tmpl.autoplace_enabled is True

    def test_defaults_match_module_constants(self):
        t = TournamentFactory()
        tmpl = t.schedule_template
        assert tmpl.default_match_duration == _DEFAULT_MATCH_DURATION
        assert tmpl.break_between_matches == _DEFAULT_BREAK

    def test_resaving_tournament_does_not_create_second_template(self):
        t = TournamentFactory()
        t.name = f"{t.name} (renamed)"
        t.save()
        assert ScheduleTemplate.objects.filter(tournament=t).count() == 1

    def test_onetoone_uniqueness(self):
        t = TournamentFactory()
        with pytest.raises(IntegrityError):
            ScheduleTemplate.objects.create(tournament=t)

    def test_cascade_delete(self):
        t = TournamentFactory()
        tmpl_pk = t.schedule_template.pk
        t.delete()
        assert not ScheduleTemplate.objects.filter(pk=tmpl_pk).exists()


@pytest.mark.django_db
class TestScheduleTemplateFactory:
    def test_factory_returns_existing_template(self):
        from soccer.tests.factories import ScheduleTemplateFactory

        t = TournamentFactory()
        existing_pk = t.schedule_template.pk
        tmpl = ScheduleTemplateFactory(tournament=t)
        assert tmpl.pk == existing_pk
        assert ScheduleTemplate.objects.filter(tournament=t).count() == 1
