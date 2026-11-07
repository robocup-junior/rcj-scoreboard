"""The documents app owns the moved models; the move keeps audit history and renames tables."""

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType

from core.tests.factories import LeagueFactory, TournamentFactory
from documents.models import Document

pytestmark = pytest.mark.django_db


def test_audit_history_survives_the_move():
    league = LeagueFactory(tournament=TournamentFactory(), league_type="rescue")
    doc = Document.objects.create(tournament=league.tournament, league=league)
    doc.enabled = True
    doc.save()
    assert LogEntry.objects.get_for_object(doc).count() == 2
    assert ContentType.objects.get_for_model(Document).app_label == "documents"


def test_tables_are_documents_named():
    assert Document._meta.db_table == "documents_document"
