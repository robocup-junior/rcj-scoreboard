"""Show by People and Team (#553): the calendar's items in a column per person who runs them,
or per team they are for; the old referee calendar address opens the People view."""

import json
import re

import pytest
from django.urls import reverse

from core.models import EventCategory, TeamEvent
from core.team_events.models import TeamEventUser
from core.tests.factories import TeamFactory, UserFactory
from rescue.models import RunPerson
from rescue.tests.factories import RescueRunFactory
from rescue.tests.views_helpers import _run_stage
from soccer.tests.factories import MatchRefereeFactory
from soccer.tests.scheduling_helpers import at, eligible_referee, open_field, scheduled_match
from tests.helpers import picked

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


@pytest.fixture
def world(tournament, league, stage):
    """A match of Alpha refereed by Rita, a run of Beta judged by Jo, and an interview of Alpha
    needing two interviewers with only Ida seated."""
    alpha = TeamFactory(league=league, name="Alpha")
    other = TeamFactory(league=league, name="Gamma")
    match = scheduled_match(
        stage,
        start=at(tournament, 9),
        field=open_field(tournament),
        home_team=alpha,
        away_team=other,
    )
    rita = eligible_referee(league, person__first_name="Rita", person__last_name="Ref")
    MatchRefereeFactory(match=match, referee=rita)

    run_stage = _run_stage(tournament)
    beta = TeamFactory(league=run_stage.league, name="Beta")
    run = RescueRunFactory(stage=run_stage, team=beta, start_time=at(tournament, 10))
    jo = UserFactory(first_name="Jo", last_name="Judge")
    RunPerson.objects.create(run=run, user=jo, role="rescue.judge")

    category = EventCategory.objects.get(tournament=tournament, key="interview")
    category.needs = [{"role": "interviewer", "label": "Interviewer", "count": 2}]
    category.save(update_fields=["needs"])
    interview = TeamEvent.objects.create(
        tournament=tournament,
        name="Interview",
        kind="interview",
        starts_at=at(tournament, 11),
        ends_at=at(tournament, 11, 20),
    )
    interview.teams.set([alpha])
    ida = UserFactory(first_name="Ida", last_name="Asker")
    TeamEventUser.objects.create(teamevent=interview, user=ida, role="interviewer")
    return {
        "match": match,
        "run": run,
        "interview": interview,
        "alpha": alpha,
        "beta": beta,
        "other": other,
        "rita": rita,
        "jo": jo,
        "ida": ida,
    }


def _columns(data):
    """{column id: set of the item keys shown in it}"""
    out = {t["id"]: set() for t in data["tables"]}
    for item in data["matches"]:
        out[item["table"]].add(item["copyOf"])
    return out


def test_by_people_puts_each_item_in_the_columns_of_the_people_on_it(
    host_client, tournament, world
):
    data = host_client.get(_url("calendar_data", tournament) + "?by=people").json()
    names = {t["id"]: t["name"] for t in data["tables"]}
    columns = _columns(data)
    rita, jo, ida = (
        f"referee:{world['rita'].pk}",
        f"user:{world['jo'].pk}",
        f"user:{world['ida'].pk}",
    )

    assert names[rita] == "Rita Ref" and names[jo] == "Jo Judge" and names[ida] == "Ida Asker"
    assert columns[rita] == {f"match:{world['match'].pk}"}
    assert columns[jo] == {f"run:{world['run'].pk}"}
    assert columns[ida] == {f"event:{world['interview'].pk}"}
    # One of the two interviewer seats is empty: the card says so, and it waits under Missing.
    assert f"event:{world['interview'].pk}" in columns["missing"]
    (card,) = [m for m in data["matches"] if m["table"] == ida]
    assert card["people"] == [
        {"role": "interviewer", "label": "Interviewer", "names": ["Ida Asker"], "missing": 1}
    ]
    assert {t["roles"][0] for t in data["tables"] if t["id"] in (rita, jo, ida)} == {
        "Referee",
        "Judge",
        "Interviewer",
    }


def test_by_people_naming_a_referee_shows_only_that_referee(host_client, tournament, world):
    url = _url("calendar_data", tournament) + f"?by=people&referee={world['rita'].pk}"
    data = host_client.get(url).json()
    assert [t["id"] for t in data["tables"]] == [f"referee:{world['rita'].pk}"]


def test_a_referee_who_also_judges_has_one_column_with_both(host_client, tournament, world):
    rita = world["rita"]
    rita.person.user = UserFactory(first_name="Rita", last_name="Ref")
    rita.person.save()
    RunPerson.objects.create(run=world["run"], user=rita.person.user, role="rescue.judge")
    data = host_client.get(_url("calendar_data", tournament) + "?by=people").json()
    columns = _columns(data)
    assert f"user:{rita.person.user_id}" not in columns
    assert columns[f"referee:{rita.pk}"] == {
        f"match:{world['match'].pk}",
        f"run:{world['run'].pk}",
    }
    roles = next(t["roles"] for t in data["tables"] if t["id"] == f"referee:{rita.pk}")
    assert roles == ["Referee", "Judge"]


def test_by_team_shows_the_picked_teams_matches_runs_and_interviews(host_client, tournament, world):
    alpha, beta = world["alpha"].pk, world["beta"].pk
    url = _url("calendar_data", tournament) + f"?by=team&team={alpha}&team={beta}"
    columns = _columns(host_client.get(url).json())

    assert set(columns) == {f"team:{alpha}", f"team:{beta}"}
    assert columns[f"team:{alpha}"] == {
        f"match:{world['match'].pk}",
        f"event:{world['interview'].pk}",
    }
    assert columns[f"team:{beta}"] == {f"run:{world['run'].pk}"}


def test_by_team_without_a_filter_shows_twelve_teams_and_asks_to_filter(
    host_client, tournament, league, world
):
    for n in range(12):
        TeamFactory(league=league, name=f"Extra {n:02d}")
    html = host_client.get(_url("calendar", tournament) + "?by=team").content.decode()
    assert len(_page_data(html)["tables"]) == 12
    assert "Pick teams or hide leagues" in html


def test_the_referee_calendar_address_opens_the_people_view(host_client, tournament, world):
    response = host_client.get(_url("calendar_referees", tournament) + "?mode=count")
    assert response.status_code == 302
    html = host_client.get(response["Location"]).content.decode()
    assert picked(html, "by") == "people"
    assert re.search(r'name="mode" value="count" aria-pressed="true"', html)
    assert [t["name"] for t in _page_data(html)["tables"]] == ["Available"]


def _page_data(html):
    """The calendar data the page draws from (its ``cal-data`` script)."""
    raw = re.search(r'<script id="cal-data" type="application/json">(.*?)</script>', html, re.S)
    return json.loads(raw.group(1))


def test_the_run_overview_names_the_judge(host_client, tournament, world):
    run = world["run"]
    url = reverse(
        "rescue:stage_runs",
        kwargs={"slug": tournament.slug, "abbrev": run.stage.league.abbrev, "pk": run.stage_id},
    )
    page = host_client.get(url).content.decode()
    assert "Jo Judge" in page


def test_by_team_an_item_for_a_league_and_a_named_team_reaches_both(
    host_client, tournament, league, world
):
    """An item for Beta and for the whole soccer league: a card in Beta's column and a band
    across the league's teams, also when Beta is filtered out."""
    alpha, beta, gamma = world["alpha"].pk, world["beta"].pk, world["other"].pk
    briefing = TeamEvent.objects.create(
        tournament=tournament,
        name="Briefing",
        kind="briefing",
        starts_at=at(tournament, 13),
        ends_at=at(tournament, 13, 30),
    )
    briefing.teams.set([world["beta"]])
    briefing.leagues.set([league])

    url = _url("calendar_data", tournament) + f"?by=team&team={alpha}&team={beta}&team={gamma}"
    data = host_client.get(url).json()
    assert f"event:{briefing.pk}" in _columns(data)[f"team:{beta}"]
    (band,) = [e for e in data["events"] if e["id"] == briefing.pk]
    assert set(band["tables"]) == {f"team:{alpha}", f"team:{gamma}"}

    data = host_client.get(_url("calendar_data", tournament) + f"?by=team&team={alpha}").json()
    (band,) = [e for e in data["events"] if e["id"] == briefing.pk]
    assert band["tables"] == [f"team:{alpha}"]
