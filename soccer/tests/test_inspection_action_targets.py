"""Clear and delete controls act on the displayed inspection rather than another record."""

import datetime as dt
from html.parser import HTMLParser

import pytest
from django.urls import reverse

from core.models import tournament_tz
from core.tests.factories import TeamFactory
from soccer.inspection import tournament_today
from soccer.models import Inspection
from soccer.tests.factories import (
    InspectionFactory,
    LeagueInspectionProfileFactory,
    MatchFactory,
    RobotFactory,
)
from soccer.tests.test_inspection_views import robot_url

pytestmark = pytest.mark.django_db


class Forms(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.forms, self.current = [], None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.current = {"action": attrs.get("action"), "inputs": {}, "confirmed": False}
            self.forms.append(self.current)
        elif self.current is not None and tag == "input":
            self.current["inputs"][attrs.get("name")] = attrs.get("value", "")
        elif (
            self.current is not None
            and tag == "details"
            and "replace-confirm" in attrs.get("class", "")
        ):
            self.current["confirmed"] = True

    def handle_endtag(self, tag):
        if tag == "form":
            self.current = None


@pytest.fixture
def records(tournament, league, stage):
    LeagueInspectionProfileFactory(league=league, mode="every_game", robots_per_team=1)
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
            robot=robot, inspection_date=day, result="conditional", for_match=match
        )
        inspection.conditions.create(text=f"Conditions for {hour}:00", position=0)
        matches.append(match)
        inspections.append(inspection)
    return team, robot, matches, inspections


@pytest.mark.parametrize("selected", [0, 1])
def test_clear_targets_the_requested_pregame_inspection(host_client, records, selected):
    team, _robot, _matches, inspections = records
    response = host_client.post(
        robot_url(team, name="soccer:robot_inspection_clear"),
        {"inspection": inspections[selected].pk, "clear_note": "Committee checked this record"},
    )
    assert response.status_code == 302
    for index, inspection in enumerate(inspections):
        inspection.refresh_from_db()
        assert (inspection.cleared_at is not None) is (index == selected)


def test_explicit_foreign_inspection_cannot_clear_the_current_robot(host_client, records):
    team, _robot, _matches, inspections = records
    foreign = InspectionFactory(result="conditional")
    response = host_client.post(
        robot_url(team, name="soccer:robot_inspection_clear"),
        {"inspection": foreign.pk, "clear_note": "Wrong target"},
    )
    assert response.status_code == 404
    for inspection in [foreign, *inspections]:
        inspection.refresh_from_db()
        assert inspection.cleared_at is None


def test_repeated_clear_of_a_closed_record_does_not_clear_another(host_client, records):
    team, _robot, _matches, inspections = records
    from soccer.inspection import clear_open_conditional

    clear_open_conditional(inspections[0], user=None, note="Already cleared")
    response = host_client.post(
        robot_url(team, name="soccer:robot_inspection_clear"),
        {"inspection": inspections[0].pk, "clear_note": "Repeated request"},
    )
    assert response.status_code == 302
    inspections[1].refresh_from_db()
    assert inspections[1].cleared_at is None


@pytest.mark.parametrize("page", ["match", "robot"])
def test_clear_form_submits_the_inspection_it_displays(host_client, records, page):
    team, _robot, matches, inspections = records
    if page == "match":
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": team.league.tournament.slug, "number": matches[0].number},
        )
        expected = inspections[0]
    else:
        url, expected = robot_url(team), inspections[1]
    response = host_client.get(url)
    assert response.status_code == 200
    action = robot_url(team, name="soccer:robot_inspection_clear")
    forms = [form for form in Forms(response.content.decode()).forms if form["action"] == action]
    assert len(forms) == 1
    assert forms[0]["inputs"].get("inspection") == str(expected.pk)


def test_every_visible_delete_control_confirms_and_names_an_inspection(host_client, records):
    team, robot, _matches, inspections = records
    daily = InspectionFactory(robot=robot, inspection_date=inspections[0].inspection_date)
    response = host_client.get(robot_url(team))
    assert response.status_code == 200
    action = robot_url(team, name="soccer:robot_inspection_delete")
    forms = [form for form in Forms(response.content.decode()).forms if form["action"] == action]
    assert len(forms) == 3
    assert {form["inputs"].get("inspection") for form in forms} == {
        str(row.pk) for row in [daily, *inspections]
    }
    assert all(form["confirmed"] for form in forms)
    assert (
        Inspection.objects.filter(pk__in=[daily.pk, *(row.pk for row in inspections)]).count() == 3
    )
