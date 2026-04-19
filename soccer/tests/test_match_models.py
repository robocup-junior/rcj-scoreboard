"""Tests for soccer.Match: fields, state machine, invariants, code
generator, optimistic-lock counter.

Acceptance criteria trace (issue #16):
- Fields per spec §5.2 — ``test_match_has_spec_fields``.
- save() enforces state-machine transitions — ``test_transition_*``.
- save() enforces per-status invariants — ``test_invariant_*``.
- version bumped on each save (update path) — ``test_version_bump_*``.
- Code generator ``{abbrev}#{order}:{seq:02d}`` + ``:BYE`` suffix —
  ``test_code_generator_*``.
- Uniqueness per tournament — ``test_code_unique_*``.
- Factory + tests for every transition/invariant/code case — this file.
"""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models.deletion import ProtectedError
from django.utils import timezone as tz

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.models import Match
from soccer.tests.factories import MatchFactory

# ---------------------------------------------------------------------------
# Fields / factory baseline
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_factory_produces_valid_scheduled_match():
    m = MatchFactory()
    m.full_clean()
    assert m.status == Match.Status.SCHEDULED
    assert m.version == 0
    assert m.is_bye is False
    assert m.home_goals is None and m.away_goals is None
    assert m.home_points is None and m.away_points is None
    assert m.reported_by_id is None and m.reported_at is None


@pytest.mark.django_db
def test_match_has_spec_fields():
    """Spec §5.2 field enumeration."""
    required = {
        "stage",
        "group",
        "code",
        "sequence",
        "home_team",
        "away_team",
        "home_placeholder",
        "away_placeholder",
        "home_goals",
        "away_goals",
        "home_points",
        "away_points",
        "status",
        "is_bye",
        "scheduled_start",
        "duration",
        "venue",
        "comment",
        "reported_by",
        "reported_at",
        "version",
        "created_at",
        "updated_at",
    }
    field_names = {f.name for f in Match._meta.get_fields()}
    missing = required - field_names
    assert not missing, f"Match missing fields per §5.2: {sorted(missing)}"


# ---------------------------------------------------------------------------
# Code generator
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_code_generator_basic():
    league = LeagueFactory(abbrev="LW")
    stage = StageFactory(league=league, order=1)
    m = MatchFactory(stage=stage, sequence=1)
    assert m.code == "LW#1:01"


@pytest.mark.django_db
def test_code_generator_pads_sequence():
    league = LeagueFactory(abbrev="IR")
    stage = StageFactory(league=league, order=2)
    m = MatchFactory(stage=stage, sequence=7)
    assert m.code == "IR#2:07"


@pytest.mark.django_db
def test_code_generator_large_sequence_not_truncated():
    """``{:02d}`` is a floor, not a clamp — 125 must render as 125."""
    league = LeagueFactory(abbrev="VIS")
    stage = StageFactory(league=league, order=1)
    m = MatchFactory(stage=stage, sequence=125)
    assert m.code == "VIS#1:125"


@pytest.mark.django_db
def test_code_generator_multi_digit_stage_order():
    league = LeagueFactory(abbrev="E1SK")
    stage = StageFactory(league=league, order=10)
    m = MatchFactory(stage=stage, sequence=1)
    assert m.code == "E1SK#10:01"


@pytest.mark.django_db
def test_code_generator_bye_suffix():
    league = LeagueFactory(abbrev="LW")
    stage = StageFactory(league=league, order=1)
    home = TeamFactory(league=league)
    user = UserFactory()
    m = Match(
        stage=stage,
        sequence=3,
        home_team=home,
        is_bye=True,
        reported_by=user,
        reported_at=tz.now(),
    )
    m.save()
    assert m.code == "LW#1:03:BYE"


@pytest.mark.django_db
def test_code_unique_within_stage_via_save():
    """``.save()`` catches duplicate codes via the tournament-wide
    Python check before the DB constraint has a chance to fire."""
    stage = StageFactory()
    MatchFactory(stage=stage, sequence=1)
    MatchFactory(stage=stage, sequence=2)
    with pytest.raises(ValidationError):
        MatchFactory(stage=stage, sequence=1)


@pytest.mark.django_db
def test_code_unique_within_stage_db_constraint():
    """The DB unique constraint on (stage, sequence) is the safety net
    for callers that bypass ``.save()`` (e.g., raw SQL, bulk paths).
    Hand-craft a row with the same (stage, sequence) and confirm the
    DB refuses it."""
    stage = StageFactory()
    m1 = MatchFactory(stage=stage, sequence=1)
    with pytest.raises(IntegrityError):
        Match.objects.create(
            stage=stage,
            sequence=1,
            code=f"{m1.code}-dup",  # different code avoids the (stage, code) constraint
            home_team=TeamFactory(league=stage.league),
            away_team=TeamFactory(league=stage.league),
        )


@pytest.mark.django_db
def test_code_unique_per_tournament_via_clean():
    """Spec: 'Uniqueness per tournament.' When a caller forces a code
    that collides with another match in the same tournament — even a
    different stage — full_clean() rejects it."""
    tourney = TournamentFactory()
    lg = LeagueFactory(tournament=tourney, abbrev="LW")
    s1 = StageFactory(league=lg, order=1)
    s2 = StageFactory(league=lg, order=2)
    MatchFactory(stage=s1, sequence=1)  # code LW#1:01
    m = MatchFactory.build(stage=s2, sequence=5)
    m.code = "LW#1:01"  # collide deliberately
    with pytest.raises(ValidationError) as exc:
        m.full_clean()
    assert "code" in exc.value.message_dict


# ---------------------------------------------------------------------------
# State machine — allowed transitions
# ---------------------------------------------------------------------------


def _complete(m, hg=2, ag=1):
    """Shortcut: drive ``m`` from scheduled → completed with given goals."""
    m.home_goals = hg
    m.away_goals = ag
    m.status = Match.Status.COMPLETED
    m.reported_by = UserFactory()
    m.reported_at = tz.now()
    m.save()
    return m


@pytest.mark.django_db
def test_transition_scheduled_to_completed_allowed():
    m = MatchFactory()
    _complete(m, 3, 1)
    m.refresh_from_db()
    assert m.status == Match.Status.COMPLETED
    assert (m.home_goals, m.away_goals) == (3, 1)


@pytest.mark.django_db
def test_transition_scheduled_to_forfeited_requires_explicit_points():
    m = MatchFactory()
    m.status = Match.Status.FORFEITED
    m.reported_by = UserFactory()
    m.reported_at = tz.now()
    with pytest.raises(ValidationError):
        m.save()


@pytest.mark.django_db
def test_transition_scheduled_to_forfeited_with_points_ok():
    m = MatchFactory()
    t = m.stage.league.tournament
    m.status = Match.Status.FORFEITED
    m.home_points = t.points_win
    m.away_points = 0
    m.reported_by = UserFactory()
    m.reported_at = tz.now()
    m.save()
    m.refresh_from_db()
    assert m.status == Match.Status.FORFEITED


@pytest.mark.django_db
def test_transition_scheduled_to_cancelled_allowed_no_scores():
    m = MatchFactory()
    m.status = Match.Status.CANCELLED
    m.save()
    m.refresh_from_db()
    assert m.status == Match.Status.CANCELLED


@pytest.mark.django_db
def test_transition_scheduled_to_withdrawn_forfeit_requires_00_and_points():
    """Spec invariant: withdrawn_forfeit has goals 0:0 and
    (points_win:0) for the non-withdrawn side."""
    m = MatchFactory()
    t = m.stage.league.tournament
    m.status = Match.Status.WITHDRAWN_FORFEIT
    m.home_goals = 0
    m.away_goals = 0
    m.home_points = t.points_win
    m.away_points = 0
    m.reported_by = UserFactory()
    m.reported_at = tz.now()
    m.save()


@pytest.mark.django_db
def test_transition_completed_to_completed_amend_allowed():
    m = MatchFactory()
    _complete(m, 3, 1)
    m.home_goals = 2  # amend
    m.save()
    m.refresh_from_db()
    assert (m.home_goals, m.away_goals) == (2, 1)


# ---------------------------------------------------------------------------
# State machine — blocked transitions
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_transition_completed_to_scheduled_blocked():
    m = MatchFactory()
    _complete(m)
    m.status = Match.Status.SCHEDULED
    m.home_goals = None
    m.away_goals = None
    m.home_points = None
    m.away_points = None
    with pytest.raises(ValidationError) as exc:
        m.save()
    assert "reopen" in str(exc.value).lower()


@pytest.mark.django_db
def test_transition_forfeited_to_completed_blocked():
    m = MatchFactory()
    t = m.stage.league.tournament
    m.status = Match.Status.FORFEITED
    m.home_points = t.points_win
    m.away_points = 0
    m.reported_by = UserFactory()
    m.reported_at = tz.now()
    m.save()

    m.status = Match.Status.COMPLETED
    m.home_goals = 3
    m.away_goals = 1
    with pytest.raises(ValidationError):
        m.save()


@pytest.mark.django_db
def test_transition_cancelled_is_terminal():
    m = MatchFactory()
    m.status = Match.Status.CANCELLED
    m.save()
    for target in (
        Match.Status.SCHEDULED,
        Match.Status.COMPLETED,
        Match.Status.FORFEITED,
        Match.Status.WITHDRAWN_FORFEIT,
    ):
        m.status = target
        with pytest.raises(ValidationError):
            m.save()


# ---------------------------------------------------------------------------
# Per-status invariants
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_invariant_scheduled_rejects_any_scores():
    m = MatchFactory()
    m.home_goals = 1
    with pytest.raises(ValidationError):
        m.save()


@pytest.mark.django_db
def test_invariant_completed_requires_both_goals():
    m = MatchFactory()
    m.status = Match.Status.COMPLETED
    m.home_goals = 2
    m.reported_by = UserFactory()
    m.reported_at = tz.now()
    with pytest.raises(ValidationError):
        m.save()


@pytest.mark.django_db
def test_invariant_completed_requires_reported_by_and_at():
    m = MatchFactory()
    m.status = Match.Status.COMPLETED
    m.home_goals = 1
    m.away_goals = 0
    with pytest.raises(ValidationError):
        m.save()


@pytest.mark.django_db
def test_invariant_completed_auto_computes_points_win():
    m = MatchFactory()
    t = m.stage.league.tournament
    _complete(m, 3, 1)
    m.refresh_from_db()
    assert m.home_points == t.points_win
    assert m.away_points == t.points_loss


@pytest.mark.django_db
def test_invariant_completed_auto_computes_points_draw():
    m = MatchFactory()
    t = m.stage.league.tournament
    _complete(m, 2, 2)
    m.refresh_from_db()
    assert m.home_points == t.points_draw
    assert m.away_points == t.points_draw


@pytest.mark.django_db
def test_invariant_completed_auto_computes_points_loss():
    m = MatchFactory()
    t = m.stage.league.tournament
    _complete(m, 0, 4)
    m.refresh_from_db()
    assert m.home_points == t.points_loss
    assert m.away_points == t.points_win


@pytest.mark.django_db
def test_invariant_completed_preserves_explicit_points():
    """If caller sets points explicitly (e.g., adjudicated override),
    auto-compute must not overwrite."""
    m = MatchFactory()
    m.home_goals = 3
    m.away_goals = 1
    m.home_points = 99
    m.away_points = 42
    m.status = Match.Status.COMPLETED
    m.reported_by = UserFactory()
    m.reported_at = tz.now()
    m.save()
    m.refresh_from_db()
    assert (m.home_points, m.away_points) == (99, 42)


@pytest.mark.django_db
def test_invariant_cancelled_rejects_scores():
    m = MatchFactory()
    m.status = Match.Status.CANCELLED
    m.home_goals = 1  # stray value
    with pytest.raises(ValidationError):
        m.save()


# ---------------------------------------------------------------------------
# is_bye semantics
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_bye_autofills_status_goals_and_points():
    league = LeagueFactory()
    stage = StageFactory(league=league)
    home = TeamFactory(league=league)
    t = league.tournament
    m = Match(
        stage=stage,
        sequence=1,
        home_team=home,
        is_bye=True,
        reported_by=UserFactory(),
        reported_at=tz.now(),
    )
    m.save()
    assert m.status == Match.Status.COMPLETED
    assert (m.home_goals, m.away_goals) == (10, 0)
    assert (m.home_points, m.away_points) == (t.points_win, 0)
    assert m.code.endswith(":BYE")


@pytest.mark.django_db
def test_bye_rejects_away_team():
    league = LeagueFactory()
    stage = StageFactory(league=league)
    home = TeamFactory(league=league)
    away = TeamFactory(league=league)
    m = Match(
        stage=stage,
        sequence=1,
        home_team=home,
        away_team=away,
        is_bye=True,
        reported_by=UserFactory(),
        reported_at=tz.now(),
    )
    with pytest.raises(ValidationError):
        m.save()


@pytest.mark.django_db
def test_bye_requires_home_team():
    stage = StageFactory()
    m = Match(
        stage=stage,
        sequence=1,
        is_bye=True,
        reported_by=UserFactory(),
        reported_at=tz.now(),
    )
    with pytest.raises(ValidationError):
        m.save()


# ---------------------------------------------------------------------------
# version (optimistic lock)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_version_starts_at_zero_on_create():
    m = MatchFactory()
    assert m.version == 0


@pytest.mark.django_db
def test_version_bumps_on_update():
    m = MatchFactory()
    assert m.version == 0
    m.comment = "ring rink reassigned"
    m.save()
    m.refresh_from_db()
    assert m.version == 1
    m.comment = "..."
    m.save()
    m.refresh_from_db()
    assert m.version == 2


@pytest.mark.django_db
def test_version_bumps_on_status_transition():
    m = MatchFactory()
    _complete(m, 2, 1)
    m.refresh_from_db()
    assert m.version == 1


# ---------------------------------------------------------------------------
# Deletion protection (PROTECT Team on delete per spec §5.1)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_team_delete_protected_when_referenced_by_match():
    m = MatchFactory()
    with pytest.raises(ProtectedError):
        m.home_team.delete()


# ---------------------------------------------------------------------------
# Duration field — nullable; resolution happens downstream.
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_duration_nullable():
    m = MatchFactory(duration=None)
    m.full_clean()
    m.duration = datetime.timedelta(minutes=15)
    m.save()
    m.refresh_from_db()
    assert m.duration == datetime.timedelta(minutes=15)
