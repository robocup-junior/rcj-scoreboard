"""The league catalog (#379): soccer and SuperTeam rows, matching by key and by retired name."""

import pytest
from django.db import IntegrityError, transaction

from core.league_catalog import (
    SOCCER_LEAGUES,
    catalog_entry_for,
    table_type_for,
)
from core.models import League
from core.tests.factories import LeagueFactory

pytestmark = pytest.mark.django_db


def test_a_league_is_matched_by_its_catalog_key_or_a_retired_name(tournament):
    league = LeagueFactory(
        tournament=tournament, name="Our little league", catalog_key="soccer_entry_infrared"
    )
    assert catalog_entry_for(league).key == "soccer_entry_infrared"  # a key wins over the name
    assert table_type_for(league) == "1v1"
    retired = LeagueFactory(tournament=tournament, name="Soccer Entry Lightweight")
    assert catalog_entry_for(retired).key == "soccer_entry_infrared"
    assert table_type_for(retired) == "1v1"
    assert table_type_for(LeagueFactory(tournament=tournament, name="Something else")) is None
    rescue = LeagueFactory(tournament=tournament, name="Soccer Open", league_type="rescue")
    assert catalog_entry_for(rescue) is None

    # The catalog key is unique per tournament, only when set.
    LeagueFactory(tournament=tournament, catalog_key="soccer_vision")
    LeagueFactory(catalog_key="soccer_vision")  # another tournament
    with pytest.raises(IntegrityError), transaction.atomic():
        LeagueFactory(tournament=tournament, catalog_key="soccer_vision")
    assert League.objects.filter(tournament=tournament).count() == 5


def test_superteam_is_a_vision_and_an_infrared_row_with_a_three_goal_bye(tournament):
    assert [(e.key, e.abbrev) for e in SOCCER_LEAGUES if e.bye_home_goals == 3] == [
        ("soccer_superteam", "SSTV"),
        ("soccer_superteam_infrared", "SSTIR"),
    ]
    # The former single row's key and name both lead to the Vision row.
    keyed = LeagueFactory(tournament=tournament, name="Ours", catalog_key="soccer_superteam")
    assert catalog_entry_for(keyed).name == "Soccer SuperTeam Vision"
    retired = LeagueFactory(tournament=tournament, name="Soccer SuperTeam")
    assert catalog_entry_for(retired).key == "soccer_superteam"


# -- standings defaults (P-S6) --------------------------------------------------------------
