"""0079-0080: volunteer roles and assignments become roles and role assignments, rows kept;
a league role takes its league's sport, a general role none."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("core", "0078_delete_volunteerrequest")]
AFTER = [("core", "0080_role_sport_backfill")]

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


def test_roles_and_assignments_survive_and_league_roles_get_their_sport(old_apps):
    t = old_apps.get_model("core", "Tournament").objects.create(
        name="t", slug="t", region="germany", start_date="2026-01-01", end_date="2026-01-02"
    )
    league = old_apps.get_model("core", "League").objects.create(
        tournament_id=t.pk, name="Rescue Maze", abbrev="RMZ", order=1, league_type="rescue"
    )
    VolunteerRole = old_apps.get_model("core", "VolunteerRole")
    judge = VolunteerRole.objects.create(tournament_id=t.pk, league_id=league.pk, name="Judge")
    desk = VolunteerRole.objects.create(tournament_id=t.pk, name="Desk")
    person = old_apps.get_model("core", "Person").objects.create(
        tournament_id=t.pk, first_name="Ada", last_name="Lovelace"
    )
    old_apps.get_model("core", "VolunteerAssignment").objects.create(
        person_id=person.pk, role_id=judge.pk
    )

    new_apps = _migrate(AFTER)

    Role = new_apps.get_model("core", "Role")
    assert dict(Role.objects.values_list("pk", "sport")) == {judge.pk: "rescue", desk.pk: ""}
    assert not Role.objects.exclude(permission="").exists()
    assert not Role.objects.filter(is_referee=True).exists()
    (assignment,) = new_apps.get_model("core", "RoleAssignment").objects.all()
    assert (assignment.person_id, assignment.role_id, assignment.granted_by_id) == (
        person.pk,
        judge.pk,
        None,
    )
