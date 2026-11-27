"""The one scheduling warning number, "Minimum rest before match" (30, ST-03): a team's gap and a
match placed close to now."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from soccer.models import ScheduleTemplate
from soccer.schedule import warnings as registry
from soccer.schedule.changes import ScheduleChangeError, change_schedule
from soccer.tests.schedule_changes_helpers import change
from soccer.tests.scheduling_helpers import at, open_field, pending_match, scheduled_match, slot_25

pytestmark = pytest.mark.django_db
MIN = datetime.timedelta(minutes=1)


def _setup(stage, monkeypatch, *, now_offset=-10):
    """A pending match, an open field, and "now" fixed ``now_offset`` minutes before 10:00."""
    tournament = stage.league.tournament
    slot_25(tournament)
    field = open_field(tournament, start=datetime.time(8), end=datetime.time(20))
    now = at(tournament, 10) + now_offset * MIN
    monkeypatch.setattr(timezone, "now", lambda: now)
    return tournament, field, pending_match(stage), now


def test_defaults_for_a_new_tournament():
    field = ScheduleTemplate._meta.get_field
    assert field("rest_threshold_minutes").default == 30
    assert "short_notice_minutes" not in {f.name for f in ScheduleTemplate._meta.get_fields()}
    assert field("transition_minutes").default == 15


def test_a_match_moved_to_start_in_10_minutes_warns(stage, monkeypatch):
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


def test_a_match_moved_to_start_in_two_hours_does_not_warn(stage, monkeypatch):
    _t, field, match, now = _setup(stage, monkeypatch, now_offset=0)
    change_schedule([change(match, field, now + 120 * MIN)])
    match.refresh_from_db()
    assert match.scheduled_start == now + 120 * MIN


def test_one_setting_drives_both_the_team_gap_and_the_close_to_now_warning(stage, monkeypatch):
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


def test_the_settings_form_has_one_field_with_the_decided_label_and_help(host_client, tournament):
    html = host_client.get(
        reverse("tournament:schedule_settings", kwargs={"slug": tournament.slug})
    ).content.decode()
    assert 'name="rest_threshold_minutes"' in html and "short_notice_minutes" not in html
    assert "Minimum rest before match" in html
    assert "Short-notice warning" not in html and "Rest between a team" not in html
    assert "Schedule automatically keeps to it" in html
    assert "0 turns the warnings off." in html


def test_the_rest_warning_uses_the_threshold_and_the_new_name(stage, monkeypatch):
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


def test_no_old_minimum_rest_wording_remains():
    for kind in registry.REGISTRY.values():
        for text in (kind.name, kind.sentence, kind.detail, kind.collision, kind.unplaced):
            assert "minimum rest" not in text.lower()


def test_the_help_text_renders_on_the_schedule_settings(host_client, stage):
    url = reverse("tournament:schedule_settings", kwargs={"slug": stage.league.tournament.slug})
    html = host_client.get(url).content.decode()
    assert "Minimum rest before match" in html
    assert "Rest between a team" not in html and "Short-notice warning" not in html
