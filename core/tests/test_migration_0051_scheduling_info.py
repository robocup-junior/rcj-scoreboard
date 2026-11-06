"""0051: info_only and the Info category become the scheduling value "info"; Avoid stays."""

import datetime

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("core", "0050_eventcategory")]
AFTER = [("core", "0051_teamevent_scheduling_info")]

pytestmark = pytest.mark.django_db(transaction=True)

DAY = datetime.date(2026, 7, 10)


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


def _has_other_branches() -> bool:
    """Migrations that neither lead to nor follow 0051 (a later step's own): reversing to 0050
    would leave them applied against an older state, so the test only runs on the step-3 graph."""
    graph = MigrationExecutor(connection).loader.graph
    related = set(graph.forwards_plan(AFTER[0])) | set(graph.backwards_plan(AFTER[0]))
    return any(n[0] == "core" and n not in related for n in graph.nodes)


@pytest.fixture
def old_apps():
    if _has_other_branches():
        pytest.skip("later steps' core migrations are applied; run on the step-3 branch")
    apps = _migrate(BEFORE)
    yield apps
    executor = MigrationExecutor(connection)
    if AFTER[0] not in executor.loader.applied_migrations:
        for model in ("TeamEvent", "EventCategory", "Tournament"):
            apps.get_model("core", model).objects.all().delete()
    _migrate(executor.loader.graph.leaf_nodes())


def test_info_only_and_info_kind_become_info_and_avoid_stays(old_apps):
    Tournament = old_apps.get_model("core", "Tournament")
    TeamEvent = old_apps.get_model("core", "TeamEvent")
    t = Tournament.objects.create(
        name="T", slug="t-sch", region="germany", start_date=DAY, end_date=DAY
    )
    start = datetime.datetime(2026, 7, 10, 9, tzinfo=datetime.UTC)

    def row(name, kind, **extra):
        return TeamEvent.objects.create(
            tournament=t,
            name=name,
            kind=kind,
            starts_at=start,
            ends_at=start + datetime.timedelta(minutes=30),
            **extra,
        )

    row("Note", "info")
    row("Quiet", "interview", info_only=True)
    row("Wall", "blocked", scheduling="avoid", info_only=True, grid_after="restart")
    row("Maybe", "soft", scheduling="try", info_only=True)
    row("Chat", "interview")

    result = {
        e.name: e.scheduling
        for e in _migrate(AFTER).get_model("core", "TeamEvent").objects.filter(tournament_id=t.pk)
    }
    assert result == {
        "Note": "info",
        "Quiet": "info",
        "Wall": "avoid",
        "Maybe": "info",
        "Chat": "",
    }
