"""core 0075_people starts the people tables fresh, so it refuses a database whose old people
rows it would drop. Old referee rows count too: soccer 0070 cannot give them a ``person``, and
it runs only after core 0075 has committed."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [
    ("core", "0074_system_mail_template_drop_surveys"),
    ("soccer", "0069_drop_inspection_models"),
]
CORE_PEOPLE = [("core", "0075_people")]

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
    apps.get_model("soccer", "Referee").objects.all().delete()
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())


def test_old_referee_rows_stop_core_0075_before_it_changes_anything(old_apps):
    tournament = old_apps.get_model("core", "Tournament").objects.create(
        name="T", slug="t", region="germany", start_date="2026-01-01", end_date="2026-01-02"
    )
    old_apps.get_model("soccer", "Referee").objects.create(
        tournament=tournament, first_name="Ada", last_name="Ref"
    )

    with pytest.raises(RuntimeError, match="soccer_referee"):
        _migrate(CORE_PEOPLE)

    applied = MigrationExecutor(connection).loader.applied_migrations
    assert ("core", "0075_people") not in applied
    with connection.cursor() as cursor:
        assert "core_volunteer" in connection.introspection.table_names(cursor)
