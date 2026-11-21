"""0037 drops Priority (``position``) outright: nothing is converted into experience."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [
    ("core", "0035_tournament_default_roles"),
    ("soccer", "0036_soccerstageconfig_third_place_match"),
]
AFTER = [("soccer", "0037_referee_experience")]

pytestmark = pytest.mark.django_db(transaction=True)


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


def _columns():
    with connection.cursor() as cursor:
        return {
            c.name for c in connection.introspection.get_table_description(cursor, "soccer_referee")
        }


@pytest.fixture
def old_apps():
    apps = _migrate(BEFORE)
    yield apps
    # People start fresh (Ruling AS): a later soccer migration refuses old referee rows, so drop
    # the test's (in the 0037 state, whose model matches the table) before going to the leaf.
    _migrate(AFTER).get_model("soccer", "Referee").objects.all().delete()
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())


def test_priority_column_is_dropped_and_experience_starts_blank(old_apps):
    Tournament = old_apps.get_model("core", "Tournament")
    Referee = old_apps.get_model("soccer", "Referee")
    tournament = Tournament.objects.create(
        name="T", slug="t", start_date="2026-01-01", end_date="2026-01-02"
    )
    referee = Referee.objects.create(
        tournament=tournament, first_name="Mia", last_name="Schulz", position=3
    )
    assert "position" in _columns()

    new_apps = _migrate(AFTER)

    columns = _columns()
    assert "position" not in columns
    assert "legacy_priority" not in columns
    assert {"experience_level", "past_events"} <= columns
    migrated = new_apps.get_model("soccer", "Referee").objects.get(pk=referee.pk)
    assert (migrated.experience_level, migrated.past_events) == (None, None)
    assert not hasattr(migrated, "position")
