"""``Person.preferred_roles`` and the review numbers (``ReviewOffer.count``): what validation
accepts."""

import pytest
from django.core.exceptions import ValidationError

from core.people.models import validate_preferred_roles
from core.tests.facet_runner import rolled_back, run_facets
from core.tests.factories import PersonFactory
from documents.models import ReviewOffer
from documents.tests.factories import DocumentFactory

pytestmark = pytest.mark.django_db


def facet_a_wish_list_in_the_slot_manager_shape_is_valid():
    validate_preferred_roles([])
    validate_preferred_roles(
        [
            {"rank": 1, "role_name": "Rescue Line document reviewer", "league": "Rescue Line"},
            {"rank": 2, "role_name": "Info desk", "league": None},
        ]
    )


def facet_preferred_roles_unknown_value_is_refused():
    for bad in [
        {"rank": 1},
        "wishes",
        [{"rank": 1, "role_name": "Judge"}],
        [{"rank": "1", "role_name": "Judge", "league": None}],
        [{"rank": True, "role_name": "Judge", "league": None}],
        [{"rank": 1, "role_name": " ", "league": None}],
        [{"rank": 1, "role_name": "Judge", "league": 3}],
        [{"rank": 1, "role_name": "Judge", "league": None, "extra": 1}],
    ]:
        with rolled_back((bad,)), pytest.raises(ValidationError):
            validate_preferred_roles(bad)


def facet_a_review_number_above_50_is_refused():
    volunteer = PersonFactory()
    assert volunteer.preferred_roles == []
    offer = ReviewOffer(person=volunteer, document=DocumentFactory(), count=51)
    with pytest.raises(ValidationError):
        offer.full_clean()
    for good in (0, 50):
        offer.count = good
        offer.full_clean()


def test_wishes_and_review_numbers_are_validated():
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_a_wish_list_in_the_slot_manager_shape_is_valid,
        facet_preferred_roles_unknown_value_is_refused,
        facet_a_review_number_above_50_is_refused,
    )
