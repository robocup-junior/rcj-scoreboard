"""The league catalog (#379): soccer and SuperTeam rows, matching by key and by retired name."""

import pytest
from django.db import IntegrityError, transaction
from django.urls import reverse

from core.league_catalog import (
    CATALOG,
    SOCCER_LEAGUES,
    catalog_entry_by_name,
    catalog_entry_for,
    table_type_for,
)
from core.models import League
from core.tests.factories import LeagueFactory

pytestmark = pytest.mark.django_db


@pytest.mark.sweep
def test_a_bye_is_ten_to_nothing_except_for_superteam():
    assert {e.key: e.bye_home_goals for e in SOCCER_LEAGUES} == {
        "soccer_infrared": 10,
        "soccer_vision": 10,
        "soccer_entry_standard_kit": 10,
        "soccer_entry_infrared": 10,
        "soccer_superteam": 3,
    }


@pytest.mark.sweep
@pytest.mark.parametrize(
    "name, key",
    [
        ("Soccer Entry Lightweight", "soccer_entry_infrared"),
        ("soccer  entry   lightweight", "soccer_entry_infrared"),
        ("Soccer Lightweight", "soccer_infrared"),
        ("Soccer Open", "soccer_vision"),
        ("Soccer Entry Standard Kit", "soccer_entry_standard_kit"),
    ],
)
def test_names_and_retired_names_match(name, key):
    assert catalog_entry_by_name(name).key == key


@pytest.mark.sweep
def test_matching_is_exact_not_fuzzy():
    assert catalog_entry_by_name("Soccer Entry") is None
    assert catalog_entry_by_name("Soccer Lightweight 2") is None


@pytest.mark.sweep
def test_aliases_are_unique_across_the_catalog():
    names = [n.casefold() for e in CATALOG for n in (e.name, *e.aliases)]
    assert len(names) == len(set(names))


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


@pytest.mark.sweep
def test_the_inspection_add_row_starts_on_the_leagues_own_checklist(host_client, tournament):
    """The add row of the Inspection page starts on the league's own checklist."""
    from inspection.checklists import seed_checklist

    def default(league):
        response = host_client.get(reverse("inspection:setup", kwargs={"slug": tournament.slug}))
        block = next(b for b in response.context["blocks"] if b["league"] == league)
        return block["default_checklist"]

    unknown = LeagueFactory(tournament=tournament, name="Something else", abbrev="XS")
    assert default(unknown) is None
    seed_checklist(tournament, "vision", "Vision")
    entry_ir = seed_checklist(tournament, "entry_ir", "Entry IR")
    retired = LeagueFactory(tournament=tournament, name="Soccer Entry Lightweight", abbrev="XL")
    assert default(retired) == entry_ir.pk  # a retired entry name
    own_league = LeagueFactory(tournament=tournament, name="Soccer Entry Infrared", abbrev="XI")
    own = seed_checklist(tournament, "entry_ir", "Soccer Entry Infrared checklist")
    assert default(own_league) == own.pk


# -- standings defaults (P-S6) --------------------------------------------------------------


@pytest.mark.sweep
def test_a_superteam_league_starts_with_a_three_to_nothing_bye_and_the_standard_points(tournament):
    from core.league_catalog import BY_KEY
    from core.setup.leagues import create_catalog_leagues

    standard, superteam = create_catalog_leagues(
        tournament, [BY_KEY["soccer_vision"], BY_KEY["soccer_superteam"]]
    )
    assert (standard.points_win, standard.points_draw, standard.points_loss) == (3, 1, 0)
    assert standard.bye_home_goals == 10
    assert (superteam.points_win, superteam.points_draw, superteam.points_loss) == (3, 1, 0)
    assert superteam.bye_home_goals == 3
    assert superteam.catalog_key == "soccer_superteam"
