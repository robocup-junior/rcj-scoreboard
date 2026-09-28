import datetime

import pytest
from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from core.models import Tournament
from soccer.models import ScheduleTemplate
from soccer.models.schedule import _ensure_schedule_template
from soccer.tests.factories import ScheduleTemplateFactory

pytestmark = pytest.mark.django_db


def test_tournament_gets_a_default_template(tournament):
    template = tournament.schedule_template
    assert template.default_match_duration == datetime.timedelta(minutes=25)
    assert template.default_period_duration == datetime.timedelta(minutes=10)
    assert template.default_half_time_duration == datetime.timedelta(minutes=5)
    assert template.break_between_matches == datetime.timedelta(minutes=5)
    assert template.autoplace_enabled is True
    assert ScheduleTemplateFactory(tournament=tournament).pk == template.pk
    with pytest.raises(IntegrityError):
        ScheduleTemplate.objects.create(tournament=tournament)


def test_resaving_tournament_keeps_edited_template(tournament):
    template = tournament.schedule_template
    template.autoplace_enabled = False
    template.default_match_duration = datetime.timedelta(minutes=10)
    template.default_period_duration = datetime.timedelta(minutes=5)
    template.default_half_time_duration = datetime.timedelta(0)
    template.save()
    tournament.name += " (renamed)"
    tournament.save()
    template.refresh_from_db()
    assert template.autoplace_enabled is False
    assert template.default_match_duration == datetime.timedelta(minutes=10)
    assert template.default_period_duration == datetime.timedelta(minutes=5)
    assert template.default_half_time_duration == datetime.timedelta(0)


def test_raw_save_does_not_create_template(tournament):
    tournament.schedule_template.delete()
    _ensure_schedule_template(sender=Tournament, instance=tournament, created=True, raw=True)
    assert not ScheduleTemplate.objects.filter(tournament=tournament).exists()


def test_template_deleted_with_tournament(tournament):
    pk = tournament.schedule_template.pk
    tournament.delete()
    assert not ScheduleTemplate.objects.filter(pk=pk).exists()


@pytest.mark.parametrize(
    "field, seconds, valid",
    [
        ("default_match_duration", 0, False),
        ("default_match_duration", -300, False),
        ("default_period_duration", 0, False),
        ("default_period_duration", 660, False),  # 2 * 11 min + 5 min > 25 min slot
        ("default_half_time_duration", -1, False),
        ("default_half_time_duration", 0, True),
        ("break_between_matches", -1, False),
        ("break_between_matches", 0, True),
    ],
)
def test_template_duration_validation(tournament, field, seconds, valid):
    template = tournament.schedule_template
    setattr(template, field, datetime.timedelta(seconds=seconds))
    if valid:
        template.full_clean()
        return
    with pytest.raises(ValidationError):
        template.full_clean()
    # The DB constraint backs up paths that skip full_clean.
    with pytest.raises(IntegrityError):
        ScheduleTemplate.objects.filter(pk=template.pk).update(**{field: getattr(template, field)})


def test_template_edits_are_audited(tournament):
    template = tournament.schedule_template
    template.autoplace_enabled = False
    template.save()
    updates = [
        e for e in LogEntry.objects.get_for_object(template) if e.action == LogEntry.Action.UPDATE
    ]
    assert len(updates) == 1
    assert "autoplace_enabled" in updates[0].changes_dict
