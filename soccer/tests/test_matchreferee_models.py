"""``MatchReferee``: validation branches, M2M wiring and delete posture."""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import CheckConstraint
from django.db.models.deletion import ProtectedError

from core.tests.factories import LeagueFactory
from soccer.models import Match, MatchReferee
from soccer.tests.factories import (
    MatchRefereeFactory,
    RefereeFactory,
    RefereeTeamConflictFactory,
)
from soccer.tests.scheduling_helpers import MIN25, at, eligible_referee, scheduled_match

pytestmark = pytest.mark.django_db


@pytest.fixture
def match(stage):
    return scheduled_match(stage)


@pytest.fixture
def ref(match):
    return eligible_referee(match.stage.league)


def _minutes(n):
    return datetime.timedelta(minutes=n)


def test_factory_builds_a_valid_main_assignment(tournament, stage):
    mr = MatchRefereeFactory()
    mr.full_clean()
    assert mr.role == MatchReferee.Role.MAIN
    assert mr.assigned_at is not None

    explicit = MatchRefereeFactory(
        match=scheduled_match(stage), referee=RefereeFactory(tournament=tournament)
    )
    explicit.full_clean()


def test_role_check_constraint_matches_enum():
    [constraint] = [
        c
        for c in MatchReferee._meta.constraints
        if isinstance(c, CheckConstraint) and c.name == "soccer_matchreferee_role_valid"
    ]
    assert set(constraint.condition.children[0][1]) == set(MatchReferee.Role.values)


def test_db_rejects_unknown_role_even_via_update():
    mr = MatchRefereeFactory()
    with pytest.raises(IntegrityError):
        MatchReferee.objects.filter(pk=mr.pk).update(role="umpire")


def test_one_row_per_match_and_referee(stage, match, ref):
    MatchReferee.objects.create(match=match, referee=ref)
    later = scheduled_match(stage, start=at(stage.league.tournament, 10))
    MatchReferee.objects.create(match=later, referee=ref)
    assert ref.match_assignments.count() == 2
    with pytest.raises(IntegrityError):
        MatchReferee.objects.create(match=match, referee=ref)


def _unschedule(match, ref):
    match.scheduled_start = None


def _naive_start(match, ref):
    match.scheduled_start = match.scheduled_start.replace(tzinfo=None)


def _bye(match, ref):
    match.is_bye = True


def _inactive(match, ref):
    ref.active = False


def _other_tournament(match, ref):
    # In memory only: saving a referee into another tournament is refused by core.audit.
    ref.tournament = RefereeFactory().tournament


def _no_availability(match, ref):
    ref.availability.all().delete()


def _availability_ends_early(match, ref):
    ref.availability.update(ends_at=match.scheduled_start + _minutes(10))


def _availability_starts_late(match, ref):
    ref.availability.update(starts_at=match.scheduled_start + _minutes(1))


def _template_duration_outlasts_window(match, ref):
    template = match.stage.league.tournament.schedule_template
    template.default_match_duration = _minutes(30)
    template.save()
    match.duration = None
    ref.availability.update(starts_at=match.scheduled_start, ends_at=match.scheduled_start + MIN25)


def _default_duration_outlasts_window(match, ref):
    match.duration = None
    ref.availability.update(
        starts_at=match.scheduled_start, ends_at=match.scheduled_start + _minutes(24)
    )


def _no_eligibility(match, ref):
    ref.league_eligibilities.all().delete()


def _eligible_elsewhere(match, ref):
    ref.league_eligibilities.update(league=LeagueFactory(tournament=ref.tournament))


def _home_conflict(match, ref):
    RefereeTeamConflictFactory(referee=ref, team=match.home_team)


def _away_conflict(match, ref):
    RefereeTeamConflictFactory(referee=ref, team=match.away_team)


def _both_conflicts(match, ref):
    _home_conflict(match, ref)
    _away_conflict(match, ref)


@pytest.mark.parametrize(
    "breakage, field, message",
    [
        (_unschedule, "match", "must be scheduled"),
        (_naive_start, "match", "timezone-aware"),
        (_bye, "match", "bye match"),
        (_inactive, "referee", "not active"),
        (_other_tournament, "referee", "same tournament"),
        (_no_availability, "referee", "availability window covering"),
        (_availability_ends_early, "referee", "availability window covering"),
        (_availability_starts_late, "referee", "availability window covering"),
        (_template_duration_outlasts_window, "referee", "availability window covering"),
        (_default_duration_outlasts_window, "referee", "availability window covering"),
        (_no_eligibility, "referee", "not eligible to officiate this league"),
        (_eligible_elsewhere, "referee", "not eligible to officiate this league"),
        (_home_conflict, "referee", "conflict with the home team."),
        (_away_conflict, "referee", "conflict with the away team."),
        (_both_conflicts, "referee", "conflict with the home and away teams."),
    ],
)
def test_clean_rejects(match, ref, breakage, field, message):
    breakage(match, ref)
    with pytest.raises(ValidationError) as exc:
        MatchReferee(match=match, referee=ref).full_clean()
    assert message in str(exc.value.error_dict[field][0])


def _window_ends_at_match_end(match, ref):
    match.duration = _minutes(30)
    ref.availability.update(
        starts_at=match.scheduled_start, ends_at=match.scheduled_start + _minutes(30)
    )


def _default_duration_fits_window(match, ref):
    match.duration = None
    ref.availability.update(starts_at=match.scheduled_start, ends_at=match.scheduled_start + MIN25)


def _zero_duration_needs_only_an_instant(match, ref):
    # timedelta(0) is falsy; it must not fall back to the 25-minute default.
    match.duration = datetime.timedelta(0)
    ref.availability.update(
        starts_at=match.scheduled_start,
        ends_at=match.scheduled_start + datetime.timedelta(seconds=1),
    )


def _unrelated_conflict(match, ref):
    RefereeTeamConflictFactory(referee=ref)


@pytest.mark.parametrize(
    "tweak",
    [
        None,
        _window_ends_at_match_end,
        _default_duration_fits_window,
        _zero_duration_needs_only_an_instant,
        _unrelated_conflict,
    ],
)
def test_clean_accepts(match, ref, tweak):
    if tweak:
        tweak(match, ref)
    MatchReferee(match=match, referee=ref).full_clean()


def test_save_runs_clean_and_requires_both_fks(match, ref):
    ref.league_eligibilities.all().delete()
    with pytest.raises(ValidationError):
        MatchReferee(match=match, referee=ref).save()
    for row, missing in [
        (MatchReferee(match=match), "referee"),
        (MatchReferee(referee=ref), "match"),
    ]:
        with pytest.raises(ValidationError) as exc:
            row.save()
        assert "required" in str(exc.value.error_dict[missing][0])


def test_m2m_add_round_trips_through_the_model():
    base = MatchRefereeFactory()
    match = base.match
    ref = eligible_referee(match.stage.league)

    match.referees.add(ref, through_defaults={"role": MatchReferee.Role.ASSISTANT})

    assert set(match.referees.all()) == {base.referee, ref}
    assert match in ref.matches.all()
    assert MatchReferee.objects.get(match=match, referee=ref).role == MatchReferee.Role.ASSISTANT


def test_m2m_add_forward_runs_clean(match, ref):
    match.scheduled_start = None
    # Savepoint: the signal raises inside Django's own atomic block.
    with pytest.raises(ValidationError), transaction.atomic():
        match.referees.add(ref)
    assert not MatchReferee.objects.exists()


def test_m2m_add_reverse_runs_clean(match, ref):
    ref.active = False
    ref.save()
    with pytest.raises(ValidationError), transaction.atomic():
        ref.matches.add(match)
    assert not MatchReferee.objects.exists()


def test_m2m_set_validates_every_candidate(match, ref):
    bad = eligible_referee(match.stage.league)
    bad.league_eligibilities.all().delete()
    with pytest.raises(ValidationError), transaction.atomic():
        match.referees.set([ref, bad])
    assert not MatchReferee.objects.exists()


def test_match_cannot_flip_to_bye_while_referees_assigned():
    match = MatchRefereeFactory().match
    tournament = match.stage.league.tournament
    match.is_bye = True
    match.status = Match.Status.COMPLETED
    match.away_team = None
    match.home_goals, match.away_goals = 10, 0
    match.home_points, match.away_points = tournament.points_win, 0
    with pytest.raises(ValidationError) as exc:
        match.save()
    assert "assignments exist" in str(exc.value.error_dict["is_bye"][0])


def test_deleting_match_cascades_but_referee_is_protected():
    mr = MatchRefereeFactory()
    with pytest.raises(ProtectedError):
        mr.referee.delete()
    mr.match.delete()
    assert not MatchReferee.objects.filter(pk=mr.pk).exists()
