"""Runs of Rescue stages that are still drafts: staff's Reminders "(N)" counts them, marked as
draft; their teams get no reminder until the stage opens (N-05, 2026-12-13)."""

import pytest
from django.urls import reverse

from core.models import Stage
from core.notifications import optin as optins
from core.notifications.items import all_items
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory
from core.tests.notification_planner_helpers import at, deliveries, plan, raw
from core.tests.notification_planner_helpers import world as world
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_LINE
from rescue.tests.factories import RescueRunFactory

pytestmark = pytest.mark.django_db


def rescue_stage(league, status):
    return StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_LINE, status=status
    )


@pytest.fixture
def line(tournament):
    league = LeagueFactory(
        tournament=tournament, league_type="rescue", abbrev="RL", name="Rescue Line"
    )
    teams = [TeamFactory(league=league) for _ in range(3)]
    opened = RescueRunFactory(stage=rescue_stage(league, Stage.Status.OPEN), team=teams[0])
    draft_stage = rescue_stage(league, Stage.Status.DRAFT)
    drafts = [RescueRunFactory(stage=draft_stage, team=team) for team in teams[1:]]
    RescueRunFactory(stage=draft_stage, team=None)  # no team yet: counts for nobody
    return {"league": league, "teams": teams, "opened": opened, "drafts": drafts}


def test_the_setup_step_and_the_calendar_panel_count_runs_of_draft_stages_and_mark_them(
    host_client, tournament, line
):
    """One shared world for several facets of one scenario; a world costs more than a check."""
    url = reverse("tournament:setup_reminders", kwargs={"slug": tournament.slug})
    league = host_client.get(
        url, {"category": "match", "level": f"l:teams:{line['league'].pk}"}
    ).json()
    assert league["line"] == "every Match of Rescue Line (3, 2 in draft stages)"
    assert (league["count"], league["draft"]) == (3, 2)
    one = host_client.get(url, {"category": "match", "level": f"t:{line['teams'][1].pk}"}).json()
    assert one["line"].endswith("(1, 1 in a draft stage)")
    opened = host_client.get(url, {"category": "match", "level": f"t:{line['teams'][0].pk}"}).json()
    assert opened["line"].endswith("(1)") and opened["draft"] == 0

    # the calendar panel
    draft, opened = line["drafts"][0], line["opened"]
    data = host_client.get(
        reverse("tournament:calendar_reminders", kwargs={"slug": tournament.slug}),
        {"items": f"run:{draft.pk},run:{opened.pk}"},
    ).json()
    assert [i["name"] for i in data["categories"][0]["items"]] == [
        f"Rescue run {draft.reference} (draft)",
        f"Rescue run {opened.reference}",
    ]
    levels = {lv["id"]: lv for lv in data["levels"]}
    league = levels[f"league:{line['league'].pk}"]
    assert league["label"] == "Rescue Line: every Match (3, 2 in draft stages)"
    assert (league["count"], league["draft"]) == (3, 2)
    assert levels["discipline:rescue"]["draft"] == 2


@pytest.mark.sweep
def test_a_team_gets_no_reminder_for_a_run_until_its_stage_opens(world):
    """One shared world for several facets of one scenario; a world costs more than a check."""
    league = LeagueFactory(tournament=world.tournament, league_type="rescue", abbrev="RL")
    team = TeamFactory(league=league)
    team.contacts.create(email="r@example.test", kind="mentor")
    optins.record_optin(world.tournament, "r@example.test", source="host")
    stage = rescue_stage(league, Stage.Status.DRAFT)
    run = RescueRunFactory(stage=stage, team=team, start_time=at(14, 0))
    about_run = {"dedupe_key__contains": f"rescue.run:{run.pk}"}

    assert f"rescue.run:{run.pk}" not in {it.key for it in all_items(world.tournament)}
    plan(world, at(8))
    plan(world, at(13, 30))
    assert not deliveries("reminder").filter(**about_run)

    raw(Stage.objects.filter(pk=stage.pk)).update(status=Stage.Status.OPEN)
    plan(world, at(13, 31))
    assert deliveries("reminder").filter(**about_run).count() == 1
