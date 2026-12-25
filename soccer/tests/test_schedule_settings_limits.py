"""The schedule settings form: the limits a host can run into when saving it."""

import datetime

import pytest
from django.urls import reverse

from soccer.models import ScheduleTemplate
from soccer.tests.calendar_moves_helpers import run_variants

pytestmark = pytest.mark.django_db


def _post(client, tournament, **extra):
    data = {
        "default_match_duration_minutes": 40,
        "default_period_duration_minutes": 10,
        "default_half_time_duration_minutes": 5,
        "referees_per_match": 1,
        "rest_threshold_minutes": 30,
        "transition_minutes": 15,
        **extra,
    }
    url = reverse("tournament:schedule_settings", kwargs={"slug": tournament.slug})
    return client.post(url, data)


def _at_most_five_referees_per_match(host_client, tournament, n, saved):
    before = tournament.schedule_template.referees_per_match
    response = _post(host_client, tournament, referees_per_match=n, referees_per_match_max="")
    stored = ScheduleTemplate.objects.get(tournament=tournament).referees_per_match
    if saved:
        assert response.status_code == 302 and stored == n
    else:
        assert response.status_code == 400 and stored == before
        assert "Ensure this value is less than or equal to 5." in response.content.decode()


def _half_time_can_be_zero_but_not_negative(host_client, tournament, half_time, saved):
    response = _post(host_client, tournament, default_half_time_duration_minutes=half_time)
    stored = ScheduleTemplate.objects.get(tournament=tournament).default_half_time_duration
    if saved:
        assert response.status_code == 302 and stored == datetime.timedelta(0)
    else:
        assert response.status_code == 400 and stored == datetime.timedelta(minutes=5)
        assert "Ensure this value is greater than or equal to 0." in response.content.decode()


def test_schedule_settings_limits(host_client, tournament, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            (_at_most_five_referees_per_match, {"n": 0, "saved": True}),
            (_at_most_five_referees_per_match, {"n": 5, "saved": True}),
            (_at_most_five_referees_per_match, {"n": 6, "saved": False}),
            (_half_time_can_be_zero_but_not_negative, {"half_time": 0, "saved": True}),
            (_half_time_can_be_zero_but_not_negative, {"half_time": -1, "saved": False}),
        ],
        host_client=host_client,
        host=host,
        tournament=tournament,
    )
