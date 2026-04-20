"""Tests for :class:`soccer.models.MatchReferee` — the through-model
that binds referees to matches with a role, and the seven validation
branches enforced in its ``clean()``.

Acceptance criteria trace (issue #18):

- Fields + ``unique(match, referee)`` — ``test_matchreferee_*_fields``,
  ``test_matchreferee_unique_per_match``.
- Validation branches — ``test_matchreferee_rejects_*`` (one per
  branch) + ``test_matchreferee_factory_passes_full_clean`` (the
  happy path).
- Match.referees M2M wiring — ``test_match_referees_m2m_*``.
- CASCADE / PROTECT deletion posture — ``test_matchreferee_delete_*``.
"""

import datetime
import zoneinfo

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.utils import timezone as tz

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from soccer.models import Match, MatchReferee
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    RefereeTeamConflictFactory,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_scheduled_match(tournament=None, **kwargs):
    """Build a scheduled, non-bye match inside ``tournament`` (created
    if None). Default: 09:00 local on tournament.start_date, 25min."""
    if tournament is None:
        tournament = TournamentFactory()
    league = kwargs.pop("league", None) or LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    start = kwargs.pop(
        "scheduled_start",
        datetime.datetime.combine(
            tournament.start_date,
            datetime.time(9, 0),
            tzinfo=zoneinfo.ZoneInfo(tournament.timezone),
        ),
    )
    duration = kwargs.pop("duration", datetime.timedelta(minutes=25))
    return MatchFactory(stage=stage, scheduled_start=start, duration=duration, **kwargs)


def _wire_passing_deps(ref, match):
    """Create an availability window + league eligibility sufficient to
    make a ``MatchReferee(ref, match)`` pass clean()."""
    # ``match.duration is None`` rather than truthiness — ``timedelta(0)``
    # is falsy; mirrors the fix in ``MatchReferee.clean`` (commit 7474713).
    eff = match.duration if match.duration is not None else datetime.timedelta(minutes=25)
    RefereeAvailabilityFactory(
        referee=ref,
        starts_at=match.scheduled_start - datetime.timedelta(hours=1),
        ends_at=match.scheduled_start + eff + datetime.timedelta(hours=1),
    )
    RefereeLeagueEligibilityFactory(referee=ref, league=match.stage.league)


# ---------------------------------------------------------------------------
# Field / metadata
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_matchreferee_factory_passes_full_clean():
    mr = MatchRefereeFactory()
    mr.full_clean()
    assert mr.pk is not None
    assert mr.role == MatchReferee.Role.MAIN
    assert mr.assigned_at is not None


@pytest.mark.django_db
def test_matchreferee_factory_symmetric_under_referee_override():
    """Regression test for the round-2 factory asymmetry: overriding
    ``referee=`` used to skip the dep-wiring lazy_attribute, so the
    "factory produces a valid row" guarantee held for ``match=`` but
    not ``referee=``. After the _create refactor, both paths wire deps
    idempotently."""
    t = TournamentFactory()
    # Explicit referee in the same tournament; factory should still
    # produce a passing row because _create wires availability +
    # eligibility based on the resolved match.
    ref = RefereeFactory(tournament=t)
    league = LeagueFactory(tournament=t)
    stage = StageFactory(league=league)
    tzinfo = zoneinfo.ZoneInfo(t.timezone)
    start = datetime.datetime.combine(t.start_date, datetime.time(9, 0), tzinfo=tzinfo)
    match = MatchFactory(
        stage=stage,
        scheduled_start=start,
        duration=datetime.timedelta(minutes=25),
    )

    mr = MatchRefereeFactory(match=match, referee=ref)
    mr.full_clean()
    assert mr.match_id == match.pk and mr.referee_id == ref.pk


@pytest.mark.django_db
def test_matchreferee_role_default_is_main():
    t = TournamentFactory()
    m = _make_scheduled_match(t)
    ref = RefereeFactory(tournament=t)
    _wire_passing_deps(ref, m)
    mr = MatchReferee(match=m, referee=ref)
    mr.full_clean()
    mr.save()
    assert mr.role == MatchReferee.Role.MAIN


@pytest.mark.django_db
def test_matchreferee_role_choices():
    assert [c[0] for c in MatchReferee.Role.choices] == [
        "main",
        "assistant",
        "reserve",
    ]


def test_matchreferee_role_check_constraint_matches_enum():
    """The Meta CheckConstraint hard-codes the role set (Python scope
    rules prevent referencing ``Role.values`` from inside Meta). Pin
    this test to the enum so drift is caught at CI time — same pattern
    used for ``Match.status``."""
    from django.db.models import CheckConstraint

    pinned = None
    for c in MatchReferee._meta.constraints:
        if isinstance(c, CheckConstraint) and c.name == "soccer_matchreferee_role_valid":
            pinned = set(c.condition.children[0][1])
            break
    assert pinned is not None, "soccer_matchreferee_role_valid constraint missing"
    assert pinned == set(MatchReferee.Role.values)


@pytest.mark.django_db
def test_matchreferee_role_check_constraint_rejects_bad_value():
    """Raw ``.update()`` bypasses ``clean()``; the DB check constraint
    is the backstop that keeps corruption out even under that path."""
    mr = MatchRefereeFactory()
    with pytest.raises(IntegrityError):
        MatchReferee.objects.filter(pk=mr.pk).update(role="umpire")


@pytest.mark.django_db
def test_matchreferee_assigned_at_set_on_insert():
    before = tz.now()
    mr = MatchRefereeFactory()
    assert before <= mr.assigned_at <= tz.now()


# ---------------------------------------------------------------------------
# Uniqueness (unique(match, referee))
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_matchreferee_unique_per_match():
    mr = MatchRefereeFactory()
    with pytest.raises(IntegrityError):
        MatchReferee.objects.create(match=mr.match, referee=mr.referee)


@pytest.mark.django_db
def test_matchreferee_same_referee_different_match_ok():
    t = TournamentFactory()
    league = LeagueFactory(tournament=t)
    m1 = _make_scheduled_match(t, league=league)
    m2 = _make_scheduled_match(
        t,
        league=league,
        scheduled_start=m1.scheduled_start + datetime.timedelta(hours=1),
    )
    ref = RefereeFactory(tournament=t)
    # One availability window that covers both matches + one eligibility.
    RefereeAvailabilityFactory(
        referee=ref,
        starts_at=m1.scheduled_start - datetime.timedelta(hours=1),
        ends_at=m2.scheduled_start + datetime.timedelta(hours=2),
    )
    RefereeLeagueEligibilityFactory(referee=ref, league=league)

    MatchReferee.objects.create(match=m1, referee=ref)
    MatchReferee.objects.create(match=m2, referee=ref)
    assert MatchReferee.objects.filter(referee=ref).count() == 2


# ---------------------------------------------------------------------------
# Branch 1: scheduled_start required
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_matchreferee_rejects_unscheduled_match():
    t = TournamentFactory()
    league = LeagueFactory(tournament=t)
    stage = StageFactory(league=league)
    m = MatchFactory(stage=stage, scheduled_start=None)
    ref = RefereeFactory(tournament=t)
    RefereeLeagueEligibilityFactory(referee=ref, league=league)

    mr = MatchReferee(match=m, referee=ref)
    with pytest.raises(ValidationError) as exc:
        mr.full_clean()
    assert "match" in exc.value.error_dict
    assert "must be scheduled" in str(exc.value.error_dict["match"][0])


# ---------------------------------------------------------------------------
# Branch 1b: naive scheduled_start rejected (belt-and-suspenders)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_matchreferee_rejects_naive_scheduled_start():
    """USE_TZ=True keeps the admin form path aware, but imports /
    fixtures / future API endpoints can leak naive datetimes. Guard
    matches the one on RefereeAvailability.clean."""
    t = TournamentFactory()
    m = _make_scheduled_match(t)  # saved with aware scheduled_start
    ref = RefereeFactory(tournament=t)
    _wire_passing_deps(ref, m)

    # Mutate to naive in-memory to simulate an import/fixture leak; we
    # can't persist a naive datetime under USE_TZ=True without a warning.
    m.scheduled_start = datetime.datetime.combine(t.start_date, datetime.time(9, 0))

    mr = MatchReferee(match=m, referee=ref)
    with pytest.raises(ValidationError) as exc:
        mr.full_clean()
    assert "match" in exc.value.error_dict
    assert "timezone-aware" in str(exc.value.error_dict["match"][0])


# ---------------------------------------------------------------------------
# Branch 2: bye matches rejected
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_matchreferee_rejects_bye_match():
    t = TournamentFactory()
    league = LeagueFactory(tournament=t)
    stage = StageFactory(league=league)
    home = TeamFactory(league=league)
    # Byes auto-complete; status will flip to COMPLETED inside save().
    m = MatchFactory(
        stage=stage,
        sequence=99,
        is_bye=True,
        home_team=home,
        away_team=None,
        scheduled_start=datetime.datetime.combine(
            t.start_date,
            datetime.time(9, 0),
            tzinfo=zoneinfo.ZoneInfo(t.timezone),
        ),
        duration=datetime.timedelta(minutes=25),
    )
    ref = RefereeFactory(tournament=t)
    _wire_passing_deps(ref, m)

    mr = MatchReferee(match=m, referee=ref)
    with pytest.raises(ValidationError) as exc:
        mr.full_clean()
    assert "match" in exc.value.error_dict
    assert "bye match" in str(exc.value.error_dict["match"][0])


# ---------------------------------------------------------------------------
# Branch 3: inactive referees rejected
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_matchreferee_rejects_inactive_referee():
    """`Referee.active=False` is the host-controlled "withdrawn for
    the rest of this tournament" flag. Ignoring it would turn it into
    a decorative column."""
    t = TournamentFactory()
    m = _make_scheduled_match(t)
    ref = RefereeFactory(tournament=t, active=False)
    _wire_passing_deps(ref, m)

    mr = MatchReferee(match=m, referee=ref)
    with pytest.raises(ValidationError) as exc:
        mr.full_clean()
    assert "referee" in exc.value.error_dict
    assert "not active" in str(exc.value.error_dict["referee"][0])


# ---------------------------------------------------------------------------
# Branch 4: cross-tournament invariant
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_matchreferee_rejects_cross_tournament():
    t1 = TournamentFactory()
    t2 = TournamentFactory()
    m = _make_scheduled_match(t1)
    ref = RefereeFactory(tournament=t2)
    _wire_passing_deps(ref, m)  # still wires availability, but across tournaments

    mr = MatchReferee(match=m, referee=ref)
    with pytest.raises(ValidationError) as exc:
        mr.full_clean()
    assert "referee" in exc.value.error_dict
    assert "same tournament" in str(exc.value.error_dict["referee"][0])


# ---------------------------------------------------------------------------
# Branch 4: availability window must cover the match
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_matchreferee_rejects_when_no_availability():
    t = TournamentFactory()
    m = _make_scheduled_match(t)
    ref = RefereeFactory(tournament=t)
    # Only wire eligibility, skip availability.
    RefereeLeagueEligibilityFactory(referee=ref, league=m.stage.league)

    mr = MatchReferee(match=m, referee=ref)
    with pytest.raises(ValidationError) as exc:
        mr.full_clean()
    assert "referee" in exc.value.error_dict
    assert "availability window covering" in str(exc.value.error_dict["referee"][0])


@pytest.mark.django_db
def test_matchreferee_rejects_when_availability_ends_before_match_end():
    t = TournamentFactory()
    m = _make_scheduled_match(t)
    ref = RefereeFactory(tournament=t)
    # Window covers match start but ends 10 minutes in — match runs 25 min.
    RefereeAvailabilityFactory(
        referee=ref,
        starts_at=m.scheduled_start - datetime.timedelta(hours=1),
        ends_at=m.scheduled_start + datetime.timedelta(minutes=10),
    )
    RefereeLeagueEligibilityFactory(referee=ref, league=m.stage.league)

    mr = MatchReferee(match=m, referee=ref)
    with pytest.raises(ValidationError) as exc:
        mr.full_clean()
    assert "referee" in exc.value.error_dict
    assert "availability window covering" in str(exc.value.error_dict["referee"][0])


@pytest.mark.django_db
def test_matchreferee_rejects_when_availability_starts_after_match_start():
    t = TournamentFactory()
    m = _make_scheduled_match(t)
    ref = RefereeFactory(tournament=t)
    # Window starts 1 minute after match start.
    RefereeAvailabilityFactory(
        referee=ref,
        starts_at=m.scheduled_start + datetime.timedelta(minutes=1),
        ends_at=m.scheduled_start + datetime.timedelta(hours=2),
    )
    RefereeLeagueEligibilityFactory(referee=ref, league=m.stage.league)

    mr = MatchReferee(match=m, referee=ref)
    with pytest.raises(ValidationError) as exc:
        mr.full_clean()
    assert "referee" in exc.value.error_dict
    assert "availability window covering" in str(exc.value.error_dict["referee"][0])


@pytest.mark.django_db
def test_matchreferee_availability_end_equals_match_end_is_covering():
    """Half-open check: window ending *exactly* at match end is OK."""
    t = TournamentFactory()
    m = _make_scheduled_match(t, duration=datetime.timedelta(minutes=30))
    ref = RefereeFactory(tournament=t)
    RefereeAvailabilityFactory(
        referee=ref,
        starts_at=m.scheduled_start,
        ends_at=m.scheduled_start + datetime.timedelta(minutes=30),
    )
    RefereeLeagueEligibilityFactory(referee=ref, league=m.stage.league)

    mr = MatchReferee(match=m, referee=ref)
    mr.full_clean()  # must not raise


@pytest.mark.django_db
def test_matchreferee_uses_default_25min_when_duration_null():
    """``match.duration`` null → fallback 25min for the coverage check.
    A 25-min window aligned to match start covers; 24-min does not."""
    t = TournamentFactory()
    m = _make_scheduled_match(t, duration=None)
    ref = RefereeFactory(tournament=t)
    RefereeLeagueEligibilityFactory(referee=ref, league=m.stage.league)

    # 24 minutes is NOT enough.
    av24 = RefereeAvailabilityFactory(
        referee=ref,
        starts_at=m.scheduled_start,
        ends_at=m.scheduled_start + datetime.timedelta(minutes=24),
    )
    with pytest.raises(ValidationError):
        MatchReferee(match=m, referee=ref).full_clean()
    av24.delete()

    # 25 minutes IS enough.
    RefereeAvailabilityFactory(
        referee=ref,
        starts_at=m.scheduled_start,
        ends_at=m.scheduled_start + datetime.timedelta(minutes=25),
    )
    MatchReferee(match=m, referee=ref).full_clean()


@pytest.mark.django_db
def test_matchreferee_zero_duration_does_not_silently_promote_to_default():
    """``match.duration=timedelta(0)`` is falsy; guard against the
    ``duration or default`` footgun that would silently use 25min.
    Zero duration means zero coverage — a point-in-time window suffices."""
    t = TournamentFactory()
    m = _make_scheduled_match(t, duration=datetime.timedelta(0))
    ref = RefereeFactory(tournament=t)
    RefereeLeagueEligibilityFactory(referee=ref, league=m.stage.league)

    # A window that ONLY covers the instant [start, start] is enough when
    # duration is zero. If the code silently promoted to 25min, this
    # window would be rejected.
    RefereeAvailabilityFactory(
        referee=ref,
        starts_at=m.scheduled_start,
        ends_at=m.scheduled_start + datetime.timedelta(seconds=1),
    )
    MatchReferee(match=m, referee=ref).full_clean()  # must not raise


# ---------------------------------------------------------------------------
# Branch 5: league eligibility
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_matchreferee_rejects_when_league_not_eligible():
    t = TournamentFactory()
    m = _make_scheduled_match(t)
    ref = RefereeFactory(tournament=t)
    # Only wire availability, skip eligibility for m's league.
    RefereeAvailabilityFactory(
        referee=ref,
        starts_at=m.scheduled_start - datetime.timedelta(hours=1),
        ends_at=m.scheduled_start + datetime.timedelta(hours=2),
    )

    mr = MatchReferee(match=m, referee=ref)
    with pytest.raises(ValidationError) as exc:
        mr.full_clean()
    assert "referee" in exc.value.error_dict
    assert "not eligible to officiate this league" in str(exc.value.error_dict["referee"][0])


@pytest.mark.django_db
def test_matchreferee_rejects_when_eligibility_for_different_league():
    """Eligibility row exists but for a DIFFERENT league in the same
    tournament — still a miss for this match."""
    t = TournamentFactory()
    m = _make_scheduled_match(t)
    other_league = LeagueFactory(tournament=t)
    ref = RefereeFactory(tournament=t)
    RefereeAvailabilityFactory(
        referee=ref,
        starts_at=m.scheduled_start - datetime.timedelta(hours=1),
        ends_at=m.scheduled_start + datetime.timedelta(hours=2),
    )
    RefereeLeagueEligibilityFactory(referee=ref, league=other_league)

    mr = MatchReferee(match=m, referee=ref)
    with pytest.raises(ValidationError):
        mr.full_clean()


# ---------------------------------------------------------------------------
# Branches 6 & 7: team conflicts
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_matchreferee_rejects_conflict_with_home_team():
    t = TournamentFactory()
    m = _make_scheduled_match(t)
    ref = RefereeFactory(tournament=t)
    _wire_passing_deps(ref, m)
    RefereeTeamConflictFactory(referee=ref, team=m.home_team)

    mr = MatchReferee(match=m, referee=ref)
    with pytest.raises(ValidationError) as exc:
        mr.full_clean()
    assert "referee" in exc.value.error_dict
    assert "home" in str(exc.value.error_dict["referee"][0])


@pytest.mark.django_db
def test_matchreferee_rejects_conflict_with_away_team():
    t = TournamentFactory()
    m = _make_scheduled_match(t)
    ref = RefereeFactory(tournament=t)
    _wire_passing_deps(ref, m)
    RefereeTeamConflictFactory(referee=ref, team=m.away_team)

    mr = MatchReferee(match=m, referee=ref)
    with pytest.raises(ValidationError) as exc:
        mr.full_clean()
    assert "away" in str(exc.value.error_dict["referee"][0])


@pytest.mark.django_db
def test_matchreferee_conflict_with_unrelated_team_allowed():
    """A conflict with some OTHER team in the tournament must not
    bleed into matches that don't involve that team."""
    t = TournamentFactory()
    m = _make_scheduled_match(t)
    ref = RefereeFactory(tournament=t)
    _wire_passing_deps(ref, m)
    other_team = TeamFactory(league=m.stage.league)
    RefereeTeamConflictFactory(referee=ref, team=other_team)

    mr = MatchReferee(match=m, referee=ref)
    mr.full_clean()  # must not raise


@pytest.mark.django_db
def test_matchreferee_reports_both_sides_when_conflicted_on_both():
    """When the referee is conflicted on BOTH home AND away, the
    error must name both sides — silent single-side reporting would
    force the host to fix one, resubmit, and discover the second."""
    t = TournamentFactory()
    m = _make_scheduled_match(t)
    ref = RefereeFactory(tournament=t)
    _wire_passing_deps(ref, m)
    RefereeTeamConflictFactory(referee=ref, team=m.home_team)
    RefereeTeamConflictFactory(referee=ref, team=m.away_team)

    mr = MatchReferee(match=m, referee=ref)
    with pytest.raises(ValidationError) as exc:
        mr.full_clean()
    msg = str(exc.value.error_dict["referee"][0])
    assert "home" in msg and "away" in msg
    assert "teams" in msg  # plural


# ---------------------------------------------------------------------------
# save() runs the same validation
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_matchreferee_save_runs_clean():
    """``save()`` must re-run ``clean()`` so bulk-pass / admin / API
    callers that skip ``full_clean()`` still hit the gate."""
    t = TournamentFactory()
    m = _make_scheduled_match(t)
    ref = RefereeFactory(tournament=t)
    # Eligibility missing.
    RefereeAvailabilityFactory(
        referee=ref,
        starts_at=m.scheduled_start - datetime.timedelta(hours=1),
        ends_at=m.scheduled_start + datetime.timedelta(hours=2),
    )

    with pytest.raises(ValidationError):
        MatchReferee(match=m, referee=ref).save()


@pytest.mark.django_db
def test_matchreferee_save_requires_both_fks():
    """``clean()`` short-circuits with only one FK set (defensive for
    ModelForm edit flows); ``save()`` is the persistence boundary and
    must raise ValidationError, not let the row fall through to an
    opaque IntegrityError."""
    t = TournamentFactory()
    m = _make_scheduled_match(t)

    with pytest.raises(ValidationError) as exc:
        MatchReferee(match=m).save()
    assert "referee" in exc.value.error_dict
    assert "required" in str(exc.value.error_dict["referee"][0])

    ref = RefereeFactory(tournament=t)
    with pytest.raises(ValidationError) as exc:
        MatchReferee(referee=ref).save()
    assert "match" in exc.value.error_dict
    assert "required" in str(exc.value.error_dict["match"][0])


# ---------------------------------------------------------------------------
# Match.referees M2M wiring
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_match_referees_m2m_round_trip():
    """The factory-built path creates the through row via MatchReferee.save
    directly; exercise the advertised Django M2M API (``match.referees.add``
    with ``through_defaults``) separately so regressions in the through
    wiring are caught."""
    base = MatchRefereeFactory()  # wires one assistant referee for base.match
    match = base.match
    # Second referee in the same tournament, with deps, assigned via .add().
    ref = RefereeFactory(tournament=match.stage.league.tournament)
    _wire_passing_deps(ref, match)

    match.referees.add(ref, through_defaults={"role": MatchReferee.Role.ASSISTANT})

    assert set(match.referees.all()) == {base.referee, ref}
    assert match in list(ref.matches.all())
    through_row = MatchReferee.objects.get(match=match, referee=ref)
    assert through_row.role == MatchReferee.Role.ASSISTANT


@pytest.mark.django_db
def test_match_referees_m2m_add_runs_clean_forward():
    """Django's ``manager.add`` persists via through.bulk_create, which
    bypasses ``MatchReferee.save`` → ``clean``. The m2m_changed pre_add
    signal is what enforces the seven validation branches on the
    advertised M2M API path — without it, ``match.referees.add(ref)``
    would silently persist invalid rows."""
    t = TournamentFactory()
    league = LeagueFactory(tournament=t)
    stage = StageFactory(league=league)
    # Unscheduled match → would trip branch 1 of MatchReferee.clean.
    m = MatchFactory(stage=stage, scheduled_start=None)
    ref = RefereeFactory(tournament=t)
    RefereeLeagueEligibilityFactory(referee=ref, league=league)

    # Wrap in an explicit savepoint: Django's M2M manager runs .add()
    # inside its own atomic block, and raising from the pre_add signal
    # marks the outer pytest transaction as broken. The savepoint isolates
    # the rollback so post-assertion queries can still run.
    with pytest.raises(ValidationError), transaction.atomic():
        m.referees.add(ref)
    assert not MatchReferee.objects.filter(match=m, referee=ref).exists()


@pytest.mark.django_db
def test_match_referees_m2m_add_runs_clean_reverse():
    """Same guard on the reverse accessor: ``referee.matches.add(match)``
    must hit the signal too."""
    t = TournamentFactory()
    m = _make_scheduled_match(t)
    ref = RefereeFactory(tournament=t, active=False)  # would trip branch 3
    RefereeAvailabilityFactory(
        referee=ref,
        starts_at=m.scheduled_start - datetime.timedelta(hours=1),
        ends_at=m.scheduled_start + datetime.timedelta(hours=2),
    )
    RefereeLeagueEligibilityFactory(referee=ref, league=m.stage.league)

    with pytest.raises(ValidationError), transaction.atomic():
        ref.matches.add(m)
    assert not MatchReferee.objects.filter(match=m, referee=ref).exists()


@pytest.mark.django_db
def test_match_referees_m2m_set_runs_clean():
    """``.set()`` emits pre_remove + pre_add; the pre_add pass must
    validate the new candidates."""
    t = TournamentFactory()
    m = _make_scheduled_match(t)
    # First referee passes; second fails branch 5 (eligibility missing).
    good = RefereeFactory(tournament=t)
    _wire_passing_deps(good, m)
    bad = RefereeFactory(tournament=t)
    RefereeAvailabilityFactory(
        referee=bad,
        starts_at=m.scheduled_start - datetime.timedelta(hours=1),
        ends_at=m.scheduled_start + datetime.timedelta(hours=2),
    )

    with pytest.raises(ValidationError), transaction.atomic():
        m.referees.set([good, bad])
    # Atomicity: neither row should land if one candidate fails.
    assert not MatchReferee.objects.filter(match=m, referee=bad).exists()


@pytest.mark.django_db
def test_match_referees_m2m_through_model_class():
    """Match.referees must be a M2M-through with our model class."""
    through = Match.referees.through
    assert through is MatchReferee


# ---------------------------------------------------------------------------
# Symmetric is_bye guard: flipping to bye while referees attached is blocked
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_match_cannot_flip_to_bye_while_referees_assigned():
    """`MatchReferee.clean` (#18 branch 2) refuses insertion on byes.
    Without the symmetric guard on `Match._record_bye_errors`, a host
    could save a non-bye match, assign a referee, then flip is_bye=True
    and orphan a semantically-invalid assignment on a bye."""
    from core.models import Tournament

    mr = MatchRefereeFactory()
    m = mr.match
    t = Tournament.objects.get(pk=m.stage.league.tournament_id)
    # Flip to the full bye shape so the guard is what fires, not the
    # shape-invariant errors (status/goals/points/away_team).
    m.is_bye = True
    m.status = Match.Status.COMPLETED
    m.away_team = None
    m.home_goals = 10
    m.away_goals = 0
    m.home_points = t.points_win
    m.away_points = 0

    with pytest.raises(ValidationError) as exc:
        m.save()
    assert "is_bye" in exc.value.error_dict
    assert "assignments exist" in str(exc.value.error_dict["is_bye"][0])


# ---------------------------------------------------------------------------
# Delete posture (CASCADE / PROTECT)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_matchreferee_deleted_when_match_deleted():
    mr = MatchRefereeFactory()
    mr_pk = mr.pk
    mr.match.delete()
    assert not MatchReferee.objects.filter(pk=mr_pk).exists()


@pytest.mark.django_db
def test_referee_delete_refused_when_assignments_exist():
    mr = MatchRefereeFactory()
    with pytest.raises(ProtectedError):
        mr.referee.delete()
