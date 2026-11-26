"""core 0083_people starts the people tables fresh: it deletes the old people rows instead of
copying them, including old referees and their match assignments, so soccer 0070 can then give
every referee row its NOT NULL ``person``."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [
    ("core", "0082_builtin_field_types"),
    ("documents", "0001_initial"),
    ("inspection", "0001_initial"),
    ("rescue", "0022_run_version"),
    ("soccer", "0069_drop_inspection_models"),
]
PEOPLE = [("core", "0083_people"), ("soccer", "0070_people")]

pytestmark = pytest.mark.django_db(transaction=True)


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


@pytest.fixture
def old_apps():
    yield _migrate(BEFORE)
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())


def test_old_people_rows_are_deleted_and_the_migration_goes_through(old_apps):
    Tournament = old_apps.get_model("core", "Tournament")
    tournament = Tournament.objects.create(
        name="T", slug="t", region="germany", start_date="2026-01-01", end_date="2026-01-02"
    )
    user = old_apps.get_model("core", "User").objects.create(username="ada")
    old_apps.get_model("core", "StaffGrant").objects.create(
        tournament=tournament, user=user, role="host"
    )
    referee = old_apps.get_model("soccer", "Referee").objects.create(
        tournament=tournament, first_name="Ada", last_name="Ref"
    )
    old_apps.get_model("soccer", "RefereeAvailability").objects.create(
        referee=referee, starts_at="2026-01-01T08:00Z", ends_at="2026-01-01T18:00Z"
    )
    league = old_apps.get_model("core", "League").objects.create(
        tournament=tournament, name="Soccer", league_type="soccer", order=1
    )
    stage = old_apps.get_model("core", "Stage").objects.create(
        league=league, name="Groups", order=1
    )
    match = old_apps.get_model("soccer", "Match").objects.create(stage=stage, number=1, sequence=1)
    # MatchReferee protects its referee, so it has to go first.
    old_apps.get_model("soccer", "MatchReferee").objects.create(match=match, referee=referee)

    new_apps = _migrate(PEOPLE)

    assert new_apps.get_model("soccer", "Referee").objects.count() == 0
    assert new_apps.get_model("soccer", "RefereeAvailability").objects.count() == 0
    assert new_apps.get_model("soccer", "MatchReferee").objects.count() == 0
    assert new_apps.get_model("soccer", "Match").objects.filter(pk=match.pk).exists()
    assert new_apps.get_model("core", "Tournament").objects.filter(pk=tournament.pk).exists()
    with connection.cursor() as cursor:
        assert "core_staffgrant" not in connection.introspection.table_names(cursor)
