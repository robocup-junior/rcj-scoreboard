"""Tests for VenueForm and VenueAvailabilityForm (#13)."""

import datetime

import pytest

from core.forms.venue import VenueAvailabilityForm, VenueForm
from core.tests.factories import LeagueFactory, VenueFactory

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# VenueForm
# ---------------------------------------------------------------------------


def test_venue_form_saves_with_tournament_pinned_from_league():
    league = LeagueFactory()
    form = VenueForm(data={"name": "Field 01", "short_name": "F1"}, league=league)
    assert form.is_valid(), form.errors
    venue = form.save()
    assert venue.tournament_id == league.tournament_id


def test_venue_form_rejects_name_without_a_number():
    """A venue name must contain at least one digit; a purely
    alphabetic name is rejected with a ``name`` field error."""
    league = LeagueFactory()
    form = VenueForm(data={"name": "Main Hall", "short_name": "MH"}, league=league)
    assert not form.is_valid()
    assert "name" in form.errors


def test_venue_form_accepts_name_with_a_number():
    league = LeagueFactory()
    form = VenueForm(data={"name": "Field 01", "short_name": "F1"}, league=league)
    assert form.is_valid(), form.errors


def test_venue_form_rejects_short_name_without_a_number():
    """A venue short name must also contain at least one digit; a
    purely alphabetic short name is rejected with a ``short_name``
    field error even when the full name is valid."""
    league = LeagueFactory()
    form = VenueForm(data={"name": "Field 01", "short_name": "FA"}, league=league)
    assert not form.is_valid()
    assert "short_name" in form.errors


def test_venue_form_accepts_short_name_with_a_number():
    league = LeagueFactory()
    form = VenueForm(data={"name": "Field 01", "short_name": "F1"}, league=league)
    assert form.is_valid(), form.errors


def test_venue_form_duplicate_name_surfaces_as_form_error():
    """Duplicate ``(tournament, name)`` is reported on the form. The
    multi-field UniqueConstraint routes to NON_FIELD_ERRORS via
    Django's standard validation machinery (mirrors TeamForm), so we
    check `__all__`."""
    league = LeagueFactory()
    VenueFactory(tournament=league.tournament, name="Field 01")
    form = VenueForm(data={"name": "Field 01", "short_name": "F1"}, league=league)
    assert not form.is_valid()
    assert form.non_field_errors()


# ---------------------------------------------------------------------------
# VenueAvailabilityForm
# ---------------------------------------------------------------------------


def _inside_range_date(venue):
    return venue.tournament.start_date


def _outside_range_date(venue):
    return venue.tournament.end_date + datetime.timedelta(days=3)


def test_availability_form_inside_range_has_no_warnings():
    venue = VenueFactory()
    form = VenueAvailabilityForm(
        data={
            "date": _inside_range_date(venue).isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
        },
        venue=venue,
    )
    assert form.is_valid(), form.errors
    assert form.warnings == []


def test_availability_form_outside_range_adds_one_warning_but_is_valid():
    venue = VenueFactory()
    form = VenueAvailabilityForm(
        data={
            "date": _outside_range_date(venue).isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
        },
        venue=venue,
    )
    assert form.is_valid(), form.errors
    assert len(form.warnings) == 1
    assert "outside the tournament window" in form.warnings[0]


def test_availability_form_rejects_ends_at_not_after_starts_at():
    venue = VenueFactory()
    form = VenueAvailabilityForm(
        data={
            "date": _inside_range_date(venue).isoformat(),
            "starts_at": "12:00",
            "ends_at": "12:00",
        },
        venue=venue,
    )
    assert not form.is_valid()
    assert "ends_at" in form.errors
