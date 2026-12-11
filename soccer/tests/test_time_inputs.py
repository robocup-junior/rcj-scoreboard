"""Typed times take any minute, e.g. 9:22 (FE-055); only calendar drags snap to 5 minutes."""

import re

import pytest
from django.urls import reverse

from interviews.schedule_views import ScheduleForm
from soccer.schedule.forms import MatchScheduleForm
from soccer.tests.schedule_changes_helpers import data, url
from soccer.tests.scheduling_helpers import at, open_field, pending_match

pytestmark = pytest.mark.django_db


def _time_inputs(html, attr):
    """The ``<input>`` tags carrying ``attr`` (an id or data hook)."""
    return re.findall(rf"<input[^>]*{attr}[^>]*>", html)


def test_the_match_form_takes_any_minute(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = pending_match(stage)
    form = MatchScheduleForm(
        {
            "version": match.version,
            "scheduled_start": f"{tournament.start_date}T09:22",
            "field": field.pk,
        },
        match=match,
    )
    assert form.is_valid(), form.errors
    assert form.cleaned_data["scheduled_start"] == at(tournament, 9, 22)
    # The browser's own picker would refuse 9:22 with a 5-minute step.
    assert "step=" not in str(form["scheduled_start"])


def test_a_typed_9_22_is_saved_from_the_match_page(host_client, stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = pending_match(stage)
    payload = {
        **data(match, field),
        "scheduled_start": f"{tournament.start_date}T09:22",
        # Off the league's slot grid: a warning the host confirms, never a refusal.
        "confirm_blocked": "1",
        "confirm_kinds": "off_grid",
    }
    response = host_client.post(url(match), payload)
    assert response.status_code == 302, response.content.decode()
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 22)
    assert match.field_id == field.pk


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
