"""The league catalog (#379): soccer and SuperTeam rows, matching by key and by retired name."""

import pytest
from django.db import IntegrityError, transaction
from django.urls import reverse

from core.league_catalog import (
    CATALOG,
    SOCCER_LEAGUES,
    catalog_entry_by_name,
    catalog_entry_for,
    is_retired_name,
    table_type_for,
)
from core.models import League
from core.tests.factories import LeagueFactory, TournamentFactory
from soccer.models import LeagueInspectionProfile


def test_the_catalog_has_the_four_soccer_leagues_and_superteam():
    assert [e.name for e in SOCCER_LEAGUES] == [
        "Soccer Infrared",
        "Soccer Vision",
        "Soccer Entry Standard Kit",
        "Soccer Entry Infrared",
        "Soccer SuperTeam",
    ]
    assert len({e.key for e in SOCCER_LEAGUES}) == len({e.name for e in SOCCER_LEAGUES}) == 5
    categories = {c for c, _ in LeagueInspectionProfile.Category.choices}
    for entry in SOCCER_LEAGUES:
        assert entry.league_type == "soccer"
        if entry.key == "soccer_superteam":
            continue  # no table type and no inspection checklist of its own
        assert entry.table_type in {"1v1", "2v2"}
        assert entry.inspection_category in categories


def test_a_bye_is_ten_to_nothing_except_for_superteam():
    assert {e.key: e.bye_home_goals for e in SOCCER_LEAGUES} == {
        "soccer_infrared": 10,
        "soccer_vision": 10,
        "soccer_entry_standard_kit": 10,
        "soccer_entry_infrared": 10,
        "soccer_superteam": 3,
    }


def test_soccer_codes_are_placeholders_that_are_valid_and_unique():
    # The agreed codes are undecided (#379, #308): these must at least be usable as codes.
    codes = [entry.abbrev for entry in CATALOG]
    assert len(codes) == len(set(codes))
    for entry in CATALOG:
        League(name=entry.name, abbrev=entry.abbrev).clean_fields(exclude=["tournament", "order"])


def test_aliases_are_unique_across_the_catalog():
    names = [n.casefold() for e in CATALOG for n in (e.name, *e.aliases)]
    assert len(names) == len(set(names))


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


def test_matching_is_exact_not_fuzzy():
    assert catalog_entry_by_name("Soccer Entry") is None
    assert catalog_entry_by_name("Soccer Lightweight 2") is None


def test_retired_names():
    assert is_retired_name("Soccer Entry Lightweight")
    assert not is_retired_name("Soccer Entry Infrared")
    assert not is_retired_name("Something else")


@pytest.mark.django_db
class TestLeagueMatching:
    def test_a_catalog_key_wins_over_the_name(self):
        league = LeagueFactory(name="Our little league", catalog_key="soccer_entry_infrared")
        assert catalog_entry_for(league).key == "soccer_entry_infrared"
        assert table_type_for(league) == "1v1"

    def test_a_retired_name_matches_without_a_key(self):
        league = LeagueFactory(name="Soccer Entry Lightweight")
        assert catalog_entry_for(league).key == "soccer_entry_infrared"
        assert table_type_for(league) == "1v1"

    def test_an_unknown_league_has_no_table_type(self):
        assert table_type_for(LeagueFactory(name="Something else")) is None

    def test_a_rescue_league_with_a_soccer_name_is_not_matched(self):
        league = LeagueFactory(name="Soccer Open", league_type="rescue")
        assert catalog_entry_for(league) is None

    def test_catalog_key_is_unique_per_tournament_only_when_set(self):
        tournament = TournamentFactory()
        LeagueFactory(tournament=tournament, catalog_key="soccer_vision")
        LeagueFactory(tournament=tournament)
        LeagueFactory(tournament=tournament)
        LeagueFactory(catalog_key="soccer_vision")  # another tournament
        with pytest.raises(IntegrityError), transaction.atomic():
            LeagueFactory(tournament=tournament, catalog_key="soccer_vision")
        assert League.objects.filter(tournament=tournament).count() == 3


@pytest.mark.django_db
class TestChecklistPreselect:
    """The add row of the Inspection page starts on the league's own checklist."""

    def _default(self, host_client, tournament, league):
        response = host_client.get(
            reverse("tournament:setup_inspection", kwargs={"slug": tournament.slug})
        )
        block = next(b for b in response.context["blocks"] if b["league"] == league)
        return block["default_checklist"]

    def test_a_retired_entry_name_preselects_the_entry_infrared_checklist(
        self, host_client, tournament
    ):
        from soccer.inspection_checklists import seed_checklist

        seed_checklist(tournament, "vision", "Vision")
        entry_ir = seed_checklist(tournament, "entry_ir", "Entry IR")
        league = LeagueFactory(tournament=tournament, name="Soccer Entry Lightweight", abbrev="XL")
        assert self._default(host_client, tournament, league) == entry_ir.pk

    def test_the_leagues_own_checklist_comes_first(self, host_client, tournament):
        from soccer.inspection_checklists import seed_checklist

        seed_checklist(tournament, "entry_ir", "Entry IR")
        league = LeagueFactory(tournament=tournament, name="Soccer Entry Infrared", abbrev="XI")
        own = seed_checklist(tournament, "entry_ir", "Soccer Entry Infrared checklist")
        assert self._default(host_client, tournament, league) == own.pk

    def test_an_unknown_league_preselects_nothing(self, host_client, tournament):
        league = LeagueFactory(tournament=tournament, name="Something else", abbrev="XS")
        assert self._default(host_client, tournament, league) is None


# -- standings defaults (P-S6) --------------------------------------------------------------


@pytest.mark.django_db
def test_a_superteam_league_starts_with_a_three_to_nothing_bye_and_the_standard_points():
    from core.league_catalog import BY_KEY
    from core.league_setup import create_catalog_leagues

    tournament = TournamentFactory()
    standard, superteam = create_catalog_leagues(
        tournament, [BY_KEY["soccer_vision"], BY_KEY["soccer_superteam"]]
    )
    assert (standard.points_win, standard.points_draw, standard.points_loss) == (3, 1, 0)
    assert standard.bye_home_goals == 10
    assert (superteam.points_win, superteam.points_draw, superteam.points_loss) == (3, 1, 0)
    assert superteam.bye_home_goals == 3
    assert superteam.catalog_key == "soccer_superteam"
