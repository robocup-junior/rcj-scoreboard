"""Switching a profile to every game warns how many matches today need an inspection (#403)."""

import datetime as dt

import pytest
from django.contrib.messages import get_messages

from core.tests.factories import TeamFactory
from soccer.models import Inspection, LeagueInspectionProfile
from soccer.tests.factories import (
    InspectionFactory,
    LeagueInspectionProfileFactory,
    MatchFactory,
    RobotFactory,
)
from soccer.tests.test_inspection_views import league_url

pytestmark = pytest.mark.django_db


def _matches(stage, count, **extra):
    now = dt.datetime.now(dt.UTC)
    return [
        MatchFactory(
            stage=stage,
            home_team=TeamFactory(league=stage.league),
            away_team=TeamFactory(league=stage.league),
            scheduled_start=now,
            **extra,
        )
        for _ in range(count)
    ]


def _post(host_client, league, mode):
    return host_client.post(
        league_url("soccer:inspection_profile", league),
        {"category": "infrared", "robots_per_team": 1, "mode": mode},
    )


def _texts(resp):
    return [str(m) for m in get_messages(resp.wsgi_request)]


def test_creating_a_profile_warns_with_the_count(host_client, league, stage):
    _matches(stage, 2)
    resp = host_client.get(league_url("soccer:inspection_profile", league))
    assert "2 matches today will need a pre-game inspection." in resp.content.decode()
    resp = _post(host_client, league, "every_game")
    assert "2 matches today will need a pre-game inspection." in _texts(resp)


def test_one_match_reads_singular(host_client, league, stage):
    _matches(stage, 1)
    assert "1 match today needs a pre-game inspection." in _texts(
        _post(host_client, league, "every_game")
    )


def test_switching_from_daily_warns_but_other_modes_do_not(host_client, league, stage):
    LeagueInspectionProfileFactory(league=league, category="infrared", robots_per_team=1)
    _matches(stage, 3)
    page = host_client.get(league_url("soccer:inspection_profile", league)).content.decode()
    assert "3 matches today will need" in page and "data-pregame-warning hidden" in page
    assert not [t for t in _texts(_post(host_client, league, "once")) if "pre-game" in t]
    resp = _post(host_client, league, "every_game")
    assert "3 matches today will need a pre-game inspection." in _texts(resp)


def test_no_warning_without_matches_or_when_already_every_game(host_client, league, stage):
    assert not [t for t in _texts(_post(host_client, league, "every_game")) if "pre-game" in t]
    _matches(stage, 2)
    assert LeagueInspectionProfile.objects.get(league=league).mode == "every_game"
    page = host_client.get(league_url("soccer:inspection_profile", league)).content.decode()
    assert "pre-game inspection" not in page.replace("pre-game inspections", "")
    assert not [t for t in _texts(_post(host_client, league, "every_game")) if "pre-game" in t]


def test_matches_already_inspected_or_not_today_are_not_counted(host_client, league, stage):
    inspected, _other = _matches(stage, 2)
    for team in (inspected.home_team, inspected.away_team):
        robot = RobotFactory(team=team, number=1)
        InspectionFactory(robot=robot, for_match=inspected)
    assert Inspection.objects.filter(for_match=inspected).count() == 2
    MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league),
        away_team=TeamFactory(league=league),
        scheduled_start=dt.datetime.now(dt.UTC) + dt.timedelta(days=3),
    )
    assert "1 match today needs a pre-game inspection." in _texts(
        _post(host_client, league, "every_game")
    )
