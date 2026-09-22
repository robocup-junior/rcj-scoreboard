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
    StageRoundFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
    VenueFactory,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)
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


# ---------------------------------------------------------------------------
# DB-schema / enum regression guards
# ---------------------------------------------------------------------------


def test_status_check_constraint_matches_enum():
    """The status check constraint can't reference ``Status.values``
    from inside ``Meta`` (Python scope rules), so the list is pinned.
    Pin this test to the enum so drift is caught at CI time."""
    from django.db.models import CheckConstraint

    pinned = None
    for c in Match._meta.constraints:
        if isinstance(c, CheckConstraint) and c.name == "soccer_match_status_valid":
            pinned = set(c.condition.children[0][1])
            break
    assert pinned is not None, "soccer_match_status_valid constraint missing"
    assert pinned == set(Match.Status.values)


# ---------------------------------------------------------------------------
# Code generator
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("abbrev", "order", "sequence", "expected"),
    [
        ("LW", 1, 1, "LW#1:01"),  # canonical
        ("IR", 2, 7, "IR#2:07"),  # zero-pad sequence
        ("VIS", 1, 125, "VIS#1:125"),  # :02d is a floor, not a clamp
        ("E1SK", 10, 1, "E1SK#10:01"),  # multi-digit stage order, longer abbrev
    ],
)
def test_code_generator_format(abbrev, order, sequence, expected):
    league = LeagueFactory(abbrev=abbrev)
    stage = StageFactory(league=league, order=order)
    m = MatchFactory(stage=stage, sequence=sequence)
    assert m.code == expected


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
def test_code_generator_bye_suffix_when_caller_supplies_base_code():
    """A caller who supplies the non-suffixed form on a bye must still
    end up with ``:BYE`` persisted — otherwise the uniqueness check
    passes for ``LW#1:03`` while the DB stores ``LW#1:03:BYE`` and a
    later non-bye with code ``LW#1:03`` could collide unseen."""
    league = LeagueFactory(abbrev="LW")
    stage = StageFactory(league=league, order=1)
    home = TeamFactory(league=league)
    m = Match(
        stage=stage,
        sequence=3,
        home_team=home,
        is_bye=True,
        reported_by=UserFactory(),
        reported_at=tz.now(),
        code="LW#1:03",  # caller forgot :BYE
    )
    m.save()
    assert m.code == "LW#1:03:BYE"


@pytest.mark.django_db
def test_code_unique_within_stage_via_save():
    """Duplicate sequences inside a stage produce duplicate codes; the
    Python uniqueness check fires before the DB constraint."""
    stage = StageFactory()
    MatchFactory(stage=stage, sequence=1)
    MatchFactory(stage=stage, sequence=2)
    with pytest.raises(ValidationError):
        MatchFactory(stage=stage, sequence=1)


@pytest.mark.django_db
def test_code_unique_within_stage_db_constraint_via_bulk_create():
    """The DB unique constraint on (stage, sequence) is the backstop
    for callers that bypass ``.save()`` — ``bulk_create`` issues SQL
    directly, so the Python uniqueness check is skipped."""
    stage = StageFactory()
    MatchFactory(stage=stage, sequence=1)
    with pytest.raises(IntegrityError):
        Match.objects.bulk_create(
            [
                Match(
                    stage=stage,
                    sequence=1,
                    code="some-other-code",
                    home_team=TeamFactory(league=stage.league),
                    away_team=TeamFactory(league=stage.league),
                )
            ]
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
    """Explicit-both-set overrides auto-compute (host adjudication)."""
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
def test_invariant_completed_rejects_half_set_points():
    """Exactly one point set and the other null is neither the
    auto-compute path nor the explicit-override path — reject it."""
    m = MatchFactory()
    m.home_goals = 3
    m.away_goals = 1
    m.home_points = 3  # away_points left null
    m.status = Match.Status.COMPLETED
    m.reported_by = UserFactory()
    m.reported_at = tz.now()
    with pytest.raises(ValidationError):
        m.save()


@pytest.mark.django_db
def test_invariant_forfeit_rejects_arbitrary_points():
    """Forfeit points must be (points_win:0) or (0:points_win) — not
    arbitrary non-null values."""
    m = MatchFactory()
    m.status = Match.Status.FORFEITED
    m.home_points = 99
    m.away_points = 42
    m.reported_by = UserFactory()
    m.reported_at = tz.now()
    with pytest.raises(ValidationError):
        m.save()


@pytest.mark.django_db
@pytest.mark.parametrize("orientation", ["home_wins", "away_wins"])
def test_invariant_forfeit_accepts_canonical_shape(orientation):
    m = MatchFactory()
    t = m.stage.league.tournament
    m.status = Match.Status.FORFEITED
    if orientation == "home_wins":
        m.home_points, m.away_points = (t.points_win, 0)
    else:
        m.home_points, m.away_points = (0, t.points_win)
    m.reported_by = UserFactory()
    m.reported_at = tz.now()
    m.save()
    m.refresh_from_db()
    assert m.status == Match.Status.FORFEITED


@pytest.mark.django_db
def test_invariant_withdrawn_forfeit_rejects_arbitrary_points():
    m = MatchFactory()
    m.status = Match.Status.WITHDRAWN_FORFEIT
    m.home_goals = 0
    m.away_goals = 0
    m.home_points = 7  # arbitrary
    m.away_points = 2
    m.reported_by = UserFactory()
    m.reported_at = tz.now()
    with pytest.raises(ValidationError):
        m.save()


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


@pytest.mark.django_db
def test_bye_rejects_non_empty_placeholders():
    """Stray placeholder strings on a bye would leak into schedule
    rendering. Require them empty."""
    league = LeagueFactory()
    stage = StageFactory(league=league)
    home = TeamFactory(league=league)
    m = Match(
        stage=stage,
        sequence=1,
        home_team=home,
        home_placeholder="Winner of QF1",
        is_bye=True,
        reported_by=UserFactory(),
        reported_at=tz.now(),
    )
    with pytest.raises(ValidationError):
        m.save()


# ---------------------------------------------------------------------------
# Cross-table FK invariants
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_rejects_home_equal_away():
    league = LeagueFactory()
    stage = StageFactory(league=league)
    team = TeamFactory(league=league)
    m = Match(stage=stage, sequence=1, home_team=team, away_team=team)
    with pytest.raises(ValidationError):
        m.save()


@pytest.mark.django_db
def test_rejects_home_team_from_other_league():
    league_a = LeagueFactory()
    league_b = LeagueFactory(tournament=league_a.tournament)
    stage = StageFactory(league=league_a)
    m = Match(
        stage=stage,
        sequence=1,
        home_team=TeamFactory(league=league_b),
        away_team=TeamFactory(league=league_a),
    )
    with pytest.raises(ValidationError):
        m.save()


@pytest.mark.django_db
def test_rejects_away_team_from_other_league():
    league_a = LeagueFactory()
    league_b = LeagueFactory(tournament=league_a.tournament)
    stage = StageFactory(league=league_a)
    m = Match(
        stage=stage,
        sequence=1,
        home_team=TeamFactory(league=league_a),
        away_team=TeamFactory(league=league_b),
    )
    with pytest.raises(ValidationError):
        m.save()


@pytest.mark.django_db
def test_rejects_venue_from_other_tournament():
    stage = StageFactory()
    other_venue = VenueFactory()  # different tournament
    m = Match(
        stage=stage,
        sequence=1,
        home_team=TeamFactory(league=stage.league),
        away_team=TeamFactory(league=stage.league),
        venue=other_venue,
    )
    with pytest.raises(ValidationError):
        m.save()


# ---------------------------------------------------------------------------
# Newly blocked transitions (round-1 review found the earlier allowlist
# was too permissive). Spec §5.2 only lists scheduled→* and the amend
# arrow completed→completed as allowed.
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_transition_completed_to_forfeited_blocked():
    m = MatchFactory()
    _complete(m, 3, 1)
    t = m.stage.league.tournament
    m.status = Match.Status.FORFEITED
    m.home_points = t.points_win
    m.away_points = 0
    with pytest.raises(ValidationError):
        m.save()


@pytest.mark.django_db
def test_transition_completed_to_cancelled_blocked():
    m = MatchFactory()
    _complete(m, 3, 1)
    m.status = Match.Status.CANCELLED
    m.home_goals = None
    m.away_goals = None
    m.home_points = None
    m.away_points = None
    with pytest.raises(ValidationError):
        m.save()


@pytest.mark.django_db
def test_transition_forfeited_to_scheduled_blocked():
    m = MatchFactory()
    t = m.stage.league.tournament
    m.status = Match.Status.FORFEITED
    m.home_points, m.away_points = (t.points_win, 0)
    m.reported_by = UserFactory()
    m.reported_at = tz.now()
    m.save()
    m.status = Match.Status.SCHEDULED
    m.home_points = None
    m.away_points = None
    m.reported_by = None
    m.reported_at = None
    with pytest.raises(ValidationError):
        m.save()


# ---------------------------------------------------------------------------
# save(update_fields=...) must not drop the auto-bumped columns.
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_save_with_update_fields_persists_version_bump():
    """A caller that uses ``update_fields=['comment']`` on an update
    must still get its ``version`` persisted — otherwise optimistic
    locking silently fails."""
    m = MatchFactory()
    assert m.version == 0
    m.comment = "changed"
    m.save(update_fields=["comment"])
    m.refresh_from_db()
    assert m.version == 1
    assert m.comment == "changed"


@pytest.mark.django_db
def test_save_with_update_fields_persists_auto_filled_points():
    """Auto-computed points must land in the DB even when the caller
    restricts ``update_fields`` to the result-entry columns."""
    m = MatchFactory()
    user = UserFactory()
    m.status = Match.Status.COMPLETED
    m.home_goals = 3
    m.away_goals = 1
    m.reported_by = user
    m.reported_at = tz.now()
    m.save(update_fields=["status", "home_goals", "away_goals", "reported_by", "reported_at"])
    m.refresh_from_db()
    t = m.stage.league.tournament
    assert (m.home_points, m.away_points) == (t.points_win, t.points_loss)


# ---------------------------------------------------------------------------
# ModelForm / clean() tolerance for partly-unsaved rows.
# ---------------------------------------------------------------------------


def test_clean_on_unsaved_without_stage_does_not_raise_descriptor_error():
    """A ModelForm validating a row before the ``stage`` FK is filled
    must get ordinary ValidationError-or-pass behaviour, not a raw
    descriptor exception."""
    import contextlib

    m = Match(sequence=1, status=Match.Status.SCHEDULED)
    # No assertion about the outcome — we only assert it does not
    # raise Stage.DoesNotExist / AttributeError.
    with contextlib.suppress(ValidationError):
        m.clean()


# ---------------------------------------------------------------------------
# DB-level paired-NULL check constraints for bulk paths.
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_db_rejects_half_set_goals_via_bulk_create():
    stage = StageFactory()
    with pytest.raises(IntegrityError):
        Match.objects.bulk_create(
            [
                Match(
                    stage=stage,
                    sequence=1,
                    code="X#1:01",
                    home_team=TeamFactory(league=stage.league),
                    away_team=TeamFactory(league=stage.league),
                    home_goals=1,  # away_goals left null
                )
            ]
        )


@pytest.mark.django_db
def test_db_rejects_half_set_points_via_bulk_create():
    stage = StageFactory()
    with pytest.raises(IntegrityError):
        Match.objects.bulk_create(
            [
                Match(
                    stage=stage,
                    sequence=1,
                    code="X#1:01",
                    home_team=TeamFactory(league=stage.league),
                    away_team=TeamFactory(league=stage.league),
                    home_points=3,  # away_points left null
                )
            ]
        )


# ---------------------------------------------------------------------------
# Multi-error accumulation (round-2 review)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_bye_accumulates_goal_and_point_errors_separately():
    """When a bye has BOTH wrong goals AND wrong points, the user sees
    both problems. The earlier implementation collapsed them into one
    ``__all__`` message because each check overwrote the previous."""
    league = LeagueFactory()
    stage = StageFactory(league=league)
    home = TeamFactory(league=league)
    m = Match(
        stage=stage,
        sequence=1,
        home_team=home,
        is_bye=True,
        reported_by=UserFactory(),
        reported_at=tz.now(),
        # Override save()'s auto-fill by forcing bad values after
        # instantiation — set via .save_base()/direct assignment.
        status=Match.Status.COMPLETED,
        home_goals=5,  # wrong: should be 10
        away_goals=3,  # wrong: should be 0
        home_points=0,  # wrong: should be points_win
        away_points=0,  # correct
    )
    # Skip auto-fills to test raw invariant accumulation.
    errors = m._validation_errors()
    assert "home_goals" in errors
    assert "away_goals" in errors
    # At least one of home_points/away_points must flag — auto-fill
    # would normally mask this.
    assert "home_points" in errors or "away_points" in errors


@pytest.mark.django_db
def test_clean_normalizes_code_before_validation():
    """A bye supplied with a non-suffixed code must have ``:BYE``
    appended by clean() — otherwise clean() and save() validate
    different shapes and the tournament-wide uniqueness check would
    fire against the wrong string."""
    league = LeagueFactory(abbrev="LW")
    stage = StageFactory(league=league, order=1)
    home = TeamFactory(league=league)
    m = Match(
        stage=stage,
        sequence=7,
        home_team=home,
        is_bye=True,
        reported_by=UserFactory(),
        reported_at=tz.now(),
        code="LW#1:07",  # caller forgot :BYE
    )
    m.clean()
    assert m.code == "LW#1:07:BYE"


# ---------------------------------------------------------------------------
# Idempotency of clean() + save() (round-3 review)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_clean_then_save_does_not_double_bump_version():
    """A ModelForm's full_clean() runs clean() before save(). Neither
    _apply_auto_fills nor _normalize_code is supposed to touch
    ``version``; only save() bumps. Calling both must bump once."""
    m = MatchFactory()
    m.clean()  # would be invoked by full_clean()
    m.clean()  # idempotent — a form re-validation mustn't bump either
    m.comment = "edited"
    m.save()
    m.refresh_from_db()
    assert m.version == 1


@pytest.mark.django_db
def test_save_with_update_fields_advances_updated_at():
    """`updated_at` uses auto_now=True, which only refreshes when the
    field participates in the save. Our update_fields expansion adds
    it so restricted saves still advance the timestamp."""
    import time as _time

    m = MatchFactory()
    initial = m.updated_at
    _time.sleep(0.01)  # clock granularity on some CI runners
    m.comment = "edited"
    m.save(update_fields=["comment"])
    m.refresh_from_db()
    assert m.updated_at > initial


# --- Match.stage_round invariants (spec 2026-04-21-swiss) ---


@pytest.mark.django_db
class TestMatchStageRoundInvariants:
    def _rr_stage(self):
        from core.tests.factories import StageFactory

        return StageFactory(stage_type="round_robin")

    def _swiss_stage(self):
        from core.tests.factories import StageFactory

        return StageFactory(stage_type="swiss")

    def test_swiss_match_requires_stage_round(self):
        """A Swiss-stage Match with stage_round=None is rejected by
        clean() and save() (Python-only rule — bulk paths bypass, same
        escape-hatch posture as the rest of Match._validation_errors)."""
        from core.tests.factories import TeamFactory
        from soccer.models import Match

        stage = self._swiss_stage()
        home = TeamFactory(league=stage.league)
        away = TeamFactory(league=stage.league)
        m = Match(
            stage=stage,
            sequence=1,
            home_team=home,
            away_team=away,
            status=Match.Status.SCHEDULED,
        )
        with pytest.raises(ValidationError, match="stage_round"):
            m.save()

    def test_non_swiss_match_forbids_stage_round(self):
        """An RR-stage Match with stage_round set is rejected so rounds
        for non-Swiss stages stay implicit until a backfill ships."""
        from core.models import StageRound
        from core.tests.factories import TeamFactory
        from soccer.models import Match

        stage = self._rr_stage()
        other_stage = self._swiss_stage()
        round_ = StageRound.objects.create(stage=other_stage, index=1)
        home = TeamFactory(league=stage.league)
        away = TeamFactory(league=stage.league)
        m = Match(
            stage=stage,
            sequence=1,
            home_team=home,
            away_team=away,
            status=Match.Status.SCHEDULED,
            stage_round=round_,
        )
        with pytest.raises(ValidationError, match="stage_round"):
            m.save()

    def test_stage_round_stage_must_match_match_stage(self):
        """Swiss match whose stage_round belongs to a different stage
        is rejected — prevents cross-stage contamination."""
        from core.models import StageRound
        from core.tests.factories import TeamFactory
        from soccer.models import Match

        stage_a = self._swiss_stage()
        stage_b = self._swiss_stage()
        round_ = StageRound.objects.create(stage=stage_b, index=1)
        home = TeamFactory(league=stage_a.league)
        away = TeamFactory(league=stage_a.league)
        m = Match(
            stage=stage_a,
            sequence=1,
            home_team=home,
            away_team=away,
            status=Match.Status.SCHEDULED,
            stage_round=round_,
        )
        with pytest.raises(ValidationError, match="stage_round"):
            m.save()

    def test_swiss_match_with_matching_stage_round_saves(self):
        from core.models import StageRound
        from core.tests.factories import TeamFactory
        from soccer.models import Match
        from soccer.tests.factories import SoccerStageConfigFactory

        stage = self._swiss_stage()
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        round_ = StageRound.objects.create(stage=stage, index=1)
        home = TeamFactory(league=stage.league)
        away = TeamFactory(league=stage.league)
        m = Match(
            stage=stage,
            sequence=1,
            home_team=home,
            away_team=away,
            status=Match.Status.SCHEDULED,
            stage_round=round_,
        )
        m.save()
        m.refresh_from_db()
        assert m.stage_round_id == round_.pk


@pytest.mark.django_db
class TestSEDrawValidation:
    """Completed single-elim matches must have a winner (§3.1)."""

    _REPORTED_AT = datetime.datetime(2026, 4, 21, 10, 0, tzinfo=datetime.UTC)

    def _apply_completed_result(self, match, reporter, home_goals, away_goals):
        match.home_goals = home_goals
        match.away_goals = away_goals
        match.status = Match.Status.COMPLETED
        match.reported_by = reporter
        match.reported_at = self._REPORTED_AT

    def test_se_draw_rejected(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        user = UserFactory()
        match = MatchFactory(stage=stage)
        self._apply_completed_result(match, user, 2, 2)
        with pytest.raises(ValidationError) as excinfo:
            match.save()
        assert "must have a winner" in str(excinfo.value)

    def test_rr_draw_allowed(self):
        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        user = UserFactory()
        match = MatchFactory(stage=stage)
        self._apply_completed_result(match, user, 2, 2)
        match.save()  # no raise
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED

    def test_swiss_draw_allowed(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        rnd = StageRoundFactory(stage=stage, index=1)
        user = UserFactory()
        match = MatchFactory(stage=stage, stage_round=rnd)
        self._apply_completed_result(match, user, 2, 2)
        match.save()
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED


# ------------------------------------------------------------------ accessor


def test_allowed_next_statuses_scheduled():
    """SCHEDULED may transition to all five statuses per the spec map."""
    expected = frozenset(
        {
            Match.Status.SCHEDULED,
            Match.Status.COMPLETED,
            Match.Status.FORFEITED,
            Match.Status.WITHDRAWN_FORFEIT,
            Match.Status.CANCELLED,
        }
    )
    assert Match.allowed_next_statuses(Match.Status.SCHEDULED) == expected


def test_allowed_next_statuses_unknown_returns_empty_frozenset():
    """Unknown / unmapped statuses return frozenset() — no KeyError."""
    assert Match.allowed_next_statuses("bogus") == frozenset()


# ---------------------------------------------------------------------------
# Match.auto_points_for
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestMatchAutoPointsFor:
    def test_home_win(self):
        tournament = TournamentFactory(points_win=3, points_draw=1, points_loss=0)
        assert Match.auto_points_for(3, 1, tournament) == (3, 0)

    def test_away_win(self):
        tournament = TournamentFactory(points_win=3, points_draw=1, points_loss=0)
        assert Match.auto_points_for(0, 2, tournament) == (0, 3)

    def test_draw(self):
        tournament = TournamentFactory(points_win=3, points_draw=1, points_loss=0)
        assert Match.auto_points_for(2, 2, tournament) == (1, 1)


# ---------------------------------------------------------------------------
# Per-league scoring + bye override (#102)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_league_scoring_falls_back_to_soccer_defaults_when_unset():
    """Soccer scoring lives on the League (tournament-level points were
    dropped when ``League.league_type`` landed). A row with NULL points --
    only reachable by bypassing LeagueForm/admin, which both require them
    for soccer leagues -- must still yield the canonical 3/1/0 rather than
    crashing or scoring everything zero."""
    league = LeagueFactory(points_win=None, points_draw=None, points_loss=None)
    s = league.scoring()
    assert (s.points_win, s.points_draw, s.points_loss) == (3, 1, 0)
    assert s.bye_home_goals == 10  # field default


@pytest.mark.django_db
def test_league_scoring_uses_its_own_values():
    league = LeagueFactory(points_win=9, points_draw=4, points_loss=2, bye_home_goals=4)
    s = league.scoring()
    assert (s.points_win, s.points_draw, s.points_loss) == (9, 4, 2)
    assert s.bye_home_goals == 4


@pytest.mark.django_db
def test_league_scoring_rejects_non_soccer_leagues():
    league = LeagueFactory(
        league_type="rescue", points_win=None, points_draw=None, points_loss=None
    )
    with pytest.raises(ValueError):
        league.scoring()


@pytest.mark.django_db
def test_completed_match_uses_league_points_override():
    t = TournamentFactory(points_win=3, points_loss=0)
    league = LeagueFactory(tournament=t, points_win=10)
    stage = StageFactory(league=league)
    m = MatchFactory(stage=stage)
    m.status = Match.Status.COMPLETED
    m.home_goals, m.away_goals = 2, 1
    m.reported_by = UserFactory()
    m.reported_at = tz.now()
    m.save()
    assert m.home_points == 10  # league override, not the tournament's 3
    assert m.away_points == t.points_loss


@pytest.mark.django_db
def test_bye_uses_league_bye_home_goals_override():
    t = TournamentFactory(points_win=3)
    league = LeagueFactory(tournament=t, bye_home_goals=5)
    stage = StageFactory(league=league)
    home = TeamFactory(league=league)
    m = Match(
        stage=stage,
        sequence=1,
        home_team=home,
        is_bye=True,
        reported_by=UserFactory(),
        reported_at=tz.now(),
    )
    m.save()
    assert m.home_goals == 5  # league bye override, not the hardcoded 10
    assert m.away_goals == 0
    assert m.home_points == 3
