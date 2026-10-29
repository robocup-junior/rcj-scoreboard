"""Suggested-formats panel on the league detail page and its Apply action."""

import datetime

import pytest
from django.urls import reverse

from core.models import League, Stage
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory, TeamFactory
from core.views.league import format_suggestion_inputs
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SoccerStageConfig,
)
from soccer.tests.factories import FieldAvailabilityFactory
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db

PANEL = b"Suggested formats"


def _detail_url(league):
    return reverse(
        "tournament:league_detail", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )


def _apply_url(league):
    return reverse(
        "tournament:stage_apply_suggestion",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )


def _teams(league, n):
    return [TeamFactory(league=league) for _ in range(n)]


def _messages(response):
    return [str(m) for m in response.context["messages"]]


# --- inputs --------------------------------------------------------------------


def test_inputs_without_fields_leave_the_fit_unknown(league):
    _teams(league, 3)
    inputs = format_suggestion_inputs(league)
    assert inputs == {
        "n_teams": 3,
        "n_fields": 0,
        "available_minutes": None,
        # The ScheduleTemplate default slot (buffer included).
        "slot_minutes": 40,
        "third_place_match": True,
    }


def test_inputs_sum_windows_of_fields_that_may_host_the_league(league):
    tournament = league.tournament
    other = LeagueFactory(tournament=tournament, abbrev="OTH")
    any_league = FieldFactory(tournament=tournament)
    this_league = FieldFactory(tournament=tournament)
    this_league.leagues.add(league, other)
    other_only = FieldFactory(tournament=tournament)
    other_only.leagues.add(other)
    FieldFactory(tournament=tournament)  # no windows: cannot host anything
    FieldAvailabilityFactory(field=any_league)  # 09:00-12:00
    next_day = tournament.start_date + datetime.timedelta(days=1)
    FieldAvailabilityFactory(field=any_league, date=next_day)  # same times, other day
    FieldAvailabilityFactory(
        field=this_league, starts_at=datetime.time(13, 0), ends_at=datetime.time(14, 30)
    )
    FieldAvailabilityFactory(field=other_only)
    FieldAvailabilityFactory(field=FieldFactory())  # another tournament

    inputs = format_suggestion_inputs(league)
    assert inputs["n_fields"] == 2
    assert inputs["available_minutes"] * inputs["n_fields"] == 180 + 180 + 90


def test_inputs_read_the_schedule_template_and_bronze_setting(league):
    template = league.tournament.schedule_template
    template.default_match_duration = datetime.timedelta(minutes=34, seconds=30)
    template.save()
    league.tournament.has_third_place_match = False
    league.tournament.save()
    inputs = format_suggestion_inputs(league)
    assert (inputs["slot_minutes"], inputs["third_place_match"]) == (35, False)


# --- panel ---------------------------------------------------------------------


@pytest.mark.parametrize(("role", "shown"), [("anon", False), ("scorer", False), ("host", True)])
def test_panel_is_host_only(client_for, public_tournament, league, role, shown):
    _teams(league, 6)
    body = client_for(role).get(_detail_url(league)).content
    assert (PANEL in body) is shown


@pytest.mark.parametrize(("teams", "shown"), [(0, False), (1, False), (2, True)])
def test_panel_needs_two_teams(host_client, league, teams, shown):
    _teams(league, teams)
    assert (PANEL in host_client.get(_detail_url(league)).content) is shown


def test_panel_hidden_once_the_league_has_stages(host_client, stage):
    _teams(stage.league, 6)
    response = host_client.get(_detail_url(stage.league))
    assert PANEL not in response.content
    assert "format_suggestions" not in response.context


def test_panel_is_soccer_only(host_client, league):
    league.league_type = League.Type.ONSTAGE
    league.save(update_fields=["league_type"])
    _teams(league, 6)
    response = host_client.get(_detail_url(league))
    assert PANEL not in response.content
    assert "format_suggestions" not in response.context


def test_panel_lists_suggestions_with_apply_forms(host_client, league):
    _teams(league, 8)
    field = FieldFactory(tournament=league.tournament)
    # 11 h: only groups + knockout fits (16 matches * 40 min).
    FieldAvailabilityFactory(field=field, ends_at=datetime.time(20, 0))
    response = host_client.get(_detail_url(league))
    keys = [s.key for s in response.context["format_suggestions"]]
    assert keys == ["groups2-se4", "rr1", "swiss4-se4"]
    body = response.content.decode()
    assert 'name="key" value="groups2-se4"' in body
    assert _apply_url(league) in body
    assert "11 h of pitch time on 1 field" in body
    assert "fits" in body and "too long" in body


def test_panel_says_fit_is_unknown_without_availability(host_client, league):
    _teams(league, 4)
    body = host_client.get(_detail_url(league)).content.decode()
    assert "add field availability to check the fit" in body
    assert "unknown" in body


# --- apply ---------------------------------------------------------------------


def test_apply_access(client_for, public_tournament, league):
    _teams(league, 4)
    assert_access(
        client_for,
        _apply_url(league),
        method="post",
        data={"key": "rr1"},
        anon="login",
        viewer=403,
        scorer=403,
    )
    assert not league.stages.exists()


def test_apply_hides_a_private_tournament(client_for, league):
    _teams(league, 4)
    assert_access(
        client_for, _apply_url(league), method="post", data={"key": "rr1"}, anon=404, viewer=403
    )


def test_apply_rejects_get(host_client, league):
    assert host_client.get(_apply_url(league)).status_code == 405


def test_apply_round_robin(host_client, league):
    _teams(league, 5)
    response = host_client.post(_apply_url(league), {"key": "rr1"}, follow=True)
    assert response.redirect_chain[-1][0] == _detail_url(league)
    [stage] = league.stages.all()
    assert (stage.name, stage.order, stage.league_app) == ("Round robin", 1, "soccer")
    assert (stage.stage_type, stage.status) == (STAGE_TYPE_ROUND_ROBIN, Stage.Status.DRAFT)
    config = stage.soccer_config
    assert (config.rr_legs, config.swiss_rounds, config.se_bracket_size) == (1, None, None)
    assert (config.takes_from_place, config.takes_to_place, config.seed_source_stage) == (
        1,
        None,
        None,
    )
    assert _messages(response) == [
        "Created Round robin. Next: add the teams to Round robin, then generate its fixtures."
    ]


def test_apply_groups_and_knockout_links_the_seeding(host_client, league):
    _teams(league, 11)
    response = host_client.post(_apply_url(league), {"key": "groups3-se4"}, follow=True)
    groups, finals = league.stages.order_by("order")
    assert [(s.name, s.order, s.stage_type) for s in (groups, finals)] == [
        ("Groups", 1, STAGE_TYPE_ROUND_ROBIN),
        ("Finals (top 4)", 2, STAGE_TYPE_SINGLE_ELIM),
    ]
    assert (groups.soccer_config.rr_legs, groups.soccer_config.takes_to_place) == (1, None)
    assert groups.soccer_config.seed_source_stage is None
    assert finals.soccer_config.se_bracket_size == 4
    assert finals.soccer_config.seed_source_stage == groups
    assert (finals.soccer_config.takes_from_place, finals.soccer_config.takes_to_place) == (1, 4)
    [message] = _messages(response)
    assert "give each one a group number from 1 to 3" in message


def test_apply_swiss_and_knockout(host_client, league):
    _teams(league, 16)
    host_client.post(_apply_url(league), {"key": "swiss5-se8"})
    swiss, finals = league.stages.order_by("order")
    assert (swiss.stage_type, swiss.soccer_config.swiss_rounds) == (STAGE_TYPE_SWISS, 5)
    assert swiss.soccer_config.takes_to_place is None
    assert (finals.name, finals.soccer_config.se_bracket_size) == ("Finals (top 8)", 8)
    assert finals.soccer_config.seed_source_stage == swiss
    assert (finals.soccer_config.takes_from_place, finals.soccer_config.takes_to_place) == (1, 8)


def test_apply_refused_when_the_league_has_stages(host_client, stage):
    _teams(stage.league, 6)
    response = host_client.post(_apply_url(stage.league), {"key": "rr1"}, follow=True)
    assert list(stage.league.stages.all()) == [stage]
    assert "already has stages" in _messages(response)[0]


@pytest.mark.parametrize("key", ["", "nope", "groups2-se4"])
def test_apply_refuses_a_key_that_is_not_currently_suggested(host_client, league, key):
    # 5 teams: groups are not suggested below 6.
    _teams(league, 5)
    response = host_client.post(_apply_url(league), {"key": key}, follow=True)
    assert response.redirect_chain[-1][0] == _detail_url(league)
    assert not league.stages.exists()
    assert "no longer suggested" in _messages(response)[0]


def test_apply_is_soccer_only(host_client, league):
    league.league_type = League.Type.ONSTAGE
    league.save(update_fields=["league_type"])
    _teams(league, 4)
    assert host_client.post(_apply_url(league), {"key": "rr1"}).status_code == 404
    assert not league.stages.exists()


def test_apply_refused_with_fewer_than_two_teams(host_client, league):
    _teams(league, 1)
    host_client.post(_apply_url(league), {"key": "rr1"})
    assert not league.stages.exists()


def test_apply_is_atomic(host_client, league, monkeypatch):
    _teams(league, 8)

    real_create = SoccerStageConfig.objects.create
    calls = []

    def create_then_fail(**kwargs):
        calls.append(kwargs)
        if len(calls) == 2:
            raise RuntimeError("config write failed")
        return real_create(**kwargs)

    monkeypatch.setattr(SoccerStageConfig.objects, "create", create_then_fail)
    host_client.raise_request_exception = True
    with pytest.raises(RuntimeError):
        host_client.post(_apply_url(league), {"key": "groups2-se4"})
    assert not Stage.objects.filter(league=league).exists()


def test_apply_ignores_stages_of_other_leagues(host_client, league):
    StageFactory(league=LeagueFactory(tournament=league.tournament, abbrev="OTH"))
    _teams(league, 3)
    host_client.post(_apply_url(league), {"key": "rr1"})
    assert league.stages.get().order == 1
