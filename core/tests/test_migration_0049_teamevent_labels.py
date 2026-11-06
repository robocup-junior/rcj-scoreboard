"""0049: the old Avoid / Try to avoid categories get their label; nothing else changes."""

import datetime

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("core", "0048_delete_eventblock")]
AFTER = [("core", "0049_teamevent_labels")]

pytestmark = pytest.mark.django_db(transaction=True)

DAY = datetime.date(2026, 7, 10)


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


@pytest.fixture
def old_apps():
    apps = _migrate(BEFORE)
    yield apps
    executor = MigrationExecutor(connection)
    if AFTER[0] not in executor.loader.applied_migrations:
        for model in ("TeamEvent", "Tournament"):
            apps.get_model("core", model).objects.all().delete()
    _migrate(executor.loader.graph.leaf_nodes())


def test_blocked_and_soft_rows_get_their_label(old_apps):
    Tournament = old_apps.get_model("core", "Tournament")
    TeamEvent = old_apps.get_model("core", "TeamEvent")
    t = Tournament.objects.create(
        name="T", slug="t-lab", region="germany", start_date=DAY, end_date=DAY
    )
    start = datetime.datetime(2026, 7, 10, 9, tzinfo=datetime.UTC)

    def row(name, kind, grid_after=""):
        return TeamEvent.objects.create(
            tournament=t,
            name=name,
            kind=kind,
            grid_after=grid_after,
            starts_at=start,
            ends_at=start + datetime.timedelta(minutes=30),
        )

    row("Wall", "blocked", "restart")
    row("Maybe", "soft")
    row("Lunch", "lunch")
    row("Chat", "interview")

    labels = {
        e.name: e.labels
        for e in _migrate(AFTER).get_model("core", "TeamEvent").objects.filter(tournament_id=t.pk)
    }
    assert labels == {"Wall": ["avoid"], "Maybe": ["try_to_avoid"], "Lunch": [], "Chat": []}
