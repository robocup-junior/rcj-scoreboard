import pytest
from django.db import IntegrityError, transaction

from core.models import Person
from core.tests.factories import PersonFactory, TournamentFactory

pytestmark = pytest.mark.django_db


def test_status_defaults_to_approved():
    assert PersonFactory().status == "approved"


def test_two_people_without_email_do_not_collide():
    tournament = TournamentFactory()
    PersonFactory(tournament=tournament, email="")
    PersonFactory(tournament=tournament, email="")
    assert tournament.people.count() == 2


def test_email_unique_per_tournament_ignoring_case():
    tournament = TournamentFactory()
    PersonFactory(tournament=tournament, email="A@x.org")
    with pytest.raises(IntegrityError), transaction.atomic():
        PersonFactory(tournament=tournament, email="a@x.org")


def test_gender_and_age_are_kept_and_optional():
    person = PersonFactory(gender=Person.Gender.MALE, age=40)
    person.refresh_from_db()
    assert (person.gender, person.age) == ("male", 40)

    blank = PersonFactory(gender="", age=None)
    blank.refresh_from_db()
    assert (blank.gender, blank.age) == ("", None)
