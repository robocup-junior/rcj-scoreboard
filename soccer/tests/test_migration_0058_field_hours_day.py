"""0058: tables that had hours keep every empty day closed; tables without hours follow the default."""

import datetime

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("core", "0055_tournament_setup_wizard"), ("soccer", "0057_takes_left_out")]
AFTER = [("core", "0055_tournament_setup_wizard"), ("soccer", "0058_field_hours_day")]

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
    executor = MigrationExecutor(connection)
    if AFTER[1] not in executor.loader.applied_migrations:
        apps.get_model("soccer", "FieldAvailability").objects.all().delete()
        apps.get_model("core", "Field").objects.all().delete()
    _migrate(executor.loader.graph.leaf_nodes())


def test_empty_days_stay_closed_and_one_entry_per_tournament(old_apps):

    Tournament = old_apps.get_model("core", "Tournament")
    Field = old_apps.get_model("core", "Field")
    t = Tournament.objects.create(
        name="t", slug="t58", start_date="2027-04-09", end_date="2027-04-11"
    )
    with_rows = Field.objects.create(tournament=t, name="Table 1", short_name="T1")
    without = Field.objects.create(tournament=t, name="Table 2", short_name="T2")
    old_apps.get_model("soccer", "FieldAvailability").objects.create(
        field=with_rows,
        date="2027-04-09",
        starts_at=datetime.time(9),
        ends_at=datetime.time(12),
    )

    new_apps = _migrate(AFTER)

    Mark = new_apps.get_model("soccer", "FieldHoursDay")
    marked = set(Mark.objects.filter(field_id=with_rows.pk).values_list("date", flat=True))
    assert marked == {datetime.date(2027, 4, 9 + n) for n in range(3)}
    assert not Mark.objects.filter(field_id=without.pk).exists()
    LogEntry = new_apps.get_model("auditlog", "LogEntry")
    entries = LogEntry.objects.filter(additional_data__migration="soccer.0058_field_hours_day")
    assert [e.object_pk for e in entries] == [str(t.pk)]
    assert entries[0].additional_data["source"] == "system"
