"""Inspection domain rules: criteria, MAC normalisation, statuses, model and form guards."""

import datetime
from unittest import mock

import pytest
from auditlog.registry import auditlog
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.models import League
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from soccer.inspection import (
    mint_robots,
    normalize_mac,
    team_inspection_robots,
    team_inspection_status,
    tournament_today,
)
from soccer.inspection_criteria import BOOL, NUMBER, Criterion, template_for
from soccer.inspection_forms import (
    LeagueInspectionProfileForm,
    ModuleForm,
    RobotPhotoForm,
    build_inspection_form_class,
)
from soccer.models import (
    Inspection,
    InspectionMeasurement,
    LeagueInspectionProfile,
    Module,
    Robot,
    RobotPhoto,
    robot_photo_path,
)
from soccer.tests.factories import (
    InspectionFactory,
    LeagueInspectionProfileFactory,
    RobotFactory,
)

DAY = datetime.date(2026, 6, 10)
MAC = "A1:B2:C3:D4:E5:F6"


@pytest.mark.parametrize(
    "criterion, kwargs, expected",
    [
        (Criterion("len", "Len", NUMBER, "cm", limit=18.0), {"value_number": 18.0}, True),
        (Criterion("len", "Len", NUMBER, "cm", limit=18.0), {"value_number": 18.1}, False),
        (Criterion("len", "Len", NUMBER, "cm", limit=18.0), {"value_number": None}, None),
        (Criterion("w", "Weight", NUMBER, "g"), {"value_number": 9999}, True),
        (Criterion("top", "Top", BOOL), {"value_bool": True}, True),
        (Criterion("top", "Top", BOOL), {"value_bool": False}, False),
        (Criterion("top", "Top", BOOL), {"value_bool": None}, None),
    ],
)
def test_criterion_evaluate(criterion, kwargs, expected):
    assert criterion.evaluate(**kwargs) is expected


@pytest.mark.parametrize(
    "category, dimensions_label, has_weight",
    [("vision", "18 cm", False), ("infrared", "22 cm", True)],
)
def test_category_templates(category, dimensions_label, has_weight):
    crits = {c.key: c for c in template_for(category)}
    assert dimensions_label in crits["dimensions_ok"].label
    assert crits["dimensions_ok"].kind == crits["ball_zone_ok"].kind == BOOL
    assert "1.5 cm" in crits["ball_zone_ok"].label
    assert {"voltage_v", "top_marker"} <= crits.keys()
    assert ("weight_g" in crits) is has_weight
    assert ("no_ir_emission" in crits) is has_weight
    if has_weight:
        assert crits["weight_g"].limit == 1500.0
    with pytest.raises(KeyError):
        template_for("entry")


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("a1:b2:c3:d4:e5:f6", MAC),
        ("a1b2c3d4e5f6", MAC),
        ("A1-B2-C3-D4-E5-F6", MAC),
        ("a1b2.c3d4.e5f6", MAC),
        # Anything else is left for the validator to reject; hex is never harvested.
        ("not-a-mac", "NOT-A-MAC"),
        ("xxA1B2C3D4E5F6yy", "XXA1B2C3D4E5F6YY"),
        ("A1/B2/C3/D4/E5/F6", "A1/B2/C3/D4/E5/F6"),
    ],
)
def test_normalize_mac(raw, expected):
    assert normalize_mac(raw) == expected


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"value_number": 0}, "k = 0"),
        ({"value_number": 12.5}, "k = 12.5"),
        ({"value_bool": False}, "k = False"),
        ({"value_bool": True}, "k = True"),
        ({}, "k = None"),
    ],
)
def test_measurement_str_keeps_falsy_values(kwargs, expected):
    assert str(InspectionMeasurement(criterion_key="k", **kwargs)) == expected


@pytest.mark.django_db
class TestRobotsAndStatus:
    def test_mint_robots_is_idempotent_and_never_deletes(self):
        profile = LeagueInspectionProfileFactory(robots_per_team=3)
        team = TeamFactory(league=profile.league)
        mint_robots([team], profile)
        mint_robots([team], profile)
        assert [r.number for r in team.robots.order_by("number")] == [1, 2, 3]
        profile.robots_per_team = 1
        mint_robots([team], profile)
        assert team.robots.count() == 3

    @pytest.mark.parametrize(
        "results, expected",
        [
            (["pass"], "missing"),  # robot 2 has no record
            (["pass", "fail"], "failed"),
            (["pass", "conditional"], "ok"),
        ],
    )
    def test_team_status(self, results, expected):
        team = TeamFactory(league=LeagueInspectionProfileFactory(robots_per_team=2).league)
        RobotFactory(team=team, number=2)
        for number, result in enumerate(results, 1):
            robot, _ = Robot.objects.get_or_create(team=team, number=number)
            InspectionFactory(robot=robot, inspection_date=DAY, result=result)
        assert team_inspection_status(team, DAY) == expected

    def test_status_missing_without_profile(self):
        assert team_inspection_status(TeamFactory(), DAY) == "missing"

    def test_status_follows_profile_size(self):
        profile = LeagueInspectionProfileFactory(robots_per_team=2)
        team = TeamFactory(league=profile.league)
        mint_robots([team], profile)
        for robot in team.robots.all():
            InspectionFactory(robot=robot, inspection_date=DAY)
        assert team_inspection_status(team, DAY) == "ok"
        # Raising the profile flags the not-yet-minted robot 3 as uninspected ...
        profile.robots_per_team = 3
        profile.save()
        team.refresh_from_db()
        assert team_inspection_status(team, DAY) == "missing"
        # ... and lowering it again stops the minted, uninspected surplus robot counting.
        mint_robots([team], profile)
        profile.robots_per_team = 2
        profile.save()
        team.refresh_from_db()
        assert team_inspection_status(team, DAY) == "ok"
        assert team.robots.count() == 3

    def test_robots_pending_per_slot_without_robots_or_inspections(self):
        team = TeamFactory(league=LeagueInspectionProfileFactory(robots_per_team=2).league)
        assert team_inspection_robots(team, DAY) == [
            {"robot": 1, "status": "missing", "note": ""},
            {"robot": 2, "status": "missing", "note": ""},
        ]
        assert not team.robots.exists()  # read-only: never mints Robot rows
        assert team_inspection_robots(TeamFactory(), DAY) == []  # league without a profile

    def test_robots_mix_cleared_failed_and_pending_on_the_date_only(self):
        team = TeamFactory(league=LeagueInspectionProfileFactory(robots_per_team=3).league)
        one, two, three = (RobotFactory(team=team, number=n) for n in (1, 2, 3))
        InspectionFactory(robot=one, inspection_date=DAY, result="conditional", notes="loose")
        InspectionFactory(robot=two, inspection_date=DAY, result="fail", notes="too heavy")
        # Other days never leak in, whether the robot is pending or recorded on DAY.
        InspectionFactory(robot=three, inspection_date=DAY - datetime.timedelta(days=1))
        InspectionFactory(robot=one, inspection_date=DAY + datetime.timedelta(days=1), notes="x")
        assert team_inspection_robots(team, DAY) == [
            {"robot": 1, "status": "ok", "note": "loose"},
            {"robot": 2, "status": "failed", "note": "too heavy"},
            {"robot": 3, "status": "missing", "note": ""},
        ]

    def test_robots_exclude_surplus_robots(self):
        profile = LeagueInspectionProfileFactory(robots_per_team=2)
        team = TeamFactory(league=profile.league)
        first, surplus = (RobotFactory(team=team, number=n) for n in (1, 2))
        InspectionFactory(robot=first, inspection_date=DAY, result="pass")
        InspectionFactory(robot=surplus, inspection_date=DAY, result="fail", notes="surplus")
        InspectionFactory(robot=RobotFactory(team=team, number=5), inspection_date=DAY)
        profile.robots_per_team = 1  # robot 2 becomes surplus; its history is kept
        profile.save()
        team.refresh_from_db()
        assert team_inspection_robots(team, DAY) == [{"robot": 1, "status": "ok", "note": ""}]

    def test_tournament_today_uses_tournament_timezone(self):
        fixed = datetime.datetime(2026, 6, 10, 23, 0, tzinfo=datetime.UTC)
        with mock.patch("soccer.inspection.timezone.now", return_value=fixed):
            east = TournamentFactory(timezone="Pacific/Kiritimati")
            assert tournament_today(east) == datetime.date(2026, 6, 11)
            assert tournament_today(TournamentFactory(timezone="Pacific/Honolulu")) == DAY
            assert tournament_today(TournamentFactory(timezone="Not/AZone")) == DAY  # UTC


@pytest.mark.django_db
class TestModels:
    def test_profile_defaults_and_bounds(self):
        league = LeagueFactory()
        profile = LeagueInspectionProfile.objects.create(league=league, category="infrared")
        assert profile.robots_per_team == 2
        with pytest.raises(IntegrityError), transaction.atomic():
            LeagueInspectionProfile.objects.create(league=league, category="vision")
        with pytest.raises(ValidationError) as exc:
            LeagueInspectionProfileFactory.build(robots_per_team=5000).full_clean(
                exclude=["league"]
            )
        assert "robots_per_team" in exc.value.message_dict

    def test_robot_number_unique_per_team_and_positive(self):
        team = TeamFactory()
        Robot.objects.create(team=team, number=1)
        Robot.objects.create(team=TeamFactory(), number=1)
        for number in (1, 0):
            with pytest.raises(IntegrityError), transaction.atomic():
                Robot.objects.create(team=team, number=number)

    def test_module_mac_normalised_validated_and_unique_per_tournament(self):
        tournament = TournamentFactory()
        module = Module.objects.create(tournament=tournament, mac_address="a1b2c3d4e5f6")
        assert module.mac_address == MAC
        Module.objects.create(tournament=TournamentFactory(), mac_address=MAC)
        with pytest.raises(IntegrityError), transaction.atomic():
            Module.objects.create(tournament=tournament, mac_address="a1-b2-c3-d4-e5-f6")
        with pytest.raises(ValidationError):
            Module.objects.create(tournament=tournament, mac_address="not-a-mac")

    def test_module_robot_must_share_tournament(self):
        profile = LeagueInspectionProfileFactory()
        tournament = profile.league.tournament
        own = RobotFactory(team=TeamFactory(league=profile.league))
        assert Module.objects.create(tournament=tournament, mac_address=MAC, robot=own).pk
        with pytest.raises(ValidationError) as exc:
            Module.objects.create(
                tournament=tournament, mac_address="AA:BB:CC:DD:EE:FF", robot=RobotFactory()
            )
        assert "robot" in exc.value.message_dict

    def test_one_inspection_per_robot_day_and_measurement_per_criterion(self):
        inspection = InspectionFactory(inspection_date=DAY)
        with pytest.raises(IntegrityError), transaction.atomic():
            InspectionFactory(robot=inspection.robot, inspection_date=DAY, result="fail")
        InspectionMeasurement.objects.create(inspection=inspection, criterion_key="weight_g")
        with pytest.raises(IntegrityError), transaction.atomic():
            InspectionMeasurement.objects.create(inspection=inspection, criterion_key="weight_g")
        assert {Inspection.Result.PASS, Inspection.Result.CONDITIONAL} == Inspection.OK_RESULTS

    def test_photo_inspection_must_belong_to_same_robot(self):
        inspection = InspectionFactory()
        robot = inspection.robot
        assert RobotPhoto.objects.create(robot=robot, image="r/x.png", inspection=inspection).pk
        assert RobotPhoto.objects.create(robot=robot, image="r/y.png").inspection is None
        with pytest.raises(ValidationError) as exc:
            RobotPhoto.objects.create(robot=RobotFactory(), image="r/z.png", inspection=inspection)
        assert "inspection" in exc.value.message_dict
        team = robot.team
        path = robot_photo_path(RobotPhoto(robot=robot), "front.jpg")
        assert path == f"robots/{team.league.tournament_id}/{team.pk}/front.jpg"

    def test_inspection_models_are_audited(self):
        registered = auditlog.get_models()
        for model in (
            LeagueInspectionProfile,
            Robot,
            Module,
            Inspection,
            InspectionMeasurement,
            RobotPhoto,
        ):
            assert model in registered


@pytest.mark.django_db
class TestForms:
    @pytest.mark.parametrize("robots, valid", [(2, True), (0, False)])
    def test_profile_form_robots_per_team(self, robots, valid):
        form = LeagueInspectionProfileForm(data={"category": "vision", "robots_per_team": robots})
        assert form.is_valid() is valid

    def test_soccer_profile_form_requires_category_from_soccer_choices(self):
        form = LeagueInspectionProfileForm(
            data={"robots_per_team": 2}, league=LeagueFactory(league_type=League.Type.SOCCER)
        )
        assert "category" in form.errors
        assert {value for value, _ in form.fields["category"].choices if value} == {
            "vision",
            "infrared",
        }

    @pytest.mark.parametrize("league_type", [League.Type.RESCUE, League.Type.ONSTAGE])
    def test_non_soccer_profile_form_uses_fixed_profile(self, league_type):
        form = LeagueInspectionProfileForm(data={}, league=LeagueFactory(league_type=league_type))
        assert form.is_valid(), form.errors
        profile = form.save(commit=False)
        assert (profile.category, profile.robots_per_team) == (league_type, 1)

    def test_photo_form_requires_image(self):
        assert "image" in RobotPhotoForm(data={"caption": "front"}, files={}).errors

    def test_module_form_accepts_unseparated_mac(self):
        form = ModuleForm(data={"mac_address": "a1b2c3d4e5f6", "module_type": "comm"})
        assert form.is_valid(), form.errors

    def test_record_form_fields_follow_category(self):
        infrared = build_inspection_form_class("infrared")().fields
        for name in ("dimensions_ok", "ball_zone_ok", "weight_g", "no_ir_emission", "top_marker"):
            assert f"crit_{name}" in infrared
        assert {"result", "notes"} <= infrared.keys()
        assert "crit_weight_g" not in build_inspection_form_class("vision")().fields

    def test_record_form_rejects_blank_result_and_negative_measurement(self):
        form_class = build_inspection_form_class("vision")
        assert form_class().fields["result"].choices[0][0] == ""
        assert "result" in form_class({"result": ""}).errors
        assert "crit_voltage_v" in form_class({"crit_voltage_v": "-21", "result": "pass"}).errors
