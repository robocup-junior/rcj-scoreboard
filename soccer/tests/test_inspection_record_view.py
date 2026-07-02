import pytest
from django.urls import reverse

from core.tests.factories import (
    TeamFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.inspection import tournament_today
from soccer.models import Inspection, InspectionMeasurement
from soccer.tests.factories import LeagueInspectionProfileFactory

pytestmark = pytest.mark.django_db


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


def _setup():
    profile = LeagueInspectionProfileFactory(category="infrared", robots_per_team=1)
    team = TeamFactory(league=profile.league)
    return profile.league, team


def _setup_with_robots(robots_per_team):
    profile = LeagueInspectionProfileFactory(category="infrared", robots_per_team=robots_per_team)
    team = TeamFactory(league=profile.league)
    return profile.league, team


def _dashboard_url(league):
    return reverse(
        "soccer:inspection_dashboard",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )


def _url(league, team, number=1):
    return reverse(
        "soccer:robot_inspection",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": team.pk,
            "number": number,
        },
    )


def test_get_renders_form(client):
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    resp = client.get(_url(league, team))
    assert resp.status_code == 200
    # The combined dimensions and ball-zone criteria render as pass/fail.
    assert b"crit_dimensions_ok" in resp.content
    assert b"crit_ball_zone_ok" in resp.content


def test_post_creates_inspection_and_measurements(client):
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    resp = client.post(
        _url(league, team),
        {
            "crit_dimensions_ok": "true",
            "crit_ball_zone_ok": "true",
            "crit_weight_g": "1490",
            "crit_no_ir_emission": "true",
            "crit_voltage_v": "12",
            "crit_top_marker": "true",
            "crit_handle": "true",
            "crit_kicker_compliant": "true",
            "crit_colors_ok": "true",
            "result": Inspection.Result.PASS,
            "notes": "",
        },
    )
    assert resp.status_code in (302, 303)
    robot = team.robots.get(number=1)
    insp = Inspection.objects.get(robot=robot)
    assert insp.result == Inspection.Result.PASS
    assert insp.inspected_by is not None
    weight = InspectionMeasurement.objects.get(inspection=insp, criterion_key="weight_g")
    assert float(weight.value_number) == 1490
    assert weight.passed is True  # 1490 <= 1500
    # The combined dimensions verdict stores as a boolean pass.
    dims = InspectionMeasurement.objects.get(inspection=insp, criterion_key="dimensions_ok")
    assert dims.value_bool is True
    assert dims.passed is True


def test_post_redirects_to_missing_sibling_robot(client):
    league, team = _setup_with_robots(2)
    client.force_login(_editor(league.tournament))

    resp = client.post(
        _url(league, team, number=1),
        {"crit_weight_g": "1400", "result": Inspection.Result.PASS},
    )

    assert resp.status_code in (302, 303)
    assert resp["Location"] == _url(league, team, number=2)


def test_post_redirects_to_existing_but_uninspected_sibling(client):
    # Distinct from the missing-row case: robot 2's row exists (visited) but
    # has no inspection today, so it still needs attention.
    league, team = _setup_with_robots(2)
    client.force_login(_editor(league.tournament))
    client.get(_url(league, team, number=2))  # mints robot 2's row, no inspection
    assert team.robots.filter(number=2).exists()

    resp = client.post(
        _url(league, team, number=1),
        {"crit_weight_g": "1400", "result": Inspection.Result.PASS},
    )

    assert resp.status_code in (302, 303)
    assert resp["Location"] == _url(league, team, number=2)


def test_post_redirects_to_failed_sibling_robot(client):
    league, team = _setup_with_robots(2)
    client.force_login(_editor(league.tournament))
    client.get(_url(league, team, number=2))
    robot_2 = team.robots.get(number=2)
    Inspection.objects.create(
        robot=robot_2,
        inspection_date=tournament_today(league.tournament),
        result=Inspection.Result.FAIL,
    )

    resp = client.post(
        _url(league, team, number=1),
        {"crit_weight_g": "1400", "result": Inspection.Result.PASS},
    )

    assert resp.status_code in (302, 303)
    assert resp["Location"] == _url(league, team, number=2)


def test_post_redirects_to_dashboard_when_sibling_passed(client):
    league, team = _setup_with_robots(2)
    client.force_login(_editor(league.tournament))
    client.get(_url(league, team, number=2))
    robot_2 = team.robots.get(number=2)
    Inspection.objects.create(
        robot=robot_2,
        inspection_date=tournament_today(league.tournament),
        result=Inspection.Result.PASS,
    )

    resp = client.post(
        _url(league, team, number=1),
        {"crit_weight_g": "1400", "result": Inspection.Result.PASS},
    )

    assert resp.status_code in (302, 303)
    assert resp["Location"] == _dashboard_url(league)


def test_post_redirects_to_dashboard_when_sibling_conditional(client):
    league, team = _setup_with_robots(2)
    client.force_login(_editor(league.tournament))
    client.get(_url(league, team, number=2))
    robot_2 = team.robots.get(number=2)
    Inspection.objects.create(
        robot=robot_2,
        inspection_date=tournament_today(league.tournament),
        result=Inspection.Result.CONDITIONAL,
    )

    resp = client.post(
        _url(league, team, number=1),
        {"crit_weight_g": "1400", "result": Inspection.Result.PASS},
    )

    assert resp.status_code in (302, 303)
    assert resp["Location"] == _dashboard_url(league)


def test_post_redirects_to_dashboard_for_single_robot_team(client):
    league, team = _setup()
    client.force_login(_editor(league.tournament))

    resp = client.post(
        _url(league, team, number=1),
        {"crit_weight_g": "1400", "result": Inspection.Result.PASS},
    )

    assert resp.status_code in (302, 303)
    assert resp["Location"] == _dashboard_url(league)


def test_post_redirects_to_lowest_numbered_uncleared_sibling(client):
    league, team = _setup_with_robots(3)
    client.force_login(_editor(league.tournament))

    resp = client.post(
        _url(league, team, number=2),
        {"crit_weight_g": "1400", "result": Inspection.Result.PASS},
    )

    assert resp.status_code in (302, 303)
    assert resp["Location"] == _url(league, team, number=1)


def test_post_records_failing_boolean_dimensions(client):
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    client.post(
        _url(league, team),
        {
            "crit_dimensions_ok": "false",  # robot too big — scrutineer fails it
            "crit_no_ir_emission": "true",
            "result": Inspection.Result.FAIL,
        },
    )
    robot = team.robots.get(number=1)
    insp = Inspection.objects.get(robot=robot)
    dims = InspectionMeasurement.objects.get(inspection=insp, criterion_key="dimensions_ok")
    assert dims.value_bool is False
    assert dims.passed is False


def test_post_records_failing_measurement(client):
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    client.post(
        _url(league, team),
        {
            "crit_weight_g": "2000",  # over the 1500g limit
            "crit_no_ir_emission": "true",
            "result": Inspection.Result.FAIL,
        },
    )
    robot = team.robots.get(number=1)
    insp = Inspection.objects.get(robot=robot)
    weight = InspectionMeasurement.objects.get(inspection=insp, criterion_key="weight_g")
    assert weight.passed is False


def test_reinspection_edits_same_record(client):
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    url = _url(league, team)
    client.post(url, {"crit_weight_g": "1400", "result": Inspection.Result.PASS})
    client.post(url, {"crit_weight_g": "1300", "result": Inspection.Result.CONDITIONAL})
    robot = team.robots.get(number=1)
    assert Inspection.objects.filter(robot=robot).count() == 1
    insp = Inspection.objects.get(robot=robot)
    assert insp.result == Inspection.Result.CONDITIONAL
    weight = InspectionMeasurement.objects.get(inspection=insp, criterion_key="weight_g")
    assert float(weight.value_number) == 1300


def test_editor_cannot_inspect_in_other_tournament(client):
    league, _team = _setup()
    other_team = TeamFactory()  # different tournament
    client.force_login(_editor(league.tournament))
    resp = client.get(_url(league, other_team))
    assert resp.status_code == 404


def test_post_without_result_rerenders_no_inspection(client):
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    resp = client.post(_url(league, team), {"crit_weight_g": "1400"})  # no 'result'
    assert resp.status_code == 200
    assert "Location" not in resp.headers
    robot = team.robots.get(number=1)
    assert not Inspection.objects.filter(robot=robot).exists()


def test_robot_inspection_404_when_league_has_no_profile(client):
    from core.tests.factories import LeagueFactory, TeamFactory

    league = LeagueFactory()  # no LeagueInspectionProfile
    team = TeamFactory(league=league)
    client.force_login(_editor(league.tournament))
    resp = client.get(_url(league, team))
    assert resp.status_code == 404


def test_robot_number_outside_profile_404s_and_creates_nothing(client):
    league, team = _setup()  # robots_per_team=1
    client.force_login(_editor(league.tournament))
    for number in (0, 2, 999):
        resp = client.get(_url(league, team, number=number))
        assert resp.status_code == 404
    assert not team.robots.exclude(number=1).exists()


def test_pass_result_with_failing_measurement_is_rejected(client):
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    resp = client.post(
        _url(league, team),
        {
            "crit_weight_g": "2000",  # over the infrared 1500g limit
            "result": Inspection.Result.PASS,
        },
    )
    assert resp.status_code == 200  # re-rendered with errors
    assert b"contradicts the failing measurement" in resp.content
    robot = team.robots.get(number=1)
    assert not Inspection.objects.filter(robot=robot).exists()


def test_pass_result_with_failing_boolean_check_is_rejected(client):
    # BOOL counterpart of the NUMBER guardrail test above. Failing a pass/fail
    # check (dimensions_ok = No) and then marking the robot Pass is
    # contradictory and must be rejected — the most likely scrutineer mistake
    # now that the headline dimension/ball-zone criteria are pass/fail.
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    resp = client.post(
        _url(league, team),
        {
            "crit_dimensions_ok": "false",
            "result": Inspection.Result.PASS,
        },
    )
    assert resp.status_code == 200  # re-rendered with errors
    assert b"contradicts the failing measurement" in resp.content
    robot = team.robots.get(number=1)
    assert not Inspection.objects.filter(robot=robot).exists()


def test_conditional_result_with_failing_measurement_is_allowed(client):
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    resp = client.post(
        _url(league, team),
        {
            "crit_weight_g": "2000",
            "result": Inspection.Result.CONDITIONAL,
        },
    )
    assert resp.status_code in (302, 303)
    robot = team.robots.get(number=1)
    assert Inspection.objects.get(robot=robot).result == Inspection.Result.CONDITIONAL


def test_past_date_robot_page_is_readonly(client):
    import datetime

    from soccer.inspection import tournament_today

    league, team = _setup()  # infrared, robots_per_team=1; weight limit 1500
    client.force_login(_editor(league.tournament))
    client.get(_url(league, team))  # ensure robot #1 exists
    robot = team.robots.get(number=1)
    past = tournament_today(league.tournament) - datetime.timedelta(days=1)
    insp = Inspection.objects.create(
        robot=robot, inspection_date=past, result=Inspection.Result.PASS, notes="looked good"
    )
    InspectionMeasurement.objects.create(
        inspection=insp, criterion_key="weight_g", value_number=1400, passed=True
    )

    resp = client.get(_url(league, team), {"date": past.isoformat()})
    assert resp.status_code == 200
    assert b"read-only" in resp.content  # banner
    assert b"Save inspection" not in resp.content  # not the editable form
    assert b"1400" in resp.content and b"looked good" in resp.content  # recorded state shown


def _add_photo(robot, settings, tmp_path):
    import io

    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    from soccer.models import RobotPhoto

    settings.MEDIA_ROOT = tmp_path
    buf = io.BytesIO()
    Image.new("RGB", (10, 10), "red").save(buf, format="PNG")
    return RobotPhoto.objects.create(
        robot=robot, image=SimpleUploadedFile("robot.png", buf.getvalue(), "image/png")
    )


def test_inspection_save_adopts_same_day_untagged_photos(client, settings, tmp_path):
    # Natural workflow: photograph the robot first, record results after.
    # The upload view can't tag an inspection that doesn't exist yet, so
    # the recording POST must adopt today's untagged photos — without
    # claiming strays from earlier days.
    import datetime

    league, team = _setup()
    client.force_login(_editor(league.tournament))
    client.get(_url(league, team))
    robot = team.robots.get(number=1)

    photo_today = _add_photo(robot, settings, tmp_path)
    photo_stale = _add_photo(robot, settings, tmp_path)
    type(photo_stale).objects.filter(pk=photo_stale.pk).update(
        created_at=photo_stale.created_at - datetime.timedelta(days=3)
    )

    client.post(_url(league, team), {"crit_weight_g": "1400", "result": Inspection.Result.PASS})
    inspection = Inspection.objects.get(robot=robot)
    photo_today.refresh_from_db()
    photo_stale.refresh_from_db()
    assert photo_today.inspection == inspection
    assert photo_stale.inspection is None


def test_readonly_page_lists_that_days_photos(client, settings, tmp_path):
    import datetime

    from soccer.inspection import tournament_today

    league, team = _setup()
    client.force_login(_editor(league.tournament))
    client.get(_url(league, team))
    robot = team.robots.get(number=1)
    past = tournament_today(league.tournament) - datetime.timedelta(days=1)
    insp = Inspection.objects.create(
        robot=robot, inspection_date=past, result=Inspection.Result.PASS
    )
    photo = _add_photo(robot, settings, tmp_path)
    type(photo).objects.filter(pk=photo.pk).update(inspection=insp)

    resp = client.get(_url(league, team), {"date": past.isoformat()})
    assert resp.status_code == 200
    image_url = reverse(
        "soccer:robot_photo_image",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": team.pk,
            "number": 1,
            "photo_pk": photo.pk,
        },
    )
    assert image_url.encode() in resp.content


def test_post_with_past_date_still_writes_today(client):
    # The recording POST ignores ?date= and always writes today, so viewing
    # a past day can never let an edit leak onto the historical record.
    import datetime

    from soccer.inspection import tournament_today

    league, team = _setup()
    client.force_login(_editor(league.tournament))
    client.get(_url(league, team))
    robot = team.robots.get(number=1)
    today = tournament_today(league.tournament)
    past = today - datetime.timedelta(days=1)
    past_insp = Inspection.objects.create(
        robot=robot, inspection_date=past, result=Inspection.Result.PASS
    )

    client.post(
        _url(league, team) + f"?date={past.isoformat()}",
        {"crit_weight_g": "1400", "result": Inspection.Result.FAIL},
    )
    past_insp.refresh_from_db()
    assert past_insp.result == Inspection.Result.PASS  # untouched
    assert Inspection.objects.filter(robot=robot, inspection_date=today).count() == 1


def test_photo_adoption_is_audit_logged(client, settings, tmp_path):
    """Adoption ties a photo to the day's inspection — that's the
    "photo became evidence" moment, and it must leave an auditlog
    trail like the upload-time tagging does (queryset .update() would
    skip the save signals auditlog hooks)."""
    from auditlog.models import LogEntry
    from django.contrib.contenttypes.models import ContentType

    from soccer.models import RobotPhoto

    league, team = _setup()
    client.force_login(_editor(league.tournament))
    client.get(_url(league, team))
    robot = team.robots.get(number=1)
    photo = _add_photo(robot, settings, tmp_path)

    pre = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(RobotPhoto), object_pk=str(photo.pk)
    ).count()
    client.post(_url(league, team), {"crit_weight_g": "1400", "result": Inspection.Result.PASS})
    photo.refresh_from_db()
    assert photo.inspection is not None
    post = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(RobotPhoto), object_pk=str(photo.pk)
    ).count()
    assert post == pre + 1
