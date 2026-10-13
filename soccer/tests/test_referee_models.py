"""Referee, RefereeAvailability, RefereeLeagueEligibility and RefereeTeamConflict."""

import datetime
import zoneinfo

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
from soccer.models.referee import fill_availability_from_time_window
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


def _hours(day_starts_at, day_ends_at):
    """Factory kwargs for a daily window given as whole hours (``None`` for no window)."""
    if day_starts_at is None:
        return {"day_starts_at": None, "day_ends_at": None}
    return {
        "day_starts_at": datetime.time(day_starts_at),
        "day_ends_at": datetime.time(day_ends_at),
    }


def _local_windows(referee):
    """``referee``'s availability as "YYYY-MM-DD HH:MM-HH:MM" in the tournament's timezone."""
    tz = zoneinfo.ZoneInfo(referee.tournament.timezone)
    return [
        f"{w.starts_at.astimezone(tz):%Y-%m-%d %H:%M}-{w.ends_at.astimezone(tz):%H:%M}"
        for w in referee.availability.order_by("starts_at")
    ]


def _every_day(tournament, hours):
    span = (tournament.end_date - tournament.start_date).days + 1
    days = [tournament.start_date + datetime.timedelta(days=n) for n in range(span)]
    return [f"{day:%Y-%m-%d} {hours}" for day in days]


class TestFillAvailabilityFromTimeWindow:
    def test_without_leagues_it_uses_the_tournament_window_in_its_timezone(self):
        tournament = TournamentFactory(timezone="America/New_York", **_hours(9, 17))
        ref = RefereeFactory(tournament=tournament)
        created = fill_availability_from_time_window(ref, [])
        assert len(created) == 3
        assert _local_windows(ref) == _every_day(tournament, "09:00-17:00")

    @pytest.mark.parametrize(
        ("tournament_hours", "league_hours", "expected"),
        [
            # A league without its own window inherits the tournament's.
            ((9, 17), [(8, 12), (None, None)], "08:00-17:00"),
            ((None, None), [(10, 12), (13, 18)], "10:00-18:00"),
            # A league's own window replaces the tournament's.
            ((9, 17), [(10, 12)], "10:00-12:00"),
            # Leagues with no window at all don't widen it.
            ((None, None), [(10, 12), (None, None)], "10:00-12:00"),
        ],
    )
    def test_with_leagues_it_spans_their_windows(self, tournament_hours, league_hours, expected):
        tournament = TournamentFactory(**_hours(*tournament_hours))
        leagues = [LeagueFactory(tournament=tournament, **_hours(*h)) for h in league_hours]
        ref = RefereeFactory(tournament=tournament)
        fill_availability_from_time_window(ref, leagues)
        assert _local_windows(ref) == _every_day(tournament, expected)

    def test_unchosen_leagues_do_not_count(self):
        tournament = TournamentFactory(**_hours(9, 17))
        chosen = LeagueFactory(tournament=tournament, **_hours(10, 12))
        LeagueFactory(tournament=tournament, **_hours(6, 22))
        ref = RefereeFactory(tournament=tournament)
        fill_availability_from_time_window(ref, [chosen])
        assert _local_windows(ref) == _every_day(tournament, "10:00-12:00")

    @pytest.mark.parametrize("with_leagues", [False, True])
    def test_creates_nothing_without_a_window(self, with_leagues):
        tournament = TournamentFactory()
        leagues = [LeagueFactory(tournament=tournament)] if with_leagues else []
        ref = RefereeFactory(tournament=tournament)
        assert fill_availability_from_time_window(ref, leagues) == []
        assert not ref.availability.exists()

    def test_skips_days_with_an_overlapping_window_and_repeats_safely(self):
        tournament = TournamentFactory(**_hours(9, 17))
        ref = RefereeFactory(tournament=tournament)
        tz = zoneinfo.ZoneInfo(tournament.timezone)

        def at(day, hour):
            date = tournament.start_date + datetime.timedelta(days=day)
            return datetime.datetime.combine(date, datetime.time(hour), tzinfo=tz)

        # Day 0 overlaps the 09:00-17:00 window; day 1's evening window doesn't.
        RefereeAvailability.objects.create(referee=ref, starts_at=at(0, 16), ends_at=at(0, 18))
        RefereeAvailability.objects.create(referee=ref, starts_at=at(1, 17), ends_at=at(1, 20))
        created = fill_availability_from_time_window(ref, [])
        assert [w.starts_at for w in created] == [at(1, 9), at(2, 9)]
        assert fill_availability_from_time_window(ref, []) == []
        assert ref.availability.count() == 4
