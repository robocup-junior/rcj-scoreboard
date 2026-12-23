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


def test_the_inputs(league):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    _teams(league, 3)
    # Without fields the fit is unknown; the slot is the ScheduleTemplate default (buffer included).
    assert format_suggestion_inputs(league) == {
        "n_teams": 3,
        "n_fields": 0,
        "available_minutes": None,
        "slot_minutes": 40,
    }
    # A slot is read from the schedule template, rounded to minutes.
    template = league.tournament.schedule_template
    template.default_match_duration = datetime.timedelta(minutes=34, seconds=30)
    template.save()
    assert format_suggestion_inputs(league)["slot_minutes"] == 35
    # The windows of the fields that may host the league are summed.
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


# --- panel ---------------------------------------------------------------------


def test_the_panel_follows_who_looks_how_many_teams_and_what_the_league_is(
    client_for, host_client, public_tournament, league
):
    """The panel is for the host, once a Soccer league has two teams and no stages yet; the
    Apply action refuses a league that has stages."""
    _teams(league, 1)
    assert PANEL not in host_client.get(_detail_url(league)).content, "one team"
    _teams(league, 1)
    assert PANEL in host_client.get(_detail_url(league)).content, "two teams"
    for role in ("anon", "referee"):
        assert PANEL not in client_for(role).get(_detail_url(league)).content, role
    _teams(league, 2)
    body = host_client.get(_detail_url(league)).content.decode()
    assert "add field Hours to check the fit" in body
    assert "unknown" in body
    _teams(league, 4)
    field = FieldFactory(tournament=league.tournament)
    # 11 h: only groups + knockout fits (16 matches * 40 min).
    FieldAvailabilityFactory(field=field, ends_at=datetime.time(20, 0))
    response = host_client.get(_detail_url(league))
    keys = [s.key for s in response.context["format_suggestions"]]
    assert keys == ["groups2-se4", "rr1", "swiss4-se4"]
    body = response.content.decode()
    assert 'name="key" value="groups2-se4"' in body
    assert _apply_url(league) in body
    assert "11 h of field time on 1 field" in body
    assert "fits" in body and "too long" in body
    # Soccer only, for the panel and for Apply.
    league.league_type = League.Type.ONSTAGE
    league.save(update_fields=["league_type"])
    response = host_client.get(_detail_url(league))
    assert PANEL not in response.content
    assert "format_suggestions" not in response.context
    assert host_client.post(_apply_url(league), {"key": "rr1"}).status_code == 404
    assert not league.stages.exists()
    league.league_type = League.Type.SOCCER
    league.save(update_fields=["league_type"])
    # Once the league has stages the panel is gone and Apply refuses.
    stage = StageFactory(league=league)
    response = host_client.get(_detail_url(league))
    assert PANEL not in response.content
    assert "format_suggestions" not in response.context
    response = host_client.post(_apply_url(league), {"key": "rr1"}, follow=True)
    assert list(league.stages.all()) == [stage]
    assert "already has stages" in _messages(response)[0]


# --- apply ---------------------------------------------------------------------


def test_apply_round_robin_and_what_it_refuses(host_client, league):
    # (``league`` has a stage of its own: another league's stages do not count.)
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    StageFactory(league=league)
    mine = LeagueFactory(tournament=league.tournament, abbrev="AAA")
    assert host_client.get(_apply_url(mine)).status_code == 405
    _teams(mine, 1)
    host_client.post(_apply_url(mine), {"key": "rr1"})
    assert not mine.stages.exists(), "fewer than two teams"
    _teams(mine, 4)
    for key in ("nope", "groups2-se4"):  # 5 teams: groups are not suggested below 6
        response = host_client.post(_apply_url(mine), {"key": key}, follow=True)
        assert response.redirect_chain[-1][0] == _detail_url(mine), key
        assert not mine.stages.exists(), key
        assert "no longer suggested" in _messages(response)[0], key
    response = host_client.post(_apply_url(mine), {"key": "rr1"}, follow=True)
    assert response.redirect_chain[-1][0] == _detail_url(mine)
    [stage] = mine.stages.all()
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
        "Created Round robin. Entered 5 teams in Round robin, then generate its fixtures."
    ]
    assert stage.entries.count() == 5


def test_apply_groups_is_atomic_and_links_the_seeding_to_the_knockout(
    host_client, league, monkeypatch
):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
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
    monkeypatch.undo()
    response = host_client.post(_apply_url(league), {"key": "groups2-se4"}, follow=True)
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
    assert "give each one a group number from 1 to 2" in message


def test_apply_swiss_and_knockout(host_client, league):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    _teams(league, 8)
    host_client.post(_apply_url(league), {"key": "swiss4-se4"})
    swiss, finals = league.stages.order_by("order")
    assert (swiss.stage_type, swiss.soccer_config.swiss_rounds) == (STAGE_TYPE_SWISS, 4)
    assert swiss.soccer_config.takes_to_place is None
    assert (finals.name, finals.soccer_config.se_bracket_size) == ("Finals (top 4)", 4)
    assert finals.soccer_config.seed_source_stage == swiss
    assert (finals.soccer_config.takes_from_place, finals.soccer_config.takes_to_place) == (1, 4)
