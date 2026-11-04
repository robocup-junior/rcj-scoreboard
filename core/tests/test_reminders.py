"""The reminders pages: the host's editor, the team's own list, the minimum (S16, S26)."""

import datetime as dt

import pytest
from django.urls import reverse

from core import reminders
from core.models import NotificationSettings
from core.notifications.views import plan_from_post
from core.tests.factories import TeamFactory
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


# -- the pages --------------------------------------------------------------------------------


def _url(name, tournament, **kw):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kw})


@pytest.fixture
def team(league):
    return TeamFactory(league=league, name="Home FC")


def _conf(tournament, **plan_):
    conf = NotificationSettings.objects.create(tournament=tournament, reminder_plan=plan_)
    return conf


def test_the_host_saves_several_reminders_and_a_minimum(host_client, tournament):
    response = host_client.post(
        _url("notification_reminders", tournament),
        {
            "offsets_match__value": ["20", "10"],
            "offsets_match__unit": ["minutes", "minutes"],
            "offsets_shift__value": ["12"],
            "offsets_shift__unit": ["minutes"],
            "minimum_match__value": ["5"],
            "minimum_match__unit": ["minutes"],
        },
    )
    assert response.status_code == 302
    conf = NotificationSettings.objects.get(tournament=tournament)
    assert conf.reminder_plan["offsets"]["match"] == [20, 10]
    assert conf.reminder_plan["offsets"]["briefing"] == []
    assert conf.reminder_plan["minimum"] == {"match": [5]}
    assert not conf.enabled  # saving reminders never switches notifications on


def test_a_bad_row_saves_nothing(host_client, tournament):
    _conf(tournament, offsets={"match": [15]})
    host_client.post(
        _url("notification_reminders", tournament),
        {"offsets_match__value": ["soon"], "offsets_match__unit": ["minutes"]},
    )
    conf = NotificationSettings.objects.get(tournament=tournament)
    assert conf.reminder_plan == {"offsets": {"match": [15]}}


def test_back_to_the_defaults(host_client, tournament):
    host_client.post(_url("notification_reminders", tournament), {"action": "defaults"})
    conf = NotificationSettings.objects.get(tournament=tournament)
    assert conf.reminder_plan["offsets"]["match"] == [15, 10, 5]


def test_the_reset_button_names_the_saved_reminders_and_the_suggested_ones(host_client, tournament):
    _conf(
        tournament,
        offsets={"match": [30, 20], "shift": [60], "briefing": []},
        minimum={"match": [5]},
        once={"7": ["2026-05-01T10:00:00+00:00"]},
    )
    html = host_client.get(_url("notification_settings", tournament)).content.decode()
    assert "<strong>Replaces:</strong>" in html
    assert "Team match: 30 minutes, 20 minutes before" in html
    assert "Referee briefing: none before" in html
    assert "least a team may be sent: Team match 5 minutes" in html
    assert "1 fixed time for one-off events" in html
    # With: the suggestions (S16 defaults).
    assert "Team match: 15 minutes, 10 minutes, 5 minutes before" in html
    assert "Referee briefing: 1 day, 6 hours, 15 minutes before" in html


def test_the_reset_button_says_so_when_nothing_is_saved_yet(host_client, tournament):
    html = host_client.get(_url("notification_settings", tournament)).content.decode()
    assert "nothing is saved yet, so only what you have typed" in html


def test_only_a_host_saves_reminders(client_for, tournament):
    assert_access(
        client_for,
        _url("notification_reminders", tournament),
        method="post",
        anon=404,
        viewer=403,
        scorer=403,
    )


def test_the_settings_page_shows_the_suggested_reminders_until_saved(host_client, tournament):
    response = host_client.get(_url("notification_settings", tournament))
    html = response.content.decode()
    assert "Referee briefing" in html and "Team match" in html and "Referee shift" in html
    assert "Nothing is saved yet" in html
    blocks = {b["kind"]: b["offsets"] for b in response.context["reminder_blocks"]}
    assert [r["value"] for r in blocks["match"]] == [15, 10, 5]
    assert [(r["value"], r["unit"]) for r in blocks["briefing"]] == [
        (1, "days"),
        (6, "hours"),
        (15, "minutes"),
    ]
    assert [(r["value"], r["unit"]) for r in blocks["shift"]] == [(12, "minutes")]
    assert not NotificationSettings.objects.filter(tournament=tournament).exists()


def test_one_off_events_are_listed_for_fixed_times(host_client, tournament):
    from core.models import TeamEvent

    TeamEvent.objects.create(
        tournament=tournament,
        name="Closing ceremony",
        kind="ceremony",
        starts_at=dt.datetime(2030, 3, 15, 16, tzinfo=dt.UTC),
        ends_at=dt.datetime(2030, 3, 15, 16, 30, tzinfo=dt.UTC),
    )
    response = host_client.get(_url("notification_settings", tournament))
    assert [e["event"].name for e in response.context["reminder_events"]] == ["Closing ceremony"]


def _team_url(tournament, team):
    return _url("team_reminders", tournament, abbrev=team.league.abbrev, pk=team.pk)


def test_a_team_page_saves_the_teams_own_list(host_client, tournament, team):
    response = host_client.post(
        _team_url(tournament, team),
        {"own__value": ["30", "2"], "own__unit": ["minutes", "minutes"]},
    )
    assert response.status_code == 302
    team.refresh_from_db()
    assert team.reminder_minutes == [30, 2]
    host_client.post(_team_url(tournament, team), {"action": "default"})
    team.refresh_from_db()
    assert team.reminder_minutes is None


def test_a_team_cannot_go_below_the_minimum(host_client, tournament, team):
    _conf(tournament, offsets={"match": [15]}, minimum={"match": [5]})
    host_client.post(_team_url(tournament, team), {"own__value": ["30"], "own__unit": ["minutes"]})
    team.refresh_from_db()
    assert team.reminder_minutes is None
    host_client.post(
        _team_url(tournament, team),
        {"own__value": ["30", "5"], "own__unit": ["minutes", "minutes"]},
    )
    team.refresh_from_db()
    assert team.reminder_minutes == [30, 5]


def test_the_team_page_has_the_form_with_the_tournaments_list(host_client, tournament, team):
    _conf(tournament, offsets={"match": [15, 10, 5]}, minimum={"match": [5]})
    response = host_client.get(_url("team_edit", tournament, abbrev=team.league.abbrev, pk=team.pk))
    assert b"Match reminders" in response.content
    assert [r["value"] for r in response.context["reminder_rows"]] == [15, 10, 5]
    assert response.context["reminder_floor"] == ["5 minutes"]


def test_the_plan_from_post_is_what_the_planner_reads(tournament):
    from django.http import QueryDict

    post = QueryDict("offsets_shift__value=12&offsets_shift__unit=minutes")
    saved = plan_from_post(post, tournament)
    conf = _conf(tournament, **saved)
    assert reminders.host_offsets(conf, "shift") == [12]


def test_saving_keeps_one_off_times_of_events_the_editor_did_not_list(host_client, tournament):
    # V5-3: the editor lists 40 events; the 41st and later keep their stored times.
    from core.models import TeamEvent

    events = [
        TeamEvent.objects.create(
            tournament=tournament,
            name=f"Event {i}",
            kind="ceremony",
            starts_at=dt.datetime(2030, 3, 15, 10, i, tzinfo=dt.UTC),
            ends_at=dt.datetime(2030, 3, 15, 11, i, tzinfo=dt.UTC),
        )
        for i in range(45)
    ]
    hidden, listed = events[44], events[0]
    stored = ["2030-03-15T09:00:00+00:00"]
    _conf(tournament, offsets={}, once={str(hidden.pk): stored, str(listed.pk): stored})
    host_client.post(
        _url("notification_reminders", tournament),
        {f"once_{listed.pk}": ["2030-03-15T08:30"]},
    )
    plan = NotificationSettings.objects.get(tournament=tournament).reminder_plan
    assert plan["once"][str(hidden.pk)] == stored
    assert plan["once"][str(listed.pk)] != stored
