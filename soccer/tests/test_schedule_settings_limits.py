"""The schedule settings form: the limits a host can run into when saving it."""

import datetime

import pytest

from soccer.models import ScheduleTemplate
from tests.facets import scenario
from tests.helpers import url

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
    address = url("schedule_settings", tournament)
    return client.post(address, data)


@pytest.mark.parametrize("n, saved", [(0, True), (5, True), (6, False)])
def facet_at_most_five_referees_per_match(host_client, tournament, n, saved):
    before = tournament.schedule_template.referees_per_match
    response = _post(host_client, tournament, referees_per_match=n, referees_per_match_max="")
    stored = ScheduleTemplate.objects.get(tournament=tournament).referees_per_match
    if saved:
        assert response.status_code == 302 and stored == n
    else:
        assert response.status_code == 400 and stored == before
        assert "Ensure this value is less than or equal to 5." in response.content.decode()


@pytest.mark.parametrize("half_time, saved", [(0, True), (-1, False)])
def facet_half_time_can_be_zero_but_not_negative(host_client, tournament, half_time, saved):
    response = _post(host_client, tournament, default_half_time_duration_minutes=half_time)
    stored = ScheduleTemplate.objects.get(tournament=tournament).default_half_time_duration
    if saved:
        assert response.status_code == 302 and stored == datetime.timedelta(0)
    else:
        assert response.status_code == 400 and stored == datetime.timedelta(minutes=5)
        assert "Ensure this value is greater than or equal to 0." in response.content.decode()


test_schedule_settings_limits = scenario("host_client")
