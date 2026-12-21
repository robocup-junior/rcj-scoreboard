"""Migration 0014 moves the artwork blobs into files and back again (#748)."""

from io import BytesIO

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from PIL import Image

from core.artwork_files import owned, read
from core.models import BadgeKind, StandingsTemplate
from core.tests.factories import TournamentFactory

BEFORE = [("core", "0013_accommodation")]
AFTER = [("core", "0014_artwork_files")]


def _png(colour):
    data = BytesIO()
    Image.new("RGB", (30, 20), colour).save(data, "PNG")
    return data.getvalue()


def _migrate(target=None):
    """Migrate to ``target`` (every app's latest when None); the models of that state."""
    executor = MigrationExecutor(connection)
    target = target or executor.loader.graph.leaf_nodes()
    executor.migrate(target)
    return executor.loader.project_state(target).apps


@pytest.mark.django_db(transaction=True)
def test_the_artwork_moves_into_files_and_back(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament = TournamentFactory()
    artwork, sheet = _png("red"), _png("blue")
    try:
        old = _migrate(BEFORE)
        old.get_model("core", "BadgeKind").objects.filter(
            tournament_id=tournament.pk, key="mentor"
        ).update(artwork=artwork)
        old.get_model("core", "StandingsTemplate").objects.create(
            tournament_id=tournament.pk, filename="sheet.pdf", background=sheet, box=[1, 2, 3, 4]
        )

        _migrate(AFTER)

        kinds = {kind.key: kind for kind in BadgeKind.objects.filter(tournament=tournament)}
        mentor = kinds.pop("mentor")
        assert owned(mentor.artwork.name, tournament.pk) and read(mentor.artwork) == artwork
        assert mentor.artwork_original.name == ""
        assert {kind.artwork.name for kind in kinds.values()} == {""}
        template = StandingsTemplate.objects.get(tournament=tournament)
        assert owned(template.background.name, tournament.pk) and read(template.background) == sheet
        assert template.original.name == ""
        with connection.cursor() as cursor:
            columns = connection.introspection.get_table_description(cursor, "core_badgekind")
        assert {"artwork", "artwork_file"} <= {column.name for column in columns}

        old = _migrate(BEFORE)

        kind = old.get_model("core", "BadgeKind").objects.get(pk=mentor.pk)
        template = old.get_model("core", "StandingsTemplate").objects.get(pk=template.pk)
        assert (bytes(kind.artwork), bytes(template.background)) == (artwork, sheet)
    finally:
        _migrate()


@pytest.mark.django_db(transaction=True)
def test_going_back_keeps_artwork_removed_under_the_new_release_removed(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament = TournamentFactory()
    try:
        old = _migrate(BEFORE)
        old.get_model("core", "BadgeKind").objects.filter(
            tournament_id=tournament.pk, key="mentor"
        ).update(artwork=_png("red"))

        new = _migrate(AFTER).get_model("core", "BadgeKind")
        mentor = new.objects.get(tournament_id=tournament.pk, key="mentor")
        assert mentor.artwork.name
        new.objects.filter(pk=mentor.pk).update(artwork="")

        old = _migrate(BEFORE)

        kind = old.get_model("core", "BadgeKind").objects.get(pk=mentor.pk)
        assert bytes(kind.artwork) == b""
    finally:
        _migrate()


@pytest.mark.django_db(transaction=True)
def test_going_back_keeps_a_template_the_previous_release_added_after_0014(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament = TournamentFactory()
    sheet = _png("blue")
    try:
        _migrate(AFTER)
        # The previous release writes the blob and leaves the file column at its default.
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO core_standingstemplate (tournament_id, filename, digest, box, "
                "background, updated_at) VALUES (%s, 'sheet.pdf', '', '[1, 2, 3, 4]', %s, now()) "
                "RETURNING id",
                [tournament.pk, sheet],
            )
            (pk,) = cursor.fetchone()

        old = _migrate(BEFORE)

        template = old.get_model("core", "StandingsTemplate").objects.get(pk=pk)
        assert bytes(template.background) == sheet
    finally:
        _migrate()
