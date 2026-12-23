"""The previous release still runs against the database after ``0014_artwork_files``: while a
deploy or a rollback runs, it writes the artwork blob columns and leaves the file columns 0014
adds out of its INSERT (AGENTS.md § Migrations)."""

from importlib import import_module

import pytest
from django.db import connection
from django.db.migrations.operations import AddField

from core.models import BadgeKind, StandingsTemplate
from core.tests.factories import TournamentFactory

pytestmark = pytest.mark.sweep  # a migration test

ADDED = [
    op
    for op in import_module("core.migrations.0014_artwork_files").Migration.operations
    if isinstance(op, AddField)
]


def _insert_copy(model, blob, pk, replace):
    """Copy row ``pk`` of ``model`` with a raw INSERT of the previous release's columns: the
    ``blob`` column, not the file columns 0014 adds; ``replace`` maps a column to the SQL that
    keeps it unique."""
    added = {op.name for op in ADDED if op.model_name == model._meta.model_name}
    fields = [f for f in model._meta.concrete_fields if f.column in added]
    assert len(fields) == 2
    columns = [
        f.column for f in model._meta.concrete_fields if not f.primary_key and f not in fields
    ] + [blob]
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
    return {f.attname: getattr(copy, f.attname) for f in fields}, {
        f.attname: f.get_default() for f in fields
    }


@pytest.mark.django_db
def test_the_previous_release_still_adds_badge_kinds_without_the_columns_0014_adds(tournament):
    kind = BadgeKind.objects.filter(tournament=tournament).first()
    got, defaults = _insert_copy(
        BadgeKind, "artwork", kind.pk, {"key": "key || '-old'", "name": "name || ' (old)'"}
    )
    assert got == defaults == {"artwork": "", "artwork_original": ""}


@pytest.mark.django_db
def test_the_previous_release_still_adds_standings_templates_without_the_columns_0014_adds(
    tournament,
):
    template = StandingsTemplate.objects.create(
        tournament=tournament,
        filename="sheet.pdf",
        background=f"standings/{tournament.pk}/sheet.png",
        box=[1, 2, 3, 4],
    )
    other = TournamentFactory()
    got, defaults = _insert_copy(
        StandingsTemplate, "background", template.pk, {"tournament_id": str(other.pk)}
    )
    assert got == defaults == {"background": "", "original": ""}
