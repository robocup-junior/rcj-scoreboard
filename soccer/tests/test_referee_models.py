"""Referee, RefereeAvailability, RefereeLeagueEligibility and RefereeTeamConflict."""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.utils import timezone

from core.models import Tournament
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

pytestmark = pytest.mark.django_db


def test_referee_defaults_and_str():
    ref = RefereeFactory(first_name="Ada", last_name="Lovelace")
    ref.full_clean()
    assert (ref.active, ref.position, ref.notes) == (True, None, "")
    assert str(ref) == "Lovelace, Ada"


@pytest.mark.parametrize(
    "fields, bad_field",
    [
        ({"notes": "x" * 1000}, None),
        ({"notes": "x" * 1001}, "notes"),
        ({"position": 0}, "position"),
    ],
)
def test_referee_field_validation(fields, bad_field):
    ref = RefereeFactory.build(tournament=TournamentFactory(), **fields)
    if bad_field is None:
        ref.full_clean()
        return
    with pytest.raises(ValidationError) as exc:
        ref.full_clean()
    assert bad_field in exc.value.error_dict


def test_referee_ordering_is_position_nulls_last_then_name(tournament):
    a = RefereeFactory(tournament=tournament, position=None, last_name="Bravo")
    b = RefereeFactory(tournament=tournament, position=1, last_name="Charlie")
    c = RefereeFactory(tournament=tournament, position=None, last_name="Alpha")
    d = RefereeFactory(tournament=tournament, position=2, last_name="Delta")
    assert list(Referee.objects.filter(tournament=tournament)) == [b, d, c, a]


def _window(ref, day, hour, hours):
    """Aware window starting ``day`` days after the tournament's start date."""
    date = ref.tournament.start_date + datetime.timedelta(days=day)
    start = timezone.make_aware(datetime.datetime.combine(date, datetime.time(hour)))
    return RefereeAvailability(
        referee=ref, starts_at=start, ends_at=start + datetime.timedelta(hours=hours)
    )


@pytest.mark.parametrize(
    "day, hour, hours, ok",
    [
        (0, 9, 3, True),
        (-3, 9, 2, False),
        (5, 9, 2, False),
        (-1, 22, 12, True),  # straddles the start boundary
        (2, 22, 6, True),  # starts on the last day, ends after it
    ],
)
def test_availability_must_overlap_tournament(day, hour, hours, ok):
    window = _window(RefereeFactory(), day, hour, hours)
    if ok:
        window.full_clean()
        return
    with pytest.raises(ValidationError) as exc:
        window.full_clean()
    assert "starts_at" in exc.value.error_dict


def test_availability_end_must_follow_start():
    window = _window(RefereeFactory(), 0, 10, 0)
    with pytest.raises(IntegrityError):
        window.save()


def test_availability_rejects_backwards_window_in_full_clean():
    window = _window(RefereeFactory(), 0, 10, -1)
    with pytest.raises(ValidationError):
        window.full_clean()


def test_availability_allows_several_windows():
    ref = RefereeFactory()
    RefereeAvailabilityFactory(referee=ref)
    RefereeAvailabilityFactory(referee=ref)
    assert ref.availability.count() == 2


def test_availability_rejects_naive_datetimes_per_field():
    window = _window(RefereeFactory(), 0, 10, 1)
    window.starts_at = timezone.make_naive(window.starts_at)
    window.ends_at = timezone.make_naive(window.ends_at)
    with pytest.raises(ValidationError) as exc:
        window.full_clean()
    assert {"starts_at", "ends_at"} <= set(exc.value.error_dict)


def test_availability_reports_unknown_tournament_timezone():
    ref = RefereeFactory()
    window = _window(ref, 0, 10, 2)
    Tournament.objects.filter(pk=ref.tournament_id).update(timezone="Not/A/Real/Zone")
    ref.tournament.refresh_from_db()
    with pytest.raises(ValidationError) as exc:
        window.full_clean()
    assert "__all__" in exc.value.error_dict


@pytest.mark.parametrize(
    "factory, field",
    [(RefereeLeagueEligibilityFactory, "league"), (RefereeTeamConflictFactory, "team")],
)
def test_duplicate_rows_rejected(factory, field):
    row = factory()
    with pytest.raises(IntegrityError):
        type(row).objects.create(referee=row.referee, **{field: getattr(row, field)})


def test_eligibility_league_must_share_the_tournament():
    ref = RefereeFactory()
    RefereeLeagueEligibilityFactory(referee=ref).full_clean()
    other = RefereeLeagueEligibility(referee=ref, league=LeagueFactory())
    with pytest.raises(ValidationError) as exc:
        other.full_clean()
    assert "league" in exc.value.error_dict


def test_conflict_team_must_share_the_tournament():
    ref = RefereeFactory()
    RefereeTeamConflictFactory(referee=ref, reason="").full_clean()
    other = RefereeTeamConflict(referee=ref, team=TeamFactory())
    with pytest.raises(ValidationError) as exc:
        other.full_clean()
    assert "team" in exc.value.error_dict


def test_tournament_delete_cascades_through_referee_graph():
    ref = RefereeFactory()
    RefereeAvailabilityFactory(referee=ref)
    RefereeLeagueEligibilityFactory(referee=ref)
    RefereeTeamConflictFactory(referee=ref)
    ref.tournament.delete()
    for model in (Referee, RefereeAvailability, RefereeLeagueEligibility, RefereeTeamConflict):
        assert not model.objects.exists()


def test_availability_str_is_in_tournament_time_zone():
    """A window read back from the database (UTC) reads like the one just created (local)."""
    import zoneinfo

    from auditlog.models import LogEntry

    tournament = TournamentFactory(timezone="Europe/London", start_date=datetime.date(2026, 6, 27))
    ref = RefereeFactory(tournament=tournament, first_name="Mia", last_name="Schulz")
    tz = zoneinfo.ZoneInfo("Europe/London")
    start = datetime.datetime(2026, 6, 27, 9, 0, tzinfo=tz)
    window = RefereeAvailability.objects.create(
        referee=ref, starts_at=start, ends_at=start + datetime.timedelta(hours=8)
    )
    overnight = RefereeAvailability.objects.create(
        referee=ref,
        starts_at=start + datetime.timedelta(hours=13),
        ends_at=start + datetime.timedelta(hours=17),
    )
    loaded = RefereeAvailability.objects.get(pk=window.pk)
    assert loaded.starts_at.utcoffset() == datetime.timedelta(0)  # stored and read as UTC
    assert str(loaded) == "Schulz, Mia 2026-06-27 09:00-17:00"
    assert str(RefereeAvailability.objects.get(pk=overnight.pk)) == (
        "Schulz, Mia 2026-06-27 22:00 - 2026-06-28 02:00"
    )

    loaded.delete()
    reprs = LogEntry.objects.get_for_object(window).values_list("action", "object_repr")
    assert sorted(reprs) == [
        (LogEntry.Action.CREATE, "Schulz, Mia 2026-06-27 09:00-17:00"),
        (LogEntry.Action.DELETE, "Schulz, Mia 2026-06-27 09:00-17:00"),
    ]
