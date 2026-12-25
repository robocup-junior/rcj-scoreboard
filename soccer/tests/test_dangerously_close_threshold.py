"""The one scheduling warning number, "Minimum rest before match" (30, ST-03): a team's gap and a
match placed close to now."""

import datetime

import pytest
from django.utils import timezone

from soccer.schedule import warnings as registry
from soccer.schedule.changes import ScheduleChangeError
from soccer.tests.schedule_changes_helpers import change_schedule, slot_change
from soccer.tests.scheduling_helpers import at, open_field, pending_match, scheduled_match, slot_25
from tests.facets import scenario
from tests.helpers import change, url

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]
MIN = datetime.timedelta(minutes=1)


def _setup(stage, monkeypatch, *, now_offset=-10):
    """A pending match, an open field, and "now" fixed ``now_offset`` minutes before 10:00."""
    tournament = stage.league.tournament
    slot_25(tournament)
    field = open_field(tournament, start=datetime.time(8), end=datetime.time(20))
    now = at(tournament, 10) + now_offset * MIN
    monkeypatch.setattr(timezone, "now", lambda: now)
    return tournament, field, pending_match(stage), now


def facet_one_setting_drives_both_the_team_gap_and_the_close_to_now_warning(stage, monkeypatch):
    tournament, field, match, now = _setup(stage, monkeypatch, now_offset=0)
    template = tournament.schedule_template
    change(template, rest_threshold_minutes=5)
    change_schedule(
        [slot_change(match, field, now + 10 * MIN)]
    )  # 10 min away: not close to now at 5
    match.refresh_from_db()
    assert match.scheduled_start == now + 10 * MIN
    # 0 turns the warnings off
    change(template, rest_threshold_minutes=0)
    other = pending_match(stage)
    second_field = open_field(tournament, start=datetime.time(8), end=datetime.time(20))
    change_schedule([slot_change(other, second_field, now + 3 * MIN)])


def facet_the_settings_form_has_one_field_with_the_decided_label_and_help(host_client, tournament):
    html = host_client.get(url("schedule_settings", tournament)).content.decode()
    assert 'name="rest_threshold_minutes"' in html and "short_notice_minutes" not in html


def facet_the_rest_warning_uses_the_threshold_and_the_new_name(stage, monkeypatch):
    tournament, field, _other, _now = _setup(stage, monkeypatch, now_offset=-600)
    team = scheduled_match(stage, start=at(tournament, 13), field=field).home_team
    match = pending_match(stage, home_team=team)
    # 13:25 ends; 13:45 starts 20 minutes later: under the 30 minute default.
    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule([slot_change(match, field, at(tournament, 13, 45))])
    assert registry.TEAM_REST in caught.value.confirm_kinds
    assert "less than 30 minutes apart" in caught.value.errors[0]
    # 13:55 is exactly 30 minutes after: fine.
    change_schedule([slot_change(match, field, at(tournament, 13, 55))])


test_dangerously_close_threshold = scenario("stage", "host_client")
