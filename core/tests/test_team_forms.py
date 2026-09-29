import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from core.forms.team import TeamForm, TeamImportUploadForm
from core.tests.factories import LeagueFactory, TeamFactory

pytestmark = pytest.mark.django_db


def test_team_form_fields_exclude_league_and_external_ref():
    assert list(TeamForm().fields) == [
        "name",
        "country",
        "start_number",
        "seed",
        "mentor_name",
        "mentor_email",
        "members",
    ]


def test_team_form_saves_minimal_team_under_pinned_league():
    league = LeagueFactory()
    form = TeamForm(data={"name": "Robonauts", "country": "SK"}, league=league)
    assert form.instance.league_id == league.pk
    assert form.is_valid(), form.errors
    team = form.save()
    assert (team.league_id, team.country.code, team.start_number, team.seed) == (
        league.pk,
        "SK",
        None,
        None,
    )
    assert (team.mentor_name, team.mentor_email, team.members) == ("", "", "")


@pytest.mark.parametrize(
    "data, field",
    [
        ({"name": "", "country": "SK"}, "name"),
        ({"name": "X", "country": ""}, "country"),
        ({"name": "X", "country": "XX"}, "country"),
    ],
)
def test_team_form_rejects_invalid_input(data, field):
    form = TeamForm(data=data)
    assert not form.is_valid()
    assert field in form.errors


@pytest.mark.parametrize(
    "data",
    [{"name": "Existing", "country": "SK"}, {"name": "New", "country": "SK", "start_number": 7}],
)
def test_team_form_surfaces_league_uniqueness(data):
    league = LeagueFactory()
    TeamFactory(league=league, name="Existing", start_number=7)
    form = TeamForm(data=data, league=league)
    assert not form.is_valid()


def test_team_form_allows_several_null_start_numbers():
    league = LeagueFactory()
    TeamFactory(league=league, name="A", start_number=None)
    assert TeamForm(data={"name": "B", "country": "SK"}, league=league).is_valid()


@pytest.mark.parametrize(
    "files, valid",
    [
        ({"csv_file": SimpleUploadedFile("t.csv", b"name\n")}, True),
        ({"csv_file": SimpleUploadedFile("t.csv", b"x" * (1024 * 1024 + 1))}, False),
        ({}, False),
    ],
)
def test_upload_form_size_cap_and_required(files, valid):
    form = TeamImportUploadForm(data={}, files=files)
    assert form.is_valid() is valid
    if not valid:
        assert "csv_file" in form.errors
