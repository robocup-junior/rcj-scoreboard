"""Clear and delete controls act on the displayed inspection rather than another record."""

import datetime as dt
from html.parser import HTMLParser

import pytest
from django.urls import reverse

from core.models import tournament_tz
from core.tests.factories import TeamFactory
from inspection.service import clear_open_conditional, tournament_today
from inspection.tests.factories import (
    InspectionFactory,
    LeagueInspectionFactory,
    RobotFactory,
    robot_url,
)
from soccer.inspection_gate import KIND
from soccer.tests.facets import cases, facet
from soccer.tests.factories import MatchFactory


def clear_url(team):
    return reverse(
        "inspection:robot_clear",
        kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk},
    )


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
        clear_url(team),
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
        clear_url(team),
        {"robot": 1, "inspection": foreign.pk, "clear_note": "Wrong target"},
    )
    assert response.status_code == 404
    for inspection in [foreign, *inspections]:
        inspection.refresh_from_db()
        assert inspection.cleared_at is None


def facet_repeated_clear_of_a_closed_record_does_not_clear_another(host_client, records):
    team, _robot, _matches, inspections = records

    clear_open_conditional(inspections[0], user=None, note="Already cleared")
    response = host_client.post(
        clear_url(team),
        {"robot": 1, "inspection": inspections[0].pk, "clear_note": "Repeated request"},
    )
    assert response.status_code == 302
    inspections[1].refresh_from_db()
    assert inspections[1].cleared_at is None


def facet_clear_form_submits_the_inspection_it_displays(host_client, records, page):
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
    action = clear_url(team)
    forms = [form for form in Forms(response.content.decode()).forms if form["action"] == action]
    assert len(forms) == 1
    assert forms[0]["inputs"].get("inspection") == str(expected.pk)


@pytest.mark.django_db
def test_scenarios(request, records):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(request, records) as get:  # clear_targets_the_requested_pregame_inspection
        facet_clear_targets_the_requested_pregame_inspection(
            host_client=get("host_client"), records=records
        )
    with facet(
        request, records
    ) as get:  # explicit_foreign_inspection_cannot_clear_the_current_robot
        facet_explicit_foreign_inspection_cannot_clear_the_current_robot(
            host_client=get("host_client"), records=records
        )
    with facet(request, records) as get:  # repeated_clear_of_a_closed_record_does_not_clear_another
        facet_repeated_clear_of_a_closed_record_does_not_clear_another(
            host_client=get("host_client"), records=records
        )
    for p0 in cases("page", ["match", "robot"]):
        with facet(request, records) as get:  # clear_form_submits_the_inspection_it_displays
            facet_clear_form_submits_the_inspection_it_displays(
                host_client=get("host_client"), records=records, **p0
            )
