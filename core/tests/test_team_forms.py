"""Tests for TeamForm and TeamImportUploadForm (issue #12)."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from core.forms.team import TeamForm, TeamImportUploadForm
from core.tests.factories import LeagueFactory, TeamFactory

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# TeamForm
# ---------------------------------------------------------------------------


def test_team_form_fields_do_not_include_league_or_external_ref():
    form = TeamForm()
    keys = list(form.fields.keys())
    assert "league" not in keys
    assert "external_ref" not in keys
    # Documented order from the spec §4.1
    assert keys == [
        "name",
        "country",
        "start_number",
        "seed",
        "mentor_name",
        "mentor_email",
        "members",
    ]


def test_team_form_saves_minimal_team():
    league = LeagueFactory()
    form = TeamForm(data={"name": "Robonauts", "country": "SK"})
    assert form.is_valid(), form.errors
    team = form.save(commit=False)
    team.league = league
    team.save()
    assert team.pk is not None
    assert team.name == "Robonauts"
    assert team.country.code == "SK"
    assert team.start_number is None
    assert team.seed is None
    assert team.mentor_name == ""
    assert team.mentor_email == ""
    assert team.members == ""


def test_team_form_rejects_blank_name():
    form = TeamForm(data={"name": "", "country": "SK"})
    assert not form.is_valid()
    assert "name" in form.errors


def test_team_form_rejects_blank_country():
    form = TeamForm(data={"name": "X", "country": ""})
    assert not form.is_valid()
    assert "country" in form.errors


def test_team_form_rejects_invalid_country_code():
    form = TeamForm(data={"name": "X", "country": "XX"})
    assert not form.is_valid()
    assert "country" in form.errors


def test_team_form_surfaces_league_name_uniqueness_as_error():
    league = LeagueFactory()
    TeamFactory(league=league, name="Existing")
    form = TeamForm(data={"name": "Existing", "country": "SK"}, league=league)
    assert not form.is_valid()
    assert "name" in form.errors or "__all__" in form.errors


def test_team_form_surfaces_league_start_number_uniqueness_as_error():
    league = LeagueFactory()
    TeamFactory(league=league, name="Other", start_number=7)
    form = TeamForm(
        data={"name": "New", "country": "SK", "start_number": 7},
        league=league,
    )
    assert not form.is_valid()
    assert "start_number" in form.errors or "__all__" in form.errors


def test_team_form_allows_null_start_numbers_to_coexist():
    """Partial-index uniqueness: multiple null start_numbers are OK."""
    league = LeagueFactory()
    TeamFactory(league=league, name="A", start_number=None)
    form = TeamForm(data={"name": "B", "country": "SK"}, league=league)
    assert form.is_valid(), form.errors


def test_team_form_accepts_league_kwarg_and_pins_it_on_instance():
    """The constructor must accept ``league=`` and pin it on
    ``self.instance`` so validate_unique and validate_constraints run
    with league in scope at form-load time."""
    league = LeagueFactory()
    form = TeamForm(league=league)
    assert form.instance.league_id == league.pk


# ---------------------------------------------------------------------------
# TeamImportUploadForm
# ---------------------------------------------------------------------------


def test_upload_form_accepts_small_file():
    payload = b"name,country,seed,start_number,mentor_name,mentor_email,members\n"
    upload = SimpleUploadedFile("teams.csv", payload, content_type="text/csv")
    form = TeamImportUploadForm(files={"csv_file": upload})
    assert form.is_valid(), form.errors


def test_upload_form_rejects_file_over_1mb():
    # 1 MB + 1 byte
    payload = b"x" * (1024 * 1024 + 1)
    upload = SimpleUploadedFile("teams.csv", payload, content_type="text/csv")
    form = TeamImportUploadForm(files={"csv_file": upload})
    assert not form.is_valid()
    assert "csv_file" in form.errors


def test_upload_form_rejects_missing_file():
    form = TeamImportUploadForm(data={}, files={})
    assert not form.is_valid()
    assert "csv_file" in form.errors
