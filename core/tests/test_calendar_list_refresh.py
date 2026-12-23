"""The refreshed list follows the current placement, including tray transitions."""

import pytest
from django.urls import reverse

from soccer.tests.scheduling_helpers import at, open_field, scheduled_match

pytestmark = pytest.mark.django_db


@pytest.mark.sweep  # every line it runs is covered by the other tests of the file's area
def test_refreshed_rows_move_between_fields_and_the_tray(host_client, tournament, stage):
    first = open_field(tournament, name="Old field")
    second = open_field(tournament, name="New field")
    match = scheduled_match(stage, field=first)
    url = reverse("tournament:calendar_data", kwargs={"slug": tournament.slug})

    def markup():
        response = host_client.get(url)
        assert response.status_code == 200
        return response.json()["list_html"]

    before = markup()
    assert "09:00-09:25" in before and "Old field" in before
    match.scheduled_start = at(tournament, 11)
    match.field = second
    match.save()
    moved = markup()
    assert "11:00-11:25" in moved and "New field" in moved
    assert "09:00-09:25" not in moved and "Old field" not in moved
    match.scheduled_start = None
    match.field = None
    match.save()
    assert f'data-item="match:{match.pk}"' not in markup()
    match.scheduled_start = at(tournament, 10)
    match.field = first
    match.save()
    placed = markup()
    assert f'data-item="match:{match.pk}"' in placed and "10:00-10:25" in placed
