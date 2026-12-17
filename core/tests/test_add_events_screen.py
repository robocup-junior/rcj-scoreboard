"""P-C16: the Add events screen: form + one calendar, plan and probe endpoints, one write path."""

import datetime
import json

import pytest
from django.urls import reverse

from core.models import TeamEvent
from core.team_events.service import TeamEventError, TeamEventNeedsConfirmation
from core.team_events.writes import save_team_events
from core.tests.factories import FieldFactory, TeamFactory
from tests.helpers import as_add_events

pytestmark = pytest.mark.django_db


def url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def at(tournament, hour, minute=0, day=0):
    return datetime.datetime.combine(
        tournament.start_date + datetime.timedelta(days=day),
        datetime.time(hour, minute),
        tzinfo=datetime.UTC,
    )


def post_json(client, name, tournament, body):
    return client.post(url(name, tournament), json.dumps(body), content_type="application/json")


@pytest.fixture
def teams(league):
    return [TeamFactory(league=league, name=f"Team {i:02d}") for i in range(12)]


def test_twelve_interviews_are_placed_back_to_back_on_one_table(
    host_client, tournament, league, teams
):
    table = FieldFactory(tournament=tournament)
    response = post_json(
        host_client,
        "event_plan",
        tournament,
        {
            "mode": "per_team",
            "name": "Interview",
            "length": 10,
            "tables": [table.pk],
            "leagues": [league.pk],
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert len(data["items"]) == 12 and len(data["teams"]) == 12
    starts = [i["s"] for i in data["items"]]
    assert starts == [starts[0] + 10 * n for n in range(12)]
    assert {tuple(i["tables"]) for i in data["items"]} == {(table.pk,)}
    assert data["items"][0]["name"] == "Interview: Team 00"


def test_a_team_in_the_way_gets_the_transition_and_a_warning_on_a_dragged_item(
    host_client, tournament, league, teams
):
    from soccer.tests.factories import MatchFactory, StageFactory

    stage = StageFactory(league=league)
    match = MatchFactory(stage=stage, home_team=teams[0], away_team=teams[1])
    match.scheduled_start = at(tournament, 9)
    match.save()
    table = FieldFactory(tournament=tournament)
    body = {
        "mode": "per_team",
        "name": "Interview",
        "length": 10,
        "tables": [table.pk],
        "teams": [teams[0].pk],
        "day": tournament.start_date.isoformat(),
        "start": "09:00",
    }
    placed = post_json(host_client, "event_plan", tournament, body).json()["items"]
    assert placed[0]["s"] >= 9 * 60 + 15  # the match plus the transition time
    # Dragged on top of the match: amber, with the reason.
    moved = [
        {
            **placed[0],
            "start": f"{tournament.start_date.isoformat()}T09:00",
            "end": f"{tournament.start_date.isoformat()}T09:10",
        }
    ]
    probed = post_json(host_client, "event_probe", tournament, {**body, "items": moved}).json()[
        "items"
    ]
    assert probed[0]["level"] == "amber" and "plays" in probed[0]["reasons"][0]


def test_instances_go_on_consecutive_days(host_client, tournament):
    response = post_json(
        host_client,
        "event_plan",
        tournament,
        {"mode": "multiple", "name": "Lunch", "length": 60, "instances": 2, "start": "12:00"},
    )
    items = response.json()["items"]
    assert [i["name"] for i in items] == ["Lunch 1/2", "Lunch 2/2"]
    assert items[0]["day"] != items[1]["day"] and {i["s"] for i in items} == {720}


def test_bad_plan_requests_are_refused_with_words(host_client, tournament):
    assert post_json(host_client, "event_plan", tournament, {"mode": "sideways"}).status_code == 400
    assert (
        post_json(host_client, "event_plan", tournament, {"mode": "once", "length": 0}).status_code
        == 400
    )
    assert (
        post_json(
            host_client, "event_probe", tournament, {"items": [{"start": "x", "end": "y"}]}
        ).status_code
        == 400
    )


def test_saving_adds_every_item_as_a_draft_in_one_series(host_client, tournament, league, teams):
    day = tournament.start_date.isoformat()
    items = [
        {
            "start": f"{day}T10:{10 * n:02d}",
            "end": f"{day}T10:{10 * n + 10:02d}",
            "tables": [],
            "team": t.pk,
        }
        for n, t in enumerate(teams[:3])
    ]
    response = host_client.post(
        url("team_event_create", tournament),
        {
            "name": "Interview",
            "kind": "interview",
            "when": "per_team",
            "length": 10,
            "audience": [f"l:teams:{league.pk}"],
            "slot_teams": [t.pk for t in teams[:3]],
            "items_json": json.dumps(items),
        },
    )
    assert response.status_code == 302
    rows = list(TeamEvent.objects.order_by("starts_at"))
    assert len(rows) == 3 and all(r.is_draft for r in rows)
    assert len({r.series for r in rows}) == 1 and rows[0].series
    assert [r.name for r in rows] == [f"Interview: {t.name}" for t in teams[:3]]


def test_a_batch_with_warnings_asks_once_and_cancel_writes_none(tournament, league, teams):
    from soccer.tests.factories import MatchFactory, StageFactory

    match = MatchFactory(stage=StageFactory(league=league), home_team=teams[0], away_team=teams[1])
    match.scheduled_start = at(tournament, 10)
    match.save()
    items = [
        {
            "start": at(tournament, 10),
            "end": at(tournament, 10, 10),
            "tables": [],
            "team": teams[0],
        },
        {
            "start": at(tournament, 10, 10),
            "end": at(tournament, 10, 20),
            "tables": [],
            "team": teams[1],
        },
    ]
    data = {"name": "Interview", "kind": "interview"}
    with pytest.raises(TeamEventNeedsConfirmation) as asked:
        save_team_events(tournament, data, items)
    assert len(asked.value.warnings) == len(set(asked.value.warnings)) >= 2
    assert not TeamEvent.objects.exists()  # Cancel writes none
    created = save_team_events(tournament, data, items, confirm=True)
    assert len(created) == 2 and all(e.is_draft for e in created)


def test_an_empty_or_invalid_batch_writes_nothing(tournament):
    with pytest.raises(TeamEventError):
        save_team_events(tournament, {"name": "x", "kind": "interview"}, [])
    with pytest.raises(TeamEventError):
        save_team_events(
            tournament,
            {"name": "x", "kind": "interview"},
            [{"start": at(tournament, 10), "end": at(tournament, 9), "tables": []}],
        )
    assert not TeamEvent.objects.exists()


def test_the_form_refuses_a_screen_without_placed_items(host_client, tournament, league):
    response = host_client.post(
        url("team_event_create", tournament),
        as_add_events({"name": "Interview", "kind": "interview", "leagues": [league.pk]}),
    )
    assert response.status_code == 400 and b"Nothing is scheduled yet" in response.content
    assert not TeamEvent.objects.exists()


def test_several_tables_warn_and_the_batch_is_confirmed(tournament):
    t6, t7 = FieldFactory(tournament=tournament), FieldFactory(tournament=tournament)
    items = [{"start": at(tournament, 10), "end": at(tournament, 11), "tables": [t6, t7]}]
    with pytest.raises(TeamEventNeedsConfirmation) as asked:
        save_team_events(tournament, {"name": "Challenge", "kind": "technical_challenge"}, items)
    assert any("more than one location" in w.text for w in asked.value.warnings)


def test_an_avoid_period_is_red_on_a_proposed_item(host_client, tournament, league):
    from core.tests.factories import make_event_block

    make_event_block(
        tournament=tournament,
        name="Jury walk",
        kind="blocked",
        leagues=[league],
        date=tournament.start_date,
        starts_at=datetime.time(10),
        ends_at=datetime.time(11),
    )
    day = tournament.start_date.isoformat()
    item = {
        "start": f"{day}T10:15",
        "end": f"{day}T10:30",
        "tables": [],
        "name": "Talk",
    }
    probed = post_json(
        host_client, "event_probe", tournament, {"leagues": [league.pk], "items": [item]}
    ).json()["items"]
    assert probed[0]["level"] == "red" and "Avoid period" in probed[0]["reasons"][0]


def test_a_new_item_starts_with_no_category_and_saving_asks_for_one(host_client, tournament):
    page = host_client.get(url("team_event_create", tournament))
    assert page.context["form"]["categories"].value() in (None, [])
    day = tournament.start_date.isoformat()
    item = {"start": f"{day}T10:00", "end": f"{day}T11:00", "tables": [], "team": None}
    response = host_client.post(
        url("team_event_create", tournament),
        {
            "name": "Talk",
            "when": "once",
            "length": 60,
            "audience": ["everyone"],
            "items_json": json.dumps([item]),
        },
    )
    assert response.status_code == 400
    assert b"Tick at least one calendar item category." in response.content
    assert not TeamEvent.objects.exists()


def test_one_slot_per_team_saves_exactly_the_teams_picked(host_client, tournament, league, teams):
    day = tournament.start_date.isoformat()
    items = [
        {"start": f"{day}T10:{10 * n:02d}", "end": f"{day}T10:{10 * n + 10:02d}", "team": t.pk}
        for n, t in enumerate(teams[:2])
    ]
    base = {
        "name": "Interview",
        "categories": ["interview"],
        "when": "per_team",
        "length": 10,
        "audience": [f"l:teams:{league.pk}"],
    }
    create = url("team_event_create", tournament)
    # No team picked: refused.
    response = host_client.post(create, {**base, "items_json": json.dumps(items)})
    assert response.status_code == 400
    assert b"Pick the teams that each get a slot." in response.content
    # Slots for teams 0 and 1, but 0 and 2 picked: refused, nothing written.
    response = host_client.post(
        create,
        {**base, "slot_teams": [teams[0].pk, teams[2].pk], "items_json": json.dumps(items)},
    )
    assert response.status_code == 400
    assert b"The slots do not match the teams picked" in response.content
    assert not TeamEvent.objects.exists()
    # The slots match the pick: one item per picked team.
    response = host_client.post(
        create,
        {**base, "slot_teams": [teams[0].pk, teams[1].pk], "items_json": json.dumps(items)},
    )
    assert response.status_code == 302
    assert sorted(e.name for e in TeamEvent.objects.all()) == [
        f"Interview: {t.name}" for t in teams[:2]
    ]
