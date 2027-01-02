"""The league catalog (#379): soccer and SuperTeam rows, matching by key and by retired name."""

import importlib

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from core.activity.page import tournament_entries
from core.league_catalog import (
    CATALOG,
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
    # A forfeit follows the bye: 3:0 in the SuperTeam rows, 10:0 in the other soccer rows.
    assert all(e.forfeit_goals == e.bye_home_goals for e in SOCCER_LEAGUES)
    assert not any(e.forfeit_goals for e in CATALOG if e.league_type != "soccer")


@pytest.mark.sweep
def test_the_migration_gives_existing_catalogue_leagues_their_forfeit_goals(tournament):
    migration = importlib.import_module("core.migrations.0033_league_forfeit_goals")
    leagues = {
        name: LeagueFactory(tournament=tournament, name=name, **fields)
        for name, fields in {
            "Ours": {"catalog_key": "soccer_superteam_infrared"},
            "Soccer  LIGHTWEIGHT": {},  # a retired name, matched as the catalogue matches it
            "Soccer SuperTeam": {},
            "Sample Cup": {},
            "Soccer Vision": {"league_type": "rescue", "points_win": None},
        }.items()
    }
    other = LeagueFactory(name="Sample Cup")  # a tournament with nothing to fill: no entry
    migration.fill_forfeit_goals(MigrationExecutor(connection).loader.project_state().apps, None)
    assert {
        name: League.objects.get(pk=league.pk).forfeit_goals for name, league in leagues.items()
    } == {
        "Ours": 3,
        "Soccer  LIGHTWEIGHT": 10,
        "Soccer SuperTeam": 3,
        "Sample Cup": None,
        "Soccer Vision": None,
    }
    written = {"additional_data__migration": "core.0033_league_forfeit_goals"}
    assert tournament_entries(tournament).filter(**written).count() == 1
    assert not tournament_entries(other.tournament).filter(**written).exists()
