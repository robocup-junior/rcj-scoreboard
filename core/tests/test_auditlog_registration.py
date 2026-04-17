"""Verify django-auditlog is wired for Tournament (issue #10)."""

import pytest
from auditlog.models import LogEntry

from core.tests.factories import TournamentFactory

pytestmark = pytest.mark.django_db


def test_creating_a_tournament_produces_an_audit_entry():
    t = TournamentFactory()
    entries = LogEntry.objects.get_for_object(t)
    assert entries.count() == 1
    assert entries.first().action == LogEntry.Action.CREATE


def test_deleting_a_tournament_produces_an_audit_entry():
    t = TournamentFactory()
    pk = t.pk
    t.delete()
    # DELETE entry stays even after the tournament row is gone, keyed
    # by content_type + object_pk.
    entries = LogEntry.objects.filter(object_pk=str(pk))
    assert any(e.action == LogEntry.Action.DELETE for e in entries)


def test_updating_a_tournament_field_produces_an_audit_entry():
    t = TournamentFactory(name="Original")
    t.name = "Renamed"
    t.save()
    entries = LogEntry.objects.get_for_object(t)
    update_entries = [e for e in entries if e.action == LogEntry.Action.UPDATE]
    assert len(update_entries) == 1
    assert "name" in update_entries[0].changes_dict
