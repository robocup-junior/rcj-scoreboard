"""Referee, its person's availability windows, RefereeLeagueEligibility and RefereeTeamConflict."""

import datetime
import zoneinfo

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.utils import timezone

from core.models import PersonAvailability, Tournament
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from soccer.models import (
    RefereeLeagueEligibility,
    RefereeTeamConflict,
)
from soccer.tests.factories import (
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    RefereeTeamConflictFactory,
)
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def _window(ref, day, hour, hours):
    """Aware window starting ``day`` days after the tournament's start date."""
    date = ref.tournament.start_date + datetime.timedelta(days=day)
    start = timezone.make_aware(datetime.datetime.combine(date, datetime.time(hour)))
    return PersonAvailability(
        person=ref.person, starts_at=start, ends_at=start + datetime.timedelta(hours=hours)
    )


@pytest.mark.parametrize(
    "day, hour, hours, ok",
    [
        (-3, 9, 2, False),
        (5, 9, 2, False),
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
    with unlogged_writes("test data: a timezone save() would refuse"):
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


def test_availability_str_is_in_tournament_time_zone():
    """A window read back from the database (UTC) reads like the one just created (local)."""

    from auditlog.models import LogEntry

    tournament = TournamentFactory(timezone="Europe/London", start_date=datetime.date(2026, 6, 27))
    ref = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Schulz"
    )
    tz = zoneinfo.ZoneInfo("Europe/London")
    start = datetime.datetime(2026, 6, 27, 9, 0, tzinfo=tz)
    window = PersonAvailability.objects.create(
        person=ref.person, starts_at=start, ends_at=start + datetime.timedelta(hours=8)
    )
    overnight = PersonAvailability.objects.create(
        person=ref.person,
        starts_at=start + datetime.timedelta(hours=13),
        ends_at=start + datetime.timedelta(hours=17),
    )
    loaded = PersonAvailability.objects.get(pk=window.pk)
    assert loaded.starts_at.utcoffset() == datetime.timedelta(0)  # stored and read as UTC
    assert str(loaded) == "Schulz, Mia 2026-06-27 09:00-17:00"
    assert str(PersonAvailability.objects.get(pk=overnight.pk)) == (
        "Schulz, Mia 2026-06-27 22:00 - 2026-06-28 02:00"
    )

    loaded.delete()
    reprs = LogEntry.objects.get_for_object(window).values_list("action", "object_repr")
    assert sorted(reprs) == [
        (LogEntry.Action.CREATE, "Schulz, Mia 2026-06-27 09:00-17:00"),
        (LogEntry.Action.DELETE, "Schulz, Mia 2026-06-27 09:00-17:00"),
    ]


def test_a_referees_person_cannot_be_deleted_alone():
    from django.db.models import RestrictedError

    referee = RefereeFactory()
    with pytest.raises(RestrictedError):
        referee.person.delete()


def test_deleting_a_tournament_sweeps_its_referees_and_their_people():
    """RESTRICT, not PROTECT: the tournament cascade removes the person and the referee."""
    from core.models import Person
    from soccer.models import Referee

    referee = RefereeFactory()
    referee.tournament.delete()
    assert not Referee.objects.exists()
    assert not Person.objects.filter(pk=referee.person_id).exists()


@pytest.mark.parametrize("status", ["applied", "declined"])
def test_a_referee_whose_person_is_not_approved_gets_no_access(status):
    from core.scopes import is_linked_referee
    from core.tests.factories import UserFactory
    from soccer.permissions import can_edit_match
    from soccer.tests.factories import MatchRefereeFactory

    user = UserFactory()
    assignment = MatchRefereeFactory()
    referee = assignment.referee
    referee.person.user, referee.person.status = user, status
    referee.person.save()
    assert not can_edit_match(user, assignment.match)
    assert not is_linked_referee(user, referee.tournament.slug)
    referee.person.status = "approved"
    referee.person.save()
    user.__dict__.pop("_linked_referee", None)
    assert can_edit_match(user, assignment.match)
    assert is_linked_referee(user, referee.tournament.slug)
