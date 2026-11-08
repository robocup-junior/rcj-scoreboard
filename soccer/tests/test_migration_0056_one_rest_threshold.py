"""The two warning numbers become one: a changed number is kept, the larger when both changed,
and a tournament that changed neither gets the new default of 30 (ST-03)."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("soccer", "0055_schedule_warnings")]
AFTER = [("soccer", "0056_one_rest_threshold")]

pytestmark = pytest.mark.django_db(transaction=True)


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    loader = MigrationExecutor(connection).loader
    return loader.project_state(list(loader.applied_migrations)).apps


@pytest.fixture
def old_apps():
    apps = _migrate(BEFORE)
    yield apps
    executor = MigrationExecutor(connection)
    if AFTER[0] not in executor.loader.applied_migrations:
        apps.get_model("soccer", "ScheduleTemplate").objects.all().delete()
        apps.get_model("core", "Tournament").objects.all().delete()
    _migrate(executor.loader.graph.leaf_nodes())


def _template(apps, slug, *, rest, notice):
    tournament = apps.get_model("core", "Tournament").objects.create(
        name=slug, slug=slug, start_date="2026-01-01", end_date="2026-01-02"
    )
    apps.get_model("soccer", "ScheduleTemplate").objects.create(
        tournament=tournament, rest_threshold_minutes=rest, short_notice_minutes=notice
    )
    return tournament.pk


@pytest.mark.parametrize(
    ("rest", "notice", "kept"),
    [
        (30, 60, 30),  # neither changed: the new default
        (45, 60, 45),  # only the rest time changed
        (30, 15, 15),  # only the short-notice time changed
        (45, 90, 90),  # both changed: the larger
        (0, 60, 0),  # the rest warning was switched off
    ],
)
def test_the_number_kept(old_apps, rest, notice, kept):
    pk = _template(old_apps, f"t-{rest}-{notice}", rest=rest, notice=notice)
    apps = _migrate(AFTER)
    template = apps.get_model("soccer", "ScheduleTemplate").objects.get(tournament_id=pk)
    assert template.rest_threshold_minutes == kept
    assert not hasattr(template, "short_notice_minutes")
