"""``Volunteer.preferred_roles`` and ``review_time``: what validation accepts."""

import pytest
from django.core.exceptions import ValidationError

from core.tests.factories import VolunteerFactory
from core.volunteers.models import validate_preferred_roles

pytestmark = pytest.mark.django_db


def test_a_wish_list_in_the_slot_manager_shape_is_valid():
    validate_preferred_roles([])
    validate_preferred_roles(
        [
            {"rank": 1, "role_name": "Rescue Line document reviewer", "league": "Rescue Line"},
            {"rank": 2, "role_name": "Info desk", "league": None},
        ]
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"rank": 1},
        "wishes",
        [{"rank": 1, "role_name": "Judge"}],
        [{"rank": "1", "role_name": "Judge", "league": None}],
        [{"rank": True, "role_name": "Judge", "league": None}],
        [{"rank": 1, "role_name": " ", "league": None}],
        [{"rank": 1, "role_name": "Judge", "league": 3}],
        [{"rank": 1, "role_name": "Judge", "league": None, "extra": 1}],
    ],
)
def test_preferred_roles_unknown_value_is_refused(bad):
    with pytest.raises(ValidationError):
        validate_preferred_roles(bad)


def test_review_time_outside_1_to_5_is_refused():
    volunteer = VolunteerFactory()
    assert volunteer.preferred_roles == [] and volunteer.review_time is None
    volunteer.full_clean()
    for bad in (0, 6):
        volunteer.review_time = bad
        with pytest.raises(ValidationError):
            volunteer.full_clean()
    volunteer.review_time = 5
    volunteer.full_clean()
