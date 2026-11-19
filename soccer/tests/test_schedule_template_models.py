import datetime

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from soccer.models import ScheduleTemplate

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "field, seconds, valid",
    [
        ("default_match_duration", 0, False),
        ("default_match_duration", -300, False),
        ("default_period_duration", 0, False),
        ("default_period_duration", 1200, False),  # 2 * 20 min + 5 min > 40 min slot
        ("default_half_time_duration", -1, False),
        ("default_half_time_duration", 0, True),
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
