"""Inspection pages: profile, module search, per-robot recording, modules, nav."""

import datetime
from urllib.parse import urlencode

import pytest
from auditlog.models import LogEntry
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from core.tests.factories import LeagueFactory, TeamFactory
from inspection.models import (
    Inspection,
    InspectionPoint,
    InspectionResult,
)
from inspection.nav import team_url
from inspection.rules import day_clearances
from inspection.service import tournament_today
from inspection.tests.factories import (
    FULL_PASS,
    InspectionFactory,
    PhotoFactory,
    RobotFactory,
    html,
    robot_url,
)
from soccer.models import Module
from soccer.tests.factories import ModuleFactory
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db

MAC = "A1:B2:C3:D4:E5:F6"
PASS, FAIL, CONDITIONAL = "pass", "fail", "conditional"


def module_url(team, name, number=1, league=None, **extra):
    """A soccer module route of robot ``number`` (``soccer:robot_module_*``)."""
    league = league or team.league
    kwargs = {
        "slug": league.tournament.slug,
        "abbrev": league.abbrev,
        "team_pk": team.pk,
        "number": number,
    }
    return reverse(name, kwargs={**kwargs, **extra})


def modules_url(tournament, name="soccer:modules", **extra):
    return reverse(name, kwargs={"slug": tournament.slug, **extra})


class TestArchived:
    """GETs on an archived tournament must not mint placeholder robots."""

    @pytest.fixture(autouse=True)
    def _archive(self, tournament):
        tournament.is_archived = True
        tournament.save()

    def test_robot_page_needs_an_existing_row(self, inspector_client, profile, team):
        assert inspector_client.get(robot_url(team)).status_code == 404
        assert not team.robots.exists()
        RobotFactory(team=team, number=1)
        assert inspector_client.get(robot_url(team)).status_code == 200

    def test_links_only_to_existing_robots(self, inspector_client, profile, team):
        # The profile grew after robot 1's row was made; robot 2 has no row and would
        # 404, so the page may not link to it.
        RobotFactory(team=team, number=1)
        profile.robots_per_team = 2
        profile.save()
        robot_2 = robot_url(team, 2)
        assert robot_2 not in inspector_client.get(robot_url(team)).content.decode()


def hub_url(tournament, **query):
    url = reverse("inspection:hub", kwargs={"slug": tournament.slug})
    return f"{url}?{urlencode({'sport': 'soccer', **query})}"


class TestModuleSearch:
    """The Inspections tab's Module QR filter: one team's row, or an empty result that says why."""

    def test_assigned_module_filters_to_its_team(self, inspector_client, profile, team):
        other = TeamFactory(league=profile.league, name="Other team")
        ModuleFactory(
            tournament=team.league.tournament,
            mac_address=MAC,
            robot=RobotFactory(team=team, number=1),
        )
        for raw in (MAC, "a1b2c3d4e5f6"):  # the MAC is matched whatever its separators
            page = html(inspector_client.get(hub_url(team.league.tournament, mac=raw)))
            assert f'data-team="{team.pk}"' in page, raw
            assert f'data-team="{other.pk}"' not in page, raw
            assert robot_url(team) in page, raw

    def test_no_module_shows_every_team(self, inspector_client, profile, team):
        other = TeamFactory(league=profile.league, name="Other team")
        page = html(inspector_client.get(hub_url(team.league.tournament)))
        assert f'data-team="{team.pk}"' in page and f'data-team="{other.pk}"' in page

    @pytest.mark.parametrize(
        "scenario, raw, message",
        [
            ("assigned", "not a mac", "That is not a valid module MAC address."),
            ("assigned", "AA:BB:CC:DD:EE:FF", "No registered module with MAC AA:BB:CC:DD:EE:FF."),
            ("unassigned", MAC, f"Module {MAC} is registered but not assigned to a robot."),
            (
                "surplus",
                MAC,
                f"Module {MAC} belongs to a robot outside this league's inspection profile.",
            ),
            ("no_profile", MAC, f"Module {MAC} belongs to a league without inspection."),
        ],
    )
    def test_problems_are_an_empty_result_with_the_reason(
        self, inspector_client, profile, team, scenario, raw, message
    ):
        robot_league = profile.league
        if scenario == "no_profile":
            robot_league = LeagueFactory(tournament=profile.league.tournament, abbrev="OTHER")
        robot = RobotFactory(
            team=TeamFactory(league=robot_league, name="Other Team"),
            number=2 if scenario == "surplus" else 1,
        )
        ModuleFactory(
            tournament=profile.league.tournament,
            mac_address=MAC,
            robot=None if scenario == "unassigned" else robot,
        )
        resp = inspector_client.get(hub_url(profile.league.tournament, mac=raw))
        assert resp.status_code == 200  # no redirect
        page = html(resp)
        assert escape(message) in page
        assert "data-team=" not in page


class TestRecording:
    def test_records_today_with_measurements(self, inspector_client, profile, team):
        page = html(inspector_client.get(robot_url(team, new=1)))
        assert "crit_dimensions_ok" in page and "crit_ball_zone_ok" in page
        assert inspector_client.post(robot_url(team), FULL_PASS).status_code == 302
        inspection = Inspection.objects.get(robot__team=team)
        assert inspection.result == PASS and inspection.inspected_by is not None
        weight = inspection.results.get(criterion_key="weight_g")
        assert (float(weight.value_number), weight.passed) == (1490, True)
        dims = inspection.results.get(criterion_key="dimensions_ok")
        assert (dims.value_bool, dims.passed) == (True, True)

        inspector_client.post(
            robot_url(team),
            {"crit_weight_g": "1300", "result": CONDITIONAL, "conditions": "Tape the handle"},
        )
        inspection = Inspection.objects.get(robot__team=team)  # same record, edited
        assert inspection.result == CONDITIONAL
        assert float(inspection.results.get(criterion_key="weight_g").value_number) == 1300

    @pytest.mark.parametrize(
        "crit, value, result, saved",
        [
            ("weight_g", "2000", FAIL, True),
            ("weight_g", "2000", PASS, False),
            ("dimensions_ok", "false", PASS, False),
            ("weight_g", "2000", CONDITIONAL, True),
        ],
    )
    def test_failing_measurement_needs_fail_or_conditional(
        self, inspector_client, profile, team, crit, value, result, saved
    ):
        resp = inspector_client.post(
            robot_url(team),
            {f"crit_{crit}": value, "result": result, "conditions": "Fix it before play"},
        )
        inspection = Inspection.objects.filter(robot__team=team).first()
        if saved:
            assert resp.status_code == 302
            assert inspection.result == result
            assert inspection.results.get(criterion_key=crit).passed is False
        else:
            assert resp.status_code == 400
            assert "contradicts the failing measurement" in html(resp)
            assert inspection is None

    def test_missing_result_rerenders(self, inspector_client, profile, team):
        resp = inspector_client.post(robot_url(team), {"crit_weight_g": "1400"})
        assert resp.status_code == 400
        page = html(resp)
        assert "data-error-summary" in page
        assert '<a href="#id_result" class="alert-link jump-link">' in page
        assert not Inspection.objects.exists()

    def test_foreign_or_unfielded_robots_404(self, inspector_client, profile, team):
        slug = profile.league.tournament.slug
        assert inspector_client.get(team_url(slug, TeamFactory(), 1)).status_code == 404
        for number in (0, 2, 999):
            assert inspector_client.get(robot_url(team, number)).status_code == 404
        assert not team.robots.exists()
        unprofiled = TeamFactory(league=LeagueFactory(tournament=profile.league.tournament))
        assert inspector_client.get(robot_url(unprofiled)).status_code == 404

    def test_post_with_past_date_is_refused(self, inspector_client, profile, team):
        robot = RobotFactory(team=team, number=1)
        today = tournament_today(profile.league.tournament)
        past = InspectionFactory(robot=robot, inspection_date=today - datetime.timedelta(days=1))
        resp = inspector_client.post(
            robot_url(team),
            {"crit_weight_g": "1400", "result": FAIL, "date": past.inspection_date.isoformat()},
        )
        assert resp.status_code == 403
        past.refresh_from_db()
        assert past.result == PASS
        assert not robot.inspections.filter(inspection_date=today).exists()

    def test_past_day_record_is_read_only_with_its_photos(
        self, inspector_client, profile, team, media_root
    ):
        robot = RobotFactory(team=team, number=1)
        past = tournament_today(profile.league.tournament) - datetime.timedelta(days=1)
        inspection = InspectionFactory(robot=robot, inspection_date=past, notes="looked good")
        InspectionResult.objects.create(
            inspection=inspection, criterion_key="weight_g", value_number=1400, passed=True
        )
        photo = PhotoFactory(robot=robot, inspection=inspection, photo_date=past)
        page = html(inspector_client.get(robot_url(team, inspection=inspection.pk)))
        assert "Save checklist" not in page and 'name="crit_weight_g"' not in page
        assert "1400" in page and "looked good" in page
        photo_url = reverse(
            "inspection:photo_image",
            kwargs={
                "slug": profile.league.tournament.slug,
                "team_pk": team.pk,
                "photo_pk": photo.pk,
            },
        )
        assert photo_url in page

    def test_record_stamp_uses_tournament_timezone(self, inspector_client, profile, team):
        tournament = profile.league.tournament
        tournament.timezone = "Asia/Tokyo"
        tournament.save(update_fields=["timezone"])
        past = tournament_today(tournament) - datetime.timedelta(days=1)
        inspection = InspectionFactory(
            robot=RobotFactory(team=team, number=1), inspection_date=past
        )
        # 23:30 UTC on the 27th is 08:30 on the 28th in Tokyo.
        stamp = datetime.datetime(2026, 6, 27, 23, 30, tzinfo=datetime.UTC)
        with unlogged_writes("test data: a fixed edit time"):
            Inspection.objects.filter(pk=inspection.pk).update(updated_at=stamp)
        page = html(inspector_client.get(robot_url(team, inspection=inspection.pk)))
        assert "last updated 28 Jun 2026 08:30 JST" in page

    def test_save_adopts_todays_untagged_photos_with_audit(
        self, inspector_client, profile, team, media_root
    ):
        robot = RobotFactory(team=team, number=1)
        photo = PhotoFactory(robot=robot)
        stale = PhotoFactory(robot=robot)
        with unlogged_writes("test data: a photo from an earlier day"):
            type(stale).objects.filter(pk=stale.pk).update(
                created_at=stale.created_at - datetime.timedelta(days=3)
            )
        entries = LogEntry.objects.get_for_object(photo)
        logged = entries.count()

        inspector_client.post(robot_url(team), {**FULL_PASS, "crit_weight_g": "1400"})
        photo.refresh_from_db()
        stale.refresh_from_db()
        assert photo.inspection == Inspection.objects.get(robot=robot)
        assert stale.inspection is None
        assert entries.count() == logged + 1

    def test_a_robot_in_the_url_still_shows_every_robot_without_a_picker_button(
        self, inspector_client, profile, team
    ):
        profile.robots_per_team = 2
        profile.save()
        for url in (robot_url(team), team_url(team.league.tournament.slug, team)):
            page = html(inspector_client.get(url))
            assert "Robot 1" in page and "Robot 2" in page and "All robots" not in page

    # clause: IN-064
    def test_save_lands_on_the_saved_record_read_only(self, inspector_client, profile, team):
        profile.robots_per_team = 2
        profile.save()
        resp = inspector_client.post(robot_url(team), FULL_PASS, follow=True)
        inspection = Inspection.objects.get(robot__team=team)
        assert resp.redirect_chain == [(robot_url(team, inspection=inspection.pk), 302)]
        assert resp.templates[0].name == "inspection/team_record.html"
        assert "Checklist saved for robot 1 (Pass)." in html(resp)


class TestConditionsAndKicker:
    COND = {**FULL_PASS, "result": CONDITIONAL}

    def post(self, client, team, **extra):
        return client.post(robot_url(team), {**self.COND, **extra})

    def test_conditional_without_conditions_is_refused(self, inspector_client, profile, team):
        resp = self.post(inspector_client, team, conditions="  \n ")
        assert resp.status_code == 400
        assert "needs at least one condition" in html(resp)
        assert not Inspection.objects.exists()

    def test_conditional_without_a_note_is_saved_open(self, inspector_client, profile, team):
        resp = self.post(
            inspector_client, team, conditions="Tape the handle\nCover the gears\n", notes=""
        )
        assert resp.status_code == 302
        inspection = Inspection.objects.get()
        assert inspection.is_open_conditional
        assert [c.text for c in inspection.conditions.all()] == [
            "Tape the handle",
            "Cover the gears",
        ]
        page = html(inspector_client.get(robot_url(team), follow=True))
        assert "Checklist saved for the robot (Conditional, 2 conditions open)." in page

    # clause: IN-04.ro-4
    # clause: IN-092
    def test_a_new_inspection_carries_no_condition_over(self, inspector_client, profile, team):
        self.post(inspector_client, team, conditions="Tape the handle\nCover the gears")
        inspection = Inspection.objects.get()
        tape = inspection.conditions.get(text="Tape the handle")
        tape.met_at = timezone.now()
        tape.save()
        self.post(inspector_client, team, conditions="tape the handle\nNew one")
        assert [(c.text, c.is_met) for c in inspection.current_conditions()] == [
            ("tape the handle", False),
            ("New one", False),
        ]
        inspection.refresh_from_db()
        assert inspection.is_open_conditional
        # The replaced ones stay, met or not, and no longer count for the robot.
        replaced = inspection.conditions.exclude(replaced_at=None)
        assert [(c.text, c.is_met) for c in replaced] == [
            ("Tape the handle", True),
            ("Cover the gears", False),
        ]
        today = tournament_today(team.league.tournament)
        (robot,) = day_clearances([team], profile, today)[team.pk].robots
        assert [c.text for c in robot.open_conditions] == ["tape the handle", "New one"]

    def test_recording_pass_afterwards_no_longer_counts_the_conditions(
        self, inspector_client, profile, team
    ):
        self.post(inspector_client, team, conditions="Tape the handle")
        inspector_client.post(robot_url(team), FULL_PASS)
        inspection = Inspection.objects.get()
        assert inspection.result == PASS and not inspection.is_open_conditional
        assert not inspection.current_conditions().exists()  # a new inspection starts empty

    def test_edit_page_shows_the_saved_conditions(self, inspector_client, profile, team):
        self.post(inspector_client, team, conditions="Tape the handle")
        assert "Tape the handle" in html(inspector_client.get(robot_url(team)))

    def test_no_kicker_passes_and_pass_is_allowed(self, inspector_client, profile, team):
        resp = inspector_client.post(
            robot_url(team), {**FULL_PASS, "crit_kicker_compliant": "none"}
        )
        assert resp.status_code == 302
        kicker = InspectionResult.objects.get(criterion_key="kicker_compliant")
        assert (kicker.value_choice, kicker.passed) == ("none", True)
        inspection = Inspection.objects.get()
        page = html(inspector_client.get(robot_url(team, inspection=inspection.pk)))
        assert "No kicker" in page and 'name="crit_kicker_compliant"' not in page

    def test_a_failing_kicker_contradicts_pass(self, inspector_client, profile, team):
        resp = inspector_client.post(robot_url(team), {**FULL_PASS, "crit_kicker_compliant": "no"})
        assert resp.status_code == 400
        assert "contradicts the failing measurement" in html(resp)

    def test_readonly_history_shows_conditions_and_kicker(self, inspector_client, profile, team):
        yesterday = tournament_today(profile.league.tournament) - datetime.timedelta(days=1)
        inspection = InspectionFactory(
            robot=RobotFactory(team=team, number=1), inspection_date=yesterday, result=CONDITIONAL
        )
        inspection.conditions.create(text="Tape the handle")
        InspectionResult.objects.create(
            inspection=inspection,
            criterion_key="kicker_compliant",
            value_choice="none",
            passed=True,
        )
        page = html(inspector_client.get(robot_url(team, inspection=inspection.pk)))
        assert "Tape the handle" in page and "No kicker" in page
        assert "Conditional (open)" in page


class TestModules:
    def test_registry_registers_unassigned_module(self, committee_client, public_tournament):
        resp = committee_client.post(
            modules_url(public_tournament),
            {"mac_address": "a1b2c3d4e5f6", "label": "comm-1"},
        )
        assert resp.status_code == 302
        module = Module.objects.get(tournament=public_tournament)
        assert (module.mac_address, module.robot) == (MAC, None)

    def test_registry_rejects_duplicate_mac(self, committee_client, tournament):
        ModuleFactory(tournament=tournament, mac_address=MAC)
        resp = committee_client.post(modules_url(tournament), {"mac_address": "a1-b2-c3-d4-e5-f6"})
        assert resp.status_code == 400
        assert "already registered" in html(resp)
        assert "data-error-summary" in html(resp)
        assert 'href="#id_mac_address"' in html(resp)
        assert Module.objects.count() == 1

    def test_register_attach_detach_on_robot(self, committee_client, profile, team):
        robot = RobotFactory(team=team, number=1)
        tournament = team.league.tournament
        register = module_url(team, "soccer:robot_module_register")
        committee_client.post(register, {"mac_address": "a1b2c3d4e5f6"})
        registered = Module.objects.get(tournament=tournament)
        assert (registered.mac_address, registered.robot) == (MAC, robot)

        resp = committee_client.post(register, {"mac_address": MAC}, follow=True)
        assert "already registered" in html(resp)

        spare = ModuleFactory(tournament=tournament)
        foreign = ModuleFactory()
        attach = module_url(team, "soccer:robot_module_attach")
        assert committee_client.post(attach, {"module_pk": foreign.pk}).status_code == 404
        assert committee_client.post(attach, {"module_pk": spare.pk}).status_code == 302
        spare.refresh_from_db()
        assert spare.robot == robot

        detach = module_url(team, "soccer:robot_module_detach", module_pk=spare.pk)
        assert committee_client.post(detach).status_code == 302
        spare.refresh_from_db()
        assert spare.robot is None
        assert Module.objects.filter(tournament=tournament).count() == 2

    def test_an_empty_assign_says_so_and_a_bad_module_is_still_a_404(
        self, committee_client, profile, team
    ):
        RobotFactory(team=team, number=1)
        attach = module_url(team, "soccer:robot_module_attach")
        response = committee_client.post(attach, {}, follow=True)
        assert response.status_code == 200 and "Pick a module to assign" in html(response)
        assert committee_client.post(attach, {"module_pk": "999999"}).status_code == 404

    def test_module_routes_of_a_rescue_league_are_404(self, client, host, tournament):
        from inspection.tests.factories import LeagueInspectionFactory, staff_client

        league = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
        LeagueInspectionFactory(league=league, category="rescue_line", robots_per_team=1)
        team = TeamFactory(league=league)
        robot = RobotFactory(team=team, number=1)
        spare = ModuleFactory(tournament=tournament)
        attach = module_url(team, "soccer:robot_module_attach")
        register = module_url(team, "soccer:robot_module_register")
        detach = module_url(team, "soccer:robot_module_detach", module_pk=spare.pk)

        # The rescue inspector passes the gate of attach/detach; registering takes the host.
        staff_client(client, tournament, "rescue.inspector")
        assert client.post(attach, {"module_pk": spare.pk}).status_code == 404
        assert client.post(detach).status_code == 404
        client.force_login(host)
        assert client.post(register, {"mac_address": MAC}).status_code == 404
        assert client.post(attach, {"module_pk": spare.pk}).status_code == 404
        spare.refresh_from_db()
        assert spare.robot is None and robot.modules.count() == 0
        assert Module.objects.filter(tournament=tournament).count() == 1

    def test_edit_module(self, committee_client, profile, team):
        tournament = team.league.tournament
        robot = RobotFactory(team=team, number=1)
        module = ModuleFactory(tournament=tournament, mac_address=MAC, robot=robot)
        ModuleFactory(tournament=tournament, mac_address="AA:AA:AA:AA:AA:AA")
        url = modules_url(tournament, name="soccer:module_edit", pk=module.pk)

        resp = committee_client.post(url, {"mac_address": "aa:aa:aa:aa:aa:aa", "label": ""})
        assert resp.status_code == 400
        assert "already registered" in html(resp)

        resp = committee_client.post(
            url + "?next=https://evil.example.com/",
            {"mac_address": MAC, "label": "left motor"},
        )
        assert resp.status_code == 302
        assert resp["Location"] == modules_url(tournament)
        module.refresh_from_db()
        assert (module.label, module.robot) == ("left motor", robot)

    def test_delete_module(self, committee_client, tournament):
        module = ModuleFactory(tournament=tournament)
        url = modules_url(tournament, name="soccer:module_delete", pk=module.pk)
        assert committee_client.post(url).status_code == 302
        assert not Module.objects.exists()

    def test_the_registry_search_and_assigned_filter(self, committee_client, profile, team):
        tournament = team.league.tournament
        robot = RobotFactory(team=team, number=1)
        on_robot = ModuleFactory(
            tournament=tournament, mac_address=MAC, label="comm-1", robot=robot
        )
        spare = ModuleFactory(tournament=tournament, mac_address="AA:AA:AA:AA:AA:AA", label="spare")
        url = modules_url(tournament)

        def shown(**query):
            page = html(committee_client.get(url, query))
            return {m for m in (on_robot, spare) if f'data-module="{m.pk}"' in page}, page

        assert shown()[0] == {on_robot, spare}
        assert shown(q="a1:b2")[0] == {on_robot}
        assert shown(q="SPARE")[0] == {spare}
        assert shown(q=team.name)[0] == {on_robot}
        assert shown(q="#1")[0] == {on_robot}
        assert shown(assigned="yes")[0] == {on_robot}
        assert shown(assigned="no")[0] == {spare}
        found, page = shown(q="nothing like it")
        assert not found and "No modules match." in page

    def test_delete_asks_first_and_names_the_robot(self, committee_client, profile, team):
        robot = RobotFactory(team=team, number=1)
        module = ModuleFactory(tournament=team.league.tournament, mac_address=MAC, robot=robot)
        page = html(committee_client.get(modules_url(team.league.tournament)))
        assert f'data-confirm="Delete module {MAC}? {team.name} #1 loses this module."' in page
        assert "data-confirm-danger" in page and module.pk

    def test_inspectors_read_the_registry_but_do_not_register_or_edit(
        self, inspector_client, profile, team, tournament
    ):
        RobotFactory(team=team, number=1)
        ModuleFactory(tournament=tournament, mac_address=MAC)
        registry = html(inspector_client.get(modules_url(tournament)))
        assert MAC in registry and "data-mac-scan" not in registry, "a list, no register form"
        assert "/edit/" not in registry
        desk = html(inspector_client.get(robot_url(team)))
        assert 'name="module_pk"' in desk, "assigning a registered module stays at the desk"
        assert module_url(team, "soccer:robot_module_register") not in desk


@pytest.mark.django_db
class TestModuleTeamSelect:
    def test_register_without_team_and_with_team(self, committee_client, profile, team):
        tournament = team.league.tournament
        url = modules_url(tournament)
        resp = committee_client.post(url, {"mac_address": MAC, "label": "spare"})
        assert resp.status_code == 302
        assert Module.objects.get(tournament=tournament).team is None

        resp = committee_client.post(
            url, {"mac_address": "AA:AA:AA:AA:AA:AA", "team": team.pk, "label": ""}
        )
        assert resp.status_code == 302
        assert Module.objects.get(mac_address="AA:AA:AA:AA:AA:AA").team == team
        page = html(committee_client.get(url))
        assert team.name in page
        assert f'<span class="pl-title">{team.league.name} ({team.league.abbrev})</span>' in page

    def test_team_of_another_tournament_is_not_offered(self, committee_client, profile, team):
        tournament = team.league.tournament
        other = TeamFactory()
        resp = committee_client.post(
            modules_url(tournament), {"mac_address": MAC, "team": other.pk, "label": ""}
        )
        assert resp.status_code == 400
        assert not Module.objects.filter(tournament=tournament).exists()


class TestChecklistVersionOnRecords:
    """P-D1: an inspection keeps the checklist as it was; the next one reads the edit."""

    @pytest.fixture
    def checklist(self, league, profile):
        return InspectionPoint.objects.get(league=league).checklist

    def _record(self, client, team, **extra):
        return client.post(robot_url(team), {**FULL_PASS, **extra})

    def test_recording_writes_the_current_version(self, inspector_client, team, checklist, profile):
        assert self._record(inspector_client, team).status_code == 302
        inspection = Inspection.objects.get(robot__team=team)
        assert inspection.checklist_version == checklist.current_version()
        assert inspection.checklist_version.number == 1
        assert inspection.point == InspectionPoint.objects.get(league=profile.league)

    def test_history_is_frozen(self, inspector_client, team, checklist, profile):
        self._record(inspector_client, team)
        item = checklist.items.get(key="weight_g")
        item.label = "Robot mass"
        item.save()
        pk = Inspection.objects.get(robot__team=team).pk
        page = html(inspector_client.get(robot_url(team, inspection=pk)))
        assert "Weight" in page
        # Today's label is present only in the initially hidden comparison column.
        assert "<td>Robot mass" not in page
        assert '<th scope="col" data-comparison-cell hidden>' in page
        assert f"Checked against {checklist.name} v1" in page

    def test_edit_applies_to_future_inspections(self, inspector_client, team, checklist):
        self._record(inspector_client, team)
        item = checklist.items.get(key="weight_g")
        item.label = "Robot mass"
        item.save()
        assert "Robot mass" in html(inspector_client.get(robot_url(team, new=1)))
        self._record(inspector_client, team)  # the day's record is edited: latest wins
        inspection = Inspection.objects.get(robot__team=team)
        assert inspection.checklist_version.number == 2
        labels = {row["key"]: row["label"] for row in inspection.checklist_version.items}
        assert labels["weight_g"] == "Robot mass"
