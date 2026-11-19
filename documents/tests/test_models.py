"""The documents models: one name per league, one folder per cabinet file, a team's items."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.tests.factories import LeagueFactory, TeamFactory
from documents.models import CabinetFile, Document, items_for_team
from documents.tests.factories import CabinetFileFactory, DocumentFactory

pytestmark = pytest.mark.django_db


def test_document_name_unique_per_league(league):
    DocumentFactory(league=league, name="Poster")
    with pytest.raises(IntegrityError), transaction.atomic():
        Document.objects.create(tournament=league.tournament, league=league, name="Poster")
    other = LeagueFactory(tournament=league.tournament, abbrev="SE", league_type="soccer")
    assert Document.objects.create(tournament=other.tournament, league=other, name="Poster")


def test_cabinet_file_one_folder(league):
    team = TeamFactory(league=league)
    with pytest.raises(ValidationError):
        CabinetFileFactory(tournament=league.tournament, league=league, team=team)
    folder = CabinetFileFactory(tournament=league.tournament, league=league)
    assert CabinetFile.objects.get() == folder


def test_items_for_team_are_its_leagues_documents(league):
    other = LeagueFactory(tournament=league.tournament, abbrev="SE", league_type="soccer")
    team = TeamFactory(league=league)
    own = DocumentFactory(league=league, name="Poster")
    off = DocumentFactory(league=league, name="Video", requirement="off")
    DocumentFactory(league=other, name="Poster")
    assert set(items_for_team(team)) == {own, off}
    assert set(items_for_team(team, on=True)) == {own}
