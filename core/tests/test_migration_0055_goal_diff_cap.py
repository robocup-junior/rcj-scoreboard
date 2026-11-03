import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("core", "0053_tournament_setup_template")]
AFTER = [("core", "0055_league_goal_diff_cap")]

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
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())


def test_existing_leagues_get_no_cap_and_new_ones_default_to_ten(old_apps):
    Tournament = old_apps.get_model("core", "Tournament")
    League = old_apps.get_model("core", "League")
    tournament = Tournament.objects.create(
        name="T", slug="t", region="germany", start_date="2026-01-01", end_date="2026-01-02"
    )
    old = League.objects.create(tournament=tournament, name="Old", abbrev="OLD", order=1)

    new_apps = _migrate(AFTER)

    NewLeague = new_apps.get_model("core", "League")
    assert NewLeague.objects.get(pk=old.pk).goal_diff_cap is None
    fresh = NewLeague.objects.create(tournament_id=tournament.pk, name="New", abbrev="NEW", order=2)
    assert fresh.goal_diff_cap == 10
