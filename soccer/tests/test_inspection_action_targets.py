"""Clear and delete controls act on the displayed inspection rather than another record."""

import datetime as dt

import pytest

from core.models import tournament_tz
from core.tests.factories import TeamFactory
from inspection.service import tournament_today
from inspection.tests.factories import (
    InspectionFactory,
    LeagueInspectionFactory,
    RobotFactory,
    robot_url,
)
from soccer.inspection_gate import KIND
from soccer.tests.factories import MatchFactory
from tests.facets import scenario
from tests.helpers import forms, url

pytestmark = pytest.mark.django_db


@pytest.fixture
def records(tournament, league, stage):
    LeagueInspectionFactory(league=league, mode="every_game", robots_per_team=1)
    team = TeamFactory(league=league)
    robot = RobotFactory(team=team, number=1)
    day = tournament_today(tournament)
    inspections, matches = [], []
    for hour in (9, 15):
        match = MatchFactory(
            stage=stage,
            home_team=team,
            scheduled_start=dt.datetime.combine(day, dt.time(hour), tournament_tz(tournament)),
        )
        inspection = InspectionFactory(
            robot=robot, inspection_date=day, result="conditional", occasion=KIND.key(match)
        )
        inspection.conditions.create(text=f"Conditions for {hour}:00", position=0)
        matches.append(match)
        inspections.append(inspection)
    return team, robot, matches, inspections


def facet_clear_targets_the_requested_pregame_inspection(host_client, records):
    team, _robot, _matches, inspections = records
    response = host_client.post(
        url("inspection:robot_clear", team),
        {
            "robot": 1,
            "inspection": inspections[1].pk,
            "clear_note": "Committee checked this record",
        },
    )
    assert response.status_code == 302
    for index, inspection in enumerate(inspections):
        inspection.refresh_from_db()
        assert (inspection.cleared_at is not None) is (index == 1)


def facet_explicit_foreign_inspection_cannot_clear_the_current_robot(host_client, records):
    team, _robot, _matches, inspections = records
    foreign = InspectionFactory(result="conditional")
    response = host_client.post(
        url("inspection:robot_clear", team),
        {"robot": 1, "inspection": foreign.pk, "clear_note": "Wrong target"},
    )
    assert response.status_code == 404
    for inspection in [foreign, *inspections]:
        inspection.refresh_from_db()
        assert inspection.cleared_at is None


def facet_repeated_clear_of_a_closed_record_does_not_clear_another(host_client, records):
    team, _robot, _matches, inspections = records

    inspections[0].clear("committee", user=None, note="Already cleared")
    response = host_client.post(
        url("inspection:robot_clear", team),
        {"robot": 1, "inspection": inspections[0].pk, "clear_note": "Repeated request"},
    )
    assert response.status_code == 302
    inspections[1].refresh_from_db()
    assert inspections[1].cleared_at is None


@pytest.mark.parametrize("page", ["match", "robot"])
def facet_clear_form_submits_the_inspection_it_displays(host_client, records, page):
    team, _robot, matches, inspections = records
    if page == "match":
        shown, expected = url("soccer:match_edit", matches[0]), inspections[0]
    else:
        shown, expected = robot_url(team), inspections[1]
    response = host_client.get(shown)
    assert response.status_code == 200
    found = forms(response, action=url("inspection:robot_clear", team))
    assert len(found) == 1
    assert found[0].inputs.get("inspection") == str(expected.pk)


test_clear_acts_on_the_shown_inspection = scenario("records")
