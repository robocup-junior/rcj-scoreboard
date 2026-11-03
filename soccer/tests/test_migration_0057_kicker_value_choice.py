"""The kicker answer moves from a bool to a yes / no / none choice (#380)."""

import datetime

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("core", "0053_tournament_setup_template"), ("soccer", "0056_inspection_conditions")]
AFTER = [("core", "0053_tournament_setup_template"), ("soccer", "0057_kicker_value_choice")]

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
    for model in ("InspectionMeasurement", "Inspection", "Robot"):
        apps.get_model("soccer", model).objects.all().delete()
    for model in ("Team", "League", "Tournament"):
        apps.get_model("core", model).objects.all().delete()
    executor = MigrationExecutor(connection)
    _migrate(executor.loader.graph.leaf_nodes())


def test_kicker_bools_become_choices_and_other_criteria_are_untouched(old_apps):
    tournament = old_apps.get_model("core", "Tournament").objects.create(
        name="T", slug="t", start_date="2026-01-01", end_date="2026-01-02"
    )
    league = old_apps.get_model("core", "League").objects.create(
        tournament=tournament, name="L", abbrev="L", league_type="soccer", order=1
    )
    team = old_apps.get_model("core", "Team").objects.create(league=league, name="Team")
    robot = old_apps.get_model("soccer", "Robot").objects.create(team=team, number=1)
    inspection = old_apps.get_model("soccer", "Inspection").objects.create(
        robot=robot, inspection_date=datetime.date(2026, 1, 1), result="pass"
    )
    measurement = old_apps.get_model("soccer", "InspectionMeasurement").objects
    measurement.create(inspection=inspection, criterion_key="kicker_compliant", value_bool=True)
    other = old_apps.get_model("soccer", "Inspection").objects.create(
        robot=robot, inspection_date=datetime.date(2026, 1, 2), result="fail"
    )
    measurement.create(inspection=other, criterion_key="kicker_compliant", value_bool=False)
    measurement.create(inspection=other, criterion_key="handle", value_bool=True)

    new_apps = _migrate(AFTER)
    rows = {
        (m.inspection_id, m.criterion_key): m
        for m in new_apps.get_model("soccer", "InspectionMeasurement").objects.all()
    }
    assert rows[(inspection.pk, "kicker_compliant")].value_choice == "yes"
    assert rows[(other.pk, "kicker_compliant")].value_choice == "no"
    assert rows[(other.pk, "kicker_compliant")].value_bool is False  # kept
    assert rows[(other.pk, "handle")].value_choice == ""
