"""Unit tests for the Referee family of soccer models."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from soccer.models import (
    Referee,
    RefereeAvailability,
    RefereeLeagueEligibility,
    RefereeTeamConflict,
)
from soccer.tests.factories import (
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    RefereeTeamConflictFactory,
)

# ---------------------------------------------------------------------------
# Referee
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_referee_create_minimal():
    t = TournamentFactory()
    ref = RefereeFactory(tournament=t, first_name="Ada", last_name="Lovelace")
    ref.full_clean()
    ref.save()
    assert ref.pk is not None
    assert ref.active is True
    assert ref.position is None
    assert ref.notes == ""


@pytest.mark.django_db
def test_referee_str_is_last_comma_first():
    ref = RefereeFactory(first_name="Ada", last_name="Lovelace")
    assert str(ref) == "Lovelace, Ada"


@pytest.mark.django_db
def test_referee_notes_max_length_1000_enforced_by_full_clean():
    ref = RefereeFactory.build(notes="x" * 1001, tournament=TournamentFactory())
    with pytest.raises(ValidationError) as exc:
        ref.full_clean()
    assert "notes" in exc.value.error_dict


@pytest.mark.django_db
def test_referee_notes_max_length_1000_allows_exactly_1000():
    ref = RefereeFactory.build(notes="x" * 1000, tournament=TournamentFactory())
    ref.full_clean()  # must not raise


@pytest.mark.django_db
def test_referee_position_must_be_at_least_1():
    ref = RefereeFactory.build(position=0, tournament=TournamentFactory())
    with pytest.raises(ValidationError) as exc:
        ref.full_clean()
    assert "position" in exc.value.error_dict


@pytest.mark.django_db
def test_referee_default_ordering_position_nulls_last():
    """Default ordering: position ascending with NULLs last, then
    last_name, first_name, id. Tests stable cross-backend behavior via
    F().asc(nulls_last=True)."""
    t = TournamentFactory()
    a = RefereeFactory(tournament=t, position=None, last_name="Bravo", first_name="Z")
    b = RefereeFactory(tournament=t, position=1, last_name="Charlie", first_name="Y")
    c = RefereeFactory(tournament=t, position=None, last_name="Alpha", first_name="X")
    d = RefereeFactory(tournament=t, position=2, last_name="Delta", first_name="W")

    ordered = list(Referee.objects.filter(tournament=t))
    # position=1 first, then position=2, then NULLs ordered by last_name
    assert ordered == [b, d, c, a]


# ---------------------------------------------------------------------------
# RefereeAvailability
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_refereeavailability_create_inside_tournament_ok():
    av = RefereeAvailabilityFactory()
    av.full_clean()
    av.save()
    assert av.pk is not None


@pytest.mark.django_db
def test_refereeavailability_ends_before_start_rejected_by_full_clean():
    import datetime

    from django.utils import timezone

    ref = RefereeFactory()
    start = timezone.make_aware(
        datetime.datetime.combine(ref.tournament.start_date, datetime.time(10, 0))
    )
    av = RefereeAvailabilityFactory.build(
        referee=ref, starts_at=start, ends_at=start - datetime.timedelta(minutes=1)
    )
    with pytest.raises(ValidationError):
        av.full_clean()


@pytest.mark.django_db
def test_refereeavailability_ends_equal_start_rejected_by_db():
    """The CheckConstraint is the DB-level backstop against bulk paths
    that bypass full_clean()."""
    import datetime

    from django.utils import timezone

    ref = RefereeFactory()
    start = timezone.make_aware(
        datetime.datetime.combine(ref.tournament.start_date, datetime.time(10, 0))
    )
    with pytest.raises(IntegrityError):
        RefereeAvailability.objects.create(referee=ref, starts_at=start, ends_at=start)


@pytest.mark.django_db
def test_refereeavailability_window_fully_before_tournament_rejected():
    import datetime

    from django.utils import timezone

    ref = RefereeFactory()
    start = timezone.make_aware(
        datetime.datetime.combine(
            ref.tournament.start_date - datetime.timedelta(days=3),
            datetime.time(9, 0),
        )
    )
    av = RefereeAvailabilityFactory.build(
        referee=ref, starts_at=start, ends_at=start + datetime.timedelta(hours=2)
    )
    with pytest.raises(ValidationError) as exc:
        av.full_clean()
    assert "__all__" in exc.value.error_dict or "starts_at" in exc.value.error_dict


@pytest.mark.django_db
def test_refereeavailability_window_fully_after_tournament_rejected():
    import datetime

    from django.utils import timezone

    ref = RefereeFactory()
    start = timezone.make_aware(
        datetime.datetime.combine(
            ref.tournament.end_date + datetime.timedelta(days=3),
            datetime.time(9, 0),
        )
    )
    av = RefereeAvailabilityFactory.build(
        referee=ref, starts_at=start, ends_at=start + datetime.timedelta(hours=2)
    )
    with pytest.raises(ValidationError):
        av.full_clean()


@pytest.mark.django_db
def test_refereeavailability_partially_overlapping_tournament_ok():
    """A window that straddles the tournament's start boundary is fine."""
    import datetime

    from django.utils import timezone

    ref = RefereeFactory()
    # `date - timedelta(hours=2)` is a no-op (date arithmetic ignores
    # sub-day components), so the window must explicitly land on the
    # day BEFORE start_date to genuinely straddle the start boundary.
    start = timezone.make_aware(
        datetime.datetime.combine(
            ref.tournament.start_date - datetime.timedelta(days=1),
            datetime.time(22, 0),
        )
    )
    av = RefereeAvailabilityFactory.build(
        referee=ref, starts_at=start, ends_at=start + datetime.timedelta(hours=12)
    )
    av.full_clean()  # must not raise


@pytest.mark.django_db
def test_refereeavailability_partially_overlapping_tournament_end_ok():
    """Symmetric to the start-boundary case: a window starting on the
    tournament's final day and ending after `end_date+1 00:00 local`
    must pass. This pins the `>=` inclusivity on `window_end_local` in
    `clean()`."""
    import datetime

    from django.utils import timezone

    ref = RefereeFactory()
    start = timezone.make_aware(
        datetime.datetime.combine(ref.tournament.end_date, datetime.time(22, 0))
    )
    av = RefereeAvailabilityFactory.build(
        referee=ref, starts_at=start, ends_at=start + datetime.timedelta(hours=6)
    )
    av.full_clean()  # must not raise


@pytest.mark.django_db
def test_refereeavailability_multiple_windows_per_referee_allowed():
    ref = RefereeFactory()
    RefereeAvailabilityFactory(referee=ref)
    RefereeAvailabilityFactory(referee=ref)
    assert ref.availability.count() == 2


@pytest.mark.django_db
def test_refereeavailability_naive_datetimes_rejected_with_field_error():
    """Admin under USE_TZ=True always hands us aware datetimes, but
    imports/fixtures or a future API endpoint might not. A naive
    datetime would produce a TypeError when compared with the aware
    window boundaries; reject it explicitly with a field error so the
    caller sees a proper ValidationError."""
    import datetime

    ref = RefereeFactory()
    naive_start = datetime.datetime.combine(ref.tournament.start_date, datetime.time(10, 0))
    av = RefereeAvailability(
        referee=ref,
        starts_at=naive_start,
        ends_at=naive_start + datetime.timedelta(hours=1),
    )
    with pytest.raises(ValidationError) as exc:
        av.full_clean()
    assert "starts_at" in exc.value.error_dict
    assert "ends_at" in exc.value.error_dict


@pytest.mark.django_db
def test_refereeavailability_unknown_tournament_timezone_raises_validation_error():
    """Bogus timezone strings can reach `clean()` if imports or fixtures
    bypass Tournament's own validators; surface a ValidationError with a
    `__all__` key rather than leaking ZoneInfoNotFoundError."""
    import datetime

    from django.utils import timezone

    ref = RefereeFactory()
    # Bypass Tournament.full_clean() by writing via queryset update so the
    # timezone validator doesn't run.
    ref.tournament.__class__.objects.filter(pk=ref.tournament_id).update(timezone="Not/A/Real/Zone")
    ref.tournament.refresh_from_db()
    # Build the availability with explicit datetimes — the factory's
    # lazy_attribute would itself call ZoneInfo(tournament.timezone) and
    # blow up before `full_clean()` gets a chance to handle it.
    start = timezone.make_aware(
        datetime.datetime.combine(ref.tournament.start_date, datetime.time(10, 0))
    )
    av = RefereeAvailability(
        referee=ref, starts_at=start, ends_at=start + datetime.timedelta(hours=2)
    )
    with pytest.raises(ValidationError) as exc:
        av.full_clean()
    assert "__all__" in exc.value.error_dict


# ---------------------------------------------------------------------------
# RefereeLeagueEligibility
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_refereeleagueeligibility_create_same_tournament_ok():
    ref = RefereeFactory()
    league = LeagueFactory(tournament=ref.tournament)
    elig = RefereeLeagueEligibilityFactory(referee=ref, league=league)
    elig.full_clean()
    assert elig.pk is not None


@pytest.mark.django_db
def test_refereeleagueeligibility_duplicate_referee_league_rejected():
    e = RefereeLeagueEligibilityFactory()
    with pytest.raises(IntegrityError):
        RefereeLeagueEligibility.objects.create(referee=e.referee, league=e.league)


@pytest.mark.django_db
def test_refereeleagueeligibility_league_in_different_tournament_rejected():
    ref = RefereeFactory()
    other_league = LeagueFactory(tournament=TournamentFactory())
    elig = RefereeLeagueEligibility(referee=ref, league=other_league)
    with pytest.raises(ValidationError) as exc:
        elig.full_clean()
    # Error must attach to `league` for targeted admin highlighting.
    assert "league" in exc.value.error_dict


# ---------------------------------------------------------------------------
# RefereeTeamConflict
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_refereeteamconflict_create_same_tournament_ok():
    ref = RefereeFactory()
    team = TeamFactory(league=LeagueFactory(tournament=ref.tournament))
    conflict = RefereeTeamConflictFactory(referee=ref, team=team, reason="family member")
    conflict.full_clean()
    assert conflict.pk is not None
    assert conflict.reason == "family member"


@pytest.mark.django_db
def test_refereeteamconflict_reason_optional():
    c = RefereeTeamConflictFactory(reason="")
    c.full_clean()
    assert c.reason == ""


@pytest.mark.django_db
def test_refereeteamconflict_duplicate_referee_team_rejected():
    c = RefereeTeamConflictFactory()
    with pytest.raises(IntegrityError):
        RefereeTeamConflict.objects.create(referee=c.referee, team=c.team)


@pytest.mark.django_db
def test_refereeteamconflict_team_in_different_tournament_rejected():
    ref = RefereeFactory()
    other_team = TeamFactory(league=LeagueFactory(tournament=TournamentFactory()))
    conflict = RefereeTeamConflict(referee=ref, team=other_team)
    with pytest.raises(ValidationError) as exc:
        conflict.full_clean()
    assert "team" in exc.value.error_dict


# ---------------------------------------------------------------------------
# Cascade-delete safety-net across the Referee family
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_tournament_delete_cascades_through_referee_graph():
    """Deleting a Tournament must sweep its Referee rows AND every child
    row (availability, league eligibility, team conflict) via the
    transitively-CASCADING FKs. Guards against a future `PROTECT` /
    `RESTRICT` regression that would strand the tournament and make
    end-of-event cleanup impossible."""
    ref = RefereeFactory()
    RefereeAvailabilityFactory(referee=ref)
    RefereeLeagueEligibilityFactory(referee=ref)
    RefereeTeamConflictFactory(referee=ref)

    tournament_id = ref.tournament_id
    ref.tournament.delete()

    assert not Referee.objects.filter(tournament_id=tournament_id).exists()
    assert not RefereeAvailability.objects.filter(referee__tournament_id=tournament_id).exists()
    assert not RefereeLeagueEligibility.objects.filter(
        referee__tournament_id=tournament_id
    ).exists()
    assert not RefereeTeamConflict.objects.filter(referee__tournament_id=tournament_id).exists()
