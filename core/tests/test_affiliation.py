"""Organizations and regions of teams and referees (#382): cleaning and forms."""

import pytest
from django.core.exceptions import ValidationError

from core.affiliation import (
    OrganizationsField,
    name_key,
    normalize_organizations,
    organization_keys,
    parse_region,
    parse_regions,
    regions_overlap,
    split_organizations,
    validate_organizations,
    validate_regions,
)
from core.forms.referee import RefereeForm
from core.forms.team import TeamForm
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory

pytestmark = pytest.mark.django_db


# --- helpers --------------------------------------------------------------------------------


def test_organizations_are_stripped_collapsed_and_deduplicated():
    assert split_organizations("  Gymnasium   Nord ; gymnasium nord;; Robo Club \n Zilina ") == [
        "Gymnasium Nord",
        "Robo Club",
        "Zilina",
    ]


def test_matching_ignores_case_spaces_and_unicode_form_but_keeps_accents():
    decomposed = "München  Gymnasium"
    assert name_key(decomposed) == name_key("München gymnasium")
    assert name_key("Wéber") != name_key("Weber")
    assert organization_keys(["A  b", "", "  "]) == frozenset({"a b"})
    assert normalize_organizations(["x", "X", "  "]) == ["x"]


@pytest.mark.parametrize(
    "text, slug",
    [
        ("Germany", "germany"),
        ("germany", "germany"),
        ("new-zealand", "new-zealand"),
        ("New  Zealand", "new-zealand"),
        ("Türkiye", "turkiye"),
        ("", ""),
        ("  ", ""),
    ],
)
def test_region_is_read_by_name_or_code(text, slug):
    assert parse_region(text) == slug


def test_unknown_region_is_refused():
    with pytest.raises(ValueError):
        parse_region("Atlantis")


@pytest.mark.parametrize(
    "text, codes",
    [
        ("Germany; Austria", ["germany", "austria"]),
        ("austria;germany", ["austria", "germany"]),
        ("Germany; germany; New Zealand", ["germany", "new-zealand"]),
        (" ; ;", []),
        ("", []),
    ],
)
def test_regions_keep_their_order_and_drop_repeats(text, codes):
    assert parse_regions(text) == codes


def test_an_unknown_region_in_a_list_is_refused():
    with pytest.raises(ValueError):
        parse_regions("Germany; Atlantis")


@pytest.mark.parametrize(
    "value",
    [
        "germany",
        ["atlantis"],
        [1],
        ["germany", "germany"],
        ["germany", "austria", "japan", "usa", "india", "france"],
    ],
)
def test_regions_validator_refuses_bad_lists(value):
    with pytest.raises(ValidationError):
        validate_regions(value)


def test_regions_validator_allows_five_and_none():
    validate_regions([])
    validate_regions(["germany", "austria", "japan", "usa", "india"])


def test_regions_overlap_on_any_shared_region():
    assert regions_overlap(["germany", "austria"], ["japan", "austria"])
    assert not regions_overlap(["germany"], ["japan"])
    assert not regions_overlap([], [])
    assert not regions_overlap(["germany"], [])


@pytest.mark.parametrize("value", ["x", [1], ["  "], ["a" * 121], [str(i) for i in range(11)]])
def test_model_validator_refuses_bad_lists(value):
    with pytest.raises(ValidationError):
        validate_organizations(value)


def test_field_round_trips_a_list_through_the_text_box():
    field = OrganizationsField()
    assert field.prepare_value(["A", "B"]) == "A; B"
    assert field.clean("A; B; a") == ["A", "B"]
    assert field.clean("") == []


# --- team form ------------------------------------------------------------------------------


def _team_data(**overrides):
    return {"name": "Robo Wölfe", "start_number": "", "seed": "", **overrides}


@pytest.fixture
def league():
    return LeagueFactory(tournament=TournamentFactory())


def test_team_form_saves_several_organizations_and_regions_home_first(league):
    form = TeamForm(
        data=_team_data(
            organizations="  Gymnasium Nord ;Robo Club; gymnasium nord",
            home_region="usa",
            other_regions=["germany", "usa", "canada"],
        ),
        league=league,
    )
    assert form.is_valid(), form.errors
    team = form.save()
    team.refresh_from_db()
    assert team.organizations == ["Gymnasium Nord", "Robo Club"]
    assert team.regions == ["usa", "germany", "canada"]
    assert team.home_region == "usa"


def test_team_form_rejects_a_region_off_the_list(league):
    form = TeamForm(data=_team_data(home_region="atlantis"), league=league)
    assert not form.is_valid()
    assert "home_region" in form.errors
    form = TeamForm(data=_team_data(home_region="usa", other_regions=["atlantis"]), league=league)
    assert not form.is_valid()
    assert "other_regions" in form.errors


def test_team_form_needs_a_home_region_before_other_regions(league):
    form = TeamForm(data=_team_data(other_regions=["germany"]), league=league)
    assert not form.is_valid()
    assert "home_region" in form.errors


def test_team_form_invalid_home_region_gets_no_second_error(league):
    form = TeamForm(
        data=_team_data(home_region="atlantis", other_regions=["germany"]), league=league
    )
    assert not form.is_valid()
    assert len(form.errors["home_region"]) == 1
    assert "Choose a home region first." not in form.errors["home_region"]


def test_team_form_allows_at_most_five_regions(league):
    four = ["germany", "austria", "japan", "india"]
    assert TeamForm(
        data=_team_data(home_region="usa", other_regions=four), league=league
    ).is_valid()
    form = TeamForm(
        data=_team_data(home_region="usa", other_regions=[*four, "france"]), league=league
    )
    assert not form.is_valid()
    assert "other_regions" in form.errors


def test_team_form_edit_replaces_the_stored_list(league):
    team = TeamFactory(league=league, regions=["austria", "germany"])
    form = TeamForm(
        data=_team_data(name=team.name, home_region="germany"), instance=team, league=league
    )
    assert form.is_valid(), form.errors
    form.save()
    team.refresh_from_db()
    assert team.regions == ["germany"]


def test_team_form_rejects_too_many_organizations(league):
    form = TeamForm(
        data=_team_data(organizations="; ".join(f"School {i}" for i in range(11))), league=league
    )
    assert not form.is_valid()
    assert "organizations" in form.errors


def test_blank_affiliation_is_allowed_and_empty(league):
    form = TeamForm(data=_team_data(), league=league)
    assert form.is_valid(), form.errors
    team = form.save()
    assert (team.organizations, team.regions) == ([], [])


# --- referee form ---------------------------------------------------------------------------


def test_referee_form_saves_several_organizations_and_regions():
    tournament = TournamentFactory()
    form = RefereeForm(
        data={
            "first_name": "Mia",
            "last_name": "Schulz",
            "active": True,
            "organizations": "Gymnasium Nord; Robo Club",
            "home_region": "slovakia",
            "other_regions": ["germany"],
        },
        tournament=tournament,
    )
    assert form.is_valid(), form.errors
    referee = form.save()
    referee.refresh_from_db()
    assert referee.organizations == ["Gymnasium Nord", "Robo Club"]
    assert referee.regions == ["slovakia", "germany"]
    assert referee.home_region == "slovakia"


def test_referee_form_rejects_an_unknown_region():
    form = RefereeForm(
        data={"first_name": "Mia", "last_name": "Schulz", "home_region": "nowhere"},
        tournament=TournamentFactory(),
    )
    assert not form.is_valid()
    assert "home_region" in form.errors
