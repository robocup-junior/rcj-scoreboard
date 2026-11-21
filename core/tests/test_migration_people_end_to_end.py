"""The people migrations end to end, from the state before the branch (core 0074, soccer 0069) to
the latest: one human present as a volunteer, a volunteer requester, a staff grant holder and a
referee waiting for their first sign-in, each under an e-mail differing only in case, ends up as
exactly one approved Person with the grant's role, the referee role and the referee add-on."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [
    ("core", "0074_system_mail_template_drop_surveys"),
    ("soccer", "0069_drop_inspection_models"),
]

pytestmark = pytest.mark.django_db(transaction=True)


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


def _latest():
    return MigrationExecutor(connection).loader.graph.leaf_nodes()


@pytest.fixture
def old_apps():
    apps = _migrate(BEFORE)
    yield apps
    _migrate(_latest())


def test_one_human_in_every_old_place_becomes_one_approved_person(old_apps):
    t = old_apps.get_model("core", "Tournament").objects.create(
        name="t", slug="t", region="germany", start_date="2026-01-01", end_date="2026-01-02"
    )
    soccer = old_apps.get_model("core", "League").objects.create(
        tournament_id=t.pk, name="Soccer Open", abbrev="SO", order=1, league_type="soccer"
    )
    ada = old_apps.get_model("core", "User").objects.create(
        username="ada@example.org", email="ada@example.org"
    )
    old_apps.get_model("core", "Volunteer").objects.create(
        tournament_id=t.pk, first_name="Ada", last_name="Lovelace", email="Ada@Example.org"
    )
    request = old_apps.get_model("core", "VolunteerRequest").objects.create(
        tournament_id=t.pk, user_id=ada.pk, first_name="Ada", last_name="Lovelace", referee=True
    )
    request.leagues.set([soccer])
    old_apps.get_model("core", "StaffGrant").objects.create(
        tournament_id=t.pk, user_id=ada.pk, role="soccer.scorekeeper"
    )
    referee = old_apps.get_model("soccer", "Referee").objects.create(
        tournament_id=t.pk,
        first_name="Ada",
        last_name="Lovelace",
        login_email="ADA@EXAMPLE.ORG",
        login_roles=[],
    )

    new_apps = _migrate(_latest())

    (person,) = new_apps.get_model("core", "Person").objects.filter(tournament_id=t.pk)
    assert (person.user_id, person.status) == (ada.pk, "approved")
    assert (person.first_name, person.last_name) == ("Ada", "Lovelace")
    roles = set(
        new_apps.get_model("core", "RoleAssignment")
        .objects.filter(person_id=person.pk)
        .values_list("role__permission", "role__is_referee")
    )
    assert roles == {("soccer.scorekeeper", False), ("", True)}
    add_on = new_apps.get_model("soccer", "Referee").objects.get(pk=referee.pk)
    assert (add_on.person_id, add_on.active) == (person.pk, True)
