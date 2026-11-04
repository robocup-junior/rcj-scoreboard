"""Inspection domain rules: criteria, MAC normalisation, statuses, model and form guards."""

import datetime
from unittest import mock

import pytest
from auditlog.registry import auditlog
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse

from core.models import League
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from soccer.inspection import (
    league_inspection_robots,
    mint_robots,
    team_inspection_statuses,
    tournament_today,
)
from soccer.inspection_criteria import NUMBER, Criterion
from soccer.inspection_forms import (
    LeagueInspectionProfileForm,
    ModuleForm,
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


def team_inspection_status(team, date):
    profile = getattr(team.league, "inspection_profile", None)
    return team_inspection_statuses([(team.pk, date)], {team.pk: profile})[(team.pk, date)]


def team_inspection_robots(team, date):
    profile = getattr(team.league, "inspection_profile", None)
    return league_inspection_robots([team], profile, date)[team.pk]


@pytest.mark.parametrize(
    "criterion, kwargs, expected",
    [(Criterion("len", "Len", NUMBER, "cm", limit=18.0), {"value_number": 18.0}, True)],
)
def test_criterion_evaluate(criterion, kwargs, expected):
    assert criterion.evaluate(**kwargs) is expected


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

    def test_robots_mix_cleared_failed_and_pending_on_the_date_only(self):
        team = TeamFactory(league=LeagueInspectionProfileFactory(robots_per_team=3).league)
        one, two, three = (RobotFactory(team=team, number=n) for n in (1, 2, 3))
        InspectionFactory(robot=one, inspection_date=DAY, result="conditional", notes="loose")
        InspectionFactory(robot=two, inspection_date=DAY, result="fail", notes="too heavy")
        # Other days never leak in, whether the robot is pending or recorded on DAY.
        InspectionFactory(robot=three, inspection_date=DAY - datetime.timedelta(days=1))
        InspectionFactory(robot=one, inspection_date=DAY + datetime.timedelta(days=1), notes="x")
        assert team_inspection_robots(team, DAY) == [
            {"robot": 1, "status": "conditional", "note": "loose"},
            {"robot": 2, "status": "failed", "note": "too heavy"},
            {"robot": 3, "status": "missing", "note": ""},
        ]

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
    @pytest.mark.parametrize("robots, valid", [(2, True)])
    def test_profile_form_robots_per_team(self, robots, valid):
        form = LeagueInspectionProfileForm(data={"category": "vision", "robots_per_team": robots})
        assert form.is_valid() is valid

    @pytest.mark.parametrize("league_type", [League.Type.RESCUE])
    def test_non_soccer_profile_form_uses_fixed_profile(self, league_type):
        form = LeagueInspectionProfileForm(data={}, league=LeagueFactory(league_type=league_type))
        assert form.is_valid(), form.errors
        profile = form.save(commit=False)
        assert (profile.category, profile.robots_per_team) == (league_type, 1)

    def test_module_form_accepts_unseparated_mac(self):
        form = ModuleForm(data={"mac_address": "a1b2c3d4e5f6", "module_type": "comm"})
        assert form.is_valid(), form.errors

    def test_record_form_rejects_blank_result_and_negative_measurement(self):
        form_class = build_inspection_form_class("vision")
        assert form_class().fields["result"].choices[0][0] == ""
        assert "result" in form_class({"result": ""}).errors
        assert "crit_voltage_v" in form_class({"crit_voltage_v": "-21", "result": "pass"}).errors


@pytest.mark.django_db
class TestConditionalStatus:
    def _team(self):
        return TeamFactory(league=LeagueInspectionProfileFactory(robots_per_team=2).league)

    def test_rollup_ranks_missing_failed_conditional_ok(self):
        from soccer.inspection import rollup_status

        row = lambda status: {"robot": 1, "status": status, "note": ""}  # noqa: E731
        assert rollup_status([row("ok"), row("conditional")]) == "conditional"
        assert rollup_status([row("conditional"), row("failed")]) == "failed"
        assert rollup_status([row("conditional"), row("missing")]) == "missing"
        assert rollup_status([row("ok"), row("ok")]) == "ok"

    def test_open_conditional_is_conditional_and_cleared_is_ok(self):
        team = self._team()
        one, two = (RobotFactory(team=team, number=n) for n in (1, 2))
        InspectionFactory(robot=two, inspection_date=DAY)
        inspection = InspectionFactory(robot=one, inspection_date=DAY, result="conditional")
        assert team_inspection_status(team, DAY) == "conditional"
        inspection.cleared_at = datetime.datetime(2026, 6, 10, 12, tzinfo=datetime.UTC)
        inspection.cleared_how = "committee"
        inspection.save()
        assert team_inspection_status(team, DAY) == "ok"

    def test_only_a_conditional_can_be_cleared(self):
        inspection = InspectionFactory(result="pass")
        inspection.cleared_at = datetime.datetime(2026, 6, 10, 12, tzinfo=datetime.UTC)
        with pytest.raises(IntegrityError), transaction.atomic():
            inspection.save()

    def test_kicker_choice_criterion(self):
        from soccer.inspection_criteria import template_for

        for category in ("vision", "entry_ir"):
            kicker = next(c for c in template_for(category) if c.key == "kicker_compliant")
            assert [kicker.evaluate(value_choice=v) for v in ("yes", "none", "no", "")] == [
                True,
                True,
                False,
                None,
            ]


@pytest.mark.django_db
def test_a_choice_measurement_shows_its_answer_in_str_and_admin(admin_client):
    inspection = InspectionFactory(inspection_date=DAY)
    kicker = InspectionMeasurement.objects.create(
        inspection=inspection, criterion_key="kicker_compliant", value_choice="yes"
    )
    assert str(kicker) == "kicker_compliant = yes"
    page = admin_client.get(reverse("admin:soccer_inspectionmeasurement_changelist")).content
    assert b'class="field-value_choice">yes<' in page
