"""The one scheduling warning number, "Minimum rest before match" (30, ST-03): a team's gap and a
match placed close to now."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from soccer.schedule import warnings as registry
from soccer.schedule.changes import ScheduleChangeError
from soccer.tests.calendar_moves_helpers import run_variants
from soccer.tests.schedule_changes_helpers import change, change_schedule
from soccer.tests.scheduling_helpers import at, open_field, pending_match, scheduled_match, slot_25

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


def _a_match_moved_to_start_in_10_minutes_warns(stage, monkeypatch):
    tournament, field, match, now = _setup(stage, monkeypatch, now_offset=0)
    assert tournament.schedule_template.rest_threshold_minutes == 30
    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule([change(match, field, now + 10 * MIN)])
    err = caught.value
    assert err.needs_confirm and err.level == registry.AMBER
    assert registry.SHORT_NOTICE in err.confirm_kinds
    assert "less than 30 minutes from now" in err.errors[0]
    match.refresh_from_db()
    assert match.scheduled_start is None
    # "Place it anyway": the confirmation saves it and is logged.
    change_schedule([change(match, field, now + 10 * MIN)], confirmed_kinds={registry.SHORT_NOTICE})
    match.refresh_from_db()
    assert match.scheduled_start == now + 10 * MIN


def _a_match_moved_to_start_in_two_hours_does_not_warn(stage, monkeypatch):
    _t, field, match, now = _setup(stage, monkeypatch, now_offset=0)
    change_schedule([change(match, field, now + 120 * MIN)])
    match.refresh_from_db()
    assert match.scheduled_start == now + 120 * MIN


def _one_setting_drives_both_the_team_gap_and_the_close_to_now_warning(stage, monkeypatch):
    tournament, field, match, now = _setup(stage, monkeypatch, now_offset=0)
    template = tournament.schedule_template
    template.rest_threshold_minutes = 5
    template.save(update_fields=["rest_threshold_minutes"])
    change_schedule([change(match, field, now + 10 * MIN)])  # 10 min away: not close to now at 5
    template.rest_threshold_minutes = 0  # 0 turns the warnings off
    template.save(update_fields=["rest_threshold_minutes"])
    other = pending_match(stage)
    second_field = open_field(tournament, start=datetime.time(8), end=datetime.time(20))
    change_schedule([change(other, second_field, now + 3 * MIN)])


def _the_settings_form_has_one_field_with_the_decided_label_and_help(host_client, tournament):
    html = host_client.get(
        reverse("tournament:schedule_settings", kwargs={"slug": tournament.slug})
    ).content.decode()
    assert 'name="rest_threshold_minutes"' in html and "short_notice_minutes" not in html
    assert "Minimum rest before match" in html
    assert "Short-notice warning" not in html and "Rest between a team" not in html
    assert "Schedule automatically keeps to it" in html
    assert "0 turns the warnings off." in html


def _the_rest_warning_uses_the_threshold_and_the_new_name(stage, monkeypatch):
    tournament, field, _other, _now = _setup(stage, monkeypatch, now_offset=-600)
    team = scheduled_match(stage, start=at(tournament, 13), field=field).home_team
    match = pending_match(stage, home_team=team)
    # 13:25 ends; 13:45 starts 20 minutes later: under the 30 minute default.
    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule([change(match, field, at(tournament, 13, 45))])
    assert registry.TEAM_REST in caught.value.confirm_kinds
    assert "dangerously close to its previous or next match" in caught.value.errors[0]
    assert "less than 30 minutes apart" in caught.value.errors[0]
    assert (
        registry.name(registry.TEAM_REST) == "Dangerously close to the team's previous/next match"
    )
    # 13:55 is exactly 30 minutes after: fine.
    change_schedule([change(match, field, at(tournament, 13, 55))])


def test_dangerously_close_threshold(stage, monkeypatch, host_client, tournament, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            _a_match_moved_to_start_in_10_minutes_warns,
            _a_match_moved_to_start_in_two_hours_does_not_warn,
            _one_setting_drives_both_the_team_gap_and_the_close_to_now_warning,
            _the_settings_form_has_one_field_with_the_decided_label_and_help,
            _the_rest_warning_uses_the_threshold_and_the_new_name,
        ],
        stage=stage,
        monkeypatch=monkeypatch,
        host_client=host_client,
        host=host,
        tournament=tournament,
    )
