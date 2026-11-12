"""Default labels are the only old links whose seed discipline is known."""

from importlib import import_module

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.models import JoinLink
from core.tests.factories import TournamentFactory


@pytest.mark.django_db
def test_backfill_only_recognizes_exact_default_labels():
    tournament = TournamentFactory()
    expected = {
        "Soccer volunteers": "soccer",
        "Rescue volunteers": "rescue",
        "OnStage volunteers": "onstage",
        "Renamed volunteers": "",
        "onstage volunteers": "",
    }
    for label in expected:
        JoinLink.create_for(tournament, label=label)

    migration = import_module("core.migrations.0066_joinlink_seed_discipline")
    historical_apps = (
        MigrationExecutor(connection)
        .loader.project_state([("core", "0066_joinlink_seed_discipline")])
        .apps
    )
    migration.backfill_default_labels(historical_apps, None)

    assert dict(tournament.join_links.values_list("label", "seed_discipline")) == expected


@pytest.mark.django_db
def test_backfill_audits_each_tournament_once_and_leaves_other_labels_alone():
    from auditlog.models import LogEntry

    first, second, untouched = TournamentFactory(), TournamentFactory(), TournamentFactory()
    JoinLink.create_for(first, label="Soccer volunteers")
    JoinLink.create_for(first, label="Rescue volunteers")
    JoinLink.create_for(second, label="OnStage volunteers")
    JoinLink.create_for(untouched, label="Custom volunteers")
    migration = import_module("core.migrations.0066_joinlink_seed_discipline")
    apps = (
        MigrationExecutor(connection)
        .loader.project_state([("core", "0066_joinlink_seed_discipline")])
        .apps
    )
    migration.backfill_default_labels(apps, None)
    migration.backfill_default_labels(apps, None)
    entries = list(
        LogEntry.objects.filter(additional_data__migration="core.0066_joinlink_seed_discipline")
    )
    assert {entry.additional_data["tournament_id"] for entry in entries} == {first.pk, second.pk}
    assert len(entries) == 2
    notes = {
        entry.additional_data["tournament_id"]: entry.additional_data["note"] for entry in entries
    }
    assert "rescue: 1" in notes[first.pk] and "soccer: 1" in notes[first.pk]
    assert "onstage: 1" in notes[second.pk]
    assert untouched.join_links.get().seed_discipline == ""
