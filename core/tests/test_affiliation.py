"""Organizations and region of teams and referees (#382): cleaning, forms, audit."""

import pytest
from auditlog.models import LogEntry
from django.core.exceptions import ValidationError

from core.affiliation import (
    OrganizationsField,
    name_key,
    normalize_organizations,
    organization_keys,
    parse_region,
    split_organizations,
    validate_organizations,
)
from core.forms.referee import RefereeForm
from core.forms.team import TeamForm
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from soccer.tests.factories import RefereeFactory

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
    return {"name": "Robo Wölfe", "country": "DE", "start_number": "", "seed": "", **overrides}


@pytest.fixture
def league():
    return LeagueFactory(tournament=TournamentFactory())


def test_team_form_saves_several_organizations_and_a_region(league):
    form = TeamForm(
        data=_team_data(organizations="  Gymnasium Nord ;Robo Club; gymnasium nord", region="usa"),
        league=league,
    )
    assert form.is_valid(), form.errors
    team = form.save()
    team.refresh_from_db()
    assert team.organizations == ["Gymnasium Nord", "Robo Club"]
    assert team.region == "usa"


def test_team_form_shows_stored_organizations_as_text(league):
    team = TeamFactory(league=league, organizations=["A", "B"])
    html = str(TeamForm(instance=team, league=league)["organizations"])
    assert 'value="A; B"' in html


def test_team_form_rejects_a_region_off_the_list(league):
    form = TeamForm(data=_team_data(region="atlantis"), league=league)
    assert not form.is_valid()
    assert "region" in form.errors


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
    assert (team.organizations, team.region) == ([], "")


def test_team_affiliation_edit_is_audited(league):
    team = TeamFactory(league=league)
    team.organizations = ["Gymnasium Nord", "Robo Club"]
    team.region = "germany"
    team.save()
    entry = LogEntry.objects.get_for_object(team).filter(action=LogEntry.Action.UPDATE).first()
    assert set(entry.changes) >= {"organizations", "region"}
    assert entry.changes["region"] == ["", "germany"]
    assert "Gymnasium Nord" in entry.changes["organizations"][1]


# --- referee form ---------------------------------------------------------------------------


def test_referee_form_saves_several_organizations_and_a_region():
    tournament = TournamentFactory()
    form = RefereeForm(
        data={
            "first_name": "Mia",
            "last_name": "Schulz",
            "active": True,
            "organizations": "Gymnasium Nord; Robo Club",
            "region": "slovakia",
        },
        tournament=tournament,
    )
    assert form.is_valid(), form.errors
    referee = form.save()
    referee.refresh_from_db()
    assert referee.organizations == ["Gymnasium Nord", "Robo Club"]
    assert referee.region == "slovakia"


def test_referee_form_rejects_an_unknown_region():
    form = RefereeForm(
        data={"first_name": "Mia", "last_name": "Schulz", "region": "nowhere"},
        tournament=TournamentFactory(),
    )
    assert not form.is_valid()
    assert "region" in form.errors


def test_referee_affiliation_edit_is_audited():
    referee = RefereeFactory()
    referee.organizations = ["Gymnasium Nord"]
    referee.region = "germany"
    referee.save()
    entry = LogEntry.objects.get_for_object(referee).filter(action=LogEntry.Action.UPDATE).first()
    assert set(entry.changes) >= {"organizations", "region"}
