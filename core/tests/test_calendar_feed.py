"""One feed for the calendar (#553): soccer's matches, rescue's runs and the calendar items come
from their providers into one dataset; the classic page and its slot list are gone."""

import re
import zoneinfo

import pytest
from django.urls import reverse

from core.calendar_page import build_calendar_data
from core.mixins import staff_snapshot
from core.models import EventCategory, TeamEvent
from core.publish_state import set_published
from core.team_event_models import TeamEventUser
from core.tests.factories import LeagueFactory, UserFactory
from rescue.models import RunPerson
from rescue.tests.factories import RescueRunFactory
from rescue.tests.test_views import _run_stage
from soccer.tests.factories import MatchRefereeFactory
from soccer.tests.scheduling_helpers import (
    at,
    eligible_referee,
    open_field,
    pending_match,
    scheduled_match,
)

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


@pytest.fixture
def world(tournament, league, stage):
    """A soccer match with its referee, a rescue run with its judge and a published interview
    needing two interviewers with one seated."""
    match = scheduled_match(stage, start=at(tournament, 9), field=open_field(tournament))
    referee = eligible_referee(league, first_name="Rita", last_name="Ref")
    MatchRefereeFactory(match=match, referee=referee)

    run = RescueRunFactory(stage=_run_stage(tournament), start_time=at(tournament, 10))
    judge = UserFactory(first_name="Jo", last_name="Judge")
    RunPerson.objects.create(run=run, user=judge, role="rescue.judge")

    category = EventCategory.objects.get(tournament=tournament, key="interview")
    category.needs = [{"role": "interviewer", "label": "Interviewer", "count": 2}]
    category.save(update_fields=["needs"])
    interview = TeamEvent.objects.create(
        tournament=tournament,
        name="Interviews",
        kind="interview",
        starts_at=at(tournament, 11),
        ends_at=at(tournament, 11, 30),
    )
    TeamEventUser.objects.create(
        teamevent=interview,
        user=UserFactory(first_name="Ida", last_name="Asker"),
        role="interviewer",
    )
    set_published([interview], "publish")
    return match, run, interview


def test_matches_runs_and_calendar_items_come_with_their_people(host_client, tournament, world):
    match, run, interview = world
    data = host_client.get(_url("calendar_data", tournament)).json()
    items = {(m["kind"], m["id"]): m for m in data["matches"]}
    assert items[("match", match.pk)]["people"] == [
        {"role": "referee", "label": "Referee", "names": ["Rita Ref"], "missing": 0}
    ]
    assert items[("run", run.pk)]["people"] == [
        {"role": "rescue.judge", "label": "Judge", "names": ["Jo Judge"], "missing": 0}
    ]
    (shown,) = [e for e in data["events"] if e["id"] == interview.pk]
    assert shown["people"] == [
        {"role": "interviewer", "label": "Interviewer", "names": ["Ida Asker"], "missing": 1}
    ]
    assert items[("run", run.pk)]["table"] == run.field_id
    assert {t["id"] for t in data["tables"]} >= {match.field_id, run.field_id}


def test_a_caller_without_staff_rights_gets_no_names(tournament, world):
    _match, _run, interview = world
    data = build_calendar_data(tournament, staff_snapshot(UserFactory(), tournament))
    assert data["matches"] == [] and data["unplaced"] == []
    (shown,) = [e for e in data["events"] if e["id"] == interview.pk]
    assert shown["people"] == []
    assert "Ida Asker" not in str(data)


@pytest.mark.parametrize("query", ["classic=1", "pick=5", "classic=1&view=day&pick=5"])
def test_the_old_classic_and_pick_links_open_the_calendar(host_client, tournament, world, query):
    response = host_client.get(_url("calendar", tournament) + "?" + query)
    assert response.status_code == 200
    assert response.templates[0].name == "calendar/app.html"
    html = response.content.decode()
    assert 'id="cal-data"' in html
    assert "Free slot" not in html and "Slots for" not in html


def _calendar_link(client, tournament, match):
    html = client.get(
        reverse("soccer:match_schedule", kwargs={"slug": tournament.slug, "number": match.number})
    ).content.decode()
    return re.search(r'<a class="btn" href="([^"]*)">Choose on the calendar</a>', html).group(1)


def test_choose_on_the_calendar_opens_the_calendar_on_the_matchs_league_and_day(
    host_client, tournament, league, stage
):
    other = LeagueFactory(tournament=tournament, abbrev="OTH")
    match = scheduled_match(
        stage,
        start=at(tournament, 23, 30).astimezone(zoneinfo.ZoneInfo("UTC")),
        field=open_field(tournament),
    )
    page = host_client.get(_calendar_link(host_client, tournament, match).replace("&amp;", "&"))
    assert page.status_code == 200
    assert page.context["day"] == tournament.start_date.isoformat()
    assert page.context["filters"].chip(f"l:{other.pk}") == "hide"
    assert page.context["filters"].chip(f"l:{league.pk}") == "show"

    waiting = pending_match(stage)
    page = host_client.get(_calendar_link(host_client, tournament, waiting).replace("&amp;", "&"))
    assert page.context["day"] == "tour"
    assert page.context["filters"].chip(f"l:{other.pk}") == "hide"
