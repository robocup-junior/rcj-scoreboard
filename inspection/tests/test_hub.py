"""The inspection hub: its tabs per sport, the pages moved into it, and the setup it saves."""

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, TeamFactory
from inspection.models import ChecklistTemplate, InspectionPoint, LeagueInspection
from inspection.tests.factories import (
    ChecklistTemplateFactory,
    InspectionFactory,
    LeagueInspectionFactory,
    RobotFactory,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def soccer(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision")


@pytest.fixture
def rescue(tournament):
    return LeagueFactory(
        tournament=tournament, abbrev="RL", name="Rescue Line", league_type="rescue"
    )


def url(name, tournament, sport="", **kwargs):
    base = reverse(name, kwargs={"slug": tournament.slug, **kwargs})
    return f"{base}?sport={sport}" if sport else base


def tab_labels(response):
    return [tab["label"] for tab in response.context["tabs"]]


@pytest.mark.parametrize("sport", ["soccer", "rescue"])
@pytest.mark.parametrize("name", ["inspection:hub", "inspection:checklists", "inspection:setup"])
def test_every_tab_renders_for_each_sport(host_client, tournament, soccer, rescue, name, sport):
    response = host_client.get(url(name, tournament, sport))
    assert response.status_code == 200
    assert tab_labels(response)[:3] == ["Inspections", "Checklists", "Setup"]


def test_modules_tab_is_soccer_only(host_client, tournament, soccer, rescue):
    soccer_tabs = tab_labels(host_client.get(url("inspection:hub", tournament, "soccer")))
    rescue_tabs = tab_labels(host_client.get(url("inspection:hub", tournament, "rescue")))
    assert soccer_tabs[-1] == "Modules"
    assert "Modules" not in rescue_tabs


def test_modules_page_is_a_tab_of_the_hub(host_client, tournament, soccer):
    response = host_client.get(url("soccer:inspection_modules", tournament, "soccer"))
    assert response.status_code == 200
    assert tab_labels(response) == ["Inspections", "Checklists", "Setup", "Modules"]
    active = [tab for tab in response.context["tabs"] if tab["active"]]
    assert [tab["label"] for tab in active] == ["Modules"]


def test_an_inspector_reaches_the_hub_and_modules(client_for, tournament, soccer):
    client = client_for("soccer.inspector")
    assert client.get(url("inspection:setup", tournament)).status_code == 403
    assert client.get(url("inspection:checklists", tournament)).status_code == 403
    hub = client.get(url("inspection:hub", tournament, "soccer"))
    assert hub.status_code == 200
    assert tab_labels(hub) == ["Inspections", "Modules"]
    response = client.get(url("soccer:inspection_modules", tournament))
    assert response.status_code == 200
    assert tab_labels(response) == ["Inspections", "Modules"]


def test_setup_lists_only_the_sports_leagues(host_client, tournament, soccer, rescue):
    response = host_client.get(url("inspection:setup", tournament, "rescue"))
    assert [b["league"].abbrev for b in response.context["blocks"]] == ["RL"]
    response = host_client.get(url("inspection:setup", tournament, "soccer"))
    assert [b["league"].abbrev for b in response.context["blocks"]] == ["SV"]


def test_setup_saves_robots_per_team_and_on_missing(host_client, tournament, soccer):
    LeagueInspectionFactory(league=soccer, robots_per_team=2)
    target = url("inspection:setup", tournament, "soccer")
    response = host_client.post(
        target, {"action": "save_robots", "robots__SV": "3", "on_missing__SV": "warn"}
    )
    assert response.status_code == 302
    assert response["Location"] == target
    profile = LeagueInspection.objects.get(league=soccer)
    assert (profile.robots_per_team, profile.on_missing) == (3, "warn")


def test_setup_keeps_a_rescue_league_at_one_robot(host_client, tournament, rescue):
    LeagueInspectionFactory(league=rescue, robots_per_team=1, mode=None)
    host_client.post(
        url("inspection:setup", tournament, "rescue"),
        {"action": "save_robots", "robots__RL": "4", "on_missing__RL": "ignore"},
    )
    profile = LeagueInspection.objects.get(league=rescue)
    assert (profile.robots_per_team, profile.on_missing) == (1, "ignore")


def test_checklists_tab_follows_the_sport_filter(host_client, tournament, soccer):
    ChecklistTemplateFactory(tournament=tournament, name="Weight check", sport="soccer")
    ChecklistTemplateFactory(tournament=tournament, name="Maze check", sport="rescue")
    ChecklistTemplateFactory(tournament=None, name="Lib soccer", sport="soccer")
    ChecklistTemplateFactory(tournament=None, name="Lib rescue", sport="rescue")

    def names(response):
        return (
            [r["checklist"].name for r in response.context["checklists"]],
            [r["row"].name for r in response.context["library"]],
        )

    rescue = host_client.get(url("inspection:checklists", tournament, "rescue"))
    assert names(rescue) == (["Maze check"], ["Lib rescue"])
    assert "sport=rescue" in rescue.content.decode()
    assert names(host_client.get(url("inspection:checklists", tournament, "soccer"))) == (
        ["Weight check"],
        ["Lib soccer"],
    )
    both = host_client.get(url("inspection:checklists", tournament))
    assert names(both) == (["Maze check", "Weight check"], ["Lib rescue", "Lib soccer"])


def test_the_count_is_the_tournament_cards_rows(host_client, tournament, soccer):
    ChecklistTemplateFactory(tournament=tournament, name="Weight check", sport="soccer")
    ChecklistTemplateFactory(tournament=None, name="Lib soccer", sport="soccer")
    response = host_client.get(url("inspection:checklists", tournament, "soccer"))
    assert response.context["count_label"] == "1 checklist"


def test_onstage_is_not_in_the_hub(client_for, tournament, soccer):
    LeagueFactory(tournament=tournament, abbrev="OS", league_type="onstage")
    client = client_for("onstage.committee")
    for name in ("inspection:hub", "inspection:checklists", "inspection:setup"):
        assert client.get(url(name, tournament)).status_code == 403
    host = client_for("host")
    assert [
        b["league"].abbrev for b in host.get(url("inspection:setup", tournament)).context["blocks"]
    ] == ["SV"]
    assert host.get(url("inspection:hub", tournament, "onstage")).context["sport"] == ""


def test_checklist_create_and_edit_return_to_the_sports_list(host_client, tournament, soccer):
    response = host_client.post(
        url("inspection:checklists", tournament, "soccer"),
        {"action": "create", "name": "Mine", "league_type": "soccer"},
    )
    assert response.status_code == 302
    assert response["Location"].endswith("?sport=soccer")
    page = host_client.get(response["Location"]).content.decode()
    assert url("inspection:checklists", tournament, "soccer") in page


def _team_in(league, name):
    team = TeamFactory(league=league, name=name)
    RobotFactory(team=team, number=1)
    return team


def test_inspector_default_filter_is_due_today(client_for, tournament, soccer):
    LeagueInspectionFactory(league=soccer, robots_per_team=1, mode="once")
    point = InspectionPoint.objects.get(league=soccer)
    todo = _team_in(soccer, "Needs it")
    done = _team_in(soccer, "Has it")
    InspectionFactory(robot=done.robots.get(), point=point)
    client = client_for("soccer.inspector")

    response = client.get(url("inspection:hub", tournament, "soccer"))
    assert [row.team.name for row in response.context["rows"]] == ["Needs it"]
    assert response.context["state"].values["due"] == "1"
    assert todo.name in response.content.decode()

    # Unticking Due today is a choice: the request names the fields, so everybody shows.
    everyone = client.get(url("inspection:hub", tournament, "soccer") + "&q=&due=")
    assert sorted(row.team.name for row in everyone.context["rows"]) == ["Has it", "Needs it"]


def test_host_default_shows_every_team(host_client, tournament, soccer):
    LeagueInspectionFactory(league=soccer, robots_per_team=1, mode="once")
    _team_in(soccer, "Alpha")
    response = host_client.get(url("inspection:hub", tournament, "soccer"))
    assert [row.team.name for row in response.context["rows"]] == ["Alpha"]


def test_an_inspector_sees_only_their_sport(client_for, tournament, soccer, rescue):
    for league in (soccer, rescue):
        LeagueInspectionFactory(league=league, robots_per_team=1, mode="once")
    _team_in(soccer, "Soccer team")
    _team_in(rescue, "Rescue team")
    client = client_for("soccer.inspector")
    both = client.get(url("inspection:hub", tournament))
    assert [row.team.name for row in both.context["rows"]] == ["Soccer team"]
    assert client.get(url("inspection:hub", tournament, "rescue")).status_code == 403


def test_league_without_points_not_listed(host_client, tournament, soccer, rescue):
    LeagueInspectionFactory(league=soccer, robots_per_team=1, mode=None)
    LeagueInspectionFactory(league=rescue, robots_per_team=1, mode="once")
    _team_in(soccer, "No points")
    _team_in(rescue, "With points")
    response = host_client.get(url("inspection:hub", tournament))
    assert [row.team.name for row in response.context["rows"]] == ["With points"]
    labels = [label for _, options in response.context["league_groups"] for _, label in options]
    assert not any("Soccer Vision" in str(label) for label in labels)


def test_rescue_single_robot_has_no_picker(host_client, tournament, rescue):
    LeagueInspectionFactory(league=rescue, robots_per_team=1, mode="once")
    _team_in(rescue, "Solo")
    page = host_client.get(url("inspection:hub", tournament, "rescue")).content.decode()
    assert "Solo" in page and "Robot 1" not in page


def test_soccer_tab_has_the_scan_box_and_inspect_link(host_client, tournament, soccer):
    LeagueInspectionFactory(league=soccer, robots_per_team=2, mode="once")
    _team_in(soccer, "Alpha")
    page = host_client.get(url("inspection:hub", tournament, "soccer")).content.decode()
    assert 'name="mac_address"' in page
    assert "Inspect</a>" in page and "Robot 1" in page


def test_a_rescue_committee_cannot_reach_the_soccer_checklists(
    client_for, tournament, soccer, rescue
):
    soccer_list = ChecklistTemplateFactory(tournament=tournament, name="Weight", sport="soccer")
    rescue_list = ChecklistTemplateFactory(tournament=tournament, name="Maze", sport="rescue")
    committee = client_for("rescue.committee")
    assert committee.get(url("inspection:checklists", tournament, "soccer")).status_code == 403
    mine = committee.get(url("inspection:checklists", tournament))
    assert [r["checklist"].name for r in mine.context["checklists"]] == ["Maze"]
    soccer_edit = url("inspection:checklist_edit", tournament, pk=soccer_list.pk)
    # Reading another sport's checklist stays open (to copy or assign it); changing it does not.
    page = committee.get(soccer_edit)
    assert page.status_code == 200 and page.context["can_change"] is False
    assert committee.post(soccer_edit, {}).status_code == 403
    assert committee.get(url("inspection:checklist_edit", tournament, pk=rescue_list.pk)).context[
        "can_change"
    ]
    delete = url("inspection:checklist_delete", tournament, pk=soccer_list.pk)
    assert committee.post(delete, {}).status_code == 403


def test_a_rescue_committee_cannot_create_or_copy_a_soccer_checklist(
    client_for, tournament, soccer, rescue
):
    library = ChecklistTemplateFactory(tournament=None, name="Lib soccer", sport="soccer")
    committee = client_for("rescue.committee")
    page = url("inspection:checklists", tournament)
    made = committee.post(page, {"action": "create", "name": "Sneaky", "league_type": "soccer"})
    assert made.status_code == 403
    copied = committee.post(page, {"action": "copy", "checklist": library.pk})
    assert copied.status_code == 302
    assert not ChecklistTemplate.objects.filter(tournament=tournament).exists()


def test_a_scanned_module_opens_its_robot_or_says_why_not(host_client, tournament, soccer):
    from soccer.models import Module

    LeagueInspectionFactory(league=soccer, robots_per_team=2, mode="once")
    team = _team_in(soccer, "Alpha")
    robot = team.robots.get()
    Module.objects.create(
        tournament=tournament, mac_address="AA:BB:CC:DD:EE:FF", robot=robot, team=team
    )
    hub = url("inspection:hub", tournament)
    found = host_client.get(hub + "?mac_address=AA:BB:CC:DD:EE:FF")
    assert found.status_code == 302
    assert found["Location"].endswith(f"/teams/{team.pk}/robots/1/")
    missing = host_client.get(hub + "?mac_address=11:22:33:44:55:66", follow=True)
    assert "No registered module" in missing.content.decode()
