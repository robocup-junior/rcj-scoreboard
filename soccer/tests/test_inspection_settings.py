"""Inspection settings (W3-C1, INSB): one block per league, its robots per team and its points;
adding, changing the checklist of and removing a point, with the red confirmation when records
exist. The Rescue and OnStage leagues have the same page (TP-03: inspection stays universal)."""

import pytest
from django.contrib.messages import get_messages

from core.tests.factories import LeagueFactory, TeamFactory
from inspection.checklists import seed_checklist
from inspection.models import Inspection, InspectionPoint, LeagueInspection
from inspection.tests.factories import (
    FULL_PASS,
    InspectionFactory,
    InspectionPointFactory,
    LeagueInspectionFactory,
    RobotFactory,
    passing_answers,
    plain_checklist,
    robot_url,
)
from tests.facets import Scenario
from tests.helpers import make_caller, signed_in, url

pytestmark = pytest.mark.django_db


def command(client, tournament, **data):
    return client.post(url("inspection:setup", tournament), data)


def texts(response):
    return [str(m) for m in get_messages(response.wsgi_request)]


@pytest.fixture
def entry(tournament):
    return plain_checklist(tournament, "entry_sk", "SE checklist")


@pytest.fixture
def infrared(tournament):
    return plain_checklist(tournament, "infrared", "SIR checklist")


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


class TestPage(Scenario, shared=("league",)):
    def facet_a_checklist_used_by_two_leagues_says_so(self, host_client, tournament, league, entry):
        other = LeagueFactory(tournament=tournament, abbrev="SE", name="Soccer Entry")
        add(host_client, league, entry)
        add(host_client, other, entry)
        page = host_client.get(url("inspection:setup", tournament)).content.decode()
        assert page.count("used by IR, SE") == 2

    def facet_only_the_leagues_the_caller_configures(self, client, tournament, league):
        rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
        signed_in(make_caller("soccer.committee", tournament), client)
        response = client.get(url("inspection:setup", tournament))
        assert [b["league"] for b in response.context["blocks"]] == [league]
        assert rescue not in [b["league"] for b in response.context["blocks"]]

    def facet_inspectors_may_not_change_the_settings(self, client, tournament, league, entry):
        signed_in(make_caller("soccer.inspector", tournament), client)
        assert client.get(url("inspection:setup", tournament)).status_code == 403
        assert add(client, league, entry).status_code == 403
        assert not InspectionPoint.objects.exists()


class TestAddingAPoint(Scenario, shared=("league",)):
    def facet_the_first_point_makes_the_profile_and_is_the_last_row(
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

    def facet_the_name_is_required_and_the_row_stays_open(self, host_client, league, entry):
        response = add(host_client, league, entry, name="  ")
        assert response.status_code == 200
        page = response.content.decode()
        assert "Give the point a name." in page and '<details class="mt-2" open>' in page
        assert not InspectionPoint.objects.exists()

    def facet_names_are_unique_per_league(self, host_client, tournament, league, entry):
        add(host_client, league, entry)
        response = add(host_client, league, entry)
        assert "IR already has a point called Check-in." in response.content.decode()
        assert InspectionPoint.objects.filter(league=league).count() == 1
        other = LeagueFactory(tournament=tournament, abbrev="SE")
        add(host_client, other, entry)  # another league may use the name
        assert InspectionPoint.objects.count() == 2

    def facet_a_checklist_of_another_tournament_is_refused(self, host_client, league, entry):
        foreign = seed_checklist(LeagueFactory().tournament, "vision", "Foreign")
        response = add(host_client, league, foreign)
        assert "Pick a checklist." in response.content.decode()
        assert not InspectionPoint.objects.exists()

    def facet_only_the_three_moments(self, host_client, league, entry):
        response = add(host_client, league, entry, moment="custom")
        assert "Pick when the point is asked." in response.content.decode()

    def facet_a_rescue_league_gets_the_same_row_and_can_be_inspected_end_to_end(
        self, host_client, tournament
    ):
        rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
        checklist = plain_checklist(tournament, "rescue_line", "Rescue checklist")
        assert add(host_client, rescue, checklist).status_code == 302
        profile = LeagueInspection.objects.get(league=rescue)
        assert (profile.robots_per_team, profile.mode, profile.category) == (
            1,
            "once",
            "rescue_line",
        )
        team = TeamFactory(league=rescue)
        hub = host_client.get(url("inspection:hub", tournament, query={"sport": "rescue"}))
        assert hub.status_code == 200 and team.name in hub.content.decode()
        assert host_client.get(robot_url(team)).status_code == 200
        body = {**passing_answers("rescue_line"), "result": "pass"}
        assert host_client.post(robot_url(team), body).status_code == 302
        inspection = Inspection.objects.get(robot__team=team)
        assert inspection.point == InspectionPoint.objects.get(league=rescue)
        assert inspection.checklist_version.checklist == checklist


class TestChangingAChecklist(Scenario, shared=("point",)):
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

    def record(self, point):
        robot = RobotFactory(team=TeamFactory(league=point.league), number=1)
        for number in range(14):
            InspectionFactory(robot=RobotFactory(team=robot.team, number=number + 2), point=point)

    def facet_with_records_the_red_box_asks_first(self, host_client, point, infrared, entry):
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

    def facet_confirming_changes_it_and_the_records_stay(self, host_client, point, infrared):
        self.record(point)
        response = self.change(host_client, point, infrared, confirm="1")
        assert response.status_code == 302
        point.refresh_from_db()
        assert point.checklist == infrared
        assert Inspection.objects.filter(point=point).count() == 14

    def facet_a_point_whose_league_has_no_records_at_it_is_not_asked(
        self, host_client, point, infrared, league
    ):
        other = InspectionPointFactory(league=league, name="Other", checklist=point.checklist)
        InspectionFactory(robot=RobotFactory(team=TeamFactory(league=league)), point=other)
        assert self.change(host_client, point, infrared).status_code == 302
        point.refresh_from_db()
        assert point.checklist == infrared

    def facet_the_same_checklist_changes_nothing(self, host_client, point, entry):
        self.record(point)
        assert self.change(host_client, point, entry).status_code == 302

    @pytest.mark.parametrize("assign", [False, True])
    def facet_a_change_over_a_newer_one_is_refused(
        self, host_client, tournament, point, infrared, assign
    ):
        """The point's own menu and the "Assign this checklist" pop-over."""
        newer = plain_checklist(tournament, "vision", "Newer checklist")
        page = host_client.get(url("inspection:setup", tournament), {"assign": infrared.pk})

        def row(response):
            return next(p for b in response.context["blocks"] for p in b["points"])

        if assign:
            name = f"token__{point.pk}"
            token = page.context["assign"]["tokens"][name]
            data = {"action": "assign", "assign_checklist": infrared.pk, "target": "existing"}
            data |= {"existing": point.pk, name: token}
        else:
            token = row(page)["token"]
            data = {"action": "set_checklist", "league": point.league.abbrev, "point": point.pk}
            data |= {"checklist": infrared.pk, "token": token}
        assert f'value="{token}"' in page.content.decode()

        # With records the red box asks; its yes carries the token of the page it warned about.
        self.record(point)
        asked = command(host_client, tournament, **data)
        confirm = next(b["confirm"] for b in asked.context["blocks"])
        assert asked.status_code == 200 and confirm["token"] == row(page)["token"]
        self.change(host_client, point, newer, confirm="1")
        late = self.change(host_client, point, infrared, confirm="1", token=confirm["token"])
        refused = command(host_client, tournament, **data)
        assert (late.status_code, refused.status_code) == (409, 409)
        point.refresh_from_db()
        assert point.checklist == newer
        # The pick and the first token stay.
        if assign:
            draft = refused.context["assign"]
            assert (draft["selected"], draft["tokens"][name]) == (point.pk, token)
        else:
            draft = row(refused)
            assert (draft["selected"], draft["token"]) == (str(infrared.pk), token)
        assert "Before each match was changed by" in refused.content.decode()


class TestRemovingAPoint(Scenario, shared=("league", "point")):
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

    def facet_without_records_it_disappears_at_once_and_so_does_the_profile(
        self, host_client, point, league
    ):
        assert self.remove(host_client, point).status_code == 302
        assert not InspectionPoint.objects.exists()
        assert not LeagueInspection.objects.filter(league=league).exists()

    def facet_with_records_the_red_box_asks_and_removing_keeps_them(
        self, host_client, point, league
    ):
        inspection = InspectionFactory(
            robot=RobotFactory(team=TeamFactory(league=league)), point=point
        )
        response = self.remove(host_client, point)
        page = response.content.decode()
        assert response.status_code == 200
        assert (
            f"This will disable {point.name} ({league.abbrev}). Are you sure? Its 1 recorded "
            "inspection stays as recorded" in page
        )
        assert ">Remove inspection point</button>" in page
        assert "witch" not in page.replace("Switched off (not checked)", "")
        assert InspectionPoint.objects.get(pk=point.pk).active
        assert self.remove(host_client, point, confirm="1").status_code == 302
        point.refresh_from_db()
        assert point.active is False
        inspection.refresh_from_db()
        assert inspection.point == point  # the record keeps its point
        assert not LeagueInspection.objects.filter(league=league).exists()

    def facet_a_switched_off_name_can_be_used_again(self, host_client, point, league, entry):
        InspectionFactory(robot=RobotFactory(team=TeamFactory(league=league)), point=point)
        self.remove(host_client, point, confirm="1")
        add(host_client, league, entry)
        assert InspectionPoint.objects.filter(league=league, active=True).count() == 1
        assert InspectionPoint.objects.filter(league=league).count() == 2


class TestRobotsPerTeam(Scenario, shared=("league",)):
    def save(self, client, tournament, **numbers):
        return command(
            client,
            tournament,
            action="save_robots",
            **{f"robots__{abbrev}": value for abbrev, value in numbers.items()},
        )

    @pytest.mark.parametrize("bad", ["0", "11", "x"])
    def facet_one_to_ten(self, host_client, league, bad):
        LeagueInspectionFactory(league=league, robots_per_team=2)
        response = command(
            host_client,
            league.tournament,
            action="save_robots",
            **{"robots__IR": bad, "on_missing__IR": "ignore"},
        )
        assert any("Not saved: robots per team must be 1 to 10" in t for t in texts(response))
        saved = LeagueInspection.objects.get(league=league)
        assert (saved.robots_per_team, saved.on_missing) == (2, "block")

    def facet_a_valid_number_is_saved_with_the_summary(self, host_client, league):
        LeagueInspectionFactory(league=league, robots_per_team=2)
        LeagueFactory(tournament=league.tournament, abbrev="NO", name="Nothing")
        response = self.save(host_client, league.tournament, IR=3)
        assert LeagueInspection.objects.get(league=league).robots_per_team == 3
        assert "Saved IR." in texts(response)

    def facet_on_missing_is_saved_next_to_robots(self, host_client, league):
        LeagueInspectionFactory(league=league, robots_per_team=2)
        response = command(
            host_client,
            league.tournament,
            action="save_robots",
            **{"robots__IR": 2, "on_missing__IR": "warn"},
        )
        assert response.status_code == 302
        assert LeagueInspection.objects.get(league=league).on_missing == "warn"

    def facet_one_bad_number_saves_nothing(self, host_client, tournament, league):
        LeagueInspectionFactory(league=league, robots_per_team=2)
        other = LeagueFactory(tournament=tournament, abbrev="SE", name="Soccer Entry")
        LeagueInspectionFactory(league=other, robots_per_team=2)
        self.save(host_client, tournament, IR=4, SE=99)
        assert set(LeagueInspection.objects.values_list("robots_per_team", flat=True)) == {2}

    def facet_a_save_over_a_newer_one_is_refused(self, host_client, league):
        LeagueInspectionFactory(league=league, robots_per_team=2)

        def shown():
            blocks = host_client.get(url("inspection:setup", league.tournament)).context["blocks"]
            return next(b["settings"] for b in blocks if b["league"] == league)

        def save(token, robots, on_missing):
            data = {"token__IR": token, "robots__IR": robots, "on_missing__IR": on_missing}
            return command(host_client, league.tournament, action="save_robots", **data)

        token = shown()["token"]
        assert save(token, 3, "block").status_code == 302
        # The form saves itself on every change: a second change before the page is back is no
        # conflict with the first.
        assert save(token, 3, "warn").status_code == 302
        refused = save(token, 4, "warn")
        assert refused.status_code == 409
        draft = next(b["settings"] for b in refused.context["blocks"] if b["league"] == league)
        assert (draft["robots_per_team"], draft["token"]) == ("4", token)
        assert "Inspection setup for" in draft["conflict"][0]
        assert shown()["robots_per_team"] == 3

    def facet_rescue_keeps_its_one_robot(self, host_client, tournament):
        rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
        LeagueInspectionFactory(league=rescue, robots_per_team=1, category="rescue_line")
        self.save(host_client, tournament, RL=5)
        assert LeagueInspection.objects.get(league=rescue).robots_per_team == 1


class TestRecordingUsesThePoints:
    def test_a_match_is_recorded_at_the_before_each_match_point(
        self, host_client, league, entry, infrared, stage
    ):
        from soccer.inspection_gate import KIND
        from soccer.tests.factories import MatchFactory

        add(host_client, league, entry, name="In", moment="once")
        add(host_client, league, infrared, name="Match", moment="before_each")
        team = TeamFactory(league=league)
        match = MatchFactory(stage=stage, home_team=team, away_team=TeamFactory(league=league))
        key = KIND.key(match)
        page = host_client.get(robot_url(team, new=1, occasion=key)).content.decode()
        assert "Weight" in page  # the infrared checklist, not the entry one
        host_client.post(robot_url(team), {**FULL_PASS, "occasion": key})
        point = InspectionPoint.objects.get(league=league, name="Match")
        assert Inspection.objects.get(robot__team=team, occasion=KIND.key(match)).point == point
