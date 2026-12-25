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
    LeagueInspectionFactory,
    PhotoFactory,
    RobotFactory,
    html,
    robot_url,
    staff_client,
)
from soccer.models import Module
from soccer.tests.factories import ModuleFactory
from tests.audit_guard import unlogged_writes
from tests.facets import facet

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


def hub_url(tournament, **query):
    url = reverse("inspection:hub", kwargs={"slug": tournament.slug})
    return f"{url}?{urlencode({'sport': 'soccer', **query})}"


def facet_archived_tournament_mints_no_placeholder_robots(
    inspector_client, tournament, profile, team
):
    """Facets share one world: building it per test dominated the cost."""
    tournament.is_archived = True
    tournament.save()
    assert inspector_client.get(robot_url(team)).status_code == 404
    assert not team.robots.exists()
    RobotFactory(team=team, number=1)
    assert inspector_client.get(robot_url(team)).status_code == 200
    # The profile grew after robot 1's row was made; robot 2 has no row and would 404.
    profile.robots_per_team = 2
    profile.save()
    assert robot_url(team, 2) not in inspector_client.get(robot_url(team)).content.decode()


def facet_module_qr_filter_gives_one_team_or_the_reason(inspector_client, profile, team):
    """The Inspections tab's Module QR filter: one team's row, or an empty result that says why."""
    tournament = profile.league.tournament
    other = TeamFactory(league=profile.league, name="Other team")
    page = html(inspector_client.get(hub_url(tournament)))
    assert f'data-team="{team.pk}"' in page and f'data-team="{other.pk}"' in page
    ModuleFactory(tournament=tournament, mac_address=MAC, robot=RobotFactory(team=team, number=1))
    for raw in (MAC, "a1b2c3d4e5f6"):  # the MAC is matched whatever its separators
        page = html(inspector_client.get(hub_url(tournament, mac=raw)))
        assert f'data-team="{team.pk}"' in page, raw
        assert f'data-team="{other.pk}"' not in page, raw
        assert robot_url(team) in page, raw

    def reason(raw, message):
        resp = inspector_client.get(hub_url(tournament, mac=raw))
        assert resp.status_code == 200  # no redirect
        page = html(resp)
        assert escape(message) in page, message
        assert "data-team=" not in page, message

    reason("not a mac", "That is not a valid module MAC address.")
    reason("AA:BB:CC:DD:EE:FF", "No registered module with MAC AA:BB:CC:DD:EE:FF.")
    with facet(inspector_client):
        with unlogged_writes("test data: module row"):
            Module.objects.update(updated_at=timezone.now(), robot=None)
        reason(MAC, f"Module {MAC} is registered but not assigned to a robot.")
    with facet(inspector_client):
        RobotFactory(team=other, number=2)
        with unlogged_writes("test data: module row"):
            Module.objects.update(updated_at=timezone.now(), robot=other.robots.get(number=2))
        reason(MAC, f"Module {MAC} belongs to a robot outside this league's inspection profile.")
    with facet(inspector_client):
        elsewhere = LeagueFactory(tournament=tournament, abbrev="OTHER")
        robot = RobotFactory(team=TeamFactory(league=elsewhere), number=1)
        with unlogged_writes("test data: module row"):
            Module.objects.update(updated_at=timezone.now(), robot=robot)
        reason(MAC, f"Module {MAC} belongs to a league without inspection.")


def facet_recording_a_checklist(inspector_client, profile, team, media_root):
    """One world, many facets: each ``facet`` block is rolled back."""
    tournament = profile.league.tournament
    today = tournament_today(tournament)
    yesterday = today - datetime.timedelta(days=1)
    post = inspector_client.post

    with facet(
        inspector_client
    ):  # records today with measurements; a second post edits the same record
        page = html(inspector_client.get(robot_url(team, new=1)))
        assert "crit_dimensions_ok" in page and "crit_ball_zone_ok" in page
        assert post(robot_url(team), FULL_PASS).status_code == 302
        inspection = Inspection.objects.get(robot__team=team)
        assert inspection.result == PASS and inspection.inspected_by is not None
        weight = inspection.results.get(criterion_key="weight_g")
        assert (float(weight.value_number), weight.passed) == (1490, True)
        dims = inspection.results.get(criterion_key="dimensions_ok")
        assert (dims.value_bool, dims.passed) == (True, True)
        post(
            robot_url(team),
            {"crit_weight_g": "1300", "result": CONDITIONAL, "conditions": "Tape the handle"},
        )
        inspection = Inspection.objects.get(robot__team=team)  # same record, edited
        assert inspection.result == CONDITIONAL
        assert float(inspection.results.get(criterion_key="weight_g").value_number) == 1300

    # A failing measurement needs result fail or conditional.
    for crit, value, result, saved in [
        ("weight_g", "2000", FAIL, True),
        ("weight_g", "2000", PASS, False),
        ("dimensions_ok", "false", PASS, False),
    ]:
        with facet(inspector_client):
            resp = post(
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

    with facet(inspector_client):  # a missing result re-renders with the error summary
        resp = post(robot_url(team), {"crit_weight_g": "1400"})
        assert resp.status_code == 400
        page = html(resp)
        assert "data-error-summary" in page
        assert '<a href="#id_result" class="alert-link jump-link">' in page
        assert not Inspection.objects.exists()

    with facet(inspector_client):  # foreign, out-of-profile and unfielded robots are 404
        slug = tournament.slug
        assert inspector_client.get(team_url(slug, TeamFactory(), 1)).status_code == 404
        for number in (0, 2, 999):
            assert inspector_client.get(robot_url(team, number)).status_code == 404
        assert not team.robots.exists()
        unprofiled = TeamFactory(league=LeagueFactory(tournament=tournament))
        assert inspector_client.get(robot_url(unprofiled)).status_code == 404

    with facet(inspector_client):  # a past day is read-only: no post, and its photos show
        robot = RobotFactory(team=team, number=1)
        past = InspectionFactory(robot=robot, inspection_date=yesterday, notes="looked good")
        InspectionResult.objects.create(
            inspection=past, criterion_key="weight_g", value_number=1400, passed=True
        )
        photo = PhotoFactory(robot=robot, inspection=past, photo_date=yesterday)
        resp = post(
            robot_url(team),
            {"crit_weight_g": "1400", "result": FAIL, "date": past.inspection_date.isoformat()},
        )
        assert resp.status_code == 403
        past.refresh_from_db()
        assert past.result == PASS
        assert not robot.inspections.filter(inspection_date=today).exists()
        page = html(inspector_client.get(robot_url(team, inspection=past.pk)))
        assert "Save checklist" not in page and 'name="crit_weight_g"' not in page
        assert "1400" in page and "looked good" in page
        photo_url = reverse(
            "inspection:photo_image",
            kwargs={"slug": tournament.slug, "team_pk": team.pk, "photo_pk": photo.pk},
        )
        assert photo_url in page

    with facet(inspector_client):  # a save adopts today's untagged photos, with an audit entry
        robot = RobotFactory(team=team, number=1)
        photo = PhotoFactory(robot=robot)
        stale = PhotoFactory(robot=robot)
        with unlogged_writes("test data: a photo from an earlier day"):
            type(stale).objects.filter(pk=stale.pk).update(
                created_at=stale.created_at - datetime.timedelta(days=3)
            )
        entries = LogEntry.objects.get_for_object(photo)
        logged = entries.count()
        post(robot_url(team), {**FULL_PASS, "crit_weight_g": "1400"})
        photo.refresh_from_db()
        stale.refresh_from_db()
        assert photo.inspection == Inspection.objects.get(robot=robot)
        assert stale.inspection is None
        assert entries.count() == logged + 1

    # clause: IN-064
    with facet(inspector_client, profile):  # a save lands on the saved record, read-only
        profile.robots_per_team = 2
        profile.save()
        resp = post(robot_url(team), FULL_PASS, follow=True)
        inspection = Inspection.objects.get(robot__team=team)
        assert resp.redirect_chain == [(robot_url(team, inspection=inspection.pk), 302)]
        assert resp.templates[0].name == "inspection/team_record.html"
        assert "Checklist saved for robot 1 (Pass)." in html(resp)

    with facet(
        inspector_client
    ):  # the checklist version is kept on the record; an edit reaches the next one
        checklist = InspectionPoint.objects.get(league=profile.league).checklist
        post(robot_url(team), FULL_PASS)
        inspection = Inspection.objects.get(robot__team=team)
        assert inspection.checklist_version == checklist.current_version()
        assert inspection.checklist_version.number == 1
        assert inspection.point == InspectionPoint.objects.get(league=profile.league)
        item = checklist.items.get(key="weight_g")
        item.label = "Robot mass"
        item.save()
        page = html(inspector_client.get(robot_url(team, inspection=inspection.pk)))
        assert "Weight" in page
        assert 'id="insp-form"' not in page and 'name="result"' not in page
        # Today's label is present only in the initially hidden comparison column.
        assert "<td>Robot mass" not in page
        assert '<th scope="col" data-comparison-cell hidden>' in page
        assert f"Checked against {checklist.name} v1" in page
        assert "Robot mass" in html(inspector_client.get(robot_url(team, new=1)))
        post(robot_url(team), FULL_PASS)  # the day's record is edited: latest wins
        inspection = Inspection.objects.get(robot__team=team)
        assert inspection.checklist_version.number == 2
        labels = {row["key"]: row["label"] for row in inspection.checklist_version.items}
        assert labels["weight_g"] == "Robot mass"


def facet_conditions_and_kicker(inspector_client, profile, team):
    cond = {**FULL_PASS, "result": CONDITIONAL}
    post = inspector_client.post

    def conditional(**extra):
        return post(robot_url(team), {**cond, **extra})

    with facet(inspector_client):  # a conditional result needs a condition
        resp = conditional(conditions="  \n ")
        assert resp.status_code == 400
        assert "needs at least one condition" in html(resp)
        assert not Inspection.objects.exists()

    # clause: IN-04.ro-4
    # clause: IN-092
    with facet(inspector_client):  # saved open; a new inspection carries no condition over
        resp = conditional(conditions="Tape the handle\nCover the gears\n", notes="")
        assert resp.status_code == 302
        inspection = Inspection.objects.get()
        assert inspection.is_open_conditional
        page = html(inspector_client.get(robot_url(team), follow=True))
        assert "Checklist saved for the robot (Conditional, 2 conditions open)." in page
        assert "Tape the handle" in html(inspector_client.get(robot_url(team)))
        tape = inspection.conditions.get(text="Tape the handle")
        tape.met_at = timezone.now()
        tape.save()
        conditional(conditions="tape the handle\nNew one")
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
        post(robot_url(team), FULL_PASS)  # a pass afterwards no longer counts the conditions
        inspection.refresh_from_db()
        assert inspection.result == PASS and not inspection.is_open_conditional
        assert not inspection.current_conditions().exists()

    with facet(inspector_client):  # no kicker passes
        resp = post(robot_url(team), {**FULL_PASS, "crit_kicker_compliant": "none"})
        assert resp.status_code == 302
        kicker = InspectionResult.objects.get(criterion_key="kicker_compliant")
        assert (kicker.value_choice, kicker.passed) == ("none", True)
        inspection = Inspection.objects.get()
        page = html(inspector_client.get(robot_url(team, inspection=inspection.pk)))
        assert "No kicker" in page and 'name="crit_kicker_compliant"' not in page

    with facet(inspector_client):  # a failing kicker contradicts pass
        resp = post(robot_url(team), {**FULL_PASS, "crit_kicker_compliant": "no"})
        assert resp.status_code == 400
        assert "contradicts the failing measurement" in html(resp)

    with facet(inspector_client):  # read-only history shows conditions and kicker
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


def facet_module_registry(client, host, tournament, profile, team):
    """Register, attach, detach, edit, delete and search modules; inspectors only read."""
    league = profile.league
    committee = lambda: staff_client(client, tournament, "soccer.committee")  # noqa: E731
    committee()

    with facet(client):  # an unassigned module; a duplicate MAC is refused
        resp = client.post(
            modules_url(tournament), {"mac_address": "a1b2c3d4e5f6", "label": "comm-1"}
        )
        assert resp.status_code == 302
        module = Module.objects.get(tournament=tournament)
        assert (module.mac_address, module.robot, module.team) == (MAC, None, None)
        resp = client.post(modules_url(tournament), {"mac_address": "a1-b2-c3-d4-e5-f6"})
        assert resp.status_code == 400
        assert "already registered" in html(resp)
        assert "data-error-summary" in html(resp)
        assert 'href="#id_mac_address"' in html(resp)
        assert Module.objects.count() == 1

    with facet(client):  # a module can name a team of its tournament, not another one's
        resp = client.post(
            modules_url(tournament), {"mac_address": MAC, "team": team.pk, "label": ""}
        )
        assert resp.status_code == 302
        assert Module.objects.get(mac_address=MAC).team == team
        page = html(client.get(modules_url(tournament)))
        assert f'<span class="pl-title">{league.name} ({league.abbrev})</span>' in page
        resp = client.post(
            modules_url(tournament),
            {"mac_address": "AA:AA:AA:AA:AA:AA", "team": TeamFactory().pk, "label": ""},
        )
        assert resp.status_code == 400
        assert Module.objects.count() == 1

    with facet(client):  # register, attach and detach on a robot
        robot = RobotFactory(team=team, number=1)
        register = module_url(team, "soccer:robot_module_register")
        client.post(register, {"mac_address": "a1b2c3d4e5f6"})
        registered = Module.objects.get(tournament=tournament)
        assert (registered.mac_address, registered.robot) == (MAC, robot)
        assert "already registered" in html(
            client.post(register, {"mac_address": MAC}, follow=True)
        )
        spare = ModuleFactory(tournament=tournament)
        attach = module_url(team, "soccer:robot_module_attach")
        assert client.post(attach, {"module_pk": ModuleFactory().pk}).status_code == 404
        assert client.post(attach, {"module_pk": spare.pk}).status_code == 302
        spare.refresh_from_db()
        assert spare.robot == robot
        detach = module_url(team, "soccer:robot_module_detach", module_pk=spare.pk)
        assert client.post(detach).status_code == 302
        spare.refresh_from_db()
        assert spare.robot is None
        assert Module.objects.filter(tournament=tournament).count() == 2
        response = client.post(attach, {}, follow=True)  # an empty assign says so
        assert response.status_code == 200 and "Pick a module to assign" in html(response)
        for missing in ("999999", "x"):
            assert client.post(attach, {"module_pk": missing}).status_code == 404

    with facet(client):  # the module routes of a rescue league are 404
        rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
        LeagueInspectionFactory(league=rescue, category="rescue_line", robots_per_team=1)
        rteam = TeamFactory(league=rescue)
        robot = RobotFactory(team=rteam, number=1)
        spare = ModuleFactory(tournament=tournament)
        attach = module_url(rteam, "soccer:robot_module_attach")
        register = module_url(rteam, "soccer:robot_module_register")
        detach = module_url(rteam, "soccer:robot_module_detach", module_pk=spare.pk)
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

    with facet(client):  # edit refuses a duplicate MAC and ignores an off-site next
        robot = RobotFactory(team=team, number=1)
        module = ModuleFactory(tournament=tournament, mac_address=MAC, robot=robot)
        ModuleFactory(tournament=tournament, mac_address="AA:AA:AA:AA:AA:AA", label="spare")
        url = modules_url(tournament, name="soccer:module_edit", pk=module.pk)
        resp = client.post(url, {"mac_address": "aa:aa:aa:aa:aa:aa", "label": ""})
        assert resp.status_code == 400
        assert "already registered" in html(resp)
        resp = client.post(
            url + "?next=https://evil.example.com/", {"mac_address": MAC, "label": "left motor"}
        )
        assert resp.status_code == 302
        assert resp["Location"] == modules_url(tournament)
        module.refresh_from_db()
        assert (module.label, module.robot) == ("left motor", robot)

        # The registry search and the assigned filter.
        spare = Module.objects.get(label="spare")

        def shown(**query):
            page = html(client.get(modules_url(tournament), query))
            return {m for m in (module, spare) if f'data-module="{m.pk}"' in page}, page

        assert shown()[0] == {module, spare}
        assert shown(q="a1:b2")[0] == {module}
        assert shown(q="SPARE")[0] == {spare}
        assert shown(q=team.name)[0] == {module}
        assert shown(q="#1")[0] == {module}
        assert shown(assigned="yes")[0] == {module}
        assert shown(assigned="no")[0] == {spare}
        found, page = shown(q="nothing like it")
        assert not found and "No modules match." in page

        assert (
            client.post(
                modules_url(tournament, name="soccer:module_delete", pk=spare.pk)
            ).status_code
            == 302
        )
        assert not Module.objects.filter(pk=spare.pk).exists()

    with facet(client):  # inspectors read the registry but do not register or edit
        RobotFactory(team=team, number=1)
        ModuleFactory(tournament=tournament, mac_address=MAC)
        staff_client(client, tournament, "soccer.inspector")
        registry = html(client.get(modules_url(tournament)))
        assert MAC in registry and "data-mac-scan" not in registry, "a list, no register form"
        assert "/edit/" not in registry
        desk = html(client.get(robot_url(team)))
        assert 'name="module_pk"' in desk, "assigning a registered module stays at the desk"
        assert module_url(team, "soccer:robot_module_register") not in desk


@pytest.mark.django_db
def test_scenarios(request, profile, team):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(request, profile, team) as get:  # archived_tournament_mints_no_placeholder_robots
        facet_archived_tournament_mints_no_placeholder_robots(
            inspector_client=get("inspector_client"),
            tournament=get("tournament"),
            profile=profile,
            team=team,
        )
    with facet(request, profile, team) as get:  # module_qr_filter_gives_one_team_or_the_reason
        facet_module_qr_filter_gives_one_team_or_the_reason(
            inspector_client=get("inspector_client"), profile=profile, team=team
        )
    with facet(request, profile, team) as get:  # recording_a_checklist
        facet_recording_a_checklist(
            inspector_client=get("inspector_client"),
            profile=profile,
            team=team,
            media_root=get("media_root"),
        )
    with facet(request, profile, team) as get:  # conditions_and_kicker
        facet_conditions_and_kicker(
            inspector_client=get("inspector_client"), profile=profile, team=team
        )
    with facet(request, profile, team) as get:  # module_registry
        facet_module_registry(
            client=get("client"),
            host=get("host"),
            tournament=get("tournament"),
            profile=profile,
            team=team,
        )
