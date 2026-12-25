"""The previous release still runs against the database after a migration that adds columns: while
a deploy or a revert runs, it leaves them out of its INSERT (docs/deploy.md, the notes for the
volunteer applications release and the On site release)."""

from importlib import import_module

import pytest
from django.db import connection
from django.db.migrations.operations import AddField

from core.models import Tournament
from core.people.models import Person, Role
from core.tests.factories import RoleFactory, make_applicant

pytestmark = pytest.mark.sweep  # migration tests: they replay the schema before a migration

MIGRATIONS = {
    "0007_application_flow": {},
    "0010_onsite": {"dietary": ["vegan"], "dietary_note": "No nuts"},
    "0013_accommodation": {},
}


def _added(migration):
    return [
        op
        for op in import_module(f"core.migrations.{migration}").Migration.operations
        if isinstance(op, AddField)
    ]


def _insert_copy(migration, model, pk, replace):
    """Copy row ``pk`` of ``model`` with a raw INSERT that leaves out the columns the migration adds, as
    the previous release writes it; ``replace`` maps a column to the SQL that keeps it unique."""
    name = model._meta.model_name
    added = {model._meta.get_field(op.name) for op in _added(migration) if op.model_name == name}
    assert added
    columns = [
        f.column for f in model._meta.concrete_fields if not f.primary_key and f not in added
    ]
    q = connection.ops.quote_name
    table = q(model._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            f"INSERT INTO {table} ({', '.join(q(c) for c in columns)}) "
            f"SELECT {', '.join(replace.get(c, q(c)) for c in columns)} "
            f"FROM {table} WHERE id = %s RETURNING id",
            [pk],
        )
        (copy_pk,) = cursor.fetchone()
    copy = model.objects.get(pk=copy_pk)
    return {f.attname: getattr(copy, f.attname) for f in added}, {
        f.attname: None if f.null and not f.has_db_default() else f.get_default() for f in added
    }


@pytest.mark.parametrize("migration", [*MIGRATIONS, "0008_enquiries", "0012_volunteer_todo"])
@pytest.mark.django_db
def test_the_previous_release_still_adds_tournaments_without_the_added_columns(
    migration, tournament
):
    got, defaults = _insert_copy(
        migration,
        Tournament,
        tournament.pk,
        {"slug": "slug || '-old'", "name": "name || ' (old)'"},
    )
    assert got == defaults


@pytest.mark.parametrize("migration", MIGRATIONS)
@pytest.mark.django_db
def test_the_previous_release_still_adds_people_without_the_added_columns(migration, tournament):
    person = make_applicant(tournament=tournament, **MIGRATIONS[migration])
    got, defaults = _insert_copy(
        migration, Person, person.pk, {"user_id": "NULL", "email": "''", "external_id": "''"}
    )
    assert got == defaults


@pytest.mark.django_db
def test_the_previous_release_still_adds_roles_without_the_columns_0013_adds(tournament):
    role = RoleFactory(tournament=tournament, beds_loc_only=True)
    got, defaults = _insert_copy(
        "0013_accommodation",
        Role,
        role.pk,
        {"slug": "slug || '-old'", "name": "name || ' (old)'"},
    )
    assert got == defaults
