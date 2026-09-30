import datetime

import pytest

from core.forms.venue import VenueAvailabilityForm, VenueForm
from core.tests.factories import LeagueFactory, StageFactory, VenueFactory
from soccer.models import Match
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db

START = datetime.datetime(2026, 7, 1, 10, 0, tzinfo=datetime.UTC)


def _data(**extra):
    return {"name": "Field 01", "short_name": "F1", **extra}


def test_venue_form_pins_tournament_and_defaults_to_league_on_create():
    league = LeagueFactory()
    form = VenueForm(league=league)
    assert form.fields["leagues"].initial == [league.pk]
    form = VenueForm(data=_data(leagues=[league.pk]), league=league)
    assert form.is_valid(), form.errors
    venue = form.save()
    assert venue.tournament_id == league.tournament_id
    assert list(venue.leagues.all()) == [league]


def test_venue_form_leagues_are_limited_to_the_tournament():
    league = LeagueFactory()
    sibling = LeagueFactory(tournament=league.tournament)
    foreign = LeagueFactory()
    form = VenueForm(league=league)
    assert set(form.fields["leagues"].queryset) == {league, sibling}
    form = VenueForm(data=_data(leagues=[league.pk, foreign.pk]), league=league)
    assert not form.is_valid()
    assert "leagues" in form.errors


def test_venue_form_empty_leagues_makes_a_universal_venue():
    league = LeagueFactory()
    form = VenueForm(data=_data(), league=league)
    assert form.is_valid(), form.errors
    assert not form.save().leagues.exists()


def test_venue_form_edit_sets_shared_leagues():
    league = LeagueFactory()
    sibling = LeagueFactory(tournament=league.tournament)
    venue = VenueFactory(tournament=league.tournament)
    venue.leagues.set([league])
    form = VenueForm(instance=venue, league=league)
    assert list(form["leagues"].value()) == [league.pk]
    form = VenueForm(data=_data(leagues=[league.pk, sibling.pk]), instance=venue, league=league)
    assert form.is_valid(), form.errors
    form.save()
    assert set(venue.leagues.all()) == {league, sibling}


@pytest.mark.parametrize(
    "name,short_name,bad_field",
    [("Field 01", "F1", None), ("Main Hall", "MH", "name"), ("Field 01", "FA", "short_name")],
)
def test_venue_names_need_a_digit(name, short_name, bad_field):
    form = VenueForm(data={"name": name, "short_name": short_name}, league=LeagueFactory())
    assert form.is_valid() == (bad_field is None), form.errors
    if bad_field:
        assert bad_field in form.errors


def test_venue_form_duplicate_name_is_a_non_field_error():
    league = LeagueFactory()
    VenueFactory(tournament=league.tournament, name="Field 01")
    form = VenueForm(data={"name": "Field 01", "short_name": "F1"}, league=league)
    assert not form.is_valid()
    assert form.non_field_errors()


@pytest.mark.parametrize("offset_days,warning_count", [(0, 0), (5, 1)])
def test_availability_form_warns_outside_range_but_stays_valid(offset_days, warning_count):
    venue = VenueFactory()
    date = venue.tournament.start_date + datetime.timedelta(days=offset_days)
    form = VenueAvailabilityForm(
        data={"date": date.isoformat(), "starts_at": "09:00", "ends_at": "12:00"}, venue=venue
    )
    assert form.is_valid(), form.errors
    assert len(form.warnings) == warning_count
    if warning_count:
        assert "outside the tournament window" in form.warnings[0]


def test_availability_form_rejects_ends_at_not_after_starts_at():
    venue = VenueFactory()
    form = VenueAvailabilityForm(
        data={
            "date": venue.tournament.start_date.isoformat(),
            "starts_at": "12:00",
            "ends_at": "12:00",
        },
        venue=venue,
    )
    assert not form.is_valid()
    assert "ends_at" in form.errors


@pytest.mark.parametrize(
    "status,start,blocked",
    [
        (Match.Status.SCHEDULED, START, True),
        (Match.Status.SCHEDULED, None, False),
        (Match.Status.COMPLETED, START, False),
    ],
)
def test_venue_form_edit_cannot_drop_a_league_with_placed_matches(status, start, blocked):
    league = LeagueFactory()
    sibling = LeagueFactory(tournament=league.tournament)
    venue = VenueFactory(tournament=league.tournament)
    venue.leagues.set([league, sibling])
    MatchFactory(stage=StageFactory(league=sibling), venue=venue, scheduled_start=start)
    Match.objects.update(status=status)
    form = VenueForm(data=_data(leagues=[league.pk]), instance=venue, league=league)
    assert form.is_valid() is not blocked
    # Emptying the set makes the venue universal, which keeps every placement valid.
    assert VenueForm(data=_data(), instance=venue, league=league).is_valid()
