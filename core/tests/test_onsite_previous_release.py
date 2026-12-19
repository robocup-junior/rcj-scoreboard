"""The previous release still runs against the database after ``0010_onsite``: while a deploy or a
rollback runs, it leaves the columns 0010 adds out of its INSERT (AGENTS.md § Migrations)."""

from importlib import import_module

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.operations import AddField
from django.utils import timezone

from core.models import Tournament
from core.people.models import Person
from core.tests.factories import PersonFactory, make_applicant

ADDED = [
    op
    for op in import_module("core.migrations.0010_onsite").Migration.operations
    if isinstance(op, AddField)
]


def _insert_copy(model, pk, replace):
    """Copy row ``pk`` of ``model`` with a raw INSERT that leaves out the columns 0010 adds, as
    the previous release writes it; ``replace`` maps a column to the SQL that keeps it unique."""
    name = model._meta.model_name
    added = {model._meta.get_field(op.name) for op in ADDED if op.model_name == name}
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
        f.attname: None if f.null else f.get_default() for f in added
    }


@pytest.mark.django_db
def test_the_previous_release_still_adds_tournaments_without_the_columns_0010_adds(tournament):
    got, defaults = _insert_copy(
        Tournament, tournament.pk, {"slug": "slug || '-old'", "name": "name || ' (old)'"}
    )
    assert got == defaults


@pytest.mark.django_db
def test_the_previous_release_still_adds_people_without_the_columns_0010_adds(tournament):
    person = make_applicant(tournament=tournament, dietary=["vegan"], dietary_note="No nuts")
    got, defaults = _insert_copy(
        Person, person.pk, {"user_id": "NULL", "email": "''", "external_id": "''"}
    )
    assert got == defaults


@pytest.mark.sweep
@pytest.mark.django_db(transaction=True)
def test_existing_archived_volunteers_start_without_dietary_data(tournament):
    """Migrate a populated tournament through the real schema change in both directions."""
    person = PersonFactory(tournament=tournament)
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    try:
        old = executor.migrate([("core", "0009_volunteer_consent")]).apps
        old.get_model("core", "Tournament").objects.filter(pk=tournament.pk).update(
            is_archived=True, archived_at=timezone.now()
        )
    finally:
        MigrationExecutor(connection).migrate(latest)

    person.refresh_from_db()
    assert (person.dietary, person.dietary_note) == ([], "")
