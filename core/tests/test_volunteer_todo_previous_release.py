"""The previous release still runs against the database after ``0012_volunteer_todo``: while a
deploy or a rollback runs, it leaves the columns 0012 adds out of its INSERT (docs/deploy.md)."""

from importlib import import_module

import pytest
from django.db import connection
from django.db.migrations.operations import AddField

from core.enquiries.models import Enquiry
from core.models import Tournament
from core.people.approval_models import ApplicationDecision
from core.tests.factories import UserFactory, make_applicant

ADDED = [
    op
    for op in import_module("core.migrations.0012_volunteer_todo").Migration.operations
    if isinstance(op, AddField)
]


def _insert_copy(model, pk, replace):
    """Copy row ``pk`` of ``model`` with a raw INSERT that leaves out the columns 0012 adds, as
    the previous release writes it; ``replace`` maps a column to the SQL that keeps it unique.
    Returns the added fields' values on the copy and the database default of each (NULL when it
    has none)."""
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
        f.attname: f.get_default() if f.has_db_default() else None for f in added
    }


@pytest.mark.sweep
@pytest.mark.django_db
def test_the_previous_release_still_adds_tournaments_without_the_columns_0012_adds(tournament):
    got, defaults = _insert_copy(
        Tournament, tournament.pk, {"slug": "slug || '-old'", "name": "name || ' (old)'"}
    )
    assert got == defaults
    assert {name: value for name, value in got.items() if name.endswith("_days")} == {
        "todo_applications_days": 3,
        "todo_notices_days": 2,
        "todo_enquiries_days": 2,
        "todo_retractions_days": 7,
        "todo_changes_days": 7,
    }


@pytest.mark.sweep
@pytest.mark.django_db
def test_the_previous_release_still_adds_decisions_without_the_columns_0012_adds(tournament):
    decision = ApplicationDecision.objects.create(
        person=make_applicant(tournament=tournament), action="veto"
    )
    got, defaults = _insert_copy(ApplicationDecision, decision.pk, {})
    assert got == defaults
    assert got["skip_note"] == ""


@pytest.mark.sweep
@pytest.mark.django_db
def test_the_database_clears_the_staff_links_0012_adds_when_the_previous_release_deletes_a_user(
    tournament,
):
    staff = UserFactory()
    decision = ApplicationDecision.objects.create(
        person=make_applicant(tournament=tournament),
        action="veto",
        skip_asked=staff,
        skipped_by=staff,
    )
    enquiry = Enquiry.objects.create(
        tournament=tournament,
        source=Enquiry.Source.FORM,
        from_email="asker@example.org",
        unassigned_from=staff,
    )
    table = connection.ops.quote_name(UserFactory._meta.model._meta.db_table)
    with connection.cursor() as cursor:  # no Django collector, as the previous release deletes
        cursor.execute(f"DELETE FROM {table} WHERE id = %s", [staff.pk])
    decision.refresh_from_db()
    enquiry.refresh_from_db()
    assert (decision.skip_asked, decision.skipped_by, enquiry.unassigned_from) == (None,) * 3
