"""Inspection settings (W3-C1, INSB): one block per league, its robots per team and its points;
adding, changing the checklist of and removing a point, with the red confirmation when records
exist. The Rescue and OnStage leagues have the same page (TP-03: inspection stays universal)."""

import re

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import StaffGrant
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from inspection.checklists import seed_checklist
from inspection.models import Inspection, InspectionPoint, LeagueInspection
from inspection.tests.factories import InspectionFactory, LeagueInspectionFactory, RobotFactory
from soccer.tests.test_inspection_views import FULL_PASS, robot_url

pytestmark = pytest.mark.django_db


def settings_url(tournament):
    return reverse("tournament:setup_inspection", kwargs={"slug": tournament.slug})


def command(client, tournament, **data):
    return client.post(settings_url(tournament), data)


def texts(response):
    return [str(m) for m in get_messages(response.wsgi_request)]


@pytest.fixture
def entry(tournament):
    return seed_checklist(tournament, "entry_sk", "SE checklist")


@pytest.fixture
def infrared(tournament):
    return seed_checklist(tournament, "infrared", "SIR checklist")


def add(client, league, checklist, name="Check-in", moment="once"):
    return command(
        client,
        league.tournament,
        action="add_point",
        league=league.abbrev,
        name=name,
        moment=moment,
        checklist=checklist.pk,
    )


class TestPage:
    def test_one_block_per_league_with_the_drawn_table(self, host_client, league, entry):
        LeagueInspectionFactory(league=league, mode="every_game", robots_per_team=2)
        rescue = LeagueFactory(
            tournament=league.tournament,
            abbrev="RSIM",
            name="Rescue Simulation",
            league_type="rescue",
        )
        page = host_client.get(settings_url(league.tournament)).content.decode()
        assert "IR Infrared" in page and "Robots per team" in page
        assert '<th scope="col">Point</th>' in page and '<th scope="col">When</th>' in page
        assert '<th scope="col">Checklist</th>' in page
        assert "Before each match" in page
        assert f"{rescue.abbrev} {rescue.name}" in page
        assert "No inspection points." in page  # the Rescue league starts with none
        assert page.count("+ Add inspection point") == 2  # universal: Rescue has the button
        assert page.count('name="robots__') == 1  # no robots field while not inspected

    # clause: IN-03.2
    def test_no_inspections_is_the_first_choice(self, host_client, league, entry):
        add(host_client, league, entry)
        page = host_client.get(settings_url(league.tournament)).content.decode()
        selectors = re.findall(r'<select name="checklist"[^>]*>(.*?)</select>', page, re.S)
        assert len(selectors) == 2
        # The add-point form needs a checklist; existing points can be switched off.
        for selector in selectors[:-1]:
            assert re.search(r"<option[^>]*>.*?</option>", selector, re.S).group() == (
                '<option value="none">No inspections</option>'
            )
        assert f'<option value="{entry.pk}" selected>' in selectors[0]

    # clause: IN-03.3
    def test_introduction_has_one_inspection_link(self, host_client, league, entry):
        page = host_client.get(settings_url(league.tournament)).content.decode()
        introduction = re.search(r'<p class="text-muted">(.*?)</p>', page, re.S).group(1)
        inspection_links = re.findall(r'<a href="([^"]*)">Inspection page</a>', introduction)
        assert inspection_links == [settings_url(league.tournament)]

    # clause: INS-16.11c
    def test_the_setup_page_links_to_manage_checklists(self, host_client, league, entry):
        tournament = league.tournament
        page = host_client.get(settings_url(tournament)).content.decode()
        checklists_url = reverse("soccer:inspection_checklists", kwargs={"slug": tournament.slug})
        assert re.findall(r'<a href="([^"]*)">Manage checklists</a>', page) == [checklists_url]
        assert host_client.get(checklists_url).status_code == 200

    # clause: IN-03.4
    def test_each_point_links_to_its_checklist_editor(self, host_client, league, entry, infrared):
        add(host_client, league, entry)
        add(host_client, league, infrared, name="After repairs")
        page = host_client.get(settings_url(league.tournament)).content.decode()
        rows = re.findall(r'<tr data-point="(\d+)">(.*?)</tr>', page, re.S)
        assert len(rows) == 2
        for pk, row in rows:
            point = InspectionPoint.objects.get(pk=pk)
            url = reverse(
                "soccer:inspection_checklist_edit",
                kwargs={
                    "slug": league.tournament.slug,
                    "pk": point.checklist_id,
                },
            )
            assert row.count(f'<a href="{url}">Edit checklist</a>') == 1
            assert host_client.get(url).status_code == 200

    # clause: IN-03.6
    def test_league_blocks_have_no_inspection_desk_links(self, host_client, league, entry):
        other = LeagueFactory(tournament=league.tournament, abbrev="SE")
        for configured in (league, other):
            add(host_client, configured, entry)
        page = host_client.get(settings_url(league.tournament)).content.decode()
        blocks = re.findall(r'<section[^>]*data-league="[^"]+"[^>]*>(.*?)</section>', page, re.S)
        assert len(blocks) == 2
        for block in blocks:
            for configured in (league, other):
                desk_url = reverse(
                    "soccer:inspection_dashboard",
                    kwargs={
                        "slug": league.tournament.slug,
                        "abbrev": configured.abbrev,
                    },
                )
                assert desk_url not in block
                assert "Inspection desk" not in block

    def test_no_per_league_profile_page_and_no_module_registry_link(
        self, host_client, league, entry
    ):
        LeagueInspectionFactory(league=league)
        page = host_client.get(settings_url(league.tournament)).content.decode()
        for gone in ("Inspection profile", "Module registry", "Checklist items", "How often"):
            assert gone not in page

    def test_the_three_wordings_of_when(self, host_client, league, entry):
        page = host_client.get(settings_url(league.tournament)).content.decode()
        for wording in ("once", "every tournament day", "before each match"):
            assert f">{wording}</option>" in page
        for old in ("Once per event", "Once a day", "Before every game"):
            assert old not in page

    def test_the_checklist_options_are_grouped_by_type_with_the_leagues_own_first(
        self, host_client, league, entry
    ):
        seed_checklist(league.tournament, "rescue", "Rescue Line checklist")
        response = host_client.get(settings_url(league.tournament))
        (block,) = response.context["blocks"]
        assert [label for label, _ in block["groups"]] == ["Soccer checklists", "Rescue checklists"]
        rescue_league = LeagueFactory(
            tournament=league.tournament, abbrev="RL", league_type="rescue", name="Rescue Line"
        )
        response = host_client.get(settings_url(league.tournament))
        blocks = {b["league"].abbrev: b for b in response.context["blocks"]}
        assert blocks["RL"]["groups"][0][0] == "Rescue checklists"
        assert blocks["IR"]["groups"][0][0] == "Soccer checklists"
        assert rescue_league.league_type == "rescue"

    def test_a_checklist_used_by_two_leagues_says_so(self, host_client, tournament, league, entry):
        other = LeagueFactory(tournament=tournament, abbrev="SE", name="Soccer Entry")
        add(host_client, league, entry)
        add(host_client, other, entry)
        page = host_client.get(settings_url(tournament)).content.decode()
        assert page.count("used by IR, SE") == 2

    def test_only_the_leagues_the_caller_configures(self, client, tournament, league):
        rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
        user = UserFactory()
        StaffGrant.objects.create(user=user, tournament=tournament, role="soccer.committee")
        client.force_login(user)
        response = client.get(settings_url(tournament))
        assert [b["league"] for b in response.context["blocks"]] == [league]
        assert rescue not in [b["league"] for b in response.context["blocks"]]

    def test_inspectors_may_not_change_the_settings(self, client, tournament, league, entry):
        user = UserFactory()
        StaffGrant.objects.create(user=user, tournament=tournament, role="soccer.inspector")
        client.force_login(user)
        assert client.get(settings_url(tournament)).status_code == 403
        assert add(client, league, entry).status_code == 403
        assert not InspectionPoint.objects.exists()


class TestAddingAPoint:
    def test_the_first_point_makes_the_profile_and_is_the_last_row(
        self, host_client, league, entry
    ):
        response = add(host_client, league, entry)
        assert response.status_code == 302
        point = InspectionPoint.objects.get(league=league)
        assert (point.name, point.moment, point.checklist) == ("Check-in", "once", entry)
        assert LeagueInspection.objects.get(league=league).robots_per_team == 2
        add(host_client, league, entry, name="After repairs", moment="before_each")
        names = list(InspectionPoint.objects.filter(league=league).values_list("name", flat=True))
        assert names == ["Check-in", "After repairs"]

    def test_the_name_is_required_and_the_row_stays_open(self, host_client, league, entry):
        response = add(host_client, league, entry, name="  ")
        assert response.status_code == 200
        page = response.content.decode()
        assert "Give the point a name." in page and '<details class="mt-2" open>' in page
        assert not InspectionPoint.objects.exists()

    def test_names_are_unique_per_league(self, host_client, tournament, league, entry):
        add(host_client, league, entry)
        response = add(host_client, league, entry)
        assert "IR already has a point called Check-in." in response.content.decode()
        assert InspectionPoint.objects.filter(league=league).count() == 1
        other = LeagueFactory(tournament=tournament, abbrev="SE")
        add(host_client, other, entry)  # another league may use the name
        assert InspectionPoint.objects.count() == 2

    def test_a_checklist_of_another_tournament_is_refused(self, host_client, league, entry):
        foreign = seed_checklist(LeagueFactory().tournament, "vision", "Foreign")
        response = add(host_client, league, foreign)
        assert "Pick a checklist." in response.content.decode()
        assert not InspectionPoint.objects.exists()

    def test_only_the_three_moments(self, host_client, league, entry):
        response = add(host_client, league, entry, moment="custom")
        assert "Pick when the point is asked." in response.content.decode()

    def test_a_rescue_league_gets_the_same_row_and_can_be_inspected_end_to_end(
        self, host_client, tournament
    ):
        rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
        checklist = seed_checklist(tournament, "rescue", "Rescue checklist")
        assert add(host_client, rescue, checklist).status_code == 302
        profile = LeagueInspection.objects.get(league=rescue)
        assert (profile.robots_per_team, profile.mode, profile.category) == (1, "once", "rescue")
        team = TeamFactory(league=rescue)
        dashboard = host_client.get(
            reverse("soccer:inspection_dashboard", kwargs={"slug": tournament.slug, "abbrev": "RL"})
        )
        assert dashboard.status_code == 200 and team.name in dashboard.content.decode()
        assert host_client.get(robot_url(team)).status_code == 200
        assert host_client.post(robot_url(team), {"result": "pass"}).status_code == 302
        inspection = Inspection.objects.get(robot__team=team)
        assert inspection.point == InspectionPoint.objects.get(league=rescue)
        assert inspection.checklist_version.checklist == checklist


class TestChangingAChecklist:
    @pytest.fixture
    def point(self, league, entry, host_client):
        add(host_client, league, entry, name="Before each match", moment="before_each")
        return InspectionPoint.objects.get(league=league)

    def change(self, client, point, checklist, **extra):
        return command(
            client,
            point.league.tournament,
            action="set_checklist",
            league=point.league.abbrev,
            point=point.pk,
            checklist=checklist.pk,
            **extra,
        )

    # clause: IN-03.2
    @pytest.mark.parametrize("recorded", [False, True])
    def test_no_inspections_switches_off_the_point_and_preserves_records(
        self, host_client, point, recorded
    ):
        inspection = None
        if recorded:
            inspection = InspectionFactory(
                robot=RobotFactory(team=TeamFactory(league=point.league)), point=point
            )
        payload = dict(
            action="set_checklist", league=point.league.abbrev, point=point.pk, checklist="none"
        )
        response = command(host_client, point.league.tournament, **payload)
        if recorded:
            assert response.status_code == 200
            assert 'data-confirm="remove"' in response.content.decode()
            point.refresh_from_db()
            assert point.active
            response = command(host_client, point.league.tournament, **payload, confirm="1")
            point.refresh_from_db()
            assert not point.active
            inspection.refresh_from_db()
            assert inspection.point == point
        else:
            assert not InspectionPoint.objects.filter(pk=point.pk).exists()
        assert response.status_code == 302
        assert not LeagueInspection.objects.filter(league=point.league).exists()

    def test_without_records_it_is_taken_at_once(self, host_client, point, infrared):
        response = self.change(host_client, point, infrared)
        assert response.status_code == 302
        point.refresh_from_db()
        assert point.checklist == infrared

    def record(self, point):
        robot = RobotFactory(team=TeamFactory(league=point.league), number=1)
        for number in range(14):
            InspectionFactory(
                robot=RobotFactory(team=robot.team, number=number + 2),
                point=point,
                checklist_version=None,
            )

    def test_with_records_the_red_box_asks_first(self, host_client, point, infrared, entry):
        self.record(point)
        response = self.change(host_client, point, infrared)
        assert response.status_code == 200
        page = response.content.decode()
        assert 'role="alert" data-confirm="change"' in page
        assert "has 14 inspections recorded against <em>SE checklist</em>" in page
        assert "They stay as recorded. New inspections use <em>SIR checklist</em>." in page
        assert ">Change checklist</button>" in page and ">Cancel</a>" in page
        point.refresh_from_db()
        assert point.checklist == entry  # nothing changed yet

    def test_confirming_changes_it_and_the_records_stay(self, host_client, point, infrared):
        self.record(point)
        response = self.change(host_client, point, infrared, confirm="1")
        assert response.status_code == 302
        point.refresh_from_db()
        assert point.checklist == infrared
        assert Inspection.objects.filter(point=point).count() == 14

    def test_a_point_whose_league_has_no_records_at_it_is_not_asked(
        self, host_client, point, infrared, league
    ):
        InspectionFactory(robot=RobotFactory(team=TeamFactory(league=league)), point=None)
        assert self.change(host_client, point, infrared).status_code == 302

    def test_the_same_checklist_changes_nothing(self, host_client, point, entry):
        self.record(point)
        assert self.change(host_client, point, entry).status_code == 302


class TestRemovingAPoint:
    @pytest.fixture
    def point(self, league, entry, host_client):
        add(host_client, league, entry)
        return InspectionPoint.objects.get(league=league)

    def remove(self, client, point, **extra):
        return command(
            client,
            point.league.tournament,
            action="remove_point",
            league=point.league.abbrev,
            point=point.pk,
            **extra,
        )

    def test_without_records_it_disappears_at_once_and_so_does_the_profile(
        self, host_client, point, league
    ):
        assert self.remove(host_client, point).status_code == 302
        assert not InspectionPoint.objects.exists()
        assert not LeagueInspection.objects.filter(league=league).exists()

    def test_with_records_the_red_box_asks_and_switching_off_keeps_them(
        self, host_client, point, league
    ):
        inspection = InspectionFactory(
            robot=RobotFactory(team=TeamFactory(league=league)), point=point
        )
        response = self.remove(host_client, point)
        page = response.content.decode()
        assert response.status_code == 200
        assert "has 1 inspection recorded. They stay as recorded; the point is switched off" in page
        assert ">Switch off</button>" in page
        assert InspectionPoint.objects.get(pk=point.pk).active
        assert self.remove(host_client, point, confirm="1").status_code == 302
        point.refresh_from_db()
        assert point.active is False
        inspection.refresh_from_db()
        assert inspection.point == point  # the record keeps its point
        assert not LeagueInspection.objects.filter(league=league).exists()

    def test_a_switched_off_name_can_be_used_again(self, host_client, point, league, entry):
        InspectionFactory(robot=RobotFactory(team=TeamFactory(league=league)), point=point)
        self.remove(host_client, point, confirm="1")
        add(host_client, league, entry)
        assert InspectionPoint.objects.filter(league=league, active=True).count() == 1
        assert InspectionPoint.objects.filter(league=league).count() == 2

    def test_a_point_of_another_league_is_not_found(self, host_client, tournament, point):
        other = LeagueFactory(tournament=tournament, abbrev="SE")
        response = command(
            host_client,
            tournament,
            action="remove_point",
            league=other.abbrev,
            point=point.pk,
        )
        assert response.status_code == 400
        assert InspectionPoint.objects.get(pk=point.pk).active


class TestRobotsPerTeam:
    def save(self, client, tournament, **numbers):
        return command(
            client,
            tournament,
            action="save_robots",
            **{f"robots__{abbrev}": value for abbrev, value in numbers.items()},
        )

    @pytest.mark.parametrize("bad", ["0", "11", "x", ""])
    def test_one_to_ten(self, host_client, league, bad):
        LeagueInspectionFactory(league=league, robots_per_team=2)
        response = self.save(host_client, league.tournament, IR=bad)
        assert any("Not saved: robots per team must be 1 to 10" in t for t in texts(response))
        assert LeagueInspection.objects.get(league=league).robots_per_team == 2

    def test_a_valid_number_is_saved_with_the_summary(self, host_client, league):
        LeagueInspectionFactory(league=league, robots_per_team=2)
        LeagueFactory(tournament=league.tournament, abbrev="NO", name="Nothing")
        response = self.save(host_client, league.tournament, IR=3)
        assert LeagueInspection.objects.get(league=league).robots_per_team == 3
        assert "Inspection saved. 1 of 2 leagues are inspected, 1 with no inspections." in (
            texts(response)
        )

    def test_on_missing_is_saved_next_to_robots(self, host_client, league):
        LeagueInspectionFactory(league=league, robots_per_team=2)
        response = command(
            host_client,
            league.tournament,
            action="save_robots",
            **{"robots__IR": 2, "on_missing__IR": "warn"},
        )
        assert response.status_code == 302
        assert LeagueInspection.objects.get(league=league).on_missing == "warn"

    def test_a_refused_save_keeps_on_missing(self, host_client, league):
        LeagueInspectionFactory(league=league, robots_per_team=2)
        command(
            host_client,
            league.tournament,
            action="save_robots",
            **{"robots__IR": "0", "on_missing__IR": "ignore"},
        )
        assert LeagueInspection.objects.get(league=league).on_missing == "block"

    def test_one_bad_number_saves_nothing(self, host_client, tournament, league):
        LeagueInspectionFactory(league=league, robots_per_team=2)
        other = LeagueFactory(tournament=tournament, abbrev="SE", name="Soccer Entry")
        LeagueInspectionFactory(league=other, robots_per_team=2)
        self.save(host_client, tournament, IR=4, SE=99)
        assert set(LeagueInspection.objects.values_list("robots_per_team", flat=True)) == {2}

    def test_rescue_keeps_its_one_robot(self, host_client, tournament):
        rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
        LeagueInspectionFactory(league=rescue, robots_per_team=1, category="rescue")
        self.save(host_client, tournament, RL=5)
        assert LeagueInspection.objects.get(league=rescue).robots_per_team == 1


class TestRecordingUsesThePoints:
    def test_a_match_is_recorded_at_the_before_each_match_point(
        self, host_client, league, entry, infrared, stage
    ):
        from soccer.inspection_gate import match_occasion
        from soccer.tests.factories import MatchFactory

        add(host_client, league, entry, name="In", moment="once")
        add(host_client, league, infrared, name="Match", moment="before_each")
        team = TeamFactory(league=league)
        match = MatchFactory(stage=stage, home_team=team, away_team=TeamFactory(league=league))
        page = host_client.get(robot_url(team) + f"?match={match.code}").content.decode()
        assert "Weight" in page  # the infrared checklist, not the entry one
        host_client.post(robot_url(team), {**FULL_PASS, "match": match.code})
        point = InspectionPoint.objects.get(league=league, name="Match")
        assert (
            Inspection.objects.get(robot__team=team, occasion=match_occasion(match)).point == point
        )
