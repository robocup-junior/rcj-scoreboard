import pytest
from django.db import IntegrityError, transaction

from core.tests.factories import PersonFactory, TournamentFactory
from tests.facets import run_facets

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def facet_status_defaults_to_approved():
    assert PersonFactory().status == "approved"


def facet_email_unique_per_tournament_ignoring_case():
    tournament = TournamentFactory()
    PersonFactory(tournament=tournament, email="A@x.org")
    with pytest.raises(IntegrityError), transaction.atomic():
        PersonFactory(tournament=tournament, email="a@x.org")


def facet_gender_and_age_are_kept_and_optional():
    blank = PersonFactory(gender="", age=None)
    blank.refresh_from_db()
    assert (blank.gender, blank.age) == ("", None)


def test_a_person_keeps_its_defaults_and_unique_emails():
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_status_defaults_to_approved,
        facet_email_unique_per_tournament_ignoring_case,
        facet_gender_and_age_are_kept_and_optional,
    )
