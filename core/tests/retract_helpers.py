"""What the retract tests share (``core/tests/test_retract.py``,
``core/tests/test_application_delete.py``): an approved volunteer with everything a person can
hold, a match seat for their referee, and a client signed in as someone."""

import datetime
import zoneinfo

from django.test import Client
from django.utils import timezone

from core.people.models import Person, PersonAvailability
from core.people.service import give_role, permission_role, referee_role
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, UserFactory
from documents.models import ReviewOffer
from documents.tests.factories import DocumentFactory
from soccer.models import Match
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    RefereeTeamConflictFactory,
    report_match,
)


def make_volunteer(tour):
    """An approved volunteer with an account: the referee role and record (a league and a
    conflict), days, a review offer and the Rescue judge role."""
    user = UserFactory()
    soccer = LeagueFactory(tournament=tour, league_type="soccer")
    referee = RefereeFactory(
        tournament=tour,
        person__user=user,
        person__email=user.email,
        person__status=Person.Status.APPROVED,
        person__applied_at=timezone.now(),
    )
    person = referee.person
    RefereeLeagueEligibilityFactory(referee=referee, league=soccer)
    RefereeTeamConflictFactory(referee=referee, team=TeamFactory(league=soccer))
    give_role(person, referee_role(tour))
    give_role(person, permission_role(tour, "rescue.judge"))
    tz = zoneinfo.ZoneInfo(tour.timezone)
    start = datetime.datetime.combine(tour.start_date, datetime.time(9), tzinfo=tz)
    PersonAvailability.objects.create(
        person=person, starts_at=start, ends_at=start + datetime.timedelta(hours=2)
    )
    document = DocumentFactory(league=soccer, requirement="off")
    ReviewOffer.objects.create(person=person, document=document, count=3)
    return person


def signed_in(user) -> Client:
    client = Client()
    client.force_login(user)
    return client


def soccer_match(tour, referee, *, status=Match.Status.SCHEDULED):
    """A seat of ``referee`` on a match of their league (reported when ``status`` says so)."""
    league = referee.league_eligibilities.first().league
    start = datetime.datetime.combine(
        tour.start_date, datetime.time(10), tzinfo=zoneinfo.ZoneInfo(tour.timezone)
    )
    match = MatchFactory(
        stage=StageFactory(league=league),
        scheduled_start=start,
        duration=datetime.timedelta(minutes=25),
    )
    seat = MatchRefereeFactory(match=match, referee=referee)
    if status != Match.Status.SCHEDULED:
        report_match(match, 1, 0, status=status)
    return seat
