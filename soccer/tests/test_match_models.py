"""soccer.Match: code generation, state machine, per-status invariants and version bumps."""

import contextlib
import time

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import CheckConstraint
from django.db.models.deletion import ProtectedError
from django.utils import timezone

from core.models import StageRound
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SWISS, Match
from soccer.tests.factories import MatchFactory, report_match
from tests.facets import cases, facet

S = Match.Status
WIN = 3  # default Tournament.points_win
_EMPTY = {
    "home_goals": None,
    "away_goals": None,
    "home_points": None,
    "away_points": None,
    "reported_by": None,
    "reported_at": None,
}


def _shape(status):
    """Field values forming a valid row in ``status``."""
    reported = {"reported_by": UserFactory(), "reported_at": timezone.now()}
    return {
        **_EMPTY,
        "status": status,
        **{
            S.SCHEDULED: {},
            S.CANCELLED: {},
            S.COMPLETED: {"home_goals": 2, "away_goals": 1, **reported},
            S.FORFEITED: {"home_points": WIN, "away_points": 0, **reported},
            S.WITHDRAWN_FORFEIT: {
                "home_goals": 0,
                "away_goals": 0,
                "home_points": WIN,
                "away_points": 0,
                **reported,
            },
        }[status],
    }


def _apply(match, **fields):
    for name, value in fields.items():
        setattr(match, name, value)
    return match


def _bye(stage=None, **fields):
    stage = stage or StageFactory()
    return Match(
        stage=stage,
        sequence=fields.pop("sequence", 1),
        home_team=fields.pop("home_team", TeamFactory(league=stage.league)),
        is_bye=True,
        **fields,
    )


def facet_status_check_constraint_lists_every_enum_value():
    """Meta cannot reference ``Status.values``, so the list is pinned by hand."""
    [constraint] = [
        c
        for c in Match._meta.constraints
        if isinstance(c, CheckConstraint) and c.name == "soccer_match_status_valid"
    ]
    assert set(constraint.condition.children[0][1]) == set(S.values)


class TestCode:
    def facet_bye_code_always_carries_the_suffix(self, code, via):
        """Otherwise uniqueness would be checked against a different string than is stored."""
        m = _bye(StageFactory(league=LeagueFactory(abbrev="LW"), order=1), sequence=3, code=code)
        getattr(m, via)()
        assert m.code == "LW#1:03:BYE"

    def facet_duplicate_across_stages_of_one_tournament_is_rejected(self):
        league = LeagueFactory(abbrev="LW")
        MatchFactory(stage=StageFactory(league=league, order=1), sequence=1)
        m = MatchFactory.build(stage=StageFactory(league=league, order=2), sequence=5)
        m.code = "LW#1:01"
        with pytest.raises(ValidationError) as exc:
            m.full_clean()
        assert "code" in exc.value.message_dict

    @pytest.mark.django_db
    def test_scenarios(self, request):
        """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
        for p0 in cases(("code", "via"), [("", "save"), ("LW#1:03", "clean")]):
            with facet(request):  # bye_code_always_carries_the_suffix
                self.facet_bye_code_always_carries_the_suffix(**p0)
        with facet(request):  # duplicate_across_stages_of_one_tournament_is_rejected
            self.facet_duplicate_across_stages_of_one_tournament_is_rejected()


def facet_db_constraints_backstop_bulk_create(fields):
    stage = StageFactory()
    MatchFactory(stage=stage, sequence=1)
    teams = {side: TeamFactory(league=stage.league) for side in ("home_team", "away_team")}
    row = Match(stage=stage, tournament=stage.league.tournament, code="X#1:02", **teams, **fields)
    with pytest.raises(IntegrityError):
        Match.objects.bulk_create([row])


def facet_transition_matrix(source, target):
    """Scheduled may go anywhere; every other status may only be re-saved as itself."""
    m = _apply(MatchFactory(), **_shape(source))
    m.save()
    _apply(m, **_shape(target))
    if source in (S.SCHEDULED, target):
        m.save()
        m.refresh_from_db()
        assert m.status == target
    else:
        with pytest.raises(ValidationError, match="reopen endpoint"):
            m.save()


def facet_invalid_status_shapes_are_rejected(status, overrides):
    with pytest.raises(ValidationError):
        _apply(MatchFactory(), **{**_shape(status), **overrides}).save()


def facet_completed_points_are_auto_filled_only_when_both_are_null(goals, points, stored):
    m = report_match(MatchFactory(), *goals, home_points=points[0], away_points=points[1])
    assert (m.home_points, m.away_points) == stored


class TestBye:
    def facet_save_fills_the_canonical_shape(self):
        m = _bye()
        m.save()
        assert m.status == S.COMPLETED
        assert (m.home_goals, m.away_goals, m.home_points, m.away_points) == (10, 0, WIN, 0)
        assert m.code.endswith(":BYE")

    def facet_rejects_a_missing_home_or_any_away_side(self, field):
        stage = StageFactory()
        value = {
            "home_team": None,
            "away_team": TeamFactory(league=stage.league),
            "home_placeholder": "Winner of QF1",
        }[field]
        with pytest.raises(ValidationError) as exc:
            _bye(stage, **{field: value}).save()
        assert field in exc.value.message_dict

    def facet_goal_and_point_errors_accumulate_per_field(self):
        m = _bye(status=S.COMPLETED, home_goals=5, away_goals=3, home_points=0, away_points=0)
        errors = m._validation_errors()  # skip the auto-fill that would mask the shape
        assert {"home_goals", "away_goals", "home_points"} <= set(errors)

    def facet_uses_the_league_bye_goals_override(self):
        league = LeagueFactory(tournament=TournamentFactory(points_win=3), bye_home_goals=5)
        m = _bye(StageFactory(league=league))
        m.save()
        assert (m.home_goals, m.away_goals, m.home_points) == (5, 0, 3)

    @pytest.mark.sweep
    @pytest.mark.django_db
    def test_scenarios(self, request):
        """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
        with facet(request):  # save_fills_the_canonical_shape
            self.facet_save_fills_the_canonical_shape()
        for p0 in cases("field", ["home_team", "home_placeholder"]):
            with facet(request):  # rejects_a_missing_home_or_any_away_side
                self.facet_rejects_a_missing_home_or_any_away_side(**p0)
        with facet(request):  # goal_and_point_errors_accumulate_per_field
            self.facet_goal_and_point_errors_accumulate_per_field()
        with facet(request):  # uses_the_league_bye_goals_override
            self.facet_uses_the_league_bye_goals_override()


class TestVersionAndUpdateFields:
    def facet_version_bumps_once_per_update_save_only(self):
        m = MatchFactory()
        assert m.version == 0
        m.clean()
        m.clean()  # form re-validation must not bump
        for expected in (1, 2):
            m.comment = f"edit {expected}"
            m.save()
            m.refresh_from_db()
            assert m.version == expected
        report_match(m, 2, 1)
        assert m.version == 3

    def facet_restricted_update_fields_still_persist_auto_columns(self):
        m = MatchFactory()
        initial = m.updated_at
        time.sleep(0.01)
        m.comment = "changed"
        m.save(update_fields=["comment"])
        m.refresh_from_db()
        assert (m.version, m.comment) == (1, "changed")
        assert m.updated_at > initial

        _apply(m, **_shape(S.COMPLETED))
        m.save(update_fields=["status", "home_goals", "away_goals", "reported_by", "reported_at"])
        m.refresh_from_db()
        assert (m.home_points, m.away_points) == (WIN, 0)

    @pytest.mark.sweep
    @pytest.mark.django_db
    def test_scenarios(self, request):
        """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
        with facet(request):  # version_bumps_once_per_update_save_only
            self.facet_version_bumps_once_per_update_save_only()
        with facet(request):  # restricted_update_fields_still_persist_auto_columns
            self.facet_restricted_update_fields_still_persist_auto_columns()


def facet_team_delete_is_protected_while_a_match_references_it():
    with pytest.raises(ProtectedError):
        MatchFactory().home_team.delete()


def facet_clean_on_a_row_without_stage_raises_nothing_but_validation_errors():
    with contextlib.suppress(ValidationError):
        Match(sequence=1, status=S.SCHEDULED).clean()


def facet_a_match_cannot_be_saved_off_a_soccer_stage_or_league(league_type, league_app):
    stage = StageFactory(
        league=LeagueFactory(league_type=league_type),
        league_app=league_app,
        stage_type=STAGE_TYPE_ROUND_ROBIN,
    )
    with pytest.raises(ValidationError) as caught:
        Match(stage=stage, sequence=1, status=S.SCHEDULED).save()
    assert "stage" in caught.value.message_dict
    assert not Match.objects.exists()


def facet_cross_table_invariants(problem):
    stage = StageFactory()
    other_league = LeagueFactory(tournament=stage.league.tournament)
    home = TeamFactory(league=other_league if problem == "home_league" else stage.league)
    away = TeamFactory(league=other_league if problem == "away_league" else stage.league)
    m = Match(
        stage=stage,
        sequence=1,
        home_team=home,
        away_team=home if problem == "same_team" else away,
        field=FieldFactory() if problem == "field" else None,
    )
    with pytest.raises(ValidationError):
        m.save()


def facet_stage_round_invariants(stage_type, round_stage, valid):
    stage = StageFactory(stage_type=stage_type)
    round_ = {
        None: None,
        "own": StageRound.objects.create(stage=stage, index=1),
        "other": StageRound.objects.create(
            stage=StageFactory(stage_type=STAGE_TYPE_SWISS), index=1
        ),
    }[round_stage]
    m = MatchFactory.build(stage=stage, sequence=1, stage_round=round_)
    if valid:
        m.save()
        assert Match.objects.get(pk=m.pk).stage_round_id == round_.pk
    else:
        with pytest.raises(ValidationError, match="stage_round"):
            m.save()


def facet_league_scoring_uses_its_own_values_and_falls_back_to_soccer_defaults():
    # NULL points only arise from rows that bypassed LeagueForm/admin.
    unset = LeagueFactory(points_win=None, points_draw=None, points_loss=None).scoring()
    assert (unset.points_win, unset.points_draw, unset.points_loss) == (3, 1, 0)
    assert unset.bye_home_goals == 10
    own = LeagueFactory(points_win=9, points_draw=4, points_loss=2, bye_home_goals=4).scoring()
    assert (own.points_win, own.points_draw, own.points_loss, own.bye_home_goals) == (9, 4, 2, 4)


def facet_league_scoring_rejects_non_soccer_leagues():
    league = LeagueFactory(
        league_type="rescue", points_win=None, points_draw=None, points_loss=None
    )
    with pytest.raises(ValueError):
        league.scoring()


def facet_completed_match_uses_the_league_points_override():
    league = LeagueFactory(tournament=TournamentFactory(points_win=3), points_win=10)
    m = report_match(MatchFactory(stage=StageFactory(league=league)), 2, 1)
    assert (m.home_points, m.away_points) == (10, 0)


@pytest.mark.django_db
def test_scenarios_part_1(request):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once. (Part 1 of 2.)"""
    for p0 in cases(
        ("status", "overrides"),
        [
            (S.SCHEDULED, {"home_goals": 1}),
            (S.COMPLETED, {"away_goals": None}),
            (S.COMPLETED, {"home_points": 3}),  # half-set points
            (S.FORFEITED, {"home_points": None, "away_points": None}),
            (S.WITHDRAWN_FORFEIT, {"home_points": 7, "away_points": 2}),
        ],
    ):
        with facet(request):  # invalid_status_shapes_are_rejected
            facet_invalid_status_shapes_are_rejected(**p0)
    for p0 in cases(
        ("goals", "points", "stored"),
        [
            ((2, 2), (None, None), (1, 1)),
            ((3, 1), (99, 42), (99, 42)),  # host adjudication wins over auto points
        ],
    ):
        with facet(request):  # completed_points_are_auto_filled_only_when_both_are_null
            facet_completed_points_are_auto_filled_only_when_both_are_null(**p0)
    for p0 in cases(
        ("league_type", "league_app"),
        [("rescue", "soccer"), ("soccer", "rescue")],
    ):
        with facet(request):  # a_match_cannot_be_saved_off_a_soccer_stage_or_league
            facet_a_match_cannot_be_saved_off_a_soccer_stage_or_league(**p0)
    for p0 in cases("problem", ["same_team", "home_league", "field"]):
        with facet(request):  # cross_table_invariants
            facet_cross_table_invariants(**p0)
    with facet(request):  # league_scoring_rejects_non_soccer_leagues
        facet_league_scoring_rejects_non_soccer_leagues()
    with facet(request):  # completed_match_uses_the_league_points_override
        facet_completed_match_uses_the_league_points_override()


@pytest.mark.sweep
@pytest.mark.django_db
def test_scenarios_part_2(request):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once. (Part 2 of 2.)"""
    with facet(request):  # status_check_constraint_lists_every_enum_value
        facet_status_check_constraint_lists_every_enum_value()
    for p0 in cases(
        "fields",
        [
            {"sequence": 1},  # (stage, sequence) unique
            {"sequence": 2, "home_goals": 1},  # goals paired
            {"sequence": 2, "home_points": 3},  # points paired
        ],
    ):
        with facet(request):  # db_constraints_backstop_bulk_create
            facet_db_constraints_backstop_bulk_create(**p0)
    for p0 in cases(
        ("source", "target"),
        [
            (S.SCHEDULED, S.COMPLETED),
            (S.SCHEDULED, S.CANCELLED),
            (S.COMPLETED, S.COMPLETED),
            (S.COMPLETED, S.SCHEDULED),
        ],
    ):
        with facet(request):  # transition_matrix
            facet_transition_matrix(**p0)
    with facet(request):  # team_delete_is_protected_while_a_match_references_it
        facet_team_delete_is_protected_while_a_match_references_it()
    with facet(request):  # clean_on_a_row_without_stage_raises_nothing_but_validation_errors
        facet_clean_on_a_row_without_stage_raises_nothing_but_validation_errors()
    for p0 in cases(
        ("stage_type", "round_stage", "valid"),
        [
            (STAGE_TYPE_SWISS, None, False),  # Swiss needs a round
            (STAGE_TYPE_ROUND_ROBIN, "other", False),  # only Swiss has rounds
        ],
    ):
        with facet(request):  # stage_round_invariants
            facet_stage_round_invariants(**p0)
    with facet(request):  # league_scoring_uses_its_own_values_and_falls_back_to_soccer_defaults
        facet_league_scoring_uses_its_own_values_and_falls_back_to_soccer_defaults()
