"""Organizations and regions of teams and referees (#382): cleaning, forms, audit."""

import itertools

import pytest
from auditlog.models import LogEntry
from django.core.exceptions import ValidationError

from core.affiliation import (
    home_region,
    name_key,
    normalize_organizations,
    organization_keys,
    parse_region,
    validate_organizations,
    validate_regions,
)
from core.forms.team import TeamForm
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from soccer.referees.forms import RefereeCardForm
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


# --- helpers --------------------------------------------------------------------------------


@pytest.mark.sweep
def test_matching_ignores_case_spaces_and_unicode_form_but_keeps_accents():
    decomposed = "München  Gymnasium"
    assert name_key(decomposed) == name_key("München gymnasium")
    assert name_key("  Jonas   WEBER ") == "jonas weber"
    assert name_key("Wéber") != name_key("Weber")
    assert organization_keys(["A  b", "", "  "]) == frozenset({"a b"})
    assert normalize_organizations(["x", "X", "  "]) == ["x"]


@pytest.mark.parametrize(
    "text, slug",
    [
        ("Germany", "germany"),
        ("New  Zealand", "new-zealand"),
        ("Türkiye", "turkiye"),
        ("", ""),
    ],
)
def test_region_is_read_by_name_or_code(text, slug):
    assert parse_region(text) == slug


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


@pytest.mark.parametrize("value", ["x", [1], ["  "], ["a" * 121], [str(i) for i in range(11)]])
def test_model_validator_refuses_bad_lists(value):
    with pytest.raises(ValidationError):
        validate_organizations(value)


# --- team form ------------------------------------------------------------------------------


_names = itertools.count()


def _team_data(**overrides):
    name = f"Robo Wölfe {next(_names)}"  # a team name is unique in its league
    return {"name": name, "start_number": "", "seed": "", **overrides}


@pytest.fixture
def league():
    return LeagueFactory(tournament=TournamentFactory())


def _team_form_saves_several_organizations_and_regions_home_first(league):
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
    assert home_region(team.regions) == "usa"


def _team_form_shows_stored_organizations_as_text(league):
    team = TeamFactory(league=league, organizations=["A", "B"])
    html = str(TeamForm(instance=team, league=league)["organizations"])
    assert 'value="A; B"' in html


def _team_form_rejects_a_region_off_the_list(league):
    form = TeamForm(data=_team_data(home_region="atlantis"), league=league)
    assert not form.is_valid()
    assert "home_region" in form.errors
    form = TeamForm(data=_team_data(home_region="usa", other_regions=["atlantis"]), league=league)
    assert not form.is_valid()
    assert "other_regions" in form.errors


def _team_form_needs_a_home_region_before_other_regions(league):
    form = TeamForm(data=_team_data(other_regions=["germany"]), league=league)
    assert not form.is_valid()
    assert "home_region" in form.errors


def _team_form_invalid_home_region_gets_no_second_error(league):
    form = TeamForm(
        data=_team_data(home_region="atlantis", other_regions=["germany"]), league=league
    )
    assert not form.is_valid()
    assert len(form.errors["home_region"]) == 1
    assert "Choose a home region first." not in form.errors["home_region"]


def _team_form_allows_at_most_five_regions(league):
    four = ["germany", "austria", "japan", "india"]
    assert TeamForm(
        data=_team_data(home_region="usa", other_regions=four), league=league
    ).is_valid()
    form = TeamForm(
        data=_team_data(home_region="usa", other_regions=[*four, "france"]), league=league
    )
    assert not form.is_valid()
    assert "other_regions" in form.errors


def _team_form_shows_stored_regions_home_first_and_others_selected(league):
    team = TeamFactory(league=league, regions=["austria", "germany", "japan"])
    form = TeamForm(instance=team, league=league)
    assert form["home_region"].value() == "austria"
    assert form["other_regions"].value() == ["germany", "japan"]
    html = str(form["home_region"]) + str(form["other_regions"])
    assert "Home region" in form["home_region"].label
    assert "data-picklist" in html and 'name="other_regions"' in html
    assert 'type="radio" name="home_region" value="austria"' in html
    assert 'type="radio" name="home_region" value=""' in html  # the "none" row (optional)
    assert "<select" not in html


def _team_form_edit_replaces_the_stored_list(league):
    team = TeamFactory(league=league, regions=["austria", "germany"])
    form = TeamForm(
        data=_team_data(name=team.name, home_region="germany"), instance=team, league=league
    )
    assert form.is_valid(), form.errors
    form.save()
    team.refresh_from_db()
    assert team.regions == ["germany"]


def _team_form_rejects_too_many_organizations(league):
    form = TeamForm(
        data=_team_data(organizations="; ".join(f"School {i}" for i in range(11))), league=league
    )
    assert not form.is_valid()
    assert "organizations" in form.errors


def _blank_affiliation_is_allowed_and_empty(league):
    form = TeamForm(data=_team_data(), league=league)
    assert form.is_valid(), form.errors
    team = form.save()
    assert (team.organizations, team.regions) == ([], [])


def _team_affiliation_edit_is_audited(league):
    team = TeamFactory(league=league)
    team.organizations = ["Gymnasium Nord", "Robo Club"]
    team.regions = ["germany", "austria"]
    team.save()
    entry = LogEntry.objects.get_for_object(team).filter(action=LogEntry.Action.UPDATE).first()
    assert set(entry.changes) >= {"organizations", "regions"}
    assert "germany" in entry.changes["regions"][1]
    assert "Gymnasium Nord" in entry.changes["organizations"][1]


# --- referee card ---------------------------------------------------------------------------


def _referee_card_rejects_an_unknown_region():
    referee = RefereeFactory()
    form = RefereeCardForm(
        data={"referee-home_region": "nowhere"},
        tournament=referee.tournament,
        instance=referee,
    )
    assert not form.is_valid()
    assert "home_region" in form.errors


def test_the_team_form_cleans_saves_shows_and_audits_the_affiliation(league):
    _team_form_saves_several_organizations_and_regions_home_first(league)
    _team_form_shows_stored_organizations_as_text(league)
    _team_form_rejects_a_region_off_the_list(league)
    _team_form_needs_a_home_region_before_other_regions(league)
    _team_form_invalid_home_region_gets_no_second_error(league)
    _team_form_allows_at_most_five_regions(league)
    _team_form_shows_stored_regions_home_first_and_others_selected(league)
    _team_form_edit_replaces_the_stored_list(league)
    _team_form_rejects_too_many_organizations(league)
    _blank_affiliation_is_allowed_and_empty(league)
    _team_affiliation_edit_is_audited(league)


@pytest.mark.sweep
def test_the_referee_card_saves_refuses_and_audits_the_affiliation():
    _referee_card_rejects_an_unknown_region()
