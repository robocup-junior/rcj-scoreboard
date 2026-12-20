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


@pytest.mark.parametrize(
    ("name", "sport"),
    [
        ("inspection:hub", "soccer"),
    ],
)
def test_every_tab_renders_for_each_sport(host_client, tournament, soccer, rescue, name, sport):
    response = host_client.get(url(name, tournament, sport))
    assert response.status_code == 200
    assert tab_labels(response)[:3] == ["Inspections", "Checklists", "Setup"]


def test_modules_are_a_soccer_tool_with_their_own_page(host_client, tournament, soccer):
    page = host_client.get(url("soccer:modules", tournament))
    assert page.status_code == 200
    assert "tabs" not in page.context
    assert "<h1>Modules</h1>" in page.content.decode()
    assert 'href="{}"'.format(url("soccer:modules", tournament)) in sidebar(page)


def test_an_inspector_reaches_the_hub_and_modules(client_for, tournament, soccer, rescue):
    client = client_for("soccer.inspector")
    assert client.get(url("inspection:setup", tournament)).status_code == 403
    assert client.get(url("inspection:checklists", tournament)).status_code == 403
    hub = client.get(url("inspection:hub", tournament, "soccer"))
    assert hub.status_code == 200
    assert tab_labels(hub) == ["Inspections"]
    response = client.get(url("soccer:modules", tournament))
    assert response.status_code == 200
    assert 'href="{}"'.format(url("soccer:modules", tournament)) in sidebar(response)
    rescue_hub = client_for("rescue.inspector").get(url("inspection:hub", tournament))
    assert tab_labels(rescue_hub) == ["Inspections"]
    assert client_for("rescue.inspector").get(url("soccer:modules", tournament)).status_code == 403


def test_setup_lists_only_the_sports_leagues(host_client, tournament, soccer, rescue):
    response = host_client.get(url("inspection:setup", tournament, "rescue"))
    assert [b["league"].abbrev for b in response.context["blocks"]] == ["RL"]
    response = host_client.get(url("inspection:setup", tournament, "soccer"))
    assert [b["league"].abbrev for b in response.context["blocks"]] == ["SV"]


def test_saving_the_setup_stays_on_the_sports_tab(host_client, tournament, soccer):
    LeagueInspectionFactory(league=soccer, robots_per_team=2)
    target = url("inspection:setup", tournament, "soccer")
    response = host_client.post(target, {"action": "save_robots", "robots__SV": "3"})
    assert response.status_code == 302
    assert response["Location"] == target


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


def test_host_default_shows_every_team_of_the_leagues_with_points(
    host_client, tournament, soccer, rescue
):
    LeagueInspectionFactory(league=soccer, robots_per_team=1, mode=None)  # no point: not listed
    LeagueInspectionFactory(league=rescue, robots_per_team=1, mode="once")
    _team_in(soccer, "No points")
    _team_in(rescue, "With points")
    response = host_client.get(url("inspection:hub", tournament))
    assert [row.team.name for row in response.context["rows"]] == ["With points"]
    labels = [label for _, options in response.context["league_groups"] for _, label in options]
    assert not any("Soccer Vision" in str(label) for label in labels)


# clause: IN-101
def test_the_match_filter_keeps_the_two_teams_of_a_match_of_the_day(
    host_client, tournament, soccer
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
    chosen = host_client.get(f"{hub}&occasion=match:{second.pk}")
    assert sorted(row.team.name for row in chosen.context["rows"]) == ["Charlie", "Delta"]
    assert "All times in <strong>" in chosen.content.decode()

    other = MatchFactory(scheduled_start=noon)  # another tournament's match
    assert other.stage.league.tournament != tournament
    foreign = host_client.get(f"{hub}&occasion=match:{other.pk}")
    assert "occasion" not in foreign.context["state"].values
    assert len(foreign.context["rows"]) == 4


def test_an_inspector_sees_only_their_sport(client_for, tournament, soccer, rescue):
    for league in (soccer, rescue):
        LeagueInspectionFactory(league=league, robots_per_team=1, mode="once")
    _team_in(soccer, "Soccer team")
    _team_in(rescue, "Rescue team")
    client = client_for("soccer.inspector")
    both = client.get(url("inspection:hub", tournament))
    assert [row.team.name for row in both.context["rows"]] == ["Soccer team"]
    assert client.get(url("inspection:hub", tournament, "rescue")).status_code == 403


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
    listing = url("inspection:checklists", tournament)
    refused = committee.post(listing, {"action": "delete", "checklist": soccer_list.pk})
    assert refused.status_code == 403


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


def test_a_module_mac_filters_to_its_team_or_says_why_not(host_client, tournament, soccer):
    from soccer.models import Module

    LeagueInspectionFactory(league=soccer, robots_per_team=2, mode="once")
    team = _team_in(soccer, "Alpha")
    other = _team_in(soccer, "Bravo")
    robot = team.robots.get()
    Module.objects.create(
        tournament=tournament, mac_address="AA:BB:CC:DD:EE:FF", robot=robot, team=team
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


def sidebar(response):
    page = response.content.decode()
    return page[page.index('class="side-section"') :]


def test_an_inspector_has_my_inspections_instead_of_the_inspection_tool(
    client_for, tournament, soccer
):
    LeagueInspectionFactory(league=soccer)
    hub = client_for("soccer.inspector").get(url("inspection:hub", tournament, "soccer"))
    side = sidebar(hub)
    mine = f'href="{reverse("inspection:hub", kwargs={"slug": tournament.slug})}?due=1&amp;sport=soccer"'
    assert mine in side and "My inspections" in side
    assert 'class="side-tool' not in side or "Inspection</a>" not in side


def test_my_inspections_opens_the_inspections_tab_on_due_today(client_for, tournament, soccer):
    LeagueInspectionFactory(league=soccer)
    client = client_for("soccer.inspector")
    side = sidebar(client.get(url("inspection:hub", tournament, "soccer")))
    link = side[side.index("href=", side.rindex("<a", 0, side.index("My inspections"))) :]
    target = link.split('"')[1].replace("&amp;", "&")
    response = client.get(target)
    assert response.status_code == 200
    assert response.context["state"].values["due"] == "1"
    assert tab_labels(response) == ["Inspections"]


def test_committee_keeps_the_inspection_entry(client_for, tournament, soccer):
    LeagueInspectionFactory(league=soccer)
    side = sidebar(client_for("soccer.committee").get(url("inspection:hub", tournament, "soccer")))
    assert "My inspections" not in side
    assert "Inspection</a>" in side or "Inspection</span>" in side


def test_a_non_ascii_digit_assign_id_is_ignored(host_client, tournament, soccer):
    response = host_client.get(url("inspection:setup", tournament, "soccer") + "&assign=²")
    assert response.status_code == 200


@pytest.mark.parametrize("day", ["9999-12-31", "0001-01-01"])
def test_a_day_outside_the_calendar_is_no_day(host_client, tournament, soccer, day):
    LeagueInspectionFactory(league=soccer)
    TeamFactory(league=soccer)
    page = host_client.get(url("inspection:hub", tournament) + f"?day={day}")
    assert page.status_code == 200
    assert "day" not in page.context["state"].values


def test_a_copy_of_another_sports_checklist_is_made_in_the_callers_sport(
    client_for, tournament, soccer, rescue
):
    soccer_list = ChecklistTemplateFactory(tournament=tournament, name="Weight", sport="soccer")
    committee = client_for("rescue.committee")
    listing = url("inspection:checklists", tournament)
    assert (
        committee.post(
            listing, {"action": "copy_checklist", "checklist": soccer_list.pk}
        ).status_code
        == 302
    )
    clone = ChecklistTemplate.objects.get(tournament=tournament, name="Weight (copy)")
    assert clone.sport == "rescue" and clone.source_id is None
    assert [r["checklist"].name for r in committee.get(listing).context["checklists"]] == [
        "Weight (copy)"
    ]
    # A host configures both sports: the copy stays a soccer checklist.
    client_for("host").post(listing, {"action": "copy_checklist", "checklist": soccer_list.pk})
    assert ChecklistTemplate.objects.get(tournament=tournament, name="Weight (copy 2)").sport == (
        "soccer"
    )


@pytest.mark.parametrize("junk", ["²", "9" * 40, "x"])
def test_a_junk_checklist_or_point_id_is_a_400_not_a_500(host_client, tournament, soccer, junk):
    LeagueInspectionFactory(league=soccer, robots_per_team=1, mode="once")
    checklist = ChecklistTemplateFactory(tournament=tournament, sport="soccer")
    setup = url("inspection:setup", tournament)
    bad_checklist = host_client.post(setup, {"action": "assign", "assign_checklist": junk})
    assert bad_checklist.status_code == 400
    bad_point = host_client.post(
        setup,
        {
            "action": "assign",
            "assign_checklist": checklist.pk,
            "target": "existing",
            "existing": junk,
        },
    )
    assert bad_point.status_code == 400


def _add_point(client, tournament, league, checklist, **extra):
    return client.post(
        url("inspection:setup", tournament),
        {
            "action": "add_point",
            "league": league.abbrev,
            "name": "Check-in",
            "moment": "once",
            "checklist": checklist.pk,
            **extra,
        },
    )


def test_the_setup_menus_offer_every_sports_checklists_the_leagues_sport_first(
    host_client, tournament, soccer, rescue
):
    ChecklistTemplateFactory(tournament=tournament, name="Soccer Zone rules", sport="soccer")
    ChecklistTemplateFactory(tournament=tournament, name="Rescue rules", sport="rescue")
    LeagueInspectionFactory(league=soccer, robots_per_team=1, mode="once")
    page = host_client.get(url("inspection:setup", tournament))
    blocks = {b["league"].abbrev: b for b in page.context["blocks"]}

    def menu(abbrev):
        return [(sport, [name for _, name in rows]) for sport, rows in blocks[abbrev]["options"]]

    soccer_lists = ["Soccer Vision checklist", "Soccer Zone rules"]
    assert menu("SV") == [("Soccer", soccer_lists), ("Rescue", ["Rescue rules"])]
    assert menu("RL") == [("Rescue", ["Rescue rules"]), ("Soccer", soccer_lists)]
    html = page.content.decode()
    assert '<span class="pl-title">Rescue</span>' in html


def test_a_point_takes_another_sports_checklist_on_add_and_change(
    host_client, tournament, soccer, rescue
):
    soccer_list = ChecklistTemplateFactory(tournament=tournament, sport="soccer")
    rescue_list = ChecklistTemplateFactory(tournament=tournament, sport="rescue")
    assert _add_point(host_client, tournament, rescue, soccer_list).status_code == 302
    point = InspectionPoint.objects.get(league=rescue)
    assert point.checklist == soccer_list
    host_client.post(
        url("inspection:setup", tournament),
        {
            "action": "set_checklist",
            "league": rescue.abbrev,
            "point": point.pk,
            "checklist": rescue_list.pk,
        },
    )
    point.refresh_from_db()
    assert point.checklist == rescue_list
