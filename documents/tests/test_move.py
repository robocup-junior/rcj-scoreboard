"""The documents app owns the moved models; the move keeps audit history and renames tables."""

import importlib

import pytest
from auditlog.models import LogEntry
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType

from core.tests.factories import LeagueFactory, TournamentFactory
from documents.models import Document

pytestmark = pytest.mark.django_db

move = importlib.import_module("rescue.migrations.0018_move_to_documents")
audit_keys = importlib.import_module("documents.migrations.0003_rename_audit_keys")


def test_audit_history_survives_the_move():
    league = LeagueFactory(tournament=TournamentFactory(), league_type="rescue")
    doc = Document.objects.create(tournament=league.tournament, league=league)
    doc.requirement = "off"
    doc.save()
    assert LogEntry.objects.get_for_object(doc).count() == 2
    assert ContentType.objects.get_for_model(Document).app_label == "documents"


def test_tables_are_documents_named():
    assert Document._meta.db_table == "documents_document"


def _entry(content_type, changes=None):
    return LogEntry.objects.create(
        content_type=content_type,
        object_pk="1",
        object_repr="x",
        action=1,
        changes=changes,
        additional_data={"tournament_id": 1},
    )


def test_the_content_type_row_is_moved_not_recreated_and_back():
    ContentType.objects.filter(model="submission").delete()
    old = ContentType.objects.create(app_label="rescue", model="submission")
    entry = _entry(old)

    move.forwards(django_apps, None)
    entry.refresh_from_db()
    old.refresh_from_db()
    assert (old.app_label, entry.content_type_id) == ("documents", old.pk)

    move.backwards(django_apps, None)
    old.refresh_from_db()
    assert old.app_label == "rescue"
    assert LogEntry.objects.get(pk=entry.pk).content_type_id == old.pk


def test_an_empty_content_type_created_early_gives_way_to_the_one_with_history():
    ContentType.objects.filter(model="submission").delete()
    old = ContentType.objects.create(app_label="rescue", model="submission")
    stale = ContentType.objects.create(app_label="documents", model="submission")
    entry = _entry(old)

    move.forwards(django_apps, None)

    assert not ContentType.objects.filter(pk=stale.pk).exists()
    assert ContentType.objects.get(app_label="documents", model="submission").pk == old.pk
    assert LogEntry.objects.get(pk=entry.pk).content_type_id == old.pk
    assert not ContentType.objects.filter(app_label="rescue", model="submission").exists()


def test_old_foreign_key_names_in_audit_diffs_are_rewritten_and_restored():
    submission = ContentType.objects.get(app_label="documents", model="submission")
    review = ContentType.objects.get(app_label="documents", model="review")
    a = _entry(submission, {"profile": ["1", "2"], "config": ["3", "4"], "enabled": ["a", "b"]})
    b = _entry(review, {"document": ["5", "6"]})

    audit_keys.forwards(django_apps, None)
    assert LogEntry.objects.get(pk=a.pk).changes == {
        "portal": ["1", "2"],
        "document": ["3", "4"],
        "enabled": ["a", "b"],
    }
    assert LogEntry.objects.get(pk=b.pk).changes == {"submission": ["5", "6"]}

    audit_keys.backwards(django_apps, None)
    assert LogEntry.objects.get(pk=a.pk).changes["profile"] == ["1", "2"]
    assert LogEntry.objects.get(pk=b.pk).changes == {"document": ["5", "6"]}
