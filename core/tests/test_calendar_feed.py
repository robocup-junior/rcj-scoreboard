"""One feed for the calendar (#553): soccer's matches, rescue's runs and the calendar items come
from their providers into one dataset; the classic page and its slot list are gone."""

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.urls import reverse

from core import league_apps
from core.calendar import feed as calendar_feed
from core.calendar.page import build_calendar_data
from core.mixins import staff_snapshot
from core.models import EventCategory, TeamEvent
from core.publish.state import set_published
from core.team_events.models import TeamEventUser
from core.tests.factories import UserFactory
from rescue.models import RunPerson
from rescue.tests.factories import RescueRunFactory
from rescue.tests.views_helpers import _run_stage
from soccer.tests.factories import MatchRefereeFactory
from soccer.tests.scheduling_helpers import at, eligible_referee, open_field, scheduled_match

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


@pytest.fixture
def world(tournament, league, stage):
    """A soccer match with its referee, a rescue run with its judge and a published interview
    needing two interviewers with one seated."""
    match = scheduled_match(stage, start=at(tournament, 9), field=open_field(tournament))
    referee = eligible_referee(league, person__first_name="Rita", person__last_name="Ref")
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


def test_matches_runs_and_calendar_items_come_with_their_people(
    host_client, tournament, league, world, monkeypatch
):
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
    assert all(lg["slot"] >= 1 for lg in data["leagues"])

    # A caller without staff rights gets no names.
    plain = build_calendar_data(tournament, staff_snapshot(UserFactory(), tournament))
    assert plain["matches"] == [] and plain["unplaced"] == []
    (shown,) = [e for e in plain["events"] if e["id"] == interview.pk]
    assert shown["people"] == []
    assert "Ida Asker" not in str(plain)

    # The old classic and pick links open the same calendar, nothing picked.
    page = host_client.get(_url("calendar", tournament))
    old = host_client.get(_url("calendar", tournament) + "?classic=1&view=day&pick=5")
    assert old.status_code == 200
    assert old.context["data"] == page.context["data"]
    shown = {(m["kind"], m["id"]) for m in old.context["data"]["matches"]}
    assert {("match", match.pk), ("run", run.pk)} <= shown

    # A second keeper of a league type's grid is refused.
    class Rival:
        grid_league_types = ("soccer",)

    rival = league_apps.LeagueApp(key="rival", calendar=Rival())
    monkeypatch.setitem(league_apps._apps, "rival", rival)
    with pytest.raises(ImproperlyConfigured):
        calendar_feed.league_grid(league, {})
