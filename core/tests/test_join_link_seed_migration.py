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
