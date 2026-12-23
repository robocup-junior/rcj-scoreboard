"""Referee, its person's availability windows, RefereeLeagueEligibility and RefereeTeamConflict."""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.utils import timezone

from core.models import PersonAvailability, Tournament
from core.tests.factories import LeagueFactory, TeamFactory
from soccer.models import (
    RefereeLeagueEligibility,
    RefereeTeamConflict,
)
from soccer.tests.facets import cases, facet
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


def facet_availability_must_overlap_tournament(day, hour, hours, ok):
    window = _window(RefereeFactory(), day, hour, hours)
    if ok:
        window.full_clean()
        return
    with pytest.raises(ValidationError) as exc:
        window.full_clean()
    assert "starts_at" in exc.value.error_dict


def facet_availability_end_must_follow_start():
    window = _window(RefereeFactory(), 0, 10, 0)
    with pytest.raises(IntegrityError):
        window.save()


def facet_availability_rejects_naive_datetimes_per_field():
    window = _window(RefereeFactory(), 0, 10, 1)
    window.starts_at = timezone.make_naive(window.starts_at)
    window.ends_at = timezone.make_naive(window.ends_at)
    with pytest.raises(ValidationError) as exc:
        window.full_clean()
    assert {"starts_at", "ends_at"} <= set(exc.value.error_dict)


def facet_availability_reports_unknown_tournament_timezone():
    ref = RefereeFactory()
    window = _window(ref, 0, 10, 2)
    with unlogged_writes("test data: a timezone save() would refuse"):
        Tournament.objects.filter(pk=ref.tournament_id).update(timezone="Not/A/Real/Zone")
    ref.tournament.refresh_from_db()
    with pytest.raises(ValidationError) as exc:
        window.full_clean()
    assert "__all__" in exc.value.error_dict


def facet_duplicate_rows_rejected(factory, field):
    row = factory()
    with pytest.raises(IntegrityError):
        type(row).objects.create(referee=row.referee, **{field: getattr(row, field)})


def facet_eligibility_league_must_share_the_tournament():
    ref = RefereeFactory()
    RefereeLeagueEligibilityFactory(referee=ref).full_clean()
    other = RefereeLeagueEligibility(referee=ref, league=LeagueFactory())
    with pytest.raises(ValidationError) as exc:
        other.full_clean()
    assert "league" in exc.value.error_dict


def facet_conflict_team_must_share_the_tournament():
    ref = RefereeFactory()
    RefereeTeamConflictFactory(referee=ref, reason="").full_clean()
    other = RefereeTeamConflict(referee=ref, team=TeamFactory())
    with pytest.raises(ValidationError) as exc:
        other.full_clean()
    assert "team" in exc.value.error_dict


def facet_a_referees_person_cannot_be_deleted_alone():
    from django.db.models import RestrictedError

    referee = RefereeFactory()
    with pytest.raises(RestrictedError):
        referee.person.delete()


def facet_deleting_a_tournament_sweeps_its_referees_and_their_people():
    """RESTRICT, not PROTECT: the tournament cascade removes the person and the referee."""
    from core.models import Person
    from soccer.models import Referee

    referee = RefereeFactory()
    referee.tournament.delete()
    assert not Referee.objects.exists()
    assert not Person.objects.filter(pk=referee.person_id).exists()


def facet_a_referee_whose_person_is_not_approved_gets_no_access(status):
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


@pytest.mark.django_db
def test_scenarios(request):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    for p0 in cases(
        "day, hour, hours, ok",
        [
            (-3, 9, 2, False),
            (5, 9, 2, False),
            (2, 22, 6, True),  # starts on the last day, ends after it
        ],
    ):
        with facet(request):  # availability_must_overlap_tournament
            facet_availability_must_overlap_tournament(**p0)
    with facet(request):  # availability_end_must_follow_start
        facet_availability_end_must_follow_start()
    with facet(request):  # availability_rejects_naive_datetimes_per_field
        facet_availability_rejects_naive_datetimes_per_field()
    with facet(request):  # availability_reports_unknown_tournament_timezone
        facet_availability_reports_unknown_tournament_timezone()
    for p0 in cases(
        "factory, field",
        [(RefereeLeagueEligibilityFactory, "league"), (RefereeTeamConflictFactory, "team")],
    ):
        with facet(request):  # duplicate_rows_rejected
            facet_duplicate_rows_rejected(**p0)
    with facet(request):  # eligibility_league_must_share_the_tournament
        facet_eligibility_league_must_share_the_tournament()
    with facet(request):  # conflict_team_must_share_the_tournament
        facet_conflict_team_must_share_the_tournament()
    with facet(request):  # a_referees_person_cannot_be_deleted_alone
        facet_a_referees_person_cannot_be_deleted_alone()
    with facet(request):  # deleting_a_tournament_sweeps_its_referees_and_their_people
        facet_deleting_a_tournament_sweeps_its_referees_and_their_people()
    for p0 in cases("status", ["applied", "declined"]):
        with facet(request):  # a_referee_whose_person_is_not_approved_gets_no_access
            facet_a_referee_whose_person_is_not_approved_gets_no_access(**p0)
