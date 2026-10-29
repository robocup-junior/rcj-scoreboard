import datetime

import pytest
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


def test_raw_save_does_not_create_template(tournament):
    tournament.schedule_template.delete()
    _ensure_schedule_template(sender=Tournament, instance=tournament, created=True, raw=True)
    assert not ScheduleTemplate.objects.filter(tournament=tournament).exists()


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


@pytest.mark.parametrize("n, valid", [(0, True), (3, True), (4, True), (5, True), (6, False)])
def test_template_referees_per_match_cap_is_five(tournament, n, valid):
    template = tournament.schedule_template
    template.referees_per_match = n
    if valid:
        template.full_clean()
        template.save()
        return
    with pytest.raises(ValidationError):
        template.full_clean()
    with pytest.raises(IntegrityError):
        ScheduleTemplate.objects.filter(pk=template.pk).update(referees_per_match=n)
