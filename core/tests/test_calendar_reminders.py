"""P-C13: the calendar's Reminders panel: levels, what is in effect, the diff in words, the writes."""

import datetime
import json
import zoneinfo

import pytest
from django.urls import reverse

from core.fields.locations import room
from core.models import ReminderRule, TeamEvent
from core.notifications import reminders
from core.notifications import reminders_describe as rd
from core.notifications.models import NotificationSettings
from core.tests.factories import LeagueFactory, TeamFactory
from soccer.tests.factories import MatchFactory, StageFactory

pytestmark = pytest.mark.django_db


def url(tournament):
    return reverse("tournament:calendar_reminders", kwargs={"slug": tournament.slug})


@pytest.fixture
def world(tournament):
    NotificationSettings.objects.get_or_create(tournament=tournament, defaults={"enabled": True})
    reminders.seed(tournament)
    league = LeagueFactory(
        tournament=tournament, league_type="soccer", abbrev="SE", name="Soccer Entry"
    )
    stage = StageFactory(league=league)
    a, b = TeamFactory(league=league), TeamFactory(league=league)
    matches = [MatchFactory(stage=stage, home_team=a, away_team=b) for _ in range(2)]
    start = datetime.datetime.combine(tournament.start_date, datetime.time(12), tzinfo=datetime.UTC)
    lunch = TeamEvent.objects.create(
        tournament=tournament,
        name="Lunch",
        kind="lunch",
        starts_at=start,
        ends_at=start + datetime.timedelta(hours=1),
    )
    lunch.fields.set([room(tournament, "Hall")])
    return {"league": league, "matches": matches, "lunch": lunch}


def keys(w):
    return [f"match:{m.pk}" for m in w["matches"]] + [f"event:{w['lunch'].pk}"]


def get(client, tournament, items):
    return client.get(url(tournament), {"items": ",".join(items)}).json()


def post(client, tournament, **body):
    if "reminder_token" not in body and not body.get("preview"):
        body["reminder_token"] = get(client, tournament, body["items"])["reminder_token"]
    return client.post(url(tournament), json.dumps(body), content_type="application/json")


def test_the_reminders_panel_reads_previews_and_writes_each_level(
    host_client, client_for, tournament, world
):
    # The levels a selection touches, with what is in effect.
    data = get(host_client, tournament, keys(world))
    assert data["selected"] == 3
    assert [c["label"] for c in data["categories"]] == ["Match", "Lunch"]
    ids = [lv["id"] for lv in data["levels"]]
    assert ids[0] == "items" and ids[-1] == "tournament"
    assert f"league:{world['league'].pk}" in ids and "discipline:soccer" in ids
    tour = data["levels"][-1]
    assert (
        "Match: 15, 10, 5 minutes before (from the tournament)" in tour["now"]
        or "15 minutes" in tour["now"]
    )
    assert "Lunch: none" in tour["now"]

    # The preview describes the change and writes nothing.
    before = ReminderRule.objects.count()
    response = post(
        host_client,
        tournament,
        items=keys(world),
        level={"type": "items"},
        verb="remove",
        rows=[],
        preview=True,
    )
    bullets = response.json()["bullets"]
    assert "fall back to nothing, not to the default" in bullets[0]
    assert "3 selected items" in bullets[0]
    response = post(
        host_client,
        tournament,
        items=keys(world),
        level={"type": "league", "league": world["league"].pk},
        verb="replace",
        rows=[10, 5],
        preview=True,
    )
    assert "disable" in " ".join(response.json()["bullets"])
    assert ReminderRule.objects.count() == before

    # Bad rows and levels are refused.
    for level, verb, rows in (
        ({"type": "items"}, "add", [0]),
        ({"type": "items"}, "add", ["x"]),
        ({"type": "items"}, "add", [10**6]),
        ({"type": "nowhere"}, "add", [5]),
        ({"type": "items"}, "replace", []),
        ({"type": "items"}, "replace", [{"at": "tomorrow"}]),
    ):
        response = post(
            host_client, tournament, items=keys(world), level=level, verb=verb, rows=rows
        )
        assert response.status_code == 400, (level, verb, rows)
    # A committee cannot set the tournament level.
    committee = client_for("soccer.committee")
    response = post(
        committee,
        tournament,
        items=keys(world)[:1],
        level={"type": "tournament"},
        verb="add",
        rows=[5],
    )
    assert response.status_code == 403

    # Add keeps what is there; remove falls back to nothing.
    first = [f"match:{world['matches'][0].pk}"]
    post(host_client, tournament, items=first, level={"type": "items"}, verb="add", rows=[2])
    rule = ReminderRule.objects.get(
        tournament=tournament, item_key=f"soccer.match:{world['matches'][0].pk}"
    )
    assert [e["before"] for e in rule.reminders] == [15, 10, 5, 2]
    post(host_client, tournament, items=first, level={"type": "items"}, verb="remove", rows=[])
    rule.refresh_from_db()
    assert rule.reminders == []

    # A league level writes one rule per category.
    response = post(
        host_client,
        tournament,
        items=keys(world),
        level={"type": "league", "league": world["league"].pk},
        verb="replace",
        rows=[30],
    )
    assert response.status_code == 200 and response.json()["written"] == 2
    got = {
        r.category: [e["before"] for e in r.reminders]
        for r in ReminderRule.objects.filter(tournament=tournament, league=world["league"])
    }
    assert got == {"match": [30], "lunch": [30]}

    # Replace at the items level writes item rules; a stale token is refused.
    old = get(host_client, tournament, keys(world))["reminder_token"]
    body = {
        "items": keys(world),
        "level": {"type": "items"},
        "verb": "replace",
        "reminder_token": old,
    }
    response = post(host_client, tournament, **body, rows=[20, 2])
    assert post(host_client, tournament, **body, rows=[8]).status_code == 409
    assert response.status_code == 200 and response.json()["written"] == 3
    rule = ReminderRule.objects.get(tournament=tournament, item_key=f"event:{world['lunch'].pk}")
    assert [e["before"] for e in rule.reminders] == [20, 2]
    sel = rd.selection(tournament, keys(world))
    effective = reminders.effective_with_source(reminders.load_rules(tournament), sel[0].target)
    assert 20 in effective.befores and 5 in effective.befores  # the tournament's floor stays

    # An "at" row saves on every level, and the bullets name it.
    sel = keys(world)[:2]
    day = tournament.start_date.isoformat()
    at = datetime.datetime.combine(
        tournament.start_date, datetime.time(7, 30), zoneinfo.ZoneInfo(tournament.timezone)
    )
    rows = [15, {"at": f"{day}T07:30"}]
    for level in ({"type": "items"}, {"type": "league", "league": world["league"].pk}):
        args = {"items": sel, "level": level, "verb": "replace", "rows": rows}
        preview = post(host_client, tournament, **args, preview=True).json()
        assert any(f"a reminder at {at:%a %H:%M %Z}" in b for b in preview["bullets"])
        saved = post(host_client, tournament, **args)
        assert saved.status_code == 200 and saved.json()["ok"]
    rule = ReminderRule.objects.get(
        tournament=tournament, item_key=f"soccer.match:{world['matches'][0].pk}"
    )
    assert reminders.befores(rule.reminders) == [15]
    assert len(reminders.fixed_times(rule.reminders)) == 1
    league_rule = ReminderRule.objects.get(
        tournament=tournament, league=world["league"], category="match", item_key=""
    )
    assert len(reminders.fixed_times(league_rule.reminders)) == 1
    # The panel reads them back as the rows' own datetime-local values.
    assert get(host_client, tournament, sel)["levels"][0]["at"] == [f"{day}T07:30"]
    # Add keeps the fixed times, and remove clears them.
    post(host_client, tournament, items=first, level={"type": "items"}, verb="add", rows=[10])
    rule.refresh_from_db()
    assert (
        10 in reminders.befores(rule.reminders) and len(reminders.fixed_times(rule.reminders)) == 1
    )
    post(host_client, tournament, items=first, level={"type": "items"}, verb="remove", rows=[])
    rule.refresh_from_db()
    assert rule.reminders == []


@pytest.mark.sweep  # every line it runs is covered by the other tests of the file's area
def test_event_items_reach_league_and_discipline_rules(tournament, world):
    world["lunch"].kind = "interview"  # venue kinds (lunch) are never announced
    world["lunch"].save()
    world["lunch"].leagues.set([world["league"]])
    event = TeamEvent.objects.get(pk=world["lunch"].pk)
    assert rd.scope_target(event) == ("soccer", world["league"].pk)
    from core.team_events.notify import team_event_items
    from core.team_events.writes import publish_events

    team = world["matches"][0].home_team
    event.teams.set([team])
    publish_events(tournament, [event])
    items = team_event_items(tournament)
    assert items and all(
        i.discipline == "soccer" and i.league_id == world["league"].pk for i in items
    )
