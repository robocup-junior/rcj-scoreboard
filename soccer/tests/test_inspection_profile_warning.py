"""Adding a point "before each match" warns how many matches today need an inspection (#403)."""

import datetime as dt

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.tests.factories import TeamFactory
from soccer.models import Inspection, LeagueInspectionProfile
from soccer.tests.factories import (
    InspectionFactory,
    LeagueInspectionProfileFactory,
    MatchFactory,
    RobotFactory,
)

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


def _add(host_client, league, moment):
    """Add a point to ``league`` on the Inspection settings page."""
    from soccer.inspection_checklists import seed_league_checklist
    from soccer.models import InspectionChecklist

    checklist = InspectionChecklist.objects.filter(
        tournament=league.tournament, name=f"{league.name} checklist"
    ).first() or seed_league_checklist(league, "infrared")
    return host_client.post(
        reverse("tournament:setup_inspection", kwargs={"slug": league.tournament.slug}),
        {
            "action": "add_point",
            "league": league.abbrev,
            "name": f"Point {moment}",
            "moment": moment,
            "checklist": checklist.pk,
        },
        follow=False,
    )


def _texts(resp):
    return [str(m) for m in get_messages(resp.wsgi_request)]


def test_adding_a_point_before_each_match_warns_with_the_count(host_client, league, stage):
    _matches(stage, 2)
    resp = _add(host_client, league, "before_each_match")
    assert "2 matches today will need a pre-game inspection." in _texts(resp)


def test_one_match_reads_singular(host_client, league, stage):
    _matches(stage, 1)
    assert "1 match today needs a pre-game inspection." in _texts(
        _add(host_client, league, "before_each_match")
    )


def test_other_moments_do_not_warn(host_client, league, stage):
    _matches(stage, 3)
    for moment in ("check_in", "each_morning"):
        assert not [t for t in _texts(_add(host_client, league, moment)) if "pre-game" in t]


def test_no_warning_without_matches(host_client, league, stage):
    assert not [
        t for t in _texts(_add(host_client, league, "before_each_match")) if "pre-game" in t
    ]
    assert LeagueInspectionProfile.objects.get(league=league).mode == "every_game"


def test_matches_already_inspected_or_not_today_are_not_counted(host_client, league, stage):
    LeagueInspectionProfileFactory(league=league, mode=None, robots_per_team=1)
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
        _add(host_client, league, "before_each_match")
    )
