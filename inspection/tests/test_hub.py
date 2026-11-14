"""The inspection hub: its tabs per sport, the pages moved into it, and the setup it saves."""

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory
from inspection.models import LeagueInspection
from inspection.tests.factories import ChecklistTemplateFactory, LeagueInspectionFactory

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
