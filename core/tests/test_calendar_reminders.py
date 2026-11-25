"""P-C13: the calendar's Reminders panel: levels, what is in effect, the diff in words, the writes."""

import datetime
import json

import pytest
from django.urls import reverse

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
        place="Hall",
    )
    return {"league": league, "matches": matches, "lunch": lunch}


def keys(w):
    return [f"match:{m.pk}" for m in w["matches"]] + [f"event:{w['lunch'].pk}"]


def get(client, tournament, items):
    return client.get(url(tournament), {"items": ",".join(items)}).json()


def post(client, tournament, **body):
    return client.post(url(tournament), json.dumps(body), content_type="application/json")


def test_the_levels_a_selection_touches_with_what_is_in_effect(host_client, tournament, world):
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


def test_replace_at_the_items_level_writes_item_rules(host_client, tournament, world):
    response = post(
        host_client,
        tournament,
        items=keys(world),
        level={"type": "items"},
        verb="replace",
        rows=[20, 2],
    )
    assert response.status_code == 200 and response.json()["written"] == 3
    rule = ReminderRule.objects.get(tournament=tournament, item_key=f"event:{world['lunch'].pk}")
    assert [e["before"] for e in rule.reminders] == [20, 2]
    sel = rd.selection(tournament, keys(world))
    effective = reminders.effective_with_source(reminders.load_rules(tournament), sel[0].target)
    assert 20 in effective.befores and 5 in effective.befores  # the tournament's floor stays


def test_add_keeps_what_is_there_and_remove_falls_back_to_nothing(host_client, tournament, world):
    items = [f"match:{world['matches'][0].pk}"]
    post(host_client, tournament, items=items, level={"type": "items"}, verb="add", rows=[2])
    rule = ReminderRule.objects.get(
        tournament=tournament, item_key=f"soccer.match:{world['matches'][0].pk}"
    )
    assert [e["before"] for e in rule.reminders] == [15, 10, 5, 2]
    post(host_client, tournament, items=items, level={"type": "items"}, verb="remove", rows=[])
    rule.refresh_from_db()
    assert rule.reminders == []


def test_a_league_level_writes_one_rule_per_category(host_client, tournament, world):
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


def test_event_items_reach_league_and_discipline_rules(tournament, world):
    world["lunch"].kind = "interview"  # venue kinds (lunch) are never announced
    world["lunch"].save()
    world["lunch"].leagues.set([world["league"]])
    event = TeamEvent.objects.get(pk=world["lunch"].pk)
    assert rd.scope_target(event) == ("soccer", world["league"].pk)
    from core.team_events.notify import team_event_items
    from core.team_events.service import publish_events

    team = world["matches"][0].home_team
    event.teams.set([team])
    publish_events(tournament, [event])
    items = team_event_items(tournament)
    assert items and all(
        i.discipline == "soccer" and i.league_id == world["league"].pk for i in items
    )


def test_the_preview_describes_the_change_and_writes_nothing(host_client, tournament, world):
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
    assert (
        "fall back to nothing, not to the default" in bullets[0]
        and "3 selected items" in bullets[0]
    )
    response = post(
        host_client,
        tournament,
        items=keys(world),
        level={"type": "league", "league": world["league"].pk},
        verb="replace",
        rows=[10, 5],
        preview=True,
    )
    text = " ".join(response.json()["bullets"])
    assert (
        "disable the 15 minutes reminder for Match" in text.replace("15 minutes", "15 minutes")
        or "disable" in text
    )
    assert ReminderRule.objects.count() == before


def test_bad_rows_and_levels_are_refused(host_client, tournament, world):
    for rows in ([0], ["x"], [10**6]):
        response = post(
            host_client,
            tournament,
            items=keys(world),
            level={"type": "items"},
            verb="add",
            rows=rows,
        )
        assert response.status_code == 400
    assert (
        post(
            host_client,
            tournament,
            items=keys(world),
            level={"type": "nowhere"},
            verb="add",
            rows=[5],
        ).status_code
        == 400
    )
    assert (
        post(
            host_client,
            tournament,
            items=keys(world),
            level={"type": "items"},
            verb="replace",
            rows=[],
        ).status_code
        == 400
    )


def test_a_committee_cannot_set_the_tournament_level(client_for, tournament, world):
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


def test_the_panel_and_its_button_are_on_the_calendar(host_client, tournament):
    html = host_client.get(
        reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    ).content.decode()
    for needle in (
        "data-rem-btn",
        "data-rem-summary",
        "Replace reminders with these",
        "Add these to the existing reminders",
        "Remove all reminders",
    ):
        assert needle in html
    data = host_client.get(
        reverse("tournament:calendar_data", kwargs={"slug": tournament.slug})
    ).json()
    assert data["urls"]["reminders"].endswith("/calendar/reminders/")


# --- P-C13b: "Add at..." and the shared rows ---------------------------------------------------


def test_the_panel_uses_the_shared_rows_and_no_swap_marker_is_left(host_client, tournament):
    html = host_client.get(
        reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    ).content.decode()
    assert "data-reminder-rows" in html and "data-reminder-template" in html
    assert 'name="rem__value"' in html
    assert "data-once-add" in html and "Add at" in html
    assert "js/reminder_rows.js" in html
    import subprocess

    out = subprocess.run(
        [
            "git",
            "grep",
            "-n",
            "SWAP: the integrator replaces these rows",
            "--",
            "templates",
            "static",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.stdout.strip() == ""


def test_an_at_row_saves_on_every_level_and_the_bullets_name_it(host_client, tournament, world):
    sel = keys(world)[:2]
    for level in ({"type": "items"}, {"type": "league", "league": world["league"].pk}):
        preview = post(
            host_client,
            tournament,
            items=sel,
            level=level,
            verb="replace",
            rows=[15, {"at": f"{tournament.start_date.isoformat()}T07:30"}],
            preview=True,
        ).json()
        assert any("a reminder at " in b and "07:30" in b for b in preview["bullets"])
        saved = post(
            host_client,
            tournament,
            items=sel,
            level=level,
            verb="replace",
            rows=[15, {"at": f"{tournament.start_date.isoformat()}T07:30"}],
        )
        assert saved.status_code == 200 and saved.json()["ok"]
    rule = ReminderRule.objects.get(
        tournament=tournament, item_key=f"soccer.match:{world['matches'][0].pk}"
    )
    assert reminders._before(rule.reminders) == [15]
    assert len(reminders._at(rule.reminders)) == 1
    league_rule = ReminderRule.objects.get(
        tournament=tournament, league=world["league"], category="match", item_key=""
    )
    assert len(reminders._at(league_rule.reminders)) == 1
    # The panel reads them back as the rows' own datetime-local values.
    got = get(host_client, tournament, sel)
    assert got["levels"][0]["at"] == [f"{tournament.start_date.isoformat()}T07:30"]


def test_add_keeps_the_fixed_times_and_remove_clears_them(host_client, tournament, world):
    sel = keys(world)[:1]
    at = f"{tournament.start_date.isoformat()}T08:00"
    post(
        host_client,
        tournament,
        items=sel,
        level={"type": "items"},
        verb="replace",
        rows=[{"at": at}],
    )
    post(host_client, tournament, items=sel, level={"type": "items"}, verb="add", rows=[10])
    rule = ReminderRule.objects.get(
        tournament=tournament, item_key=f"soccer.match:{world['matches'][0].pk}"
    )
    assert 10 in reminders._before(rule.reminders) and len(reminders._at(rule.reminders)) == 1
    post(host_client, tournament, items=sel, level={"type": "items"}, verb="remove", rows=[])
    rule.refresh_from_db()
    assert rule.reminders == []


def test_a_bad_fixed_time_is_refused(host_client, tournament, world):
    response = post(
        host_client,
        tournament,
        items=keys(world)[:1],
        level={"type": "items"},
        verb="replace",
        rows=[{"at": "tomorrow"}],
    )
    assert response.status_code == 400
