import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from core.forms.team import TeamForm, TeamImportUploadForm
from core.tests.factories import LeagueFactory, TeamFactory

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "data",
    [{"name": "Existing", "country": "SK"}, {"name": "New", "country": "SK", "start_number": 7}],
)
def test_team_form_surfaces_league_uniqueness(data):
    league = LeagueFactory()
    TeamFactory(league=league, name="Existing", start_number=7)
    form = TeamForm(data=data, league=league)
    assert not form.is_valid()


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
