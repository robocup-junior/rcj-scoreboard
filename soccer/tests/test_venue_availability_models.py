import datetime

import pytest
from django.db import IntegrityError

from core.tests.factories import VenueFactory
from soccer.models import VenueAvailability
from soccer.tests.factories import VenueAvailabilityFactory

pytestmark = pytest.mark.django_db


def test_db_rejects_window_ending_at_its_start():
    window = VenueAvailabilityFactory()
    with pytest.raises(IntegrityError):
        VenueAvailability.objects.filter(pk=window.pk).update(ends_at=window.starts_at)


def test_several_windows_per_day_cascade_with_venue():
    venue = VenueFactory()
    VenueAvailabilityFactory(venue=venue)
    VenueAvailabilityFactory(venue=venue, starts_at=datetime.time(14), ends_at=datetime.time(18))
    assert venue.availability.count() == 2
    venue.delete()
    assert not VenueAvailability.objects.exists()
