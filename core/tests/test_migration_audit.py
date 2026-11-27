"""``core.activity.migration_audit.summary``: the entry a data migration writes per tournament."""

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.activity.migration_audit import summary
from core.activity.page import tournament_entries
from core.activity.tags import SOURCES, check_markers
from core.tests.factories import TournamentFactory

pytestmark = pytest.mark.django_db


def _historical_apps():
    return MigrationExecutor(connection).loader.project_state().apps


def test_the_entry_is_found_by_activitys_tournament_filter():
    tournament, other = TournamentFactory(), TournamentFactory()
    entry = summary(
        _historical_apps(),
        tournament_id=tournament.pk,
        changes={"things": ["3 old", "3 new"]},
        note="Things were redone.",
        migration="soccer.0000_example",
    )
    assert entry is not None
    assert entry.object_repr == tournament.name  # Activity names the tournament
    assert [e.pk for e in tournament_entries(tournament).filter(pk=entry.pk)] == [entry.pk]
    assert not tournament_entries(other).filter(pk=entry.pk).exists()


def test_the_markers_are_uniform_and_valid():
    tournament = TournamentFactory()
    entry = summary(
        _historical_apps(),
        tournament_id=tournament.pk,
        changes={"x": ["a", "b"]},
        note="n",
        migration="core.0000_example",
    )
    data = LogEntry.objects.get(pk=entry.pk).additional_data
    check_markers(data)
    assert data["source"] == "system" and "system" in SOURCES
    assert data["migration"] == "core.0000_example" and data["note"] == "n"
    assert data["tournament_id"] == tournament.pk
    assert data["involves"] == {} and data["category"] == "setup" and data["tag_v"] == 2
    assert entry.action == LogEntry.Action.UPDATE
    assert entry.changes == {"x": ["a", "b"]}


def test_a_missing_content_type_writes_nothing():
    from django.contrib.contenttypes.models import ContentType

    ContentType.objects.filter(app_label="core", model="tournament").delete()
    assert (
        summary(_historical_apps(), tournament_id=1, changes={}, note="n", migration="a.b") is None
    )
