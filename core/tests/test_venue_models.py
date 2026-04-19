"""Model-layer tests for Venue.leagues invariant (#13 round 2)."""

import pytest
from django.core.exceptions import ValidationError

from core.models import Venue
from core.tests.factories import LeagueFactory, TournamentFactory, VenueFactory

pytestmark = pytest.mark.django_db


# The m2m_changed signal raises ValueError inside Django's M2M save
# path, which marks the test transaction as needing rollback. Any
# further DB query in the same test would fail with
# TransactionManagementError. Use transaction=True so each test gets a
# real transaction that can be rolled back cleanly, allowing assertions
# after the expected exception.


@pytest.mark.django_db(transaction=True)
def test_venue_leagues_add_rejects_cross_tournament_league():
    """venue.leagues.add(other_tournament_league) must fail at the
    M2M layer, before the through row is written."""
    t_a = TournamentFactory()
    t_b = TournamentFactory()
    venue_a = VenueFactory(tournament=t_a)
    league_b = LeagueFactory(tournament=t_b)
    with pytest.raises(ValueError):
        venue_a.leagues.add(league_b)
    assert venue_a.leagues.count() == 0


@pytest.mark.django_db(transaction=True)
def test_venue_leagues_set_rejects_cross_tournament_league():
    """venue.leagues.set([..., cross_tournament_league]) must also fail."""
    t_a = TournamentFactory()
    t_b = TournamentFactory()
    venue_a = VenueFactory(tournament=t_a)
    league_a = LeagueFactory(tournament=t_a)
    league_b = LeagueFactory(tournament=t_b)
    with pytest.raises(ValueError):
        venue_a.leagues.set([league_a, league_b])
    # Set is atomic at the through-table layer — neither league is added.
    assert venue_a.leagues.count() == 0


def test_venue_leagues_same_tournament_succeeds():
    """Sanity: same-tournament league add still works."""
    t = TournamentFactory()
    venue = VenueFactory(tournament=t)
    league = LeagueFactory(tournament=t)
    venue.leagues.add(league)
    assert list(venue.leagues.all()) == [league]


@pytest.mark.django_db(transaction=True)
def test_league_venues_add_rejects_cross_tournament_venue():
    """The reverse M2M manager: league.venues.add(venue_from_other_tournament)
    must also fail at the signal layer."""
    t_a = TournamentFactory()
    t_b = TournamentFactory()
    league_a = LeagueFactory(tournament=t_a)
    venue_b = VenueFactory(tournament=t_b)
    with pytest.raises(ValueError):
        league_a.venues.add(venue_b)
    assert league_a.venues.count() == 0


@pytest.mark.django_db(transaction=True)
def test_league_venues_set_rejects_cross_tournament_venue():
    """And league.venues.set([..., cross_tournament_venue]) too."""
    t_a = TournamentFactory()
    t_b = TournamentFactory()
    league_a = LeagueFactory(tournament=t_a)
    venue_a = VenueFactory(tournament=t_a)
    venue_b = VenueFactory(tournament=t_b)
    with pytest.raises(ValueError):
        league_a.venues.set([venue_a, venue_b])
    assert league_a.venues.count() == 0


def test_venue_full_clean_rejects_corrupt_existing_links():
    """If a Venue somehow ends up with cross-tournament leagues (e.g.
    raw SQL, data migration that pre-existed the m2m_changed signal),
    full_clean() should refuse to validate it. We simulate by writing
    to the through table directly, which bypasses the signal."""
    t_a = TournamentFactory()
    t_b = TournamentFactory()
    venue = VenueFactory(tournament=t_a)
    league_b = LeagueFactory(tournament=t_b)
    Venue.leagues.through.objects.create(venue=venue, league=league_b)
    with pytest.raises(ValidationError):
        venue.full_clean()
