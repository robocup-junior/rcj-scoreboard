"""Typed times take any minute, e.g. 9:22 (FE-055); only calendar drags snap to 5 minutes."""

import re

import pytest
from django.urls import reverse

from interviews.schedule_views import ScheduleForm

pytestmark = pytest.mark.django_db


def _time_inputs(html, attr):
    """The ``<input>`` tags carrying ``attr`` (an id or data hook)."""
    return re.findall(rf"<input[^>]*{attr}[^>]*>", html)


@pytest.mark.sweep
def test_calendar_item_times_take_any_minute(host_client, tournament):
    page = host_client.get(
        reverse("tournament:team_event_create", kwargs={"slug": tournament.slug})
    )
    assert page.status_code == 200
    html = page.content.decode()
    inputs = _time_inputs(html, "data-item-from") + _time_inputs(html, "data-item-to")
    assert len(inputs) == 2
    assert all("step=" not in tag for tag in inputs)


def test_the_interview_window_takes_any_minute(tournament):
    form = ScheduleForm(interviews=[], tournament=tournament)
    assert "step=" not in str(form["start"]) and "step=" not in str(form["end"])
    bound = ScheduleForm(
        {"interviews": [], "start": "09:22", "end": "11:07"}, interviews=[], tournament=tournament
    )
    bound.is_valid()
    assert "start" not in bound.errors and "end" not in bound.errors
