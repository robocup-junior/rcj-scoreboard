"""Helpers shared between tests, moved out of ``test_person_updates``."""

import datetime
import zoneinfo

import pytest
from django.utils import timezone

from core.calendar.hours import tournament_days
from core.people.applications import record_application
from core.people.models import Person, PersonAvailability
from core.people.updates import keep_application
from core.tests.factories import PersonFactory, UserFactory

RESCUE_JUDGE = {"role_name": "Rescue: Judge", "league": None, "rank": 1}


@pytest.fixture
def tour(public_tournament):
    return public_tournament


def _window(person, hour=9, days=0, length=2):
    tour = person.tournament
    day = tournament_days(tour)[days]
    start = datetime.datetime.combine(
        day, datetime.time(hour), tzinfo=zoneinfo.ZoneInfo(tour.timezone)
    )
    return PersonAvailability.objects.create(
        person=person, starts_at=start, ends_at=start + datetime.timedelta(hours=length)
    )


@pytest.fixture
def volunteer(tour):
    """An approved volunteer whose application a decider has seen (the copy is taken)."""
    person = PersonFactory(
        tournament=tour,
        user=UserFactory(),
        status=Person.Status.APPROVED,
        league_type="rescue",
        gender="female",
        age=30,
        tshirt_size="m",
        languages="English",
        application_note="First note",
        applied_at=timezone.now(),
        decided_at=timezone.now(),
        preferred_roles=[RESCUE_JUDGE],
    )
    person.email = person.user.email
    person.save(update_fields=["email"])
    _window(person)
    keep_application(person)
    return person


def _apply(person, **kwargs):
    """The application sent again, as the volunteer page does (``record_application``)."""
    kwargs.setdefault("wishes", ())
    return record_application(
        person.tournament,
        person.user,
        first_name=person.first_name,
        last_name=person.last_name,
        **kwargs,
    )


def _change(person, **fields):
    for name, value in fields.items():
        setattr(person, name, value)
    person.save()
