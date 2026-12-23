"""The inspection hub: its tabs per sport, the pages moved into it, and the setup it saves."""

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, TeamFactory
from inspection.models import ChecklistTemplate, InspectionPoint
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


def _team_in(league, name):
    team = TeamFactory(league=league, name=name)
    RobotFactory(team=team, number=1)
    return team


def sidebar(response):
    page = response.content.decode()
    return page[page.index('class="side-section"') :]


@pytest.mark.sweep
def test_the_hub_tabs_lists_and_default_view_of_a_host(
    host_client, client_for, tournament, soccer, rescue
):
    """Slow on purpose: one tournament with both sports serves the host's tabs, the setup and
    checklist lists per sport, the default team list and the sports a role cannot reach."""
    response = host_client.get(url("inspection:hub", tournament, "soccer"))
    assert response.status_code == 200
    assert tab_labels(response)[:3] == ["Inspections", "Checklists", "Setup"]

    # Setup lists only the sport's leagues.
    response = host_client.get(url("inspection:setup", tournament, "rescue"))
    assert [b["league"].abbrev for b in response.context["blocks"]] == ["RL"]
    response = host_client.get(url("inspection:setup", tournament, "soccer"))
    assert [b["league"].abbrev for b in response.context["blocks"]] == ["SV"]

    # The checklists tab follows the sport filter; the count is the tournament card's rows.
    ChecklistTemplateFactory(tournament=tournament, name="Weight check", sport="soccer")
    ChecklistTemplateFactory(tournament=tournament, name="Maze check", sport="rescue")
    ChecklistTemplateFactory(tournament=None, name="Lib soccer", sport="soccer")
    ChecklistTemplateFactory(tournament=None, name="Lib rescue", sport="rescue")

    def names(response):
        return (
            [r["checklist"].name for r in response.context["checklists"]],
            [r["row"].name for r in response.context["library"]],
        )

    rescue_list = host_client.get(url("inspection:checklists", tournament, "rescue"))
    assert names(rescue_list) == (["Maze check"], ["Lib rescue"])
    assert "sport=rescue" in rescue_list.content.decode()
    soccer_list = host_client.get(url("inspection:checklists", tournament, "soccer"))
    assert names(soccer_list) == (["Weight check"], ["Lib soccer"])
    assert soccer_list.context["count_label"] == "1 checklist"
    both = host_client.get(url("inspection:checklists", tournament))
    assert names(both) == (["Maze check", "Weight check"], ["Lib rescue", "Lib soccer"])

    # Creating a checklist returns to the sport's list.
    response = host_client.post(
        url("inspection:checklists", tournament, "soccer"),
        {"action": "create", "name": "Mine", "league_type": "soccer"},
    )
    assert response.status_code == 302
    assert response["Location"].endswith("?sport=soccer")

    # The default list of a host: every team of the leagues with points.
    LeagueInspectionFactory(league=soccer, robots_per_team=1, mode=None)  # no point: not listed
    LeagueInspectionFactory(league=rescue, robots_per_team=1, mode="once")
    _team_in(soccer, "No points")
    _team_in(rescue, "With points")
    response = host_client.get(url("inspection:hub", tournament))
    assert [row.team.name for row in response.context["rows"]] == ["With points"]
    labels = [label for _, options in response.context["league_groups"] for _, label in options]
    assert not any("Soccer Vision" in str(label) for label in labels)

    # Onstage is not in the hub.
    LeagueFactory(tournament=tournament, abbrev="OS", league_type="onstage")
    onstage = client_for("onstage.committee")
    for name in ("inspection:hub", "inspection:checklists", "inspection:setup"):
        assert onstage.get(url(name, tournament)).status_code == 403
    blocks = client_for("host").get(url("inspection:setup", tournament)).context["blocks"]
    assert "OS" not in [b["league"].abbrev for b in blocks]
    host = client_for("host")
    assert host.get(url("inspection:hub", tournament, "onstage")).context["sport"] == ""


def test_the_setup_and_hub_filters_of_a_host_take_junk_input(
    host_client, tournament, soccer, rescue
):
    """Slow on purpose: one league with a point serves the setup menus, saving, junk ids and
    filters, and the module MAC lookup."""
    from soccer.models import Module

    ChecklistTemplateFactory(tournament=tournament, name="Soccer Zone rules", sport="soccer")
    ChecklistTemplateFactory(tournament=tournament, name="Rescue rules", sport="rescue")
    LeagueInspectionFactory(league=soccer, robots_per_team=2, mode="once")

    # The setup menus offer every sport's checklists, the league's sport first.
    page = host_client.get(url("inspection:setup", tournament))
    blocks = {b["league"].abbrev: b for b in page.context["blocks"]}

    def menu(abbrev):
        return [(sport, [name for _, name in rows]) for sport, rows in blocks[abbrev]["options"]]

    soccer_lists = ["Soccer Vision checklist", "Soccer Zone rules"]
    assert menu("SV") == [("Soccer", soccer_lists), ("Rescue", ["Rescue rules"])]
    assert menu("RL") == [("Rescue", ["Rescue rules"]), ("Soccer", soccer_lists)]
    assert '<span class="pl-title">Rescue</span>' in page.content.decode()

    # Junk ids are a 400 (or ignored), not a 500.
    checklist = ChecklistTemplateFactory(tournament=tournament, sport="soccer")
    setup = url("inspection:setup", tournament)
    for junk in ("²", "9" * 40):
        bad = host_client.post(setup, {"action": "assign", "assign_checklist": junk})
        assert bad.status_code == 400, junk
        bad = host_client.post(
            setup,
            {
                "action": "assign",
                "assign_checklist": checklist.pk,
                "target": "existing",
                "existing": junk,
            },
        )
        assert bad.status_code == 400, junk
    soccer_setup = url("inspection:setup", tournament, "soccer")
    assert host_client.get(soccer_setup + "&assign=²").status_code == 200

    # A day outside the calendar is no day.
    TeamFactory(league=soccer)
    for day in ("9999-12-31", "0001-01-01"):
        page = host_client.get(url("inspection:hub", tournament) + f"?day={day}")
        assert page.status_code == 200, day
        assert "day" not in page.context["state"].values

    # A module's MAC filters to its team or says why not.
    team = _team_in(soccer, "Alpha")
    other = _team_in(soccer, "Bravo")
    Module.objects.create(
        tournament=tournament, mac_address="AA:BB:CC:DD:EE:FF", robot=team.robots.get(), team=team
    )
    hub = url("inspection:hub", tournament)
    found = host_client.get(hub + "?mac=AA:BB:CC:DD:EE:FF")
    assert found.status_code == 200
    page = found.content.decode()
    assert f'data-team="{team.pk}"' in page and f'data-team="{other.pk}"' not in page
    missing = host_client.get(hub + "?mac=11:22:33:44:55:66")
    assert missing.status_code == 200  # no redirect
    page = missing.content.decode()
    assert "No registered module with MAC 11:22:33:44:55:66." in page
    assert "data-team=" not in page

    # Saving the setup stays on the sport's tab.
    response = host_client.post(soccer_setup, {"action": "save_robots", "robots__SV": "3"})
    assert response.status_code == 302
    assert response["Location"] == soccer_setup


@pytest.mark.sweep
def test_an_inspector_sees_only_their_sport_and_a_committee_keeps_the_inspection_entry(
    client_for, tournament, soccer, rescue
):
    """Slow on purpose: one world with both sports and teams serves the inspector's gates, list
    and sidebar, and the committee's sidebar."""
    for league in (soccer, rescue):
        LeagueInspectionFactory(league=league, robots_per_team=1, mode="once")
    point = InspectionPoint.objects.get(league=soccer)
    todo = _team_in(soccer, "Needs it")
    done = _team_in(soccer, "Has it")
    _team_in(rescue, "Rescue team")
    InspectionFactory(robot=done.robots.get(), point=point)
    client = client_for("soccer.inspector")
    assert client.get(url("inspection:setup", tournament)).status_code == 403
    assert client.get(url("inspection:checklists", tournament)).status_code == 403
    assert client.get(url("inspection:hub", tournament, "rescue")).status_code == 403

    hub = client.get(url("inspection:hub", tournament, "soccer"))
    assert hub.status_code == 200
    assert tab_labels(hub) == ["Inspections"]
    # The default filter is due today, within their sport.
    assert [row.team.name for row in hub.context["rows"]] == ["Needs it"]
    assert hub.context["state"].values["due"] == "1"
    assert todo.name in hub.content.decode()
    both = client.get(url("inspection:hub", tournament))
    assert [row.team.name for row in both.context["rows"]] == ["Needs it"]
    # Unticking Due today is a choice: the request names the fields, so everybody shows.
    everyone = client.get(url("inspection:hub", tournament, "soccer") + "&q=&due=")
    assert sorted(row.team.name for row in everyone.context["rows"]) == ["Has it", "Needs it"]

    modules = client.get(url("soccer:modules", tournament))
    assert modules.status_code == 200
    assert "tabs" not in modules.context  # modules are a soccer tool with their own page
    assert "<h1>Modules</h1>" in modules.content.decode()
    assert 'href="{}"'.format(url("soccer:modules", tournament)) in sidebar(modules)
    rescue_hub = client_for("rescue.inspector").get(url("inspection:hub", tournament))
    assert tab_labels(rescue_hub) == ["Inspections"]
    assert client_for("rescue.inspector").get(url("soccer:modules", tournament)).status_code == 403

    # "My inspections" replaces the inspection tool and opens the tab on Due today.
    side = sidebar(hub)
    mine = f'href="{reverse("inspection:hub", kwargs={"slug": tournament.slug})}?due=1&amp;sport=soccer"'
    assert mine in side and "My inspections" in side
    assert 'class="side-tool' not in side or "Inspection</a>" not in side
    link = side[side.index("href=", side.rindex("<a", 0, side.index("My inspections"))) :]
    target = link.split('"')[1].replace("&amp;", "&")
    response = client.get(target)
    assert response.status_code == 200
    assert response.context["state"].values["due"] == "1"
    assert tab_labels(response) == ["Inspections"]

    side = sidebar(client_for("soccer.committee").get(url("inspection:hub", tournament, "soccer")))
    assert "My inspections" not in side
    assert "Inspection</a>" in side or "Inspection</span>" in side


# clause: IN-101
def test_the_match_filter_keeps_the_two_teams_of_a_match_of_the_day(
    host_client, client_for, tournament, soccer, rescue
):
    import datetime

    from core.models import tournament_tz
    from core.tests.factories import StageFactory
    from inspection.service import tournament_today
    from soccer.tests.factories import MatchFactory

    LeagueInspectionFactory(league=soccer, robots_per_team=1, mode="every_game")
    stage = StageFactory(league=soccer, name="Round 1", stage_type="round_robin")
    noon = datetime.datetime.combine(
        tournament_today(tournament), datetime.time(12), tzinfo=tournament_tz(tournament)
    )
    first, second = (
        MatchFactory(
            stage=stage,
            home_team=_team_in(soccer, home),
            away_team=_team_in(soccer, away),
            scheduled_start=noon + datetime.timedelta(hours=hours),
        )
        for home, away, hours in (("Alpha", "Bravo", 0), ("Charlie", "Delta", 1))
    )
    hub = url("inspection:hub", tournament, "soccer")
    response = host_client.get(hub)
    assert response.context["occasion_label"] == "Match"
    assert [key for key, _ in response.context["occasion_choices"]] == [
        f"match:{first.pk}",
        f"match:{second.pk}",
    ]

    other = MatchFactory(scheduled_start=noon)  # another tournament's match
    assert other.stage.league.tournament != tournament
    foreign = host_client.get(f"{hub}&occasion=match:{other.pk}")
    assert "occasion" not in foreign.context["state"].values
    assert len(foreign.context["rows"]) == 4

    # A match of a league the caller does not inspect is not a filter either (nor named).
    LeagueInspectionFactory(league=rescue, robots_per_team=1, mode="every_game")
    rescue_hub = url("inspection:hub", tournament, "rescue")
    other_sport = client_for("rescue.committee").get(f"{rescue_hub}&occasion=match:{first.pk}")
    assert "occasion" not in other_sport.context["state"].values
    assert other_sport.context["occasion_choices"] == []


def test_a_rescue_committee_is_kept_to_its_sports_checklists(
    client_for, tournament, soccer, rescue
):
    """Slow on purpose: one world serves the committee's reach, create, copy, and the copy a
    host makes."""
    soccer_list = ChecklistTemplateFactory(tournament=tournament, name="Weight", sport="soccer")
    rescue_list = ChecklistTemplateFactory(tournament=tournament, name="Maze", sport="rescue")
    library = ChecklistTemplateFactory(tournament=None, name="Lib soccer", sport="soccer")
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
    listing = url("inspection:checklists", tournament)
    refused = committee.post(listing, {"action": "delete", "checklist": soccer_list.pk})
    assert refused.status_code == 403
    made = committee.post(listing, {"action": "create", "name": "Sneaky", "league_type": "soccer"})
    assert made.status_code == 403
    copied = committee.post(listing, {"action": "copy", "checklist": library.pk})
    assert copied.status_code == 302
    assert not ChecklistTemplate.objects.filter(
        tournament=tournament, name__in=["Sneaky", "Lib soccer"]
    ).exists()

    # A copy of another sport's checklist is made in the caller's sport.
    assert (
        committee.post(
            listing, {"action": "copy_checklist", "checklist": soccer_list.pk}
        ).status_code
        == 302
    )
    clone = ChecklistTemplate.objects.get(tournament=tournament, name="Weight (copy)")
    assert clone.sport == "rescue" and clone.source_id is None
    assert [r["checklist"].name for r in committee.get(listing).context["checklists"]] == [
        "Maze",
        "Weight (copy)",
    ]
    # A host configures both sports: the copy stays a soccer checklist.
    client_for("host").post(listing, {"action": "copy_checklist", "checklist": soccer_list.pk})
    assert ChecklistTemplate.objects.get(tournament=tournament, name="Weight (copy 2)").sport == (
        "soccer"
    )
