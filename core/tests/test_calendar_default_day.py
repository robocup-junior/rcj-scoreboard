"""The calendar opens on one day (#553): today during the tournament, else its first day; a day
in the address still wins."""

import datetime as dt
import zoneinfo

import pytest
from django.urls import reverse
from django.utils import timezone

from tests.helpers import picked

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _today(tournament):
    return timezone.localdate(timezone=zoneinfo.ZoneInfo(tournament.timezone))


def test_the_calendar_opens_on_today_or_the_first_day(host_client, tournament):
    url = reverse("tournament:calendar", kwargs={"slug": tournament.slug})

    def shown_day(query=""):
        """The day the Day drop-down shows chosen."""
        html = host_client.get(url + query).content.decode()
        return picked(html, "day")

    # Running since yesterday: today; starting in 10 days: its first day.
    for starts_in, expected_offset in ((-1, 1), (10, 0)):
        start = _today(tournament) + dt.timedelta(days=starts_in)
        tournament.start_date, tournament.end_date = start, start + dt.timedelta(days=2)
        tournament.save()
        assert shown_day() == (start + dt.timedelta(days=expected_offset)).isoformat()
        assert shown_day("?day=tour") == "tour"
        third = (start + dt.timedelta(days=2)).isoformat()
        assert shown_day(f"?day={third}") == third
