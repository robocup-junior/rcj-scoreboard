"""One feed for the calendar (#553): soccer's matches, rescue's runs and the calendar items come
from their providers into one dataset; the classic page and its slot list are gone."""

import datetime
import re
import zoneinfo

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

from core import calendar_feed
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
    match, run, _interview = world
    plain = host_client.get(_url("calendar", tournament))
    old = host_client.get(_url("calendar", tournament) + "?" + query)
    assert old.status_code == 200
    assert old.context["data"] == plain.context["data"]  # the same calendar, nothing picked
    shown = {(m["kind"], m["id"]) for m in old.context["data"]["matches"]}
    assert {("match", match.pk), ("run", run.pk)} <= shown


def test_a_second_keeper_of_a_league_types_grid_is_refused(host_client, tournament, world):
    class Rival:
        key = "rival"
        grid_league_types = ("soccer",)

        def items(self, ctx):
            return []

    with pytest.raises(ImproperlyConfigured):
        calendar_feed.register(Rival())
    assert "rival" not in {p.key for p in calendar_feed.providers()}
    data = host_client.get(_url("calendar_data", tournament)).json()
    assert all(lg["slot"] >= 1 for lg in data["leagues"])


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

    def shown(m):
        """(pressed day tab, chip states) of the calendar page the match's link opens."""
        html = host_client.get(_calendar_link(host_client, tournament, m).replace("&amp;", "&"))
        assert html.status_code == 200
        text = html.content.decode()
        day = re.search(r'data-day-btn="([^"]+)" aria-pressed="true"', text).group(1)
        chips = dict(re.findall(r'data-chip="(l:\d+)" data-state="(\w+)"', text))
        return day, chips

    day, chips = shown(match)
    assert day == tournament.start_date.isoformat()
    assert chips[f"l:{other.pk}"] == "hide" and chips[f"l:{league.pk}"] == "show"

    # A match without a time: the calendar opens on the tournament's first day, its league in front.
    day, chips = shown(pending_match(stage))
    assert day == tournament.start_date.isoformat()
    assert chips[f"l:{other.pk}"] == "hide"


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


@pytest.mark.django_db(transaction=True)
def test_the_classic_pages_saved_view_and_league_are_dropped():
    old = _migrate([("core", "0078_people_roles")])
    try:
        Tournament = old.get_model("core", "Tournament")
        User = old.get_model("core", "User")
        Pref = old.get_model("core", "UserPreference")
        day = datetime.date(2030, 3, 14)
        tournament = Tournament.objects.create(
            name="T", slug="t-classic", region="germany", start_date=day, end_date=day
        )
        host = User.objects.create(email="host@example.test")
        other = User.objects.create(email="other@example.test")
        Pref.objects.create(
            user=host, tournament=tournament, key="calendar", value={"view": "day", "league": "3"}
        )
        Pref.objects.create(user=host, tournament=tournament, key="teams", value={"league": "3"})
        Pref.objects.create(user=other, tournament=tournament, key="calendar", value={"x": "1"})

        new = _migrate([("core", "0079_drop_classic_calendar_filters")])

        left = new.get_model("core", "UserPreference").objects.order_by("user_id", "key")
        assert list(left.values_list("user_id", "key")) == [
            (host.pk, "teams"),
            (other.pk, "calendar"),
        ]
    finally:
        _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())
