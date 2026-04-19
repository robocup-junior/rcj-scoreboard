"""Tests for soccer.VenueAvailability model (#13)."""

import datetime

import pytest
from django.db import IntegrityError

from core.tests.factories import VenueFactory
from soccer.models import VenueAvailability
from soccer.tests.factories import VenueAvailabilityFactory

pytestmark = pytest.mark.django_db


def test_factory_creates_cleanly():
    va = VenueAvailabilityFactory()
    assert va.pk is not None
    assert va.created_at is not None
    assert va.starts_at < va.ends_at


def test_ends_at_must_be_after_starts_at_raises_integrity_error():
    """DB CheckConstraint catches bulk callers bypassing form validation."""
    va = VenueAvailabilityFactory()
    with pytest.raises(IntegrityError):
        VenueAvailability.objects.filter(pk=va.pk).update(ends_at=va.starts_at)


def test_multiple_windows_on_same_venue_date_coexist():
    """Parent spec §9: multiple windows per (venue, date) are allowed."""
    venue = VenueFactory()
    d = venue.tournament.start_date
    VenueAvailabilityFactory(
        venue=venue,
        date=d,
        starts_at=datetime.time(9, 0),
        ends_at=datetime.time(12, 0),
    )
    VenueAvailabilityFactory(
        venue=venue,
        date=d,
        starts_at=datetime.time(14, 0),
        ends_at=datetime.time(18, 0),
    )
    assert venue.availability.count() == 2


def test_venue_delete_cascades_availability():
    venue = VenueFactory()
    VenueAvailabilityFactory(venue=venue)
    VenueAvailabilityFactory(venue=venue)
    assert VenueAvailability.objects.filter(venue=venue).count() == 2
    venue.delete()
    assert VenueAvailability.objects.filter(venue_id=venue.pk).count() == 0
