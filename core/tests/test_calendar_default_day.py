"""The calendar opens on one day (#553): today during the tournament, else its first day; a day
in the address still wins."""

import datetime as dt
import re
import zoneinfo

import pytest
from django.urls import reverse
from django.utils import timezone

pytestmark = pytest.mark.django_db


def _today(tournament):
    return timezone.localdate(timezone=zoneinfo.ZoneInfo(tournament.timezone))


@pytest.mark.parametrize(
    ("starts_in", "expected_offset"),
    [(-1, 1), (10, 0)],  # running since yesterday: today; starting in 10 days: its first day
    ids=["today_inside", "today_outside"],
)
def test_the_calendar_opens_on_today_or_the_first_day(
    host_client, tournament, starts_in, expected_offset
):
    start = _today(tournament) + dt.timedelta(days=starts_in)
    tournament.start_date, tournament.end_date = start, start + dt.timedelta(days=2)
    tournament.save()
    url = reverse("tournament:calendar", kwargs={"slug": tournament.slug})

    def shown_day(query=""):
        """The day the Day drop-down shows chosen."""
        html = host_client.get(url + query).content.decode()
        return re.search(
            r'<option value="([^"]+)" selected>',
            html.split("data-day-select")[1].split("</select>")[0],
        ).group(1)

    assert shown_day() == (start + dt.timedelta(days=expected_offset)).isoformat()
    assert shown_day("?day=tour") == "tour"
    third = (start + dt.timedelta(days=2)).isoformat()
    assert shown_day(f"?day={third}") == third
