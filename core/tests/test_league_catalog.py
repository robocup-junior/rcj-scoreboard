"""The league catalog (#379): soccer and SuperTeam rows, matching by key and by retired name."""

import pytest
from django.db import IntegrityError, transaction

from core.league_catalog import (
    CATALOG,
    catalog_entry_by_name,
    catalog_entry_for,
)
from core.models import League
from core.tests.factories import LeagueFactory

pytestmark = pytest.mark.django_db


@pytest.mark.sweep
def test_aliases_are_unique_across_the_catalog():
    names = [n.casefold() for e in CATALOG for n in (e.name, *e.aliases)]
    assert len(names) == len(set(names))


def test_a_league_is_matched_by_its_catalog_key_or_a_retired_name(tournament):
    league = LeagueFactory(
        tournament=tournament, name="Our little league", catalog_key="soccer_entry_infrared"
    )
    assert catalog_entry_for(league).key == "soccer_entry_infrared"  # a key wins over the name
    retired = LeagueFactory(tournament=tournament, name="Soccer Entry Lightweight")
    assert catalog_entry_for(retired).key == "soccer_entry_infrared"
    for name, key in (
        ("soccer  entry   lightweight", "soccer_entry_infrared"),
        ("Soccer Lightweight", "soccer_infrared"),
        ("Soccer Open", "soccer_vision"),
        ("Soccer Entry Standard Kit", "soccer_entry_standard_kit"),
    ):
        assert catalog_entry_by_name(name, "soccer").key == key, name
    for near in ("Soccer Entry", "Soccer Lightweight 2"):  # exact, not fuzzy
        assert catalog_entry_by_name(near, "soccer") is None, near
    assert catalog_entry_for(LeagueFactory(tournament=tournament, name="Something else")) is None
    rescue = LeagueFactory(tournament=tournament, name="Soccer Open", league_type="rescue")
    assert catalog_entry_for(rescue) is None

    # The catalog key is unique per tournament, only when set.
    LeagueFactory(tournament=tournament, catalog_key="soccer_vision")
    LeagueFactory(catalog_key="soccer_vision")  # another tournament
    with pytest.raises(IntegrityError), transaction.atomic():
        LeagueFactory(tournament=tournament, catalog_key="soccer_vision")
    assert League.objects.filter(tournament=tournament).count() == 5


# -- standings defaults (P-S6) --------------------------------------------------------------
