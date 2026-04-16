"""Tests for core.League and core.Stage models."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from core.models import League
from core.tests.factories import LeagueFactory, TournamentFactory

# ---------------------------------------------------------------------------
# League — basic creation & Meta
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_league_created_via_factory():
    league = LeagueFactory()
    assert league.pk is not None
    assert league.tournament is not None
    assert league.name
    assert league.abbrev
    assert league.created_at is not None


def test_league_ordering_meta():
    assert League._meta.ordering == ["tournament", "order", "name"]


# ---------------------------------------------------------------------------
# League.abbrev — uppercase normalisation + regex validation
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_league_abbrev_uppercased_on_save():
    league = LeagueFactory(abbrev="ir")
    league.refresh_from_db()
    assert league.abbrev == "IR"


@pytest.mark.django_db
def test_league_abbrev_regex_rejects_non_alnum():
    league = LeagueFactory.build(abbrev="I-R")
    with pytest.raises(ValidationError):
        league.full_clean()


@pytest.mark.django_db
def test_league_abbrev_regex_rejects_lowercase_pre_save():
    # `full_clean` runs the validator BEFORE save()'s uppercase
    # normalisation, so a lowercase value fails validation even
    # though save() would have fixed it. Documents the ordering.
    league = LeagueFactory.build(abbrev="ir")
    with pytest.raises(ValidationError):
        league.full_clean()


# ---------------------------------------------------------------------------
# League — unique constraints (scoped to tournament)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_league_unique_tournament_abbrev():
    league = LeagueFactory(abbrev="IR")
    with pytest.raises(IntegrityError):
        LeagueFactory(tournament=league.tournament, abbrev="IR")


@pytest.mark.django_db
def test_league_unique_tournament_name():
    league = LeagueFactory(name="Infrared")
    with pytest.raises(IntegrityError):
        LeagueFactory(tournament=league.tournament, name="Infrared")


@pytest.mark.django_db
def test_league_unique_tournament_order():
    league = LeagueFactory(order=1)
    with pytest.raises(IntegrityError):
        LeagueFactory(tournament=league.tournament, order=1)


@pytest.mark.django_db
def test_league_same_abbrev_across_tournaments_allowed():
    t1 = TournamentFactory()
    t2 = TournamentFactory()
    LeagueFactory(tournament=t1, abbrev="IR")
    # Must not raise:
    LeagueFactory(tournament=t2, abbrev="IR")


@pytest.mark.django_db
def test_league_abbrev_unique_is_case_insensitive_at_db_level():
    """Raw SQL path bypasses save() normalisation; DB must still reject
    case-variant duplicates within a tournament (mirrors User.email)."""
    league = LeagueFactory(abbrev="IR")
    # Bypass save() by going through .update() on a sibling row.
    sibling = LeagueFactory(tournament=league.tournament, abbrev="OTHER")
    with pytest.raises(IntegrityError):
        League.objects.filter(pk=sibling.pk).update(abbrev="ir")


# ---------------------------------------------------------------------------
# League.__str__
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_league_str():
    tournament = TournamentFactory(name="Worlds 2026")
    league = LeagueFactory(tournament=tournament, name="Infrared")
    assert str(league) == "Infrared (Worlds 2026)"
