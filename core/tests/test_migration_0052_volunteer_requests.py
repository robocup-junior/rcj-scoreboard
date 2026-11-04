import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("core", "0051_referee_join_code")]
AFTER = [("core", "0052_volunteer_requests")]

pytestmark = pytest.mark.django_db(transaction=True)


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


@pytest.fixture
def old_apps():
    apps = _migrate(BEFORE)
    yield apps
    apps.get_model("core", "Tournament").objects.all().delete()
    executor = MigrationExecutor(connection)
    _migrate(executor.loader.graph.leaf_nodes())


def test_existing_tournaments_start_with_volunteer_requests_off(old_apps):
    old_apps.get_model("core", "Tournament").objects.create(
        name="Old", slug="old", region="global", start_date="2026-01-01", end_date="2026-01-02"
    )
    new_apps = _migrate(AFTER)
    old = new_apps.get_model("core", "Tournament").objects.get(slug="old")
    assert old.accept_volunteer_requests is False
    assert old.volunteers_may_decide_requests is False
    # New tournaments keep the model defaults (V5-2).
    fresh = new_apps.get_model("core", "Tournament").objects.create(
        name="New", slug="new", region="global", start_date="2026-01-01", end_date="2026-01-02"
    )
    assert fresh.accept_volunteer_requests is True
